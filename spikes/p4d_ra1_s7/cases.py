"""Actual endpoint -> public assessment API, atomic linkage and receipt replay."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from pathlib import Path
from runtime_candidate.application import Application
from runtime_candidate.common import VERSION, canonical, digest, require, strict_json
from runtime_candidate.storage import Jsonb, token_digest
from runtime_ra1.acceptance import Acceptance, GuardedApplication
from runtime_ra1.acceptance_storage import AcceptanceStore, PROFILE
from runtime_ra1.handoff_storage import HandoffStore
from spikes.p4d_ra1_s6.cases import Cases as Previous
from spikes.p4d_ra1_s5b.cases import Cases as ResponseCases


class Cases(Previous):
    def new(self,cls=AcceptanceStore,observer=None):return super().new(cls,observer)
    def context(self,port='openai',cls=Acceptance):return super().context(port,cls)

    def setup_base(self):
        original=Application._management;self.services={};self.calls=0
        def enroll(facade,op,token,p):
            reply=original(facade,op,token,p)
            if op=='service_enroll':self.services[p['kind']]=reply['credential']
            return reply
        with patch.object(Application,'_management',enroll):base=ResponseCases.setup_base(self)
        self.assessor=self.services['assessor'];self.writer=AcceptanceStore(base.s.schema,base.s.root);self.handles.append(self.writer)
        return base

    def prepared(self,port='openai'):
        c=self.ready(port);obs=self.response(c);c.recordBody=self.record_body(c,obs);c.recordReply=self.record(c,c.recordBody)
        require(c.recordReply['result']['state']=='candidate_ready')
        c.raw=self.request('reasoning_candidate_read',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        endpoint=self.endpoint(c);require(self.deliver(c,endpoint)['delivered'] and endpoint.finished(self.assessor))
        c.acceptBody=strict_json(endpoint.received(self.assessor))['result']  # Actual confidential recipient bytes.
        require(c.acceptBody['version']==VERSION)
        c.app=GuardedApplication(c.s.schema,c.s.root);self.handles.append(c.app)
        return c

    def accept(self,c,body=None,*,app=None,credential=None):
        self.calls+=1;require(self.calls<=64,'E_BUDGET')
        return (app or c.app).dispatch('assessment_accept',credential or self.assessor,c.acceptBody if body is None else body)

    def counts(self,c):
        run=c.s.run('ra1Project',c.run)
        return [self.nonce(c),run['state'],run['version'],run['sequence'],self.balances(c),
            *[c.s.conn.execute('SELECT count(*) AS n FROM '+t+' WHERE run_id=%s',(c.run,)).fetchone()['n']
              for t in ('rt_assessments','ra1_acceptances','ra1_acceptance_provenance','rt_reports')]]

    def run(self):
        base=self.setup_base()
        self.denial(lambda:HandoffStore(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.denial(lambda:Application(base.s.schema,base.s.root),{'E_VERSION'})
        self.mark('S701_exclusive_factory',profile=PROFILE,legacyAndPriorProfileRejected=True)

        positives=[]
        import runtime_candidate.application as frozen
        for port in ('local_host','openai','anthropic'):
            c=self.prepared(port);before=self.counts(c);bodypin=digest(c.acceptBody)
            with patch.object(frozen,'prepare',wraps=frozen.prepare) as prepare:
                result=self.accept(c);require(prepare.call_count==1)
            require(result=={'accepted':True,'assessmentDigest':c.acceptBody['assessment_digest']} and self.one_witness(c,before[0]))
            after=self.counts(c);require(after[1]=='analyzing' and after[2:4]==[before[2]+1,before[3]+1]
                and after[4]==before[4] and after[5:]==[1,1,1,0] and digest(c.acceptBody)==bodypin)
            view=self.view(c);require(view['state']=='accepted' and view['assessmentAccepted'] and not view['candidateAvailable'])
            positives.append(c)
            self.mark('S702_endpoint_accept_'+port,normalPublicDispatch=True,oneFrozenPrepare=True,oneUnitAndAnchoredLink=True)

        c=positives[0];before=self.counts(c)
        with (patch.object(frozen,'prepare',side_effect=AssertionError('No replay core')),
              patch('runtime_ra1.response.project',side_effect=AssertionError('No replay projection')),
              patch.object(c.app.blobs,'put',side_effect=AssertionError('No replay blob write'))):
            require(self.accept(c)=={'accepted':True,'assessmentDigest':c.acceptBody['assessment_digest']})
        require(self.counts(c)==before)
        changed=deepcopy(c.acceptBody);changed['assessment']['risk']['rationale']='changed after acceptance'
        changed['assessment_digest']=digest(changed['assessment'])
        self.denial(lambda:self.accept(c,changed),{'E_CONFLICT'})
        self.mark('S703_exact_readonly_replay',noCoreProjectionBlobsWitnessOrEvent=True)

        other=Application._management(base.facade,'service_enroll',base.tokens['admin'],
            {'service':'otherAssessor','kind':'assessor','projects':['ra1Project']})['credential'];self.forbidden.append(other.encode())
        c=self.prepared();before=self.counts(c)
        for credential,code in ((other,'E_DENIED'),(self.services['worker'],'E_AUTH'),(self.services['collector'],'E_AUTH'),
            (c.credential,'E_AUTH'),(base.tokens['admin'],'E_AUTH')):
            self.denial(lambda t=credential:self.accept(c,credential=t),{code})
        for kind in ('nested','digest','scope','fence_bool'):
            changed=deepcopy(c.acceptBody)
            if kind=='nested':
                changed['assessment']['risk']['rationale']='self-hashed replacement';changed['assessment_digest']=digest(changed['assessment'])
            elif kind=='digest':changed['bundle_digest']='0'*64
            elif kind=='scope':changed['effect_nonce']='1'*32
            else:changed['fence']=True
            self.denial(lambda b=changed:self.accept(c,b),{'E_INPUT'} if kind=='fence_bool' else {'E_INTEGRITY'})
        require(self.counts(c)==before)
        self.mark('S704_audience_and_full_packet',sameProjectAlternateDenied=True,coherentNestedReplacementDenied=True,strictBoolFence=True)

        for cause,code in (('cancel','E_STALE'),('expiry','E_STALE'),('gateway','E_DENIED'),('incident','E_UNRESOLVED'),('pending','E_UNRESOLVED')):
            c=self.prepared()
            if cause=='cancel':self.write(lambda conn:conn.execute('UPDATE rt_runs SET cancel_requested=true WHERE id=%s',(c.run,)))
            elif cause=='expiry':self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(c.run,)))
            elif cause=='gateway':self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
            else:
                obs=self.observation(c,[4,3] if cause=='incident' else None)
                if cause=='incident':require(not self.account(c,self.body(c,obs))['ok'])
            before=self.counts(c);self.denial(lambda:self.accept(c),{code});require(self.counts(c)==before)
        self.mark('S705_fences_after_acquisition',actualPacketDoesNotSurviveLaterAuthorityLoss=True,causes=5)

        c=positives[1];body=deepcopy(c.acceptBody)
        self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(c.run,)))
        self.write(lambda conn:conn.execute("UPDATE rt_runs SET lease_expires=clock_timestamp()-interval '1 second',run_deadline=clock_timestamp()-interval '1 second',cancel_requested=true WHERE id=%s",(c.run,)))
        before=self.counts(c);require(self.accept(c,body)['accepted'] and self.counts(c)==before)
        self.write(lambda conn:conn.execute("UPDATE rt_runs SET state='completed' WHERE id=%s",(c.run,)))
        before=self.counts(c);require(self.accept(c,body)['accepted'] and self.counts(c)==before and self.counts(c)[-1]==0)
        self.mark('S706_historical_elapsed_replay',cancelAndDeadlinesDoNotCreateNewWork=True,completedRunStateExplicitlySeeded=True,noPublicationClaim=True)

        c=self.prepared();require(self.accept(c)['accepted'])
        obs=self.observation(c,[4,3]);require(not self.account(c,self.body(c,obs))['ok'])
        before=self.counts(c);require(self.accept(c)['accepted'] and self.counts(c)==before and self.view(c)['assessmentAccepted'])
        require(c.service.dispatch_authority(c.credential,self.request('reasoning_record',c.recordBody))==c.recordReply)
        require(c.service.dispatch_authority(c.credential,self.request('reasoning_admit',c.body))==c.admitted)
        claim,cap=c.service.claim_driver(c.credential,self.request('reasoning_release_claim',c.claim),receiver=c.receiver)
        require(claim==c.claimed and cap is None)
        self.mark('S707_preserve_accepted_and_original_receipts',lateIncidentHistoricalOnly=True,noPromotionOrSecondBudgetEffect=True)

        c=self.prepared();require(self.accept(c)['accepted'])
        policy=base.s.conn.execute("SELECT payload FROM ra1_policies WHERE project='ra1Project' AND version=2").fetchone()['payload']
        narrowed=deepcopy(policy);narrowed['source_ids']=narrowed['source_ids'][1:]
        self.write(lambda conn:conn.execute("UPDATE ra1_policies SET payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(narrowed),digest(narrowed))))
        before=self.counts(c);self.denial(lambda:self.accept(c),{'E_DENIED'});require(self.counts(c)==before)
        self.write(lambda conn:conn.execute("UPDATE ra1_policies SET payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(policy),digest(policy))))
        self.mark('S708_history_source_consent',acceptedAckRequiresOriginalOfferSourcesStillApproved=True)

        c=self.prepared();before=self.counts(c);barrier=Barrier(2)
        c.app.observer=lambda stage:barrier.wait(25) if stage=='accept_read_plan' else None
        with patch.object(frozen,'prepare',wraps=frozen.prepare) as prepare:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=[f.result(55) for f in [pool.submit(self.accept,c) for _ in range(2)]]
            require(prepare.call_count==1)
        c.app.observer=None
        require(results[0]==results[1] and results[0]['accepted'] and self.one_witness(c,before[0]) and self.counts(c)[5:]==[1,1,1,0])
        self.mark('S709_concurrent_read_plan_race',onePrepareOneLinkOneEventOneWitness=True)

        c=self.prepared();pristine=deepcopy(c.acceptBody)
        def mutate(stage):
            if stage=='assessment_rows_written':c.acceptBody['assessment']['risk']['rationale']='caller changed after frozen row write'
        c.app.observer=mutate;require(self.accept(c)['accepted']);c.app.observer=None
        row=c.s.conn.execute('SELECT assessment_ref FROM rt_assessments WHERE run_id=%s',(c.run,)).fetchone()
        require(c.s.blobs.get(row['assessment_ref'])==canonical(pristine['assessment']) and digest(c.acceptBody)!=digest(pristine))
        before=self.counts(c);require(self.accept(c,pristine)['accepted'] and self.counts(c)==before)
        self.denial(lambda:self.accept(c),{'E_CONFLICT'})
        self.mark('S710_private_input_freeze',callerMutationCannotPoisonFrozenRowsOrAnchoredLink=True)

        orphan=self.prepared()
        with orphan.s.unit(write=True):
            b=orphan.acceptBody;bundle=orphan.s.blobs.put(canonical(b['bundle']));assessed=orphan.s.blobs.put(canonical(b['assessment']))
            orphan.s.conn.execute('INSERT INTO rt_assessments VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                (b['project'],b['run_id'],b['assignment'],b['fence'],Jsonb(bundle),Jsonb(assessed),b['bundle_digest'],b['assessment_digest'],b['execution_digest'],'assessorA'))
        before=self.counts(orphan);self.denial(lambda:self.accept(orphan),{'E_UNRESOLVED'});require(self.counts(orphan)==before)
        self.denial(lambda:self.endpoint(orphan),{'E_INTEGRITY'})
        result=orphan.service.dispatch_authority(base.tokens['viewer'],self.request('reasoning_read',{'project':'ra1Project','run_id':orphan.run,'attempt_id':orphan.body['attempt_id']}))
        require(result['error']['code']=='E_INTEGRITY')
        regressed=self.prepared();require(self.accept(regressed)['accepted'])
        self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET state='candidate_ready' WHERE run_id=%s",(regressed.run,)))
        self.write(lambda conn:conn.execute("UPDATE rt_runs SET state='awaiting_assessment' WHERE id=%s",(regressed.run,)))
        self.denial(lambda:self.endpoint(regressed),{'E_INTEGRITY'})
        self.mark('S711_no_orphan_adoption_or_phase_regression',orphanBaseRowExplicitlySeeded=True,noCandidateBytesOrFalseIndicators=True)

        c=self.prepared();before=self.counts(c)
        def fail(stage):
            if stage=='assessment_rows_written':raise OSError('synthetic pre-link interruption')
        c.app.observer=fail;self.denial(lambda:self.accept(c),{'E_DEPENDENCY'});c.app.observer=None
        require(self.counts(c)==before)
        require(self.accept(c)['accepted'])
        self.mark('S712_prelink_failure_rolls_back',noBaseRowEventOrLinkAdopted=True,explicitRetryAfterProvenRollback=True)

        c=self.prepared();require(self.accept(c)['accepted'])
        fresh=GuardedApplication(c.s.schema,c.s.root);self.handles.append(fresh);before=self.counts(c)
        with patch.object(frozen,'prepare',side_effect=AssertionError('No restart core')):
            require(self.accept(c,app=fresh)['accepted'] and self.counts(c)==before)
        self.write(lambda conn:conn.execute('UPDATE ra1_acceptances SET digest=%s WHERE run_id=%s',('0'*64,c.run)))
        self.denial(lambda:self.accept(c,app=fresh),{'E_INTEGRITY'})
        self.mark('S713_fresh_connection_and_link_integrity',sameProcessReopenOnly=True)

        c=self.prepared();require(self.accept(c)['accepted']);before=self.counts(c)
        lease=c.s.issue_token('l');self.forbidden.append(lease.encode())
        body={'version':VERSION,'project':'ra1Project','run_id':c.run,'assignment':c.acceptBody['assignment'],
            'fence':c.acceptBody['fence'],'lease_token':lease,'assessment_digest':c.acceptBody['assessment_digest']}
        self.denial(lambda:c.app.dispatch('worker_submit',self.services['worker'],body),{'E_UNRESOLVED'})
        aid=next(v['artifactId'] for v in self.offer(c)['sourceManifest'] if v['classification']=='safe')
        params={'project':'ra1Project','run_id':c.run,'artifact_id':aid};body={'version':VERSION,**params}
        self.denial(lambda:c.app.dispatch('source_read',base.tokens['viewer'],body),{'E_VERSION'})
        with c.s.unit(base.tokens['viewer']) as (actor,_):raw=Application._read_locked(c.app,'source_read',actor,params)
        def release():
            with c.app.release_unit('source_read',base.tokens['viewer'],body,raw):raise AssertionError('No legacy content release')
        self.denial(release,{'E_VERSION'});require(self.counts(c)==before)
        self.mark('S714_no_unguarded_worker_or_content_release',normalAndBufferedReleasePathsDenied=True)

        from runtime_ra1 import acceptance_storage as startup
        root=Path(__file__).resolve().parents[2];probe=self.workspace/'dependency-probe';probe.mkdir()
        for name in startup.PIN_PATHS:
            destination=probe/name;destination.parent.mkdir(parents=True,exist_ok=True);destination.write_bytes((root/name).read_bytes())
        with patch.object(startup,'ROOT',probe):
            startup.compatibility()
            for name in ('schemas/qa-assessment-v2.schema.json','spikes/hc1/HOST-INSTRUCTIONS.md'):
                path=probe/name;original=path.read_bytes();path.write_bytes(original+b'\n')
                self.denial(startup.compatibility,{'E_DEPENDENCY'});path.write_bytes(original)
        self.mark('S716_startup_schema_instruction_pins',copiedDependencyProbeOnly=True,originalSourcesNeverModified=True)

        # Last namespace: externally persisted witness + injected precommit exception, no repair.
        c=self.prepared();before=self.counts(c);save=c.app.store._save_witness
        def interrupted(value):save(value);raise OSError('synthetic precommit failure after witness')
        with patch.object(c.app.store,'_save_witness',interrupted):self.denial(lambda:self.accept(c),{'E_DEPENDENCY'})
        require(self.counts(c)==before)
        self.denial(lambda:self.accept(c),{'E_UNRESOLVED'})
        self.mark('S715_acceptance_witness_uncertainty',SQLRollbackDemonstratedForInjectedFailure=True,noRepairNoPublication=True)
        return {'scope':'S7 acceptance_only; no worker receipt/submit/publication/read profile/full RA1 I/A',
            'ordinaryWorkerDispatches':0,'guardedAssessmentRequests':self.calls,'qaModelInvocations':0,'fullRA1CasesNotRun':27,
            'seededAssignmentAndCollectorFacts':True,'partialFrameAccountingSupported':False,'actualProcessRestartTested':False,
            'completedRunStateSeeded':True}
