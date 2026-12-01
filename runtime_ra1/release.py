"""One-use private release to a fixed offline sink; no model response or candidate."""
import secrets
from threading import Lock

from runtime_candidate.common import Error, canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Denied, Jsonb, psycopg
from spikes.p4d_rc1 import local_host, openai_port, anthropic_port
from spikes.p4d_rc1.common import Rejected
from .admission import Admission, ReplayOnly, SAFE_CODES
from .release_storage import ReleaseStore
from .wire import VERSION, decode

PORTS = {'local_host': local_host, 'openai': openai_port, 'anthropic': anthropic_port}


class _Capability:
    __slots__ = ()
    def __repr__(self):
        return '<private one-use release handle>'

    def __reduce_ex__(self, protocol):
        raise TypeError('Nonserializable release handle')


class _State:
    __slots__ = ('credential', 'receiver', 'params', 'release_id', 'frame', 'used', 'lock')
    def __init__(self, credential, receiver, params, release_id, frame):
        self.credential, self.receiver, self.params = credential, receiver, dict(params)
        self.release_id, self.frame, self.used, self.lock = release_id, frame, False, Lock()


class _FixedSink:
    """Server-chosen sink. Never accepts arbitrary tools, callbacks, URLs or sockets."""
    def __init__(self, expected_bytes, expected_sha256):
        self.expected_bytes, self.expected_sha256 = expected_bytes, expected_sha256
        self.buffer = bytearray()
        self.invocations = 0
        self.finished = False

    def accept(self, chunk):
        require(not self.finished and type(chunk) is bytes and 0 < len(chunk) <= 4096, 'E_INTEGRITY')
        offset = len(self.buffer)
        require(offset + len(chunk) <= self.expected_bytes, 'E_INTEGRITY')
        self.buffer.extend(chunk)  # Actual copy while caller holds identity authority mutex.

    def finish(self):
        require(not self.finished and len(self.buffer) == self.expected_bytes
                and sha(bytes(self.buffer)) == self.expected_sha256, 'E_UNRESOLVED')
        self.finished = True
        self.invocations += 1  # Exactly one authored fixture invocation, no provider/model call.
        return {'actualFrameBytes': len(self.buffer), 'actualFrameSha256': sha(bytes(self.buffer)),
                'invocationId': secrets.token_hex(16)}


