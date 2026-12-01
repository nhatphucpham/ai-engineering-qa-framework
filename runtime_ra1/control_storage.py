"""Fresh S2 management-only profile; S1 byte-pinned bootstrap stays immutable."""
from pathlib import Path
import re

from runtime_candidate.common import Error, digest, require, sha, strict_json
from .storage import RA1Store

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'ra1-control-foundation-1.0.0'
PIN_PATHS = ('runtime_ra1/storage.py', 'runtime_ra1/schema.sql', 'runtime_ra1/compatibility.json',
    'runtime_ra1/control_storage.py', 'runtime_ra1/control_schema.sql', 'runtime_ra1/management.py',
    'runtime_ra1/wire.py', 'schemas/ra1-authority-request-v1.schema.json')
TABLES = ('ra1_gateways', 'ra1_gateway_credentials', 'ra1_policies', 'ra1_policy_heads',
          'ra1_capabilities', 'ra1_source_approvals')


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'control_compatibility.json').read_bytes())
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


class ControlStore(RA1Store):
    def __init__(self, *args, **kwargs):
        self.control_compatibility = compatibility()  # Before root reservation/SQL.
        super().__init__(*args, **kwargs)

    def _notify(self, stage):
        if stage == 'metadata_written':
            # S1 calls this inside its unpublished bootstrap transaction, before witness.
            self.conn.execute((Path(__file__).parent / 'control_schema.sql').read_text(encoding='utf-8'))
        super()._notify(stage)

    def _metadata(self):
        return dict(super()._metadata(), profile=PROFILE, scope='management_only',
                    protocolVersion='ra1-authority-1.0.0',
                    controlCompatibilityDigest=digest(self.control_compatibility))

    def _ready_marker(self):
        return dict(super()._ready_marker(), profile=PROFILE)

    def _bootstrap(self):
        # S1-shaped creating/failed markers in interrupted S2 bootstrap stay quarantine.
        try:
            marker = strict_json((self.root / 'ra1-bootstrap.json').read_bytes())
            require(isinstance(marker, dict) and set(marker) == {'profile', 'schema', 'phase', 'instance', 'metadataDigest'}
                    and marker['profile'] == PROFILE and marker['schema'] == self.schema
                    and marker['phase'] == 'ready' and isinstance(marker['instance'], str)
                    and re.fullmatch('[a-f0-9]{32}', marker['instance'])
                    and isinstance(marker['metadataDigest'], str)
                    and re.fullmatch('[a-f0-9]{64}', marker['metadataDigest']), 'E_UNRESOLVED')
            return marker
        except (OSError, ValueError, TypeError, KeyError):
            raise Error('E_UNRESOLVED') from None

    def _profile(self):
        require(compatibility() == self.control_compatibility, 'E_DEPENDENCY')
        super()._profile()
        actual = self.conn.execute('''SELECT table_name FROM information_schema.tables
            WHERE table_schema=%s AND table_name=ANY(%s) AND table_type='BASE TABLE' ''',
            (self.schema, list(TABLES))).fetchall()
        require({r['table_name'] for r in actual} == set(TABLES), 'E_INTEGRITY')
        constraints = self.conn.execute('''SELECT c.relname,k.contype,count(*) AS n FROM pg_catalog.pg_constraint k
            JOIN pg_catalog.pg_class c ON c.oid=k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND k.contype IN ('p','f','c')
            GROUP BY c.relname,k.contype''',
            (self.schema, list(TABLES))).fetchall()
        expected = {'ra1_gateways': {'p': 1, 'c': 2}, 'ra1_gateway_credentials': {'p': 1, 'f': 1, 'c': 1},
                    'ra1_policies': {'p': 1, 'f': 1, 'c': 1}, 'ra1_policy_heads': {'p': 1, 'f': 1},
                    'ra1_capabilities': {'p': 1, 'f': 1}, 'ra1_source_approvals': {'p': 1, 'f': 1, 'c': 1}}
        require({(r['relname'], r['contype']): r['n'] for r in constraints}
                == {(table, kind): count for table, kinds in expected.items() for kind, count in kinds.items()},
                'E_INTEGRITY')
        not_null = self.conn.execute('''SELECT table_name,count(*) AS n FROM information_schema.columns
            WHERE table_schema=%s AND table_name=ANY(%s) AND is_nullable='NO' GROUP BY table_name''',
            (self.schema, list(TABLES))).fetchall()
        require({r['table_name']: r['n'] for r in not_null} == dict(zip(TABLES, (4, 4, 6, 2, 8, 6))), 'E_INTEGRITY')
