"""S5-A accounting-only foundation, new namespace/profile; prior sources immutable."""
from pathlib import Path
import re
from runtime_candidate.common import Error, digest, require, sha, strict_json
from .release_storage import ReleaseStore
from .control_storage import ControlStore

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'ra1-accounting-foundation-1.0.0'
PIN_PATHS = ('runtime_ra1/release_storage.py', 'runtime_ra1/release_schema.sql', 'runtime_ra1/release.py',
             'runtime_ra1/release_compatibility.json', 'runtime_ra1/accounting_storage.py',
             'runtime_ra1/accounting_schema.sql', 'runtime_ra1/accounting.py')
TABLES = ('ra1_usage_ledger', 'ra1_usage_enrollments', 'ra1_usage_observations', 'ra1_sink_provenance')


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'accounting_compatibility.json').read_bytes())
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


class AccountingStore(ReleaseStore):
    def __init__(self, *args, **kwargs):
        self.accounting_compatibility = compatibility()
        super().__init__(*args, **kwargs)

    def _notify(self, stage):
        ControlStore._notify(self, stage)
        if stage == 'metadata_written':
            self.conn.execute((Path(__file__).parent / 'accounting_schema.sql').read_text(encoding='utf-8'))

    def _metadata(self):
        return dict(super()._metadata(), profile=PROFILE, scope='accounting_only',
                    accountingCompatibilityDigest=digest(self.accounting_compatibility))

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
        require(compatibility() == self.accounting_compatibility, 'E_DEPENDENCY')
        super()._profile()
        rows = self.conn.execute('''SELECT table_name FROM information_schema.tables
            WHERE table_schema=%s AND table_name=ANY(%s) AND table_type='BASE TABLE' ''',
            (self.schema, list(TABLES))).fetchall()
        require({r['table_name'] for r in rows} == set(TABLES), 'E_INTEGRITY')
        rows = self.conn.execute('''SELECT c.relname,k.contype,count(*) AS n FROM pg_catalog.pg_constraint k
            JOIN pg_catalog.pg_class c ON c.oid=k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND k.contype IN ('p','f','c','u')
            GROUP BY c.relname,k.contype''', (self.schema, list(TABLES))).fetchall()
        require({(r['relname'], r['contype']): r['n'] for r in rows} == {
            ('ra1_usage_ledger', 'p'): 1, ('ra1_usage_ledger', 'f'): 1, ('ra1_usage_ledger', 'c'): 1,
            ('ra1_usage_enrollments', 'p'): 1, ('ra1_usage_enrollments', 'f'): 2,
            ('ra1_usage_observations', 'p'): 1, ('ra1_usage_observations', 'f'): 2,
            ('ra1_usage_observations', 'u'): 1, ('ra1_usage_observations', 'c'): 2,
            ('ra1_sink_provenance', 'p'): 1, ('ra1_sink_provenance', 'f'): 1}, 'E_INTEGRITY')
