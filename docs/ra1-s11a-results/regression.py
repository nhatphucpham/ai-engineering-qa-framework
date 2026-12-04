"""Necessary frozen core/candidate regression; no shared SQL, provider or QA job."""
import io
import json
from pathlib import Path
import sys
import time
import unittest
import hashlib

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'tools'), str(ROOT / '.cache/s2/deps'), str(ROOT / '.cache/s6/deps')]


def pins():
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for directory in ('tools', 'qa_core', 'runtime_candidate') for p in sorted((ROOT / directory).glob('*.py'))}


if __name__ == '__main__':
    target = Path(__file__).parent / 'regression-r1.json'
    if target.exists(): raise SystemExit('Exclusive output already exists')
    before = pins(); output = io.StringIO(); start = time.monotonic()
    names = ['test_contracts', 'test_json_input', 'test_publication', 'test_reports', 'test_rules', 'test_rules_v2',
        'test_runtime_reports', 'test_s1_harness'] + ['runtime_candidate.' + name for name in
        ('test_checkpoint', 'test_execution_projection', 'test_fixed_executor', 'test_fresh_fixture',
         'test_native_handoff', 'test_publication', 'test_readside', 'test_transport')]
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    after = pins()
    ok = result.wasSuccessful() and result.testsRun == 99 and not result.skipped and before == after
    evidence = {'version': 'ra1-s11a-regression-1', 'status': 'PASS' if ok else 'ERROR',
        'tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
        'skipped': len(result.skipped), 'output': output.getvalue(), 'elapsedSeconds': time.monotonic() - start,
        'inputsBefore': before, 'inputsAfter': after}
    with target.open('x', encoding='utf-8') as stream: json.dump(evidence, stream, indent=2)
    print(json.dumps({k: v for k, v in evidence.items() if k not in ('output', 'inputsBefore', 'inputsAfter')}))
    raise SystemExit(0 if ok else 2)
