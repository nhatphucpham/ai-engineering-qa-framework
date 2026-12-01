"""Fresh S3 intent-only profile, no migration of S1/S2 foundation namespaces."""
from pathlib import Path
import re
from runtime_candidate.common import Error, digest, require, sha, strict_json
from .control_storage import ControlStore

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'ra1-intent-foundation-1.0.0'
PIN_PATHS = ('runtime_ra1/control_storage.py', 'runtime_ra1/control_schema.sql',
    'runtime_ra1/control_compatibility.json', 'runtime_ra1/management.py', 'runtime_ra1/wire.py',
    'runtime_ra1/intent_storage.py', 'runtime_ra1/intent_schema.sql', 'runtime_ra1/admission.py',
    'schemas/ra1-authored-record-v1.schema.json', 'spikes/vf1/run_vf1.py',
    'spikes/vf1/core_bridge.py', 'spikes/p4d_rc1/contracts.py', 'spikes/p4d_rc1/common.py',
    'spikes/hc1/orchestrator.py', 'runtime_candidate/application.py')
TABLES = ('ra1_fixture_catalog', 'ra1_budget_accounts', 'ra1_attempts', 'ra1_private_receipts', 'ra1_derivation_registry')


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'intent_compatibility.json').read_bytes())
        require(isinstance(value, dict) and set(value) == {'version', 'files'} and value['version'] == PROFILE
                and isinstance(value['files'], dict) and set(value['files']) == set(PIN_PATHS), 'E_DEPENDENCY')
        for name, pin in value['files'].items():
            require(type(pin) is str and re.fullmatch('[a-f0-9]{64}', pin)
                    and sha((ROOT / name).read_bytes()) == pin, 'E_DEPENDENCY')
        return value
    except Error:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise Error('E_DEPENDENCY') from None


class IntentStore(ControlStore):
    def __init__(self, *args, **kwargs):
        self.intent_compatibility = compatibility()
        super().__init__(*args, **kwargs)

    def _notify(self, stage):
        super()._notify(stage)
        if stage == 'metadata_written':
            self.conn.execute((Path(__file__).parent / 'intent_schema.sql').read_text(encoding='utf-8'))

    def _metadata(self):
        return dict(super()._metadata(), profile=PROFILE, scope='admission_only',
                    intentCompatibilityDigest=digest(self.intent_compatibility))

    def _ready_marker(self):
        return dict(super()._ready_marker(), profile=PROFILE)

    def _bootstrap(self):
        try:
            marker = strict_json((self.root / 'ra1-bootstrap.json').read_bytes())
            require(isinstance(marker, dict) and set(marker) == {'profile', 'schema', 'phase', 'instance', 'metadataDigest'}
                    and marker['profile'] == PROFILE and marker['schema'] == self.schema and marker['phase'] == 'ready'
                    and isinstance(marker['instance'], str) and re.fullmatch('[a-f0-9]{32}', marker['instance'])
                    and isinstance(marker['metadataDigest'], str) and re.fullmatch('[a-f0-9]{64}', marker['metadataDigest']),
                    'E_UNRESOLVED')
            return marker
        except (OSError, ValueError, TypeError, KeyError):
            raise Error('E_UNRESOLVED') from None

    def _profile(self):
        require(compatibility() == self.intent_compatibility, 'E_DEPENDENCY')
        super()._profile()
        rows = self.conn.execute('''SELECT table_name FROM information_schema.tables
            WHERE table_schema=%s AND table_name=ANY(%s) AND table_type='BASE TABLE' ''',
            (self.schema, list(TABLES))).fetchall()
        require({r['table_name'] for r in rows} == set(TABLES), 'E_INTEGRITY')
        constraints = self.conn.execute('''SELECT c.relname,k.contype,count(*) AS n FROM pg_catalog.pg_constraint k
            JOIN pg_catalog.pg_class c ON c.oid=k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND k.contype IN ('p','f','c','u')
            GROUP BY c.relname,k.contype''', (self.schema, list(TABLES))).fetchall()
        expected = {'ra1_fixture_catalog': {'p': 1, 'f': 1}, 'ra1_budget_accounts': {'p': 1, 'f': 2, 'c': 7},
                    'ra1_attempts': {'p': 1, 'u': 2, 'f': 2, 'c': 3}, 'ra1_private_receipts': {'p': 1},
                    'ra1_derivation_registry': {'p': 1, 'f': 1}}
        require({(r['relname'], r['contype']): r['n'] for r in constraints}
                == {(table, kind): count for table, kinds in expected.items() for kind, count in kinds.items()}, 'E_INTEGRITY')
