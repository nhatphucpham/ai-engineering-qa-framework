"""Atomic admission/metadata only: never releases context, evaluates or publishes."""
from datetime import timedelta
from pathlib import Path
import secrets

from jsonschema import Draft202012Validator, FormatChecker
from runtime_candidate.common import Error, canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Denied, Jsonb, token_digest, psycopg
from spikes.p4d_rc1.common import VERSION as RC1_VERSION, PROFILES, Rejected
from spikes.p4d_rc1.contracts import response_contract, validate_offer
from spikes.vf1.run_vf1 import build_job, OMITTED
from .intent_storage import IntentStore
from .management import Management
from .wire import VERSION, decode

ROOT = Path(__file__).resolve().parents[1]
RAW_VALIDATOR = Draft202012Validator(strict_json((ROOT / 'schemas/ra1-authored-record-v1.schema.json').read_bytes()),
                                    format_checker=FormatChecker())
SAFE_CODES = frozenset(('E_INPUT', 'E_VERSION', 'E_AUTH', 'E_DENIED', 'E_CONFLICT', 'E_STALE',
                       'E_BUDGET', 'E_UNRESOLVED', 'E_INTEGRITY', 'E_DEPENDENCY'))


class ReplayOnly(Exception):
    def __init__(self, result):
        self.result = result


