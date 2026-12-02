"""Current worker authority, historical deadline reads and zero receipt effects."""
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import patch
from runtime_candidate.application import Application
from runtime_candidate.common import canonical,digest,require,strict_json
from runtime_candidate.storage import Jsonb,token_digest
from runtime_ra1.acceptance_storage import AcceptanceStore
from runtime_ra1.acceptance import GuardedApplication
from runtime_ra1.worker_receipt_storage import WorkerReceiptStore,PROFILE
from runtime_ra1.worker_receipt import WorkerReceipt,ReceiptApplication
from runtime_ra1.response import PORTS
from spikes.p4d_ra1_s7.cases import Cases as Previous
from spikes.p4d_ra1_s5b.cases import Cases as ResponseCases


class Cases(Previous):
    def new(self,cls=WorkerReceiptStore,observer=None):return super().new(cls,observer)
    def context(self,port='openai',cls=WorkerReceipt):return super().context(port,cls)

    def setup_base(self):
        original=Application._management;self.services={};self.calls=0
        def enroll(facade,op,token,p):
            result=original(facade,op,token,p)
            if op=='service_enroll':self.services[p['kind']]=result['credential']
            return result
        with patch.object(Application,'_management',enroll):base=ResponseCases.setup_base(self)
        self.assessor=self.services['assessor'];self.worker=self.services['worker']
        self.writer=WorkerReceiptStore(base.s.schema,base.s.root);self.handles.append(self.writer)
        return base

    def prepared(self,port='openai'):
        c=self.ready(port);obs=self.response(c);c.recordBody=self.record_body(c,obs);c.recordReply=self.record(c,c.recordBody)
        require(c.recordReply['result']['state']=='candidate_ready')
        c.raw=self.request('reasoning_candidate_read',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        endpoint=self.endpoint(c);require(self.deliver(c,endpoint)['delivered'] and endpoint.finished(self.assessor))
        c.acceptBody=strict_json(endpoint.received(self.assessor))['result']
        c.app=ReceiptApplication(c.s.schema,c.s.root);self.handles.append(c.app)
        c.workerRaw=self.request('reasoning_worker_receipt',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        return c

    def accepted(self,port='openai'):
        c=self.prepared(port);require(self.accept(c)['accepted']);return c

    def receipt(self,c,*,credential=None,service=None,raw=None):
        return (service or c.service).dispatch_authority(credential or self.worker,raw or c.workerRaw)

    def expected(self,c):
        return {'version':'ra1-authority-1.0.0','operation':'reasoning_worker_receipt','ok':True,
            'result':{'assessment_digest':c.acceptBody['assessment_digest']}}

    def denied(self,result,code):
        require(result=={'version':'ra1-authority-1.0.0','operation':'reasoning_worker_receipt','ok':False,'error':{'code':code}})

    def run(self):
        base=self.setup_base()
        self.denial(lambda:AcceptanceStore(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.denial(lambda:GuardedApplication(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.mark('W01_profile',profile=PROFILE,previousFactoryRejected=True)
        for port in ('local_host','openai','anthropic'):
            c=self.accepted(port);before=self.audit(c);result=self.receipt(c)
            require(result==self.expected(c) and self.audit(c)==before and set(result['result'])=={'assessment_digest'})
            self.mark('W02_digest_'+port,actualEndpointAndGuardedAcceptance=True,zeroSQLBlobBudgetWitnessEffects=True)

        c=self.prepared();before=self.audit(c);self.denied(self.receipt(c),'E_UNRESOLVED');require(self.audit(c)==before)
        self.mark('W03_authorized_preaccept',noInventedAcceptedLabel=True)

        other=Application._management(base.facade,'service_enroll',base.tokens['admin'],{'service':'otherWorker','kind':'worker','projects':['ra1Project']})['credential']
        self.forbidden.append(other.encode());c=self.accepted();before=self.audit(c)
        for credential,code in ((None,'E_AUTH'),(base.tokens['admin'],'E_AUTH'),(base.tokens['viewer'],'E_AUTH'),
            (c.credential,'E_AUTH'),(self.assessor,'E_AUTH'),(self.services['collector'],'E_AUTH'),(other,'E_DENIED')):
            self.denied(c.service.dispatch_authority(credential,c.workerRaw),code)
        request=strict_json(c.workerRaw);request['params']['assessment_digest']='0'*64
        self.denied(self.receipt(c,raw=canonical(request)),'E_INPUT');require(self.audit(c)==before)
        self.mark('W04_audiences_and_closed_body',validSameProjectAlternateWorkerDenied=True,callerDigestDenied=True)

        c=self.accepted();before=self.audit(c)
        reopened=ReceiptApplication(c.s.schema,c.s.root);self.handles.append(reopened)
        with ExitStack() as stack:
            for port in PORTS.values():stack.enter_context(patch.object(port,'decode',side_effect=AssertionError('No receipt mapper')))
            stack.enter_context(patch('runtime_ra1.response.project',side_effect=AssertionError('No receipt projection')))
            stack.enter_context(patch('runtime_candidate.application.prepare',side_effect=AssertionError('No receipt core')))
            stack.enter_context(patch.object(reopened.blobs,'put',side_effect=AssertionError('No receipt write')))
            for _ in range(2):require(self.receipt(c,service=reopened.authority)==self.expected(c))
        require(self.audit(c)==before)
        self.mark('W05_repeat_fresh_connection_readonly',sameProcessOnly=True,noMapperCoreOrWrites=True)

        c=self.accepted()
        self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(c.run,)))
        self.write(lambda conn:conn.execute("UPDATE rt_runs SET lease_expires=clock_timestamp()-interval '1 second',run_deadline=clock_timestamp()-interval '1 second',cancel_requested=true WHERE id=%s",(c.run,)))
        before=self.audit(c)
        require(self.receipt(c)==self.expected(c) and self.receipt(c)==self.expected(c) and self.audit(c)==before)
        self.mark('W06_first_and_repeat_after_historical_expiry',cancelDoesNotInventPublication=True,digestOnly=True)

        c=self.accepted();pending=self.observation(c,None);before=self.audit(c)
        self.denied(self.receipt(c),'E_UNRESOLVED');require(self.audit(c)==before)
        require(self.account(c,self.body(c,pending))['ok'] and self.receipt(c)==self.expected(c))
        bad=self.observation(c,[4,3]);require(not self.account(c,self.body(c,bad))['ok'])
        before=self.audit(c);self.denied(self.receipt(c),'E_UNRESOLVED');require(self.audit(c)==before)
        self.mark('W07_pending_incident_fences',noExtraBudgetEffect=True)

        c=self.accepted();self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
        before=self.audit(c);self.denied(self.receipt(c),'E_DENIED');require(self.audit(c)==before)
        for accepted in (False,True):
            c=self.accepted() if accepted else self.prepared()
            self.write(lambda conn:conn.execute("UPDATE ra1_gateway_credentials SET expires=clock_timestamp()-interval '1 second' WHERE gateway=%s",(c.gateway_id,)))
            before=self.audit(c);self.denied(self.receipt(c),'E_DENIED');require(self.audit(c)==before)
        self.mark('W08_gateway_revocation',acceptedLinkIsNotCurrentAuthority=True,expiredGatewayBeforePhaseSameDenial=True)

        for accepted in (False,True):
            c=self.accepted() if accepted else self.prepared()
            self.write(lambda conn:conn.execute("UPDATE rt_runs SET worker='otherWorker' WHERE id=%s",(c.run,)))
            before=self.audit(c);self.denied(self.receipt(c),'E_DENIED');require(self.audit(c)==before)
        self.mark('W09_current_assignment_before_phase',acceptedAndUnacceptedSameDenial=True)

        c=self.accepted();policy=base.s.conn.execute("SELECT payload FROM ra1_policies WHERE project='ra1Project' AND version=2").fetchone()['payload']
        narrowed=deepcopy(policy);narrowed['source_ids']=narrowed['source_ids'][1:]
        self.write(lambda conn:conn.execute("UPDATE ra1_policies SET payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(narrowed),digest(narrowed))))
        before=self.audit(c);self.denied(self.receipt(c),'E_DENIED');require(self.audit(c)==before)
        self.write(lambda conn:conn.execute("UPDATE ra1_policies SET payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(policy),digest(policy))))
        self.mark('W10_current_source_consent',historicalAcceptanceDoesNotExpandScope=True)

        c=self.accepted();token=c.s.issue_token('s');self.forbidden.append(token.encode())
        self.write(lambda conn:conn.execute("INSERT INTO rt_credentials VALUES(%s,'workerA',1,clock_timestamp()+interval '10 minutes')",(token_digest(token,'s'),)))
        require(self.receipt(c,credential=token)==self.expected(c))
        self.write(lambda conn:conn.execute("UPDATE rt_credentials SET expires=clock_timestamp()-interval '1 second' WHERE digest=%s",(token_digest(token,'s'),)))
        before=self.audit(c);self.denied(self.receipt(c,credential=token),'E_AUTH');require(self.audit(c)==before)
        self.mark('W11_actual_credential_expiry',extraCredentialExplicitlySeeded=True,otherLiveTokenCannotExtendIt=True)

        c=self.accepted();self.write(lambda conn:conn.execute('UPDATE ra1_acceptances SET digest=%s WHERE run_id=%s',('0'*64,c.run)))
        before=self.audit(c);self.denied(self.receipt(c),'E_INTEGRITY');require(self.audit(c)==before)
        self.mark('W12_accepted_issuance_integrity',corruptLinkCannotMintDigest=True)

        c=self.accepted();before=self.audit(c)
        raw=strict_json(c.workerRaw);raw['params']['attempt_id']='otherAttempt'
        self.denied(self.receipt(c,raw=canonical(raw)),'E_DENIED');require(self.audit(c)==before)
        self.denial(lambda:c.app._publish({}),{'E_UNRESOLVED'})
        require(c.s.conn.execute('SELECT count(*) AS n FROM rt_reports WHERE run_id=%s',(c.run,)).fetchone()['n']==0)
        self.mark('W13_closed_publication_and_exact_attempt',digestReadIsNotSubmission=True)

        c=self.accepted();config=base.s.conn.execute("SELECT payload FROM rt_configs WHERE project='ra1Project' AND version=2").fetchone()['payload']
        policyrow=base.s.conn.execute("SELECT * FROM ra1_policies WHERE project='ra1Project' AND version=2").fetchone()
        successor=deepcopy(policyrow['payload']);successor['base_policy_version']=3
        def rebind(conn):
            conn.execute("INSERT INTO rt_configs VALUES('ra1Project',3,3,%s)",(Jsonb(config),))
            conn.execute("UPDATE rt_projects SET config_version=3,policy_version=3 WHERE project='ra1Project'")
            conn.execute('UPDATE rt_runs SET config_version=3,policy_version=3 WHERE id=%s',(c.run,))
            conn.execute('UPDATE rt_grants SET config_version=3,policy_version=3 WHERE id=%s',(base.grant,))
            conn.execute("UPDATE ra1_policies SET base_config=3,base_policy=3,payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(successor),digest(successor)))
        self.write(rebind);before=self.audit(c);self.denied(self.receipt(c),'E_DENIED');require(self.audit(c)==before)
        def restore(conn):
            conn.execute("UPDATE rt_projects SET config_version=2,policy_version=2 WHERE project='ra1Project'")
            conn.execute('UPDATE rt_runs SET config_version=2,policy_version=2 WHERE id=%s',(c.run,))
            conn.execute('UPDATE rt_grants SET config_version=2,policy_version=2 WHERE id=%s',(base.grant,))
            conn.execute("UPDATE ra1_policies SET base_config=2,base_policy=2,payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(policyrow['payload']),policyrow['digest']))
        self.write(restore)
        self.mark('W14_sealed_base_versions',consistentSuccessorMutableTupleCannotAdoptOldAcceptance=True,controlledSeededRebindRestored=True)

        c=self.accepted();token=c.s.issue_token('s');self.forbidden.append(token.encode())
        self.write(lambda conn:conn.execute("INSERT INTO rt_credentials VALUES(%s,'workerA',1,clock_timestamp()+interval '2 seconds')",(token_digest(token,'s'),)))
        reached=[]
        def expire(stage):
            if stage=='before_read_time_check':reached.append(True);c.s.conn.execute('SELECT pg_sleep(2.1)')
        c.service.observer=expire;before=self.audit(c);result=self.receipt(c,credential=token);c.service.observer=None
        self.denied(result,'E_STALE');require(reached==[True] and self.audit(c)==before)
        self.mark('W16_final_current_credential_clock',expiryAfterProofIOAndWitnessReadDeniesDigest=True)

        # Last: actual grant revocation is retained; no further new-work setup follows.
        unaccepted=self.prepared();accepted=self.accepted()
        Application._management(base.facade,'grant_revoke',base.tokens['owner'],{'project':'ra1Project','grant':base.grant})
        for c in (unaccepted,accepted):
            before=self.audit(c);self.denied(self.receipt(c),'E_DENIED');require(self.audit(c)==before)
        self.mark('W15_grant_auth_before_phase',acceptedAndUnacceptedAfterRevokeSameDenial=True,revocationNotRestored=True)
        return {'scope':'S8-A worker_receipt_only; publication/full RA1 I-A remain open','ordinaryWorkerDispatches':0,
            'qaModelInvocations':0,'fullRA1CasesNotRun':27,'seededAssignmentAndCollectorFacts':True,
            'actualProcessRestartTested':False,'partialFrameAccountingSupported':False,
            'seededExtraWorkerCredential':True,'controlledSuccessorTupleSeeded':True}
