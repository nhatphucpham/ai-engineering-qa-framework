"""Current-user versioned imported/authored delivery; no whole-frame public bypass."""
from contextlib import contextmanager
from copy import deepcopy
from threading import get_ident,Lock
from weakref import WeakKeyDictionary
from runtime_candidate.application import Application
from runtime_candidate.blobs import descriptor
from runtime_candidate.common import Error,canonical,digest,exact,identifier,require,sha,strict_json
from runtime_candidate.storage import Denied,psycopg
from runtime_candidate import readside
from .admission import SAFE_CODES
from .publication import PublicationApplication,PublicationAuthority
from .read_storage import ReadStore

VERSION='ra1-read-1.0.0'
OPERATIONS=frozenset(('report_read','source_read','report_export'))


def decode(raw):
    p=strict_json(raw,65536);exact(p,'version operation params')
    require(p['version']==VERSION,'E_VERSION');require(type(p['operation']) is str and p['operation'] in OPERATIONS,'E_INPUT')
    exact(p['params'],'project run_id artifact_id' if p['operation']=='source_read' else 'project run_id')
    for v in p['params'].values():identifier(v)
    return p


def code(exc):
    if isinstance(exc,(Error,Denied)):return exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
    if isinstance(exc,(OSError,psycopg.OperationalError,psycopg.InterfaceError)):return 'E_DEPENDENCY'
    return 'E_INTEGRITY'


class _Delivery:
    __slots__=('_key','_data','_headers_sent','_pending','_complete','__weakref__')
    def __init__(self,credential):
        self._key=sha(credential.encode());self._data=bytearray();self._headers_sent=False;self._pending=False;self._complete=False
    def __reduce_ex__(self,protocol):raise TypeError('Live user endpoint cannot serialize')
    def _auth(self,credential):require(type(credential) is str and sha(credential.encode())==self._key,'E_DENIED')
    def received(self,credential):self._auth(credential);return bytes(self._data)
    def finished(self,credential):self._auth(credential);return self._complete
    def _headers(self):require(not self._headers_sent,'E_CONFLICT');self._headers_sent=True
    def _write(self,chunk):
        require(self._headers_sent and not self._pending and not self._complete and type(chunk) is bytes
            and 0<len(chunk)<=4096 and len(self._data)+len(chunk)<=65536,'E_INTEGRITY')
        self._data.extend(chunk)
    def _finish(self):require(self._headers_sent and not self._complete,'E_CONFLICT');self._pending=True
    def _commit(self):require(self._pending,'E_INTEGRITY');self._pending=False;self._complete=True


class ReadAuthority(PublicationAuthority):
    def __init__(self,store,app,*,observer=None):
        require(isinstance(store,ReadStore),'E_VERSION');super().__init__(store,observer=observer);self.app=app
    def _read(self,credential,p,deadlines):
        result=super()._read(credential,p,deadlines)
        if result['state']=='published' and type(credential) is str and credential.startswith('a.'):
            actor=self.store.identity.principal(credential)
            try:self.app._envelope('report_read',self.app._result_locked('report_read',actor,{'project':p['project'],'run_id':p['run_id']}))
            except (Error,Denied) as exc:
                if exc.code not in ('E_DENIED','E_AUTH','E_BUDGET'):raise
            else:result['reportAvailable']=True
        return result


