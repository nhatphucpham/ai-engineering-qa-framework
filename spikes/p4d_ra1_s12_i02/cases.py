"""Three actual I02 authorization probe flows over the S11-A synthetic foundation."""
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import os
import runpy
from pathlib import Path
import subprocess
import sys
import uuid

from runtime_candidate.application import DEFAULT_CONFIG
from runtime_candidate.common import Error, VERSION, canonical, digest, require, sha, strict_json
from runtime_candidate.test_transport import make_test_certificate
from runtime_candidate.transport import CandidateClient
from runtime_ra1.read_storage import ReadStore
from runtime_ra1.transport_client import RA1Client
from spikes.p4d_ra1_s2.cases import Cases as Base
from .server import child
from runtime_ra1.release import PORTS
from spikes.p4d_rc1.contracts import response_contract

ROOT = Path(__file__).resolve().parents[2]
PROJECT, RUN = 'ra1Project', 'ra1Run'


def same_state(first, second):
    return {k: v for k, v in first.items() if k != 'observedAt'} == {k: v for k, v in second.items() if k != 'observedAt'}


class Actor:
    def __init__(self, params):
        self.process = subprocess.Popen([sys.executable, '-B', '-m', 'spikes.p4d_ra1_s12_i02.actor'], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pid = self.process.pid
        self.process.stdin.write(canonical(params) + b'\n'); self.process.stdin.flush()

    def call(self, op, observation=None):
        self.process.stdin.write(canonical({'op': op, 'observation': observation}) + b'\n'); self.process.stdin.flush()
        line = self.pool.submit(self.process.stdout.readline, 65537).result(timeout=25)
        result = strict_json(line)
        require(result.get('ok') is True, result.get('error', 'E_UNRESOLVED'))
        require(result['pid'] == self.pid and result['operation'] == op, 'E_INTEGRITY')
        return result['result']

    def close(self, normal=False):
        if normal and self.process.poll() is None:
            self.process.stdin.write(canonical({'op': 'stop', 'observation': None}) + b'\n'); self.process.stdin.flush()
        if normal:
            try: self.process.wait(timeout=5)
            except subprocess.TimeoutExpired: self.process.terminate()
        elif self.process.poll() is None: self.process.terminate()
        self.process.wait(timeout=5)
        self.pool.shutdown(wait=True, cancel_futures=True)
        stderr = self.process.stderr.read(1025)
        self.process.stdin.close(); self.process.stdout.close(); self.process.stderr.close()
        if normal: require(self.process.returncode == 0 and not stderr, 'E_UNRESOLVED')


class Cases(Base):
    def __init__(self, *args, pins, **kwargs):
        super().__init__(*args, **kwargs)
        self.pins = pins
        self.servers = []
        self.actors = []
        self.stage = 'initial'
        self.diagnostics = []

    def control(self, pipe, op, admin, gateway=None):
        self.budget(); self.stage = 'control:' + op
        pipe.send_bytes(canonical({'version': 'ra1-i02-control-1', 'op': op, 'admin': admin, 'gateway': gateway}))
        require(pipe.poll(30), 'E_UNRESOLVED')
        result = strict_json(pipe.recv_bytes(65536))
        require(result.get('ok') is True, result.get('error', 'E_UNRESOLVED'))
        return result['result']

    def actor(self, role, token, common, **extra):
        actor = Actor(dict(common, role=role, token=token, **extra)); self.actors.append(actor)
        return actor

    def run(self):
        rows = []
        for fixture_port in ('local_host', 'openai', 'anthropic'):
            self.stage = fixture_port + ':bootstrap'
            store = self.new(ReadStore); tokens = self.users(store)
            schema, path = store.schema, store.root
            store.close(); self.handles.remove(store)
            directory = self.workspace / ('tls-' + fixture_port); directory.mkdir()
            cert, key = make_test_certificate(directory)
            context = multiprocessing.get_context('spawn')
            parent, endpoint = context.Pipe(duplex=True)
            server = context.Process(target=child, args=(endpoint, parent, {'schema': schema, 'root': str(path),
                'cert': str(cert), 'key': str(key), 'fixturePort': fixture_port, 'pins': self.pins}))
            server.start(); endpoint.close(); self.servers.append((server, parent, tokens['admin']))
            require(parent.poll(30), 'E_UNRESOLVED'); ready = strict_json(parent.recv_bytes(65536))
            require(ready.get('ok') is True and ready['pid'] == server.pid and server.pid != os.getpid(), 'E_UNRESOLVED')
            public = CandidateClient('127.0.0.1', ready['port'], str(cert))
            private = RA1Client('127.0.0.1', ready['port'], str(cert))
            order = []
            def call(op, token, **params):
                self.stage = fixture_port + ':' + op
                result = public.call(op, token, dict(version=VERSION, **params))
                order.append({'operation': op, 'responseDigest': digest(result)})
                return result
            ctl = lambda op, gateway=None: self.control(parent, op, tokens['admin'], gateway)
            created = call('project_create', tokens['admin'], project=PROJECT, owner='owner')
            require(created['configVersion'] == created['policyVersion'] == 1, 'E_INTEGRITY')
            for name, role in (('runner', 'Runner'), ('viewer', 'Viewer')):
                call('account_set_role', tokens['admin'], project=PROJECT, user=name, role=role)
            registered = ctl('register')
            before = ctl('observe'); require(all(v == 0 for v in before['counts'].values()), 'E_INTEGRITY')
            intake = dict(project=PROJECT, expected_config=1, key='intakeAtV1', snapshot_ref='ra1Snapshot', kind='repo_task',
                candidate_digest=registered['registered']['candidateDigest'], input_digest=registered['registered']['inputDigest'])
            self.denial(lambda: call('intake_snapshot', tokens['owner'], **intake), {'E_DENIED'})
            require(same_state(ctl('observe'), before), 'E_INTEGRITY')
            configured = call('project_configure', tokens['owner'], project=PROJECT, expected_config=1,
                config=dict(DEFAULT_CONFIG, sourceIds=registered['sourceIds'], leaseSeconds=180, runSeconds=180))
            require(configured == {'configVersion': 2, 'policyVersion': 2}, 'E_INTEGRITY')
            policy = private.authority('policy_set', tokens['owner'], {'project': PROJECT, 'expected_config': 2,
                'expected_ra_policy': 0, 'policy': registered['policy']})
            require(policy['ok'], 'E_INTEGRITY')
            grant = call('grant_issue', tokens['owner'], project=PROJECT, expected_config=2, actions=['start', 'cancel'])['grant']
            self.forbidden.append(grant.encode())
            stale_intake = call('intake_snapshot', tokens['owner'], project=PROJECT, expected_config=2, key='staleIntake',
                snapshot_ref='staleSnapshot', kind='repo_task', candidate_digest=registered['stale']['candidateDigest'],
                input_digest=registered['stale']['inputDigest'])
            stale_before = ctl('observe')
            self.denial(lambda: call('run_start', tokens['owner'], project=PROJECT, run_id=RUN, expected_config=2,
                grant=grant, key='staleStart', intake_id=stale_intake['intakeId']), {'E_STALE'})
            require(same_state(ctl('observe'), stale_before) and stale_before['counts']['rt_runs'] == 0, 'E_INTEGRITY')
            intake.update(expected_config=2, key='intakeKey')
            accepted_intake = call('intake_snapshot', tokens['owner'], **intake)
            started = call('run_start', tokens['owner'], project=PROJECT, run_id=RUN, expected_config=2,
                grant=grant, key='startKey', intake_id=accepted_intake['intakeId'])
            require(started['state'] == 'queued', 'E_INTEGRITY'); ctl('fund')
            services = {}
            for name, kind in (('schedulerA', 'scheduler'), ('workerA', 'worker'), ('workerB', 'worker'),
                               ('collectorA', 'collector'), ('assessorA', 'assessor'), ('assessorB', 'assessor')):
                services[name] = call('service_enroll', tokens['admin'], service=name, kind=kind, projects=[PROJECT])['credential']
                self.forbidden.append(services[name].encode())
            gateway = ctl('enroll')['credential']; self.forbidden.append(gateway.encode())
            queued = ctl('observe')
            require(queued['counts']['rt_runs'] == 1 and queued['counts']['rt_intakes'] == 2 and queued['run']['assignment'] is None
                and queued['counts']['rt_executions'] == queued['counts']['rt_assessments'] == queued['counts']['rt_reports'] == 0, 'E_INTEGRITY')
            # Root is trusted scheduler delegator; lease goes only to assigned worker's private stdin.
            claimed = call('worker_claim', services['schedulerA'], project=PROJECT, worker='workerA',
                expected_run_version=started['stateVersion'], run_id=RUN)
            self.forbidden.append(claimed['lease_token'].encode())
            require(claimed['configVersion'] == claimed['policyVersion'] == 2, 'E_INTEGRITY')
            common = dict(port=ready['port'], certificate=str(cert), project=PROJECT, run_id=RUN)
            worker = self.actor('worker', services['workerA'], common, **{k: claimed[k] for k in ('assignment', 'fence', 'lease_token')}, attempt_id='attemptA')
            del claimed['lease_token']
            admitted = worker.call('admit'); consumed = ctl('observe')
            require(consumed['run']['effect_state'] == 'consumed' and consumed['run']['incident'] is True
                and consumed['run']['worker'] == 'workerA' and consumed['run']['claim_scheduler'] == 'schedulerA'
                and consumed['counts']['rt_executions'] == 0, 'E_INTEGRITY')
            collector = self.actor('collector', services['collectorA'], common, assignment=claimed['assignment'], fence=claimed['fence'],
                effect_nonce=admitted['effectNonce'], inputDigest=claimed['inputDigest'], fixture_id='ra1Fixture')
            collected = collector.call('collect'); collector.close(normal=True); self.actors.remove(collector)
            awaiting = ctl('observe')
            require(awaiting['run']['state'] == 'awaiting_assessment' and awaiting['run']['incident'] is False
                and awaiting['counts']['rt_executions'] == 1 and awaiting['execution']['work_accepted'] is True
                and awaiting['execution']['collector'] == 'collectorA'
                and awaiting['execution']['record_digest'] == collected['executionDigest'], 'E_INTEGRITY')
            gate = self.actor('gateway', gateway, common, attempt_id='attemptA', fixture_id='ra1Fixture')
            gateway_reply = gate.call('admit_claim')
            claimed_state = ctl('observe')
            require(claimed_state['account'] == {'input_reserved': 10, 'output_reserved': 20,
                'input_consumed': 0, 'output_consumed': 0, 'incident': False}, 'E_INTEGRITY')
            fixture = runpy.run_path(str(ROOT / 'docs/ra1-design/corpus_probe.py'))['build']()
            request = PORTS[fixture_port].encode({'job': fixture['job'], 'responseContract': response_contract(fixture['job']),
                'budget': {'maxOutputTokens': 20}}, {'modelSelector': 'fixtureModel'})
            frame = canonical({'version': 'ra1-offline-frame-1.0.0', 'port': fixture_port, 'routeSelector': 'fixtureRoute',
                'modelSelector': 'fixtureModel', 'enrollmentSelector': 'fixtureEnrollment',
                'offerDigest': gateway_reply['admitted']['offerDigest'], 'requestSha256': sha(request),
                'requestByteLength': len(request), 'request': strict_json(request)})
            released = ctl('release', gateway); require(released['ok'], 'E_INTEGRITY')
            sink_state = ctl('observe'); proof = sink_state['proofs']
            attempt, claim, sink = (proof[n] for n in ('ra1_attempts', 'ra1_release_claims', 'ra1_sink_receipts'))
            require(claim['release_id'] == sink['release_id'] == released['result']['release_id'] == gateway_reply['claimed']['release_id']
                and claim['owner'] == attempt['owner'] == sink['payload']['ownerGeneration']
                and sink['payload']['offerDigest'] == attempt['offer_digest'] == gateway_reply['admitted']['offerDigest']
                and sink['receipt_id'] == released['result']['receipt_id'] and sink['digest'] == digest(sink['payload'])
                and sink['payload']['attempt'] == 'attemptA' and sink['payload']['release'] == claim['release_id']
                and sink['payload']['actualFrameBytes'] == claim['frame_bytes'] == released['result']['frameBytes'] == len(frame)
                and sink['payload']['actualFrameSha256'] == claim['frame_sha256'] == released['result']['frameSha256'] == sha(frame)
                and len(sink['payload']['invocationId']) == 32 and released['result']['invocations'] == 1
                and sink_state['counts']['ra1_response_observations'] == sink_state['counts']['rt_assessments'] == 0, 'E_INTEGRITY')
            observation = ctl('response', gateway)
            response_state = ctl('observe'); rp = response_state['proofs']
            enrollment, observed = rp['ra1_response_enrollments'], rp['ra1_response_observations']
            require(enrollment['release_id'] == claim['release_id'] and enrollment['owner'] == attempt['owner']
                and enrollment['offer_digest'] == attempt['offer_digest'] and enrollment['sink_digest'] == sink['digest']
                and observed['id'] == observation['observation_id'] and observed['enrollment_id'] == enrollment['id']
                and observed['source_digest'] == enrollment['digest'] and observed['consumed'] is False
                and response_state['counts']['rt_assessments'] == response_state['counts']['rt_reports'] == 0, 'E_INTEGRITY')
            record = gate.call('record', {k: observation[k] for k in ('attempt_version', 'observation_id')})
            recorded = ctl('observe')
            require(recorded['proofs']['ra1_response_observations']['consumed'] is True
                and recorded['counts']['rt_assessments'] == recorded['counts']['rt_reports'] == 0
                and recorded['account'] == {'input_reserved': 0, 'output_reserved': 0, 'input_consumed': 2,
                    'output_consumed': 3, 'incident': False}, 'E_INTEGRITY')
            attempt_scope = dict(project=PROJECT, run_id=RUN, attempt_id='attemptA')
            denial_probes = []
            checkpoint = ctl('observe')
            for name, token, params, expected in (
                ('gateway_candidate', gateway, attempt_scope, {'E_AUTH'}),
                ('worker_candidate', services['workerA'], attempt_scope, {'E_AUTH'}),
                ('collector_candidate', services['collectorA'], attempt_scope, {'E_AUTH'}),
                ('owner_candidate', tokens['owner'], attempt_scope, {'E_AUTH'}),
                ('runner_candidate', tokens['runner'], attempt_scope, {'E_AUTH'}),
                ('viewer_candidate', tokens['viewer'], attempt_scope, {'E_AUTH'}),
                ('foreign_user_candidate', tokens['foreign'], attempt_scope, {'E_AUTH'}),
                ('wrong_assessor_candidate', services['assessorB'], attempt_scope, {'E_DENIED'}),
                ('wrong_project_candidate', services['assessorA'], dict(attempt_scope, project='otherProject'), {'E_AUTH'}),
                ('wrong_run_candidate', services['assessorA'], dict(attempt_scope, run_id='otherRun'), {'E_DENIED'}),
                ('wrong_attempt_candidate', services['assessorA'], dict(attempt_scope, attempt_id='otherAttempt'), {'E_DENIED'}),
                ('preaccept_worker_receipt', services['workerA'], attempt_scope, {'E_UNRESOLVED'}),
                ('unassigned_worker_receipt', services['workerB'], attempt_scope, {'E_DENIED'}),
                ('assessor_worker_receipt', services['assessorA'], attempt_scope, {'E_AUTH'}),
                ('gateway_worker_receipt', gateway, attempt_scope, {'E_AUTH'}),
            ):
                try:
                    private.authority('reasoning_worker_receipt' if 'receipt' in name else 'reasoning_candidate_read', token, params)
                except Error as exc:
                    require(exc.code in expected, 'E_INTEGRITY'); denial_probes.append({'name': name, 'code': exc.code})
                else: require(False, 'E_INTEGRITY')
                require(same_state(ctl('observe'), checkpoint), 'E_INTEGRITY')
            for name, token in (('gateway_submit', gateway), ('assessor_submit', services['assessorA'])):
                body = dict(version=VERSION, project=PROJECT, run_id=RUN, assignment='invalidAssignment', fence=1,
                            lease_token='invalidLease', assessment_digest='0' * 64)
                try: call('worker_submit', token, **{k: v for k, v in body.items() if k != 'version'})
                except Error as exc:
                    require(exc.code == 'E_AUTH', 'E_INTEGRITY'); denial_probes.append({'name': name, 'code': exc.code})
                else: require(False, 'E_INTEGRITY')
                require(same_state(ctl('observe'), checkpoint), 'E_INTEGRITY')
            viewer_before = self.actor('viewer', tokens['viewer'], common, attempt_id='attemptA')
            safe_before = viewer_before.call('diagnose', {'i02AfterRevoke': False})
            viewer_before.close(normal=True); self.actors.remove(viewer_before)
            self.diagnostics.append({'stage': fixture_port + ':viewer_before_revoke', 'result': safe_before['safeDiagnostic']})
            diagnostic = safe_before['safeDiagnostic']
            require(set(diagnostic) == {'attempt_id','attempt_version','state','intentOpen','accountingStatus','fences',
                    'candidateAvailable','assessmentAccepted','reportAvailable'}
                and diagnostic['candidateAvailable'] is True and diagnostic['reportAvailable'] is False
                and diagnostic['assessmentAccepted'] is False and diagnostic['fences']['authorityCurrent'] is True,
                'E_INTEGRITY')
            require(same_state(ctl('observe'), checkpoint), 'E_INTEGRITY')
            gate.close(normal=True); self.actors.remove(gate)
            assessor = self.actor('assessor', services['assessorA'], common, attempt_id='attemptA')
            assessment = assessor.call('accept'); assessor.close(normal=True); self.actors.remove(assessor)
            assessed_digest = assessment['assessmentDigest']
            analyzed = ctl('observe'); require(analyzed['run']['state'] == 'analyzing' and analyzed['counts']['rt_assessments'] == 1
                and analyzed['counts']['rt_reports'] == 0 and analyzed['counts']['ra1_acceptances'] == 1, 'E_INTEGRITY')
            revoke = private.authority('gateway_revoke', tokens['admin'], {'gateway_id': 'gatewayA', 'expected_epoch': 1})['result']
            require(revoke == {'gateway_id': 'gatewayA', 'epoch': 2, 'enabled': False}, 'E_INTEGRITY')
            published = worker.call('publish', {'i02DenyAfterRevoke': True})
            require(published == {'receiptError': 'E_DENIED', 'submitError': 'E_DENIED'}, 'E_INTEGRITY')
            worker.close(normal=True); self.actors.remove(worker)
            completed = ctl('observe')
            viewer = self.actor('viewer', tokens['viewer'], common, attempt_id='attemptA')
            read = viewer.call('diagnose', {'i02AfterRevoke': True}); viewer.close(normal=True); self.actors.remove(viewer)
            self.diagnostics.append({'stage': fixture_port + ':viewer_after_revoke', 'result': read['safeDiagnostic']})
            diagnostic = read['safeDiagnostic']
            require(set(diagnostic) == {'attempt_id','attempt_version','state','intentOpen','accountingStatus','fences',
                    'candidateAvailable','assessmentAccepted','reportAvailable'}
                and diagnostic['candidateAvailable'] is False and diagnostic['reportAvailable'] is False
                and diagnostic['assessmentAccepted'] is True and diagnostic['fences']['authorityCurrent'] is False,
                'E_INTEGRITY')
            viewed = ctl('observe')
            require(same_state(completed, viewed), 'E_INTEGRITY')  # identity serial omitted; no business/witness advancement.
            require(completed['run']['state'] == 'analyzing' and completed['run']['effect_state'] == 'consumed'
                and completed['run']['incident'] is False and assessment['assessmentDigest'] == assessed_digest
                and assessment['executionDigest'] == collected['executionDigest']
                and assessment['bundleDigest'] == registered['registered']['inputDigest']
                and len({assessment['bundleDigest'], registered['rawRecordSha256'], collected['executionDigest']}) == 3
                and registered['fixtureJobId'] != admitted['jobId'], 'E_INTEGRITY')
            require(all(value == (2 if table == 'rt_intakes' else 0 if table in ('rt_reports', 'ra1_publications') else 1)
                        for table, value in completed['counts'].items()), 'E_INTEGRITY')
            require(sum(row['event'] == 'report_ready' for row in completed['events']) == 0
                and completed['proofs']['ra1_acceptances'] is not None and completed['proofs']['ra1_publications'] is None
                and completed['proofs']['rt_reports'] is None and completed['proofs']['ra1_attempts']['state'] == 'accepted'
                and completed['proofs']['ra1_attempts']['intent_open'] is False, 'E_INTEGRITY')
            final = completed['proofs']; accepted = final['ra1_acceptances']; assessed = final['rt_assessments']; report = final['rt_reports']
            require(accepted['assessor'] == assessed['assessor'] == 'assessorA' and accepted['request_digest'] == assessment['packetDigest']
                and accepted['record_digest'] == final['ra1_response_records']['digest']
                and final['ra1_response_records']['observation_id'] == observation['observation_id']
                and assessed['assignment'] == claimed['assignment'] and assessed['fence'] == claimed['fence']
                and assessed['execution_digest'] == collected['executionDigest']
                and assessed['assessment_digest'] == assessment['assessmentDigest']
                and assessed['bundle_digest'] == assessment['bundleDigest'] and report is None, 'E_INTEGRITY')
            stopped = ctl('stop'); server.join(8); require(not server.is_alive() and server.exitcode == 0, 'E_UNRESOLVED')
            parent.close(); self.servers.remove((server, parent, tokens['admin']))
            pids = {'server': ready['pid'], 'worker': worker.pid, 'collector': collector.pid, 'gateway': gate.pid,
                    'assessor': assessor.pid, 'viewer': viewer.pid, 'scheduler': os.getpid()}
            row = {'id': 'I02_AUDIENCE', 'acceptanceGroup': 'I02', 'port': fixture_port, 'schema': schema,
                'status': 'PASS', 'scopeStatus': 'PARTIAL_GROUP', 'pids': pids,
                'order': order, 'created': created, 'configured': configured, 'queued': queued, 'consumed': consumed,
                'collected': collected, 'awaiting': awaiting, 'gateway': gateway_reply, 'release': released,
                'observation': observation, 'record': record, 'assessment': assessment, 'published': published,
                'gatewayRevocation': revoke, 'denialProbes': denial_probes, 'safeBeforeRevoke': safe_before,
                'completed': completed, 'viewer': read, 'serverStopped': stopped, 'claimedState': claimed_state,
                'sinkState': sink_state, 'responseState': response_state, 'recordedState': recorded,
                'independentFrameSha256': sha(frame), 'independentFrameBytes': len(frame),
                'fixtureJobId': registered['fixtureJobId'], 'effectJobId': admitted['jobId'],
                'rawRecordSha256': registered['rawRecordSha256'], 'bundleInputDigest': assessment['bundleDigest'],
                'v1EmptyScopeDenied': True, 'staleV1TargetStartDenied': True, 'staleIntakePreserved': stale_intake}
            self.mark('I02_AUDIENCE_' + fixture_port, **row); rows.append(row)
        return {'actualRows': 3, 'remainingNotRun': 24, 'serverProcesses': 3, 'seededAssignmentOrExecution': False,
                'qaModelInvocations': 0, 'classification': 'synthetic_only', 'acceptanceGroupStatus': 'NOT_RUN',
                'scope': 'audience denial, wrong target, private receipt audience and accepted-assessment gateway revoke only; remaining I02 pin variants NOT_RUN',
                'rows': rows}

    def close(self):
        failures = []
        for actor in reversed(self.actors):
            try: actor.close()
            except Exception as exc: failures.append(type(exc).__name__)
        for process, pipe, admin in reversed(self.servers):
            try:
                if process.is_alive():
                    self.control(pipe, 'stop', admin); process.join(8)
                if process.is_alive(): process.terminate(); process.join(5); failures.append('ForcedServerTermination')
                require(process.exitcode == 0, 'E_UNRESOLVED')
            except Exception as exc:
                if process.is_alive(): process.terminate(); process.join(5)
                failures.append(type(exc).__name__)
            finally: pipe.close()
        super().close()
        require(not failures, 'E_UNRESOLVED')
