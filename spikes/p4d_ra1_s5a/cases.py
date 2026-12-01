"""Independent balances, receipts, original-channel fences and actual SQL races."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from runtime_candidate.common import canonical, digest, require, strict_json
from runtime_candidate.storage import Jsonb
from runtime_ra1.accounting import Accounting
from runtime_ra1.accounting_storage import AccountingStore, PROFILE
from runtime_ra1.release_storage import ReleaseStore
from runtime_ra1.release import Release
from spikes.p4d_ra1_s4.cases import Cases as Previous


class Cases(Previous):
    def new(self, cls=AccountingStore, observer=None):
        return super().new(cls, observer)

    def context(self, port='openai', cls=Accounting):
        return super().context(port, cls)

    def ready(self):
        c = self.context(); c.claimed, c.cap = self.claim(c)
        require(c.service.release_to_sink(c.cap)['ok'])
        return c

    def enroll(self, c, counts):
        return c.service.operator_enroll_usage(self.base.tokens['admin'], c.cap, counts)

    def observation(self, c, counts):
        return c.service.register_usage(c.cap, self.enroll(c, counts))

    def body(self, c, obs, key=None):
        return {'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id'],
            'expected_attempt_version':obs['attempt_version'],
            'accounting_observation_id':obs['accounting_observation_id'],
            'key':key or 'account' + obs['accounting_observation_id']}

    def account(self, c, body, *, service=None, channel=True):
        return (service or c.service).dispatch_authority(c.credential,
            self.request('reasoning_account',body), channel=c.cap if channel else None)

    def view(self,c):
        return c.service.dispatch_authority(self.base.tokens['viewer'], self.request('reasoning_read',
            {'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']}))['result']

    def balances(self,c):
        row = c.s.conn.execute('SELECT input_reserved,output_reserved,input_consumed,output_consumed,incident,input_capacity,output_capacity FROM ra1_budget_accounts WHERE run_id=%s', (c.run,)).fetchone()
        return list(row.values())

    def nonce(self,c):
        return c.s.conn.execute('SELECT nonce FROM rt_control').fetchone()['nonce']

    def one_witness(self,c,previous):
        journal=strict_json((c.s.root/'authority-transition.json').read_bytes())
        require(journal['previousNonce']==previous and journal['nextNonce']==self.nonce(c)
                and journal['nextNonce']!=previous)
        return True

    def run(self):
        base = self.setup_base()
        self.denial(lambda: ReleaseStore(base.s.schema,base.s.root), {'E_UNRESOLVED'})
        self.mark('A01_profile',profile=PROFILE,priorProfileRejected=True)

        c=self.context(); _,c.cap=self.claim(c)
        self.denial(lambda:self.enroll(c,[2,3]), {'E_UNRESOLVED'})
        class Partial(Accounting):
            @staticmethod
            def _chunks(frame):
                yield frame[:100]
        partial=self.context(cls=Partial); _,partial.cap=self.claim(partial)
        require(not partial.service.release_to_sink(partial.cap)['ok'])
        self.denial(lambda:self.enroll(partial,[2,3]), {'E_UNRESOLVED'})
        self.mark('A02_no_missing_partial_delivery',partialFrameAccountingUnsupported=True)

        c=self.ready()
        for token in (None,base.tokens['owner'],base.tokens['viewer'],c.credential):
            n=self.nonce(c)
            code='E_AUTH' if token==c.credential else 'E_DENIED'
            self.denial(lambda t=token:c.service.operator_enroll_usage(t,c.cap,[2,3]), {code})
            require(self.nonce(c)==n)
        self.mark('A03_independent_admin_enrollment',untrustedCountsNeverWire=True)

        fresh=Accounting(c.s)
        enrollment=self.enroll(c,[2,3])
        self.denial(lambda:fresh.register_usage(c.cap,enrollment),{'E_DENIED'})
        sibling=self.ready()
        self.denial(lambda:sibling.service.register_usage(sibling.cap,enrollment),{'E_DENIED'})
        self.denial(lambda:c.service.register_usage(c.cap,'missingEnrollment'),{'E_DENIED'})
        self.mark('A04_original_channel_scoped_event',freshServiceAndSiblingDenied=True)

        obs=c.service.register_usage(c.cap,enrollment); body=self.body(c,obs)
        require(self.balances(c)==[10,20,0,0,False,30,40])
        v=self.view(c); require(not v['fences']['authorityCurrent'] and v['intentOpen'] and not v['candidateAvailable'])
        raw=self.request('reasoning_account',dict(body,counts=[2,3]))
        require(not c.service.dispatch_authority(c.credential,raw,channel=c.cap)['ok'])
        require(not self.account(c,body,channel=False)['ok'])
        self.mark('A05_pending_registered_before_use',balancesHeld=True,wireCountsDenied=True)

        n=self.nonce(c); result=self.account(c,body)
        require(result['ok'] and result['result']['accounting_status']=='reconciled' and self.one_witness(c,n))
        require(self.balances(c)==[0,0,2,3,False,30,40])
        require(not self.view(c)['intentOpen'] and not self.view(c)['candidateAvailable'])
        require(c.service.dispatch_authority(c.credential,self.request('reasoning_admit',c.body))==c.admitted)
        replay,cap=c.service.claim_driver(c.credential,self.request('reasoning_release_claim',c.claim),receiver=c.receiver)
        require(replay==c.claimed and cap is None)
        self.mark('A06_exact_settlement',consumed=[2,3],reserved=[0,0],historicalAdmitClaimReplay=True)

        n=self.nonce(c)
        require(self.account(c,body,service=fresh,channel=False)==result and self.nonce(c)==n)
        require(self.account(c,dict(body,key='newReceiptKey'))['error']['code']=='E_CONFLICT')
        require(self.account(c,dict(body,expected_attempt_version=1))['error']['code']=='E_CONFLICT')
        require(self.account(c,dict(body,key=c.body['key']))['error']['code']=='E_CONFLICT')
        require(self.nonce(c)==n)
        self.mark('A07_receipt_replay_conflicts',freshServiceReplayReadOnly=True)

        equal=self.observation(c,[2,3]); equalbody=self.body(c,equal); require(self.account(c,equalbody)['ok'])
        require(self.balances(c)==[0,0,2,3,False,30,40])
        self.mark('A08_equal_late_counts',noSecondDebitOrRefund=True)

        contradiction=self.observation(c,[4,3]); bad=self.body(c,contradiction); bad['expected_attempt_version']=1
        n=self.nonce(c); error=self.account(c,bad)
        require(error['error']['code']=='E_INTEGRITY' and self.one_witness(c,n))
        require(self.balances(c)==[0,0,2,3,True,30,40])
        require(self.view(c)['accountingStatus']=='incident' and not self.view(c)['fences']['authorityCurrent'])
        n=self.nonce(c); require(self.account(c,bad,channel=False)==error and self.nonce(c)==n)
        equal=self.observation(c,[2,3]); require(not self.account(c,self.body(c,equal))['ok'])
        require(self.balances(c)==[0,0,2,3,True,30,40])
        self.mark('A09_sticky_contradiction_incident',staleCASCannotHideIncident=True,errorCommitted=True)

        unknown=self.ready(); obs=self.observation(unknown,None)
        require(self.account(unknown,self.body(unknown,obs))['result']['accounting_status']=='pending')
        require(self.balances(unknown)==[10,20,0,0,False,30,40] and self.view(unknown)['intentOpen'])
        self.mark('A10_unknown_keeps_reservation',unknownDistinctFromInvalid=True)

        for counts in ([True,3],[1.5,3],[-1,3],[1],{'input':2,'output':3},[11,3]):
            badc=self.ready(); obs=self.observation(badc,counts); req=self.body(badc,obs)
            code='E_BUDGET' if counts==[11,3] else 'E_INTEGRITY'
            n=self.nonce(badc); require(self.account(badc,req)['error']['code']==code and self.one_witness(badc,n))
            require(self.balances(badc)==[10,20,0,0,True,30,40])
            require(self.view(badc)['intentOpen'] and self.view(badc)['accountingStatus']=='incident')
        self.mark('A11_invalid_overbound_incident',malformedVectors=6,reservationPreserved=True)

        stale=self.ready(); obs=self.observation(stale,[2,3]); req=self.body(stale,obs)
        n=self.nonce(stale)
        require(self.account(stale,dict(req,expected_attempt_version=1))['error']['code']=='E_STALE')
        require(self.nonce(stale)==n and self.balances(stale)==[10,20,0,0,False,30,40])
        require(not self.view(stale)['fences']['authorityCurrent'] and self.account(stale,req)['ok'])
        self.mark('A12_stale_valid_stays_pending',correctCASRetry=True)

        multi=self.ready(); first=self.observation(multi,None); second=self.observation(multi,[0,0])
        req=self.body(multi,first); req['expected_attempt_version']=second['attempt_version']
        r=self.account(multi,req); require(r['ok'] and not self.view(multi)['fences']['authorityCurrent'])
        req=self.body(multi,second); req['expected_attempt_version']=r['result']['attempt_version']
        require(self.account(multi,req)['ok'] and self.balances(multi)==[0,0,0,0,False,30,40])
        self.mark('A13_multiple_pending_and_zero',pendingFenceUntilAllConsumed=True)

        late=self.ready()
        with late.s.unit(write=True):
            late.s.conn.execute("UPDATE rt_runs SET cancel_requested=true,lease_expires=clock_timestamp()-interval '1 second',run_deadline=clock_timestamp()-interval '1 second' WHERE id=%s",(late.run,))
            late.s.conn.execute("UPDATE ra1_attempts SET deadline=clock_timestamp()-interval '1 second' WHERE run_id=%s",(late.run,))
        obs=self.observation(late,[2,3]); require(self.account(late,self.body(late,obs))['ok'])
        v=self.view(late); require(v['fences']['cancelled'] and v['fences']['expired'] and not v['candidateAvailable'])
        self.mark('A14_late_accounting_after_cancel_expiry',noNewSendOrCandidate=True)

        revoked=self.ready(); obs=self.observation(revoked,[2,3]); req=self.body(revoked,obs)
        with revoked.s.unit(write=True):
            revoked.s.conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(revoked.gateway_id,))
        n=self.nonce(revoked); require(not self.account(revoked,req)['ok'] and self.nonce(revoked)==n)
        self.denial(lambda:self.enroll(revoked,[2,3]),{'E_AUTH'})
        require(self.view(revoked)['accountingStatus']=='pending' and not self.view(revoked)['fences']['authorityCurrent'])
        self.mark('A15_revoked_gateway_no_mutation',viewerHistoryAvailable=True)

        race=self.ready(); obs=self.observation(race,[2,3]); req=self.body(race,obs)
        barrier=Barrier(2)
        race.service.observer=lambda stage:barrier.wait(20) if stage=='account_read_plan' else None
        n=self.nonce(race)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(self.account,race,req) for _ in range(2)]
            results=[f.result(35) for f in futures]
        race.service.observer=None
        require(results[0]['ok'] and results[0]==results[1] and self.one_witness(race,n))
        require(self.balances(race)==[0,0,2,3,False,30,40])
        self.mark('A16_concurrent_exact_retry',sameConnectionSerialized=True,oneWitness=True)

        corrupted=self.ready(); enrollment=self.enroll(corrupted,[2,3])
        with corrupted.s.unit(write=True):
            corrupted.s.conn.execute("UPDATE ra1_usage_enrollments SET digest=%s WHERE id=%s",('0'*64,enrollment))
        self.denial(lambda:corrupted.service.register_usage(corrupted.cap,enrollment),{'E_INTEGRITY'})
        sealed=self.ready()
        with sealed.s.unit(write=True):
            receipt=sealed.s.conn.execute('SELECT * FROM ra1_sink_receipts WHERE run_id=%s',(sealed.run,)).fetchone()
            payload=dict(receipt['payload'],invocationId='substitutedInvocation')
            sealed.s.conn.execute('UPDATE ra1_sink_receipts SET payload=%s,digest=%s WHERE run_id=%s',(Jsonb(payload),digest(payload),sealed.run))
        self.denial(lambda:self.enroll(sealed,[2,3]),{'E_INTEGRITY'})
        self.mark('A17_source_and_channel_seal_integrity',coherentlyRehashedSubstitutionDenied=True)

        # Reopen a separate connection to the SAME current namespace, never mint a sender.
        reopened=AccountingStore(base.s.schema,base.s.root); self.handles.append(reopened)
        n=self.nonce(race)
        require(self.account(race,req,service=Accounting(reopened),channel=False)==results[0] and self.nonce(race)==n)
        pending=self.observation(race,[2,3]); pendingreq=self.body(race,pending)
        require(not self.account(race,pendingreq,service=Accounting(reopened),channel=False)['ok'])
        require(self.balances(race)==[0,0,2,3,False,30,40])
        self.mark('A18_reopen_history_no_channel_reconstruction',newObservationMutationDenied=True)

        for mutation in ('held','settled','intent','binding'):
            corrupt=self.ready(); obs=self.observation(corrupt,[2,3]); request=self.body(corrupt,obs)
            if mutation in ('settled','intent'):
                require(self.account(corrupt,request)['ok'])
            with corrupt.s.unit(write=True):
                if mutation in ('held','settled'):
                    column='input_reserved' if mutation=='held' else 'input_consumed'
                    corrupt.s.conn.execute('UPDATE ra1_budget_accounts SET '+column+'=1 WHERE run_id=%s',(corrupt.run,))
                elif mutation=='intent':
                    corrupt.s.conn.execute('UPDATE ra1_attempts SET intent_open=true WHERE run_id=%s',(corrupt.run,))
                else:
                    binding=corrupt.s.conn.execute('SELECT binding FROM ra1_attempts WHERE run_id=%s',(corrupt.run,)).fetchone()['binding']
                    binding['reservation']=[True,200]
                    corrupt.s.conn.execute('UPDATE ra1_attempts SET binding=%s WHERE run_id=%s',(Jsonb(binding),corrupt.run))
            n=self.nonce(corrupt)
            require(self.account(corrupt,request)['error']['code']=='E_INTEGRITY' and self.nonce(corrupt)==n)
            response=corrupt.service.dispatch_authority(base.tokens['viewer'],self.request('reasoning_read',
                {'project':'ra1Project','run_id':corrupt.run,'attempt_id':corrupt.body['attempt_id']}))
            require(response['error']['code']=='E_INTEGRITY')
        isolated=self.ready()
        with isolated.s.unit(write=True):
            isolated.s.conn.execute('INSERT INTO ra1_budget_accounts(project,run_id,policy_version,input_capacity,output_capacity,incident) VALUES(%s,%s,1,30,40,true)',('ra1Project',isolated.run))
        require(self.view(isolated)['fences']['authorityCurrent'])
        self.mark('A19_balance_binding_intent_integrity',corruptCases=4,unrelatedPolicyIncidentIgnored=True)

        history=self.ready(); obs=self.observation(history,[2,3]); request=self.body(history,obs)
        require(self.account(history,request)['ok'])
        with history.s.unit(write=True):
            source=history.s.conn.execute('SELECT enrollment_id FROM ra1_usage_observations WHERE id=%s',(obs['accounting_observation_id'],)).fetchone()
            history.s.conn.execute('UPDATE ra1_usage_enrollments SET digest=%s WHERE id=%s',('0'*64,source['enrollment_id']))
        n=self.nonce(history)
        require(self.account(history,request,service=Accounting(reopened),channel=False)['error']['code']=='E_INTEGRITY' and self.nonce(history)==n)
        frame=self.ready(); obs=self.observation(frame,[2,3]); request=self.body(frame,obs)
        require(self.account(frame,request)['ok'])
        with frame.s.unit(write=True):
            frame.s.conn.execute('UPDATE ra1_release_claims SET frame_sha256=%s WHERE run_id=%s',('0'*64,frame.run))
        require(self.account(frame,request,service=Accounting(reopened),channel=False)['error']['code']=='E_INTEGRITY')
        self.mark('A20_replay_persisted_source_and_frame',reopenCorruptionFailsClosed=True)

        original_release=Release.release_to_sink
        gap=self.context(); _,gap.cap=self.claim(gap)
        def substitute(service,cap):
            result=original_release(service,cap)
            require(result['ok'])
            with gap.s.unit(write=True):
                receipt=gap.s.conn.execute('SELECT * FROM ra1_sink_receipts WHERE run_id=%s',(gap.run,)).fetchone()
                payload=dict(receipt['payload'],invocationId='interUnitSubstitution')
                gap.s.conn.execute('UPDATE ra1_sink_receipts SET payload=%s,digest=%s WHERE run_id=%s',(Jsonb(payload),digest(payload),gap.run))
            return result
        with patch.object(Release,'release_to_sink',substitute):
            require(gap.service.release_to_sink(gap.cap)['error']['code']=='E_INTEGRITY')
        require(gap.cap not in gap.service._channel_seals and gap.service._sinks[gap.cap].invocations==1)
        require(not gap.service.release_to_sink(gap.cap)['ok'])
        fail=self.context(); _,fail.cap=self.claim(fail)
        def fail_after(service,cap):
            result=original_release(service,cap)
            require(result['ok'])
            service._current=lambda *args:(_ for _ in ()).throw(OSError('synthetic seal read failure'))
            return result
        with patch.object(Release,'release_to_sink',fail_after):
            require(fail.service.release_to_sink(fail.cap)['error']['code']=='E_DEPENDENCY')
        require(fail.cap not in fail.service._channel_seals and fail.service._sinks[fail.cap].invocations==1
                and fail.s.conn.execute('SELECT count(*) AS n FROM ra1_sink_receipts WHERE run_id=%s',(fail.run,)).fetchone()['n']==1)
        self.mark('A21_issuance_anchor_and_post_delivery_failure',interUnitRehashRejected=True,noSealNoRetry=True)

        sticky=self.ready(); initial=self.observation(sticky,[2,3]); require(self.account(sticky,self.body(sticky,initial))['ok'])
        bad=self.observation(sticky,[4,3]); require(not self.account(sticky,self.body(sticky,bad))['ok'])
        for counts in ([2,3],None):
            obs=self.observation(sticky,counts); request=self.body(sticky,obs)
            stale=dict(request,expected_attempt_version=1)
            n=self.nonce(sticky); balances=self.balances(sticky)
            require(self.account(sticky,stale)['error']['code']=='E_STALE' and self.nonce(sticky)==n)
            row=sticky.s.conn.execute('SELECT version FROM ra1_attempts WHERE run_id=%s',(sticky.run,)).fetchone()
            require(row['version']==obs['attempt_version'] and self.balances(sticky)==balances
                and not sticky.s.conn.execute('SELECT consumed FROM ra1_usage_observations WHERE id=%s',(obs['accounting_observation_id'],)).fetchone()['consumed']
                and sticky.s.conn.execute('SELECT count(*) AS n FROM ra1_private_receipts WHERE key=%s',(stale['key'],)).fetchone()['n']==0)
            require(self.account(sticky,request)['error']['code']=='E_INTEGRITY' and self.one_witness(sticky,n))
        self.mark('A23_existing_incident_stale_ordinary',equalAndUnknownRemainPending=True,currentCASPreservesIncident=True)

        # Last: keep the namespace uncertain after witness persistence / SQL rollback.
        uncertain=self.ready(); obs=self.observation(uncertain,[2,3]); request=self.body(uncertain,obs)
        save=uncertain.s._save_witness
        def interrupted(value):
            save(value)
            raise OSError('synthetic lost commit after witness')
        with patch.object(uncertain.s,'_save_witness',interrupted):
            require(self.account(uncertain,request)['error']['code']=='E_DEPENDENCY')
        require(self.balances(uncertain)==[10,20,0,0,False,30,40])
        require(not uncertain.s.conn.execute('SELECT consumed FROM ra1_usage_observations WHERE id=%s',(obs['accounting_observation_id'],)).fetchone()['consumed'])
        require(uncertain.s.conn.execute('SELECT count(*) AS n FROM ra1_private_receipts WHERE key=%s',(request['key'],)).fetchone()['n']==0)
        require(self.account(uncertain,request)['error']['code']=='E_UNRESOLVED')
        self.mark('A22_account_commit_uncertainty',reservationPendingRetained=True,noRepairOrRetry=True)

        return {'scope':'S5-A accounting_only; no response/normalization/candidate',
            'ordinaryWorkerDispatches':0,'qaModelInvocations':0,'fullRA1CasesNotRun':27,
            'seededAssignmentAndCollectorFacts':True,'partialFrameAccountingSupported':False}
