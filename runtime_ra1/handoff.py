"""Protected confidential assessor copies; no assessment acceptance or publication."""
from threading import Lock
from weakref import WeakKeyDictionary
from datetime import datetime, timezone
from runtime_candidate.common import Error, canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Denied, psycopg, token_digest
from spikes.p4d_rc1.common import Rejected
from .admission import ReplayOnly, SAFE_CODES
from .response import Response
from .handoff_storage import HandoffStore
from .wire import VERSION, decode


class _Receiver:
    __slots__=('_reader_digest','_buffer','_complete','__weakref__')
    def __init__(self,reader_digest):
        self._reader_digest=reader_digest;self._buffer=bytearray();self._complete=False
    def __repr__(self):return '<private assessor receiver>'
    def __reduce_ex__(self,protocol):raise TypeError('Nonserializable private receiver')
    def received(self,credential):
        require(token_digest(credential,'s')==self._reader_digest,'E_DENIED')
        return bytes(self._buffer)
    def finished(self,credential):
        require(token_digest(credential,'s')==self._reader_digest,'E_DENIED')
        return self._complete
    def _accept(self,chunk):self._buffer.extend(chunk)
    def _finish(self):self._complete=True


class _Destination:
    """Recipient starts empty, with length/digest only, never expected plaintext."""
    def __init__(self,actor,params,pin,size,frame_sha):
        self.actor,self.epoch=actor['id'],actor['epoch']
        self.params,self.pin=dict(params),pin
        self.size,self.frame_sha=size,frame_sha
        self.used=False;self.lock=Lock()

    def accept(self,receiver,chunk):
        require(not receiver._complete and type(chunk) is bytes and 0<len(chunk)<=4096
                and len(receiver._buffer)+len(chunk)<=self.size,'E_INTEGRITY')
        receiver._accept(chunk)

    def validate(self,receiver):
        require(len(receiver._buffer)==self.size and sha(bytes(receiver._buffer))==self.frame_sha,'E_UNRESOLVED')


