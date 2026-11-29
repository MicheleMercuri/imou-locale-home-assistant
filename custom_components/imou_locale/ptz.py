"""Pan, tilt and zoom commands issued through the camera's authenticated session."""

import asyncio

try:
    import probatio as schema
except ImportError:
    import voluptuous as schema

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import service as service_helper

from .api import CameraError, CameraRejected
from .const import DOMAIN


# Wire names are the identifiers used by the Dahua PTZ service, including "Tile".
DIRECTIONS = {
    "ptz_left": ("Left", "Pan", "mdi:arrow-left"),
    "ptz_right": ("Right", "Pan", "mdi:arrow-right"),
    "ptz_up": ("Up", "Tile", "mdi:arrow-up"),
    "ptz_down": ("Down", "Tile", "mdi:arrow-down"),
    "ptz_zoom_in": ("ZoomTele", "Zoom", "mdi:magnify-plus"),
    "ptz_zoom_out": ("ZoomWide", "Zoom", "mdi:magnify-minus"),
}
PULSE_SECONDS = 0.3
MAX_PRESET_OPTIONS = 1024


def _preset_slots(caps):
    first, last = caps.get("PresetMin"), caps.get("PresetMax")
    if type(first) is not int or type(last) is not int:
        return range(0)
    return range(max(1, first), last + 1)


def dashboard_preset_slots(caps):
    """Limit the dropdown size if the device returns a corrupt capability range."""
    slots = _preset_slots(caps)
    if slots.stop - slots.start > MAX_PRESET_OPTIONS:
        return range(0)
    return slots


@callback
def async_register_ptz_services(hass):
    """Expose preset actions targeted to an Imou camera entity."""
    preset_schema = {schema.Required("preset"): schema.All(schema.Coerce(int), schema.Range(min=1))}
    for service, fields in {
        "goto_preset": preset_schema,
        "save_preset": {**preset_schema, schema.Optional("confirm_overwrite", default=False): bool},
    }.items():
        if hass.services.has_service(DOMAIN, service):
            continue
        if hasattr(service_helper, "async_register_batched_platform_entity_service"):
            service_helper.async_register_batched_platform_entity_service(
                hass, DOMAIN, service, entity_domain="camera", func=_apply_preset, schema=fields
            )
        else:
            service_helper.async_register_platform_entity_service(
                hass, DOMAIN, service, entity_domain="camera", func=f"async_{service}", schema=fields
            )


async def _apply_preset(entities, call):
    # A device target selects both RTSP profiles of the same physical camera.
    visited = set()
    for camera in entities:
        if camera.ptz_controller in visited:
            continue
        visited.add(camera.ptz_controller)
        if call.service == "save_preset":
            await camera.async_save_preset(call.data["preset"], call.data.get("confirm_overwrite", False))
        else:
            await camera.async_goto_preset(call.data["preset"])


def get_ptz(entry):
    coordinator = entry.runtime_data
    if getattr(coordinator, "ptz_controller", None) is None:
        coordinator.ptz_controller = PtzController(coordinator.client)
    return coordinator.ptz_controller


def _command(code, arg1=0, arg2=0):
    return {"channel": 0, "code": code, "arg1": arg1, "arg2": arg2, "arg3": 0}


