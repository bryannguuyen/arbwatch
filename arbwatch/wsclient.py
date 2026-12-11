"""A small WebSocket client (RFC 6455) on the standard library, for read-only price streams.

Only what the Kalshi and ProphetX streams need: a TLS connection (through an HTTPS
proxy when HTTPS_PROXY is set), text frames, ping/pong and close. Messages are size
capped, redirects are never followed and nothing is ever sent but our own JSON.
"""
import base64
import hashlib
import os
import socket
import ssl
import struct
import urllib.parse

MAX_MESSAGE = 4 * 1024 * 1024
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
TEXT, BINARY, CLOSE, PING, PONG, CONT = 0x1, 0x2, 0x8, 0x9, 0xA, 0x0


class WebSocketError(Exception):
    """Safe to print: never holds a key or a header value."""


def _proxy_for(host, environ=os.environ):
    raw = environ.get('HTTPS_PROXY') or environ.get('https_proxy')
    no_proxy = (environ.get('NO_PROXY') or environ.get('no_proxy') or '').split(',')
    if not raw or any(n.strip() and host.endswith(n.strip().lstrip('*')) for n in no_proxy):
        return None
    p = urllib.parse.urlsplit(raw if '://' in raw else 'http://' + raw)
    return p.hostname, p.port or 80, p.username, p.password


def _open_tcp(host, port, timeout, environ=os.environ):
    proxy = _proxy_for(host, environ)
    if proxy is None:
        return socket.create_connection((host, port), timeout=timeout)
    phost, pport, user, password = proxy
    sock = socket.create_connection((phost, pport), timeout=timeout)
    lines = [f'CONNECT {host}:{port} HTTP/1.1', f'Host: {host}:{port}']
    if user:
        token = base64.b64encode(f'{urllib.parse.unquote(user)}:{urllib.parse.unquote(password or "")}'.encode()).decode()
        lines.append('Proxy-Authorization: Basic ' + token)
    sock.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode())
    head, rest = _read_head(sock)
    if rest or not head.split(b' ', 2)[1:2] == [b'200']:
        sock.close()
        raise WebSocketError('proxy refused the connection')
    return sock


def _read_head(sock, limit=16384):
    data = b''
    while b'\r\n\r\n' not in data:
        chunk = sock.recv(1024)
        if not chunk:
            raise WebSocketError('connection closed during handshake')
        data += chunk
        if len(data) > limit:
            raise WebSocketError('handshake reply too large')
    head, _, rest = data.partition(b'\r\n\r\n')
    return head, rest  # rest: the first frames, when the server sends them right away.


def connect(url, headers=None, timeout=10, environ=os.environ, opener=None):
    """Open a wss:// connection. `opener(host, port, timeout)` replaces the network in tests."""
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ('wss', 'ws') or not p.hostname:
        raise WebSocketError('only ws:// and wss:// urls')
    port = p.port or (443 if p.scheme == 'wss' else 80)
    if opener is not None:
        sock = opener(p.hostname, port, timeout)
    else:
        sock = _open_tcp(p.hostname, port, timeout, environ)
        if p.scheme == 'wss':
            ctx = ssl.create_default_context(cafile=environ.get('SSL_CERT_FILE') or None)
            sock = ctx.wrap_socket(sock, server_hostname=p.hostname)
    key = base64.b64encode(os.urandom(16)).decode()
    path = (p.path or '/') + ('?' + p.query if p.query else '')
    lines = [f'GET {path} HTTP/1.1', f'Host: {p.hostname}', 'Upgrade: websocket',
             'Connection: Upgrade', f'Sec-WebSocket-Key: {key}', 'Sec-WebSocket-Version: 13']
    lines += [f'{k}: {v}' for k, v in (headers or {}).items()]
    try:
        sock.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode())
        raw, rest = _read_head(sock)
        head = raw.decode('latin-1').split('\r\n')
    except (OSError, UnicodeDecodeError) as exc:
        sock.close()
        raise WebSocketError(f'handshake failed ({type(exc).__name__})') from None
    status = head[0].split(' ')
    if len(status) < 2 or status[1] != '101':
        sock.close()
        raise WebSocketError('handshake refused: HTTP ' + (status[1] if len(status) > 1 else '?'))
    reply = {h.split(':', 1)[0].strip().lower(): h.split(':', 1)[1].strip() for h in head[1:] if ':' in h}
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    if reply.get('sec-websocket-accept') != accept:
        sock.close()
        raise WebSocketError('handshake accept key mismatch')
    return WebSocket(sock, rest)


def frame(opcode, payload: bytes, mask=True) -> bytes:
    head = bytes([0x80 | opcode])
    n = len(payload)
    bit = 0x80 if mask else 0
    if n < 126:
        head += bytes([bit | n])
    elif n < 1 << 16:
        head += bytes([bit | 126]) + struct.pack('!H', n)
    else:
        head += bytes([bit | 127]) + struct.pack('!Q', n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


class WebSocket:
    def __init__(self, sock, buffered=b''):
        self.sock = sock
        self.buf = buffered
        self.parts = []  # Fragments of a message still arriving.
        self.closed = False

    def settimeout(self, seconds):
        self.sock.settimeout(seconds)

    def send_text(self, text: str):
        self._send(TEXT, text.encode('utf-8'))

    def ping(self, data=b''):
        self._send(PING, data)

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self._send(CLOSE, struct.pack('!H', 1000))
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass

    def _send(self, opcode, payload):
        self.sock.sendall(frame(opcode, payload))

    def _parse(self):
        """One whole frame from the buffer, or None. Nothing is consumed until a frame is
        complete, so a read timeout never loses half a frame."""
        b = self.buf
        if len(b) < 2:
            return None
        fin, opcode, masked, n, pos = b[0] & 0x80, b[0] & 0x0F, b[1] & 0x80, b[1] & 0x7F, 2
        if n == 126:
            if len(b) < 4:
                return None
            n, pos = struct.unpack('!H', b[2:4])[0], 4
        elif n == 127:
            if len(b) < 10:
                return None
            n, pos = struct.unpack('!Q', b[2:10])[0], 10
        if n > MAX_MESSAGE:
            raise WebSocketError('frame too large')
        key = None
        if masked:
            if len(b) < pos + 4:
                return None
            key, pos = b[pos:pos + 4], pos + 4
        if len(b) < pos + n:
            return None
        data, self.buf = b[pos:pos + n], b[pos + n:]
        if key:
            data = bytes(x ^ key[i % 4] for i, x in enumerate(data))
        return bool(fin), opcode, data

    def _frame(self):
        while True:
            got = self._parse()
            if got is not None:
                return got
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WebSocketError('connection closed')
            self.buf += chunk

    def recv(self):
        """Next ('text'|'pong', str) message. Answers pings itself; a close raises.
        A socket timeout raises TimeoutError (socket.timeout) so callers can ping."""
        while True:
            fin, opcode, data = self._frame()
            if opcode == PING:
                self._send(PONG, data)
                continue
            if opcode == PONG:
                return 'pong', ''
            if opcode == CLOSE:
                self.closed = True
                raise WebSocketError('server closed the stream')
            if opcode in (TEXT, BINARY) and not self.parts:
                self.parts = [data]
            elif opcode == CONT and self.parts:
                self.parts.append(data)
            else:
                raise WebSocketError('unexpected frame')
            if sum(map(len, self.parts)) > MAX_MESSAGE:
                raise WebSocketError('message too large')
            if fin:
                whole, self.parts = b''.join(self.parts), []
                try:
                    return 'text', whole.decode('utf-8')
                except UnicodeDecodeError:
                    raise WebSocketError('message is not UTF-8') from None