class Handoff(Response):
    def __init__(self,store,*,observer=None):
        require(isinstance(store,HandoffStore),'E_VERSION')
        super().__init__(store,observer=observer)
        self._assessor_receivers=WeakKeyDictionary()

    @staticmethod
    def _wire(packet):
        frame=canonical({'version':VERSION,'operation':'reasoning_candidate_read','ok':True,'result':packet})
        require(0<len(frame)<=65536,'E_BUDGET')
        return frame

    @staticmethod
    def _original_deadline(offer):
        try:return datetime.strptime(offer['deadlineUtc'],'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except (ValueError,TypeError):raise Error('E_INTEGRITY') from None

    def _receipt_authority(self,actor,policy,p,deadlines):
        row=self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        require(row,'E_DENIED');self._sealed(row);scope=row['binding']['scope']
        require((actor['id'],actor['epoch'])==(scope['gateway'],scope['gatewayEpoch']),'E_DENIED')
        return super()._receipt_authority(actor,policy,p,deadlines)

    def _assessor_packet(self,actor,p,deadlines):
        s=self.store
        row=s.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        require(row,'E_DENIED');offer=self._sealed(row);scope=row['binding']['scope']
        require((actor['id'],actor['epoch'])==(scope['assessor'],scope['assessorEpoch']),'E_DENIED')
        return self._frame_for_attempt(row,p,deadlines)

    def _frame_for_attempt(self,row,p,deadlines):
        """Current byte eligibility; caller separately authenticates actor or diagnostic read scope."""
        s=self.store;offer=self._sealed(row);scope=row['binding']['scope']
        original_deadline=self._original_deadline(offer)
        require(row['deadline']<=original_deadline,'E_INTEGRITY')
        deadlines.append(original_deadline)  # Original immutable ceiling; shorter SQL cutoffs still apply.
        actual={k:row[k] for k in ('project','run_id','assignment','gateway','gateway_epoch','policy_version')}
        expected={'project':scope['project'],'run_id':scope['run'],'assignment':offer['assignment'],
            'gateway':scope['gateway'],'gateway_epoch':scope['gatewayEpoch'],'policy_version':scope['raPolicyVersion']}
        require(canonical(actual)==canonical(expected) and row['assignment']==scope['assignment']
                and row['run_id']==offer['target']['runId'],'E_INTEGRITY')
        require(row['state']=='candidate_ready' and not row['intent_open'],'E_UNRESOLVED')
        config=s.conn.execute('''SELECT p.*,c.payload,i.enabled AS identity_enabled FROM rt_projects p JOIN rt_configs c
            ON (p.project,p.config_version)=(c.project,c.version) JOIN projects i ON i.id=p.project WHERE p.project=%s''',
            (p['project'],)).fetchone()
        policy=s.conn.execute('''SELECT p.* FROM ra1_policy_heads h JOIN ra1_policies p
            ON (h.project,h.version)=(p.project,p.version) WHERE h.project=%s''',(p['project'],)).fetchone()
        require(config and config['identity_enabled'] and config['enabled'] and config['payload']['enabled']
            and config['payload']['outboundProviders']==[] and policy and policy['version']==row['policy_version']
            and policy['base_config']==config['config_version'] and policy['base_policy']==config['policy_version']
            and policy['payload']['enabled'] and digest(policy['payload'])==policy['digest'],'E_DENIED')
        self.management._policy_scope(config,p['project'],policy['payload'])
        require(canonical(scope['capability']) in [canonical(v) for v in policy['payload']['ports']]
            and {v['artifactId'] for v in offer['sourceManifest'] if v['classification']=='safe'}<=set(policy['payload']['source_ids']),'E_DENIED')
        account=s.conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (p['project'],p['run_id'],row['policy_version'])).fetchone()
        _,ledger=self._account_integrity(row,account)
        require(ledger['status']=='reconciled' and not account['incident'],'E_UNRESOLVED')
        for table in ('ra1_usage_observations','ra1_response_observations'):
            pending=s.conn.execute('SELECT count(*) AS n FROM '+table+' WHERE project=%s AND run_id=%s AND attempt_id=%s AND NOT consumed',
                (p['project'],p['run_id'],p['attempt_id'])).fetchone()['n']
            require(not pending,'E_UNRESOLVED')
        self._work(row,deadlines)
        record=s.conn.execute('SELECT * FROM ra1_response_records WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        require(record,'E_INTEGRITY');payload=self._retained(row,record)
        frame=self._wire(payload['packet'])  # Includes confidential framing, not just the packet.
        return frame,record['digest']

    def _read(self,credential,p,deadlines):
        result=super()._read(credential,p,deadlines)
        row=self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        original=self._original_deadline(self._sealed(row))
        now=self.store.conn.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        result['fences']['expired']=bool(result['fences']['expired'] or original<=now)
        if result['candidateAvailable']:
            work=[]
            try:self._frame_for_attempt(row,p,work)
            except (Error,Denied):result['candidateAvailable']=False;result['fences']['authorityCurrent']=False
            else:deadlines.extend(work)
        return result

    def new_assessor_receiver(self,credential,raw):
        request=decode(raw);require(request['operation']=='reasoning_candidate_read','E_INPUT');p=request['params']
        try:
            with self.store.unit(credential,kind='assessor',project=p['project']) as (actor,deadlines):
                frame,pin=self._assessor_packet(actor,p,deadlines)
                descriptor=(dict(actor),dict(p),pin,len(frame),sha(frame))
                self._last_read(deadlines);raise ReplayOnly(descriptor)
        except ReplayOnly as replay:descriptor=replay.result
        receiver=_Receiver(token_digest(credential,'s'))
        self._assessor_receivers[receiver]=_Destination(*descriptor)
        return receiver

    def candidate_driver(self,credential,raw,*,receiver):
        """Fixed local private pipe. Returned status is NOT a successful wire envelope."""
        destination=None;spent=False
        try:
            request=decode(raw);require(request['operation']=='reasoning_candidate_read','E_INPUT');p=request['params']
            require(type(receiver) is _Receiver and receiver in self._assessor_receivers,'E_DENIED')
            destination=self._assessor_receivers[receiver]
            with destination.lock:
                require(canonical(p)==canonical(destination.params),'E_DENIED')
                try:
                    with self.store.unit(credential,kind='assessor',project=p['project']) as (actor,deadlines):
                        require((actor['id'],actor['epoch'])==(destination.actor,destination.epoch),'E_DENIED')
                        require(token_digest(credential,'s')==receiver._reader_digest,'E_DENIED')
                        require(not destination.used,'E_UNRESOLVED');destination.used=True;spent=True
                        frame,pin=self._assessor_packet(actor,p,deadlines)
                        require(pin==destination.pin and len(frame)==destination.size and sha(frame)==destination.frame_sha,'E_INTEGRITY')
                        self._last_read(deadlines);raise ReplayOnly(None)
                except ReplayOnly:pass
                for index,offset in enumerate(range(0,destination.size,4096)):
                    try:
                        with self.store.unit(credential,kind='assessor',project=p['project']) as (actor,deadlines):
                            require((actor['id'],actor['epoch'])==(destination.actor,destination.epoch),'E_DENIED')
                            frame,pin=self._assessor_packet(actor,p,deadlines)
                            require(pin==destination.pin and len(frame)==destination.size and sha(frame)==destination.frame_sha,'E_INTEGRITY')
                            self._last_read(deadlines)
                            destination.accept(receiver,frame[offset:offset+4096])  # Actual recipient-owned copy under mutex.
                            self._clock(deadlines)
                            raise ReplayOnly(None)
                    except ReplayOnly:pass
                    if self.observer:self.observer('assessor_chunk_finished:'+str(index))
                try:
                    with self.store.unit(credential,kind='assessor',project=p['project']) as (actor,deadlines):
                        require((actor['id'],actor['epoch'])==(destination.actor,destination.epoch),'E_DENIED')
                        frame,pin=self._assessor_packet(actor,p,deadlines)
                        require(pin==destination.pin and sha(frame)==destination.frame_sha,'E_INTEGRITY')
                        destination.validate(receiver);self._last_read(deadlines);self._clock(deadlines)
                        receiver._finish()  # Actual authenticated EOF while the same authority mutex is held.
                        raise ReplayOnly(None)
                except ReplayOnly:pass
                return {'delivered':True,'bytes':len(receiver._buffer)}
        except (Error,Denied) as exc:code=exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except (OSError,psycopg.OperationalError,psycopg.InterfaceError):code='E_DEPENDENCY'
        except (Rejected,psycopg.Error,ValueError,TypeError,KeyError,RuntimeError,StopIteration):code='E_INTEGRITY'
        finally:
            if spent:self._assessor_receivers.pop(receiver,None)
        # Never append an error envelope to an already delivered confidential prefix.
        return {'delivered':False,'bytes':len(receiver._buffer) if spent else 0,'error':{'code':code}}

    def dispatch_authority(self,credential,raw,*,receiver=None,channel=None):
        try:
            parsed=strict_json(raw,65536)
            if isinstance(parsed,dict) and parsed.get('operation')=='reasoning_candidate_read':
                try:decode(raw);code='E_DENIED'
                except Error as exc:code=exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
                return {'version':VERSION,'operation':'reasoning_candidate_read','ok':False,'error':{'code':code}}
        except Error:pass
        return super().dispatch_authority(credential,raw,receiver=receiver,channel=channel)
