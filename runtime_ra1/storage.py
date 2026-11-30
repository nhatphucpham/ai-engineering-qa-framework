"""Fresh, quarantined RA1 storage profile; frozen transaction/witness algorithm."""
from pathlib import Path
from contextlib import contextmanager
import re
import uuid

from runtime_candidate.blobs import BlobStore
from runtime_candidate.common import VERSION, Error, digest, require, sha, strict_json
from runtime_candidate.storage import Store, _Store, Jsonb, psycopg

ROOT = Path(__file__).resolve().parents[1]
STORE_VERSION = 'ra1-store-1.0.0'
PROFILE = 'ra1-storage-foundation-1.0.0'
PIN_PATHS = ('runtime_candidate/storage.py', 'runtime_candidate/schema.sql',
             'runtime_candidate/common.py', 'runtime_candidate/blobs.py',
             'spikes/s6b/identity.py', 'spikes/s6b/schema.sql',
             'spikes/s6b/preflight_b.py', 'spikes/s2/local.py')


def compatibility():
    """Read only exact owned paths; never discover or install dependencies."""
    try:
        value = strict_json((Path(__file__).parent / 'compatibility.json').read_bytes())
        require(set(value) == {'version', 'files'} and value['version'] == PROFILE
                and set(value['files']) == set(PIN_PATHS), 'E_DEPENDENCY')
        for name, pin in value['files'].items():
            require(type(pin) is str and re.fullmatch('[a-f0-9]{64}', pin)
                    and sha((ROOT / name).read_bytes()) == pin, 'E_DEPENDENCY')
        return value
    except (OSError, ValueError, KeyError, TypeError):
        raise Error('E_DEPENDENCY') from None


