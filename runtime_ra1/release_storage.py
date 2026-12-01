"""Fresh bounded-release S4 profile; no migration of immutable prior namespaces."""
from pathlib import Path
import re
from contextlib import contextmanager
from threading import Lock, get_ident
from runtime_candidate.common import Error, digest, require, sha, strict_json
from .control_storage import ControlStore
from .intent_storage import IntentStore

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'ra1-release-foundation-1.0.0'
PIN_PATHS = ('runtime_ra1/intent_storage.py', 'runtime_ra1/intent_schema.sql',
    'runtime_ra1/intent_compatibility.json', 'runtime_ra1/admission.py',
    'runtime_ra1/release_storage.py', 'runtime_ra1/release_schema.sql', 'runtime_ra1/release.py',
    'spikes/p4d_rc1/local_host.py', 'spikes/p4d_rc1/openai_port.py', 'spikes/p4d_rc1/anthropic_port.py')
TABLES = ('ra1_release_claims', 'ra1_sink_receipts')


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'release_compatibility.json').read_bytes())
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


class ReleaseStore(IntentStore):
    def __init__(self, *args, **kwargs):
        self._unit_gate = Lock()
        self._unit_owner = None
        self.release_compatibility = compatibility()
        super().__init__(*args, **kwargs)

    @contextmanager
    def unit(self, *args, **kwargs):
        # All Management/Admission/Release objects sharing this connection share the gate.
        # A second thread must not create a savepoint inside another request's transaction.
        require(self._unit_owner != get_ident(), 'E_INTEGRITY')
        with self._unit_gate:
            self._unit_owner = get_ident()
            try:
                with super().unit(*args, **kwargs) as value:
                    yield value
            finally:
                self._unit_owner = None

    def _notify(self, stage):
        # Reuse unpublished base/control DDL, never instantiate or mutate an S3 store.
        ControlStore._notify(self, stage)
        if stage == 'metadata_written':
            self.conn.execute((Path(__file__).parent / 'release_schema.sql').read_text(encoding='utf-8'))

    def _metadata(self):
        return dict(super()._metadata(), profile=PROFILE, scope='release_only',
                    releaseCompatibilityDigest=digest(self.release_compatibility))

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
        require(compatibility() == self.release_compatibility, 'E_DEPENDENCY')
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
            ('ra1_release_claims', 'p'): 1, ('ra1_release_claims', 'f'): 1,
            ('ra1_release_claims', 'u'): 1, ('ra1_release_claims', 'c'): 1,
            ('ra1_sink_receipts', 'p'): 1, ('ra1_sink_receipts', 'f'): 2,
            ('ra1_sink_receipts', 'u'): 2}, 'E_INTEGRITY')
