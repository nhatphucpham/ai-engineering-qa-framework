"""Actual S2 SQL/authentication cases; no QA/model/application pipeline."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import subprocess
import sys
import time
import uuid

from runtime_candidate.common import Error, canonical, digest, require, strict_json
from runtime_candidate.storage import Denied, Jsonb, Store, token_digest
from runtime_ra1.storage import RA1Store
from runtime_ra1.control_storage import ControlStore, PROFILE
from runtime_ra1.management import Management
from runtime_ra1.wire import VERSION, decode

PASSWORD = 'Synthetic-Initial-Password-2026'
NEW_PASSWORD = 'Synthetic-Changed-Password-2026'
DERIVATION = 'ra1-fixed-authored-outcome-1'


class Cases:
    def __init__(self, workspace, checks, deadline, forbidden):
        self.workspace, self.checks, self.deadline, self.forbidden = workspace, checks, deadline, forbidden
        self.handles = []

    def budget(self):
        require(time.monotonic() < self.deadline, 'E_BUDGET')

    def close(self):
        failures = []
        for store in reversed(self.handles):
            try:
                store.close()
            except Exception as exc:
                failures.append(type(exc).__name__)
        require(not failures, 'E_UNRESOLVED')

    def mark(self, name, **detail):
        self.budget()
        self.checks[name] = {'status': 'PASS', **detail}

    def new(self, cls=ControlStore, observer=None):
        self.budget()
        schema = 'id_' + uuid.uuid4().hex
        store = cls(schema, self.workspace / schema, create=True, observer=observer)
        self.handles.append(store)
        return store

    def identity(self, store, action):
        with store.unit(write=True):
            return action()

    def users(self, store, names=('admin', 'owner', 'runner', 'viewer', 'foreign')):
        identity = store.identity
        self.identity(store, lambda: identity.bootstrap('admin', PASSWORD))
        tokens = {}
        for name in names:
            if name != 'admin':
                self.identity(store, lambda n=name: identity.create_account(tokens['admin'], n, PASSWORD))
            first = self.identity(store, lambda n=name: identity.login(n, PASSWORD, access_ms=1800000))
            self.forbidden.extend(t.encode() for t in first.values())
            with store.unit(first['access'], restricted=True, write=True):
                identity.change_password(first['access'], PASSWORD, NEW_PASSWORD)
            pair = self.identity(store, lambda n=name: identity.login(n, NEW_PASSWORD, access_ms=1800000))
            self.forbidden.extend(t.encode() for t in pair.values())
            tokens[name] = pair['access']
        return tokens

    def seed(self, store, tokens):
        """Trusted synthetic bootstrap catalog, not an exposed registration API."""
        self.identity(store, lambda: store.identity.create_project(tokens['admin'], 'projectA', 'owner'))
        self.identity(store, lambda: store.identity.create_project(tokens['admin'], 'projectB', 'foreign'))
        for user, role in (('runner', 'Runner'), ('viewer', 'Viewer')):
            self.identity(store, lambda u=user, r=role: store.identity.membership(tokens['admin'], 'projectA', u, r))
        config = {'maxQueued': 20, 'maxConcurrent': 2, 'maxAttempts': 2, 'leaseSeconds': 30,
                  'runSeconds': 30, 'enabled': True, 'sourceIds': ['safeSource'], 'outboundProviders': []}
        ref = store.blobs.put(b'Approved synthetic source for S2 policy tests.\n')
        ports = []
        for port in ('local_host', 'openai', 'anthropic'):
            ports.append({'port': port, 'route_selector': 'fixtureRoute', 'model_selector': 'fixtureModel',
                          'enrollment_selector': 'fixtureEnrollment', 'response_models': ['fixtureModel'],
                          'require_model_echo': True})
        with store.unit(write=True):
            for project in ('projectA', 'projectB'):
                store.conn.execute('INSERT INTO rt_projects VALUES(%s,2,2,true)', (project,))
                store.conn.execute('INSERT INTO rt_configs VALUES(%s,2,2,%s)', (project, Jsonb(config)))
                store.conn.execute('INSERT INTO rt_sources VALUES(%s,%s,%s,%s,%s,%s,%s)',
                    (project, 'catalogFixture', 'safeSource', Jsonb(ref), 'safe_source', 'synthetic-v1', Jsonb({'origin': 'registered_operator_bytes'})))
                store.conn.execute('INSERT INTO ra1_source_approvals VALUES(%s,%s,%s,%s,%s,%s)',
                    (project, 'safeSource', ref['sha256'], ref['byteLength'], 'synthetic-v1', DERIVATION))
                for port in ports:
                    store.conn.execute('INSERT INTO ra1_capabilities VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                        (project, port['port'], port['route_selector'], port['model_selector'], port['enrollment_selector'],
                         Jsonb(port['response_models']), port['require_model_echo'], DERIVATION))
        return {'mode': 'authored_fixture', 'network': 'disabled', 'enabled': True, 'base_policy_version': 2,
                'source_ids': ['safeSource'], 'ports': ports,
                'budget': {'input_bound': 100, 'output_bound': 100, 'attempt_seconds': 60,
                           'max_invocations': 1, 'max_submissions': 1, 'max_response_bytes': 65536},
                'derivation_profile': DERIVATION}

    def request(self, op, params):
        return canonical({'version': VERSION, 'operation': op, 'params': params})

    def stats(self, s):
        self.budget()
        return [s.conn.execute('SELECT nonce FROM rt_control').fetchone()['nonce']] + [
            s.conn.execute('SELECT count(*) AS n FROM ' + table).fetchone()['n'] for table in
            ('ra1_gateways', 'ra1_gateway_credentials', 'ra1_policies', 'ra1_policy_heads', 'rt_assessments', 'rt_reports')]

    def bad(self, management, token, op, params, code):
        before = self.stats(management.store)
        response = management.dispatch_authority(token, self.request(op, params))
        require(response == {'version': VERSION, 'operation': op, 'ok': False, 'error': {'code': code}})
        require(self.stats(management.store) == before)

    def denial(self, action, codes):
        try:
            result = action()
        except (Error, Denied) as exc:
            require(exc.code in codes)
        else:
            if hasattr(result, 'close'):
                result.close()
            raise AssertionError('Expected S2 denial')

    def run(self):
        s = self.new()
        management = Management(s)
        t = self.users(s)
        policy = self.seed(s, t)
        self.denial(lambda: RA1Store(s.schema, s.root), {'E_UNRESOLVED'})
        self.denial(lambda: Store(s.schema, s.root), {'E_VERSION'})
        old = self.new(RA1Store)
        self.denial(lambda: ControlStore(old.schema, old.root), {'E_UNRESOLVED'})
        with old.unit():
            pass
        self.mark('C01_profile_isolation', profile=PROFILE, schema=s.schema, crossProfileOpensDenied=True)

        from runtime_ra1.storage import ROOT
        specimens = strict_json((ROOT / 'docs/ra1-design/request-specimens.json').read_bytes())
        for case in specimens['cases']:
            raw = bytes.fromhex(case['rawHex']) if 'rawHex' in case else case['raw'].encode() if 'raw' in case else canonical(case['request'])
            if 'padTo' in case:
                raw += b' ' * (case['padTo'] - len(raw))
            try:
                decode(raw)
            except Error:
                accepted = False
            else:
                accepted = True
            require(accepted == case['expectedAccepted'])
        invalid = management.dispatch_authority(t['admin'], b'{"operation":"credential-canary"}')
        require(invalid == {'version': VERSION, 'operation': None, 'ok': False, 'error': {'code': 'E_VERSION'}})
        unsupported = self.request('reasoning_admit', {'project': 'projectA', 'run_id': 'runA',
            'attempt_id': 'attemptA', 'fixture_id': 'fixtureA', 'key': 'keyA'})
        require(management.dispatch_authority(t['admin'], unsupported)['operation'] is None)
        self.mark('C02_wire_boundary', specimens=len(specimens['cases']), unimplementedOperationDenied=True)

        enroll = {'gateway_id': 'gatewayA', 'projects': ['projectA']}
        for user in ('owner', 'runner', 'viewer', 'foreign'):
            self.bad(management, t[user], 'gateway_enroll', enroll, 'E_DENIED')
        self.bad(management, None, 'gateway_enroll', enroll, 'E_AUTH')
        self.bad(management, 's.' + 'x' * 43, 'gateway_enroll', enroll, 'E_AUTH')
        self.bad(management, t['admin'], 'gateway_enroll', dict(enroll, projects=['missingProject']), 'E_DENIED')
        self.mark('C03_management_audiences', deniedRoles=4, noneServiceAndMissingProjectDenied=True)

        response = management.dispatch_authority(t['admin'], self.request('gateway_enroll', enroll))
        require(response['ok'])
        gateway = response['result']['credential']
        self.forbidden.append(gateway.encode())
        require(set(response['result']) == {'gateway_id', 'epoch', 'credential'} and response['result']['epoch'] == 1)
        row = s.conn.execute('SELECT * FROM ra1_gateway_credentials').fetchone()
        require(row['digest'] == token_digest(gateway, 'g') and gateway not in json.dumps(row, default=str))
        self.bad(management, t['admin'], 'gateway_enroll', enroll, 'E_CONFLICT')
        require(s.conn.execute('SELECT count(*) AS n FROM rt_services').fetchone()['n'] == 0)
        self.mark('C04_gateway_enroll', digestOnlyStored=True, noLegacyServiceAudience=True, duplicateDenied=True)

        params = {'project': 'projectA', 'expected_config': 2, 'expected_ra_policy': 0, 'policy': policy}
        for user in ('runner', 'viewer', 'foreign'):
            self.bad(management, t[user], 'policy_set', params, 'E_DENIED')
        result = management.dispatch_authority(t['owner'], self.request('policy_set', params))
        require(result['ok'] and result['result'] == {'project': 'projectA', 'ra_policy_version': 1})
        stored = s.conn.execute('SELECT * FROM ra1_policies').fetchone()
        require(stored['payload'] == policy and stored['digest'] == digest(policy)
                and (stored['base_config'], stored['base_policy']) == (2, 2))
        self.mark('C05_owner_policy', ports=3, immutableVersion=1, baseVersions=[2, 2])

        for change, code in [
            (lambda p: p.update(source_ids=['notApproved']), 'E_DENIED'),
            (lambda p: p['ports'][0].update(route_selector='inventedRoute'), 'E_DENIED'),
            (lambda p: p['ports'][0].update(model_selector='inventedModel'), 'E_DENIED'),
            (lambda p: p['ports'][0].update(response_models=['inventedEcho']), 'E_DENIED'),
            (lambda p: p['ports'][0].update(require_model_echo=False), 'E_DENIED'),
            (lambda p: p.update(base_policy_version=3), 'E_STALE'),
            (lambda p: p.update(network='enabled'), 'E_INPUT'),
            (lambda p: p['budget'].update(input_bound=100.0), 'E_INPUT'),
        ]:
            modified = deepcopy(policy); change(modified)
            self.bad(management, t['owner'], 'policy_set', dict(params, expected_ra_policy=1, policy=modified), code)
        self.mark('C06_policy_cannot_self_authorize', negativeVariants=8)

        def racing_policy():
            store = ControlStore(s.schema, s.root)
            try:
                return Management(store).dispatch_authority(t['owner'], self.request('policy_set', dict(params, expected_ra_policy=1)))
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: racing_policy(), range(2)))
        require(sum(r['ok'] for r in results) == 1 and
                [r['error']['code'] for r in results if not r['ok']] == ['E_STALE'])
        require(s.conn.execute('SELECT count(*) AS n FROM ra1_policies').fetchone()['n'] == 2)
        require(s.conn.execute('SELECT payload FROM ra1_policies WHERE version=1').fetchone()['payload'] == policy)
        self.mark('C07_policy_CAS_race', independentConnections=2, versionsAdded=1, staleLosers=1)

        def auth(credential=gateway, project='projectA'):
            with management.gateway_unit(credential, project) as (actor, config):
                require(actor['id'] == 'gatewayA' and config['config_version'] == 2)
        before = self.stats(s)
        auth()
        for wrong in (t['owner'], 's.' + 'x' * 43, 'g.' + 'x' * 43):
            self.denial(lambda value=wrong: auth(value), {'E_AUTH'})
        self.denial(lambda: auth(project='projectB'), {'E_AUTH'})
        require(self.stats(s) == before)
        self.mark('C08_gateway_audience_scope', validCurrentRead=True, wrongAudienceAndProjectDenied=True, noWitnessDelta=True)

        child = subprocess.run([sys.executable, '-B', '-m', 'spikes.p4d_ra1_s2.reopen'],
            input=json.dumps({'schema': s.schema, 'root': str(s.root), 'credential': gateway, 'project': 'projectA'}),
            capture_output=True, text=True, timeout=min(25, max(0.1, self.deadline - time.monotonic())))
        require(child.returncode == 0 and json.loads(child.stdout) == {'gateway': 'gatewayA', 'epoch': 1})
        self.mark('C09_private_fresh_process', secretPassedViaOwnedStdinOnly=True, safeReplyOnly=True)

        self.bad(management, t['admin'], 'gateway_revoke', {'gateway_id': 'gatewayA', 'expected_epoch': 2}, 'E_STALE')
        revoked = management.dispatch_authority(t['admin'], self.request('gateway_revoke', {'gateway_id': 'gatewayA', 'expected_epoch': 1}))
        require(revoked['ok'] and revoked['result']['epoch'] == 2 and not revoked['result']['enabled'])
        self.denial(auth, {'E_AUTH'})
        self.bad(management, t['admin'], 'gateway_revoke', {'gateway_id': 'gatewayA', 'expected_epoch': 1}, 'E_STALE')
        self.mark('C10_revoke_epoch', oldCredentialDenied=True, noReissueOrStaleMutation=True)

        enroll2 = {'gateway_id': 'gatewayB', 'projects': ['projectA']}
        second = management.dispatch_authority(t['admin'], self.request('gateway_enroll', enroll2))['result']['credential']
        self.forbidden.append(second.encode())
        with s.unit(write=True):
            s.conn.execute("UPDATE ra1_gateway_credentials SET expires=clock_timestamp()+interval '300 milliseconds' WHERE gateway='gatewayB'")
        before = self.stats(s)
        def expire():
            with management.gateway_unit(second, 'projectA'):
                s.conn.execute('SELECT pg_sleep(0.4)')
        self.denial(expire, {'E_STALE'})
        require(self.stats(s) == before)
        self.denial(lambda: self._gateway_read(management, second), {'E_AUTH'})
        with s.unit(write=True):
            s.conn.execute("UPDATE ra1_gateway_credentials SET expires=clock_timestamp()+interval '30 minutes' WHERE gateway='gatewayB'")
        self.mark('C11_gateway_DB_clock', finalExpiryDenied=True, entryExpiryDenied=True, noWitnessDelta=True)

        with s.unit(write=True):
            s.conn.execute("UPDATE rt_sources SET classification='restricted' WHERE project='projectA'")
        self.denial(lambda: self._gateway_read(management, second), {'E_DENIED'})
        self.bad(management, t['owner'], 'policy_set', dict(params, expected_ra_policy=2), 'E_DENIED')
        with s.unit(write=True):
            s.conn.execute("UPDATE rt_sources SET classification='safe_source' WHERE project='projectA'")
            s.conn.execute("UPDATE rt_projects SET enabled=false WHERE project='projectA'")
        self.denial(lambda: self._gateway_read(management, second), {'E_DENIED'})
        with s.unit(write=True):
            s.conn.execute("UPDATE rt_projects SET enabled=true,policy_version=3 WHERE project='projectA'")
        self.denial(lambda: self._gateway_read(management, second), {'E_DENIED'})
        with s.unit(write=True):
            s.conn.execute("UPDATE rt_projects SET policy_version=2 WHERE project='projectA'")
        self._gateway_read(management, second)
        with s.unit(write=True):
            s.conn.execute("UPDATE projects SET enabled=false WHERE id='projectA'")
        before = self.stats(s)
        self.denial(lambda: self._gateway_read(management, second), {'E_DENIED'})
        require(self.stats(s) == before)
        with s.unit(write=True):
            s.conn.execute("UPDATE projects SET enabled=true WHERE id='projectA'")
        self.mark('C12_current_source_config', restrictedSourceDisabledProjectAndStaleParentDenied=True,
                  identityOnlyProjectDisableDenied=True, mutationsAreTrustedNegativeFixtures=True)

        self.identity(s, lambda: s.identity.membership(t['admin'], 'projectA', 'foreign', 'Owner'))
        self.bad(management, t['owner'], 'policy_set', dict(params, expected_ra_policy=2), 'E_DENIED')
        self.identity(s, lambda: s.identity.membership(t['admin'], 'projectA', 'owner', 'Owner'))
        self.identity(s, lambda: s.identity.account_flag(t['admin'], 'runner', 'enabled', False))
        self.bad(management, t['runner'], 'gateway_enroll', {'gateway_id': 'disabledRunner', 'projects': ['projectA']}, 'E_AUTH')
        self.mark('C13_live_user_authority', ownershipTransferAndDisabledAccountDenied=True)

        for stage in ('metadata_written', 'blobs_created'):
            schema = 'id_' + uuid.uuid4().hex; root = self.workspace / schema
            def fault(actual, chosen=stage):
                if actual == chosen:
                    raise RuntimeError('S2_CONTROL_BOOTSTRAP_FAULT')
            try:
                ControlStore(schema, root, create=True, observer=fault)
            except RuntimeError:
                pass
            else:
                raise AssertionError('Fault not reached')
            self.denial(lambda: ControlStore(schema, root), {'E_UNRESOLVED'})
            self.denial(lambda: RA1Store(schema, root), {'E_UNRESOLVED'})
        self.mark('C14_partial_control_bootstrap', faults=2, bothProfilesRejectQuarantine=True)

        broken = self.new()
        try:
            with broken.unit(write=True):
                broken.conn.execute('ALTER TABLE ra1_gateways DROP CONSTRAINT ra1_gateways_epoch_check')
        except Error as exc:
            require(exc.code == 'E_INTEGRITY')
        else:
            raise AssertionError('Constraint removal must rollback')
        with broken.unit():
            pass
        self.mark('C15_constraint_guard', accidentalConstraintDropRolledBack=True)

        doomed = self.new()
        admin = self.users(doomed, ('admin',))['admin']
        with doomed.unit(write=True):
            doomed.identity.create_project(admin, 'expiryProject', 'admin')
            config = {'maxQueued': 1, 'maxConcurrent': 1, 'maxAttempts': 1, 'leaseSeconds': 5,
                      'runSeconds': 5, 'enabled': True, 'sourceIds': [], 'outboundProviders': []}
            doomed.conn.execute("INSERT INTO rt_projects VALUES('expiryProject',1,1,true)")
            doomed.conn.execute("INSERT INTO rt_configs VALUES('expiryProject',1,1,%s)", (Jsonb(config),))
        doomed.conn.execute("UPDATE access_tokens SET expires=clock_timestamp()+interval '300 milliseconds' WHERE digest=%s", (token_digest(admin, 'a'),))
        def delay(stage):
            if stage == 'authority_witness_written':
                doomed.conn.execute('SELECT pg_sleep(0.4)')
        doomed.observer = delay
        failed = Management(doomed).dispatch_authority(admin, self.request('gateway_enroll', {'gateway_id': 'expiryGateway', 'projects': ['expiryProject']}))
        doomed.observer = None
        require(not failed['ok'] and failed['error']['code'] == 'E_AUTH')
        require(doomed.conn.execute('SELECT count(*) AS n FROM ra1_gateways').fetchone()['n'] == 0)
        def read_doomed():
            with doomed.unit():
                raise AssertionError('Must deny unresolved witness')
        self.denial(read_doomed, {'E_UNRESOLVED'})
        self.mark('C16_user_expiry_commit_fence', zeroNewGateway=True, uncertainNamespace=doomed.schema,
                  mismatchRetainedWithoutRepair=True)
        import psycopg
        for error, code in ((OSError('S2_PRIVATE_PATH_CANARY'), 'E_DEPENDENCY'),
                            (psycopg.errors.CheckViolation('S2_PRIVATE_SQL_CANARY'), 'E_INTEGRITY')):
            faulted = self.new()
            administrator = self.users(faulted, ('admin',))['admin']
            with faulted.unit(write=True):
                faulted.identity.create_project(administrator, 'faultProject', 'admin')
                faulted.conn.execute("INSERT INTO rt_projects VALUES('faultProject',1,1,true)")
                faulted.conn.execute("INSERT INTO rt_configs VALUES('faultProject',1,1,%s)", (Jsonb(config),))
            def io_failure(stage, injected=error):
                if stage == 'authority_witness_written':
                    raise injected
            faulted.observer = io_failure
            response = Management(faulted).dispatch_authority(administrator, self.request('gateway_enroll',
                {'gateway_id': 'failedGateway', 'projects': ['faultProject']}))
            faulted.observer = None
            require(response == {'version': VERSION, 'operation': 'gateway_enroll', 'ok': False, 'error': {'code': code}})
            require(faulted.conn.execute('SELECT count(*) AS n FROM ra1_gateways').fetchone()['n'] == 0)
            self.denial(lambda: ControlStore(faulted.schema, faulted.root), {'E_UNRESOLVED'})
        self.mark('C17_safe_dependency_errors', variants=2, noCredentialOrDiagnosticReply=True,
                  SQLRollbackAndWitnessUncertaintyRetained=True)
        return {'actualManagementGroups': 17, 'fullRA1AcceptanceCases': 0, 'fullRA1CasesNotRun': 27,
                'qaModelInvocations': 0, 'legacyApplicationDispatches': 0}

    @staticmethod
    def _gateway_read(management, credential):
        with management.gateway_unit(credential, 'projectA'):
            pass
