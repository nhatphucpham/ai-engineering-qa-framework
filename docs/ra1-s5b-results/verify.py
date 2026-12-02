"""Read-only exact S5-B package/baseline verification; exclusive optional capture."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PREFIX = {'docs/IMPLEMENTATION-PLAN.md', 'docs/DECISION-LOG.md'}
DOCS = ['docs/RA1-S5B-RESULTS.md', 'docs/NEXT-SESSION-POST-RA1-S5B.md', 'runtime_ra1/RESPONSE-S5B.md']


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
    required = set(DOCS + ['runtime_ra1/response_storage.py', 'runtime_ra1/response_schema.sql',
        'runtime_ra1/response_compatibility.json', 'runtime_ra1/response.py',
        'spikes/p4d_ra1_s5b/__init__.py', 'spikes/p4d_ra1_s5b/cases.py',
        'spikes/p4d_ra1_s5b/run.py'])
    required |= {'docs/ra1-s5b-results/' + name for name in ('baseline.json', 'review.json', 'verify.py',
        's5b-20261202-r1.json', 's5b-20261202-r2.json', 'regression-r1.json', current)}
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
    evidence = read(HERE / 's5b-20261202-r2.json')
    check(evidence['status'] == 'PASS' and len(evidence['checks']) == 29
          and all(v['status'] == 'PASS' for v in evidence['checks'].values()), 'actual twenty-nine response groups')
    check(evidence['inputsBefore'] == evidence['inputsAfter'], 'campaign before/after pins')
    for name, expected in evidence['inputsBefore'].items():
        check(pin(ROOT / name)['sha256'] == expected, 'current campaign pin ' + name)
    check(evidence['databaseStopped'] and evidence['databaseFinalStatus'] == 'STOPPED', 'actual final DB stop')
    check(evidence['actualScope']['ordinaryWorkerDispatches'] == 0 and evidence['actualScope']['fullRA1CasesNotRun'] == 27,
          'scope stays response only')
    check(evidence['actualScope']['qaModelInvocations'] == 0
          and evidence['actualScope']['partialFrameAccountingSupported'] is False
          and evidence['actualScope']['seededAssignmentAndCollectorFacts'] is True
          and evidence['actualScope']['actualProcessRestartTested'] is False, 'explicit response fixture limits')
    regression = read(HERE / 'regression-r1.json')
    check(regression['status'] == 'PASS' and regression['tests'] == 99
          and regression['failures'] == regression['errors'] == regression['skipped'] == 0, 'unit regression')
    check(regression['inputsBefore'] == regression['inputsAfter'], 'regression before/after pins')
    for name, expected in regression['inputsBefore'].items():
        check(pin(ROOT / name)['sha256'] == expected, 'current regression pin ' + name)
    check(read(HERE / 's5b-20261202-r1.json')['status'] == 'PASS' and len(read(HERE / 's5b-20261202-r1.json')['checks']) == 27, 'historical pre-final pass retained')
    links = 0
    for name in DOCS:
        for link in re.findall(r'\]\(([^)]+)\)', (ROOT / name).read_text(encoding='utf-8')):
            if not link.startswith(('https://', '#')):
                links += 1
                check(((ROOT / name).parent / link.split('#')[0]).is_file(), 'local link ' + link)
    names = sorted((required - {'docs/ra1-s5b-results/review.json', 'docs/ra1-s5b-results/' + current})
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
    result = {'version': 'ra1-s5b-snapshot-1.0.0', 'status': 'FAIL' if failures else 'PASS',
        'baselineFiles': len(baseline['files']), 'unchangedFiles': len(baseline['files']) - len(changed),
        'bytePreservingEdits': changed, 'responseGroups': 29, 'campaignSourcePins': len(evidence['inputsBefore']),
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
