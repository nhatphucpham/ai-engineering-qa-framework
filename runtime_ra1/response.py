"""One original-channel authored response, private normalization/record only."""
import secrets
from runtime_candidate.common import Error, canonical, digest, require, sha, strict_json
from runtime_candidate.common import VERSION as PUBLIC_VERSION
from runtime_candidate.storage import Denied, Jsonb, psycopg
from runtime_candidate.execution_projection import project
from spikes.p4d_rc1.common import Rejected, result, validate_result
from spikes.p4d_rc1.contracts import validate_candidate
from .accounting import Accounting
from .admission import ReplayOnly, SAFE_CODES
from .release import PORTS
from .response_storage import ResponseStore
from .wire import VERSION, decode


class Response(Accounting):
    def __init__(self,store,*,observer=None):
        require(isinstance(store,ResponseStore),'E_VERSION')
        super().__init__(store,observer=observer)

    def _admit(self,actor,config,policy,p,request,receiver,deadlines):
        result=super()._admit(actor,config,policy,p,request,receiver,deadlines)
        row=self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        binding=row['binding'];offer=strict_json(self.store.blobs.get(row['offer_ref']))
        binding['scope']['responsePins']={k:v for k,v in binding.items() if k!='scope'}
        offer['policyPin']['scopeDigest']=digest(binding['scope'])
        ref=self.store.blobs.put(canonical(offer));pin=digest(offer)
        self.store.conn.execute('UPDATE ra1_attempts SET binding=%s,offer_ref=%s,offer_digest=%s WHERE project=%s AND run_id=%s AND id=%s',
            (Jsonb(binding),Jsonb(ref),pin,p['project'],p['run_id'],p['attempt_id']))
        result=dict(result,offerDigest=pin)
        self.store.conn.execute('UPDATE ra1_private_receipts SET result=%s WHERE audience=\'g\' AND actor=%s AND epoch=%s AND project=%s AND key=%s',
            (Jsonb(result),actor['id'],actor['epoch'],p['project'],p['key']))
        return result

    def _current(self,credential,p,deadlines):
        actor,row,account=super()._current(credential,p,deadlines)
        self._sealed(row)
        return actor,row,account

    def _sealed(self,row):
        offer=strict_json(self.store.blobs.get(row['offer_ref']));binding=row['binding']
        require(digest(offer)==row['offer_digest'] and digest(binding['scope'])==offer['policyPin']['scopeDigest']
            and canonical({k:v for k,v in binding.items() if k!='scope'})==canonical(binding['scope']['responsePins']),'E_INTEGRITY')
        snapshot=self.store.snapshot(row['project'],binding['snapshot'])
        require(binding['expectedBundleDigest']==snapshot['bundle_digest'] and canonical(offer['target'])==canonical(snapshot['manifest']['coreTarget']), 'E_INTEGRITY')
        return offer

    def _packet(self,row,offer,projection):
        require(digest(projection['bundle'])==row['binding']['expectedBundleDigest']
                and canonical(projection['heldContext'])==canonical(offer['target'])
                and projection['origin']=={'jobId':offer['job']['jobId'],'jobDigest':offer['jobDigest'],'executionSha256':offer['executionDigest']},'E_INTEGRITY')
        packet={'version':PUBLIC_VERSION,'project':row['project'],'run_id':row['run_id'],'assignment':row['assignment'],
            'fence':offer['fence'],'effect_nonce':offer['effectNonce'],'bundle':projection['bundle'],'assessment':projection['assessment'],
            'bundle_digest':digest(projection['bundle']),'assessment_digest':digest(projection['assessment']),
            'execution_digest':row['binding']['collectorExecutionDigest']}
        require(len(canonical(packet))<=65536,'E_INPUT')
        return packet

    def operator_enroll_response(self,admin,capability,event):
        """Independent trusted fixture enrollment; not a gateway/wire operation."""
        with self.store.unit(admin,write=True) as (actor,deadlines):
            require(actor is not None,'E_DENIED'); self.store.identity.admin(actor)
            _,row,_,sink=self._channel(capability,deadlines)
            offer=strict_json(self.store.blobs.get(row['offer_ref']))
            fields={'kind','body','usageCounts'} if offer['port']=='local_host' else {'kind','status','body','requestId'}
            require(type(event) is dict and set(event)==fields,'E_INPUT')
            raw=event['body']; require(raw is None or type(raw) is bytes and len(raw)<=65536,'E_INPUT')
            headers={k:v for k,v in event.items() if k!='body'}
            require(len(canonical(headers))<=65536,'E_INPUT')
            payload={'version':'ra1-authored-response-1.0.0','port':offer['port'],'profile':offer['profile'],
                'event':headers,'bodyRef':None if raw is None else self.store.blobs.put(raw)}
            ref=self.store.blobs.put(canonical(payload)); identifier='delivery'+secrets.token_hex(16)
            self.store.conn.execute('INSERT INTO ra1_response_enrollments VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                (identifier,row['project'],row['run_id'],row['id'],sink['release_id'],row['owner'],row['offer_digest'],
                 sink['digest'],Jsonb(ref),digest(payload)))
        return identifier

    def _response_source(self,enrollment,row,sink):
        source=self.store.conn.execute('SELECT * FROM ra1_response_enrollments WHERE id=%s',(enrollment,)).fetchone()
        require(source and (source['project'],source['run_id'],source['attempt_id'],source['release_id'],source['owner'],
            source['offer_digest'],source['sink_digest'])==(row['project'],row['run_id'],row['id'],sink['release_id'],
            row['owner'],row['offer_digest'],sink['digest']),'E_DENIED')
        payload=strict_json(self.store.blobs.get(source['payload_ref']))
        offer=strict_json(self.store.blobs.get(row['offer_ref']))
        require(set(payload)=={'version','port','profile','event','bodyRef'} and payload['version']=='ra1-authored-response-1.0.0'
                and payload['port']==offer['port'] and payload['profile']==offer['profile']
                and digest(payload)==source['digest'],'E_INTEGRITY')
        raw=None if payload['bodyRef'] is None else self.store.blobs.get(payload['bodyRef'])
        require(raw is None or len(raw)<=65536,'E_INTEGRITY')
        return source,dict(payload['event'],body=raw)

    def register_response(self,capability,enrollment_id):
        with self.store.unit(write=True) as (_,deadlines):
            _,row,_,sink=self._channel(capability,deadlines)
            source,_=self._response_source(enrollment_id,row,sink)
            identifier='response'+secrets.token_hex(16)
            self.store.conn.execute('INSERT INTO ra1_response_observations VALUES(%s,%s,%s,%s,%s,%s,false)',
                (identifier,row['project'],row['run_id'],row['id'],source['id'],source['digest']))
            version=self.store.conn.execute('UPDATE ra1_attempts SET version=version+1 WHERE project=%s AND run_id=%s AND id=%s RETURNING version',
                (row['project'],row['run_id'],row['id'])).fetchone()['version']
        return {'observation_id':identifier,'attempt_version':version}

    def _work(self,row,deadlines):
        """Full promotion scope, permitting an already settled exact account."""
        offer=self._sealed(row)
        s=self.store; p={'project':row['project'],'run_id':row['run_id'],'attempt_id':row['id']}
        g=s.conn.execute('''SELECT g.*,max(c.expires) AS expires FROM ra1_gateways g JOIN ra1_gateway_credentials c
            ON (g.id,g.epoch)=(c.gateway,c.epoch) WHERE g.id=%s AND g.enabled GROUP BY g.id''',(row['gateway'],)).fetchone()
        policy=s.conn.execute('''SELECT p.* FROM ra1_policy_heads h JOIN ra1_policies p ON (h.project,h.version)=(p.project,p.version)
            WHERE h.project=%s''',(row['project'],)).fetchone()
        require(g and g['epoch']==row['gateway_epoch'] and row['project'] in g['projects'] and policy
                and policy['version']==row['policy_version'] and policy['payload']['enabled']
                and digest(policy['payload'])==policy['digest'],'E_DENIED')
        deadlines.extend((g['expires'],row['deadline']))
        self._receipt_authority(g,policy,p,deadlines)
        run=s.run(row['project'],row['run_id']); require(run['state']=='awaiting_assessment','E_STALE')
        s.current_work(run,deadlines)
        scope=row['binding']['scope']
        require(digest(offer)==row['offer_digest'] and digest(scope)==offer['policyPin']['scopeDigest']
            and (offer['assignment'],offer['fence'],offer['effectNonce'])==(run['assignment'],run['fence'],run['effect_nonce'])
            and (scope['grant'],scope['owner'],scope['ownerEpoch'],scope['worker'],scope['workerEpoch'])==
                (run['grant_id'],run['owner'],run['user_epoch'],run['worker'],run['worker_epoch']),'E_INTEGRITY')
        account=s.conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (row['project'],row['run_id'],row['policy_version'])).fetchone()
        self._account_integrity(row,account)
        require(not account['incident'] and canonical({k:account[k] for k in scope['accountPin']})==canonical(scope['accountPin']),'E_BUDGET')
        evidence=s.conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
            (row['project'],row['run_id'],row['assignment'])).fetchone()
        require(evidence and evidence['work_accepted'] and self._execution_pin(evidence)==scope['executionPin']
            and evidence['record_digest']==row['binding']['collectorExecutionDigest']
            and sha(s.blobs.get(evidence['record_ref']))==evidence['record_digest'],'E_INTEGRITY')
        catalog,manifest,pin=self._catalog(run,s.snapshot(row['project'],run['snapshot']),row['binding']['fixtureId'])
        require(pin==row['binding']['catalogDigest'] and catalog['derivationDigest']==row['binding']['derivationDigest']
            and canonical(manifest)==canonical(offer['sourceManifest'])
            and canonical(catalog['portDescriptor'])==canonical(scope['capability']),'E_INTEGRITY')
        self._clock(deadlines)
        return offer

    @staticmethod
    def _record_result(record):
        if record['error']: return {'ok':False,'error':{'code':record['error']}}
        return {'ok':True,'result':{'attempt_id':record['attempt_id'],'attempt_version':record['version'],'state':record['state']}}

    def _retained(self,row,record):
        self._sealed(row)
        require(record['state']==row['state'] and type(record['version']) is int and 1<=record['version']<=row['version'],'E_INTEGRITY')
        proof=self.store.conn.execute('SELECT * FROM ra1_record_provenance WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (row['project'],row['run_id'],row['id'])).fetchone()
        expected={k:record[k] for k in ('project','run_id','attempt_id','observation_id','version','state','error')}
        require(proof and canonical(proof)==canonical(dict(expected,payload_digest=record['digest'])),'E_INTEGRITY')
        sink=self._delivery(row)
        observation=self.store.conn.execute('SELECT * FROM ra1_response_observations WHERE id=%s',(record['observation_id'],)).fetchone()
        require(observation and observation['consumed'] and (observation['project'],observation['run_id'],observation['attempt_id'])==
            (row['project'],row['run_id'],row['id']),'E_INTEGRITY')
        source,event=self._response_source(observation['enrollment_id'],row,sink)
        payload=strict_json(self.store.blobs.get(record['payload_ref']))
        require(source['digest']==observation['source_digest']==payload['sourceDigest'] and digest(payload)==record['digest']
                and payload['offerDigest']==row['offer_digest'] and payload['sinkDigest']==sink['digest']
                and payload['state']==record['state'],'E_INTEGRITY')
        offer=strict_json(self.store.blobs.get(row['offer_ref']))
        validate_result(payload['mapped'],offer,event['body'])  # Shape/hash only; never decoder/core replay.
        if record['state']=='candidate_ready':
            require(payload['mapped']['outcome']=='candidate_received' and payload['projection'] is not None
                and payload['packet'] is not None and canonical(self._packet(row,offer,payload['projection']))==canonical(payload['packet']),'E_INTEGRITY')
            ledger=self.store.conn.execute('SELECT settled FROM ra1_usage_ledger WHERE project=%s AND run_id=%s AND attempt_id=%s',
                (row['project'],row['run_id'],row['id'])).fetchone()
            require(ledger and not row['intent_open'] and canonical(ledger['settled'])==canonical([
                payload['mapped']['usage']['inputTokens'],payload['mapped']['usage']['outputTokens']]),'E_INTEGRITY')
        else: require(payload['projection'] is None and payload['packet'] is None,'E_INTEGRITY')
        return payload

    def _prior_record(self,actor,row,p,request):
        receipt=self.store.conn.execute('''SELECT * FROM ra1_private_receipts WHERE audience='g' AND actor=%s
            AND epoch=%s AND project=%s AND key=%s''',(actor['id'],actor['epoch'],p['project'],p['key'])).fetchone()
        if receipt is None:return None
        require(receipt['operation']=='reasoning_record' and receipt['body_digest']==digest(request),'E_CONFLICT')
        record=self.store.conn.execute('SELECT * FROM ra1_response_records WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (row['project'],row['run_id'],row['id'])).fetchone()
        require(record and record['observation_id']==p['observation_id'],'E_INTEGRITY')
        self._retained(row,record)
        expected=self._record_result(record);require(canonical(receipt['result'])==canonical(expected),'E_INTEGRITY')
        return expected

    def _record(self,actor,row,account,p,request,channel,deadlines):
        _,bound,_,sink=self._channel(channel,deadlines)
        require((bound['project'],bound['run_id'],bound['id'])==(row['project'],row['run_id'],row['id']),'E_DENIED')
        obs=self.store.conn.execute('SELECT * FROM ra1_response_observations WHERE id=%s',(p['observation_id'],)).fetchone()
        require(obs and not obs['consumed'] and (obs['project'],obs['run_id'],obs['attempt_id'])==
                (row['project'],row['run_id'],row['id']) and row['state']=='release_claimed','E_CONFLICT')
        source,event=self._response_source(obs['enrollment_id'],row,sink)
        require(source['digest']==obs['source_digest'],'E_INTEGRITY')
        offer=strict_json(self.store.blobs.get(row['offer_ref']))
        try:
            mapped=PORTS[offer['port']].decode(offer,event);validate_result(mapped,offer,event['body'])
        except (Rejected,Error,ValueError,TypeError,KeyError,UnicodeError):
            mapped=result(offer,event['body'],'malformed','shape')
        capability=row['binding']['scope']['capability']
        if mapped['outcome']=='candidate_received' and capability['require_model_echo'] and mapped['provenance']['model'] not in capability['response_models']:
            mapped.update(outcome='unsupported',diagnostic='output_kind',proposal=None)
        usage=[mapped['usage']['inputTokens'],mapped['usage']['outputTokens']]
        known=all(type(n) is int and n>=0 for n in usage)
        counts=usage if known else None
        reservation,ledger=self._account_integrity(row,account)
        within=known and all(a<=b for a,b in zip(usage,reservation))
        pending=self.store.conn.execute('SELECT count(*) AS n FROM ra1_usage_observations WHERE project=%s AND run_id=%s AND attempt_id=%s AND NOT consumed',
            (row['project'],row['run_id'],row['id'])).fetchone()['n']
        contradiction=known and (not within or ledger['settled'] is not None and canonical(usage)!=canonical(ledger['settled']))
        if mapped['outcome']=='candidate_received' and within and not contradiction:
            require(not pending,'E_UNRESOLVED')  # Retain response for a current-CAS retry after accounting.
        status,error=self._reduce(row,account,counts,p['expected_attempt_version'])
        state=mapped['outcome']; projection=packet=None
        if state=='candidate_received':
            state='accounting_unresolved'
            if within and status=='reconciled':
                work=[]
                run=self.store.run(row['project'],row['run_id'])
                now=self.store.conn.execute('SELECT clock_timestamp() AS at').fetchone()['at']
                elapsed=any(d is not None and d<=now for d in (row['deadline'],run['lease_expires'],run['run_deadline']))
                live=not run['cancel_requested'] and not elapsed
                if live:
                    self._work(self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
                        (row['project'],row['run_id'],row['id'])).fetchone(),work)
                if live:
                    try:
                        validate_candidate(offer,mapped['proposal'],row['binding']['expectedBundleDigest'])
                        projection=project(offer['job'],mapped['proposal'],offer['target'])
                        packet=self._packet(row,offer,projection)
                        state='candidate_ready';deadlines.extend(work)
                    except (Rejected,Error,ValueError,TypeError,KeyError):
                        mapped.update(outcome='malformed',diagnostic='shape',proposal=None);state='malformed';projection=packet=None
        payload={'version':'ra1-response-record-1.0.0','sourceDigest':source['digest'],'offerDigest':row['offer_digest'],
            'sinkDigest':sink['digest'],'state':state,'mapped':mapped,'projection':projection,'packet':packet}
        ref=self.store.blobs.put(canonical(payload))
        version=self.store.conn.execute('UPDATE ra1_attempts SET version=version+1,state=%s WHERE project=%s AND run_id=%s AND id=%s RETURNING version',
            (state,row['project'],row['run_id'],row['id'])).fetchone()['version']
        self.store.conn.execute('UPDATE ra1_response_observations SET consumed=true WHERE id=%s',(obs['id'],))
        self.store.conn.execute('INSERT INTO ra1_response_records VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (row['project'],row['run_id'],row['id'],obs['id'],Jsonb(ref),digest(payload),version,state,error))
        saved=self._record_result({'attempt_id':row['id'],'version':version,'state':state,'error':error})
        self.store.conn.execute('INSERT INTO ra1_private_receipts VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
            ('g',actor['id'],actor['epoch'],row['project'],p['key'],'reasoning_record',digest(request),Jsonb(saved)))
        return saved

    def dispatch_authority(self,credential,raw,*,receiver=None,channel=None):
        try:
            parsed=strict_json(raw,65536)
            if not isinstance(parsed,dict) or parsed.get('operation')!='reasoning_record':
                return super().dispatch_authority(credential,raw,receiver=receiver,channel=channel)
        except Error:return super().dispatch_authority(credential,raw,receiver=receiver,channel=channel)
        op='reasoning_record'
        try:
            request=decode(raw);p=request['params']
            with self.store.unit() as (_,deadlines):
                actor,row,_=self._current(credential,p,deadlines);prior=self._prior_record(actor,row,p,request)
                if prior is not None:self._last_read(deadlines);raise ReplayOnly(prior)
            if self.observer:self.observer('record_read_plan')
            with self.store.unit(write=True) as (_,deadlines):
                actor,row,account=self._current(credential,p,deadlines);prior=self._prior_record(actor,row,p,request)
                if prior is not None:self._last_read(deadlines);raise ReplayOnly(prior)
                saved=self._record(actor,row,account,p,request,channel,deadlines)
            return {'version':VERSION,'operation':op,**saved}
        except ReplayOnly as replay:return {'version':VERSION,'operation':op,**replay.result}
        except (Error,Denied) as exc:code=exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except psycopg.errors.UniqueViolation:code='E_CONFLICT'
        except (OSError,psycopg.OperationalError,psycopg.InterfaceError):code='E_DEPENDENCY'
        except (Rejected,psycopg.Error,ValueError,TypeError,KeyError,RuntimeError,StopIteration):code='E_INTEGRITY'
        return {'version':VERSION,'operation':op,'ok':False,'error':{'code':code}}

    def _read(self,credential,p,deadlines):
        result=super()._read(credential,p,deadlines)
        row=self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        pending=self.store.conn.execute('SELECT count(*) AS n FROM ra1_response_observations WHERE project=%s AND run_id=%s AND attempt_id=%s AND NOT consumed',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()['n']
        result['fences']['authorityCurrent']=bool(result['fences']['authorityCurrent'] and not pending)
        if row['state']=='candidate_ready' and result['fences']['authorityCurrent']:
            record=self.store.conn.execute('SELECT * FROM ra1_response_records WHERE project=%s AND run_id=%s AND attempt_id=%s',
                (p['project'],p['run_id'],p['attempt_id'])).fetchone()
            require(record,'E_INTEGRITY');self._retained(row,record)
            work=[]
            try:self._work(row,work);result['candidateAvailable']=True;deadlines.extend(work)
            except (Error,Denied):result['candidateAvailable']=False;result['fences']['authorityCurrent']=False
        return result
