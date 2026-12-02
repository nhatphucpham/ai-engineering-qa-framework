"""Actual guarded publication, anchored receipts and read-only race/loss history."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from copy import deepcopy
from pathlib import Path
from contextlib import ExitStack
from unittest.mock import patch
from types import SimpleNamespace
import uuid
from runtime_candidate.application import Application
from runtime_candidate.common import VERSION,Error,canonical,digest,require,sha,strict_json
from runtime_candidate.storage import Jsonb,token_digest
from runtime_candidate.execution_projection import project
from runtime_ra1.management import Management
from runtime_ra1.worker_receipt import ReceiptApplication
from runtime_ra1.worker_receipt_storage import WorkerReceiptStore
from runtime_ra1.publication import PublicationAuthority,PublicationApplication
from runtime_ra1.publication_storage import PublicationStore,PROFILE
from runtime_ra1.response import PORTS
from spikes.p4d_ra1_s8a.cases import Cases as Previous
from spikes.p4d_ra1_s5b.cases import Cases as ResponseCases
from spikes.p4d_rc1.corpus import authored_response
from spikes.p4d_rc1.contracts import response_contract
from spikes.vf1.run_vf1 import build_job,OMITTED


class Cases(Previous):
    def new(self,cls=PublicationStore,observer=None):return super().new(cls,observer)

    def context(self, port='openai', cls=PublicationAuthority):
        """Precompute/register a distinct scoped target before intake; no same-job fallback."""
        self.budget(); self.serial += 1
        base, s = self.base, self.base.s
        run_id = 'releaseRun' + str(self.serial)
        snapshot_id, fixture_id = 'releaseSnapshot' + str(self.serial), 'releaseFixture' + str(self.serial)
        record = deepcopy(base.f['record']); record['runId'] = run_id
        raw = canonical(record)
        job = build_job(record, sha(raw), [OMITTED], base.f['payloads'])
        target = dict(base.f['target'], runId=run_id, handoffId='releaseHandoff' + str(self.serial))
        projected = project(job, authored_response(job), target)
        sources = dict(base.f['sources'])
        sources['vf1-execution-record'] = (raw, 'restricted', base.f['sources']['vf1-execution-record'][2])
        sources['vf1-coverage-policy'] = (canonical(job), 'restricted', base.f['sources']['vf1-coverage-policy'][2])
        registered = Application.register_snapshot(base.facade, 'ra1Project', snapshot_id, 'repo_task', projected['bundle'],
                                                    sources=sources, mode='imported')
        intake = Application._command(base.facade, 'intake_snapshot', base.tokens['owner'],
            {'project': 'ra1Project', 'expected_config': 2, 'key': 'intake' + run_id, 'snapshot_ref': snapshot_id,
             'kind': 'repo_task', 'candidate_digest': registered['candidateDigest'], 'input_digest': registered['inputDigest']})
        Application._command(base.facade, 'run_start', base.tokens['owner'],
            {'project': 'ra1Project', 'run_id': run_id, 'expected_config': 2, 'grant': base.grant,
             'key': 'start' + run_id, 'intake_id': intake['intakeId']})
        assignment, effect = uuid.uuid4().hex, uuid.uuid4().hex
        lease=s.issue_token('l');self.forbidden.append(lease.encode())
        with s.unit(write=True):
            # Explicitly seeded assignment/accepted collector facts, not a full worker dispatcher.
            s.conn.execute('''UPDATE rt_runs SET state='awaiting_assessment',assignment=%s,fence=1,worker='workerA',worker_epoch=1,
                lease_hash=%s,lease_expires=clock_timestamp()+interval '10 minutes',
                run_deadline=clock_timestamp()+interval '10 minutes',effect_nonce=%s,effect_state='admitted'
                WHERE project='ra1Project' AND id=%s''', (assignment, token_digest(lease,'l'), effect, run_id))
            collector = {'mode': 'imported', 'inputDigest': registered['inputDigest'], 'fixtureId': fixture_id,
                         'jobDigest': digest(job), 'rawRecordSha256': sha(raw)}
            ref = s.blobs.put(canonical(collector))
            s.conn.execute('INSERT INTO rt_executions VALUES(%s,%s,%s,1,%s,%s,%s,%s,%s,true)',
                ('ra1Project', run_id, assignment, effect, Jsonb(ref), digest(collector),
                 Jsonb({'noExecutionRequired': True, 'mode': 'imported'}), 'collectorA'))
        safe_ids = sorted(a['id'] for a in job['artifacts'])
        manifest = [{'artifactId': aid, 'revision': revision, 'sha256': sha(data), 'bytes': len(data),
            'classification': 'safe' if aid in safe_ids else 'restricted', 'lineageIds': [] if aid in safe_ids else safe_ids}
            for aid, (data, _, revision) in sorted(sources.items())]
        proof = {'version': 'ra1-closed-authored-derivation-1.0.0', 'project': 'ra1Project', 'snapshot': snapshot_id,
            'target': target, 'sourceManifest': manifest, 'rawRecordSha256': sha(raw), 'jobDigest': digest(job),
            'responseContractDigest': digest(response_contract(job)), 'fieldOrigins': deepcopy(base.proof['fieldOrigins']),
            'derivationProfile': 'ra1-fixed-authored-outcome-1'}
        catalog = {'port': port, 'portDescriptor': base.ports[port], 'job': job, 'jobDigest': digest(job),
            'rawRecordSha256': sha(raw), 'expectedBundleDigest': registered['inputDigest'], 'assessor': 'assessorA',
            'reservation': [10, 20], 'derivationDigest': digest(proof)}
        gateway_id = 'releaseGateway' + str(self.serial)
        enrolled = Management(s).dispatch_authority(base.tokens['admin'], self.request('gateway_enroll',
            {'gateway_id': gateway_id, 'projects': ['ra1Project']}))
        require(enrolled['ok']); credential = enrolled['result']['credential']; self.forbidden.append(credential.encode())
        with s.unit(write=True):
            s.conn.execute('INSERT INTO ra1_fixture_catalog VALUES(%s,%s,%s,%s)', ('ra1Project', fixture_id, Jsonb(catalog), digest(catalog)))
            s.conn.execute('INSERT INTO ra1_derivation_registry VALUES(%s,%s,%s,%s)', ('ra1Project', fixture_id, Jsonb(proof), digest(proof)))
            s.conn.execute('INSERT INTO ra1_budget_accounts(project,run_id,policy_version,input_capacity,output_capacity) VALUES(%s,%s,2,30,40)',
                ('ra1Project', run_id))
        service = cls(s); receiver = service.new_receiver()
        body = {'project': 'ra1Project', 'run_id': run_id, 'attempt_id': 'attempt' + run_id, 'fixture_id': fixture_id, 'key': 'admit' + run_id}
        admitted = service.dispatch_authority(credential, self.request('reasoning_admit', body), receiver=receiver)
        require(admitted['ok'])
        claim = {'project': 'ra1Project', 'run_id': run_id, 'attempt_id': body['attempt_id'],
                 'expected_attempt_version': 1, 'key': 'claim' + run_id}
        return SimpleNamespace(s=s, service=service, receiver=receiver, credential=credential, body=body,
            claim=claim, admitted=admitted, run=run_id, gateway_id=gateway_id,lease=lease)

    def setup_base(self):
        original=Application._management;self.services={};self.calls=0
        def enroll(facade,op,token,p):
            result=original(facade,op,token,p)
            if op=='service_enroll':self.services[p['kind']]=result['credential']
            return result
        with patch.object(Application,'_management',enroll):base=ResponseCases.setup_base(self)
        self.assessor=self.services['assessor'];self.worker=self.services['worker']
        self.writer=PublicationStore(base.s.schema,base.s.root);self.handles.append(self.writer)
        return base

    def prepared(self,port='openai'):
        c=self.ready(port);obs=self.response(c);c.recordBody=self.record_body(c,obs);c.recordReply=self.record(c,c.recordBody)
        require(c.recordReply['result']['state']=='candidate_ready')
        c.raw=self.request('reasoning_candidate_read',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        endpoint=self.endpoint(c);require(self.deliver(c,endpoint)['delivered'] and endpoint.finished(self.assessor))
        c.acceptBody=strict_json(endpoint.received(self.assessor))['result']
        c.app=PublicationApplication(c.s.schema,c.s.root);self.handles.append(c.app)
        c.workerRaw=self.request('reasoning_worker_receipt',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        return c

    def accepted(self,port='openai'):
        c=self.prepared(port);require(self.accept(c)['accepted']);return c

    def receipt(self,c,*,credential=None,service=None,raw=None):
        return (service or c.service).dispatch_authority(credential or self.worker,raw or c.workerRaw)

    def submit_body(self,c):
        run=c.s.run('ra1Project',c.run)
        receipt=self.receipt(c);require(receipt['ok'])
        return {'version':VERSION,'project':'ra1Project','run_id':c.run,'assignment':run['assignment'],
            'fence':run['fence'],'lease_token':c.lease,'assessment_digest':receipt['result']['assessment_digest']}

    def submit(self,c,body=None,*,app=None,credential=None):
        self.submit_calls+=1;require(self.submit_calls<=96,'E_BUDGET')
        return (app or c.app).dispatch('worker_submit',self.worker if credential is None else credential,c.submitBody if body is None else body)

    def publishing(self,port='openai'):
        c=self.accepted(port);c.submitBody=self.submit_body(c);return c

    def published(self,port='openai'):
        c=self.publishing(port);c.submitResult=self.submit(c);return c

    def counts(self,c):
        run=c.s.run('ra1Project',c.run)
        return [self.nonce(c),run['state'],run['version'],run['sequence'],self.balances(c),
            *[c.s.conn.execute('SELECT count(*) AS n FROM '+t+' WHERE run_id=%s',(c.run,)).fetchone()['n'] for t in
              ('rt_assessments','ra1_acceptances','rt_reports','ra1_publications','ra1_publication_provenance')]]

    def run(self):
        base=self.setup_base();self.submit_calls=0
        self.denial(lambda:WorkerReceiptStore(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.denial(lambda:ReceiptApplication(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.mark('P01_profile',profile=PROFILE,priorFactoriesRejected=True)
        import runtime_candidate.application as frozen
        positives=[]
        for port in ('local_host','openai','anthropic'):
            c=self.publishing(port);before=self.counts(c)
            record=c.s.conn.execute('SELECT digest FROM ra1_response_records WHERE run_id=%s',(c.run,)).fetchone()['digest']
            with patch.object(frozen,'prepare',wraps=frozen.prepare) as prepare:c.submitResult=self.submit(c);require(prepare.call_count==1)
            after=self.counts(c);require(self.one_witness(c,before[0]) and after[1]=='completed' and after[2:4]==[before[2]+1,before[3]+1]
                and after[4]==before[4] and after[5:]==[1,1,1,1,1])
            require(c.s.conn.execute('SELECT state FROM ra1_attempts WHERE run_id=%s',(c.run,)).fetchone()['state']=='published'
                and c.s.conn.execute('SELECT digest FROM ra1_response_records WHERE run_id=%s',(c.run,)).fetchone()['digest']==record)
            view=self.view(c);require(view['state']=='published' and view['assessmentAccepted'] and not view['candidateAvailable'] and not view['reportAvailable'])
            positives.append(c);self.mark('P02_publish_'+port,actualGuardedPublicSubmit=True,onePrepareReportEventWitnessAndAnchoredLink=True)

        c=positives[0];before=self.audit(c);fresh=PublicationApplication(c.s.schema,c.s.root);self.handles.append(fresh)
        with ExitStack() as stack:
            stack.enter_context(patch.object(frozen,'prepare',side_effect=AssertionError('No receipt core')))
            stack.enter_context(patch('runtime_ra1.response.project',side_effect=AssertionError('No receipt projection')))
            stack.enter_context(patch.object(fresh.blobs,'put',side_effect=AssertionError('No receipt write')))
            require(self.submit(c,app=fresh)==c.submitResult and self.submit(c,app=fresh)==c.submitResult)
            require(self.accept(c,app=fresh)['accepted'] and self.receipt(c,service=fresh.authority)['ok'])
            require(self.record(c,c.recordBody,service=fresh.authority)==c.recordReply)
        require(self.audit(c)==before)
        changed=dict(c.submitBody,assessment_digest='0'*64);self.denial(lambda:self.submit(c,changed),{'E_CONFLICT'})
        self.mark('P03_exact_readonly_receipts',sameProcessFreshConnection=True,acceptedGatewayAndWorkerHistoryUsable=True)

        c=self.publishing();before=self.audit(c)
        other=Application._management(base.facade,'service_enroll',base.tokens['admin'],{'service':'otherWorker','kind':'worker','projects':['ra1Project']})['credential'];self.forbidden.append(other.encode());before=self.audit(c)
        for credential,code in ((base.tokens['admin'],'E_AUTH'),(self.assessor,'E_AUTH'),(c.credential,'E_AUTH'),(other,'E_DENIED')):
            self.denial(lambda t=credential:self.submit(c,credential=t),{code})
        for changed,code in ((dict(c.submitBody,lease_token='l.invalid'),'E_AUTH'),(dict(c.submitBody,fence=2),'E_DENIED'),
            (dict(c.submitBody,fence=True),'E_INPUT'),(dict(c.submitBody,assessment_digest='0'*64),'E_CONFLICT')):
            self.denial(lambda b=changed:self.submit(c,b),{code})
        require(self.audit(c)==before);self.mark('P04_audiences_and_held_lease',noCallerAcceptedLabel=True,strictFenceType=True)

        for cause,code in (('cancel','E_STALE'),('lease','E_STALE'),('attempt','E_STALE'),('gateway','E_DENIED'),('pending','E_UNRESOLVED'),('incident','E_UNRESOLVED')):
            c=self.publishing()
            if cause=='cancel':self.write(lambda conn:conn.execute('UPDATE rt_runs SET cancel_requested=true WHERE id=%s',(c.run,)))
            elif cause=='lease':self.write(lambda conn:conn.execute("UPDATE rt_runs SET lease_expires=clock_timestamp()-interval '1 second' WHERE id=%s",(c.run,)))
            elif cause=='attempt':self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(c.run,)))
            elif cause=='gateway':self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
            elif cause=='pending':self.observation(c,None)
            else:obs=self.observation(c,[4,3]);require(not self.account(c,self.body(c,obs))['ok'])
            before=self.audit(c)
            if cause in ('cancel','lease','attempt'):
                with patch.object(c.app.authority,'collector_proof',side_effect=AssertionError('Expired work must pre-gate IO')):
                    self.denial(lambda:self.submit(c),{code})
            else:self.denial(lambda:self.submit(c),{code})
            require(self.audit(c)==before)
        self.mark('P05_new_publication_fences',cancellationExpiryGatewayPendingIncidentDenied=True)

        c=self.publishing();replacement=c.s.issue_token('l');self.forbidden.append(replacement.encode())
        self.write(lambda conn:conn.execute('UPDATE rt_runs SET lease_hash=%s WHERE id=%s',(token_digest(replacement,'l'),c.run)))
        before=self.audit(c);self.denial(lambda:self.submit(c,dict(c.submitBody,lease_token=replacement)),{'E_INTEGRITY'});require(self.audit(c)==before)
        self.mark('P06_original_lease_anchor',coherentCurrentReplacementBeforeFirstPublishDenied=True)

        c=self.publishing()
        with c.s.unit(self.worker,kind='worker',project='ra1Project',write=True):
            run=c.s.run('ra1Project',c.run);Application._publish(c.app,{k:v for k,v in c.submitBody.items() if k!='version'},run,c.s.snapshot('ra1Project',run['snapshot']))
        before=self.audit(c);self.denial(lambda:self.submit(c),{'E_INTEGRITY'});require(self.audit(c)==before)
        self.mark('P07_no_orphan_report_adoption',unanchoredBasePublicationExplicitlySeeded=True)

        c=self.published();obs=self.observation(c,None);before=self.audit(c)
        require(self.submit(c)==c.submitResult and self.audit(c)==before)
        require(self.account(c,self.body(c,obs))['ok']);obs=self.observation(c,[4,3]);require(not self.account(c,self.body(c,obs))['ok'])
        before=self.audit(c);require(self.submit(c)==c.submitResult and self.accept(c)['accepted'] and self.audit(c)==before)
        require(not self.receipt(c)['ok'])
        self.mark('P08_completed_history_after_late_observation',pendingAndIncidentDoNotRetractCommittedAck=True,noNewPublication=True)

        c=self.published();self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(c.run,)))
        self.write(lambda conn:conn.execute("UPDATE rt_runs SET run_deadline=clock_timestamp()-interval '1 second',cancel_requested=true WHERE id=%s",(c.run,)))
        before=self.audit(c);require(self.submit(c)==c.submitResult and self.audit(c)==before)
        self.mark('P09_completed_history_after_elapsed_work',completedNullLeaseExpiryExpected=True)

        c=self.published();policy=base.s.conn.execute("SELECT payload FROM ra1_policies WHERE project='ra1Project' AND version=2").fetchone()['payload']
        narrowed=deepcopy(policy);narrowed['source_ids']=narrowed['source_ids'][1:]
        self.write(lambda conn:conn.execute("UPDATE ra1_policies SET payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(narrowed),digest(narrowed))))
        before=self.audit(c);self.denial(lambda:self.submit(c),{'E_DENIED'});require(self.audit(c)==before)
        self.write(lambda conn:conn.execute("UPDATE ra1_policies SET payload=%s,digest=%s WHERE project='ra1Project' AND version=2",(Jsonb(policy),digest(policy))))
        self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
        before=self.audit(c);self.denial(lambda:self.submit(c),{'E_DENIED'});require(self.audit(c)==before)
        self.mark('P10_completed_current_consent_and_gateway',storedReportDoesNotOverrideCurrentReadAuthority=True)

        for cause in ('event','link','report'):
            c=self.published()
            if cause=='event':self.write(lambda conn:conn.execute("UPDATE rt_events SET data=data||%s WHERE run_id=%s AND event='report_ready'",(Jsonb({'humanDecision':'approved'}),c.run)))
            elif cause=='link':self.write(lambda conn:conn.execute('UPDATE ra1_publications SET digest=%s WHERE run_id=%s',('0'*64,c.run)))
            else:self.write(lambda conn:conn.execute("UPDATE rt_reports SET projection='{}'::jsonb WHERE run_id=%s",(c.run,)))
            before=self.audit(c);self.denial(lambda:self.submit(c),{'E_INTEGRITY'});require(self.audit(c)==before)
        self.mark('P11_original_report_event_issuance',mutatedEventLinkProjectionDenied=True)

        c=self.publishing();before=self.counts(c);barrier=Barrier(2);otherapp=PublicationApplication(c.s.schema,c.s.root);self.handles.append(otherapp)
        c.app.observer=otherapp.observer=lambda stage:barrier.wait(25) if stage=='submit_read_plan' else None
        with patch.object(frozen,'prepare',wraps=frozen.prepare) as prepare:
            with ThreadPoolExecutor(max_workers=2) as pool:results=[f.result(55) for f in (pool.submit(self.submit,c),pool.submit(self.submit,c,app=otherapp))]
            require(prepare.call_count==1)
        c.app.observer=otherapp.observer=None;require(results[0]==results[1] and self.one_witness(c,before[0]) and self.counts(c)[5:]==[1,1,1,1,1])
        self.mark('P12_distinct_connection_read_plan_race',onePrepareOneReportEventLinkWitness=True)

        c=self.publishing();before=self.counts(c)
        def fail(stage):
            if stage=='publication_rows_written':raise OSError('synthetic prelink failure')
        c.app.observer=fail;self.denial(lambda:self.submit(c),{'E_DEPENDENCY'});c.app.observer=None
        require(self.counts(c)==before);require(self.submit(c)['state']=='completed')
        self.mark('P13_prelink_rollback',stagedOrphanBlobsMayRemain=True,explicitRetryOnlyAfterProvenRollback=True)

        c=self.publishing();pristine=deepcopy(c.submitBody)
        def mutate(stage):
            if stage=='publication_rows_written':c.submitBody['assessment_digest']='0'*64;c.submitBody['lease_token']='l.changed'
        c.app.observer=mutate;result=self.submit(c);c.app.observer=None;before=self.audit(c)
        require(self.submit(c,pristine)==result and self.audit(c)==before)
        self.denial(lambda:self.submit(c),{'E_AUTH'})
        self.mark('P14_private_scalar_input_freeze',callerMutationCannotPoisonAnchoredOriginalReceipt=True)

        c=self.publishing()
        def lost(stage):
            if stage=='publication_committed':raise OSError('synthetic response loss after SQL commit')
        c.app.observer=lost;self.denial(lambda:self.submit(c),{'E_INPUT'});c.app.observer=None
        fresh=PublicationApplication(c.s.schema,c.s.root);self.handles.append(fresh);before=self.audit(c)
        with patch.object(frozen,'prepare',side_effect=AssertionError('No loss replay core')):require(self.submit(c,app=fresh)['state']=='completed')
        require(self.audit(c)==before);self.mark('P15_postcommit_reply_loss',sameProcessFreshConnectionOnly=True,noSecondReportOrWitness=True)

        c=self.publishing();self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()+interval '2 seconds' WHERE run_id=%s",(c.run,)));before=self.counts(c)
        def elapsed(stage):
            if stage=='publication_rows_written':c.app.conn.execute('SELECT pg_sleep(2.1)')
        c.app.observer=elapsed;self.denial(lambda:self.submit(c),{'E_STALE'});c.app.observer=None;require(self.counts(c)==before)
        self.mark('P16_final_new_work_clock',expiryAfterCoreBeforeWitnessRollsBackSQL=True,stagedOrphanBlobsMayRemain=True)

        c=self.published();aid=next(v['artifactId'] for v in self.offer(c)['sourceManifest'] if v['classification']=='safe')
        for op,params in (('source_read',{'project':'ra1Project','run_id':c.run,'artifact_id':aid}),('report_read',{'project':'ra1Project','run_id':c.run})):
            self.denial(lambda o=op,b=params:c.app.dispatch(o,base.tokens['viewer'],dict(version=VERSION,**b)),{'E_VERSION'})
        self.denial(lambda:c.app._publish({}),{'E_UNRESOLVED'})
        self.mark('P18_content_profile_still_closed',ordinaryContentNotGrantedByPublication=True)

        c=self.publishing();self.write(lambda conn:conn.execute("UPDATE ra1_attempts SET deadline=deadline+interval '1 hour' WHERE run_id=%s",(c.run,)))
        before=self.audit(c);self.denial(lambda:self.submit(c),{'E_INTEGRITY'});require(self.audit(c)==before)
        self.mark('P19_immutable_original_deadline',mutableDeadlineCannotExtendOfferCeiling=True)

        c=self.published();token=c.s.issue_token('s');self.forbidden.append(token.encode())
        self.write(lambda conn:conn.execute("INSERT INTO rt_credentials VALUES(%s,'workerA',1,clock_timestamp()+interval '2 seconds')",(token_digest(token,'s'),)))
        reached=[]
        def expire(stage):
            if stage=='before_read_time_check':reached.append(True);c.app.conn.execute('SELECT pg_sleep(2.1)')
        c.app.authority.observer=expire;before=self.audit(c);self.denial(lambda:self.submit(c,credential=token),{'E_STALE'});c.app.authority.observer=None
        require(reached==[True] and self.audit(c)==before);self.mark('P20_final_current_read_clock',actualCallerTokenExpiryDespiteOtherLiveToken=True)

        # Controlled schema prerequisites are restored, never a witness-uncertainty repair.
        c=self.published()
        for trigger,table in (('ra1_anchor_assignment','ra1_attempts'),('ra1_anchor_publication','ra1_publications'),('ra1_anchor_report','rt_reports')):
            with self.writer.identity.tx():self.writer.conn.execute('ALTER TABLE '+table+' DISABLE TRIGGER '+trigger)
            self.denial(lambda:self.submit(c),{'E_INTEGRITY'})
            with self.writer.identity.tx():self.writer.conn.execute('ALTER TABLE '+table+' ENABLE TRIGGER '+trigger)
        with self.writer.identity.tx():self.writer.conn.execute('ALTER TABLE ra1_report_provenance DROP CONSTRAINT ra1_report_provenance_pkey')
        self.denial(lambda:self.submit(c),{'E_INTEGRITY'})
        with self.writer.identity.tx():self.writer.conn.execute('ALTER TABLE ra1_report_provenance ADD PRIMARY KEY(project,run_id)')
        original=self.writer.conn.execute("SELECT pg_get_triggerdef(t.oid) AS definition FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE t.tgname='ra1_anchor_assignment' AND n.nspname=current_schema()").fetchone()['definition']
        with self.writer.identity.tx():
            self.writer.conn.execute('DROP TRIGGER ra1_anchor_assignment ON ra1_attempts')
            self.writer.conn.execute('CREATE TRIGGER ra1_anchor_assignment AFTER INSERT ON ra1_attempts FOR EACH ROW WHEN(false) EXECUTE FUNCTION ra1_anchor_assignment()')
        self.denial(lambda:self.submit(c),{'E_INTEGRITY'})
        with self.writer.identity.tx():
            self.writer.conn.execute('DROP TRIGGER ra1_anchor_assignment ON ra1_attempts');self.writer.conn.execute(original)
        self.mark('P21_current_schema_issuance_prerequisites',disabledInsertTriggersAndMissingPrimaryKeyFailClosed=True,controlledFixtureDDLRestored=True)

        for cause in ('refs','projection'):
            c=self.publishing();before=self.counts(c)
            other=positives[0].s.conn.execute('SELECT * FROM rt_reports WHERE run_id=%s',(positives[0].run,)).fetchone()
            def swapped(stage):
                if stage=='publication_rows_written':
                    if cause=='refs':c.app.conn.execute('UPDATE rt_reports SET private_ref=%s,view_ref=%s WHERE run_id=%s',(Jsonb(other['private_ref']),Jsonb(other['view_ref']),c.run))
                    else:c.app.conn.execute("UPDATE rt_reports SET projection='{}'::jsonb WHERE run_id=%s",(c.run,))
            c.app.observer=swapped;self.denial(lambda:self.submit(c),{'E_INTEGRITY'});c.app.observer=None
            require(self.counts(c)==before)
        self.mark('P22_frozen_report_insert_anchor',validOtherReportRefsAndChangedProjectionBeforeRALinkRollback=True)

        for accepted in (False,True):
            c=self.publishing() if accepted else self.prepared()
            if not accepted:
                run=c.s.run('ra1Project',c.run);c.submitBody=dict(version=VERSION,project='ra1Project',run_id=c.run,assignment=run['assignment'],fence=run['fence'],lease_token=c.lease,assessment_digest=c.acceptBody['assessment_digest'])
            self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
            before=self.audit(c);self.denial(lambda:self.submit(c),{'E_DENIED'});require(self.audit(c)==before)
        self.mark('P23_current_authority_before_phase',acceptedUnacceptedRevokedGatewaySameNoEffectDenial=True)

        # Last: preserve shared namespace witness uncertainty; never repair or run new work after it.
        c=self.publishing();before=self.counts(c);save=c.app.store._save_witness
        def uncertain(value):save(value);raise OSError('synthetic precommit failure after external witness')
        with patch.object(c.app.store,'_save_witness',uncertain):self.denial(lambda:self.submit(c),{'E_DEPENDENCY'})
        require(self.counts(c)==before);self.denial(lambda:self.submit(c),{'E_UNRESOLVED'})
        self.mark('P17_publication_witness_uncertainty',SQLRollbackForInjectedFaultOnly=True,noRepairResendOrSecondPublication=True)
        return dict(scope='S8-B publication_only; content profile and full I-A OPEN',guardedWorkerSubmitRequests=self.submit_calls,
            guardedAssessmentRequests=self.calls,ordinaryWorkerDispatches=0,qaModelInvocations=0,fullRA1CasesNotRun=27,
            seededAssignmentAndCollectorFacts=True,seededOriginalHeldLease=True,actualProcessRestartTested=False,
            partialFrameAccountingSupported=False,completedRunStateSeeded=False)
