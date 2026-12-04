"""Independent role processes. Worker retains original private lease for entire assignment."""
from copy import deepcopy
from pathlib import Path
import json
import os
import runpy
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / '.cache/s2/deps'), str(ROOT / '.cache/s6/deps')]
from runtime_candidate.common import Error, VERSION, canonical, digest, require, sha, strict_json
from runtime_candidate.transport import CandidateClient
from runtime_ra1.transport_client import RA1Client, validate


def main():
    bootstrap = sys.stdin.buffer.readline(65537)
    require(bootstrap.endswith(b'\n') and len(bootstrap) <= 65536, 'E_INPUT')
    p = strict_json(bootstrap); role = p.get('role')
    base = {'role', 'token', 'port', 'certificate', 'project', 'run_id'}
    extra = {'worker': {'assignment', 'fence', 'lease_token', 'attempt_id'},
             'collector': {'assignment', 'fence', 'effect_nonce', 'inputDigest', 'fixture_id'},
             'gateway': {'attempt_id', 'fixture_id'}, 'assessor': {'attempt_id'}, 'viewer': {'attempt_id'}}
    require(role in extra and set(p) == base | extra[role], 'E_INPUT')
    private = RA1Client('127.0.0.1', p['port'], p['certificate'])
    public = CandidateClient('127.0.0.1', p['port'], p['certificate'])
    scope = {k: p[k] for k in ('project', 'run_id')}
    attempt = dict(scope, attempt_id=p['attempt_id']) if role in ('worker', 'gateway', 'assessor', 'viewer') else None
    held = dict(scope, **{k: p[k] for k in ('assignment', 'fence', 'lease_token')}) if role == 'worker' else None
    actions = {'worker': ('admit', 'publish'), 'collector': ('collect',), 'gateway': ('admit_claim', 'record'),
               'assessor': ('accept',), 'viewer': ('diagnose',)}[role]
    index = 0
    while True:
        raw = sys.stdin.buffer.readline(65537)
        require(raw, 'E_UNRESOLVED')
        require(len(raw) <= 65536 and raw.endswith(b'\n'), 'E_INPUT')
        command = strict_json(raw)
        require(type(command) is dict and set(command) == {'op', 'observation'}, 'E_INPUT')
        op = command['op']
        if op == 'stop':
            require(index == len(actions), 'E_CONFLICT'); return
        require(index < len(actions) and op == actions[index], 'E_CONFLICT')
        index += 1
        if role == 'worker':
            if op == 'admit':
                result = public.call('worker_admit', p['token'], dict(held, version=VERSION))
                require(result['accepted'] is True, 'E_INTEGRITY')
                out = {k: result[k] for k in ('accepted', 'state', 'stateVersion', 'effectNonce', 'jobId')}
            else:
                if (type(command['observation']) is dict and set(command['observation']) ==
                    {'i02DenyAfterAssessorRevoke', 'assessmentDigest'} and
                    command['observation']['i02DenyAfterAssessorRevoke'] is True and
                    type(command['observation']['assessmentDigest']) is str and
                    len(command['observation']['assessmentDigest']) == 64 and
                    all(char in '0123456789abcdef' for char in command['observation']['assessmentDigest'])):
                    try: private.authority('reasoning_worker_receipt', p['token'], attempt)
                    except Error as exc: receipt_error = exc.code
                    else: raise Error('E_INTEGRITY')
                    try: public.call('worker_submit', p['token'], dict(held, version=VERSION,
                                         assessment_digest=command['observation']['assessmentDigest']))
                    except Error as exc: submit_error = exc.code
                    else: raise Error('E_INTEGRITY')
                    out = {'receiptError': receipt_error, 'submitError': submit_error}
                else:
                    receipt = private.authority('reasoning_worker_receipt', p['token'], attempt)['result']
                    result = public.call('worker_submit', p['token'], dict(held, version=VERSION,
                                         assessment_digest=receipt['assessment_digest']))
                    out = dict(state=result['state'], reportId=result['reportId'], assessmentDigest=receipt['assessment_digest'])
        elif role == 'collector':
            # Read the original pinned local fixture inputs; never receive the server's expected envelope.
            from spikes.vf1.core_bridge import ARTIFACT_KINDS
            from spikes.vf1.run_vf1 import build_job, OMITTED
            from spikes.p4d_rc1.corpus import OBSERVATIONS
            payloads = {'case/' + name: (ROOT / 'examples/mock/06-filter-pagination' / name).read_bytes() for name in ARTIFACT_KINDS}
            record = {'version': 'ra1-authored-record-1.0.0', 'origin': 'authored_fixture',
                'runId': p['run_id'], 'jobId': 'ra1FixtureJob', 'status': 'complete',
                'finishedAt': '2026-11-26T00:00:00Z', 'inputHashes': {name: sha(raw) for name, raw in payloads.items()},
                'execution': {'observations': [{'testId': test, 'outcome': outcome, 'traceText': ''}
                    for test, outcome in OBSERVATIONS + [(OMITTED, 'pass')]]},
                'ingestionIntervention': {'withheldTestIds': [OMITTED], 'appliedBeforeHostRequest': True}}
            raw_record = canonical(record)
            job = build_job(record, sha(raw_record), [OMITTED], payloads)
            execution = {'mode': 'imported', 'inputDigest': p['inputDigest'], 'fixtureId': p['fixture_id'],
                         'jobDigest': digest(job), 'rawRecordSha256': sha(raw_record)}
            body = dict(scope, version=VERSION, **{k: p[k] for k in ('assignment', 'fence', 'effect_nonce')},
                        execution=execution, cleanup={'noExecutionRequired': True, 'mode': 'imported'})
            out = public.call('collector_record', p['token'], body)
            require(out == {'accepted': True, 'cleanupOnly': False, 'executionDigest': digest(execution)}, 'E_INTEGRITY')
        elif role == 'gateway':
            if op == 'admit_claim':
                admitted = private.authority('reasoning_admit', p['token'], dict(attempt, fixture_id=p['fixture_id'], key='admitKey'))
                claimed = private.authority('reasoning_release_claim', p['token'], dict(attempt, expected_attempt_version=1, key='claimKey'))
                out = {'admitted': admitted['result'], 'claimed': claimed['result']}
            else:
                obs = command['observation']
                require(type(obs) is dict and set(obs) == {'attempt_version', 'observation_id'}, 'E_INPUT')
                out = private.authority('reasoning_record', p['token'], dict(attempt, expected_attempt_version=obs['attempt_version'],
                                        observation_id=obs['observation_id'], key='recordKey'))['result']
                require(out['state'] == 'candidate_ready', 'E_INTEGRITY')
        elif role == 'assessor':
            packet = private.authority('reasoning_candidate_read', p['token'], attempt)['result']
            result = public.call('assessment_accept', p['token'], packet)
            require(result['accepted'] is True, 'E_INTEGRITY')
            out = dict(accepted=True, assessmentDigest=result['assessmentDigest'], packetDigest=digest(packet),
                       executionDigest=packet['execution_digest'], bundleDigest=packet['bundle_digest'])
        elif role == 'viewer':
            result = private.authority('reasoning_read', p['token'], attempt)['result']
            out = {'safeDiagnostic': result}
        else:
            received = {operation: private.read(operation, p['token'], dict(scope, artifact_id=p['artifact_id'])
                if operation == 'source_read' else scope) for operation in ('report_read', 'source_read', 'report_export')}
            view = received['report_read']['result']['view']
            provenance = received['report_read']['result']['provenance']
            require(provenance == received['source_read']['result']['provenance'] == received['report_export']['result']['provenance']
                    and provenance['fixtureId'] == 'ra1Fixture', 'E_INTEGRITY')
            require(view['humanDecision'] == 'pending' and view['verification'] == 'failed' and view['hasOpenMandatoryCoverage'], 'E_INTEGRITY')
            rejected = []
            for name in ('downgrade', 'missing_provenance', 'export_tamper', 'wrong_target'):
                envelope = deepcopy(received['report_export'] if name == 'export_tamper' else received['report_read'])
                expected = {'operation': envelope['operation'], 'params': scope}
                if name == 'downgrade': envelope['version'] = 'm50-application-1.1.0'
                elif name == 'missing_provenance': del envelope['result']['provenance']
                elif name == 'export_tamper': envelope['result']['manifest']['runId'] = 'otherRun'
                else: expected = {'operation': envelope['operation'], 'params': dict(scope, run_id='otherRun')}
                try: validate(envelope, expected)
                except (ValueError, KeyError, TypeError): rejected.append(name)
                else: raise Error('E_INTEGRITY')
            denied = []
            for alias in ('vf1-execution-record', 'vf1-coverage-policy'):
                try: private.read('source_read', p['token'], dict(scope, artifact_id=alias))
                except Error as exc:
                    require(exc.code == 'E_DENIED', 'E_INTEGRITY'); denied.append(alias)
                else: raise Error('E_INTEGRITY')
            out = dict(provenance=received['report_read']['result']['provenance'], verification=view['verification'],
                hasOpenMandatoryCoverage=view['hasOpenMandatoryCoverage'], rejected=rejected, denied=denied,
                readDigests={op: digest(value) for op, value in received.items()})
        print(json.dumps(dict(ok=True, pid=os.getpid(), role=role, operation=op, result=out)), flush=True)
    raise Error('E_UNRESOLVED')


if __name__ == '__main__':
    try: main()
    except BaseException as exc:
        print(json.dumps({'ok': False, 'pid': os.getpid(), 'error': getattr(exc, 'code', type(exc).__name__)}), flush=True)
        raise SystemExit(2)
