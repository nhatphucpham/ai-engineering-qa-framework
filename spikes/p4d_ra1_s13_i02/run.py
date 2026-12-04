"""Exclusive actual I02 assessor-epoch revocation campaign; synthetic only."""
from pathlib import Path
import json
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'spikes/s2')]
from local import command, inventory, read_config, start
from runtime_candidate.common import canonical, require, sha
from runtime_candidate.database import stop_database
from spikes.p4d_g1.lifecycle import finish


def status():
    cfg = read_config(False)
    try:
        command('pg_ctl', '-D', cfg['data'], 'status')
    except subprocess.CalledProcessError as exc:
        require(exc.returncode == 3, 'E_UNRESOLVED')
        return 'STOPPED'
    read_config(True)
    return 'RUNNING'


def pins():
    paths = set()
    for name in ('runtime_ra1', 'spikes/p4d_ra1_s4', 'spikes/p4d_ra1_s5a', 'spikes/p4d_ra1_s5b', 'spikes/p4d_ra1_s6', 'spikes/p4d_ra1_s7', 'spikes/p4d_ra1_s8a', 'spikes/p4d_ra1_s8b', 'spikes/p4d_ra1_s9', 'spikes/p4d_ra1_s10', 'spikes/p4d_ra1_s11a', 'spikes/p4d_ra1_s12_i02', 'spikes/p4d_ra1_s13_i02', 'runtime_candidate', 'qa_core', 'spikes/s6b', 'spikes/s2', 'spikes/p4d_ra1_s2', 'spikes/p4d_ra1_s3', 'spikes/p4d_rc1', 'spikes/vf1', 'spikes/hc1'):
        paths.update(p for p in (ROOT / name).glob('*') if p.suffix in ('.py', '.sql', '.json'))
    paths.update(ROOT / p for p in ('docs/P4D-RA1-PROTOCOL.md', 'docs/ra1-design/corpus_probe.py', 'schemas/ra1-authored-record-v1.schema.json', 'spikes/p4d_g1/lifecycle.py', 'docs/ra1-design/request-specimens.json', 'schemas/ra1-authority-request-v1.schema.json'))
    paths.update(ROOT / p for p in ('schemas/qa-contract-v2.schema.json', 'schemas/qa-assessment-v1.schema.json', 'schemas/qa-assessment-v2.schema.json', 'schemas/qa-offline-report-v1.schema.json', 'schemas/qa-runtime-report-v1.schema.json', 'schemas/qa-prepared-report-v1.schema.json', 'schemas/qa-publication-package-v1.schema.json', 'spikes/hc1/HOST-INSTRUCTIONS.md'))
    paths.update(p for p in (ROOT / 'examples/mock/06-filter-pagination').rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    paths.add(ROOT / 'docs/ra1-design/acceptance.json')
    paths.add(ROOT / 'docs/P4D-RA1-ACCEPTANCE.md')
    return {p.relative_to(ROOT).as_posix(): sha(p.read_bytes()) for p in sorted(paths)}


def main():
    require(len(sys.argv) == 2)
    name = sys.argv[1]
    require(Path(name).name == name and name.startswith('i02-epoch-20261204-r') and name.endswith('.json'))
    destination = ROOT / 'docs/ra1-i02-results' / name
    require(not destination.exists(), 'E_CONFLICT')
    destination.parent.mkdir(exist_ok=True)
    workspace = ROOT / '.cache/p4d_g1' / ('ra1-' + destination.stem)
    require(workspace.resolve().parent == (ROOT / '.cache/p4d_g1').resolve(), 'E_INPUT')
    workspace.mkdir(exist_ok=False)
    evidence = {'version': 'ra1-i02-evidence-1.0.0', 'status': 'RUNNING',
        'scope': 'actual I02 post-acceptance assessor-epoch revocation probe slice across three ports; full I02 acceptance rows remain NOT_RUN',
        'classification': 'synthetic_only', 'baseline': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip(),
        'budget': {'maxTLSGroups': 3, 'maxTLSConnections': 256, 'maxNamespaces': 3, 'maxPublicReadDrivers': 96, 'maxPublicAssessmentRequests': 64, 'maxPublicWorkerSubmitRequests': 96, 'workAdmissionDeadlineSeconds': 600, 'childTimeoutSeconds': 25,
                   'statementTimeoutSeconds': 15, 'cleanupOuterTimeoutSeconds': 260,
                   'automaticRetries': 0, 'legacyUnguardedAssessmentDispatches': 0, 'qaModelInvocations': 0},
        'checks': {}, 'inputsBefore': pins(), 'workspace': str(workspace)}
    cases = None
    attempted = False
    forbidden = []
    begin = time.monotonic()
    try:
        evidence['preflight'] = inventory()
        require(evidence['preflight']['toolchainReady'], 'E_DEPENDENCY')
        cfg = read_config(False)
        evidence['cluster'] = {'kind': cfg['kind'], 'dataPath': cfg['data'],
                               'markerSha256': sha(cfg['marker'].encode()), 'database': cfg['database']}
        evidence['databaseBefore'] = status()
        require(evidence['databaseBefore'] == 'STOPPED', 'E_UNRESOLVED')
        sys.path.insert(0, str(ROOT / 'spikes/s6b'))
        from preflight_b import inventory as identity_inventory
        evidence['identityPreflight'] = identity_inventory()
        require(evidence['identityPreflight']['ready'], 'E_DEPENDENCY')
        from runtime_ra1.transport import compatibility
        evidence['compatibility'] = compatibility()
        sys.path.insert(0,str(ROOT / '.cache/s6/deps'))
        import cryptography
        from psycopg._capabilities import capabilities
        require(capabilities.has_cancel_safe(),'E_DEPENDENCY')
        evidence['TLSPreflight']={'cryptographyVersion':cryptography.__version__,'boundedCancelReady':True}
        from .cases import Cases  # All import prerequisites checked before DB start.
        plan = {'baseline': evidence['baseline'], 'inputs': evidence['inputsBefore'],
                'cluster': evidence['cluster'], 'budget': evidence['budget'], 'workspace': str(workspace)}
        with (workspace / 'pre-effect-plan.json').open('xb') as stream:
            stream.write(canonical(plan))
        attempted = True
        start()
        cases = Cases(workspace, evidence['checks'], begin + 600, forbidden, pins=evidence['inputsBefore'])
        evidence['actualScope'] = cases.run()
        require(len(evidence['checks']) == 3 and time.monotonic() - begin < 600, 'E_BUDGET')
        evidence['status'] = 'PASS'
    except Exception as exc:
        evidence.update(status='ERROR', errorType=type(exc).__name__, stage=cases.stage if cases else 'preflight', diagnostic=traceback.format_exc())
        if cases is not None: evidence['diagnostics'] = cases.diagnostics
    finally:
        finish(evidence, attempted=attempted, close=lambda: cases.close() if cases else None,
               pins=pins, observe=status, stop=stop_database)
    evidence['elapsedSeconds'] = time.monotonic() - begin
    with destination.open('xb') as stream:
        encoded = canonical(evidence) + b'\n'
        require(not any(secret in encoded or secret.hex().encode() in encoded for secret in forbidden), 'E_INTEGRITY')
        stream.write(encoded)
    print(json.dumps({'status': evidence['status'], 'groups': len(evidence['checks']),
                     'seconds': evidence['elapsedSeconds'], 'databaseStopped': evidence.get('databaseStopped'),
                     'diagnostic': evidence.get('diagnostic')}, indent=2))
    return 0 if evidence['status'] == 'PASS' else 2


if __name__ == '__main__':
    raise SystemExit(main())
