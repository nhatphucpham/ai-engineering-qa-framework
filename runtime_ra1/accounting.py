"""Original-channel final usage accounting only. No response/normalization/candidate."""
import secrets
from runtime_candidate.common import Error, canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Denied, Jsonb, psycopg
from .release import Release, _Capability
from .admission import ReplayOnly, SAFE_CODES
from .accounting_storage import AccountingStore
from .wire import VERSION, decode


class Accounting(Release):
    def __init__(self, store, *, observer=None):
        require(isinstance(store, AccountingStore), 'E_VERSION')
        super().__init__(store, observer=observer)
        self._channel_seals = {}

    def release_to_sink(self, capability):
        result = super().release_to_sink(capability)
        if not result['ok']: return result
        try:
            # SQL anchor captured by AFTER INSERT in the original S4 receipt transaction.
            # The returned receipt ID is volatile origin proof; reopening never mints it.
            with self.store.unit() as (_, deadlines):
                state = self._caps[capability]
                _, row, _ = self._current(state.credential, state.params, deadlines)
                receipt = self._delivery(row)
                require(receipt['receipt_id'] == result['result']['receipt_id']
                        and receipt['release_id'] == state.release_id, 'E_INTEGRITY')
                seal = (receipt['receipt_id'], receipt['digest'])
                self._last_read(deadlines)
            self._channel_seals[capability] = seal
            return result
        except (Error,Denied) as exc: code = exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except (OSError,psycopg.OperationalError,psycopg.InterfaceError): code = 'E_DEPENDENCY'
        except (psycopg.Error,ValueError,TypeError,KeyError,RuntimeError,StopIteration): code = 'E_INTEGRITY'
        return {'ok':False,'error':{'code':code}}

    def _admit(self, actor, config, policy, p, request, receiver, deadlines):
        result = super()._admit(actor, config, policy, p, request, receiver, deadlines)
        self.store.conn.execute('INSERT INTO ra1_usage_ledger VALUES(%s,%s,%s,%s,NULL)',
            (p['project'], p['run_id'], p['attempt_id'], 'pending'))
        return result

    def _current(self, credential, p, deadlines):
        actor, _, policy = self._gateway(credential, p['project'], deadlines)
        row = self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'], p['run_id'], p['attempt_id'])).fetchone()
        require(row and row['gateway'] == actor['id'] and row['gateway_epoch'] == actor['epoch']
                and row['policy_version'] == policy['version'], 'E_DENIED')
        offer = strict_json(self.store.blobs.get(row['offer_ref']))
        require(digest(offer) == row['offer_digest'] and digest(row['binding']['scope']) == offer['policyPin']['scopeDigest'], 'E_INTEGRITY')
        account = self.store.conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (p['project'], p['run_id'], row['policy_version'])).fetchone()
        pin = row['binding']['scope']['accountPin']
        require(account and canonical({key: account[key] for key in pin}) == canonical(pin), 'E_INTEGRITY')
        self._account_integrity(row, account)
        return actor, row, account

    def _account_integrity(self, row, account):
        offer = strict_json(self.store.blobs.get(row['offer_ref']))
        require(digest(offer) == row['offer_digest'], 'E_INTEGRITY')
        reservation = [offer['budget']['inputTokenBound'], offer['budget']['maxOutputTokens']]
        require(all(type(n) is int and n > 0 for n in reservation)
                and canonical(reservation) == canonical(row['binding']['reservation']), 'E_INTEGRITY')
        ledger = self.store.conn.execute('SELECT * FROM ra1_usage_ledger WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (row['project'],row['run_id'],row['id'])).fetchone()
        require(ledger, 'E_INTEGRITY')
        settled = ledger['settled']
        if settled is None:
            require(ledger['status'] in ('pending','incident') and row['intent_open']
                    and [account['input_reserved'],account['output_reserved']] == reservation
                    and account['input_consumed'] == account['output_consumed'] == 0, 'E_INTEGRITY')
        else:
            require(self._classify(settled,reservation) == 'valid' and ledger['status'] in ('reconciled','incident')
                    and not row['intent_open'] and account['input_reserved'] == account['output_reserved'] == 0
                    and canonical([account['input_consumed'],account['output_consumed']]) == canonical(settled), 'E_INTEGRITY')
        require(ledger['status'] != 'incident' or account['incident'], 'E_INTEGRITY')
        return reservation, ledger

    def _delivery(self, row):
        claim = self.store.conn.execute('SELECT * FROM ra1_release_claims WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (row['project'],row['run_id'],row['id'])).fetchone()
        receipt = self.store.conn.execute('SELECT * FROM ra1_sink_receipts WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (row['project'],row['run_id'],row['id'])).fetchone()
        require(claim and receipt and receipt['release_id'] == claim['release_id']
                and receipt['digest'] == digest(receipt['payload']), 'E_INTEGRITY')
        anchor = self.store.conn.execute('SELECT * FROM ra1_sink_provenance WHERE receipt_id=%s',
            (receipt['receipt_id'],)).fetchone()
        require(anchor and anchor['digest'] == receipt['digest'] and anchor['release_id'] == receipt['release_id'], 'E_INTEGRITY')
        frame = self.store.blobs.get(claim['request_ref'])
        offer = strict_json(self.store.blobs.get(row['offer_ref']))
        require(frame == self._frame(row,offer) and sha(frame) == claim['frame_sha256']
                and len(frame) == claim['frame_bytes'] and claim['owner'] == row['owner'], 'E_INTEGRITY')
        payload = receipt['payload']
        require(payload['attempt'] == row['id'] and payload['release'] == claim['release_id']
                and payload['ownerGeneration'] == row['owner'] and payload['offerDigest'] == row['offer_digest']
                and payload['actualFrameSha256'] == sha(frame) and payload['actualFrameBytes'] == len(frame), 'E_INTEGRITY')
        return receipt

    def _channel(self, capability, deadlines):
        require(type(capability) is _Capability and capability in self._caps, 'E_DENIED')
        state, sink = self._caps[capability], self._sinks.get(capability)
        require(state.used and sink and sink.finished and sink.invocations == 1
                and capability in self._channel_seals, 'E_UNRESOLVED')
        actor, row, account = self._current(state.credential, state.params, deadlines)
        require(state.receiver in self._receivers and self._receivers[state.receiver] == row['owner'], 'E_DENIED')
        receipt = self._delivery(row)
        require(receipt and receipt['release_id'] == state.release_id and receipt['digest'] == digest(receipt['payload']), 'E_UNRESOLVED')
        payload = receipt['payload']
        require((receipt['receipt_id'], receipt['digest']) == self._channel_seals[capability]
                and payload['attempt'] == row['id'] and payload['release'] == state.release_id
                and payload['ownerGeneration'] == row['owner'] and payload['offerDigest'] == row['offer_digest']
                and payload['actualFrameSha256'] == sha(state.frame)
                and payload['actualFrameBytes'] == len(state.frame) and len(sink.buffer) == len(state.frame)
                and bytes(sink.buffer) == state.frame and isinstance(payload['invocationId'], str), 'E_INTEGRITY')
        return actor, row, account, receipt

    def operator_enroll_usage(self, admin, capability, counts):
        """Independent trusted operator fixture enrollment; never a wire operation."""
        with self.store.unit(admin, write=True) as (actor, deadlines):
            require(actor is not None, 'E_DENIED')
            self.store.identity.admin(actor)
            _, row, _, receipt = self._channel(capability, deadlines)
            payload = {'version': 'ra1-final-usage-fixture-1.0.0', 'counts': counts}
            require(len(canonical(payload)) <= 65536, 'E_INPUT')
            ref = self.store.blobs.put(canonical(payload)); identifier = 'usage' + secrets.token_hex(16)
            self.store.conn.execute('INSERT INTO ra1_usage_enrollments VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                (identifier, row['project'], row['run_id'], row['id'], receipt['release_id'], row['owner'],
                 row['offer_digest'], receipt['payload']['invocationId'], Jsonb(ref), digest(payload)))
        return identifier

    def _source(self, enrollment_id, row, receipt):
        source = self.store.conn.execute('SELECT * FROM ra1_usage_enrollments WHERE id=%s', (enrollment_id,)).fetchone()
        require(source and (source['project'], source['run_id'], source['attempt_id'], source['release_id'], source['owner'],
            source['offer_digest'], source['invocation_id']) == (row['project'], row['run_id'], row['id'], receipt['release_id'],
            row['owner'], row['offer_digest'], receipt['payload']['invocationId']), 'E_DENIED')
        payload = strict_json(self.store.blobs.get(source['payload_ref']))
        require(set(payload) == {'version', 'counts'} and payload['version'] == 'ra1-final-usage-fixture-1.0.0'
                and digest(payload) == source['digest'], 'E_INTEGRITY')
        return source, payload['counts']

    def register_usage(self, capability, enrollment_id):
        """Receiver accepts only a previously enrolled usage event, never caller counts."""
        with self.store.unit(write=True) as (_, deadlines):
            _, row, _, receipt = self._channel(capability, deadlines)
            source, _ = self._source(enrollment_id, row, receipt)
            identifier = 'observation' + secrets.token_hex(16)
            self.store.conn.execute('''INSERT INTO ra1_usage_observations
                (id,project,run_id,attempt_id,enrollment_id,source_digest) VALUES(%s,%s,%s,%s,%s,%s)''',
                (identifier, row['project'], row['run_id'], row['id'], source['id'], source['digest']))
            version = self.store.conn.execute('''UPDATE ra1_attempts SET version=version+1
                WHERE project=%s AND run_id=%s AND id=%s RETURNING version''',
                (row['project'], row['run_id'], row['id'])).fetchone()['version']
        return {'accounting_observation_id': identifier, 'attempt_version': version}

    def _expected(self, observation):
        if observation['result_error']:
            return {'ok': False, 'error': {'code': observation['result_error']}}
        require(type(observation['result_version']) is int and observation['result_status'] in ('pending','reconciled','incident'), 'E_INTEGRITY')
        return {'ok': True, 'result': {'attempt_id': observation['attempt_id'],
            'attempt_version': observation['result_version'], 'accounting_status': observation['result_status']}}

    def _prior_account(self, actor, p, request):
        receipt = self.store.conn.execute('''SELECT * FROM ra1_private_receipts WHERE audience='g'
            AND actor=%s AND epoch=%s AND project=%s AND key=%s''',
            (actor['id'], actor['epoch'], p['project'], p['key'])).fetchone()
        if receipt is None: return None
        require(receipt['operation'] == 'reasoning_account' and receipt['body_digest'] == digest(request), 'E_CONFLICT')
        observation = self.store.conn.execute('SELECT * FROM ra1_usage_observations WHERE id=%s',
            (p['accounting_observation_id'],)).fetchone()
        require(observation and observation['consumed'] and (observation['project'],observation['run_id'],observation['attempt_id']) ==
            (p['project'],p['run_id'],p['attempt_id']), 'E_INTEGRITY')
        row = self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        sink = self._delivery(row)
        source, _ = self._source(observation['enrollment_id'],row,sink)
        require(source['digest'] == observation['source_digest'], 'E_INTEGRITY')
        result = self._expected(observation)
        require(canonical(receipt['result']) == canonical(result), 'E_INTEGRITY')
        return result

    @staticmethod
    def _classify(counts, reservation):
        if counts is None: return 'unknown'
        if not isinstance(counts, list) or len(counts) != 2 or any(type(n) is not int or n < 0 for n in counts): return 'invalid'
        if any(n > bound for n, bound in zip(counts, reservation)): return 'over'
        return 'valid'

    def _reduce(self, row, account, counts, expected_version):
        conn = self.store.conn
        reservation, ledger = self._account_integrity(row, account)
        kind = self._classify(counts, reservation)
        contradiction = (kind in ('invalid','over') or kind == 'valid' and ledger['settled'] is not None
                         and canonical(counts) != canonical(ledger['settled']))
        issue = ledger['status'] == 'incident' or account['incident'] or contradiction
        if not contradiction: require(row['version'] == expected_version, 'E_STALE')
        error = None
        status = ledger['status']
        if issue:
            status, error = 'incident', 'E_BUDGET' if kind == 'over' else 'E_INTEGRITY'
            conn.execute('UPDATE ra1_budget_accounts SET incident=true WHERE project=%s AND run_id=%s AND policy_version=%s',
                         (row['project'],row['run_id'],row['policy_version']))
        elif kind == 'valid' and ledger['settled'] is None:
            require([account['input_reserved'],account['output_reserved']] == row['binding']['reservation']
                    and account['input_consumed'] == account['output_consumed'] == 0, 'E_INTEGRITY')
            conn.execute('''UPDATE ra1_budget_accounts SET input_reserved=0,output_reserved=0,input_consumed=%s,output_consumed=%s
                WHERE project=%s AND run_id=%s AND policy_version=%s''', (*counts,row['project'],row['run_id'],row['policy_version']))
            conn.execute('UPDATE ra1_usage_ledger SET settled=%s WHERE project=%s AND run_id=%s AND attempt_id=%s',
                         (Jsonb(counts),row['project'],row['run_id'],row['id']))
            conn.execute('UPDATE ra1_attempts SET intent_open=false WHERE project=%s AND run_id=%s AND id=%s',
                         (row['project'],row['run_id'],row['id']))
            status = 'reconciled'
        conn.execute('UPDATE ra1_usage_ledger SET status=%s WHERE project=%s AND run_id=%s AND attempt_id=%s',
                     (status,row['project'],row['run_id'],row['id']))
        return status, error

    def dispatch_authority(self, credential, raw, *, receiver=None, channel=None):
        try:
            parsed = strict_json(raw,65536)
            if not isinstance(parsed,dict) or parsed.get('operation') != 'reasoning_account':
                return super().dispatch_authority(credential,raw,receiver=receiver)
        except Error:
            return super().dispatch_authority(credential,raw,receiver=receiver)
        op = 'reasoning_account'
        try:
            request = decode(raw); p = request['params']
            with self.store.unit() as (_,deadlines):
                actor, _, _ = self._current(credential,p,deadlines)
                prior = self._prior_account(actor,p,request)
                if prior is not None:
                    self._last_read(deadlines); raise ReplayOnly(prior)
            if self.observer: self.observer('account_read_plan')
            with self.store.unit(write=True) as (_,deadlines):
                actor, row, account = self._current(credential,p,deadlines)
                prior = self._prior_account(actor,p,request)
                if prior is not None:
                    self._last_read(deadlines); raise ReplayOnly(prior)
                _, channel_row, _, receipt = self._channel(channel,deadlines)
                require((channel_row['project'],channel_row['run_id'],channel_row['id']) ==
                        (row['project'],row['run_id'],row['id']), 'E_DENIED')
                observation = self.store.conn.execute('SELECT * FROM ra1_usage_observations WHERE id=%s',
                    (p['accounting_observation_id'],)).fetchone()
                require(observation and not observation['consumed'] and
                    (observation['project'],observation['run_id'],observation['attempt_id']) ==
                    (row['project'],row['run_id'],row['id']), 'E_CONFLICT')
                source, counts = self._source(observation['enrollment_id'],row,receipt)
                require(source['digest'] == observation['source_digest'], 'E_INTEGRITY')
                status, error = self._reduce(row,account,counts,p['expected_attempt_version'])
                version = self.store.conn.execute('UPDATE ra1_attempts SET version=version+1 WHERE project=%s AND run_id=%s AND id=%s RETURNING version',
                    (row['project'],row['run_id'],row['id'])).fetchone()['version']
                self.store.conn.execute('UPDATE ra1_usage_observations SET consumed=true,result_version=%s,result_status=%s,result_error=%s WHERE id=%s',
                    (version,status,error,observation['id']))
                outcome = dict(observation, consumed=True,result_version=version,result_status=status,result_error=error)
                saved = self._expected(outcome)
                self.store.conn.execute('INSERT INTO ra1_private_receipts VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                    ('g',actor['id'],actor['epoch'],row['project'],p['key'],op,digest(request),Jsonb(saved)))
            # Incident is durable BEFORE returning its safe error; never raise inside the unit.
            return {'version':VERSION,'operation':op,**saved}
        except ReplayOnly as replay:
            return {'version':VERSION,'operation':op,**replay.result}
        except (Error,Denied) as exc: code = exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except psycopg.errors.UniqueViolation: code = 'E_CONFLICT'
        except (OSError,psycopg.OperationalError,psycopg.InterfaceError): code = 'E_DEPENDENCY'
        except (psycopg.Error,ValueError,TypeError,KeyError,RuntimeError,StopIteration): code = 'E_INTEGRITY'
        return {'version':VERSION,'operation':op,'ok':False,'error':{'code':code}}

    def _read(self, credential,p,deadlines):
        result = super()._read(credential,p,deadlines)
        ledger = self.store.conn.execute('SELECT status FROM ra1_usage_ledger WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        require(ledger,'E_INTEGRITY')
        pending = self.store.conn.execute('SELECT count(*) AS n FROM ra1_usage_observations WHERE project=%s AND run_id=%s AND attempt_id=%s AND NOT consumed',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()['n']
        result['accountingStatus'] = ledger['status']
        result['candidateAvailable'] = False  # S5-B response/normalization is intentionally not implemented.
        row = self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'],p['run_id'],p['attempt_id'])).fetchone()
        full_account = self.store.conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (p['project'],p['run_id'],row['policy_version'])).fetchone()
        self._account_integrity(row,full_account)
        result['fences']['authorityCurrent'] = bool(result['fences']['authorityCurrent'] and not pending
            and ledger['status'] != 'incident' and not full_account['incident'])
        return result