class PtzController:
    def __init__(self, client):
        self.client = client
        self._caps = None
        self._caps_lock = asyncio.Lock()
        self._caps_listeners = set()
        self.selected_preset: int | None = None
        self._handle = None
        self._session = None
        self._stop_requested = None
        self._last_direction = None
        self._stop_generation = 0

    def when_capabilities_known(self, listener):
        """Share the button platform's discovery with the optional preset selector."""
        if self._caps is None:
            self._caps_listeners.add(listener)
        else:
            listener(self._caps)
        return lambda: self._caps_listeners.discard(listener)

    async def capabilities(self):
        async with self._caps_lock:
            if self._caps is None:
                try:
                    reply = await self.client.rpc("ptz.getCurrentProtocolCaps", {"channel": 0})
                except CameraRejected:
                    self._caps = {}
                else:
                    params = reply.get("params")
                    caps = params.get("caps") if isinstance(params, dict) else None
                    self._caps = caps if isinstance(caps, dict) else {}
                for listener in tuple(self._caps_listeners):
                    listener(self._caps)
                self._caps_listeners.clear()
            return self._caps

    async def _object(self, rpc, *, final_stop=False):
        session = (self.client.session_id, self.client.transport.connection_generation)
        if not session[0] or self._session != session or self._handle is None:
            reply = await rpc("ptz.factory.instance", {"channel": 0}, final_stop=final_stop)
            handle = reply.get("result")
            if type(handle) is not int or handle <= 0:
                raise CameraError("Controllo PTZ non disponibile")
            self._handle = handle
            self._session = (self.client.session_id, self.client.transport.connection_generation)
        return self._handle

    async def _stop(self, rpc, code):
        handle = await self._object(rpc, final_stop=True)
        await rpc("ptz.stop", _command(code), object_id=handle)
        self._last_direction = None

    async def _stop_with_retry(self, rpc, code):
        try:
            await self._stop(rpc, code)
        except CameraError:
            self._handle = None
            await self._stop(rpc, code)

    async def nudge(self, key):
        generation = self._stop_generation
        code, axis, _ = DIRECTIONS[key]
        if (await self.capabilities()).get(axis) is not True:
            raise HomeAssistantError("La telecamera non supporta questo movimento")
        async with self.client.transaction() as rpc:
            if self._last_direction:
                # A previous stop was unconfirmed. Resolve it before a new start.
                await self._stop_with_retry(rpc, self._last_direction)
            handle = await self._object(rpc)
            if generation != self._stop_generation:
                return
            stop_requested = self._stop_requested = asyncio.Event()
            self._last_direction = code
            try:
                acknowledged = False
                try:
                    # Bound the pulse from transmission, including the start ACK.
                    async with asyncio.timeout(PULSE_SECONDS):
                        await rpc("ptz.start", _command(code, 3, 3), object_id=handle)
                        acknowledged = True
                        await stop_requested.wait()
                except TimeoutError:
                    if not acknowledged:
                        raise CameraError("Avvio movimento PTZ non confermato") from None
            finally:
                # An unload or a cancelled service call must not abandon a stop
                # or let a later movement take the transaction while stop is pending.
                stop_task = asyncio.create_task(self._stop_with_retry(rpc, code))
                try:
                    interrupted = False
                    while not stop_task.done():
                        try:
                            await asyncio.shield(stop_task)
                        except asyncio.CancelledError:
                            interrupted = True
                    stop_task.result()
                    if interrupted:
                        raise asyncio.CancelledError
                finally:
                    self._stop_requested = None

    async def stop(self):
        """Interrupt a directional pulse and invalidate movements queued before Stop."""
        self._stop_generation += 1
        if self._stop_requested is not None:
            self._stop_requested.set()
        async with self.client.transaction() as rpc:
            if self._last_direction:
                await self._stop(rpc, self._last_direction)

    async def preset(self, number, *, save=False, confirm_overwrite=False):
        generation = self._stop_generation
        caps = await self.capabilities()
        if type(number) is not int or number not in _preset_slots(caps):
            raise HomeAssistantError("Numero di preset non supportato dalla telecamera")
        async with self.client.transaction() as rpc:
            handle = await self._object(rpc)
            if save and not confirm_overwrite:
                try:
                    reply = await rpc("ptz.getPresets", None, object_id=handle)
                except CameraRejected:
                    reply = {}
                params = reply.get("params")
                presets = params.get("presets") if isinstance(params, dict) else None
                if not isinstance(presets, list) or any(
                    not isinstance(p, dict) or type(p.get("Index")) is not int
                    or p["Index"] == number for p in presets
                ):
                    raise HomeAssistantError(
                        "Lo slot è occupato o la telecamera non consente di verificarlo. "
                        "Per salvarvi la posizione, conferma la sovrascrittura."
                    )
            code = "SetPreset" if save else "GotoPreset"
            if not save and generation != self._stop_generation:
                return
            await rpc("ptz.start", _command(code, arg2=number), object_id=handle)