class Release(Admission):
    def __init__(self, store, *, observer=None):
        require(isinstance(store, ReleaseStore), 'E_VERSION')
        super().__init__(store, observer=observer)
        self._caps = {}
        self._sinks = {}

    @staticmethod
    def _execution_pin(evidence):
        return digest({key: evidence[key] for key in ('assignment', 'fence', 'effect_nonce', 'record_digest',
                                                     'cleanup', 'collector', 'work_accepted')})

    def _admit(self, actor, config, policy, p, request, receiver, deadlines):
        result = super()._admit(actor, config, policy, p, request, receiver, deadlines)
        conn = self.store.conn
        row = conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'], p['run_id'], p['attempt_id'])).fetchone()
        account = conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (p['project'], p['run_id'], policy['version'])).fetchone()
        evidence = conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
            (p['project'], p['run_id'], row['assignment'])).fetchone()
        binding = row['binding']
        binding['scope'].update(worker=binding['worker'], workerEpoch=binding['workerEpoch'],
            accountPin={key: account[key] for key in ('project', 'run_id', 'policy_version', 'input_capacity', 'output_capacity')},
            executionPin=self._execution_pin(evidence))
        offer = strict_json(self.store.blobs.get(row['offer_ref']))
        offer['policyPin']['scopeDigest'] = digest(binding['scope'])
        ref = self.store.blobs.put(canonical(offer))
        result = dict(result, offerDigest=digest(offer))
        conn.execute('UPDATE ra1_attempts SET binding=%s,offer_ref=%s,offer_digest=%s WHERE project=%s AND run_id=%s AND id=%s',
            (Jsonb(binding), Jsonb(ref), digest(offer), p['project'], p['run_id'], p['attempt_id']))
        conn.execute('''UPDATE ra1_private_receipts SET result=%s WHERE audience='g' AND actor=%s AND epoch=%s
            AND project=%s AND key=%s''', (Jsonb(result), actor['id'], actor['epoch'], p['project'], p['key']))
        return result  # Still inside original admission's single write/witness unit.

    def _receipt_authority(self, actor, policy, p, deadlines):
        result = super()._receipt_authority(actor, policy, p, deadlines)
        # Immutable operation-specific admission receipt survives later claim phase/version.
        return dict(result, attempt_version=1, state='admitted')

    def dispatch_authority(self, credential, raw, *, receiver=None):
        try:
            parsed = strict_json(raw, 65536)
            if isinstance(parsed, dict) and parsed.get('operation') == 'reasoning_release_claim':
                response, _ = self.claim_driver(credential, raw, receiver=receiver, _deliver=False)
                return response
        except Error:
            pass
        return super().dispatch_authority(credential, raw, receiver=receiver)

    def _frame(self, row, offer):
        port = row['binding']['scope']['capability']
        body = PORTS[offer['port']].encode(offer, {'modelSelector': port['model_selector']})
        frame = canonical({'version': 'ra1-offline-frame-1.0.0', 'port': offer['port'],
            'routeSelector': port['route_selector'], 'modelSelector': port['model_selector'],
            'enrollmentSelector': port['enrollment_selector'], 'offerDigest': row['offer_digest'],
            'requestSha256': sha(body), 'requestByteLength': len(body), 'request': strict_json(body)})
        require(0 < len(frame) <= 65536, 'E_BUDGET')
        return frame

    def _live(self, credential, p, receiver, deadlines):
        actor, config, policy = self._gateway(credential, p['project'], deadlines)
        self._receipt_authority(actor, policy, p, deadlines)
        row = self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s AND id=%s',
            (p['project'], p['run_id'], p['attempt_id'])).fetchone()
        require(row and type(receiver) is object and receiver in self._receivers
                and self._receivers[receiver] == row['owner'], 'E_DENIED')
        run = self.store.run(p['project'], p['run_id'])
        require(run['state'] == 'awaiting_assessment', 'E_STALE')
        self.store.current_work(run, deadlines)
        deadlines.append(row['deadline'])
        offer = strict_json(self.store.blobs.get(row['offer_ref']))
        scope = row['binding']['scope']
        require(digest(offer) == row['offer_digest'] and
                (offer['assignment'], offer['fence'], offer['effectNonce']) ==
                (run['assignment'], run['fence'], run['effect_nonce']), 'E_INTEGRITY')
        require(offer['policyPin']['scopeDigest'] == digest(scope)
                and (scope['grant'], scope['owner'], scope['ownerEpoch'], scope['worker'], scope['workerEpoch']) ==
                    (run['grant_id'], run['owner'], run['user_epoch'], run['worker'], run['worker_epoch'])
                and row['binding']['worker'] == run['worker'] and row['binding']['workerEpoch'] == run['worker_epoch'], 'E_DENIED')
        account = self.store.conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (p['project'], p['run_id'], row['policy_version'])).fetchone()
        require(account and not account['incident']
                and {key: account[key] for key in scope['accountPin']} == scope['accountPin']
                and [account['input_reserved'], account['output_reserved']] == row['binding']['reservation']
                and account['input_consumed'] == account['output_consumed'] == 0, 'E_BUDGET')
        evidence = self.store.conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
            (p['project'], p['run_id'], row['assignment'])).fetchone()
        require(evidence and evidence['work_accepted'] and self._execution_pin(evidence) == scope['executionPin']
                and evidence['record_digest'] == row['binding']['collectorExecutionDigest']
                and sha(self.store.blobs.get(evidence['record_ref'])) == evidence['record_digest'], 'E_INTEGRITY')
        snapshot = self.store.snapshot(p['project'], run['snapshot'])
        catalog, manifest, catalog_digest = self._catalog(run, snapshot, row['binding']['fixtureId'])
        require(catalog_digest == row['binding']['catalogDigest']
                and catalog['derivationDigest'] == row['binding']['derivationDigest']
                and canonical(manifest) == canonical(offer['sourceManifest'])
                and canonical(catalog['portDescriptor']) == canonical(row['binding']['scope']['capability']), 'E_DENIED')
        return actor, row, offer

    def _claim_prior(self, actor, policy, p, request, deadlines):
        receipt = self.store.conn.execute('''SELECT * FROM ra1_private_receipts WHERE audience='g'
            AND actor=%s AND epoch=%s AND project=%s AND key=%s''',
            (actor['id'], actor['epoch'], p['project'], p['key'])).fetchone()
        if receipt is None:
            return None
        require(receipt['operation'] == 'reasoning_release_claim' and receipt['body_digest'] == digest(request), 'E_CONFLICT')
        self._receipt_authority(actor, policy, p, deadlines)
        claim = self.store.conn.execute('SELECT * FROM ra1_release_claims WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (p['project'], p['run_id'], p['attempt_id'])).fetchone()
        require(claim, 'E_INTEGRITY')
        frame = self.store.blobs.get(claim['request_ref'])
        require(sha(frame) == claim['frame_sha256'] and len(frame) == claim['frame_bytes'], 'E_INTEGRITY')
        expected = {'release_id': claim['release_id'], 'attempt_version': 2, 'state': 'release_claimed'}
        require(canonical(receipt['result']) == canonical(expected), 'E_INTEGRITY')
        return expected

    def claim_driver(self, credential, raw, *, receiver=None, _deliver=True):
        """Trusted fixed driver only; wire handler deliberately discards capability."""
        op = 'reasoning_release_claim'
        try:
            request = decode(raw)
            require(request['operation'] == op, 'E_INPUT')
            p = request['params']
            with self.store.unit() as (_, deadlines):
                actor, _, policy = self._gateway(credential, p['project'], deadlines)
                prior = self._claim_prior(actor, policy, p, request, deadlines)
                if prior is not None:
                    self._last_read(deadlines)
                    raise ReplayOnly(prior)
            if self.observer is not None:
                self.observer('claim_read_plan')
            with self.store.unit(write=True) as (_, deadlines):
                actor, _, policy = self._gateway(credential, p['project'], deadlines)
                prior = self._claim_prior(actor, policy, p, request, deadlines)
                if prior is not None:
                    self._last_read(deadlines)
                    raise ReplayOnly(prior)
                actor, row, offer = self._live(credential, p, receiver, deadlines)
                require(row['version'] == p['expected_attempt_version'] == 1 and row['state'] == 'admitted', 'E_STALE')
                frame = self._frame(row, offer)
                ref = self.store.blobs.put(frame)
                release_id = secrets.token_hex(16)
                self.store.conn.execute('INSERT INTO ra1_release_claims VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                    (p['project'], p['run_id'], p['attempt_id'], release_id, Jsonb(ref), sha(frame), len(frame), row['owner']))
                self.store.conn.execute("UPDATE ra1_attempts SET version=2,state='release_claimed' WHERE project=%s AND run_id=%s AND id=%s",
                    (p['project'], p['run_id'], p['attempt_id']))
                result = {'release_id': release_id, 'attempt_version': 2, 'state': 'release_claimed'}
                self.store.conn.execute('INSERT INTO ra1_private_receipts VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                    ('g', actor['id'], actor['epoch'], p['project'], p['key'], op, digest(request), Jsonb(result)))
            capability = _Capability() if _deliver else None
            if capability is not None:
                self._caps[capability] = _State(credential, receiver, p, release_id, frame)  # After durable claim only.
            return self._success(op, result), capability
        except ReplayOnly as replay:
            return self._success(op, replay.result), None
        except (Error, Denied) as exc:
            code = exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except Rejected:
            code = 'E_INTEGRITY'
        except psycopg.errors.UniqueViolation:
            code = 'E_CONFLICT'
        except (OSError, psycopg.OperationalError, psycopg.InterfaceError):
            code = 'E_DEPENDENCY'
        except (psycopg.Error, ValueError, TypeError, KeyError, RuntimeError, StopIteration):
            code = 'E_INTEGRITY'
        return {'version': VERSION, 'operation': op, 'ok': False, 'error': {'code': code}}, None

    @staticmethod
    def _chunks(frame):
        for offset in range(0, len(frame), 4096):
            yield frame[offset:offset + 4096]

    def _cap_live(self, capability, deadlines):
        _, row, offer = self._live(capability.credential, capability.params, capability.receiver, deadlines)
        require(row['version'] == 2 and row['state'] == 'release_claimed', 'E_STALE')
        claim = self.store.conn.execute('SELECT * FROM ra1_release_claims WHERE release_id=%s',
                                        (capability.release_id,)).fetchone()
        require(claim and claim['owner'] == row['owner'] and self.store.blobs.get(claim['request_ref']) == capability.frame
                and self._frame(row, offer) == capability.frame and claim['frame_sha256'] == sha(capability.frame)
                and claim['frame_bytes'] == len(capability.frame), 'E_INTEGRITY')
        return row, claim

    def _clock(self, deadlines):
        require(deadlines and self.store.conn.execute('SELECT %s>clock_timestamp() AS live',
            (min(deadlines),)).fetchone()['live'], 'E_STALE')

    def release_to_sink(self, capability):
        """No caller-selected sink/chunks. Subclass fault hooks are trusted test code only."""
        try:
            require(type(capability) is _Capability and capability in self._caps, 'E_DENIED')
            state = self._caps[capability]
            with state.lock:
                require(not state.used, 'E_UNRESOLVED')
                state.used = True  # Even zero-copy failure consumes the one stream right.
                sink = _FixedSink(len(state.frame), sha(state.frame))
                self._sinks[capability] = sink
                for index, chunk in enumerate(self._chunks(state.frame)):
                    try:
                        with self.store.unit() as (_, deadlines):
                            self._cap_live(state, deadlines)
                            self._last_read(deadlines)
                            offset = len(sink.buffer)
                            require(type(chunk) is bytes and chunk == state.frame[offset:offset + len(chunk)], 'E_INTEGRITY')
                            sink.accept(chunk)
                            self._clock(deadlines)
                            raise ReplayOnly(None)
                    except ReplayOnly:
                        pass
                    if self.observer is not None:
                        self.observer('chunk_finished:' + str(index))  # Outside DB mutex.
                # Natural iterator exhaustion is required; exact length alone never invokes.
                try:
                    with self.store.unit() as (_, deadlines):
                        row, claim = self._cap_live(state, deadlines)
                        self._last_read(deadlines)
                        received = sink.finish()
                        self._clock(deadlines)
                        raise ReplayOnly(None)
                except ReplayOnly:
                    pass
                if self.observer is not None:
                    self.observer('sink_finished')  # Crash here means unknown durable delivery, never rerun.
                payload = {'attempt': state.params['attempt_id'], 'release': state.release_id,
                    'ownerGeneration': row['owner'], 'offerDigest': row['offer_digest'], **received}
                receipt_id = secrets.token_hex(16)
                with self.store.unit(write=True) as (_, deadlines):
                    self._cap_live(state, deadlines)
                    require(sink.finished and sink.invocations == 1 and received['actualFrameBytes'] == claim['frame_bytes']
                            and received['actualFrameSha256'] == claim['frame_sha256'], 'E_INTEGRITY')
                    self.store.conn.execute('INSERT INTO ra1_sink_receipts VALUES(%s,%s,%s,%s,%s,%s,%s)',
                        (state.params['project'], state.params['run_id'], state.params['attempt_id'],
                         state.release_id, receipt_id, Jsonb(payload), digest(payload)))
                return {'ok': True, 'result': {'receipt_id': receipt_id, 'release_id': state.release_id,
                    'frameSha256': received['actualFrameSha256'], 'frameBytes': received['actualFrameBytes'], 'invocations': 1}}
        except (Error, Denied) as exc:
            code = exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except Rejected:
            code = 'E_INTEGRITY'
        except (OSError, psycopg.OperationalError, psycopg.InterfaceError):
            code = 'E_DEPENDENCY'
        except (psycopg.Error, ValueError, TypeError, KeyError, RuntimeError, StopIteration):
            code = 'E_INTEGRITY'
        return {'ok': False, 'error': {'code': code}}
