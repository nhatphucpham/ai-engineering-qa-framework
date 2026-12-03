"""Read-only exact S10 package/baseline verification; exclusive optional capture."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PREFIX = {'docs/IMPLEMENTATION-PLAN.md', 'docs/DECISION-LOG.md'}
DOCS = ['docs/RA1-S10-RESULTS.md', 'docs/NEXT-SESSION-POST-RA1-S10.md', 'runtime_ra1/TLS-S10.md', 'docs/NEXT-SESSION-RA1-S10-CHECKPOINT.md']


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def pin(path):
    raw = path.read_bytes()
    return {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT).decode().strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture')
    args = parser.parse_args()
    capture = HERE / args.capture if args.capture else None
    if capture and (not re.fullmatch(r'snapshot-r[1-9][0-9]*\.json', args.capture) or capture.exists()):
        parser.error('Use an unused exclusive snapshot-rN.json; no evidence overwrite')
    baseline = read(HERE / 'baseline.json')
    review = read(HERE / 'review.json')
    current = args.capture or review['currentSnapshot']
    required = set(DOCS + ['runtime_ra1/transport.py','runtime_ra1/transport_client.py','runtime_ra1/transport_compatibility.json',
        'spikes/p4d_ra1_s10/__init__.py','spikes/p4d_ra1_s10/cases.py','spikes/p4d_ra1_s10/actor.py','spikes/p4d_ra1_s10/run.py'])
    required |= {'docs/ra1-s10-results/' + name for name in ('baseline.json','review.json','verify.py',
        's10-20261203-r1.json','s10-20261203-r2.json','s10-20261203-r3.json','regression-r1.json','checkpoint-r1.json','checkpoint-r2.json',current)}
    required |= {p.relative_to(ROOT).as_posix() for p in HERE.glob('snapshot-r*.json')}
    failures = []
    def check(value, message):
        if not value:
            failures.append(message)
    changed = []
    for name, expected in baseline['files'].items():
        path = ROOT / name
        if not path.is_file():
            failures.append('missing baseline ' + name)
            continue
        if pin(path) == expected:
            continue
        changed.append(name)
        raw = path.read_bytes()
        if name in PREFIX:
            check(len(raw) > expected['bytes'] and hashlib.sha256(raw[-expected['bytes']:]).hexdigest() == expected['sha256'],
                  'original suffix ' + name)
        elif name == '.gitattributes':
            check(hashlib.sha256(raw[:expected['bytes']]).hexdigest() == expected['sha256'], 'attributes original prefix')
            added = [s for s in raw[expected['bytes']:].decode().splitlines() if s and not s.startswith('#')]
            wanted = {'/' + name + ' -text whitespace=blank-at-eol,blank-at-eof,space-before-tab,cr-at-eol' for name in required}
            check(set(added) == wanted and len(added) == len(wanted), 'exact new attributes')
        else:
            failures.append('changed baseline ' + name)
    check(set(changed) == PREFIX | {'.gitattributes'}, 'only approved prefix/append changes')
    actual = set(git('ls-files').splitlines()) | set(git('ls-files', '--others', '--exclude-standard').splitlines())
    check(actual - set(baseline['files']) <= required, 'new file scope')
    check(git('rev-parse', 'HEAD') == baseline['head'] and git('branch', '--show-current') == 'master', 'baseline Git')
    check(not git('diff', '--cached', '--name-only'), 'no staged development output')
    for name in required:
        check((ROOT / name).is_file() or ROOT / name == capture, 'required output ' + name)
    evidence = read(HERE / 's10-20261203-r3.json')
    check(evidence['status'] == 'PASS' and len(evidence['checks']) == 15
          and all(v['status'] == 'PASS' for v in evidence['checks'].values()), 'actual fifteen TLS reference groups')
    check(evidence['inputsBefore'] == evidence['inputsAfter'], 'campaign before/after pins')
    for name, expected in evidence['inputsBefore'].items():
        check(pin(ROOT / name)['sha256'] == expected, 'current campaign pin ' + name)
    check(evidence['databaseStopped'] and evidence['databaseFinalStatus'] == 'STOPPED', 'actual final DB stop')
    startup = read(ROOT / 'runtime_ra1/transport_compatibility.json')
    check(len(startup['files']) == 7, 'explicit code/schema/instruction startup closure')
    for name, expected in startup['files'].items():
        check(pin(ROOT / name)['sha256'] == expected and evidence['inputsBefore'].get(name) == expected, 'current startup/campaign pin ' + name)
    parent = read(ROOT / 'runtime_ra1/acceptance_compatibility.json')
    check(len(parent['files']) == 57, 'inherited acceptance code/schema/instruction closure')
    for name, expected in parent['files'].items():
        check(pin(ROOT / name)['sha256'] == expected and evidence['inputsBefore'].get(name) == expected, 'parent startup/campaign pin ' + name)
    intermediate = read(ROOT / 'runtime_ra1/worker_receipt_compatibility.json')
    check(len(intermediate['files']) == 7, 'inherited worker receipt closure')
    for name, expected in intermediate['files'].items():
        check(pin(ROOT / name)['sha256'] == expected and evidence['inputsBefore'].get(name) == expected, 'intermediate startup/campaign pin ' + name)
    read_profile = read(ROOT / 'runtime_ra1/read_compatibility.json')
    check(len(read_profile['files']) == 7, 'inherited read profile closure')
    for name, expected in read_profile['files'].items():
        check(pin(ROOT / name)['sha256'] == expected and evidence['inputsBefore'].get(name) == expected, 'read startup/campaign pin ' + name)
    publication = read(ROOT / 'runtime_ra1/publication_compatibility.json')
    check(len(publication['files']) == 7, 'inherited publication profile closure')
    for name, expected in publication['files'].items():
        check(pin(ROOT / name)['sha256'] == expected and evidence['inputsBefore'].get(name) == expected, 'publication startup/campaign pin ' + name)
    scope = evidence['actualScope']
    check(scope['actualHTTPTransportTested'] is True and scope['actualServerProcessRestartTested'] is False
        and scope['seededAssignmentAndCollectorFacts'] is True and scope['seededOriginalHeldLease'] is True
        and scope['ordinaryWorkerDispatches'] == scope['qaModelInvocations'] == 0 and scope['fullRA1CasesNotRun'] == 27
        and scope['partialFrameAccountingSupported'] is False and 0<scope['namespaces']<=18, 'explicit TLS foundation limits')
    pids=[]
    for port in ('local_host','openai','anthropic'):
        group=evidence['checks']['T02_actual_TLS_'+port];actual=group['independentClientPids'];pids.extend(actual)
        check(len(actual)==3 and len(set(actual))==3 and all(type(p) is int and p>0 and p!=scope['serverPid'] for p in actual)
            and group['actualPrivateGatewayLifecycle'] is True and group['actualNetworkCandidateThenPublicAcceptanceAndSubmit'] is True
            and 0<group['maxPlaintextTLSSend']<=4096,'actual independent per-port TLS actors '+port)
    check(pids==scope['independentActorPids'] and len(pids)==9,'nine invocations; no global PID uniqueness assertion')
    shutdown=evidence['checks']['T10_bounded_incomplete_request_shutdown']
    check(shutdown['seconds']<5 and shutdown['sharedAppClosedExactlyOnce'] is True and shutdown['duplicateLiveServeDenied'] is True
        and shutdown['failedStartRetryNoWrapperStack'] is True,'actual bounded shutdown and ownership')
    from datetime import datetime
    timing=evidence['checks']['T13_final_TLS_body_expiry_and_partial_marker']['actualClientBodyProof']
    check(len(timing)==2 and {v['mode'] for v in timing}=={'expiry','partial_marker'},'two actual TLS timing variants')
    for row in timing:
        check(row['expectedSha256']==row['receivedSha256'] and 0<row['receivedBytes']<=65536
            and row['completeTerminalMarkers']==0,'actual incomplete peer frame equality '+row['mode'])
        if row['mode']=='expiry':
            witness=row['expiryWitness']
            check(len(witness)==1 and witness[0]['expired'] is True and datetime.fromisoformat(witness[0]['observedAt'])>=datetime.fromisoformat(witness[0]['expiresAt'])
                and row['terminalPrefixHex']==[],'independent actual final-body expiry witness')
        else:check(row['terminalPrefixHex']==['300d'] and row['expiryWitness']==[],'actual partial terminal marker bytes')
    check(evidence['TLSPreflight']['boundedCancelReady'] is True,'nonblocking cancellation prerequisite')
    regression = read(HERE / 'regression-r1.json')
    check(regression['status'] == 'PASS' and regression['tests'] == 99
          and regression['failures'] == regression['errors'] == regression['skipped'] == 0, 'unit regression')
    check(regression['inputsBefore'] == regression['inputsAfter'], 'regression before/after pins')
    for name, expected in regression['inputsBefore'].items():
        check(pin(ROOT / name)['sha256'] == expected, 'current regression pin ' + name)
    check(read(HERE / 's10-20261203-r1.json')['status']=='ERROR' and len(read(HERE / 's10-20261203-r1.json')['checks'])==5
        and read(HERE / 's10-20261203-r1.json')['databaseFinalStatus']=='STOPPED','historical cold-owner oracle error retained')
    check(read(HERE / 's10-20261203-r2.json')['status']=='ERROR' and len(read(HERE / 's10-20261203-r2.json')['checks'])==11
        and read(HERE / 's10-20261203-r2.json')['databaseFinalStatus']=='STOPPED','historical real shutdown failure retained')
    check(all(read(HERE / n)['status']=='PENDING_NOT_DONE' for n in ('checkpoint-r1.json','checkpoint-r2.json')),'historical pending checkpoints retained')
    links = 0
    for name in DOCS:
        for link in re.findall(r'\]\(([^)]+)\)', (ROOT / name).read_text(encoding='utf-8')):
            if not link.startswith(('https://', '#')):
                links += 1
                target = ((ROOT / name).parent / link.split('#')[0]).resolve()
                check(target.is_file() or (capture is not None and target == capture.resolve()), 'local link ' + link)
    names = sorted((required - {'docs/ra1-s10-results/review.json', 'docs/ra1-s10-results/' + current})
                   | PREFIX | {'.gitattributes'})
    payload = {name: pin(ROOT / name) for name in names}
    for name in names:
        raw = (ROOT / name).read_bytes()
        check(raw.endswith(b'\n') and not raw.endswith(b'\n\n')
              and all(line.rstrip(b' \t') == line for line in raw.splitlines()), 'whitespace ' + name)
    if not capture:
        check(payload == read(HERE / current)['payload'], 'exact retained payload match')
    diff = subprocess.run(['git', 'diff', '--check'], cwd=ROOT, capture_output=True)
    check(diff.returncode == 0, 'git diff --check')
    result = {'version': 'ra1-s10-snapshot-1.0.0', 'status': 'FAIL' if failures else 'PASS',
        'baselineFiles': len(baseline['files']), 'unchangedFiles': len(baseline['files']) - len(changed),
        'bytePreservingEdits': changed, 'tlsReferenceGroups': 15, 'campaignSourcePins': len(evidence['inputsBefore']),
        'regressionTests': 99, 'runtimeAcceptanceCasesExecuted': 0, 'runtimeAcceptanceCasesNotRun': 27,
        'databaseFinalStatus': evidence['databaseFinalStatus'], 'links': links, 'payload': payload,
        'snapshotComparison': 'NEW' if capture else 'MATCH' if not failures else 'FAIL', 'failures': failures,
        'fullP4D': 'OPEN', 'productMilestones': '7/12', 'humanDecision': 'pending'}
    if capture:
        with capture.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'payload'}, ensure_ascii=False, indent=2))
    raise SystemExit(bool(failures))


if __name__ == '__main__':
    main()
