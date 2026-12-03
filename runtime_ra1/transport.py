"""Explicit RA1 loopback TLS routes and guarded chunked completion."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Lock, Event, local, get_ident, Timer, current_thread
import re
import socket
import socketserver
import ssl
import time
from runtime_candidate import transport as base
from runtime_candidate.common import Error, canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Denied, psycopg
from .read_delivery import ReadApplication, VERSION as READ_VERSION, decode as read_decode
from .wire import VERSION as AUTH_VERSION, decode as authority_decode

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'ra1-loopback-tls-1.0.0'
PINS = ('runtime_ra1/read_storage.py', 'runtime_ra1/read_schema.sql',
        'runtime_ra1/read_compatibility.json', 'runtime_ra1/read_delivery.py',
        'runtime_candidate/transport.py', 'runtime_ra1/transport.py',
        'runtime_ra1/transport_client.py')
AUTHORITY_OPS = frozenset(('gateway_revoke', 'policy_set', 'reasoning_admit',
    'reasoning_release_claim', 'reasoning_record', 'reasoning_account', 'reasoning_candidate_read',
    'reasoning_worker_receipt', 'reasoning_read'))
READ_OPS = frozenset(('report_read', 'source_read', 'report_export'))
OWNER_LOCK = Lock()
PAYLOAD_COPY = 4088  # Hex prefix + CRLF + this payload + CRLF <=4096 plaintext TLS bytes.


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'transport_compatibility.json').read_bytes())
        require(type(value) is dict and set(value) == {'version', 'files'}
            and value['version'] == VERSION and type(value['files']) is dict
            and set(value['files']) == set(PINS), 'E_DEPENDENCY')
        for name, pin in value['files'].items():
            require(type(pin) is str and re.fullmatch('[a-f0-9]{64}', pin)
                and sha((ROOT / name).read_bytes()) == pin, 'E_DEPENDENCY')
        return value
    except (OSError,ValueError,TypeError,KeyError):
        raise Error('E_DEPENDENCY') from None

class Runtime:
    """Operator-owned app and volatile original channels, never chosen by a request."""
    def __init__(self, app):
        require(isinstance(app, ReadApplication), 'E_VERSION')
        self.app = app
        self.channels = {}
        self.outcomes = []
        self.lock = Lock()
        self.stopping = Event()
        self.local = local()
        self.unit_gate = Lock()
        self.unit_owner = None
        with OWNER_LOCK:
            require(not hasattr(app,'_tls_owner'),'E_CONFLICT')
            self.original_unit=app.store.unit;app._tls_owner=self;app.store.unit=self.unit

    @contextmanager
    def unit(self, *args, **kwargs):
        require(self.unit_owner != get_ident(), 'E_INTEGRITY')
        def eligible():
            require(not self.stopping.is_set() and time.monotonic() < getattr(self.local,'deadline',float('inf')), 'E_DEPENDENCY')
        while True:
            eligible()
            if self.unit_gate.acquire(timeout=0.1):break
        self.unit_owner = get_ident()
        try:
            eligible()
            with self.original_unit(*args, **kwargs) as value:
                yield value
                eligible()
        finally:
            self.unit_owner = None
            self.unit_gate.release()

    def detach(self):
        with OWNER_LOCK:
            if getattr(self.app,'_tls_owner',None) is self:
                require(self.unit_owner is None,'E_DEPENDENCY')
                self.app.store.unit=self.original_unit;del self.app._tls_owner

    def note(self, profile, operation, outcome, accepted):
        with self.lock:
            self.outcomes.append({'profile': profile, 'operation': operation,
                'outcome': outcome, 'acceptedPayloadBytes': accepted})
            if len(self.outcomes) > 128:self.outcomes.pop(0)

    @staticmethod
    def key(token, p):
        require(type(token) is str, 'E_AUTH')
        return sha(token.encode()), p['project'], p['run_id'], p['attempt_id']

    def channel(self, token, p, *, create=False):
        key = self.key(token, p)
        if create:
            with self.app.store.unit() as (_, deadlines):
                self.app.authority._gateway(token, p['project'], deadlines)
                self.app.store.run(p['project'], p['run_id'])
                existing=self.app.conn.execute('SELECT 1 FROM ra1_attempts WHERE project=%s AND run_id=%s',(p['project'],p['run_id'])).fetchone()
                self.app.authority._last_read(deadlines)
        with self.lock:
            state = self.channels.get(key)
            if state is None and create and not existing:
                require(len(self.channels) < 128, 'E_BUDGET')
                state = {'receiver': self.app.authority.new_receiver(), 'cap': None, 'lock': Lock()}
                self.channels[key] = state
            return state

    def _retire_rejected(self, key, state):
        try:
            with self.app.store.unit():
                row = self.app.conn.execute('SELECT owner FROM ra1_attempts WHERE project=%s AND run_id=%s',(key[1],key[2])).fetchone()
                owner = self.app.authority._receivers.get(state['receiver'])
                retained = row and row['owner'] == owner
            if retained:return
        except (Error,Denied,OSError,psycopg.Error):
            return  # Uncertain witness/commit keeps the original volatile owner, never guessed rollback.
        with self.lock:
            if self.channels.get(key) is state and state['cap'] is None:
                del self.channels[key]
                self.app.authority._receivers.pop(state['receiver'],None)

    def authority(self, token, raw):
        request = authority_decode(raw)
        op, p = request['operation'], request['params']
        if op == 'reasoning_admit':
            state = self.channel(token,p,create=True)
            if state is None:return self.app.authority.dispatch_authority(token,raw,receiver=None)
            key = self.key(token,p)
            with state['lock']:
                with self.lock:require(self.channels.get(key) is state,'E_STALE')
                try:return self.app.authority.dispatch_authority(token,raw,receiver=state['receiver'])
                finally:self._retire_rejected(key,state)
        if op == 'reasoning_release_claim':
            state = self.channel(token,p)
            if state is None:
                result,cap=self.app.authority.claim_driver(token,raw,receiver=None)
                require(cap is None,'E_UNRESOLVED');return result
            with state['lock']:
                with self.lock:require(self.channels.get(self.key(token,p)) is state,'E_UNRESOLVED')
                result,cap=self.app.authority.claim_driver(token,raw,receiver=state['receiver'])
                if cap is not None:
                    require(state['cap'] is None,'E_UNRESOLVED');state['cap']=cap
                return result
        if op in ('reasoning_record','reasoning_account'):
            state=self.channel(token,p)
            return self.app.authority.dispatch_authority(token,raw,channel=None if state is None else state['cap'])
        return self.app.authority.dispatch_authority(token,raw)

    # These host-only controls are intentionally absent from route dispatch.
    def operator_enroll_gateway(self, admin, params):
        return self.app.authority.dispatch_authority(admin,canonical({'version':AUTH_VERSION,'operation':'gateway_enroll','params':params}))

    def operator_release(self, gateway, p):
        state = self.channel(gateway, p)
        require(state and state['cap'] is not None, 'E_UNRESOLVED')
        return self.app.authority.release_to_sink(state['cap'])

    def operator_response(self, admin, gateway, p, event):
        state = self.channel(gateway, p)
        require(state and state['cap'] is not None, 'E_UNRESOLVED')
        enrollment = self.app.authority.operator_enroll_response(admin, state['cap'], event)
        return self.app.authority.register_response(state['cap'], enrollment)

    def operator_usage(self, admin, gateway, p, counts):
        state = self.channel(gateway, p)
        require(state and state['cap'] is not None, 'E_UNRESOLVED')
        enrollment = self.app.authority.operator_enroll_usage(admin, state['cap'], counts)
        return self.app.authority.register_usage(state['cap'], enrollment)

    def candidate(self, token, raw):
        p = authority_decode(raw)['params']
        with self.app.store.unit(token, kind='assessor', project=p['project']) as (actor, deadlines):
            frame, _ = self.app.authority._assessor_packet(actor, p, deadlines)
            self.app.authority._last_read(deadlines)
        return frame

    @contextmanager
    def candidate_release(self, token, raw, frame):
        p = authority_decode(raw)['params']
        with self.app.store.unit(token, kind='assessor', project=p['project']) as (actor, deadlines):
            current, _ = self.app.authority._assessor_packet(actor, p, deadlines)
            require(current == frame, 'E_STALE')
            self.app.authority._last_read(deadlines)
            yield
            self.app.authority._last_read(deadlines)


    @contextmanager
    def metadata_release(self,token,raw,frame):
        request=authority_decode(raw);op=request['operation'];p=request['params']
        require(op in ('reasoning_read','reasoning_worker_receipt'),'E_DENIED')
        options={'kind':'worker','project':p['project']} if op=='reasoning_worker_receipt' else {}
        credential=token if options else None
        with self.app.store.unit(credential,**options) as (actor,deadlines):
            result=(self.app.authority._worker_receipt(actor,p,deadlines) if options
                else self.app.authority._read(token,p,deadlines))
            require(canonical({'version':AUTH_VERSION,'operation':op,'ok':True,'result':result})==frame,'E_STALE')
            self.app.authority._last_read(deadlines)
            yield
            self.app.authority._last_read(deadlines)


class _Request(base._Request):
    timeout = 2  # StreamRequestHandler.setup otherwise reinstates the frozen 10s timeout.
    def setup(self):
        original=self.request;wrapped=None
        try:
            original.settimeout(3)
            wrapped=self.server.tls.wrap_socket(original,server_side=True,do_handshake_on_connect=False)
            self.server.track_tls(original,wrapped);wrapped.settimeout(3);wrapped.do_handshake()
            self.request=wrapped
            socketserver.StreamRequestHandler.setup(self)
        except BaseException:
            if wrapped is not None:wrapped.close()
            raise

    def handle(self):
        self.marker_attempted = False
        self.marker_sent = False
        self.payload_count = 0
        try:
            self.response_started = False
            self.profile = None
            self.operation = None
            try:
                self.process()
                return
            except (Error, Denied) as exc:
                code = exc.code if exc.code in base.STATUS else 'E_INTERNAL'
            except Exception:
                code = 'E_INTERNAL'
            if not self.response_started:
                if self.profile is not None:
                    version = READ_VERSION if self.profile == 'read' else AUTH_VERSION
                    envelope = {'version': version, 'operation': self.operation, 'ok': False, 'error': {'code': code}}
                    self.chunked(base.STATUS[code], canonical(envelope), lambda: nullcontext())
                else:
                    self.send(base.STATUS[code], base.JSON_TYPE, [canonical({'error': code})])
        finally:
            if self.response_started and self.profile is not None:
                outcome = 'marker_sent' if self.marker_sent else 'terminal_unknown' if self.marker_attempted else 'incomplete'
                self.server.runtime.note(self.profile,self.operation,outcome,self.payload_count)

    def notify(self, stage):
        if self.server.observer is not None:
            self.server.observer(stage)  # Trusted fault facility; no request fields or plaintext.

    def write_tls(self, data):
        require(type(data) is bytes and 0 < len(data) <= 4096, 'E_INTERNAL')
        self.request.sendall(data)  # Unbuffered plaintext TLS send inside the release unit.

    def chunked(self, status, frame, guard):
        require(type(frame) is bytes and 0 < len(frame) <= 65536, 'E_BUDGET')
        head = (f'HTTP/1.1 {status} {base.HTTPStatus(status).phrase}\r\n'
            'Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n'
            'Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n').encode('ascii')
        emitted = bytearray()
        self.notify('tls_pre_headers')
        with guard():
            self.response_started = True
            self.write_tls(head)
        self.notify('tls_headers_written')
        for index, offset in enumerate(range(0, len(frame), PAYLOAD_COPY)):
            payload = frame[offset:offset + PAYLOAD_COPY]
            packet = f'{len(payload):x}\r\n'.encode('ascii') + payload + b'\r\n'
            with guard():
                self.write_tls(packet)
                emitted.extend(payload)
                self.payload_count = len(emitted)
            self.notify('tls_body_written:' + str(index))
        # Linearization: all protected body writes and final current proof succeeded.
        with guard():
            require(bytes(emitted) == frame, 'E_INTEGRITY')
        self.notify('tls_eof_proven')
        # The marker acknowledges that prior proof; it is not another protected body.
        # Fresh pre-marker authorization orders revoke-before-marker. Once sent, a
        # later local failure cannot retract it or establish what the peer received.
        with guard():
            self.marker_attempted = True
            self.write_tls(b'0\r\n\r\n')
        self.marker_sent = True
        self.notify('tls_marker_written')

    def process(self):
        line = self.rfile.readline(4097)
        match = re.fullmatch(rb'([A-Z]+) ([!-~]+) HTTP/1\.1\r\n', line)
        require(len(line) <= 4096 and match)
        method, target = (v.decode('ascii') for v in match.groups())
        if target.startswith('/ra1-read/v1/'):
            self.profile = 'read'
            candidate = target[len('/ra1-read/v1/'):]
            self.operation = candidate if candidate in READ_OPS else None
        elif target.startswith('/ra1-authority/v1/'):
            self.profile = 'authority'
            candidate = target[len('/ra1-authority/v1/'):]
            self.operation = candidate if candidate in AUTHORITY_OPS else None
        headers = base._headers(self.rfile)
        require(headers.get('host') == self.server.authority)
        require(not headers.keys() & {'transfer-encoding', 'content-encoding', 'expect', 'trailer',
            'cookie', 'origin', 'upgrade', 'proxy-authorization'})
        require(method in ('POST', 'GET'), 'E_METHOD')
        if method == 'POST':
            length = headers.get('content-length', '')
            require(re.fullmatch(r'0|[1-9][0-9]{0,18}', length))
            require(int(length) <= (65536 if self.profile else base.MAX_BYTES), 'E_SIZE')
            raw = self.rfile.read(int(length))
            require(len(raw) == int(length))
            require(headers.get('content-type', '').lower() in (base.JSON_TYPE, base.JSON_TYPE + '; charset=utf-8'), 'E_MEDIA')
            require('last-event-id' not in headers)
            if self.profile:
                require(self.operation is not None, 'E_ROUTE')
                token = base._token('report_read', headers)
                parsed = read_decode(raw) if self.profile == 'read' else authority_decode(raw)
                require(parsed['operation'] == self.operation, 'E_INPUT')
                app = self.server.runtime.app
                if self.profile == 'read':
                    envelope = app._buffer(token, parsed)
                    frame = canonical(envelope) + b'\n'
                    guard = lambda: app.read_release_unit(token, raw, envelope)
                elif self.operation == 'reasoning_candidate_read':
                    frame=self.server.runtime.candidate(token,raw)
                    guard=lambda:self.server.runtime.candidate_release(token,raw,frame)
                else:
                    envelope = self.server.runtime.authority(token, raw)
                    require(type(envelope) is dict, 'E_INTERNAL')
                    status = 200 if envelope.get('ok') is True else base.STATUS.get(envelope.get('error', {}).get('code'), 500)
                    frame=canonical(envelope)
                    guard=(lambda:self.server.runtime.metadata_release(token,raw,frame)) if status==200 and self.operation in ('reasoning_read','reasoning_worker_receipt') else (lambda:nullcontext())
                    self.chunked(status,frame,guard)
                    return
                self.chunked(200, frame, guard)
                return
            require(target.startswith('/v1/'), 'E_ROUTE')
            operation = target[4:]
            require(operation in base.OPERATIONS, 'E_ROUTE')
            body = strict_json(raw)
            require(type(body) is dict)
            token = base._token(operation, headers)
        else:
            require(self.profile is None, 'E_METHOD')
            operation = 'events'
            body = base._event_request(target, headers)
            token = base._token(operation, headers)
        # One operator-owned app survives requests; only server_close closes it.
        app = self.server.runtime.app
        with base._application_boundary():
            result = app.dispatch(operation, token, body)
            require(type(result) is dict, 'E_INTERNAL')
            protected = operation in base.PROTECTED_READS
            if method == 'GET':
                media, parts = base.SSE_TYPE, base._sse(result, body['after'])
            else:
                media, parts = base.JSON_TYPE, [canonical(result)]
                require(len(parts[0]) <= (base.ORDINARY_LIMIT if protected else base.MAX_BYTES), 'E_BUDGET')
            status = 202 if operation in base.ACCEPTED_COMMANDS else 200
            if status == 202:
                require(result.get('accepted') is True, 'E_INTERNAL')
            self.send(status, media, parts,
                (lambda: app.release_unit(operation, token, body, result)) if protected else nullcontext)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = False
    block_on_close = False

    def __init__(self,*args,**kwargs):
        self.active_lock=Lock();self.active={};self.handlers=set();self.app_closed=False
        super().__init__(*args,**kwargs)

    def handle_error(self,request,client_address):pass

    def verify_request(self,request,client_address):
        with self.active_lock:
            if self.runtime.stopping.is_set() or len(self.active)>=16:return False
            self.active[request]=request
        return True

    def track_tls(self,original,wrapped):
        with self.active_lock:
            require(not self.runtime.stopping.is_set(),'E_DEPENDENCY')
            self.active[original]=wrapped

    def interrupt(self,original):
        with self.active_lock:peer=self.active.get(original)
        if peer is not None:
            try:peer.shutdown(socket.SHUT_RDWR)
            except OSError:pass
            peer.close()

    def process_request_thread(self,request,client_address):
        thread=current_thread();timer=Timer(30,self.interrupt,args=(request,));timer.daemon=True
        with self.active_lock:self.handlers.add(thread)
        self.runtime.local.deadline=time.monotonic()+30;timer.start()
        try:
            if not self.runtime.stopping.is_set():super().process_request_thread(request,client_address)
            else:self.shutdown_request(request)
        finally:
            timer.cancel()
            with self.active_lock:
                self.active.pop(request,None);self.handlers.discard(thread)

    def server_close(self):
        if not hasattr(self,'runtime'):
            socketserver.TCPServer.server_close(self);return
        deadline=time.monotonic()+5
        self.runtime.stopping.set()
        socketserver.TCPServer.server_close(self)
        with self.active_lock:peers=list(self.active)
        for peer in peers:self.interrupt(peer)
        try:self.runtime.app.conn.cancel_safe(timeout=max(0.01,min(2,deadline-time.monotonic())))
        except (psycopg.Error,OSError):pass
        while True:
            with self.active_lock:threads=list(self.handlers);active=bool(self.active)
            if not active and self.runtime.unit_owner is None:break
            if time.monotonic()>=deadline:raise Error('E_DEPENDENCY')
            for thread in threads:thread.join(timeout=0.05)
            if not threads:time.sleep(0.01)
        if not self.app_closed:
            self.runtime.detach();self.runtime.app.close();self.app_closed=True


class _IPv6Server(_Server):
    address_family = socket.AF_INET6


def serve(app, certificate_path, key_path, *, host='127.0.0.1', port=0, observer=None):
    compatibility()
    require(isinstance(app,ReadApplication),'E_VERSION')
    from psycopg._capabilities import capabilities
    require(capabilities.has_cancel_safe(),'E_DEPENDENCY')  # Never use the blocking old-libpq fallback.
    with OWNER_LOCK:require(not hasattr(app,'_tls_owner'),'E_CONFLICT')
    address=base._address(host)
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.minimum_version=ssl.TLSVersion.TLSv1_2
    try:tls.load_cert_chain(certificate_path,key_path)
    except (OSError,ssl.SSLError):raise Error('E_DEPENDENCY') from None
    with app.store.unit():pass
    runtime=Runtime(app)
    cls=_Server if address.version==4 else _IPv6Server
    try:server=cls((str(address),port),_Request)
    except OSError:
        runtime.detach();raise Error('E_DEPENDENCY') from None
    except BaseException:
        runtime.detach();raise
    server.runtime,server.tls,server.observer=runtime,tls,observer
    hostname=str(address) if address.version==4 else '['+str(address)+']'
    server.authority=hostname+':'+str(server.server_address[1])
    return server
