"""Actual fixed-sink copies, scoped authored runs; no model or full worker pipeline."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import pickle
import json
import subprocess
import sys
import uuid
from types import SimpleNamespace
from contextlib import contextmanager
from threading import Event, get_ident

from runtime_candidate.application import Application
from runtime_candidate.common import canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Jsonb, token_digest
from runtime_candidate.execution_projection import project
from runtime_ra1.intent_storage import IntentStore
from runtime_ra1.release_storage import ReleaseStore, PROFILE
from runtime_ra1.release import Release, _Capability
from runtime_ra1.management import Management
from spikes.vf1.run_vf1 import build_job, OMITTED
from spikes.p4d_rc1.corpus import authored_response
from spikes.p4d_rc1.contracts import response_contract
from spikes.p4d_ra1_s3.cases import Cases as PreviousCases


class Cases(PreviousCases):
    def new(self, cls=ReleaseStore, observer=None):
        return super().new(cls, observer)

    def setup_base(self):
        base = super().setup()
        s = base.s
        ports = []
        with s.unit(write=True):
            for port in ('local_host', 'openai', 'anthropic'):
                desc = dict(base.catalog['portDescriptor'], port=port)
                ports.append(desc)
                if port != 'openai':
                    s.conn.execute('INSERT INTO ra1_capabilities VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                        ('ra1Project', port, desc['route_selector'], desc['model_selector'], desc['enrollment_selector'],
                         Jsonb(desc['response_models']), desc['require_model_echo'], 'ra1-fixed-authored-outcome-1'))
        policy = s.conn.execute('SELECT payload FROM ra1_policies WHERE version=1').fetchone()['payload']
        policy['ports'] = ports
        result = Management(s).dispatch_authority(base.tokens['owner'], self.request('policy_set',
            {'project': 'ra1Project', 'expected_config': 2, 'expected_ra_policy': 1, 'policy': policy}))
        require(result['ok'])
        base.ports = {p['port']: p for p in ports}
        self.base = base
        self.serial = 0
        return base

    def context(self, port='openai', cls=Release):
        """Precompute/register a distinct scoped target before intake; no same-job fallback."""
        self.budget(); self.serial += 1
        base, s = self.base, self.base.s
        run_id = 'releaseRun' + str(self.serial)
        snapshot_id, fixture_id = 'releaseSnapshot' + str(self.serial), 'releaseFixture' + str(self.serial)
        record = deepcopy(base.f['record']); record['runId'] = run_id
        raw = canonical(record)
        job = build_job(record, sha(raw), [OMITTED], base.f['payloads'])
        target = dict(base.f['target'], runId=run_id, handoffId='releaseHandoff' + str(self.serial))
        projected = project(job, authored_response(job), target)
        sources = dict(base.f['sources'])
        sources['vf1-execution-record'] = (raw, 'restricted', base.f['sources']['vf1-execution-record'][2])
        sources['vf1-coverage-policy'] = (canonical(job), 'restricted', base.f['sources']['vf1-coverage-policy'][2])
        registered = Application.register_snapshot(base.facade, 'ra1Project', snapshot_id, 'repo_task', projected['bundle'],
                                                    sources=sources, mode='imported')
        intake = Application._command(base.facade, 'intake_snapshot', base.tokens['owner'],
            {'project': 'ra1Project', 'expected_config': 2, 'key': 'intake' + run_id, 'snapshot_ref': snapshot_id,
             'kind': 'repo_task', 'candidate_digest': registered['candidateDigest'], 'input_digest': registered['inputDigest']})
        Application._command(base.facade, 'run_start', base.tokens['owner'],
            {'project': 'ra1Project', 'run_id': run_id, 'expected_config': 2, 'grant': base.grant,
             'key': 'start' + run_id, 'intake_id': intake['intakeId']})
        assignment, effect = uuid.uuid4().hex, uuid.uuid4().hex
        with s.unit(write=True):
            # Explicitly seeded assignment/accepted collector facts, not a full worker dispatcher.
            s.conn.execute('''UPDATE rt_runs SET state='awaiting_assessment',assignment=%s,fence=1,worker='workerA',worker_epoch=1,
                lease_hash=%s,lease_expires=clock_timestamp()+interval '10 minutes',
                run_deadline=clock_timestamp()+interval '10 minutes',effect_nonce=%s,effect_state='admitted'
                WHERE project='ra1Project' AND id=%s''', (assignment, '0' * 64, effect, run_id))
            collector = {'mode': 'imported', 'inputDigest': registered['inputDigest'], 'fixtureId': fixture_id,
                         'jobDigest': digest(job), 'rawRecordSha256': sha(raw)}
            ref = s.blobs.put(canonical(collector))
            s.conn.execute('INSERT INTO rt_executions VALUES(%s,%s,%s,1,%s,%s,%s,%s,%s,true)',
                ('ra1Project', run_id, assignment, effect, Jsonb(ref), digest(collector),
                 Jsonb({'noExecutionRequired': True, 'mode': 'imported'}), 'collectorA'))
        safe_ids = sorted(a['id'] for a in job['artifacts'])
        manifest = [{'artifactId': aid, 'revision': revision, 'sha256': sha(data), 'bytes': len(data),
            'classification': 'safe' if aid in safe_ids else 'restricted', 'lineageIds': [] if aid in safe_ids else safe_ids}
            for aid, (data, _, revision) in sorted(sources.items())]
        proof = {'version': 'ra1-closed-authored-derivation-1.0.0', 'project': 'ra1Project', 'snapshot': snapshot_id,
            'target': target, 'sourceManifest': manifest, 'rawRecordSha256': sha(raw), 'jobDigest': digest(job),
            'responseContractDigest': digest(response_contract(job)), 'fieldOrigins': deepcopy(base.proof['fieldOrigins']),
            'derivationProfile': 'ra1-fixed-authored-outcome-1'}
        catalog = {'port': port, 'portDescriptor': base.ports[port], 'job': job, 'jobDigest': digest(job),
            'rawRecordSha256': sha(raw), 'expectedBundleDigest': registered['inputDigest'], 'assessor': 'assessorA',
            'reservation': [10, 20], 'derivationDigest': digest(proof)}
        gateway_id = 'releaseGateway' + str(self.serial)
        enrolled = Management(s).dispatch_authority(base.tokens['admin'], self.request('gateway_enroll',
            {'gateway_id': gateway_id, 'projects': ['ra1Project']}))
        require(enrolled['ok']); credential = enrolled['result']['credential']; self.forbidden.append(credential.encode())
        with s.unit(write=True):
            s.conn.execute('INSERT INTO ra1_fixture_catalog VALUES(%s,%s,%s,%s)', ('ra1Project', fixture_id, Jsonb(catalog), digest(catalog)))
            s.conn.execute('INSERT INTO ra1_derivation_registry VALUES(%s,%s,%s,%s)', ('ra1Project', fixture_id, Jsonb(proof), digest(proof)))
            s.conn.execute('INSERT INTO ra1_budget_accounts(project,run_id,policy_version,input_capacity,output_capacity) VALUES(%s,%s,2,30,40)',
                ('ra1Project', run_id))
        service = cls(s); receiver = service.new_receiver()
        body = {'project': 'ra1Project', 'run_id': run_id, 'attempt_id': 'attempt' + run_id, 'fixture_id': fixture_id, 'key': 'admit' + run_id}
        admitted = service.dispatch_authority(credential, self.request('reasoning_admit', body), receiver=receiver)
        require(admitted['ok'])
        claim = {'project': 'ra1Project', 'run_id': run_id, 'attempt_id': body['attempt_id'],
                 'expected_attempt_version': 1, 'key': 'claim' + run_id}
        return SimpleNamespace(s=s, service=service, receiver=receiver, credential=credential, body=body,
            claim=claim, admitted=admitted, run=run_id, gateway_id=gateway_id)

    def stats_for(self, c):
        self.budget(); conn = c.s.conn
        account = conn.execute('SELECT input_reserved,output_reserved FROM ra1_budget_accounts WHERE run_id=%s', (c.run,)).fetchone()
        return [conn.execute('SELECT nonce FROM rt_control').fetchone()['nonce']] + [
            conn.execute('SELECT count(*) AS n FROM ' + table + ' WHERE run_id=%s', (c.run,)).fetchone()['n']
            for table in ('ra1_attempts', 'ra1_release_claims', 'ra1_sink_receipts', 'rt_assessments', 'rt_reports')] + list(account.values())

    def claim(self, c):
        result, cap = c.service.claim_driver(c.credential, self.request('reasoning_release_claim', c.claim), receiver=c.receiver)
        require(result['ok'] and type(cap) is _Capability)
        return result, cap

    def negative_stream(self, cls, expected_invocations=0):
        c = self.context(cls=cls); _, cap = self.claim(c)
        before = self.stats_for(c)
        result = c.service.release_to_sink(cap)
        require(not result['ok'])
        sink = c.service._sinks[cap]
        require(sink.invocations == expected_invocations and self.stats_for(c) == before)
        require(not c.service.release_to_sink(cap)['ok'])
        row = c.s.conn.execute('SELECT intent_open FROM ra1_attempts WHERE run_id=%s', (c.run,)).fetchone()
        require(row['intent_open'])
        return c, cap, sink

    def run(self):
        base = self.setup_base()
        self.denial(lambda: IntentStore(base.s.schema, base.s.root), {'E_UNRESOLVED'})
        self.mark('S4-01_profile', profile=PROFILE, previousProfileRejected=True, sharedNamespaceDistinctScopedRuns=True)

        normal = None
        for port in ('local_host', 'openai', 'anthropic'):
            c = self.context(port)
            before = self.stats_for(c); claim, cap = self.claim(c)
            require(self.stats_for(c)[2:4] == [1, 0] and not c.service._sinks)
            repeated, empty = c.service.claim_driver(c.credential, self.request('reasoning_release_claim', c.claim), receiver=c.receiver)
            require(repeated == claim and empty is None)
            require(c.service.dispatch_authority(c.credential, self.request('reasoning_admit', c.body)) == c.admitted)
            try:
                pickle.dumps(cap)
            except TypeError:
                pass
            else:
                raise AssertionError('Handle must not serialize')
            streamed = c.service.release_to_sink(cap)
            require(streamed['ok'] and streamed['result']['invocations'] == 1 and streamed['result']['frameBytes'] <= 65536)
            receipt = c.s.conn.execute('SELECT * FROM ra1_sink_receipts WHERE run_id=%s', (c.run,)).fetchone()
            require(receipt['digest'] == digest(receipt['payload'])
                    and receipt['payload']['actualFrameSha256'] == streamed['result']['frameSha256'])
            from spikes.p4d_rc1 import local_host, openai_port, anthropic_port
            encoder = {'local_host': local_host, 'openai': openai_port, 'anthropic': anthropic_port}[port]
            attempt = c.s.conn.execute('SELECT * FROM ra1_attempts WHERE run_id=%s', (c.run,)).fetchone()
            offer = strict_json(c.s.blobs.get(attempt['offer_ref']))
            encoded = encoder.encode(offer, {'modelSelector': 'fixtureModel'})
            received = bytes(c.service._sinks[cap].buffer)
            frame = strict_json(received)
            require(frame['port'] == port and canonical(frame['request']) == encoded
                    and frame['requestSha256'] == sha(encoded) and frame['requestByteLength'] == len(encoded)
                    and frame['modelSelector'] == 'fixtureModel' and frame['routeSelector'] == 'fixtureRoute'
                    and frame['enrollmentSelector'] == 'fixtureEnrollment' and frame['offerDigest'] == attempt['offer_digest'])
            if port == 'local_host':
                require(frame['request']['kind'] == 'local_completion' and 'context' in frame['request'])
            elif port == 'openai':
                require(frame['request']['model'] == 'fixtureModel' and frame['request']['tools'] == []
                        and frame['request']['store'] is False and frame['request']['truncation'] == 'disabled'
                        and 'max_output_tokens' in frame['request'] and 'input' in frame['request'])
            else:
                require(frame['request']['model'] == 'fixtureModel' and 'max_tokens' in frame['request']
                        and frame['request']['stream'] is False and 'messages' in frame['request'])
            require(receipt['payload']['attempt'] == c.body['attempt_id']
                    and receipt['payload']['release'] == claim['result']['release_id']
                    and receipt['payload']['ownerGeneration'] == attempt['owner']
                    and receipt['payload']['offerDigest'] == attempt['offer_digest']
                    and receipt['payload']['actualFrameBytes'] == len(received)
                    and receipt['payload']['actualFrameSha256'] == sha(received)
                    and len(receipt['payload']['invocationId']) == 32)
            require(not c.service.release_to_sink(cap)['ok'])
            require(self.stats_for(c)[1:] == [1, 1, 1, 0, 0, 10, 20])
            if port == 'openai': normal = (c, claim, cap)
            self.mark('S4-02_full_' + port, fullFrame=True, invocations=1, positiveReceipts=1, noCandidate=True)

        c, claim, cap = normal
        before = self.stats_for(c)
        wrong = dict(c.claim, key=c.body['key'])
        result, newcap = c.service.claim_driver(c.credential, self.request('reasoning_release_claim', wrong), receiver=c.receiver)
        require(not result['ok'] and result['error']['code'] == 'E_CONFLICT' and newcap is None and self.stats_for(c) == before)
        self.mark('S4-03_cross_operation_key', conflictAndNoNewWitness=True)

        orphan = self.context()
        fresh = Release(orphan.s)
        response, token = fresh.claim_driver(orphan.credential, self.request('reasoning_release_claim', orphan.claim), receiver=fresh.new_receiver())
        require(not response['ok'] and token is None and self.stats_for(orphan)[2] == 0)
        first, first_cap = self.claim(orphan)
        response, token = fresh.claim_driver(orphan.credential, self.request('reasoning_release_claim', orphan.claim), receiver=fresh.new_receiver())
        require(response == first and token is None)
        self.mark('S4-04_original_receiver', preclaimOrphanCannotRebind=True, postclaimReplayMetadataOnly=True)

        lost = self.context()
        metadata = lost.service.dispatch_authority(lost.credential, self.request('reasoning_release_claim', lost.claim), receiver=lost.receiver)
        require(metadata['ok'])
        repeated, missing = lost.service.claim_driver(lost.credential, self.request('reasoning_release_claim', lost.claim), receiver=lost.receiver)
        require(repeated == metadata and missing is None and not lost.service._caps)
        self.mark('S4-05_lost_private_delivery', claimCommittedNoBytes=True, metadataCannotReissueHandle=True)

        class Zero(Release):
            @staticmethod
            def _chunks(frame):
                return iter(())
        class Prefix(Release):
            @staticmethod
            def _chunks(frame):
                yield frame[:4096]
        class Changed(Release):
            @staticmethod
            def _chunks(frame):
                yield b'!' + frame[1:4096]
        class Extra(Release):
            @staticmethod
            def _chunks(frame):
                yield from Release._chunks(frame)
                yield b'!'
        class MissingEOF(Release):
            @staticmethod
            def _chunks(frame):
                yield from Release._chunks(frame)
                raise OSError('S4_PRIVATE_ITERATOR_FAILURE')
        for cls in (Zero, Prefix, Changed, Extra, MissingEOF):
            negative, negative_cap, sink = self.negative_stream(cls)
            if cls is MissingEOF:
                require(len(sink.buffer) == sink.expected_bytes)
            if cls in (Zero, Prefix):
                canary = b'Baseline.test_api_page_and_size'
                require(negative.service._caps[negative_cap].frame.find(canary) >= 4096)
                require(canary not in pickle.dumps(sink))
            self.mark('S4-06_' + cls.__name__, positiveReceipts=0, invocations=0, sameLiveOwnerRetryDenied=True)

        revoked = self.context(); _, revoke_cap = self.claim(revoked)
        events = []
        def revoke_between(stage):
            if stage == 'chunk_finished:0':
                from runtime_ra1.release_storage import ReleaseStore
                second = ReleaseStore(revoked.s.schema, revoked.s.root)
                try:
                    result = Management(second).dispatch_authority(base.tokens['admin'], self.request('gateway_revoke',
                        {'gateway_id': revoked.gateway_id, 'expected_epoch': 1}))
                    require(result['ok']); events.append('revoked')
                finally:
                    second.close()
        revoked.service.observer = revoke_between
        failed = revoked.service.release_to_sink(revoke_cap)
        sink = revoked.service._sinks[revoke_cap]
        require(not failed['ok'] and events == ['revoked'] and len(sink.buffer) == 4096 and sink.invocations == 0)
        self.mark('S4-07_revoke_order', independentConnection=True, stoppedBeforeSecondCopy=True, retainedFirst4096=True)

        cancelled = self.context(); _, cancel_cap = self.claim(cancelled)
        def cancel_between(stage):
            if stage == 'chunk_finished:0':
                second = ReleaseStore(cancelled.s.schema, cancelled.s.root)
                try:
                    facade = SimpleNamespace(store=second, conn=second.conn, identity=second.identity,
                                             blobs=second.blobs, _cleanup_valid=Application._cleanup_valid)
                    Application._command(facade, 'run_cancel', base.tokens['owner'], {'project': 'ra1Project', 'run_id': cancelled.run,
                        'grant': base.grant, 'expected_version': second.run('ra1Project', cancelled.run)['version'], 'key': 'cancel' + cancelled.run})
                finally:
                    second.close()
        cancelled.service.observer = cancel_between
        failed = cancelled.service.release_to_sink(cancel_cap)
        require(not failed['ok'] and len(cancelled.service._sinks[cancel_cap].buffer) == 4096
                and cancelled.service._sinks[cancel_cap].invocations == 0)
        self.mark('S4-08_cancel_order', actualCancelMethodOtherConnection=True, noReceiptOrInvocation=True)

        concurrent = self.context(); _, concurrent_cap = self.claim(concurrent)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: concurrent.service.release_to_sink(concurrent_cap), range(2)))
        require(sum(r['ok'] for r in results) == 1 and concurrent.service._sinks[concurrent_cap].invocations == 1)
        self.mark('S4-09_one_live_stream', simultaneousCalls=2, successfulStreams=1, invocations=1)

        eof_lost = self.context(); _, eof_cap = self.claim(eof_lost)
        def crash(stage):
            if stage == 'sink_finished':
                raise OSError('S4_PRIVATE_POST_INVOCATION_FAILURE')
        eof_lost.service.observer = crash
        before = self.stats_for(eof_lost)
        failed = eof_lost.service.release_to_sink(eof_cap)
        require(not failed['ok'] and eof_lost.service._sinks[eof_cap].invocations == 1
                and self.stats_for(eof_lost) == before and not eof_lost.service.release_to_sink(eof_cap)['ok'])
        self.mark('S4-10_loss_before_receipt', invocationObserved=1, durableReceipt=0, replayCannotInvoke=True)

        expired = self.context(); _, expire_cap = self.claim(expired)
        with expired.s.unit(write=True):
            expired.s.conn.execute("UPDATE ra1_gateway_credentials SET expires=clock_timestamp()-interval '1 second' WHERE gateway=%s", (expired.gateway_id,))
        failed = expired.service.release_to_sink(expire_cap)
        require(not failed['ok'] and len(expired.service._sinks[expire_cap].buffer) == 0)
        self.mark('S4-11_zero_copy_expiry', positiveReceipts=0, invocations=0, streamSpent=True)

        unreserved = self.context()
        with unreserved.s.unit(write=True):
            unreserved.s.conn.execute('UPDATE ra1_budget_accounts SET input_reserved=0 WHERE run_id=%s', (unreserved.run,))
        before = self.stats_for(unreserved)
        response, handle = unreserved.service.claim_driver(unreserved.credential,
            self.request('reasoning_release_claim', unreserved.claim), receiver=unreserved.receiver)
        require(not response['ok'] and response['error']['code'] == 'E_BUDGET' and handle is None
                and self.stats_for(unreserved) == before)
        self.mark('S4-13_held_reservation', missingReservationDeniesBeforeClaim=True, noAutoRefundOrRefill=True)

        def stopped_after_change(change):
            context = self.context(); _, handle = self.claim(context)
            def observer(stage):
                if stage == 'chunk_finished:0': change(context)
            context.service.observer = observer
            failed = context.service.release_to_sink(handle)
            sink = context.service._sinks[handle]
            require(not failed['ok'] and len(sink.buffer) == 4096 and sink.invocations == 0
                    and self.stats_for(context)[3] == 0 and self.stats_for(context)[-2:] == [10, 20])
        def incident(context):
            with context.s.unit(write=True):
                context.s.conn.execute('UPDATE ra1_budget_accounts SET incident=true WHERE run_id=%s', (context.run,))
        stopped_after_change(incident)
        self.mark('S4-14_held_account_incident', noNextCopyOrInvocation=True, reservationPreserved=True)
        def bad_execution(context):
            with context.s.unit(write=True):
                context.s.conn.execute('UPDATE rt_executions SET work_accepted=false WHERE run_id=%s', (context.run,))
        stopped_after_change(bad_execution)
        self.mark('S4-15_held_execution', acceptedCollectorChangeStopsNextCopy=True)
        def new_grant(context):
            grant = Application._management(base.facade, 'grant_issue', base.tokens['owner'],
                {'project': 'ra1Project', 'expected_config': 2, 'actions': ['start', 'cancel']})['grant']
            with context.s.unit(write=True):
                context.s.conn.execute('UPDATE rt_runs SET grant_id=%s WHERE id=%s', (grant, context.run))
        stopped_after_change(new_grant)
        self.mark('S4-16_held_grant', substitutedValidGrantCannotReplaceAdmittedGrant=True)
        def new_worker(context):
            service = Application._management(base.facade, 'service_enroll', base.tokens['admin'],
                {'service': 'workerReplacement', 'kind': 'worker', 'projects': ['ra1Project']})
            self.forbidden.append(service['credential'].encode())
            with context.s.unit(write=True):
                context.s.conn.execute("UPDATE rt_runs SET worker='workerReplacement',worker_epoch=1 WHERE id=%s", (context.run,))
        stopped_after_change(new_worker)
        self.mark('S4-17_held_worker', substitutedValidWorkerCannotCopyOldOffer=True)
        def new_owner(context):
            grant = Application._management(base.facade, 'grant_issue', base.tokens['runner'],
                {'project': 'ra1Project', 'expected_config': 2, 'actions': ['start', 'cancel']})['grant']
            epoch = context.s.conn.execute("SELECT epoch FROM accounts WHERE id='runner'").fetchone()['epoch']
            with context.s.unit(write=True):
                context.s.conn.execute("UPDATE rt_runs SET owner='runner',user_epoch=%s,grant_id=%s WHERE id=%s",
                                      (epoch, grant, context.run))
        stopped_after_change(new_owner)
        self.mark('S4-18_held_owner', substitutedCurrentAuthorizedOwnerCannotCopyOldOffer=True)

        child = subprocess.run([sys.executable, '-B', '-m', 'spikes.p4d_ra1_s4.reopen'],
            input=json.dumps({'schema': c.s.schema, 'root': str(c.s.root), 'credential': c.credential, 'claim': c.claim}),
            capture_output=True, text=True, timeout=25)
        require(child.returncode == 0 and json.loads(child.stdout) == claim)
        self.mark('S4-12_fresh_process', historicalReceiptOnly=True, noHandleOrOwnerRegeneration=True)

        left, right = self.context('local_host'), self.context('anthropic')
        _, left_cap = self.claim(left); _, right_cap = self.claim(right)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(left.service.release_to_sink, left_cap), pool.submit(right.service.release_to_sink, right_cap)]
            results = [future.result(timeout=60) for future in futures]
        require(all(result['ok'] for result in results)
                and left.service._sinks[left_cap].invocations == right.service._sinks[right_cap].invocations == 1)
        self.mark('S4-19_distinct_handles_shared_connection', concurrentHandles=2,
                  eachOwnCommittedReceipt=True, noNestedConcurrentTransactions=True)

        pending = self.context()
        witness_reached, allow_failure, reader_requested, reader_inside = Event(), Event(), Event(), Event()
        reader_id = {}
        actual_unit = pending.s.unit
        @contextmanager
        def traced_unit(*args, **kwargs):
            is_reader = get_ident() == reader_id.get('id')
            if is_reader: reader_requested.set()
            with actual_unit(*args, **kwargs) as value:
                if is_reader: reader_inside.set()
                yield value
        def abort_before_commit(stage):
            if stage == 'authority_witness_written':
                witness_reached.set()
                require(allow_failure.wait(timeout=15), 'E_UNRESOLVED')
                raise OSError('S4_PRIVATE_PRECOMMIT_FAILURE')
        pending.s.unit = traced_unit  # Trusted instrumentation delegates every real unit unchanged.
        pending.s.observer = abort_before_commit
        def read_while_pending():
            reader_id['id'] = get_ident()
            return pending.service.dispatch_authority(pending.credential, self.request('reasoning_read',
                {key: pending.body[key] for key in ('project', 'run_id', 'attempt_id')}))
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                writer = pool.submit(pending.service.claim_driver, pending.credential,
                    self.request('reasoning_release_claim', pending.claim), receiver=pending.receiver)
                require(witness_reached.wait(timeout=15))
                reader = pool.submit(read_while_pending)
                require(reader_requested.wait(timeout=5))
                require(not reader_inside.wait(timeout=0.3) and not reader.done())
                allow_failure.set()
                write_result, no_handle = writer.result(timeout=15)
                read_result = reader.result(timeout=15)
        finally:
            allow_failure.set()
            pending.s.observer = None
            pending.s.unit = actual_unit
        require(not write_result['ok'] and write_result['error']['code'] == 'E_DEPENDENCY' and no_handle is None)
        require(not read_result['ok'] and read_result['error']['code'] == 'E_UNRESOLVED')
        require(not reader_inside.is_set() and self.stats_for(pending)[2:4] == [0, 0] and not pending.service._caps)
        self.mark('S4-20_connection_rollback_isolation', secondRequestBlockedBeforeSQL=True,
                  noUncommittedClaimOrHandle=True, afterRollbackReadDeniedUnresolved=True,
                  uncertaintySchema=pending.s.schema)
        return {'actualReleaseGroups': len(self.checks), 'fullRA1AcceptanceCases': 0, 'fullRA1CasesNotRun': 27,
                'qaModelInvocations': 0, 'ordinaryWorkerDispatches': 0, 'seededAssignmentsAndCollectorFacts': True}
