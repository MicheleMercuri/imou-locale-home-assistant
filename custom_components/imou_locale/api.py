"""Local authenticated RPC and configuration access for a single-channel Imou."""
import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from ipaddress import IPv4Address, IPv4Network
from time import monotonic
from weakref import WeakValueDictionary

from ._vendor.exceptions import DahuaAuthError, DahuaH5AError
from ._vendor.protocol import DahuaNetSdkProtocolClient
from .features import FEATURES


class CameraError(Exception):
    """A camera request failed."""


class InvalidAuth(CameraError):
    """The device rejected the local credentials."""


class CameraRejected(CameraError):
    """The device rejected this method or its parameters."""


class MotionUnavailable(CameraError):
    """Required motion configuration is absent or unreadable."""


_LAN = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")))
_DEVICE_LOCKS: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str, int], asyncio.Lock] = WeakValueDictionary()


def normalize_host(value: str) -> str:
    address = IPv4Address(value.strip())
    if not any(address in network for network in _LAN):
        raise ValueError("Inserisci l’indirizzo IPv4 locale della telecamera")
    return str(address)


class MotionClient:
    def __init__(self, host: str, port: int, username: str, password: str,
                 *, on_connect: Callable[[], None] | None = None):
        host = normalize_host(host)
        endpoint = (asyncio.get_running_loop(), host, port)
        self._lock = _DEVICE_LOCKS.setdefault(endpoint, asyncio.Lock())
        self.transport = DahuaNetSdkProtocolClient(
            host=host, username=username, password=password, port=port, operation_lock=self._lock
        )
        self._on_connect = on_connect
        self._closing = False
        self._retry_table_after: dict[str, float] = {}

    def _require_open(self):
        if self._closing:
            raise CameraError("La sessione della telecamera è in chiusura")

    @property
    def session_id(self) -> int:
        return self.transport.session_id

    async def _rpc(self, method, params=None, *, object_id=None, final_stop=False):
        if self._closing and not self.transport.connected:
            # Only an in-flight transaction can hold this callable at unload.
            # Its cleanup may need a fresh PTZ handle or a final speaker OFF.
            stop_call = (
                (method == "ptz.factory.instance" and params == {"channel": 0})
                or (method == "CoaxialControlIO.control" and params == {
                    "channel": 0, "info": [{"Type": 2, "IO": 2, "TriggerMode": 2}],
                })
            )
            if not (final_stop and stop_call):
                raise CameraError("La sessione della telecamera è in chiusura")
        if object_id is not None and not self.transport.connected:
            raise CameraError("L’oggetto richiesto appartiene a una sessione scaduta")
        try:
            generation = self.transport.connection_generation
            await self.transport.connect()
            if not self._closing and self._on_connect is not None and self.transport.connection_generation != generation:
                self._on_connect()
            response = await self.transport.rpc(method, params, object_id=object_id, reconnect=False)
        except DahuaAuthError:
            raise InvalidAuth("Accesso locale rifiutato dalla telecamera") from None
        except (DahuaH5AError, OSError, EOFError, TimeoutError):
            await self.transport.close()
            raise CameraError("Comunicazione con la telecamera interrotta") from None
        if not isinstance(response, dict) or response.get("result") is False or response.get("result") is None:
            raise CameraRejected("Richiesta rifiutata dal dispositivo")
        return response

    @asynccontextmanager
    async def transaction(self):
        """Serialize a multi-step action on the shared device session."""
        async with self._lock:
            self._require_open()
            yield self._rpc

    async def rpc(self, method, params=None, *, object_id=None):
        async with self._lock:
            self._require_open()
            return await self._rpc(method, params, object_id=object_id)

    async def _table(self, name):
        reply = await self._rpc("configManager.getConfig", {"name": name})
        params = reply.get("params")
        if not isinstance(params, dict) or params.get("table") is None:
            raise CameraRejected("Tabella non disponibile")
        return params["table"]

    async def _motion(self):
        try:
            value = FEATURES["motion_detection"].read(await self._table("MotionDetect"))
        except CameraRejected:
            value = None
        if type(value) is not bool:
            await self.transport.close()
            raise MotionUnavailable("Configurazione di rilevamento movimento non disponibile")
        return value

    async def read(self):
        """Validate local credentials and the same capability used by version 1."""
        async with self._lock:
            self._require_open()
            return await self._motion()

    async def read_features(self):
        result = {}
        tables = dict.fromkeys(["MotionDetect", *(f.table for f in FEATURES.values())])
        async with self._lock:
            self._require_open()
            generation = None
            for name in tables:
                if self._retry_table_after.get(name, 0) > monotonic():
                    continue
                try:
                    table = await self._table(name)
                except CameraRejected:
                    if name == "MotionDetect":
                        await self.transport.close()
                        raise MotionUnavailable("MotionDetect non disponibile") from None
                    self._retry_table_after[name] = monotonic() + 300
                    continue
                if name == "MotionDetect":
                    generation = self.transport.connection_generation
                for key, feature in FEATURES.items():
                    if feature.table == name:
                        value = feature.read(table)
                        if value is not None:
                            result[key] = value
            if "motion_detection" not in result:
                raise MotionUnavailable("Formato della configurazione movimento non riconosciuto")
            if not self.transport.connected or self.transport.connection_generation != generation:
                raise CameraError("La sessione è cambiata durante la lettura della configurazione")
        return result

    async def write_feature(self, key, value):
        feature = FEATURES[key]
        async with self._lock:
            self._require_open()
            before = await self._table(feature.table)
            try:
                after = feature.updated(before, value)
            except (TypeError, ValueError):
                raise CameraError("Valore non supportato dalla telecamera") from None
            if feature.read(before) == value:
                return value
            await self._rpc(
                "configManager.setConfig",
                {"name": feature.table, "table": after, "options": []},
            )
            for delay in (0, 0.4, 1):
                if delay:
                    await asyncio.sleep(delay)
                if feature.read(await self._table(feature.table)) == value:
                    return value
            raise CameraError("La rilettura non ha confermato il comando")

    async def write(self, enabled: bool) -> bool:
        return await self.write_feature("motion_detection", enabled)

    async def reset_session(self, generation: int):
        """Drop a failed event subscription only if it still owns this session."""
        async with self._lock:
            if self.transport.connection_generation == generation:
                await self.transport.close()

    async def close(self):
        # Reject queued operations while allowing an in-flight transaction to
        # send its final motor/alarm stop before the connection is closed.
        self._closing = True
        async with self._lock:
            await self.transport.close()