class RA1Store(Store):
    """Not a legacy Store constructor, migration, or complete RA1 application.

    Direct DB/root/operator compromise is outside this trusted reference boundary.
    Failed bootstrap roots/schemas are retained and cannot be adopted or repaired.
    """
    def __init__(self, schema, root, *, create=False, observer=None):
        self.schema, self.root, self.observer = schema, Path(root), observer
        require(type(create) is bool and isinstance(schema, str)
                and re.fullmatch('id_[a-f0-9]{32}', schema), 'E_INPUT')
        require(self.root.is_absolute() and self.root == self.root.resolve()
                and self.root.parent.is_dir(), 'E_DEPENDENCY')
        require(not any(p.is_symlink() or p.is_junction() for p in (self.root, *self.root.parents)),
                'E_INTEGRITY')
        self.compatibility = compatibility()
        claimed = False
        self.identity = None
        try:
            if create:
                self.root.mkdir(exist_ok=False)  # Reserve before any DB effect.
                claimed = True
                self._atomic_json('ra1-bootstrap.json', {'profile': PROFILE, 'schema': schema, 'phase': 'creating'})
                self._notify('root_claimed')
            else:
                marker = self._bootstrap()
                require(marker.get('phase') == 'ready', 'E_UNRESOLVED')
            # Retain a failed identity constructor's connection so it can be closed.
            self.identity = _Store.__new__(_Store)
            _Store.__init__(self.identity, schema, create=create)
            self.conn = self.identity.conn
            if create:
                self._notify('identity_created')
                self.instance = uuid.uuid4().hex
                with self.identity.tx():
                    self.conn.execute((ROOT / 'runtime_candidate/schema.sql').read_text(encoding='utf-8'))
                    self.conn.execute((Path(__file__).parent / 'schema.sql').read_text(encoding='utf-8'))
                    self.conn.execute('INSERT INTO rt_control VALUES(1,%s,%s,%s,16)',
                                      (STORE_VERSION, self.instance, uuid.uuid4().hex))
                    self.conn.execute('INSERT INTO ra1_meta VALUES(1,%s)', (Jsonb(self._metadata()),))
                    self._notify('metadata_written')
                    # Wire version stays frozen even though storage marker differs.
                    row = self.conn.execute('SELECT nonce FROM rt_control WHERE id=1').fetchone()
                    self._save_witness({'version': VERSION, 'schema': schema,
                                        'instance': self.instance, 'nonce': row['nonce']})
                self.blobs = BlobStore.create(self.root / 'blobs', owner=self.instance)
                self._notify('blobs_created')
                with self.identity.tx():
                    self._profile()
                    Store._check_witness(self)
                self._atomic_json('ra1-bootstrap.json', self._ready_marker())
                # Ready publication is last. No hook or fallible action follows it.
            else:
                with self.identity.tx():
                    row = self.conn.execute('SELECT * FROM rt_control WHERE id=1').fetchone()
                    require(row is not None and row['version'] == STORE_VERSION, 'E_VERSION')
                    self.instance = row['instance']
                    self.blobs = BlobStore(self.root / 'blobs', owner=self.instance)
                    self._check_witness()
        except BaseException:
            if claimed:
                try:
                    self._atomic_json('ra1-bootstrap.json', {'profile': PROFILE, 'schema': schema, 'phase': 'failed'})
                except OSError:
                    pass  # Preserve unresolved root; never delete or claim success.
            if self.identity is not None and hasattr(self.identity, 'conn'):
                self.identity.close()
            raise

    def _notify(self, stage):
        if self.observer is not None:
            self.observer(stage)  # Trusted fixture fault hook, never request data.

    def _metadata(self):
        return {'storeVersion': STORE_VERSION, 'profile': PROFILE, 'scope': 'storage_only',
                'authorityVersion': VERSION, 'instance': self.instance,
                'compatibilityDigest': digest(self.compatibility)}

    def _ready_marker(self):
        return {'profile': PROFILE, 'schema': self.schema, 'phase': 'ready',
                'instance': self.instance, 'metadataDigest': digest(self._metadata())}

    def _bootstrap(self):
        try:
            marker = strict_json((self.root / 'ra1-bootstrap.json').read_bytes())
            require(isinstance(marker, dict), 'E_UNRESOLVED')
            phase = marker.get('phase')
            fields = {'profile', 'schema', 'phase'}
            require(phase in ('creating', 'failed', 'ready'), 'E_UNRESOLVED')
            if phase == 'ready':
                fields |= {'instance', 'metadataDigest'}
                require(isinstance(marker.get('instance'), str)
                        and re.fullmatch('[a-f0-9]{32}', marker['instance'])
                        and isinstance(marker.get('metadataDigest'), str)
                        and re.fullmatch('[a-f0-9]{64}', marker['metadataDigest']), 'E_UNRESOLVED')
            require(set(marker) == fields and marker['profile'] == PROFILE
                    and marker['schema'] == self.schema, 'E_UNRESOLVED')
            return marker
        except (OSError, ValueError):
            raise Error('E_UNRESOLVED') from None

    def _profile(self):
        require(compatibility() == self.compatibility, 'E_DEPENDENCY')
        require(self.conn.execute('SELECT current_schema() AS name').fetchone()['name'] == self.schema,
                'E_INTEGRITY')
        row = self.conn.execute('SELECT * FROM rt_control WHERE id=1').fetchone()
        require(row is not None and row['version'] == STORE_VERSION, 'E_VERSION')
        require(row['instance'] == self.instance, 'E_INTEGRITY')
        rows = self.conn.execute('SELECT id,payload FROM ra1_meta').fetchall()
        require(rows == [{'id': 1, 'payload': self._metadata()}], 'E_INTEGRITY')
        # Reconstructing this object validates the current directory-bound owner.
        BlobStore(self.root / 'blobs', owner=self.instance)

    def _check_witness(self):
        try:
            require(self._bootstrap() == self._ready_marker(), 'E_UNRESOLVED')
            self._profile()  # Frozen Store.unit calls this under its one mutex at entry+exit.
            return Store._check_witness(self)
        except Error:
            raise
        except (psycopg.OperationalError, psycopg.InterfaceError):
            raise Error('E_DEPENDENCY') from None
        except (OSError, ValueError, KeyError, TypeError, psycopg.Error):
            raise Error('E_INTEGRITY') from None

    @contextmanager
    def unit(self, *args, **kwargs):
        entered = False
        try:
            with Store.unit(self, *args, **kwargs) as value:
                entered = True
                yield value
        except (psycopg.OperationalError, psycopg.InterfaceError):
            raise Error('E_DEPENDENCY') from None
        except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
            if not entered:
                raise Error('E_INTEGRITY') from None
            raise

    def reconcile_aborted_transition(self, expected_nonce):
        raise Error('E_UNRESOLVED')  # S1 never repairs uncertain/partial namespaces.
