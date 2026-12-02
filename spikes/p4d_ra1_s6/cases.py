"""Actual recipient-owned confidential copies, current-authority ordering and replay."""
from threading import get_ident
from unittest.mock import patch
import gc
import pickle
import weakref
from runtime_candidate.application import Application
from runtime_candidate.common import canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Jsonb, token_digest
from runtime_ra1.handoff_storage import HandoffStore, PROFILE
from runtime_ra1.response_storage import ResponseStore
from runtime_ra1.handoff import Handoff, _Receiver, _Destination
from runtime_ra1.management import Management
from spikes.p4d_ra1_s5b.cases import Cases as Previous


class Cases(Previous):
    def new(self,cls=HandoffStore,observer=None):return super().new(cls,observer)
    def context(self,port='openai',cls=Handoff):return super().context(port,cls)

    def setup_base(self):
        original=Application._management;self.services={}
        def enroll(facade,op,token,p):
            reply=original(facade,op,token,p)
            if op=='service_enroll':self.services[p['kind']]=reply['credential']
            return reply
        with patch.object(Application,'_management',enroll):base=super().setup_base()
        self.assessor=self.services['assessor']
        self.writer=HandoffStore(base.s.schema,base.s.root);self.handles.append(self.writer)
        return base

    def candidate(self,port='openai'):
        c=self.ready(port);obs=self.response(c);require(self.record(c,self.record_body(c,obs))['result']['state']=='candidate_ready')
        c.raw=self.request('reasoning_candidate_read',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        c.packet=self.stored(c)[1]['packet']
        c.frame=canonical({'version':'ra1-authority-1.0.0','operation':'reasoning_candidate_read','ok':True,'result':c.packet})
        return c

    def endpoint(self,c,credential=None):return c.service.new_assessor_receiver(credential or self.assessor,c.raw)
    def deliver(self,c,receiver,credential=None):return c.service.candidate_driver(credential or self.assessor,c.raw,receiver=receiver)

    def audit(self,c):
        return [self.nonce(c),self.balances(c),c.s.conn.execute('SELECT version FROM ra1_attempts WHERE run_id=%s',(c.run,)).fetchone()['version'],
            *[c.s.conn.execute('SELECT count(*) AS n FROM '+t).fetchone()['n'] for t in
              ('rt_events','ra1_private_receipts','rt_assessments','rt_reports','ra1_response_records')],
            {p.relative_to(c.s.root).as_posix():sha(p.read_bytes()) for p in c.s.root.rglob('*') if p.is_file()}]

    def write(self,action):
        with self.writer.unit(write=True):return action(self.writer.conn)

    def run(self):
        base=self.setup_base();self.denial(lambda:ResponseStore(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.mark('H01_profile',profile=PROFILE,previousProfileRejected=True)
        first=None
        for port in ('local_host','openai','anthropic'):
            c=self.candidate(port);before=self.audit(c);receiver=self.endpoint(c)
            require(receiver.received(self.assessor)==b'' and not receiver.finished(self.assessor))
            chunks=[];accept=_Destination.accept;finish=_Receiver._finish
            def actual(state,destination,chunk):
                require(c.s._unit_owner==get_ident());chunks.append(len(chunk));return accept(state,destination,chunk)
            def eof(destination):require(c.s._unit_owner==get_ident());return finish(destination)
            with patch.object(_Destination,'accept',actual),patch.object(_Receiver,'_finish',eof):result=self.deliver(c,receiver)
            require(result=={'delivered':True,'bytes':len(c.frame)} and receiver.received(self.assessor)==c.frame
                and receiver.finished(self.assessor) and strict_json(receiver.received(self.assessor))['result']==c.packet)
            require(chunks and max(chunks)<=4096 and sum(chunks)==len(c.frame) and len(c.frame)<=65536 and self.audit(c)==before)
            require(receiver not in c.service._assessor_receivers)
            self.mark('H02_positive_'+port,actualRecipientBytes=True,copies=len(chunks),maxCopy=max(chunks),framedBytes=len(c.frame),zeroSQLWitnessEffects=True)
            first=first or c

        c=self.candidate();before=self.audit(c)
        for credential in (None,base.tokens['admin'],base.tokens['owner'],base.tokens['viewer'],c.credential,self.services['worker'],self.services['collector']):
            self.denial(lambda t=credential:c.service.new_assessor_receiver(t,c.raw),{'E_AUTH'})
        other=Application._management(base.facade,'service_enroll',base.tokens['admin'],{'service':'otherAssessor','kind':'assessor','projects':['ra1Project']})['credential']
        self.forbidden.append(other.encode())
        self.denial(lambda:c.service.new_assessor_receiver(other,c.raw),{'E_DENIED'})
        self.mark('H03_intended_audience',wrongUserGatewayWorkerCollectorAssessorDenied=True)

        before=self.audit(c);result=c.service.dispatch_authority(self.assessor,c.raw)
        require(result=={'version':'ra1-authority-1.0.0','operation':'reasoning_candidate_read','ok':False,'error':{'code':'E_DENIED'}} and self.audit(c)==before)
        self.mark('H04_no_unguarded_dispatch',noWholePacketReturn=True)

        receiver=self.endpoint(c)
        for token in (other,c.credential):
            result=self.deliver(c,receiver,token);require(not result['delivered'] and result['bytes']==0)
        require(self.deliver(c,receiver)['delivered'])
        require(self.deliver(c,receiver,other)['bytes']==0)
        self.denial(lambda:receiver.received(other),{'E_DENIED'})
        self.denial(lambda:receiver.received(c.credential),{'E_AUTH'})
        try:pickle.dumps(receiver)
        except TypeError:pass
        else:raise AssertionError('Receiver must not serialize')
        self.mark('H05_wrong_caller_cannot_burn_or_read',recipientHasUsableOwnedEndpoint=True,noHistoricalByteCountLeak=True)

        c=self.candidate();receiver=self.endpoint(c)
        def revoke(stage):
            if stage=='assessor_chunk_finished:0':self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
        c.service.observer=revoke;result=self.deliver(c,receiver);c.service.observer=None
        require(not result['delivered'] and receiver.received(self.assessor)==c.frame[:4096] and not receiver.finished(self.assessor))
        require(self.deliver(c,receiver)['bytes']==0)
        self.denial(lambda:self.endpoint(c),{'E_DENIED'})
        self.mark('H06_revocation_between_actual_copies',prefixBytes=4096,noResumeNoErrorFrameAppend=True)

        c=self.candidate();receiver=self.endpoint(c);pending=[]
        def observation(stage):
            if stage=='assessor_chunk_finished:0':pending.append(self.observation(c,None))
        c.service.observer=observation;result=self.deliver(c,receiver);c.service.observer=None
        require(not result['delivered'] and receiver.received(self.assessor)==c.frame[:4096] and not receiver.finished(self.assessor))
        require(self.account(c,self.body(c,pending[0]))['ok'])
        before=self.audit(c);fresh=self.endpoint(c);require(self.deliver(c,fresh)['delivered'] and fresh.received(self.assessor)==c.frame and self.audit(c)==before)
        self.mark('H07_pending_then_fresh_acquisition',oldPrefixNotResumed=True,readOnlyAfterAuthorizedReduction=True)

        c=self.candidate();obs=self.observation(c,[4,3]);require(not self.account(c,self.body(c,obs))['ok'])
        before=self.audit(c);self.denial(lambda:self.endpoint(c),{'E_UNRESOLVED'});require(self.audit(c)==before)
        self.mark('H08_incident_blocks_acquisition',historicalCandidateNotAuthority=True)

        for change in ('cancel','expire'):
            c=self.candidate();receiver=self.endpoint(c)
            self.write(lambda conn:conn.execute('UPDATE rt_runs SET cancel_requested=true WHERE id=%s',(c.run,))) if change=='cancel' else self.write(
                lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(c.run,)))
            before=self.audit(c);require(not self.deliver(c,receiver)['delivered'] and receiver.received(self.assessor)==b'' and self.audit(c)==before)
        self.mark('H09_cancel_expiry_before_first_copy',zeroBytes=True)

        c=self.candidate()
        for table,column in (('ra1_source_approvals','sha256'),('ra1_capabilities','derivation_profile')):
            key='id' if table=='ra1_source_approvals' else 'port'
            value=self.offer(c)['sourceManifest'][0]['artifactId'] if key=='id' else 'openai'
            old=base.s.conn.execute('SELECT '+column+' FROM '+table+' WHERE project=%s AND '+key+'=%s',('ra1Project',value)).fetchone()[column]
            self.write(lambda conn:conn.execute('UPDATE '+table+' SET '+column+'=%s WHERE project=%s AND '+key+'=%s',('0'*64,'ra1Project',value)))
            self.denial(lambda:self.endpoint(c),{'E_DENIED'})
            self.write(lambda conn:conn.execute('UPDATE '+table+' SET '+column+'=%s WHERE project=%s AND '+key+'=%s',(old,'ra1Project',value)))
        self.mark('H10_current_source_and_capability_registry',temporaryControlledRegistryStimuli=True)

        c=self.candidate();receiver=self.endpoint(c)
        self.write(lambda conn:conn.execute("UPDATE projects SET enabled=false WHERE id='ra1Project'"))
        require(not self.deliver(c,receiver)['delivered'] and receiver.received(self.assessor)==b'')
        self.write(lambda conn:conn.execute("UPDATE projects SET enabled=true WHERE id='ra1Project'"))
        config=base.s.conn.execute("SELECT payload FROM rt_configs WHERE project='ra1Project' AND version=2").fetchone()['payload']
        changed=dict(config,outboundProviders=['syntheticDeniedRoute'])
        self.write(lambda conn:conn.execute("UPDATE rt_configs SET payload=%s WHERE project='ra1Project' AND version=2",(Jsonb(changed),)))
        self.denial(lambda:self.endpoint(c),{'E_DENIED'})
        self.write(lambda conn:conn.execute("UPDATE rt_configs SET payload=%s WHERE project='ra1Project' AND version=2",(Jsonb(config),)))
        self.mark('H11_identity_project_and_outbound_policy',readScopeRecheckedWithoutGatewaySecret=True)

        c=self.candidate();receiver=self.endpoint(c)
        enrolled=Management(base.s).dispatch_authority(base.tokens['admin'],self.request('gateway_enroll',{'gateway_id':'alternateGateway','projects':['ra1Project']}))
        require(enrolled['ok']);self.forbidden.append(enrolled['result']['credential'].encode())
        self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
        self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET gateway='alternateGateway',gateway_epoch=1 WHERE run_id=%s",(c.run,)))
        require(self.deliver(c,receiver)['error']['code']=='E_INTEGRITY' and receiver.received(self.assessor)==b'')
        before=self.audit(c)
        diagnostic=c.service.dispatch_authority(enrolled['result']['credential'],self.request('reasoning_read',
            {'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']}))
        require(diagnostic=={'version':'ra1-authority-1.0.0','operation':'reasoning_read','ok':False,'error':{'code':'E_DENIED'}}
            and self.audit(c)==before)
        require(not self.view(c)['candidateAvailable'])
        self.mark('H12_original_gateway_routing_pin',legitimateAlternateCannotReviveOriginalOffer=True)

        c=self.candidate();receiver=self.endpoint(c)
        self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()+interval '1 second' WHERE run_id=%s",(c.run,)))
        def expire(stage):
            if stage=='before_read_time_check':c.s.conn.execute('SELECT pg_sleep(1.1)')
        c.service.observer=expire;before=self.audit(c);result=self.deliver(c,receiver);c.service.observer=None
        require(result['error']['code']=='E_STALE' and receiver.received(self.assessor)==b'' and self.audit(c)==before)
        self.mark('H13_expiry_at_final_witness_predicate',zeroCopiesAfterElapsedTime=True)

        c=self.candidate();receiver=self.endpoint(c);last=(len(c.frame)-1)//4096
        def before_eof(stage):
            if stage=='assessor_chunk_finished:'+str(last):self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
        c.service.observer=before_eof;result=self.deliver(c,receiver);c.service.observer=None
        require(not result['delivered'] and receiver.received(self.assessor)==c.frame and not receiver.finished(self.assessor))
        c=self.candidate();receiver=self.endpoint(c);require(self.deliver(c,receiver)['delivered'])
        self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
        require(receiver.finished(self.assessor) and receiver.received(self.assessor)==c.frame)
        self.mark('H14_authenticated_EOF_order',revokeBeforeFinishNoEOF=True,finishBeforeRevokeNotWithdrawn=True)

        c=self.candidate();reopened=HandoffStore(base.s.schema,base.s.root);self.handles.append(reopened);service=Handoff(reopened)
        before=self.audit(c)
        with (patch('runtime_ra1.response.project',side_effect=AssertionError('No projection on read')),
              patch('runtime_ra1.response.validate_candidate',side_effect=AssertionError('No core on read'))):
            for _ in range(2):
                receiver=service.new_assessor_receiver(self.assessor,c.raw)
                require(service.candidate_driver(self.assessor,c.raw,receiver=receiver)['delivered'] and receiver.received(self.assessor)==c.frame)
        require(self.audit(c)==before)
        self.mark('H15_fresh_connection_service_reacquisition',sameProcessImmutableReadOnly=True)

        empty=Handoff._wire({'padding':''});size=65536-len(empty)
        require(len(Handoff._wire({'padding':'x'*size}))==65536)
        self.denial(lambda:Handoff._wire({'padding':'x'*(size+1)}),{'E_BUDGET'})
        self.mark('H16_full_wire_size_boundary',pureEncoderProbe=True,wrapperIncluded=True,maxBytes=65536)

        c=self.candidate();receiver=self.endpoint(c);ref=weakref.ref(receiver)
        del receiver;gc.collect();require(ref() is None and not c.service._assessor_receivers)
        self.mark('H17_recipient_lifecycle',weakRegistryDoesNotRetainPlaintext=True)

        c=self.candidate();receiver=self.endpoint(c)
        self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=deadline+interval '1 hour' WHERE run_id=%s",(c.run,)))
        before=self.audit(c);result=self.deliver(c,receiver)
        require(result['error']['code']=='E_INTEGRITY' and result['bytes']==0 and receiver.received(self.assessor)==b''
            and not receiver.finished(self.assessor) and self.audit(c)==before)
        require(not self.view(c)['candidateAvailable'] and not self.view(c)['fences']['authorityCurrent'])
        self.mark('H19_immutable_original_deadline',extendedSQLDeadlineCannotExtendOriginalOffer=True)

        # Last: revoke original assessor epoch, then seed a fresh credential at the new epoch.
        c=self.candidate();receiver=self.endpoint(c)
        Application._management(base.facade,'service_revoke',base.tokens['admin'],{'service':'assessorA'})
        self.denial(lambda:self.endpoint(c),{'E_AUTH'})
        new=base.s.issue_token('s');self.forbidden.append(new.encode())
        def reenroll(conn):
            conn.execute("UPDATE rt_services SET enabled=true WHERE id='assessorA'")
            conn.execute("INSERT INTO rt_credentials SELECT %s,id,epoch,clock_timestamp()+interval '30 minutes' FROM rt_services WHERE id='assessorA'",(token_digest(new,'s'),))
        self.write(reenroll)
        self.denial(lambda:self.endpoint(c,new),{'E_DENIED'})
        require(self.deliver(c,receiver,new)['bytes']==0 and receiver.received(self.assessor)==b'')
        self.mark('H18_new_epoch_cannot_take_old_candidate',newCredentialFactsExplicitlySeeded=True)
        return {'scope':'S6 handoff_only; no assessment_accept/worker_submit/publication/full RA1 I/A',
            'ordinaryWorkerDispatches':0,'qaModelInvocations':0,'fullRA1CasesNotRun':27,'seededAssignmentAndCollectorFacts':True,
            'partialFrameAccountingSupported':False,'actualProcessRestartTested':False,'wireSizeBoundaryIsPureProbe':True}
