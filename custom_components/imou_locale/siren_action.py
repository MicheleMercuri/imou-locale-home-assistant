"""Manual audible alarm controls for cameras that advertise speaker control."""

import asyncio

from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from .api import CameraError, CameraRejected, InvalidAuth
from .const import DOMAIN


async def async_siren_buttons(entry):
    client = entry.runtime_data.client
    try:
        reply = await client.rpc("CoaxialControlIO.getCaps", {"channel": 0})
    except CameraRejected:
        return []
    params = reply.get("params")
    caps = params.get("caps") if isinstance(params, dict) else None
    if not isinstance(caps, dict) or type(caps.get("SupportControlSpeaker")) is not int:
        return []
    if caps["SupportControlSpeaker"] != 1:
        return []
    controller = SirenController(client)
    entry.async_on_unload(controller.async_close)
    return [SirenButton(entry, controller, stop=False), SirenButton(entry, controller, stop=True)]


async def _control(rpc, *, on: bool):
    # CoaxialControlIO.control: speaker type 2, manual mode 2, ON=1 and OFF=2.
    reply = await rpc("CoaxialControlIO.control", {
        "channel": 0, "info": [{"Type": 2, "IO": 1 if on else 2, "TriggerMode": 2}],
    }, final_stop=not on)
    if reply.get("result") is not True:
        raise CameraRejected("Comando sirena rifiutato")


async def _stop(rpc):
    try:
        await _control(rpc, on=False)
    except (CameraRejected, InvalidAuth):
        raise
    except CameraError:
        # A transport failure can follow a successful command. Only OFF is repeatable.
        await _control(rpc, on=False)


class SirenController:
    def __init__(self, client):
        self.client = client
        self._task = None
        self._end = asyncio.Event()

    async def _run_pulse(self):
        async with self.client.transaction() as rpc:
            if self._end.is_set():
                return

            async def start():
                try:
                    await _control(rpc, on=True)
                except Exception:
                    self._end.set()
                    raise

            command = asyncio.create_task(start())
            try:
                try:
                    async with asyncio.timeout(1.0):
                        await self._end.wait()
                except TimeoutError:
                    pass
            finally:
                # Cancel a pending ON before OFF so it cannot be sent after the stop.
                # A late or missing acknowledgement never extends the pulse timer.
                command.cancel()
                try:
                    await asyncio.gather(command, return_exceptions=True)
                finally:
                    await _stop(rpc)
            if not command.cancelled():
                command.result()
            elif not self._end.is_set():
                raise CameraError("La telecamera non ha confermato l’accensione della sirena")

    async def pulse(self):
        if self._task is not None and not self._task.done():
            return
        self._end.clear()
        task = self._task = asyncio.create_task(self._run_pulse())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # The user's action can be cancelled even after the camera received ON.
            # The independent task retains its transaction until it has attempted OFF.
            self._end.set()
            await asyncio.shield(task)
            raise

    async def stop(self):
        self._end.set()
        async with self.client.transaction() as rpc:
            await _stop(rpc)

    async def async_close(self):
        if self._task is not None and not self._task.done():
            self._end.set()
            await asyncio.shield(self._task)


class SirenButton(ButtonEntity):
    _attr_has_entity_name = True

    def __init__(self, entry, controller, *, stop):
        self._controller = controller
        self._stop_button = stop
        self._attr_translation_key = "siren_stop" if stop else "siren_pulse"
        self._attr_unique_id = f"{entry.entry_id}_{self._attr_translation_key}"
        self._attr_icon = "mdi:stop" if stop else "mdi:bullhorn"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    async def async_press(self):
        try:
            if self._stop_button:
                await self._controller.stop()
            else:
                await self._controller.pulse()
        except CameraError:
            raise HomeAssistantError(
                "La telecamera non ha confermato il comando. Usa Arresta sirena per inviare lo stop."
            ) from None
