"""Asyncio implementation of the Dahua Port 37777 NetSDK DVR2 (0xa0) + JSON-RPC (0xf6) protocol."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import struct
from collections.abc import Callable
from functools import partial
from typing import Any
from weakref import WeakKeyDictionary

from .exceptions import DahuaAuthError, DahuaConnectionError, DahuaRpcError
from .models import CameraEvent

_LOGGER = logging.getLogger(__name__)

CHARSET_BASE62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
HEADER_LEN = 32
CMD_LOGIN_REQ = 0xA0
CMD_LOGIN_RESP = 0xB0
CMD_JSON_RPC = 0xF6
# Configuration tables and recording indexes may span several wire frames.
MAX_LOGIN_BYTES = 64 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_BUFFERED_BYTES = 16 * 1024 * 1024
MAX_PARTIAL_MESSAGES = 16
MAX_ASYNC_CALLBACKS = 32

# Runtime and configuration-flow clients share their endpoint's operation lock.
# An abandoned exchange can outlive that operation, including on another socket.
_WIRE_LOCKS: WeakKeyDictionary[asyncio.Lock, asyncio.Lock] = WeakKeyDictionary()


class CompletedDuringCancellation(asyncio.CancelledError):
    """A cancelled resource acquisition returned a reply its owner must consume."""

    def __init__(self, response: dict[str, Any]) -> None:
        super().__init__()
        self.response = response


def _needs_prompt_stop(method: str, params: Any) -> bool:
    """These activations have a shorter physical stop deadline than an RPC."""
    if method == "ptz.start" and isinstance(params, dict):
        return params.get("code") in ("Left", "Right", "Up", "Down", "ZoomTele", "ZoomWide")
    return method == "CoaxialControlIO.control" and params == {
        "channel": 0, "info": [{"Type": 2, "IO": 1, "TriggerMode": 2}],
    }


async def _settle(task: asyncio.Task) -> bool:
    """Wait through repeated caller cancellations and report any interruption."""
    interrupted = False
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError:
            interrupted = True
    return interrupted


async def _wait_closed(writer: asyncio.StreamWriter, timeout: float) -> None:
    try:
        await asyncio.wait_for(writer.wait_closed(), timeout)
    except (OSError, TimeoutError):
        writer.transport.abort()
    except asyncio.CancelledError:
        writer.transport.abort()
        raise


def dh_superencipherment(password: str) -> str:
    """Compute Dahua's 8-character Base62 'Superencipherment' password hash.

    Reconstructed from `DH_Superencipherment` in `libdhnetsdk.so` / `libnetsdk.so`:
    1. Compute 16-byte raw MD5 digest of the UTF-8 password.
    2. For each of the 8 byte-pairs (2*i, 2*i+1), take `(b0 + b1) % 62`
       and index into `0-9A-Za-z`.
    """
    md5_bytes = hashlib.md5(password.encode("utf-8")).digest()
    return "".join(
        CHARSET_BASE62[(md5_bytes[2 * i] + md5_bytes[2 * i + 1]) % 62]
        for i in range(8)
    )


def md5_hex_upper(value: str) -> str:
    """Return uppercase 32-character hexadecimal MD5 digest of `value`."""
    return hashlib.md5(value.encode("utf-8")).hexdigest().upper()


def compute_dvr2_digest(
    username: str,
    password: str,
    realm: str,
    random_challenge: str,
) -> str:
    """Compute the 64-character dual digest token (`H1 + H2`) for Step 2 login.

    - `A1 = MD5_UPPER(f"{username}:{realm}:{password}")`
    - `H1 = MD5_UPPER(f"{username}:{random_challenge}:{A1}")`
    - `dh_pwd = dh_superencipherment(password)`
    - `H2 = MD5_UPPER(f"{username}:{random_challenge}:{dh_pwd}")`
    - Token sent in `ext2` is `f"{username}&&{H1}{H2}"`.
    """
    a1 = md5_hex_upper(f"{username}:{realm}:{password}")
    h1 = md5_hex_upper(f"{username}:{random_challenge}:{a1}")
    dh_pwd = dh_superencipherment(password)
    h2 = md5_hex_upper(f"{username}:{random_challenge}:{dh_pwd}")
    return f"{h1}{h2}"


def build_step1_challenge_packet() -> bytes:
    """Construct the 32-byte Step 1 `0xa0` Digest challenge request packet."""
    pkt = bytearray(HEADER_LEN)
    pkt[0:4] = b"\xa0\x05\x00\x60"
    pkt[24:32] = b"\x01\x02\x00\x01\x3c\x00\xa1\xaa"
    return bytes(pkt)


def parse_step1_challenge_response(packet: bytes) -> tuple[str, str]:
    """Parse `Realm` and `Random` challenge strings from a Step 1 `0xb0` response."""
    if len(packet) < HEADER_LEN or packet[0] != CMD_LOGIN_RESP:
        raise DahuaAuthError("Unexpected login challenge header")
    ext_text = packet[HEADER_LEN:].decode("utf-8", errors="replace")
    realm = ""
    random_challenge = ""
    for line in ext_text.splitlines():
        if line.startswith("Realm:"):
            realm = line.split(":", 1)[1].strip()
        elif line.startswith("Random:"):
            random_challenge = line.split(":", 1)[1].strip()
    if not realm or not random_challenge:
        raise DahuaAuthError("Incomplete login challenge")
    return realm, random_challenge


def build_step2_login_packet(username: str, digest_token: str) -> bytes:
    """Construct the Step 2 `0xa0` Digest login request packet (`header + ext2`)."""
    ext2 = f"{username}&&{digest_token}".encode("utf-8")
    pkt = bytearray(HEADER_LEN)
    pkt[0:4] = b"\xa0\x05\x00\x60"
    struct.pack_into("<I", pkt, 4, len(ext2))
    pkt[24:32] = b"\x01\x02\x00\x08\x00\x00\xa1\xaa"
    return bytes(pkt) + ext2


def build_f6_rpc_packet(
    session_id: int,
    req_id: int,
    payload: dict[str, Any],
) -> bytes:
    """Construct a `0xf6` JSON-RPC request frame on the main NetSDK connection.

    Reconstructed from `sendJsonPacket_dvr2` in `libdhnetsdk.so`:
    - On the main connection (`subconn_id == -1`), no 4-byte prefix precedes the JSON.
    - `hdr[0] = 0xf6`
    - `hdr[4:8] = uint32_le(len(json_bytes))`
    - `hdr[8:12] = uint32_le(req_id)`
    - `hdr[16:20] = uint32_le(len(json_bytes))`
    - `hdr[24:28] = uint32_le(session_id)`
    """
    json_bytes = (
        json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n\x00"
    )
    hdr = bytearray(HEADER_LEN)
    hdr[0] = CMD_JSON_RPC
    struct.pack_into("<I", hdr, 4, len(json_bytes))
    struct.pack_into("<I", hdr, 8, req_id)
    struct.pack_into("<I", hdr, 16, len(json_bytes))
    struct.pack_into("<I", hdr, 24, session_id)
    return bytes(hdr) + json_bytes


class DahuaNetSdkProtocolClient:
    """Low-level async client for Port 37777 DVR2 Login + JSON-RPC (`0xf6`)."""

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 37777,
        timeout: float = 8.0,
        *,
        operation_lock: asyncio.Lock | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._session_id: int = 0
        self._seq_id: int = 1
        self._operation_lock = operation_lock if operation_lock is not None else asyncio.Lock()
        self._request_lock = _WIRE_LOCKS.setdefault(self._operation_lock, asyncio.Lock())
        self._exchanges: set[asyncio.Task] = set()
        self._connect_lock = asyncio.Lock()
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._event_callbacks: list[Callable[[CameraEvent], Any]] = []
        self._disconnect_callbacks: list[Callable[[], None]] = []
        self._notified_generation = -1
        self._attached_sid: int | None = None
        self._callback_tasks: set[asyncio.Task] = set()
        self.connection_generation = 0

    @property
    def session_id(self) -> int:
        return self._session_id

    @property
    def connected(self) -> bool:
        return (
            self._writer is not None
            and not self._writer.is_closing()
            and self._session_id != 0
        )

    @property
    def is_connected(self) -> bool:
        return self.connected

    def register_event_callback(
        self, callback: Callable[[CameraEvent], Any]
    ) -> Callable[[], None]:
        """Register a callback invoked on incoming `client.notifyEventStream` events."""
        self._event_callbacks.append(callback)

        def _remove() -> None:
            if callback in self._event_callbacks:
                self._event_callbacks.remove(callback)

        return _remove

    def register_disconnect_callback(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Notify observers synchronously when an authenticated session is lost."""
        self._disconnect_callbacks.append(callback)

        def remove() -> None:
            if callback in self._disconnect_callbacks:
                self._disconnect_callbacks.remove(callback)

        return remove

    async def connect(self) -> int:
        """Establish TCP connection and complete 2-step `0xa0` Digest authentication."""
        async with self._connect_lock:
            if self.connected:
                return self._session_id

            async with self._request_lock:
                return await self._open_session()

    async def _open_session(self) -> int:
        """Authenticate while holding the endpoint's wire lock."""
        await self._cleanup_transport()

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=self.timeout,
            )
        except (OSError, asyncio.TimeoutError):
            raise DahuaConnectionError("Camera connection failed") from None

        try:
            # Step 1: Request Digest challenge
            writer.write(build_step1_challenge_packet())
            await asyncio.wait_for(writer.drain(), self.timeout)

            hdr1 = await asyncio.wait_for(
                reader.readexactly(HEADER_LEN), timeout=self.timeout
            )
            ext1_len = struct.unpack("<I", hdr1[4:8])[0]
            if hdr1[0] != CMD_LOGIN_RESP or ext1_len > MAX_LOGIN_BYTES:
                raise DahuaConnectionError("Invalid login response framing")
            ext1 = (
                await asyncio.wait_for(
                    reader.readexactly(ext1_len), timeout=self.timeout
                )
                if ext1_len > 0
                else b""
            )
            realm, random_challenge = parse_step1_challenge_response(hdr1 + ext1)

            # Step 2: Send dual-hash digest credentials
            digest_token = compute_dvr2_digest(
                self.username, self.password, realm, random_challenge
            )
            writer.write(build_step2_login_packet(self.username, digest_token))
            await asyncio.wait_for(writer.drain(), self.timeout)

            hdr2 = await asyncio.wait_for(
                reader.readexactly(HEADER_LEN), timeout=self.timeout
            )
            ext2_len = struct.unpack("<I", hdr2[4:8])[0]
            if hdr2[0] != CMD_LOGIN_RESP or ext2_len > MAX_LOGIN_BYTES:
                raise DahuaConnectionError("Invalid login response framing")
            if ext2_len > 0:
                await asyncio.wait_for(
                    reader.readexactly(ext2_len), timeout=self.timeout
                )

            login_result = hdr2[8]
            err_subcode = hdr2[9]
            if login_result != 0:
                raise DahuaAuthError(
                    f"Dahua login failed (status={login_result}, error_code={err_subcode})",
                    error_code=err_subcode,
                )

            session_id = struct.unpack("<I", hdr2[16:20])[0]
            if session_id == 0:
                raise DahuaAuthError("Camera returned zero session_id")

            self._reader = reader
            self._writer = writer
            self._session_id = session_id
            self.connection_generation += 1
            self._reader_task = asyncio.create_task(
                self._reader_loop(), name="imou-reader"
            )
            self._keepalive_task = asyncio.create_task(
                self._keepalive_loop(), name="imou-keepalive"
            )
            return session_id
        except (Exception, asyncio.CancelledError):
            writer.close()
            await _wait_closed(writer, self.timeout)
            raise

    async def close(self) -> None:
        """Gracefully log out and close the TCP connection."""
        async with self._connect_lock:
            try:
                if self.connected:
                    with contextlib.suppress(Exception):
                        await self.rpc("global.logout", None, reconnect=False)
            finally:
                try:
                    await self._cleanup_transport()
                finally:
                    # On an already closed socket a detached exchange may
                    # still be in drain(). Finish it before handing off on unload.
                    remaining = tuple(self._exchanges)
                    for task in remaining:
                        task.cancel()
                    interrupted = False
                    for task in remaining:
                        if await _settle(task):
                            interrupted = True
                    if interrupted:
                        raise asyncio.CancelledError

    def _disconnect(self) -> None:
        """Invalidate the session and release the socket before any await."""
        if self._session_id and self._notified_generation != self.connection_generation:
            self._notified_generation = self.connection_generation
            for callback in tuple(self._disconnect_callbacks):
                try:
                    callback()
                except (Exception, asyncio.CancelledError):
                    _LOGGER.warning("Camera disconnect callback failed")
        self._session_id = 0
        self._attached_sid = None
        if self._writer is not None:
            self._writer.close()
        for task in (self._reader_task, self._keepalive_task, *self._callback_tasks):
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(DahuaConnectionError("Connection closed"))
        self._pending.clear()

    async def _cleanup_transport(self) -> None:
        self._disconnect()
        writer, self._writer = self._writer, None
        self._reader = None
        tasks = (self._reader_task, self._keepalive_task, *self._callback_tasks)
        self._reader_task = self._keepalive_task = None
        remaining = {t for t in tasks if t is not None and t is not asyncio.current_task()}
        if remaining:
            # Third-party event callbacks can choose to delay their own cancellation.
            done, _ = await asyncio.wait(remaining, timeout=self.timeout)
            for task in done:
                if not task.cancelled():
                    task.exception()
        if writer is not None:
            await _wait_closed(writer, self.timeout)

    async def _keepalive_loop(self) -> None:
        """Send periodic `global.keepAlive` heartbeats to keep the session alive."""
        while self.connected:
            await asyncio.sleep(25.0)
            if not self.connected:
                break
            try:
                async with self._operation_lock:
                    if not self.connected:
                        break
                    await self.rpc(
                        "global.keepAlive",
                        {"timeout": 60, "active": False},
                        reconnect=False,
                        raise_on_error=True,
                    )
            except Exception:
                _LOGGER.debug("Camera keepalive failed")
                self._disconnect()
                break

    async def _reader_loop(self) -> None:
        """Continuously read 32-byte NetSDK frames, reassembling fragmented `0xf6` payloads."""
        reader = self._reader
        if reader is None:
            return

        partial: dict[int, tuple[bytearray, int, float]] = {}
        buffered = 0
        loop = asyncio.get_running_loop()

        try:
            while True:
                # An idle connection waits for events. An incomplete message
                # has a deadline even if other messages continue to arrive.
                deadline = min((item[2] for item in partial.values()), default=None)
                if deadline is not None and deadline <= loop.time():
                    raise DahuaConnectionError("Incomplete camera message")
                async with asyncio.timeout_at(deadline):
                    hdr = await reader.readexactly(HEADER_LEN)
                cmd = hdr[0]
                chunk_len = struct.unpack("<I", hdr[4:8])[0]
                req_id = struct.unpack("<I", hdr[8:12])[0]
                total_len = struct.unpack("<I", hdr[16:20])[0]

                if chunk_len > MAX_MESSAGE_BYTES or total_len > MAX_MESSAGE_BYTES:
                    raise DahuaConnectionError("Camera frame exceeds its limit")
                async with asyncio.timeout(self.timeout):
                    chunk = await reader.readexactly(chunk_len)

                if cmd != CMD_JSON_RPC:
                    _LOGGER.debug(
                        "Ignoring non-0xf6 frame cmd=0x%02x len=%d", cmd, chunk_len
                    )
                    continue

                if not chunk:
                    raise DahuaConnectionError("Empty camera RPC frame")
                if req_id not in partial:
                    expected = total_len or chunk_len
                    if chunk_len == expected:
                        self._handle_complete_json_frame(req_id, chunk)
                        continue
                    if chunk_len > expected or len(partial) >= MAX_PARTIAL_MESSAGES:
                        raise DahuaConnectionError("Invalid camera message fragments")
                    partial[req_id] = (bytearray(), expected, loop.time() + self.timeout)
                buf, expected, _ = partial[req_id]
                if len(buf) + chunk_len > expected or buffered + chunk_len > MAX_BUFFERED_BYTES:
                    raise DahuaConnectionError("Camera reassembly limit exceeded")
                buf.extend(chunk)
                buffered += chunk_len
                if len(buf) == expected:
                    del partial[req_id]
                    buffered -= len(buf)
                    self._handle_complete_json_frame(req_id, buf)
        except asyncio.CancelledError:
            raise
        except (asyncio.IncompleteReadError, OSError, DahuaConnectionError):
            _LOGGER.debug("Camera reader disconnected")
        finally:
            if reader is self._reader:
                self._disconnect()

    def _handle_complete_json_frame(self, req_id: int, raw_bytes: bytes) -> None:
        text = raw_bytes.rstrip(b"\x00\r\n").decode("utf-8", errors="replace")
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            raise DahuaConnectionError("Invalid camera JSON response") from None
        if not isinstance(data, dict):
            raise DahuaConnectionError("Unexpected camera JSON response")

        # Check if this is an unsolicited event stream notification
        if data.get("method") == "client.notifyEventStream":
            params = data.get("params")
            if isinstance(params, dict):
                self._dispatch_event_stream(params)
            return

        fut = self._pending.pop(req_id, None)
        if fut is not None and not fut.done():
            fut.set_result(data)

    def _dispatch_event_stream(self, params: dict[str, Any]) -> None:
        event_list = params.get("eventList")
        if not isinstance(event_list, list):
            return
        for item in event_list:
            if not isinstance(item, dict):
                continue
            code, action = item.get("Code"), item.get("Action")
            if not isinstance(code, str) or not isinstance(action, str):
                continue
            index = item.get("Index")
            if isinstance(index, str) and index in ("0", "-1"):
                index = int(index)
            if type(index) is not int or index not in (0, -1):
                continue
            event = CameraEvent(
                code=code,
                action=action,
                index=index,
                data=item.get("Data") if isinstance(item.get("Data"), dict) else {},
            )
            for callback in list(self._event_callbacks):
                try:
                    res = callback(event)
                    if asyncio.iscoroutine(res):
                        if len(self._callback_tasks) >= MAX_ASYNC_CALLBACKS:
                            res.close()
                            continue
                        task = asyncio.create_task(res)
                        self._callback_tasks.add(task)
                        task.add_done_callback(self._callback_done)
                except Exception:
                    _LOGGER.warning("Camera event callback failed")

    def _callback_done(self, task: asyncio.Task) -> None:
        self._callback_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            _LOGGER.warning("Camera event callback failed")

    async def rpc(
        self,
        method: str,
        params: Any = None,
        *,
        object_id: int | None = None,
        raise_on_error: bool = False,
        reconnect: bool = True,
    ) -> dict[str, Any]:
        """Send a `0xf6` JSON-RPC call and await its reassembled JSON response."""
        if not self.connected:
            if not reconnect:
                raise DahuaConnectionError("Not connected to camera")
            await self.connect()

        # Until transmission the caller awaits an unshielded future. Cancelling
        # it also tells a queued worker to discard the request before writing.
        sent = asyncio.get_running_loop().create_future()
        writer = self._writer
        task = asyncio.create_task(
            self._exchange(writer, method, params, object_id, sent),
            name="imou-rpc",
        )
        self._exchanges.add(task)
        task.add_done_callback(partial(self._exchange_done, sent))
        try:
            await sent
            # wait() isolates the exchange and lets its owner consume a late
            # exception, including when Python 3.14 runs HA in debug mode.
            if not task.done():
                await asyncio.wait((task,))
            resp = task.result()
        except asyncio.CancelledError:
            if sent.cancelled():
                task.cancel()
            elif sent.done() and sent.result():
                if _needs_prompt_stop(method, params):
                    # Retire an unacknowledged activation before its mandatory
                    # STOP/OFF. Waiting for the full RPC timeout extends the pulse.
                    task.cancel()
                    await _settle(task)
                elif method in ("eventManager.attach", "mediaFileFind.factory.create"):
                    # The caller owns the subscription or finder in the reply.
                    await _settle(task)
                    if (not task.cancelled() and task.exception() is None
                            and writer is self._writer and self.connected):
                        raise CompletedDuringCancellation(task.result()) from None
            raise

        if raise_on_error and not resp.get("result"):
            error = resp.get("error")
            code = error.get("code") if isinstance(error, dict) else error
            raise DahuaRpcError(method, code if type(code) is int else "rejected")
        return resp

    def _exchange_done(self, sent: asyncio.Future, task: asyncio.Task) -> None:
        self._exchanges.discard(task)
        if not sent.done():
            sent.set_result(False)
        if not task.cancelled():
            task.exception()  # A caller may have gone away before the reply.

    async def _exchange(self, writer, method, params, object_id, sent) -> dict[str, Any]:
        req_id = None
        fut = None
        try:
            async with self._request_lock:
                if sent.cancelled():
                    raise asyncio.CancelledError
                async with asyncio.timeout(self.timeout):
                    if writer is None or writer is not self._writer or not self.connected:
                        raise DahuaConnectionError("Camera session closed")
                    req_id = self._seq_id << 8
                    self._seq_id = (self._seq_id % 0xFFFFFF) + 1
                    payload = {"method": method, "params": params, "id": req_id, "session": self._session_id}
                    if object_id is not None:
                        payload["object"] = object_id
                    frame = build_f6_rpc_packet(self._session_id, req_id, payload)
                    fut = asyncio.get_running_loop().create_future()
                    self._pending[req_id] = fut
                    writer.write(frame)
                    sent.set_result(True)
                    await writer.drain()
                    return await fut
        except asyncio.CancelledError:
            # Worker cancellation after send is reserved for shutdown or an
            # urgent actuator stop. Ordinary HA cancellation leaves it running.
            if writer is self._writer and fut is not None and (not fut.done() or fut.cancelled()):
                self._disconnect()
            raise
        except (OSError, TimeoutError):
            if fut is not None:
                fut.cancel()
            if writer is self._writer:
                self._disconnect()
            raise DahuaConnectionError("Camera RPC timed out or disconnected") from None
        finally:
            if fut is not None:
                if self._pending.get(req_id) is fut:
                    del self._pending[req_id]
                if not fut.done():
                    fut.cancel()
                elif not fut.cancelled():
                    # A disconnect can resolve the future during writer.drain().
                    fut.exception()

    async def attach_events(self, codes: list[str] | None = None) -> int:
        """Subscribe to real-time camera events via `eventManager.attach`."""
        resp = await self.rpc(
            "eventManager.attach",
            {"codes": codes or ["All"]},
            raise_on_error=True,
        )
        params = resp.get("params")
        raw_sid = params.get("SID", 0) if isinstance(params, dict) else 0
        try:
            sid = int(raw_sid)
        except (ValueError, TypeError, OverflowError):
            raise DahuaConnectionError("Invalid event subscription response") from None
        self._attached_sid = sid
        return sid
