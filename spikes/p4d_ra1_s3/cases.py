"""Actual admission transactions. Assignment is seeded; no ordinary worker pipeline."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import json
import runpy
import subprocess
import sys
from threading import Barrier
import time
from types import SimpleNamespace
import uuid

from runtime_candidate.application import Application, DEFAULT_CONFIG
from runtime_candidate.common import canonical, digest, require, strict_json
from runtime_candidate.storage import Jsonb, token_digest
from runtime_ra1.storage import RA1Store
from runtime_ra1.control_storage import ControlStore
from runtime_ra1.intent_storage import IntentStore, PROFILE
from runtime_ra1.admission import Admission
from runtime_ra1.management import Management
from runtime_ra1.wire import VERSION
from spikes.p4d_ra1_s2.cases import Cases as ExistingCases, DERIVATION

ROOT = Path(__file__).resolve().parents[2]


class Cases(ExistingCases):
    def new(self, cls=IntentStore, observer=None):
        return super().new(cls, observer)

    def setup(self):
        s = self.new()
        tokens = self.users(s)
        facade = SimpleNamespace(store=s, conn=s.conn, identity=s.identity, blobs=s.blobs,
                                 _cleanup_valid=Application._cleanup_valid)
        f = runpy.run_path(str(ROOT / 'docs/ra1-design/corpus_probe.py'))['build']()
        Application._management(facade, 'project_create', tokens['admin'], {'project': 'ra1Project', 'owner': 'owner'})
        for user, role in (('viewer', 'Viewer'), ('runner', 'Runner')):
            self.identity(s, lambda u=user, r=role: s.identity.membership(tokens['admin'], 'ra1Project', u, r))
        registered = Application.register_snapshot(facade, 'ra1Project', 'ra1Snapshot', 'repo_task',
            f['projected']['bundle'], sources=f['sources'], mode='imported')
        safe_ids = sorted(a['id'] for a in f['job']['artifacts'])
        configured = Application._management(facade, 'project_configure', tokens['admin'],
            {'project': 'ra1Project', 'expected_config': 1, 'config': dict(DEFAULT_CONFIG, sourceIds=safe_ids)})
        require(configured == {'configVersion': 2, 'policyVersion': 2})
        grant = Application._management(facade, 'grant_issue', tokens['owner'],
            {'project': 'ra1Project', 'expected_config': 2, 'actions': ['start', 'cancel']})['grant']
        intake = Application._command(facade, 'intake_snapshot', tokens['owner'], {'project': 'ra1Project',
            'expected_config': 2, 'key': 'intakeKey', 'snapshot_ref': 'ra1Snapshot', 'kind': 'repo_task',
            'candidate_digest': registered['candidateDigest'], 'input_digest': registered['inputDigest']})
        Application._command(facade, 'run_start', tokens['owner'], {'project': 'ra1Project', 'run_id': 'ra1Run',
            'expected_config': 2, 'grant': grant, 'key': 'startKey', 'intake_id': intake['intakeId']})
        services = {}
        for name, kind in (('workerA', 'worker'), ('collectorA', 'collector'), ('assessorA', 'assessor')):
            services[name] = Application._management(facade, 'service_enroll', tokens['admin'],
                {'service': name, 'kind': kind, 'projects': ['ra1Project']})['credential']
            self.forbidden.append(services[name].encode())
        assignment, effect = uuid.uuid4().hex, uuid.uuid4().hex
        lease = s.issue_token('l'); self.forbidden.append(lease.encode())
        with s.unit(write=True):
            # Explicitly seeded assignment; not a claim/admit/worker execution proof.
            s.conn.execute('''UPDATE rt_runs SET state='collecting',assignment=%s,fence=1,worker='workerA',worker_epoch=1,
                lease_hash=%s,lease_expires=clock_timestamp()+interval '5 minutes',
                run_deadline=clock_timestamp()+interval '5 minutes',effect_nonce=%s,effect_state='admitted'
                WHERE project='ra1Project' AND id='ra1Run' ''', (assignment, token_digest(lease, 'l'), effect))
        with s.unit(services['collectorA'], kind='collector', project='ra1Project', write=True) as (actor, deadlines):
            run = s.run('ra1Project', 'ra1Run'); s.current_work(run, deadlines)
            collector = Application._collect_or_assess(facade, 'collector_record', actor,
                {'project': 'ra1Project', 'run_id': 'ra1Run', 'execution': f['collector'],
                 'cleanup': {'noExecutionRequired': True, 'mode': 'imported'}}, run, s.snapshot('ra1Project', 'ra1Snapshot'))
        port = {'port': 'openai', 'route_selector': 'fixtureRoute', 'model_selector': 'fixtureModel',
                'enrollment_selector': 'fixtureEnrollment', 'response_models': ['fixtureModel'], 'require_model_echo': True}
        with s.unit(write=True):
            s.conn.execute('INSERT INTO ra1_capabilities VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                ('ra1Project', 'openai', 'fixtureRoute', 'fixtureModel', 'fixtureEnrollment',
                 Jsonb(port['response_models']), True, DERIVATION))
            for aid in safe_ids:
                raw, _, revision = f['sources'][aid]
                from runtime_candidate.common import sha
                s.conn.execute('INSERT INTO ra1_source_approvals VALUES(%s,%s,%s,%s,%s,%s)',
                    ('ra1Project', aid, sha(raw), len(raw), revision, DERIVATION))
        policy = {'mode': 'authored_fixture', 'network': 'disabled', 'enabled': True, 'base_policy_version': 2,
                  'source_ids': safe_ids, 'ports': [port], 'budget': {'input_bound': 100, 'output_bound': 100,
                  'attempt_seconds': 60, 'max_invocations': 1, 'max_submissions': 1, 'max_response_bytes': 65536},
                  'derivation_profile': DERIVATION}
        management = Management(s)
        configured = management.dispatch_authority(tokens['owner'], self.request('policy_set',
            {'project': 'ra1Project', 'expected_config': 2, 'expected_ra_policy': 0, 'policy': policy}))
        require(configured['ok'])
        enrolled = management.dispatch_authority(tokens['admin'], self.request('gateway_enroll',
            {'gateway_id': 'gatewayA', 'projects': ['ra1Project']}))
        require(enrolled['ok']); credential = enrolled['result']['credential']; self.forbidden.append(credential.encode())
        catalog = {'port': 'openai', 'portDescriptor': port, 'job': f['job'], 'jobDigest': digest(f['job']),
                   'rawRecordSha256': f['collector']['rawRecordSha256'], 'expectedBundleDigest': registered['inputDigest'],
                   'assessor': 'assessorA', 'reservation': [10, 20]}
        from runtime_candidate.blobs import descriptor
        from spikes.p4d_rc1.contracts import response_contract
        manifest = [{'artifactId': aid, 'revision': revision, 'sha256': descriptor(raw)['sha256'],
            'bytes': len(raw), 'classification': 'safe' if aid in safe_ids else 'restricted',
            'lineageIds': [] if aid in safe_ids else safe_ids}
            for aid, (raw, _, revision) in sorted(f['sources'].items())]
        proof = {'version': 'ra1-closed-authored-derivation-1.0.0', 'project': 'ra1Project', 'snapshot': 'ra1Snapshot',
            'target': f['target'], 'sourceManifest': manifest, 'rawRecordSha256': catalog['rawRecordSha256'],
            'jobDigest': catalog['jobDigest'], 'responseContractDigest': digest(response_contract(f['job'])),
            'fieldOrigins': {key: ('approved_safe_source_bytes' if key == 'artifacts' else 'approved_requirement_fields'
                if key == 'selectedCriteria' else 'closed_authored_outcomes' if key == 'observations'
                else 'closed_authored_frame_or_profile') for key in f['job']}, 'derivationProfile': DERIVATION}
        catalog['derivationDigest'] = digest(proof)
        with s.unit(write=True):
            s.conn.execute('INSERT INTO ra1_fixture_catalog VALUES(%s,%s,%s,%s)',
                           ('ra1Project', 'ra1Fixture', Jsonb(catalog), digest(catalog)))
            s.conn.execute('INSERT INTO ra1_derivation_registry VALUES(%s,%s,%s,%s)',
                           ('ra1Project', 'ra1Fixture', Jsonb(proof), digest(proof)))
            # Capacity is independently preprovisioned; no request creates/refills it.
            s.conn.execute('INSERT INTO ra1_budget_accounts(project,run_id,policy_version,input_capacity,output_capacity) VALUES(%s,%s,1,30,40)',
                           ('ra1Project', 'ra1Run'))
        service = Admission(s)
        body = {'project': 'ra1Project', 'run_id': 'ra1Run', 'attempt_id': 'attemptA', 'fixture_id': 'ra1Fixture', 'key': 'admitKey'}
        return SimpleNamespace(s=s, service=service, receiver=service.new_receiver(), credential=credential,
            body=body, f=f, catalog=catalog, proof=proof, tokens=tokens, facade=facade, grant=grant, collector=collector)

    def stats(self, s):
        self.budget()
        account = s.conn.execute('SELECT input_reserved,output_reserved FROM ra1_budget_accounts').fetchone()
        return [s.conn.execute('SELECT nonce FROM rt_control').fetchone()['nonce'],
            s.conn.execute('SELECT count(*) AS n FROM ra1_attempts').fetchone()['n'],
            s.conn.execute('SELECT count(*) AS n FROM ra1_private_receipts').fetchone()['n'],
            account['input_reserved'] if account else None, account['output_reserved'] if account else None,
            s.conn.execute('SELECT count(*) AS n FROM rt_assessments').fetchone()['n'],
            s.conn.execute('SELECT count(*) AS n FROM rt_reports').fetchone()['n']]

    def admit(self, c, body=None, receiver=True):
        return c.service.dispatch_authority(c.credential, self.request('reasoning_admit', body or c.body),
            receiver=c.receiver if receiver is True else receiver)

    def no_effect(self, c, code, *, body=None, receiver=True):
        before = self.stats(c.s)
        result = self.admit(c, body, receiver)
        require(not result['ok'] and result['error']['code'] == code)
        require(self.stats(c.s) == before)

    def read(self, c, credential=None):
        return c.service.dispatch_authority(credential or c.credential, self.request('reasoning_read',
            {k: c.body[k] for k in ('project', 'run_id', 'attempt_id')}))

    def run(self):
        c = self.setup(); s = c.s
        self.denial(lambda: RA1Store(s.schema, s.root), {'E_UNRESOLVED'})
        self.denial(lambda: ControlStore(s.schema, s.root), {'E_UNRESOLVED'})
        old = self.new(ControlStore)
        self.denial(lambda: IntentStore(old.schema, old.root), {'E_UNRESOLVED'})
        require(c.collector['executionDigest'] != c.catalog['rawRecordSha256'])
        self.mark('A01_profile_and_corpus', profile=PROFILE, configuration=[2, 2],
                  seededAssignment=True, collectorMethodWithRealCredential=True, ordinaryDispatch=False)

        self.no_effect(c, 'E_DENIED', receiver=None)
        self.no_effect(c, 'E_DENIED', receiver=[])
        other_service = Admission(s)
        self.no_effect(c, 'E_DENIED', receiver=other_service.new_receiver())
        self.no_effect(c, 'E_INPUT', body=dict(c.body, owner='callerChosen'))
        self.mark('A02_original_owner_context', absentUnhashableForeignAndBodyOwnerDenied=True)

        for changes, code in [({'work_accepted': False}, 'E_INTEGRITY'), ({'fence': 2}, 'E_INTEGRITY')]:
            before = s.conn.execute('SELECT * FROM rt_executions').fetchone()
            with s.unit(write=True):
                from psycopg import sql
                for field, value in changes.items():
                    s.conn.execute(sql.SQL('UPDATE rt_executions SET {}=%s').format(sql.Identifier(field)), (value,))
            self.no_effect(c, code)
            with s.unit(write=True):
                for field in changes:
                    s.conn.execute(sql.SQL('UPDATE rt_executions SET {}=%s').format(sql.Identifier(field)), (before[field],))
        self.mark('A03_collector_binding', acceptedFlagAndFenceRequired=True)
        altered_proof = deepcopy(c.proof)
        altered_proof['sourceManifest'][-1]['lineageIds'] = []
        altered_catalog = dict(c.catalog, derivationDigest=digest(altered_proof))
        with s.unit(write=True):
            s.conn.execute('UPDATE ra1_derivation_registry SET payload=%s,digest=%s', (Jsonb(altered_proof), digest(altered_proof)))
            s.conn.execute('UPDATE ra1_fixture_catalog SET payload=%s,digest=%s', (Jsonb(altered_catalog), digest(altered_catalog)))
        self.no_effect(c, 'E_DENIED')
        with s.unit(write=True):
            s.conn.execute('UPDATE ra1_derivation_registry SET payload=%s,digest=%s', (Jsonb(c.proof), digest(c.proof)))
            s.conn.execute('UPDATE ra1_fixture_catalog SET payload=%s,digest=%s', (Jsonb(c.catalog), digest(c.catalog)))
        floating_proof = deepcopy(c.proof)
        floating_proof['target']['projectConfigVersion'] = 2.0
        with s.unit(write=True):
            s.conn.execute('UPDATE ra1_derivation_registry SET payload=%s', (Jsonb(floating_proof),))
        self.no_effect(c, 'E_DENIED')
        with s.unit(write=True):
            s.conn.execute('UPDATE ra1_derivation_registry SET payload=%s', (Jsonb(c.proof),))
        old_ref = s.conn.execute("SELECT ref FROM rt_sources WHERE id='vf1-execution-record'").fetchone()['ref']
        record = deepcopy(c.f['record']); record['inputHashes']['case/head/api.py'] = '0' * 64
        raw = canonical(record); ref = s.blobs.put(raw)
        from runtime_candidate.common import sha
        altered_catalog = dict(c.catalog, rawRecordSha256=sha(raw))
        with s.unit(write=True):
            s.conn.execute("UPDATE rt_sources SET ref=%s WHERE id='vf1-execution-record'", (Jsonb(ref),))
            s.conn.execute('UPDATE ra1_fixture_catalog SET payload=%s,digest=%s', (Jsonb(altered_catalog), digest(altered_catalog)))
        self.no_effect(c, 'E_INTEGRITY')
        with s.unit(write=True):
            s.conn.execute("UPDATE rt_sources SET ref=%s WHERE id='vf1-execution-record'", (Jsonb(old_ref),))
            s.conn.execute('UPDATE ra1_fixture_catalog SET payload=%s,digest=%s', (Jsonb(c.catalog), digest(c.catalog)))

        for statement, restore in [
            ("UPDATE rt_runs SET cancel_requested=true", "UPDATE rt_runs SET cancel_requested=false"),
            ("UPDATE rt_services SET enabled=false WHERE id='workerA'", "UPDATE rt_services SET enabled=true WHERE id='workerA'"),
            ("UPDATE rt_grants SET revoked=true", "UPDATE rt_grants SET revoked=false"),
            ("UPDATE projects SET enabled=false WHERE id='ra1Project'", "UPDATE projects SET enabled=true WHERE id='ra1Project'"),
        ]:
            with s.unit(write=True): s.conn.execute(statement)
            before = self.stats(s); response = self.admit(c)
            require(not response['ok'] and response['error']['code'] in ('E_STALE', 'E_DENIED'))
            require(self.stats(s) == before)
            with s.unit(write=True): s.conn.execute(restore)
        self.mark('A04_current_work', cancelWorkerGrantIdentityProjectDenialsNoEffects=True)

        with s.unit(write=True): s.conn.execute('UPDATE ra1_budget_accounts SET input_capacity=9')
        self.no_effect(c, 'E_BUDGET')
        with s.unit(write=True): s.conn.execute('UPDATE ra1_budget_accounts SET input_capacity=30')
        altered = dict(c.catalog, reservation=[101, 20])
        with s.unit(write=True): s.conn.execute('UPDATE ra1_fixture_catalog SET payload=%s,digest=%s', (Jsonb(altered), digest(altered)))
        self.no_effect(c, 'E_BUDGET')
        with s.unit(write=True): s.conn.execute('UPDATE ra1_fixture_catalog SET payload=%s,digest=%s', (Jsonb(c.catalog), digest(c.catalog)))
        self.mark('A05_independent_budget', insufficientAccountAndPolicyBoundDenied=True)

        before = self.stats(s); result = self.admit(c)
        require(result['ok'] and set(result['result']) == {'attempt_id', 'attempt_version', 'state', 'offerDigest'})
        after = self.stats(s); require(after[1:] == [1, 1, 10, 20, 0, 0] and after[0] != before[0])
        row = s.conn.execute('SELECT * FROM ra1_attempts').fetchone()
        require(row['owner'] == c.service._receivers[c.receiver] and row['intent_open']
                and row['binding']['collectorExecutionDigest'] != row['binding']['rawRecordSha256'])
        require(digest(strict_json(s.blobs.get(row['offer_ref']))) == result['result']['offerDigest'])
        self.mark('A06_atomic_intent', attempts=1, receipts=1, reserved=[10, 20], noAssessmentOrReport=True)

        require(self.admit(c, receiver=None) == result and self.stats(s) == after)
        self.no_effect(c, 'E_CONFLICT', body=dict(c.body, attempt_id='attemptB'))
        self.no_effect(c, 'E_CONFLICT', body=dict(c.body, key='anotherKey'))
        self.no_effect(c, 'E_CONFLICT', body=dict(c.body, attempt_id='attemptB', key='secondAttempt'))
        original = s.conn.execute('SELECT result FROM ra1_private_receipts').fetchone()['result']
        with s.unit(write=True):
            s.conn.execute('UPDATE ra1_private_receipts SET result=%s', (Jsonb(dict(original, offerDigest='0' * 64)),))
        self.no_effect(c, 'E_INTEGRITY')
        with s.unit(write=True): s.conn.execute('UPDATE ra1_private_receipts SET result=%s', (Jsonb(original),))
        with s.unit(write=True):
            s.conn.execute('UPDATE ra1_private_receipts SET result=%s', (Jsonb(dict(original, attempt_version=True)),))
        self.no_effect(c, 'E_INTEGRITY')
        with s.unit(write=True): s.conn.execute('UPDATE ra1_private_receipts SET result=%s', (Jsonb(original),))
        for statement, restore in [
            ("UPDATE rt_grants SET revoked=true", "UPDATE rt_grants SET revoked=false"),
            ("UPDATE accounts SET enabled=false WHERE id='owner'", "UPDATE accounts SET enabled=true WHERE id='owner'"),
            ("UPDATE rt_services SET enabled=false WHERE id='workerA'", "UPDATE rt_services SET enabled=true WHERE id='workerA'"),
            ("UPDATE rt_services SET enabled=false WHERE id='assessorA'", "UPDATE rt_services SET enabled=true WHERE id='assessorA'"),
        ]:
            with s.unit(write=True): s.conn.execute(statement)
            self.no_effect(c, 'E_DENIED')
            with s.unit(write=True): s.conn.execute(restore)
        after = self.stats(s)
        self.mark('A07_replay_and_run_binding', exactRetryReadOnly=True, changedBodyKeyAndAttemptDenied=True)

        with s.unit(write=True):
            s.conn.execute("UPDATE ra1_gateway_credentials SET expires=clock_timestamp()+interval '1 second'")
        before = self.stats(s)
        def pause(stage):
            if stage == 'before_read_time_check':
                s.conn.execute('SELECT pg_sleep(1.2)')
        c.service.observer = pause
        expired = self.admit(c, receiver=None)
        c.service.observer = None
        require(not expired['ok'] and expired['error']['code'] == 'E_STALE' and self.stats(s) == before)
        with s.unit(write=True):
            s.conn.execute("UPDATE ra1_gateway_credentials SET expires=clock_timestamp()+interval '30 minutes'")
            s.conn.execute("UPDATE access_tokens SET expires=clock_timestamp()+interval '1 second' WHERE digest=%s",
                           (token_digest(c.tokens['viewer'], 'a'),))
        before = self.stats(s)
        c.service.observer = pause
        expired_user = self.read(c, c.tokens['viewer'])
        c.service.observer = None
        require(not expired_user['ok'] and expired_user['error']['code'] == 'E_STALE' and self.stats(s) == before)
        with s.unit(write=True):
            s.conn.execute("UPDATE access_tokens SET expires=clock_timestamp()+interval '30 minutes' WHERE digest=%s",
                           (token_digest(c.tokens['viewer'], 'a'),))
        after = self.stats(s)
        self.mark('A15_read_replay_final_expiry', staleGatewayAndUserCredentialsDeniedAfterWitnessRead=True, nonceDelta=0)

        def race(context, same=False):
            barrier = Barrier(2); writes = []
            def one(index):
                store = IntentStore(context.s.schema, context.s.root,
                    observer=lambda stage: writes.append(stage) if stage == 'authority_witness_written' else None)
                try:
                    service = Admission(store, observer=lambda stage: barrier.wait(timeout=15) if stage == 'admit_read_plan' else None)
                    body = context.body if same else dict(context.body, attempt_id='race' + str(index), key='raceKey' + str(index))
                    return service.dispatch_authority(context.credential, self.request('reasoning_admit', body), receiver=service.new_receiver())
                finally:
                    store.close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                values = list(pool.map(one, range(2)))
            require(len(writes) == 1 and self.stats(context.s)[1:] == [1, 1, 10, 20, 0, 0])
            return values
        raced = self.setup(); outcomes = race(raced)
        require(sum(r['ok'] for r in outcomes) == 1 and [r['error']['code'] for r in outcomes if not r['ok']] == ['E_CONFLICT'])
        self.mark('A08_distinct_attempt_race', independentConnections=2, writes=1, allocations=1)
        duplicate = self.setup(); outcomes = race(duplicate, same=True)
        require(outcomes[0] == outcomes[1] and all(r['ok'] for r in outcomes))
        self.mark('A09_exact_replay_race', firstReadPlansBothEmpty=True, writes=1, exactReceipts=2,
                  ReplayOnlyPathNoNewWitness=True)

        owner_before = s.conn.execute('SELECT owner FROM ra1_attempts').fetchone()['owner']
        child = subprocess.run([sys.executable, '-B', '-m', 'spikes.p4d_ra1_s3.reopen'], input=json.dumps({
            'schema': s.schema, 'root': str(s.root), 'credential': c.credential, 'body': c.body}),
            capture_output=True, text=True, timeout=25)
        require(child.returncode == 0 and json.loads(child.stdout) == result)
        require(self.stats(s) == after and s.conn.execute('SELECT owner FROM ra1_attempts').fetchone()['owner'] == owner_before)
        self.mark('A10_process_loss_metadata', noReceiverRegeneration=True, noAllocationOrWitnessDelta=True)

        Application._command(c.facade, 'run_cancel', c.tokens['owner'], {'project': 'ra1Project', 'run_id': 'ra1Run',
            'grant': c.grant, 'expected_version': s.run('ra1Project', 'ra1Run')['version'], 'key': 'cancelKey'})
        before = self.stats(s)
        read = self.read(c); require(read['ok'] and read['result']['intentOpen'] and read['result']['fences']['cancelled'])
        require(self.admit(c, receiver=None) == result and self.stats(s) == before)
        self.mark('A11_cancel_preserves_uncertainty', intentOpen=True, reservationPreserved=True, safeReplayReadOnly=True)

        with s.unit(write=True): s.conn.execute("UPDATE ra1_gateways SET projects='[]'::jsonb")
        scope_view = self.read(c, c.tokens['viewer'])
        require(scope_view['ok'] and not scope_view['result']['fences']['authorityCurrent'])
        with s.unit(write=True): s.conn.execute("UPDATE ra1_gateways SET projects=%s", (Jsonb(['ra1Project']),))
        revoked = Management(s).dispatch_authority(c.tokens['admin'], self.request('gateway_revoke',
            {'gateway_id': 'gatewayA', 'expected_epoch': 1})); require(revoked['ok'])
        require(not self.read(c)['ok'])
        viewed = self.read(c, c.tokens['viewer']); require(viewed['ok'] and not viewed['result']['fences']['authorityCurrent'])
        require(not self.read(c, c.tokens['foreign'])['ok'])
        self.mark('A12_user_diagnostics', revokedGatewayDenied=True, currentViewerSeesHistory=True,
                  foreignUserDenied=True, noPrivateBytes=True)

        changed = self.setup()
        require(self.admit(changed)['ok'])
        old_attempt = changed.s.conn.execute('SELECT assignment,owner FROM ra1_attempts').fetchone()
        policy = changed.s.conn.execute('SELECT payload FROM ra1_policies WHERE version=1').fetchone()['payload']
        rotated = Management(changed.s).dispatch_authority(changed.tokens['owner'], self.request('policy_set',
            {'project': 'ra1Project', 'expected_config': 2, 'expected_ra_policy': 1, 'policy': policy}))
        require(rotated['ok'] and rotated['result']['ra_policy_version'] == 2)
        new_assignment, new_effect = uuid.uuid4().hex, uuid.uuid4().hex
        with changed.s.unit(write=True):
            changed.s.conn.execute('''UPDATE rt_runs SET assignment=%s,fence=2,effect_nonce=%s
                WHERE project='ra1Project' AND id='ra1Run' ''', (new_assignment, new_effect))
            changed.s.conn.execute('''INSERT INTO rt_executions SELECT project,run_id,%s,2,%s,record_ref,record_digest,
                cleanup,collector,work_accepted FROM rt_executions WHERE assignment=%s''',
                (new_assignment, new_effect, old_attempt['assignment']))
            changed.s.conn.execute('''INSERT INTO ra1_budget_accounts(project,run_id,policy_version,input_capacity,output_capacity)
                VALUES('ra1Project','ra1Run',2,30,40)''')
        before_budgets = changed.s.conn.execute('SELECT * FROM ra1_budget_accounts ORDER BY policy_version').fetchall()
        changed.receiver = changed.service.new_receiver()
        self.no_effect(changed, 'E_CONFLICT', body=dict(changed.body, attempt_id='newAssignmentAttempt', key='newAssignmentKey'))
        require(changed.s.conn.execute('SELECT * FROM ra1_budget_accounts ORDER BY policy_version').fetchall() == before_budgets)
        require(changed.s.conn.execute('SELECT assignment,owner FROM ra1_attempts').fetchone() == old_attempt)
        self.mark('A16_no_run_replacement', newAssignmentFencePolicyAndFundedAccountDenied=True,
                  bothAccountBalancesUnchanged=True, originalOwnerAndAssignmentRetained=True)

        expiring = self.setup()
        with expiring.s.unit(write=True):
            expiring.s.conn.execute("UPDATE rt_runs SET lease_expires=clock_timestamp()+interval '4 seconds'")
        seen = []
        def delay(stage):
            if stage == 'authority_witness_written':
                seen.append(stage); expiring.s.conn.execute('SELECT pg_sleep(4.1)')
        expiring.s.observer = delay
        response = self.admit(expiring); expiring.s.observer = None
        require(not response['ok'] and response['error']['code'] == 'E_STALE' and len(seen) == 1)
        require(self.stats(expiring.s)[1:] == [0, 0, 0, 0, 0, 0])
        self.denial(lambda: IntentStore(expiring.s.schema, expiring.s.root), {'E_UNRESOLVED'})
        self.mark('A13_final_commit_expiry', allSQLAdmissionEffectsRolledBack=True,
                  postWitnessMismatchRetained=True, schema=expiring.s.schema)

        request = self.request('reasoning_release_claim', {'project': 'ra1Project', 'run_id': 'ra1Run',
            'attempt_id': 'attemptA', 'expected_attempt_version': 1, 'key': 'releaseKey'})
        before = self.stats(s); denied = c.service.dispatch_authority(c.credential, request, receiver=c.receiver)
        require(not denied['ok'] and denied['operation'] is None and self.stats(s) == before)
        self.mark('A14_no_release_capability', unsupportedReleaseDenied=True, noContextBytesEmitted=True)
        return {'actualAdmissionGroups': 16, 'fullRA1AcceptanceCases': 0, 'fullRA1CasesNotRun': 27,
                'qaModelInvocations': 0, 'ordinaryWorkerDispatches': 0, 'seededAssignment': True,
                'collectorViaFrozenHelperUnderCredentialUnit': True}