class ReadApplication(PublicationApplication):
    def __init__(self,schema,root,*,create=False,observer=None):
        self.observer=observer;self.store=ReadStore(schema,root,create=create)
        self.conn,self.identity,self.blobs=self.store.conn,self.store.identity,self.store.blobs
        self.authority=ReadAuthority(self.store,self);self._deliveries=WeakKeyDictionary();self._delivery_lock=Lock()

    def _provenance(self,op,p):
        run=self.store.run(p['project'],p['run_id']);snapshot=self.store.snapshot(p['project'],run['snapshot'])
        row=self.authority.attempt(p);self.authority.collector_proof(row)
        scope=row['binding']['scope'];offer=self.authority._sealed(row)
        execution=self.conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
            (p['project'],p['run_id'],run['assignment'])).fetchone()
        catalog=self.conn.execute('SELECT payload FROM ra1_fixture_catalog WHERE project=%s AND id=%s',
            (p['project'],row['binding']['fixtureId'])).fetchone()['payload']
        record=strict_json(self.blobs.get(execution['record_ref']))
        expected={'mode':'imported','inputDigest':snapshot['input_digest'],'fixtureId':row['binding']['fixtureId'],
            'jobDigest':catalog['jobDigest'],'rawRecordSha256':catalog['rawRecordSha256']}
        require(snapshot['manifest']['mode']=='imported' and snapshot['input_digest']==snapshot['bundle_digest']==scope['expectedBundleDigest']
            and execution['work_accepted'] and canonical(record)==canonical(expected)
            and canonical(execution['cleanup'])==canonical({'noExecutionRequired':True,'mode':'imported'})
            and (run['assignment'],run['fence'],run['effect_nonce'])==(offer['assignment'],offer['fence'],offer['effectNonce'])
            and run['snapshot']==row['binding']['snapshot'],'E_INTEGRITY')
        if op!='source_read':
            linked=self.authority.publication(row);self.authority._retained(row,linked[2][2])
        return {'evidenceMode':'imported','observationOrigin':'authored_fixture','reasoningOrigin':'authored_fixture',
            'executionObserved':False,'humanDecision':'pending','fixtureId':record['fixtureId']}

    def _result_locked(self,op,actor,p):
        base=readside.read_locked(self,op,actor,p)  # Original role/project/source/resource checks precede RA1 details.
        provenance=self._provenance(op,p)
        if op=='source_read':
            raw=base['text'].encode('utf-8')
            require(sha(raw)==base['sha256'] and len(raw)==base['byteLength'],'E_INTEGRITY')
            return {k:base[k] for k in ('artifactId','revision','sha256','byteLength','text')}|{
                'sourceVersion':'ra1-source-1.0.0','sourceBytesOrigin':'registered_synthetic_source','provenance':provenance}
        view=deepcopy(base['view']);view['viewVersion']='ra1-view-1.0.0';view['provenance']=deepcopy(provenance)
        for source in view['sources']:source['provenanceKind']='imported';source['observationOrigin']='authored_fixture'
        reference=descriptor(canonical(view));links=descriptor(canonical(base['sourceLinks']))
        result={'view':view,'sourceLinks':base['sourceLinks'],'sourceLinksSha256':links['sha256'],'provenance':provenance}
        if op=='report_read':return dict(result,reportId=base['reportId'],viewSha256=reference['sha256'],viewByteLength=reference['byteLength'])
        manifest={k:v for k,v in base['manifest'].items() if k!='entries'}
        manifest.update(version='ra1-export-1.0.0',entries=[{'kind':'report_view',**reference},
            {'kind':'source_links',**links},{'kind':'provenance',**descriptor(canonical(provenance))}])
        return dict(result,manifest=manifest,manifestSha256=digest(manifest))

    def _user_live(self,actor):
        require(self.conn.execute('SELECT %s>clock_timestamp() AND %s>clock_timestamp() AS live',
            (actor['access_expires'],actor['family_expires'])).fetchone()['live'],'E_AUTH')

    @staticmethod
    def _envelope(op,result):
        envelope={'version':VERSION,'operation':op,'result':result}
        require(len(canonical(envelope))+1<=65536,'E_BUDGET')
        return envelope

    def _buffer(self,token,request):
        with self.store.unit(token) as (actor,_):
            result=self._result_locked(request['operation'],actor,request['params']);self._user_live(actor)
            envelope=self._envelope(request['operation'],result)
        return envelope

    def dispatch_read(self,token,raw):
        op=None
        try:
            hint=strict_json(raw,65536)
            if isinstance(hint,dict) and type(hint.get('operation')) is str and hint['operation'] in OPERATIONS:op=hint['operation']
            request=decode(raw);op=request['operation'];self._buffer(token,request)
            raise Error('E_DENIED')  # Actual complete bytes go only to the fixed user-bound endpoint.
        except (Error,Denied,OSError,psycopg.Error,ValueError,TypeError,KeyError) as exc:
            return {'version':VERSION,'operation':op,'ok':False,'error':{'code':code(exc)}}

    def new_read_receiver(self,token,raw):
        request=decode(raw);self._buffer(token,request)
        receiver=_Delivery(token)
        with self._delivery_lock:self._deliveries[receiver]={'key':sha(token.encode()),'request':digest(request),'claimed':False}
        return receiver

    @contextmanager
    def read_release_unit(self,token,raw,envelope):
        request=decode(raw)
        with self.store.unit(token) as (actor,_):
            current=self._envelope(request['operation'],self._result_locked(request['operation'],actor,request['params']))
            require(canonical(current)==canonical(envelope),'E_STALE')
            require(len(canonical(current))+1<=65536,'E_BUDGET');self._user_live(actor)
            yield
            self._user_live(actor)

    def read_driver(self,token,raw,*,receiver):
        count=0;owned=None
        try:
            request=decode(raw);require(type(token) is str,'E_AUTH')
            with self._delivery_lock:
                require(type(receiver) is _Delivery,'E_DENIED');entry=self._deliveries.get(receiver)
                require(entry and entry['key']==sha(token.encode()) and entry['request']==digest(request) and not entry['claimed'],'E_DENIED')
                receiver._auth(token);entry['claimed']=True;owned=entry
            envelope=self._buffer(token,request);frame=canonical(envelope)+b'\n'
            with self.read_release_unit(token,raw,envelope):
                require(self.store._unit_owner==get_ident(),'E_INTEGRITY');receiver._headers()
            self._notify('read_headers_finished')
            for index,offset in enumerate(range(0,len(frame),4096)):
                with self.read_release_unit(token,raw,envelope):
                    require(self.store._unit_owner==get_ident(),'E_INTEGRITY');receiver._write(frame[offset:offset+4096])
                    count=len(receiver._data)
                self._notify('read_chunk_finished:'+str(index))
            with self.read_release_unit(token,raw,envelope):
                require(self.store._unit_owner==get_ident() and bytes(receiver._data)==frame
                    and len(receiver._data)==len(frame),'E_INTEGRITY');receiver._finish()
            with self._delivery_lock:
                require(self._deliveries.get(receiver) is owned,'E_INTEGRITY');receiver._commit();del self._deliveries[receiver]
            return {'delivered':True,'bytes':count}
        except (Error,Denied,OSError,psycopg.Error,ValueError,TypeError,KeyError):
            with self._delivery_lock:
                if owned is not None and self._deliveries.get(receiver) is owned:del self._deliveries[receiver]  # Spent prefixes never resume; new current-authorized read is separate.
            return {'delivered':False,'bytes':count}
