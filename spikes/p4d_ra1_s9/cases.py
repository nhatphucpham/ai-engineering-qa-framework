"""Actual user endpoint copies, provenance consumption and current release ordering."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier,get_ident,Lock
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import patch
import pickle
from runtime_candidate.application import Application
from runtime_candidate.common import VERSION as PUBLIC_VERSION,canonical,digest,require,sha,strict_json
from runtime_candidate.storage import Jsonb,token_digest
from runtime_ra1.publication import PublicationAuthority,PublicationApplication
from runtime_ra1.publication_storage import PublicationStore
from runtime_ra1.read_storage import ReadStore,PROFILE
from runtime_ra1.read_delivery import ReadApplication,_Delivery,VERSION
from spikes.p4d_ra1_s8b.cases import Cases as Previous
from spikes.p4d_ra1_s5b.cases import Cases as ResponseCases
from .client import consume,validate


class Cases(Previous):
    def new(self,cls=ReadStore,observer=None):return super().new(cls,observer)
    def context(self,port='openai',cls=PublicationAuthority):return super().context(port,cls)

    def setup_base(self):
        original=Application._management;self.services={};self.calls=0
        def enroll(facade,op,token,p):
            result=original(facade,op,token,p)
            if op=='service_enroll':self.services[p['kind']]=result['credential']
            return result
        with patch.object(Application,'_management',enroll):base=ResponseCases.setup_base(self)
        self.assessor=self.services['assessor'];self.worker=self.services['worker']
        self.writer=ReadStore(base.s.schema,base.s.root);self.handles.append(self.writer)
        return base

    def prepared(self,port='openai'):
        c=self.ready(port);obs=self.response(c);c.recordBody=self.record_body(c,obs);c.recordReply=self.record(c,c.recordBody)
        require(c.recordReply['result']['state']=='candidate_ready')
        c.raw=self.request('reasoning_candidate_read',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        endpoint=self.endpoint(c);require(self.deliver(c,endpoint)['delivered'] and endpoint.finished(self.assessor))
        c.acceptBody=strict_json(endpoint.received(self.assessor))['result']
        c.app=ReadApplication(c.s.schema,c.s.root);self.handles.append(c.app)
        c.workerRaw=self.request('reasoning_worker_receipt',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']})
        return c

    def rawread(self,c,op='report_export',**params):
        scope={'project':'ra1Project','run_id':c.run}
        if op=='source_read':scope['artifact_id']=next(v['artifactId'] for v in self.offer(c)['sourceManifest'] if v['classification']=='safe')
        scope.update(params);return canonical({'version':VERSION,'operation':op,'params':scope})

    def drive(self,c,raw,receiver,token=None):
        with self.read_lock:self.read_calls+=1;require(self.read_calls<=96,'E_BUDGET')
        return c.app.read_driver(self.base.tokens['viewer'] if token is None else token,raw,receiver=receiver)

    def delivery(self,c,op='report_export',token=None,**params):
        token=self.base.tokens['viewer'] if token is None else token;raw=self.rawread(c,op,**params)
        endpoint=c.app.new_read_receiver(token,raw);result=self.drive(c,raw,endpoint,token)
        require(result['delivered'] and result['bytes']==len(endpoint.received(token)))
        return consume(endpoint,token,strict_json(raw)),endpoint,result

    def invalid_client(self,fn):
        try:fn()
        except (ValueError,KeyError,TypeError):return
        raise AssertionError('Consumer must reject invalid/incomplete evidence')

    def make_user(self):
        self.user_count+=1;user='readUser'+str(self.user_count);password='SyntheticReadPassword-123!'
        Application._identity(self.base.facade,'account_create',self.base.tokens['admin'],{'user':user,'password':password})
        Application._identity(self.base.facade,'account_set_role',self.base.tokens['admin'],{'project':'ra1Project','user':user,'role':'Viewer'})
        result=Application._identity(self.base.facade,'session_login',None,{'user':user,'password':password})
        self.forbidden.extend([result['access'].encode(),result['refresh'].encode(),password.encode()])
        changed='SyntheticReadChanged-456!';self.forbidden.append(changed.encode())
        Application._identity(self.base.facade,'session_change_password',result['access'],{'old':password,'new':changed})
        result=Application._identity(self.base.facade,'session_login',None,{'user':user,'password':changed})
        self.forbidden.extend([result['access'].encode(),result['refresh'].encode()]);return user,result['access']

    def run(self):
        base=self.setup_base();self.submit_calls=0;self.read_calls=0;self.read_lock=Lock();self.user_count=0
        self.denial(lambda:PublicationStore(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.denial(lambda:PublicationApplication(base.s.schema,base.s.root),{'E_UNRESOLVED'})
        self.mark('D01_profile',profile=PROFILE,oldFactoriesRejected=True)
        positives=[]
        for port in ('local_host','openai','anthropic'):
            c=self.published(port);report=c.s.conn.execute('SELECT * FROM rt_reports WHERE run_id=%s',(c.run,)).fetchone()
            original=strict_json(c.s.blobs.get(report['view_ref']));before=self.audit(c);total_serial=0;copies=[]
            writer=_Delivery._write
            def actual(endpoint,chunk):
                require(c.app.store._unit_owner==get_ident());copies.append(len(chunk));return writer(endpoint,chunk)
            for op in ('report_read','source_read','report_export'):
                start=c.s.conn.execute('SELECT serial FROM control').fetchone()['serial'];old=len(copies)
                with patch.object(_Delivery,'_write',actual):envelope,endpoint,result=self.delivery(c,op)
                delta=c.s.conn.execute('SELECT serial FROM control').fetchone()['serial']-start
                require(delta==len(copies)-old+4);total_serial+=delta
                require(envelope['result']['provenance']['fixtureId']==c.body['fixture_id'])
                if op!='source_read':
                    view=deepcopy(envelope['result']['view']);view.pop('provenance');view['viewVersion']=original['viewVersion']
                    for i,source in enumerate(view['sources']):source.pop('observationOrigin');source['provenanceKind']=original['sources'][i]['provenanceKind']
                    require(view==original)
            require(copies and max(copies)<=4096 and self.audit(c)==before and c.s.blobs.get(report['view_ref'])==canonical(original))
            diagnostic=c.app.authority.dispatch_authority(base.tokens['viewer'],self.request('reasoning_read',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']}))
            require(diagnostic['ok'] and diagnostic['result']['reportAvailable'])
            positives.append(c);self.mark('D02_delivery_'+port,actualUserBytesAndEOF=True,threeOperations=True,maxCopy=max(copies),identitySerialIncrements=total_serial,zeroBusinessBlobBudgetWitnessChanges=True)

        c=self.prepared();before=self.audit(c);self.delivery(c,'source_read')
        self.denial(lambda:c.app.new_read_receiver(base.tokens['viewer'],self.rawread(c,'report_read')),{'E_DENIED'})
        require(self.audit(c)==before);self.mark('D03_source_before_publication',registeredSafeSourceHasIndependentResourceAuthorization=True)

        c=positives[0];raw=self.rawread(c);before=self.audit(c)
        result=c.app.dispatch_read(base.tokens['viewer'],raw)
        require(result=={'version':VERSION,'operation':'report_export','ok':False,'error':{'code':'E_DENIED'}} and self.audit(c)==before)
        self.mark('D04_no_unguarded_complete_dispatch',onlyFixedRecipientReceivesActualBytes=True,identityReadBookkeepingRetained=True)

        for token in (None,c.credential,self.worker,self.assessor):
            self.denial(lambda t=token:c.app.new_read_receiver(t,raw),{'E_AUTH'})
        for params in ({'run_id':'missingRun'},{'project':'otherProject'}):
            self.denial(lambda p=params:c.app.new_read_receiver(base.tokens['viewer'],self.rawread(c,**p)),{'E_DENIED'})
        self.denial(lambda:c.app.new_read_receiver(base.tokens['foreign'],raw),{'E_DENIED'})
        self.mark('D05_user_and_project_audiences',servicesCannotReadPublicContent=True)

        for aid in ('vf1-execution-record','vf1-coverage-policy'):
            for role in ('admin','owner','runner','viewer'):
                self.denial(lambda a=aid,t=base.tokens[role]:c.app.new_read_receiver(t,self.rawread(c,'source_read',artifact_id=a)),{'E_DENIED'})
        self.mark('D06_restricted_aliases_all_roles',noRawRecordJobOrResponseAttachment=True)

        aid=next(v['artifactId'] for v in self.offer(c)['sourceManifest'] if v['classification']=='safe')
        for op,params in (('source_read',{'project':'ra1Project','run_id':c.run,'artifact_id':aid}),('report_read',{'project':'ra1Project','run_id':c.run}),('report_export',{'project':'ra1Project','run_id':c.run})):
            self.denial(lambda o=op,p=params:c.app.dispatch(o,base.tokens['viewer'],dict(version=PUBLIC_VERSION,**p)),{'E_VERSION'})
        self.denial(lambda:c.app.dispatch('source_read',base.tokens['viewer'],dict(version=PUBLIC_VERSION,project='ra1Project',run_id=c.run,artifact_id='missingSource')),{'E_DENIED'})
        self.denial(lambda:c.app.dispatch('report_read',base.tokens['viewer'],dict(version=PUBLIC_VERSION,project='ra1Project',run_id='missingRun')),{'E_DENIED'})
        self.mark('D07_legacy_downgrade_after_authorization',missingResourceStillGenericDenied=True)

        envelope,endpoint,_=self.delivery(c);original=deepcopy(envelope)
        for mode in ('viewVersion','missing','innerOuter','manifest','sourceLabel'):
            changed=deepcopy(original)
            if mode=='viewVersion':changed['result']['view']['viewVersion']='1.0.0'
            elif mode=='missing':del changed['result']['view']['provenance']
            elif mode=='innerOuter':changed['result']['provenance']['fixtureId']='otherFixture'
            elif mode=='manifest':changed['result']['manifest']['entries'][0]['sha256']='0'*64
            else:changed['result']['view']['sources'][0]['provenanceKind']='execution'
            self.invalid_client(lambda x=changed:validate(x))
        changed=deepcopy(original);changed['result']['manifest']['runId']='otherRun';changed['result']['manifestSha256']=digest(changed['result']['manifest'])
        self.invalid_client(lambda:validate(changed))
        read,_,_=self.delivery(c,'report_read');read['result']['reportId']='otherReport';self.invalid_client(lambda:validate(read))
        self.invalid_client(lambda:validate(original,{'operation':'report_export','params':{'project':'otherProject','run_id':c.run}}))
        self.mark('D08_detached_consumer_integrity',independentParserRejectsMissingDowngradeDisagreementAndDescriptorTampering=True)

        raw=self.rawread(c);endpoint=c.app.new_read_receiver(base.tokens['viewer'],raw);forged=deepcopy(original);forged['result']['provenance']['executionObserved']=True
        def unsafe():
            with c.app.read_release_unit(base.tokens['viewer'],raw,forged):raise AssertionError('Forged buffered envelope released')
        self.denial(unsafe,{'E_STALE'});require(endpoint.received(base.tokens['viewer'])==b'' and not endpoint._headers_sent)
        self.mark('D09_entire_buffer_compare',forgedProvenanceCannotUseOldBaseReleaseGuard=True)

        c=self.published();raw=self.rawread(c);token=base.tokens['viewer'];endpoint=c.app.new_read_receiver(token,raw)
        config=c.s.conn.execute("SELECT payload FROM rt_configs WHERE project='ra1Project' AND version=2").fetchone()['payload'];narrowed=deepcopy(config);narrowed['sourceIds']=[];after=[]
        def revoke_source(stage):
            if stage=='read_chunk_finished:0':
                self.write(lambda conn:conn.execute("UPDATE rt_configs SET payload=%s WHERE project='ra1Project' AND version=2",(Jsonb(narrowed),)));after.append(self.audit(c))
        c.app.observer=revoke_source;result=self.drive(c,raw,endpoint);c.app.observer=None
        require(not result['delivered'] and result['bytes']>0 and after and not endpoint.finished(token) and self.audit(c)==after[0])
        self.invalid_client(lambda:consume(endpoint,token));self.denial(lambda:c.app.new_read_receiver(token,raw),{'E_DENIED'})
        self.write(lambda conn:conn.execute("UPDATE rt_configs SET payload=%s WHERE project='ra1Project' AND version=2",(Jsonb(config),)))
        require(not self.drive(c,raw,endpoint)['delivered']);self.delivery(c)
        self.mark('D10_source_revoke_after_prefix',currentUnitBeforeEveryCopy=True,noSecondJSONAndNoPrefixResume=True,controlledConsentStimulusRestored=True)

        c=self.published();user,token=self.make_user();raw=self.rawread(c);endpoint=c.app.new_read_receiver(token,raw)
        def revoke_user(stage):
            if stage=='read_chunk_finished:0':Application._identity(base.facade,'account_set_enabled',base.tokens['admin'],{'user':user,'enabled':False})
        c.app.observer=revoke_user;result=self.drive(c,raw,endpoint,token);c.app.observer=None
        require(not result['delivered'] and result['bytes']>0 and not endpoint.finished(token));self.invalid_client(lambda:consume(endpoint,token))
        self.mark('D11_user_revoke_after_prefix',actualSeparateAdminManagementConnection=True,revocationNotRestored=True)

        for kind,key in (('access','D12_final_copy_access_expiry'),('family','D13_final_copy_family_expiry')):
            c=self.published();user,token=self.make_user();raw=self.rawread(c)
            principal=c.app.identity.principal(token)
            if kind=='access':self.write(lambda conn:conn.execute("UPDATE access_tokens SET expires=clock_timestamp()+interval '10 seconds' WHERE digest=%s",(token_digest(token,'a'),)))
            else:self.write(lambda conn:conn.execute("UPDATE families SET expires=clock_timestamp()+interval '10 seconds' WHERE id=%s",(principal['family'],)))
            endpoint=c.app.new_read_receiver(token,raw);original_write=_Delivery._write;last=[]
            def slow(endpoint,chunk):
                original_write(endpoint,chunk)
                if chunk.endswith(b'\n'):
                    last.append(True)
                    if kind=='access':c.app.conn.execute("SELECT pg_sleep(GREATEST(EXTRACT(EPOCH FROM expires-clock_timestamp()),0)::double precision+0.1) FROM access_tokens WHERE digest=%s",(token_digest(token,'a'),))
                    else:c.app.conn.execute("SELECT pg_sleep(GREATEST(EXTRACT(EPOCH FROM expires-clock_timestamp()),0)::double precision+0.1) FROM families WHERE id=%s",(principal['family'],))
            with patch.object(_Delivery,'_write',slow):result=self.drive(c,raw,endpoint,token)
            require(last==[True] and not result['delivered'] and endpoint.received(token).endswith(b'\n') and not endpoint.finished(token))
            self.invalid_client(lambda:consume(endpoint,token));self.mark(key,allBytesMayHaveCopiedButNoSuccessfulEOF=True,noSecondErrorFrame=True)

        c=self.published();token=base.tokens['viewer'];raw=self.rawread(c);endpoint=c.app.new_read_receiver(token,raw);frame=c.app._buffer(token,strict_json(raw));size=len(canonical(frame))+1
        def revoke_eof(stage):
            if stage.startswith('read_chunk_finished:') and len(endpoint.received(token))==size:self.write(lambda conn:conn.execute("UPDATE rt_configs SET payload=%s WHERE project='ra1Project' AND version=2",(Jsonb(narrowed),)))
        c.app.observer=revoke_eof;result=self.drive(c,raw,endpoint);c.app.observer=None
        require(not result['delivered'] and result['bytes']==size and not endpoint.finished(token));self.invalid_client(lambda:consume(endpoint,token))
        self.write(lambda conn:conn.execute("UPDATE rt_configs SET payload=%s WHERE project='ra1Project' AND version=2",(Jsonb(config),)))
        self.mark('D14_final_eof_current_scope',revokeAfterLastBodyByteStillIncomplete=True)

        c=self.published();raw=self.rawread(c);token=base.tokens['viewer'];endpoint=c.app.new_read_receiver(token,raw);barrier=Barrier(2)
        def concurrent():barrier.wait(25);return self.drive(c,raw,endpoint)
        with ThreadPoolExecutor(max_workers=2) as pool:results=[f.result(55) for f in (pool.submit(concurrent),pool.submit(concurrent))]
        require(sum(r['delivered'] for r in results)==1 and sorted(r['bytes'] for r in results)[0]==0);consume(endpoint,token)
        self.mark('D15_atomic_one_use_endpoint_claim',sameCallerConcurrentLoserCannotBurnWinner=True)

        c=self.published();token=base.tokens['viewer'];raw=self.rawread(c);result=c.app._buffer(token,strict_json(raw))['result'];large=deepcopy(result)
        large['view']['actions'][0]['description']='';overhead=len(canonical(large));large['view']['actions'][0]['description']='x'*(65510-overhead)
        # Use report_export's legal result shape; refresh its detached bindings after expansion.
        viewraw=canonical(large['view'])
        for entry in large['manifest']['entries']:
            if entry['kind']=='report_view':entry.update(sha256=sha(viewraw),byteLength=len(viewraw))
        large['manifestSha256']=digest(large['manifest']);require(len(canonical(large))<=65536 and len(canonical({'version':VERSION,'operation':'report_export','result':large}))+1>65536)
        with patch.object(c.app,'_result_locked',return_value=large):self.denial(lambda:c.app.new_read_receiver(token,raw),{'E_BUDGET'})
        # Diagnostic uses report_read, so create its exact legal shape at the same framed boundary.
        diagnostic={'reportId':large['manifest']['reportId'],'view':large['view'],'viewSha256':sha(viewraw),'viewByteLength':len(viewraw),
            'sourceLinks':large['sourceLinks'],'sourceLinksSha256':large['sourceLinksSha256'],'provenance':large['provenance']}
        diagnostic['view']['actions'][0]['description']='';overhead=len(canonical(diagnostic));diagnostic['view']['actions'][0]['description']='y'*(65510-overhead)
        diagnostic['viewSha256']=digest(diagnostic['view']);diagnostic['viewByteLength']=len(canonical(diagnostic['view']))
        require(len(canonical(diagnostic))<=65536 and len(canonical({'version':VERSION,'operation':'report_read','result':diagnostic}))+1>65536)
        with patch.object(c.app,'_result_locked',return_value=diagnostic):view=c.app.authority.dispatch_authority(token,self.request('reasoning_read',{'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']}))
        require(view['ok'] and not view['result']['reportAvailable']);self.mark('D16_framed_size_and_availability',controlledSerializerBoundaryOnly=True,completeEnvelopeBudgetSharedByDiagnosticAndAcquisition=True)

        c=self.published();raw=self.rawread(c);token=base.tokens['viewer'];endpoint=c.app.new_read_receiver(token,raw)
        require(self.drive(c,raw,endpoint,base.tokens['owner'])=={'delivered':False,'bytes':0})
        require(self.drive(c,self.rawread(c,'report_read'),endpoint)=={'delivered':False,'bytes':0})
        require(self.drive(c,raw,endpoint)['delivered']);self.denial(lambda:endpoint.received(base.tokens['owner']),{'E_DENIED'})
        try:pickle.dumps(endpoint)
        except TypeError:pass
        else:raise AssertionError('Endpoint cannot serialize')
        self.mark('D17_wrong_caller_or_request_cannot_burn',actualRecipientOwnsCopiedBytes=True)

        for kind in ('short','corrupt'):
            c=self.published();raw=self.rawread(c);token=base.tokens['viewer'];endpoint=c.app.new_read_receiver(token,raw);original_write=_Delivery._write;changed=[]
            def bad(endpoint,chunk):
                if kind=='short' and chunk.endswith(b'\n'):changed.append(True);return original_write(endpoint,chunk[:-1])
                if kind=='corrupt' and not changed:changed.append(True);return original_write(endpoint,b'X'+chunk[1:])
                return original_write(endpoint,chunk)
            with patch.object(_Delivery,'_write',bad):result=self.drive(c,raw,endpoint)
            require(changed==[True] and not result['delivered'] and not endpoint.finished(token));self.invalid_client(lambda:consume(endpoint,token))
        self.mark('D18_actual_recipient_frame_proof',shortFinalAndCorruptedActualCopyCannotReachSuccessfulEOF=True)

        c=self.published();self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
        self.delivery(c);self.mark('D19_user_history_gateway_independent',privateGatewayRevocationDoesNotRevokeCurrentUserHistory=True)

        c=self.published();self.observation(c,None);self.delivery(c);obs=self.observation(c,[4,3]);require(not self.account(c,self.body(c,obs))['ok'])
        self.delivery(c);self.mark('D20_user_history_after_late_accounting',pendingIncidentDoNotRelabelOrRetractPublishedUserEvidence=True)

        c=self.published();raw=self.rawread(c);token=base.tokens['viewer']
        for mutation,op,expected in (({'version':'old'},'report_export','E_VERSION'),({'params':{}},'report_export','E_INPUT'),({'operation':'unknown'},None,'E_INPUT')):
            request=strict_json(raw);request.update(mutation);result=c.app.dispatch_read(token,canonical(request))
            require(result=={'version':VERSION,'operation':op,'ok':False,'error':{'code':expected}})
        request=strict_json(raw);request['params']['evidenceMode']='executed';require(c.app.dispatch_read(token,canonical(request))['error']['code']=='E_INPUT')
        self.mark('D21_closed_wire_and_safe_errors',recognizedOperationPreservedNoUnknownReflection=True,noRequestSelectedProvenance=True)

        c=self.published();before=self.audit(c);fresh=ReadApplication(c.s.schema,c.s.root);self.handles.append(fresh);old=c.app;c.app=fresh
        self.delivery(c);c.app=old;require(self.audit(c)==before)
        self.mark('D22_fresh_connection_readonly_business_state',sameProcessOnly=True,identitySerialReadBookkeepingPermitted=True)
        return dict(scope='S9 read_delivery_only; HTTP/full I-A OPEN',guardedReadDrivers=self.read_calls,guardedAssessmentRequests=self.calls,
            guardedWorkerSubmitRequests=self.submit_calls,ordinaryWorkerDispatches=0,qaModelInvocations=0,fullRA1CasesNotRun=27,
            seededAssignmentAndCollectorFacts=True,seededOriginalHeldLease=True,actualProcessRestartTested=False,actualHTTPTransportTested=False,
            partialFrameAccountingSupported=False,identitySerialBookkeeping=True,completedRunStateSeeded=False)
