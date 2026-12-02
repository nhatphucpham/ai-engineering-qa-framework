"""Actual synthetic response normalization, immutable receipts and race fences."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from runtime_candidate.common import canonical, digest, require, strict_json
from runtime_candidate.storage import Jsonb
from runtime_candidate.contracts import FIELDS
from runtime_candidate.application import Application
from runtime_ra1.accounting_storage import AccountingStore
from runtime_ra1.response_storage import ResponseStore, PROFILE
from runtime_ra1.response import Response, PORTS
from runtime_ra1.management import Management
from spikes.p4d_ra1_s5a.cases import Cases as Previous
from spikes.p4d_ra1_s3.cases import Cases as AdmissionCases
from spikes.p4d_rc1.corpus import authored_response


class Cases(Previous):
    def new(self,cls=ResponseStore,observer=None):return super().new(cls,observer)
    def context(self,port='openai',cls=Response):return super().context(port,cls)

    def setup_base(self):
        base=AdmissionCases.setup(self);s=base.s;ports=[]
        with s.unit(write=True):
            for port in ('local_host','openai','anthropic'):
                desc=dict(base.catalog['portDescriptor'],port=port,require_model_echo=port!='local_host')
                ports.append(desc)
                if port!='openai':
                    s.conn.execute('INSERT INTO ra1_capabilities VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                        ('ra1Project',port,desc['route_selector'],desc['model_selector'],desc['enrollment_selector'],
                         Jsonb(desc['response_models']),desc['require_model_echo'],'ra1-fixed-authored-outcome-1'))
        policy=s.conn.execute('SELECT payload FROM ra1_policies WHERE version=1').fetchone()['payload'];policy['ports']=ports
        r=Management(s).dispatch_authority(base.tokens['owner'],self.request('policy_set',
            {'project':'ra1Project','expected_config':2,'expected_ra_policy':1,'policy':policy}));require(r['ok'])
        base.ports={p['port']:p for p in ports};self.base=base;self.serial=0;return base

    def ready(self,port='openai'):
        c=self.context(port);c.claimed,c.cap=self.claim(c);require(c.service.release_to_sink(c.cap)['ok']);return c

    def offer(self,c):
        row=c.s.conn.execute('SELECT offer_ref FROM ra1_attempts WHERE run_id=%s',(c.run,)).fetchone()
        return strict_json(c.s.blobs.get(row['offer_ref']))

    def event(self,c,usage=(2,3),*,mode='success',model=True):
        offer=self.offer(c);port=offer['port'];proposal=authored_response(offer['job']);text=canonical(proposal).decode()
        if port=='local_host':
            return {'kind':{'success':'completion','refusal':'refusal','incomplete':'output_limit','timeout':'timeout','429':'rate_limit'}.get(mode,mode),
                'body':None if mode in ('timeout','429') else b'refusal' if mode=='refusal' else text.encode(),
                'usageCounts':None if usage is None else {'inputTokens':usage[0],'outputTokens':usage[1]}}
        if mode=='timeout':return {'kind':'timeout','status':None,'body':None,'requestId':None}
        if mode=='429':return {'kind':'http','status':429,'body':b'private rate limit','requestId':'privateRequestCanary'}
        counts=None if usage is None else {'input_tokens':usage[0],'output_tokens':usage[1]}
        if port=='openai':
            data={'object':'response','status':'incomplete' if mode=='incomplete' else 'completed','error':None,
                'incomplete_details':{'reason':'max_output_tokens'} if mode=='incomplete' else None,
                'output':[{'type':'message','role':'assistant','status':'completed','content':[
                    {'type':'refusal','refusal':'private refusal'} if mode=='refusal' else {'type':'output_text','text':text}]}], 'usage':counts}
        else:
            data={'type':'message','role':'assistant','stop_reason':{'success':'end_turn','refusal':'refusal','incomplete':'max_tokens'}[mode],
                'content':[{'type':'text','text':text}], 'usage':counts}
        if model:data['model']=self.base.ports[port]['model_selector']
        return {'kind':'http','status':200,'body':canonical(data),'requestId':'privateRequestCanary'}

    def response(self,c,event=None):
        enrollment=c.service.operator_enroll_response(self.base.tokens['admin'],c.cap,event or self.event(c))
        return c.service.register_response(c.cap,enrollment)

    def record_body(self,c,obs):
        return {'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id'],
            'expected_attempt_version':obs['attempt_version'],'observation_id':obs['observation_id'],'key':'record'+c.run}

    def record(self,c,body,*,service=None,channel=True):
        return (service or c.service).dispatch_authority(c.credential,self.request('reasoning_record',body),channel=c.cap if channel else None)

    def stored(self,c):
        row=c.s.conn.execute('SELECT * FROM ra1_response_records WHERE run_id=%s',(c.run,)).fetchone()
        return row,strict_json(c.s.blobs.get(row['payload_ref']))

    def run(self):
        base=self.setup_base();self.denial(lambda:AccountingStore(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.mark('B01_profile',profile=PROFILE,priorProfileRejected=True)
        positives=[]
        for port in ('local_host','openai','anthropic'):
            c=self.ready(port);obs=self.response(c);body=self.record_body(c,obs);n=self.nonce(c)
            with patch.object(PORTS[port],'decode',wraps=PORTS[port].decode) as decoder:
                reply=self.record(c,body);require(reply['ok'] and reply['result']['state']=='candidate_ready' and decoder.call_count==1)
            self.one_witness(c,n);require(self.balances(c)==[0,0,2,3,False,30,40] and self.view(c)['candidateAvailable'])
            row,payload=self.stored(c);packet=payload['packet']
            snapshot=c.s.snapshot('ra1Project',c.s.run('ra1Project',c.run)['snapshot'])
            require(set(packet)==set(FIELDS['assessment_accept'].split())|{'version'} and packet['bundle_digest']==snapshot['bundle_digest']
                and packet['execution_digest']!=self.offer(c)['executionDigest'] and packet['execution_digest']==
                    c.s.conn.execute('SELECT record_digest FROM rt_executions WHERE run_id=%s',(c.run,)).fetchone()['record_digest'])
            require(set(reply['result'])=={'attempt_id','attempt_version','state'} and b'privateRequestCanary' not in canonical(reply))
            require(c.s.conn.execute('SELECT count(*) AS n FROM rt_assessments WHERE run_id=%s',(c.run,)).fetchone()['n']==0)
            positives.append((c,body,reply))
            self.mark('B02_positive_'+port,ownDecoderOnce=True,privatePacketExactBaseFields=True,independentSnapshotDigest=True)

        c,body,reply=positives[0];n=self.nonce(c)
        with (patch.object(PORTS['local_host'],'decode',side_effect=AssertionError('No replay decode')),
             patch('runtime_ra1.response.project',side_effect=AssertionError('No replay projection')),
             patch('runtime_ra1.response.validate_candidate',side_effect=AssertionError('No replay core'))):
            require(self.record(c,body,service=Response(c.s),channel=False)==reply and self.nonce(c)==n)
        require(self.record(c,dict(body,key='newKey'))['error']['code']=='E_CONFLICT')
        require(self.record(c,dict(body,expected_attempt_version=1))['error']['code']=='E_CONFLICT')
        require(self.record(c,dict(body,key=c.body['key']))['error']['code']=='E_CONFLICT')
        self.mark('B03_readonly_replay_conflicts',noMapperCoreOrWitness=True)

        for mode,state in (('429','provider_error'),('refusal','refused'),('incomplete','incomplete'),('timeout','unresolved_send')):
            for port in ('local_host','openai','anthropic'):
                c=self.ready(port);obs=self.response(c,self.event(c,mode=mode,model=False))
                r=self.record(c,self.record_body(c,obs));require(r['ok'] and r['result']['state']==state and not self.view(c)['candidateAvailable'])
            self.mark('B04_precedence_'+mode,ports=3,missingModelDoesNotRelabelFailure=True)

        for port in ('openai','anthropic'):
            c=self.ready(port);obs=self.response(c,self.event(c,model=False));require(self.record(c,self.record_body(c,obs))['result']['state']=='unsupported')
        self.mark('B05_success_model_echo',onlyCandidateSuccessChecked=True)

        for raw in (b'',b'not JSON'):
            c=self.ready();event=self.event(c);event['body']=raw;obs=self.response(c,event)
            require(self.record(c,self.record_body(c,obs))['result']['state']=='malformed' and self.balances(c)==[10,20,0,0,False,30,40])
        self.mark('B06_original_empty_nonjson',bytesPreserved=True)

        for port in ('local_host','openai','anthropic'):
            for usage in (None,(True,3)):
                c=self.ready(port);obs=self.response(c,self.event(c,usage));body=self.record_body(c,obs)
                r=self.record(c,body);require(r['result']['state']=='accounting_unresolved' and self.balances(c)==[10,20,0,0,False,30,40])
                late=self.observation(c,[2,3]);require(self.account(c,self.body(c,late))['ok'])
                require(self.record(c,body,channel=False)==r and self.view(c)['state']=='accounting_unresolved' and not self.view(c)['candidateAvailable'])
        self.mark('B07_unknown_invalid_no_promotion',ports=3,lateSettlementCannotPromote=True)

        c=self.ready();obs=self.observation(c,[2,3]);require(self.account(c,self.body(c,obs))['ok'])
        response=self.response(c);require(self.record(c,self.record_body(c,response))['result']['state']=='candidate_ready')
        require(self.balances(c)==[0,0,2,3,False,30,40])
        self.mark('B08_pre_settled_equal_success',noSecondDebit=True)

        for mode,state in (('success','accounting_unresolved'),('refusal','refused')):
            c=self.ready();prior=self.observation(c,[2,3]);require(self.account(c,self.body(c,prior))['ok'])
            response=self.response(c,self.event(c,(4,3),mode=mode));body=self.record_body(c,response);body['expected_attempt_version']=1
            n=self.nonce(c);r=self.record(c,body);require(r['error']['code']=='E_INTEGRITY' and self.one_witness(c,n))
            require(self.stored(c)[0]['state']==state and self.balances(c)==[0,0,2,3,True,30,40])
            require(self.record(c,body,channel=False)==r)
        c=self.ready();response=self.response(c,self.event(c,(11,3)));body=self.record_body(c,response)
        require(self.record(c,body)['error']['code']=='E_BUDGET' and self.balances(c)==[10,20,0,0,True,30,40])
        self.mark('B09_contradiction_overbound',staleContradictionDurable=True,failurePhasePreserved=True)

        c=self.ready();response=self.response(c);body=self.record_body(c,response)
        usage=self.observation(c,[2,3]);body['expected_attempt_version']=usage['attempt_version'];n=self.nonce(c)
        require(self.record(c,body)['error']['code']=='E_UNRESOLVED' and self.nonce(c)==n)
        settled=self.account(c,self.body(c,usage));require(settled['ok']);body['expected_attempt_version']=settled['result']['attempt_version']
        require(self.record(c,body)['result']['state']=='candidate_ready')
        pending=self.observation(c,[4,3]);require(not self.view(c)['candidateAvailable'])
        require(not self.account(c,self.body(c,pending))['ok'] and not self.view(c)['candidateAvailable'])
        self.mark('B10_pending_both_mutex_orders',pendingFirstBlocksRecord=True,pendingAfterFencesStoredCandidate=True)

        for expired in (False,True):
            c=self.ready();response=self.response(c);body=self.record_body(c,response)
            with c.s.unit(write=True):
                c.s.conn.execute('UPDATE rt_runs SET cancel_requested=true WHERE id=%s',(c.run,))
                if expired:c.s.conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(c.run,))
            require(self.record(c,body)['result']['state']=='accounting_unresolved' and not self.view(c)['candidateAvailable'])
        self.mark('B11_cancel_expiry_history',lateCountsReconcileNoCandidate=True)

        c=self.context();_,c.cap=self.claim(c)
        self.denial(lambda:c.service.operator_enroll_response(base.tokens['admin'],c.cap,self.event(c)),{'E_UNRESOLVED'})
        c=self.ready();event=self.event(c)
        for token,code in ((None,'E_DENIED'),(base.tokens['owner'],'E_DENIED'),(c.credential,'E_AUTH')):
            self.denial(lambda t=token:c.service.operator_enroll_response(t,c.cap,event),{code})
        enrollment=c.service.operator_enroll_response(base.tokens['admin'],c.cap,event)
        self.denial(lambda:Response(c.s).register_response(c.cap,enrollment),{'E_DENIED'})
        sibling=self.ready();self.denial(lambda:sibling.service.register_response(sibling.cap,enrollment),{'E_DENIED'})
        response=c.service.register_response(c.cap,enrollment);body=self.record_body(c,response)
        require(not self.record(c,body,channel=False)['ok'])
        self.mark('B12_channel_and_independent_enrollment',missingDeliveryFreshServiceSiblingDenied=True)

        # Unique constraints throw a SQL error on private trusted enrollment/registration; rollback is required.
        from runtime_candidate.storage import psycopg
        n=self.nonce(c)
        for action in (lambda:c.service.operator_enroll_response(base.tokens['admin'],c.cap,event),lambda:c.service.register_response(c.cap,enrollment)):
            try:action()
            except psycopg.errors.UniqueViolation:pass
            else:raise AssertionError('Only one response per attempt')
        require(self.nonce(c)==n and self.record(c,body)['ok'])
        self.mark('B13_one_response_per_attempt',secondDeliveryAndRegistrationDenied=True)

        c=self.ready();response=self.response(c);body=self.record_body(c,response);n=self.nonce(c)
        require(self.record(c,dict(body,expected_attempt_version=1))['error']['code']=='E_STALE' and self.nonce(c)==n)
        barrier=Barrier(2);c.service.observer=lambda stage:barrier.wait(25) if stage=='record_read_plan' else None
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=[f.result(50) for f in [pool.submit(self.record,c,body) for _ in range(2)]]
        c.service.observer=None
        require(outcomes[0]['ok'] and outcomes[0]==outcomes[1] and self.one_witness(c,n))
        require(c.s.conn.execute('SELECT count(*) AS n FROM ra1_response_records WHERE run_id=%s',(c.run,)).fetchone()['n']==1)
        self.mark('B14_stale_and_concurrent_replay',oneRecordOneWitness=True)

        reopen=ResponseStore(base.s.schema,base.s.root);self.handles.append(reopen)
        n=self.nonce(c)
        require(self.record(c,body,service=Response(reopen),channel=False)==outcomes[0] and self.nonce(c)==n)
        other=self.ready();response=self.response(other);otherbody=self.record_body(other,response)
        require(not self.record(other,otherbody,service=Response(reopen),channel=False)['ok'])
        self.mark('B15_fresh_connection_service',sameProcessReplayOnlyNoChannelReconstruction=True)

        corrupt=self.ready();response=self.response(corrupt);body=self.record_body(corrupt,response);require(self.record(corrupt,body)['ok'])
        with corrupt.s.unit(write=True):
            record,payload=self.stored(corrupt)
            corrupt.s.conn.execute('UPDATE ra1_response_records SET digest=%s WHERE run_id=%s',('0'*64,corrupt.run))
        n=self.nonce(corrupt);require(self.record(corrupt,body,channel=False)['error']['code']=='E_INTEGRITY' and self.nonce(corrupt)==n)
        self.mark('B16_retained_payload_integrity',corruptReplayDenied=True)

        phase=self.ready();response=self.response(phase,self.event(phase,mode='refusal'));body=self.record_body(phase,response)
        require(self.record(phase,body)['result']['state']=='refused')
        with phase.s.unit(write=True):phase.s.conn.execute("UPDATE ra1_attempts SET state='candidate_ready' WHERE run_id=%s",(phase.run,))
        view=phase.service.dispatch_authority(base.tokens['viewer'],self.request('reasoning_read',
            {'project':'ra1Project','run_id':phase.run,'attempt_id':phase.body['attempt_id']}))
        require(view['error']['code']=='E_INTEGRITY')
        packetcase=self.ready();response=self.response(packetcase);body=self.record_body(packetcase,response);require(self.record(packetcase,body)['ok'])
        with packetcase.s.unit(write=True):
            rec,payload=self.stored(packetcase);payload['packet']['effect_nonce']='substituted'
            ref=packetcase.s.blobs.put(canonical(payload))
            packetcase.s.conn.execute('UPDATE ra1_response_records SET payload_ref=%s,digest=%s WHERE run_id=%s',(Jsonb(ref),digest(payload),packetcase.run))
        require(self.record(packetcase,body,channel=False)['error']['code']=='E_INTEGRITY')
        self.mark('B18_packet_and_phase_integrity',versionedPacketAndAllHeldFields=True,noFalseAvailability=True)

        pendingcase=self.ready();settle=self.observation(pendingcase,[2,3]);require(self.account(pendingcase,self.body(pendingcase,settle))['ok'])
        response=self.response(pendingcase,self.event(pendingcase,(4,3)));pending=self.observation(pendingcase,None)
        body=self.record_body(pendingcase,response);body['expected_attempt_version']=1;n=self.nonce(pendingcase)
        require(self.record(pendingcase,body)['error']['code']=='E_INTEGRITY' and self.one_witness(pendingcase,n)
            and self.balances(pendingcase)==[0,0,2,3,True,30,40])
        require(not pendingcase.s.conn.execute('SELECT consumed FROM ra1_usage_observations WHERE id=%s',(pending['accounting_observation_id'],)).fetchone()['consumed'])
        self.mark('B19_pending_cannot_hide_contradiction',staleContradictionConsumedIncidentCommitted=True)

        broken=self.ready();response=self.response(broken);body=self.record_body(broken,response)
        with broken.s.unit(write=True):broken.s.conn.execute('UPDATE rt_executions SET record_digest=%s WHERE run_id=%s',('0'*64,broken.run))
        n=self.nonce(broken);require(self.record(broken,body)['error']['code']=='E_INTEGRITY' and self.nonce(broken)==n
            and self.balances(broken)==[10,20,0,0,False,30,40])
        require(not broken.s.conn.execute('SELECT consumed FROM ra1_response_observations WHERE id=%s',(response['observation_id'],)).fetchone()['consumed'])
        self.mark('B20_integrity_is_not_expiry',collectorDamagePreservesResponseAndReservation=True)

        alternate=Application._management(base.facade,'service_enroll',base.tokens['admin'],
            {'service':'otherAssessor','kind':'assessor','projects':['ra1Project']})
        self.forbidden.append(alternate['credential'].encode())
        rebound=self.ready();response=self.response(rebound);body=self.record_body(rebound,response)
        with rebound.s.unit(write=True):
            binding=rebound.s.conn.execute('SELECT binding FROM ra1_attempts WHERE run_id=%s',(rebound.run,)).fetchone()['binding']
            binding['assessor']='otherAssessor'
            rebound.s.conn.execute('UPDATE ra1_attempts SET binding=%s WHERE run_id=%s',(Jsonb(binding),rebound.run))
        n=self.nonce(rebound);require(self.record(rebound,body)['error']['code']=='E_INTEGRITY' and self.nonce(rebound)==n)
        self.mark('B21_sealed_binding_no_reassignment',assessorDuplicateMutationDenied=True)

        for port in ('openai','anthropic'):
            for usage in (None,(11,3)):
                wrong=self.ready(port);response=self.response(wrong,self.event(wrong,usage,model=False));body=self.record_body(wrong,response)
                r=self.record(wrong,body);require(self.stored(wrong)[0]['state']=='unsupported')
                require((r['ok'] and self.balances(wrong)==[10,20,0,0,False,30,40]) if usage is None else
                    (r['error']['code']=='E_BUDGET' and self.balances(wrong)==[10,20,0,0,True,30,40]))
        self.mark('B22_model_and_usage_precedence',unknownAndOverboundPorts=2,unsupportedPreserved=True)

        rehashed=self.ready();response=self.response(rehashed);body=self.record_body(rehashed,response)
        require(self.record(rehashed,body)['ok'])
        with rehashed.s.unit(write=True):
            rec,payload=self.stored(rehashed)
            payload['projection']['assessment']['risk']['rationale']='coherently replaced assessment'
            payload['packet']['assessment']=payload['projection']['assessment']
            payload['packet']['assessment_digest']=digest(payload['packet']['assessment'])
            ref=rehashed.s.blobs.put(canonical(payload))
            rehashed.s.conn.execute('UPDATE ra1_response_records SET payload_ref=%s,digest=%s WHERE run_id=%s',(Jsonb(ref),digest(payload),rehashed.run))
        n=self.nonce(rehashed);require(self.record(rehashed,body,channel=False)['error']['code']=='E_INTEGRITY' and self.nonce(rehashed)==n)
        self.mark('B23_record_issuance_anchor',coherentAssessmentProjectionPacketReplacementDenied=True)

        for column in ('lease_expires','run_deadline'):
            missing=self.ready();response=self.response(missing);body=self.record_body(missing,response)
            with missing.s.unit(write=True):missing.s.conn.execute('UPDATE rt_runs SET '+column+'=NULL WHERE id=%s',(missing.run,))
            n=self.nonce(missing);r=self.record(missing,body)
            require(r['error']['code']=='E_STALE' and self.nonce(missing)==n and self.balances(missing)==[10,20,0,0,False,30,40])
            require(not missing.s.conn.execute('SELECT consumed FROM ra1_response_observations WHERE id=%s',(response['observation_id'],)).fetchone()['consumed'])
        self.mark('B24_missing_time_is_not_elapsed',missingLeaseAndRunDeadlineFailClosed=True)

        # Last shared namespace: interrupt after external witness persistence, before SQL commit.
        uncertain=self.ready();response=self.response(uncertain);body=self.record_body(uncertain,response)
        save=uncertain.s._save_witness
        def interrupted(value):save(value);raise OSError('synthetic precommit exception')
        with patch.object(uncertain.s,'_save_witness',interrupted):require(self.record(uncertain,body)['error']['code']=='E_DEPENDENCY')
        require(self.balances(uncertain)==[10,20,0,0,False,30,40]
            and uncertain.s.conn.execute('SELECT count(*) AS n FROM ra1_response_records WHERE run_id=%s',(uncertain.run,)).fetchone()['n']==0)
        require(self.record(uncertain,body)['error']['code']=='E_UNRESOLVED')
        self.mark('B17_record_uncertainty',rollbackDemonstratedOnlyForInjectedPrecommitFailure=True,noRepair=True)
        return {'scope':'S5-B response_only; no guarded application acceptance/submit or full RA1 I/A',
            'ordinaryWorkerDispatches':0,'qaModelInvocations':0,'fullRA1CasesNotRun':27,'seededAssignmentAndCollectorFacts':True,
            'partialFrameAccountingSupported':False,'actualProcessRestartTested':False}
