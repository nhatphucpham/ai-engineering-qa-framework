"""Exact S11-A payload, retained baseline bytes and actual three-row evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PREFIX = {'docs/IMPLEMENTATION-PLAN.md', 'docs/DECISION-LOG.md'}
DOCS = ['docs/RA1-S11A-RESULTS.md', 'docs/NEXT-SESSION-POST-RA1-S11A.md']


def read(path): return json.loads(path.read_text(encoding='utf-8'))
def pin(path):
    raw = path.read_bytes()
    return {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
def git(*args): return subprocess.check_output(['git', *args], cwd=ROOT).decode().strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--capture'); args = parser.parse_args()
    capture = HERE / args.capture if args.capture else None
    if capture and (not re.fullmatch(r'snapshot-r[1-9][0-9]*\.json', args.capture) or capture.exists()):
        parser.error('Use an unused exclusive snapshot-rN.json')
    baseline, review = read(HERE / 'baseline.json'), read(HERE / 'review.json')
    current = args.capture or review['currentSnapshot']
    required = set(DOCS + ['runtime_ra1/integration_authority.py'])
    required |= {'spikes/p4d_ra1_s11a/' + name for name in ('__init__.py', 'server.py', 'actor.py', 'cases.py', 'run.py')}
    required |= {p.relative_to(ROOT).as_posix() for p in HERE.iterdir() if p.is_file()}
    required.add('docs/ra1-s11a-results/' + current)
    failures = []
    def check(ok, why):
        if not ok: failures.append(why)
    changed = []
    for name, expected in baseline['files'].items():
        path = ROOT / name
        if not path.is_file(): failures.append('missing baseline ' + name); continue
        if pin(path) == expected: continue
        changed.append(name); raw = path.read_bytes()
        if name in PREFIX:
            check(len(raw) > expected['bytes'] and hashlib.sha256(raw[-expected['bytes']:]).hexdigest() == expected['sha256'], 'original suffix ' + name)
        elif name == '.gitattributes':
            check(hashlib.sha256(raw[:expected['bytes']]).hexdigest() == expected['sha256'], 'original attributes prefix')
            added = [v for v in raw[expected['bytes']:].decode().splitlines() if v and not v.startswith('#')]
            # A scoped wildcard preserves raw bytes for every current and
            # historical snapshot without a self-referential per-file rule.
            attributes_required = required - {'docs/ra1-s11a-results/' + current}
            attributes_required = {v for v in attributes_required if not re.fullmatch(r'docs/ra1-s11a-results/snapshot-r[1-9][0-9]*\.json', v)}
            wanted = {'/' + v + ' -text whitespace=blank-at-eol,blank-at-eof,space-before-tab,cr-at-eol' for v in attributes_required}
            wanted.add('/docs/ra1-s11a-results/snapshot-r*.json -text whitespace=blank-at-eol,blank-at-eof,space-before-tab,cr-at-eol')
            check(set(added) == wanted and len(added) == len(wanted), 'exact new attributes')
        else: failures.append('changed baseline ' + name)
    check(set(changed) == PREFIX | {'.gitattributes'}, 'only approved old-file edits')
    actual = set(git('ls-files').splitlines()) | set(git('ls-files', '--others', '--exclude-standard').splitlines())
    check(actual - set(baseline['files']) == required - ({capture.relative_to(ROOT).as_posix()} if capture else set()), 'exact new scope')
    check(git('rev-parse', 'HEAD') == baseline['head'] and git('branch', '--show-current') == 'master', 'baseline Git')
    check(not git('diff', '--cached', '--name-only'), 'no staged development output')
    campaign = read(HERE / review['currentCampaign'])
    check(campaign['status'] == 'PASS' and len(campaign['checks']) == 3, 'actual I01 three ports')
    check(campaign['inputsBefore'] == campaign['inputsAfter'], 'campaign before/after pins')
    for name, expected in campaign['inputsBefore'].items(): check(pin(ROOT / name)['sha256'] == expected, 'current campaign pin ' + name)
    check(campaign['databaseFinalStatus'] == 'STOPPED' and campaign['databaseStopped'], 'actual final DB stop')
    scope = campaign['actualScope']
    check(scope['actualRows'] == 3 and scope['remainingNotRun'] == 24 and scope['serverProcesses'] == 3
          and scope['seededAssignmentOrExecution'] is False and scope['qaModelInvocations'] == 0, 'integration scope')
    namespaces = []
    for port in ('local_host', 'openai', 'anthropic'):
        row = campaign['checks']['I01_' + port]; namespaces.append(row['schema'])
        check(row['status'] == 'PASS' and row['id'] == 'I01' and row['port'] == port, 'row ' + port)
        check(row['created']['configVersion'] == row['created']['policyVersion'] == 1 and row['configured'] == {'configVersion': 2, 'policyVersion': 2}, 'actual version order ' + port)
        check(row['v1EmptyScopeDenied'] and row['staleV1TargetStartDenied'], 'actual denied scope/version ' + port)
        check(row['consumed']['run']['effect_state'] == 'consumed' and row['consumed']['run']['incident'] is True
              and row['consumed']['counts']['rt_executions'] == 0, 'real worker effect admission ' + port)
        check(row['collected']['accepted'] is True and row['collected']['cleanupOnly'] is False
              and row['collected']['executionDigest'] == row['assessment']['executionDigest'], 'actual collector binding ' + port)
        check(row['release']['ok'] and row['release']['result']['invocations'] == 1
              and 0 < row['release']['result']['frameBytes'] <= 65536, 'actual positive sink receipt ' + port)
        check(row['assessment']['assessmentDigest'] == row['published']['assessmentDigest'] and row['assessment']['accepted'] is True, 'original assessor to worker digest ' + port)
        counts = row['completed']['counts']
        check(all(value == (2 if table == 'rt_intakes' else 1) for table, value in counts.items()), 'single own-run records; historical stale intake retained ' + port)
        check(sum(e['event'] == 'report_ready' for e in row['completed']['events']) == 1, 'one report event ' + port)
        check(row['viewer']['provenance'] == {'evidenceMode': 'imported', 'observationOrigin': 'authored_fixture', 'reasoningOrigin': 'authored_fixture',
              'executionObserved': False, 'humanDecision': 'pending', 'fixtureId': 'ra1Fixture'} and row['viewer']['verification'] == 'failed'
              and row['viewer']['hasOpenMandatoryCoverage'] is True and len(row['viewer']['rejected']) == 4 and len(row['viewer']['denied']) == 2, 'actual Viewer provenance and rejection ' + port)
        check(row['serverStopped']['stopped'] is True and row['pids']['server'] != row['pids']['scheduler']
              and row['pids']['worker'] != row['pids']['server'], 'real server/worker process and stop ' + port)
    check(len(set(namespaces)) == 3, 'distinct exclusive namespaces')
    regression = read(HERE / 'regression-r1.json')
    check(regression['status'] == 'PASS' and regression['tests'] == 99 and regression['failures'] == regression['errors'] == regression['skipped'] == 0, '99 regressions')
    check(regression['inputsBefore'] == regression['inputsAfter'], 'regression pins')
    for name, expected in regression['inputsBefore'].items(): check(pin(ROOT / name)['sha256'] == expected, 'current regression pin ' + name)
    overlay = read(HERE / 'acceptance-overlay.json'); original = read(ROOT / 'docs/ra1-design/acceptance.json')
    expected_i01 = 'PASS' if review['status'] == 'DONE' and review['verdict'] == 'CLEAN' else 'PENDING_REVIEW'
    check(len(overlay['cases']) == len(original['cases']) == 27 and all((a['id'], a.get('port')) == (b['id'], b.get('port'))
        and b['status'] == (expected_i01 if a['id'] == 'I01' else 'NOT_RUN') for a, b in zip(original['cases'], overlay['cases'])), '3 I01 lifecycle status / 24 NOT_RUN overlay')
    check(all(row.get('evidence') == review['currentCampaign'] and row.get('check') == 'I01_' + row.get('port')
        for row in overlay['cases'] if row['id'] == 'I01'), 'overlay points at reviewed campaign')
    links = 0
    for name in DOCS:
        for link in re.findall(r'\]\(([^)]+)\)', (ROOT / name).read_text(encoding='utf-8')):
            if not link.startswith(('https://', '#')):
                links += 1; target = ((ROOT / name).parent / link.split('#')[0]).resolve()
                check(target.is_file() or (capture is not None and target == capture.resolve()), 'local link ' + link)
    names = sorted(required - {'docs/ra1-s11a-results/review.json', 'docs/ra1-s11a-results/' + current} | PREFIX | {'.gitattributes'})
    payload = {name: pin(ROOT / name) for name in names}
    for name in names:
        raw = (ROOT / name).read_bytes()
        if name != 'docs/ra1-s11a-results/regression-r1.json':
            check(raw.endswith(b'\n') and not raw.endswith(b'\n\n') and all(v.rstrip(b' \t') == v for v in raw.splitlines()), 'whitespace ' + name)
    if not capture: check(payload == read(HERE / current)['payload'], 'retained payload match')
    check(subprocess.run(['git', 'diff', '--check'], cwd=ROOT, capture_output=True).returncode == 0, 'git diff --check')
    result = {'version': 'ra1-s11a-snapshot-1', 'status': 'FAIL' if failures else 'PASS', 'baselineFiles': len(baseline['files']),
        'unchangedFiles': len(baseline['files']) - len(changed), 'bytePreservingEdits': changed, 'campaignSourcePins': len(campaign['inputsBefore']),
        'regressionTests': 99, 'runtimeAcceptanceCasesExecuted': 3, 'runtimeAcceptanceCasesNotRun': 24,
        'databaseFinalStatus': campaign['databaseFinalStatus'], 'links': links, 'payload': payload, 'failures': failures,
        'fullP4D': 'OPEN', 'productMilestones': '7/12', 'humanDecision': 'pending'}
    if capture:
        with capture.open('x', encoding='utf-8', newline='\n') as stream: stream.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'payload'}, indent=2))
    raise SystemExit(bool(failures))


if __name__ == '__main__': main()