class Admission:
    def __init__(self, store, *, observer=None):
        require(isinstance(store, IntentStore), 'E_VERSION')
        self.store = store
        self.management = Management(store)
        self._receivers = {}
        self.observer = observer  # Trusted fixture hook; never a wire/context field.

    def new_receiver(self):
        """Trusted driver creates an actual volatile receiver; no body chooses its ID."""
        handle = object()
        self._receivers[handle] = secrets.token_hex(32)
        return handle

    def dispatch_authority(self, credential, raw, *, receiver=None):
        op = None
        try:
            parsed = strict_json(raw, 65536)
            candidate = parsed.get('operation') if isinstance(parsed, dict) else None
            op = candidate if candidate in ('reasoning_admit', 'reasoning_read') else None
            request = decode(raw)
            require(op is not None, 'E_INPUT')
            p = request['params']
            if op == 'reasoning_read':
                with self.store.unit() as (_, deadlines):
                    result = self._read(credential, p, deadlines)
                    self._last_read(deadlines)
                    raise ReplayOnly(result)
            else:
                # Optimistic readonly replay plan. A concurrent first commit is rechecked below.
                with self.store.unit() as (_, deadlines):
                    actor, config, policy = self._gateway(credential, p['project'], deadlines)
                    prior = self._prior(actor, p, request)
                    if prior is not None:
                        expected = self._receipt_authority(actor, policy, p, deadlines)
                        require(canonical(prior) == canonical(expected), 'E_INTEGRITY')
                        self._last_read(deadlines)
                        raise ReplayOnly(expected)
                if self.observer is not None:
                    self.observer('admit_read_plan')  # No authority mutex held here.
                with self.store.unit(write=True) as (_, deadlines):
                    actor, config, policy = self._gateway(credential, p['project'], deadlines)
                    prior = self._prior(actor, p, request)
                    if prior is not None:
                        expected = self._receipt_authority(actor, policy, p, deadlines)
                        require(canonical(prior) == canonical(expected), 'E_INTEGRITY')
                        self._last_read(deadlines)
                        raise ReplayOnly(expected)  # Before mutation/witness; unwind read-only race.
                    result = self._admit(actor, config, policy, p, request, receiver, deadlines)
            return self._success(op, result)
        except ReplayOnly as replay:
            return self._success(op, replay.result)
        except (Error, Denied) as exc:
            code = exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except Rejected:
            code = 'E_INTEGRITY'
        except psycopg.errors.UniqueViolation:
            code = 'E_CONFLICT'
        except (OSError, psycopg.OperationalError, psycopg.InterfaceError):
            code = 'E_DEPENDENCY'
        except psycopg.Error:
            code = 'E_INTEGRITY'
        except (ValueError, KeyError, TypeError, RuntimeError, StopIteration):
            code = 'E_INTEGRITY'  # Malformed registered catalog/binding/derivation, never echo it.
        return {'version': VERSION, 'operation': op, 'ok': False, 'error': {'code': code}}

    @staticmethod
    def _success(op, result):
        return {'version': VERSION, 'operation': op, 'ok': True, 'result': result}

    def _last_read(self, deadlines):
        self.store._check_witness()
        if self.observer is not None:
            self.observer('before_read_time_check')
        if deadlines:
            require(self.store.conn.execute('SELECT %s>clock_timestamp() AS live', (min(deadlines),)).fetchone()['live'], 'E_STALE')

    def _gateway(self, credential, project, deadlines):
        """S2 predicates within this existing unit; never nests gateway_unit's read unit."""
        conn = self.store.conn
        actor = conn.execute('''SELECT g.*,c.expires FROM ra1_gateways g JOIN ra1_gateway_credentials c
            ON (g.id,g.epoch)=(c.gateway,c.epoch) WHERE c.digest=%s AND g.enabled
            AND c.expires>clock_timestamp()''', (token_digest(credential, 'g'),)).fetchone()
        require(actor and project in actor['projects'], 'E_AUTH')
        deadlines.append(actor['expires'])
        config = conn.execute('''SELECT p.*,c.payload FROM rt_projects p JOIN rt_configs c
            ON (p.project,p.config_version)=(c.project,c.version) JOIN projects i ON i.id=p.project
            WHERE p.project=%s AND i.enabled''', (project,)).fetchone()
        require(config and config['enabled'] and config['payload']['enabled']
                and config['payload']['outboundProviders'] == [], 'E_DENIED')
        policy = conn.execute('''SELECT p.* FROM ra1_policy_heads h JOIN ra1_policies p
            ON (h.project,h.version)=(p.project,p.version) WHERE h.project=%s''', (project,)).fetchone()
        require(policy and policy['payload']['enabled'] and policy['base_config'] == config['config_version']
                and policy['base_policy'] == config['policy_version'] and policy['digest'] == digest(policy['payload']), 'E_DENIED')
        self.management._policy_scope(config, project, policy['payload'])
        return actor, config, policy

    def _prior(self, actor, p, request):
        row = self.store.conn.execute('''SELECT * FROM ra1_private_receipts WHERE
            audience='g' AND actor=%s AND epoch=%s AND project=%s AND key=%s''',
            (actor['id'], actor['epoch'], p['project'], p['key'])).fetchone()
        if row is None:
            return None
        require(row['operation'] == 'reasoning_admit' and row['body_digest'] == digest(request), 'E_CONFLICT')
        return row['result']

    def _receipt_authority(self, actor, policy, p, deadlines):
        row = self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
                                     (p['project'], p['run_id'], p['attempt_id'])).fetchone()
        require(row and row['gateway'] == actor['id'] and row['gateway_epoch'] == actor['epoch']
                and row['policy_version'] == policy['version'], 'E_DENIED')
        require(digest(strict_json(self.store.blobs.get(row['offer_ref']))) == row['offer_digest'], 'E_INTEGRITY')
        run = self.store.run(p['project'], p['run_id'])
        owner = self.store.conn.execute('SELECT * FROM accounts WHERE id=%s', (run['owner'],)).fetchone()
        require(owner and owner['enabled'] and not owner['must_change'] and owner['epoch'] == run['user_epoch'], 'E_DENIED')
        config, _, _ = self.store.grant(owner, run['project'], run['grant_id'], 'start', deadlines)
        require((config['config_version'], config['policy_version']) == (run['config_version'], run['policy_version']), 'E_DENIED')
        self.store.source_scope(self.store.snapshot(run['project'], run['snapshot']), config)
        for kind, identity, epoch in (('worker', row['binding']['worker'], row['binding']['workerEpoch']),
                                     ('assessor', row['binding']['assessor'], row['binding']['assessorEpoch'])):
            service = self.store.conn.execute('''SELECT s.*,max(c.expires) AS expires FROM rt_services s
                JOIN rt_credentials c ON (s.id,s.epoch)=(c.service,c.epoch) WHERE s.id=%s AND s.kind=%s
                AND s.enabled AND c.expires>clock_timestamp() GROUP BY s.id''', (identity, kind)).fetchone()
            require(service and service['epoch'] == epoch and run['project'] in service['projects'], 'E_DENIED')
            deadlines.append(service['expires'])
        if 'fixture_id' in p:
            require(row['binding']['fixtureId'] == p['fixture_id'], 'E_INTEGRITY')
        return {'attempt_id': row['id'], 'attempt_version': row['version'], 'state': row['state'], 'offerDigest': row['offer_digest']}

    def _catalog(self, run, snapshot, fixture):
        conn = self.store.conn
        row = conn.execute('SELECT * FROM ra1_fixture_catalog WHERE project=%s AND id=%s', (run['project'], fixture)).fetchone()
        require(row and row['digest'] == digest(row['payload']), 'E_INTEGRITY')
        catalog = row['payload']
        require(set(catalog) == {'port', 'job', 'jobDigest', 'rawRecordSha256', 'expectedBundleDigest',
                'assessor', 'reservation', 'portDescriptor', 'derivationDigest'}, 'E_INTEGRITY')
        require(catalog['jobDigest'] == digest(catalog['job']) and catalog['port'] in PROFILES
                and catalog['expectedBundleDigest'] == snapshot['input_digest'] == snapshot['bundle_digest']
                and snapshot['manifest']['mode'] == 'imported', 'E_INTEGRITY')
        sources = conn.execute('SELECT * FROM rt_sources WHERE project=%s AND snapshot=%s',
                               (run['project'], run['snapshot'])).fetchall()
        by_id = {r['id']: r for r in sources}
        safe_ids = {a['id'] for a in catalog['job']['artifacts']}
        require(set(by_id) == safe_ids | {'vf1-execution-record', 'vf1-coverage-policy'}, 'E_INTEGRITY')
        raw_source = by_id['vf1-execution-record']
        require(raw_source['classification'] == by_id['vf1-coverage-policy']['classification'] == 'restricted', 'E_DENIED')
        raw = self.store.blobs.get(raw_source['ref'])
        record = strict_json(raw)
        require(sha(raw) == catalog['rawRecordSha256'] and RAW_VALIDATOR.is_valid(record), 'E_DENIED')
        payloads = {}
        for artifact in catalog['job']['artifacts']:
            source = by_id[artifact['id']]
            data = self.store.blobs.get(source['ref'])
            require(source['classification'] == 'safe_source' and sha(data) == artifact['sha256'], 'E_DENIED')
            payloads['case/' + artifact['relativePath']] = data
        rebuilt = build_job(record, sha(raw), [OMITTED], payloads)
        require(canonical(rebuilt) == canonical(catalog['job']) and self.store.blobs.get(by_id['vf1-coverage-policy']['ref']) == canonical(rebuilt), 'E_INTEGRITY')
        manifest = [{'artifactId': r['id'], 'revision': r['revision'], 'sha256': r['ref']['sha256'],
            'bytes': r['ref']['byteLength'], 'classification': 'safe' if r['id'] in safe_ids else 'restricted',
            'lineageIds': [] if r['id'] in safe_ids else sorted(safe_ids)} for r in sorted(sources, key=lambda r: r['id'])]
        derivation = conn.execute('SELECT * FROM ra1_derivation_registry WHERE project=%s AND fixture_id=%s',
                                  (run['project'], fixture)).fetchone()
        field_origins = {key: ('approved_safe_source_bytes' if key == 'artifacts' else 'approved_requirement_fields'
            if key == 'selectedCriteria' else 'closed_authored_outcomes' if key == 'observations'
            else 'closed_authored_frame_or_profile') for key in rebuilt}
        expected = {'version': 'ra1-closed-authored-derivation-1.0.0', 'project': run['project'],
            'snapshot': run['snapshot'], 'target': snapshot['manifest']['coreTarget'], 'sourceManifest': manifest,
            'rawRecordSha256': catalog['rawRecordSha256'], 'jobDigest': catalog['jobDigest'],
            'responseContractDigest': digest(response_contract(rebuilt)), 'fieldOrigins': field_origins,
            'derivationProfile': 'ra1-fixed-authored-outcome-1'}
        require(derivation and canonical(derivation['payload']) == canonical(expected)
                and digest(derivation['payload']) == derivation['digest'] == digest(expected)
                == catalog['derivationDigest'], 'E_DENIED')
        return catalog, derivation['payload']['sourceManifest'], row['digest']

    def _admit(self, actor, config, policy, p, request, receiver, deadlines):
        require(type(receiver) is object and receiver in self._receivers, 'E_DENIED')
        store, conn = self.store, self.store.conn
        run = store.run(p['project'], p['run_id'])
        require(run['state'] == 'awaiting_assessment' and run['assignment'] and run['effect_nonce'], 'E_STALE')
        store.current_work(run, deadlines)
        snapshot = store.snapshot(p['project'], run['snapshot'])
        target = snapshot['manifest']['coreTarget']
        require((target['projectId'], target['runId'], target['projectConfigVersion'], target['dataPolicyVersion'])
                == (run['project'], run['id'], run['config_version'], run['policy_version']), 'E_INTEGRITY')
        require(digest(strict_json(store.blobs.get(snapshot['bundle_ref']))) == snapshot['bundle_digest'], 'E_INTEGRITY')
        existing = conn.execute('SELECT 1 FROM ra1_attempts WHERE project=%s AND run_id=%s',
                                (p['project'], p['run_id'])).fetchone()
        require(existing is None, 'E_CONFLICT')
        catalog, manifest, catalog_digest = self._catalog(run, snapshot, p['fixture_id'])
        port = catalog['portDescriptor']
        require(canonical(port) in [canonical(p) for p in policy['payload']['ports']]
                and port['port'] == catalog['port'], 'E_DENIED')
        require({r['artifactId'] for r in manifest if r['classification'] == 'safe'} <= set(policy['payload']['source_ids']), 'E_DENIED')
        evidence = conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
                                (p['project'], p['run_id'], run['assignment'])).fetchone()
        expected_record = {'mode': 'imported', 'inputDigest': snapshot['input_digest'], 'fixtureId': p['fixture_id'],
                           'jobDigest': catalog['jobDigest'], 'rawRecordSha256': catalog['rawRecordSha256']}
        require(evidence and evidence['work_accepted'] and evidence['fence'] == run['fence']
                and evidence['effect_nonce'] == run['effect_nonce'] and evidence['record_digest'] == digest(expected_record)
                and store.blobs.get(evidence['record_ref']) == canonical(expected_record)
                and evidence['cleanup'] == {'noExecutionRequired': True, 'mode': 'imported'}, 'E_INTEGRITY')
        assessor = conn.execute('''SELECT s.*,max(c.expires) AS expires FROM rt_services s JOIN rt_credentials c
            ON (s.id,s.epoch)=(c.service,c.epoch) WHERE s.id=%s AND s.kind='assessor' AND s.enabled
            AND c.expires>clock_timestamp() GROUP BY s.id''', (catalog['assessor'],)).fetchone()
        require(assessor and p['project'] in assessor['projects'], 'E_DENIED')
        deadlines.append(assessor['expires'])
        now = conn.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        deadline = min(now + timedelta(seconds=policy['payload']['budget']['attempt_seconds']), *deadlines).replace(microsecond=0)
        deadlines.append(deadline)
        reservation = catalog['reservation']
        require(isinstance(reservation, list) and len(reservation) == 2 and all(type(n) is int and n > 0 for n in reservation)
                and reservation[0] <= policy['payload']['budget']['input_bound']
                and reservation[1] <= policy['payload']['budget']['output_bound'], 'E_BUDGET')
        contract = response_contract(catalog['job'])
        scope = {'project': run['project'], 'run': run['id'], 'assignment': run['assignment'],
            'target': target, 'sourceManifest': manifest, 'catalogDigest': catalog_digest,
            'derivationDigest': catalog['derivationDigest'], 'expectedBundleDigest': snapshot['bundle_digest'],
            'configVersion': run['config_version'], 'basePolicyVersion': run['policy_version'],
            'raPolicyVersion': policy['version'], 'grant': run['grant_id'], 'owner': run['owner'],
            'ownerEpoch': run['user_epoch'], 'gateway': actor['id'], 'gatewayEpoch': actor['epoch'],
            'assessor': assessor['id'], 'assessorEpoch': assessor['epoch'], 'capability': port,
            'derivationProfile': policy['payload']['derivation_profile']}
        offer = {'version': RC1_VERSION, 'attemptId': p['attempt_id'], 'port': catalog['port'], 'profile': PROFILES[catalog['port']],
            'target': snapshot['manifest']['coreTarget'], 'assignment': run['assignment'], 'fence': run['fence'],
            'effectNonce': run['effect_nonce'], 'job': catalog['job'], 'jobDigest': catalog['jobDigest'],
            'executionDigest': catalog['rawRecordSha256'], 'sourceManifest': manifest,
            'responseContract': contract, 'responseContractDigest': digest(contract),
            'policyPin': {'configVersion': run['config_version'], 'policyVersion': run['policy_version'],
                          'scopeDigest': digest(scope), 'capabilityDigest': digest(port)},
            'budget': {'maxInvocations': 1, 'maxSubmissions': 1, 'inputTokenBound': reservation[0],
                      'maxOutputTokens': reservation[1], 'maxResponseBytes': 65536, 'usageMode': 'authored_fixture'},
            'deadlineUtc': deadline.strftime('%Y-%m-%dT%H:%M:%SZ')}
        validate_offer(offer)  # No old RC1.check_scope raw-frame predicate, mapper or core call.
        account = conn.execute('''UPDATE ra1_budget_accounts SET input_reserved=input_reserved+%s,
            output_reserved=output_reserved+%s WHERE project=%s AND run_id=%s AND policy_version=%s AND NOT incident
            AND input_reserved+input_consumed+%s<=input_capacity AND output_reserved+output_consumed+%s<=output_capacity
            RETURNING project''', (*reservation, p['project'], p['run_id'], policy['version'], *reservation)).fetchone()
        require(account, 'E_BUDGET')
        binding = {'fixtureId': p['fixture_id'], 'catalogDigest': catalog_digest, 'gatewayEpoch': actor['epoch'],
                   'assessor': assessor['id'], 'assessorEpoch': assessor['epoch'], 'collectorExecutionDigest': evidence['record_digest'],
                   'expectedBundleDigest': snapshot['bundle_digest'], 'reservation': reservation,
                   'rawRecordSha256': catalog['rawRecordSha256'], 'snapshot': run['snapshot'],
                   'worker': run['worker'], 'workerEpoch': run['worker_epoch'], 'ownerEpoch': run['user_epoch']}
        binding.update(scope=scope, derivationDigest=catalog['derivationDigest'])
        ref = store.blobs.put(canonical(offer))
        conn.execute('INSERT INTO ra1_attempts VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,true)',
            (p['project'], p['run_id'], p['attempt_id'], run['assignment'], policy['version'], actor['id'], actor['epoch'],
             self._receivers[receiver], Jsonb(ref), digest(offer), Jsonb(binding), deadline, 'admitted'))
        result = {'attempt_id': p['attempt_id'], 'attempt_version': 1, 'state': 'admitted', 'offerDigest': digest(offer)}
        conn.execute('INSERT INTO ra1_private_receipts VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
            ('g', actor['id'], actor['epoch'], p['project'], p['key'], 'reasoning_admit', digest(request), Jsonb(result)))
        return result

    def _read(self, credential, p, deadlines):
        store = self.store
        with_user = isinstance(credential, str) and credential.startswith('a.')
        if with_user:
            actor = store.identity.principal(credential)
            config, _ = store.config(actor, p['project'], 'read')
            store.source_scope(store.snapshot(p['project'], store.run(p['project'], p['run_id'])['snapshot']), config)
            # Current user expiry is explicitly checked before returning from outer token=None unit.
            deadlines.extend((actor['access_expires'], actor['family_expires']))
            gateway, policy = None, None
        else:
            gateway, _, policy = self._gateway(credential, p['project'], deadlines)
            self._receipt_authority(gateway, policy, p, deadlines)
        row = store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
                                 (p['project'], p['run_id'], p['attempt_id'])).fetchone()
        require(row, 'E_DENIED')
        run = store.run(p['project'], p['run_id'])
        now = store.conn.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        expired = row['deadline'] <= now or any(value is None or value <= now for value in (run['lease_expires'], run['run_deadline']))
        current = True
        try:
            checks = []
            store.current_work(run, checks)
            g = store.conn.execute('SELECT enabled,epoch,projects FROM ra1_gateways WHERE id=%s', (row['gateway'],)).fetchone()
            h = store.conn.execute('SELECT version FROM ra1_policy_heads WHERE project=%s', (p['project'],)).fetchone()
            current = bool(g and g['enabled'] and row['project'] in g['projects']
                           and g['epoch'] == row['gateway_epoch'] and h and h['version'] == row['policy_version'])
            credential = store.conn.execute('''SELECT max(expires) AS expires FROM ra1_gateway_credentials
                WHERE gateway=%s AND epoch=%s''', (row['gateway'], row['gateway_epoch'])).fetchone()
            current = current and credential['expires'] is not None and credential['expires'] > now
            policy_row = store.conn.execute('SELECT * FROM ra1_policies WHERE project=%s AND version=%s',
                                            (row['project'], row['policy_version'])).fetchone()
            current = current and policy_row['payload']['enabled'] and policy_row['digest'] == digest(policy_row['payload'])
            config = store.config(store.conn.execute('SELECT * FROM accounts WHERE id=%s', (run['owner'],)).fetchone(),
                                  row['project'], 'read')[0]
            self.management._policy_scope(config, row['project'], policy_row['payload'])
            assessor = store.conn.execute('''SELECT s.epoch,s.projects,max(c.expires) AS expires FROM rt_services s
                JOIN rt_credentials c ON (s.id,s.epoch)=(c.service,c.epoch) WHERE s.id=%s AND s.kind='assessor'
                AND s.enabled GROUP BY s.id''', (row['binding']['assessor'],)).fetchone()
            current = bool(current and assessor and assessor['epoch'] == row['binding']['assessorEpoch']
                           and row['project'] in assessor['projects'] and assessor['expires'] > now)
            offer = strict_json(store.blobs.get(row['offer_ref']))
            current = current and digest(offer) == row['offer_digest']
            current = current and (offer['assignment'], offer['fence'], offer['effectNonce']) == (
                run['assignment'], run['fence'], run['effect_nonce'])
        except (Error, Denied):
            current = False
        result = {'attempt_id': row['id'], 'attempt_version': row['version'], 'state': row['state'],
                  'intentOpen': row['intent_open'], 'accountingStatus': 'pending',
                  'fences': {'cancelled': run['cancel_requested'], 'expired': expired, 'authorityCurrent': current},
                  'candidateAvailable': False, 'assessmentAccepted': False, 'reportAvailable': False}
        return result
