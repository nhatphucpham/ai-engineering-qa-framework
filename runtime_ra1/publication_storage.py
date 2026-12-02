"""S8-B guarded publication foundation, new namespace/profile; prior sources immutable."""
from pathlib import Path
import re
from runtime_candidate.common import Error, digest, require, sha, strict_json
from .worker_receipt_storage import WorkerReceiptStore
from .control_storage import ControlStore

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'ra1-publication-foundation-1.0.0'
PIN_PATHS = ('runtime_ra1/worker_receipt_storage.py','runtime_ra1/worker_receipt_schema.sql','runtime_ra1/worker_receipt_compatibility.json','runtime_ra1/worker_receipt.py','runtime_ra1/publication_storage.py','runtime_ra1/publication_schema.sql','runtime_ra1/publication.py')


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'publication_compatibility.json').read_bytes())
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


class PublicationStore(WorkerReceiptStore):
    def __init__(self, *args, **kwargs):
        self.publication_compatibility = compatibility()
        super().__init__(*args, **kwargs)

    def _notify(self, stage):
        ControlStore._notify(self, stage)
        if stage == 'metadata_written':
            self.conn.execute((Path(__file__).parent / 'publication_schema.sql').read_text(encoding='utf-8'))

    def _metadata(self):
        return dict(super()._metadata(), profile=PROFILE, scope='publication_only',
                    publicationCompatibilityDigest=digest(self.publication_compatibility))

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
        require(compatibility() == self.publication_compatibility, 'E_DEPENDENCY')
        super()._profile()

        tables=['ra1_assignment_provenance','ra1_publications','ra1_publication_provenance','ra1_report_provenance']
        rows=self.conn.execute("""SELECT c.relname,k.contype,
            ARRAY(SELECT a.attname FROM pg_catalog.pg_attribute a WHERE a.attrelid=k.conrelid AND a.attnum=ANY(k.conkey) ORDER BY array_position(k.conkey,a.attnum)) AS columns,
            rc.relname AS target,rn.nspname AS target_schema,
            ARRAY(SELECT a.attname FROM pg_catalog.pg_attribute a WHERE a.attrelid=k.confrelid AND a.attnum=ANY(k.confkey) ORDER BY array_position(k.confkey,a.attnum)) AS target_columns
            FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class c ON c.oid=k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            LEFT JOIN pg_catalog.pg_class rc ON rc.oid=k.confrelid LEFT JOIN pg_catalog.pg_namespace rn ON rn.oid=rc.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND k.contype IN('p','f','u','c')""",(self.schema,tables)).fetchall()
        actual={(r['relname'],r['contype'],tuple(r['columns']),r['target'],r['target_schema'],tuple(r['target_columns'])) for r in rows}
        wanted=set()
        for table,parent,keys in zip(tables,('ra1_attempts','ra1_acceptances','ra1_publications','rt_reports'),
            (('project','run_id','attempt_id'),)*3+(('project','run_id'),)):
            wanted.add((table,'p',keys,None,None,()))
            wanted.add((table,'f',keys,parent,self.schema,('project','run_id','id') if table=='ra1_assignment_provenance' else keys))
        if actual!=wanted or len(rows)!=8:
            error=Error('E_INTEGRITY');error.add_note('Publication relation shape: '+repr(sorted(actual,key=repr))+'; expected: '+repr(sorted(wanted,key=repr)));raise error
        nullable=self.conn.execute("SELECT table_name,count(*) AS n FROM information_schema.columns WHERE table_schema=%s AND table_name=ANY(%s) AND is_nullable='NO' GROUP BY table_name",(self.schema,tables)).fetchall()
        require({r['table_name']:r['n'] for r in nullable}==dict(zip(tables,(15,10,10,3))),'E_INTEGRITY')
        triggers=self.conn.execute("""SELECT t.tgname,c.relname,t.tgtype,t.tgenabled,t.tgqual,t.tgnargs,p.proname,p.prosrc,pn.nspname AS function_schema
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=%s AND t.tgname=ANY(%s) AND NOT t.tgisinternal""",(self.schema,['ra1_anchor_assignment','ra1_anchor_publication','ra1_anchor_report'])).fetchall()
        source=(Path(__file__).parent/'publication_schema.sql').read_text(encoding='utf-8')
        functions=dict(re.findall(r'CREATE FUNCTION (ra1_anchor_\w+)\(\).*?AS \$\$(.*?)\$\$;',source,re.S))
        expected={'ra1_anchor_assignment':'ra1_attempts','ra1_anchor_publication':'ra1_publications','ra1_anchor_report':'rt_reports'}
        require(len(triggers)==3 and all(t['tgname'] in expected and t['relname']==expected[t['tgname']] and t['tgtype']==5
            and t['tgqual'] is None and t['tgnargs']==0 and t['tgenabled']=='O' and t['proname']==t['tgname'] and t['function_schema']==self.schema
            and t['prosrc'].strip()==functions[t['tgname']].strip() for t in triggers),'E_INTEGRITY')
