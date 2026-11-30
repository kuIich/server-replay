"""A small WebSocket client on asyncio, standard library only: just what recorder.py needs from the
`websockets` package (read text and binary messages from a ws:// address), so that the recorder can run where
that package is not installed.

    async with miniws.connect('ws://127.0.0.1:8772/api/race-control') as ws:
        async for message in ws: ...           # or: message = await ws.recv()

No TLS, no compression, no sending of messages (pings are answered). A closed connection ends the `async
for`; recv() raises ConnectionClosed.
"""
import asyncio
import base64
import os
import struct
import urllib.parse

__version__ = 'miniws'


class ConnectionClosed(Exception):
    pass


class Connection:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.closed = False

    def _send(self, opcode, payload=b''):
        mask = os.urandom(4)
        head = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack('>H', n)
        else:
            head += bytes([0x80 | 127]) + struct.pack('>Q', n)
        self.writer.write(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    async def recv(self):
        """The next message: str for a text message, bytes for a binary one."""
        parts, kind = [], None
        while True:
            if self.closed:
                raise ConnectionClosed()
            try:
                b0, b1 = await self.reader.readexactly(2)
                n = b1 & 0x7F
                if n == 126:
                    n = struct.unpack('>H', await self.reader.readexactly(2))[0]
                elif n == 127:
                    n = struct.unpack('>Q', await self.reader.readexactly(8))[0]
                mask = await self.reader.readexactly(4) if b1 & 0x80 else None
                data = await self.reader.readexactly(n)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                raise ConnectionClosed()
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            opcode = b0 & 0x0F
            if opcode == 8:                     # close
                self.closed = True
                try:
                    self._send(8, data[:2])
                except (ConnectionError, OSError, RuntimeError):
                    pass
                raise ConnectionClosed()
            if opcode == 9:                     # ping
                self._send(10, data)
                continue
            if opcode == 10:                    # pong
                continue
            if opcode in (1, 2):
                parts, kind = [data], opcode
            elif opcode == 0 and kind is not None:
                parts.append(data)
            else:
                continue
            if b0 & 0x80:                       # final fragment
                whole = b''.join(parts)
                return whole.decode('utf8', 'replace') if kind == 1 else whole

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except ConnectionClosed:
            raise StopAsyncIteration

    async def close(self):
        if not self.closed:
            self.closed = True
            try:
                self._send(8, struct.pack('>H', 1000))
                await asyncio.wait_for(self.writer.drain(), 0.5)
            except (asyncio.TimeoutError, ConnectionError, OSError, RuntimeError):
                pass
        try:
            self.writer.close()
        except (OSError, RuntimeError):
            pass


class connect:
    """`async with connect(url) as ws`. Options of the websockets package are accepted; only open_timeout is
    used."""

    def __init__(self, url, open_timeout=10, **_ignored):
        self.url, self.open_timeout = url, open_timeout
        self.ws = None

    async def _open(self):
        u = urllib.parse.urlsplit(self.url)
        if u.scheme != 'ws':
            raise ValueError('only ws:// addresses: %s' % self.url)
        reader, writer = await asyncio.open_connection(u.hostname, u.port or 80, limit=1 << 20)
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            path = (u.path or '/') + ('?' + u.query if u.query else '')
            writer.write(('GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                          'Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n' % (path, u.netloc, key)).encode())
            head = await reader.readuntil(b'\r\n\r\n')
            status = head.split(b'\r\n', 1)[0].split(b' ')
            if len(status) < 2 or status[1] != b'101':
                raise ConnectionError('no WebSocket at %s: %s' % (self.url, head.split(b'\r\n', 1)[0].decode('latin-1')))
        except BaseException:
            writer.close()
            raise
        return Connection(reader, writer)

    async def __aenter__(self):
        self.ws = await asyncio.wait_for(self._open(), self.open_timeout)
        return self.ws

    async def __aexit__(self, *exc):
        await self.ws.close()
