"""The demo's only way out to the internet: a tiny HTTP CONNECT proxy on 127.0.0.1.

The demo's Chromium (every frame, worker and socket) and its no-browser lookups (every redirect) all go
through it. For each CONNECT it:
- takes port 443 only, and refuses plain-HTTP proxying (absolute-form GET etc.);
- resolves the name itself and refuses unless every address is public (netguard.resolve_public);
- connects to the exact address it checked, so a second DNS answer can't point somewhere else.
TLS stays end to end (no interception). Blocked attempts are counted by host name only.
"""

import asyncio
import contextlib
import logging

from everything_checkout.guard.netguard import Unsafe, resolve_public

log = logging.getLogger(__name__)
HEAD_LIMIT = 16_384


class GuardProxy:
    def __init__(self, resolver=None, max_connections: int = 256, connect_timeout: float = 10.0):
        self.resolver = resolver
        self.connect_timeout = connect_timeout
        self._slots = asyncio.Semaphore(max_connections)
        self._server: asyncio.base_events.Server | None = None
        self.port = 0
        self.refused: list[str] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=HEAD_LIMIT)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    def _refuse(self, why: str) -> None:
        self.refused.append(why)
        del self.refused[:-100]

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream_writer = None
        async with self._slots:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
                method, target, *_ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
                if method.upper() != "CONNECT":
                    self._refuse(f"{method} (not CONNECT)")
                    return await self._answer(writer, 403)
                host, _, port = target.rpartition(":")
                host = host.strip("[]").lower()
                if port != "443":
                    self._refuse(f"{host}:{port}")
                    return await self._answer(writer, 403)
                try:
                    addresses = await asyncio.to_thread(resolve_public, host, 443, self.resolver)
                except Unsafe:
                    self._refuse(host)
                    log.info("proxy refused %s", host)
                    return await self._answer(writer, 403)
                upstream_reader = None
                for address in addresses:
                    with contextlib.suppress(OSError, TimeoutError):
                        upstream_reader, upstream_writer = await asyncio.wait_for(
                            asyncio.open_connection(address, 443), self.connect_timeout
                        )
                        break
                if upstream_reader is None:
                    return await self._answer(writer, 502)
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(self._pipe(reader, upstream_writer), self._pipe(upstream_reader, writer))
            except (
                asyncio.IncompleteReadError,
                asyncio.LimitOverrunError,
                TimeoutError,
                ValueError,
                OSError,
            ):
                with contextlib.suppress(Exception):
                    await self._answer(writer, 400)
            finally:
                for w in (writer, upstream_writer):
                    if w is not None:
                        with contextlib.suppress(Exception):
                            w.close()

    @staticmethod
    async def _answer(writer: asyncio.StreamWriter, status: int) -> None:
        reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}[status]
        writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        with contextlib.suppress(Exception):
            await writer.drain()

    @staticmethod
    async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
        try:
            while chunk := await source.read(65536):
                sink.write(chunk)
                await sink.drain()
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                sink.close()
