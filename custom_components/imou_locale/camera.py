"""Local RTSP video profiles and snapshots decoded by Home Assistant's stream worker."""

import asyncio
from urllib.parse import quote

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import HomeAssistantError, PlatformNotReady
from homeassistant.helpers.device_registry import DeviceInfo

from .api import CameraError, CameraRejected
from .const import DOMAIN
from .ptz import get_ptz

PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    client = entry.runtime_data.client
    try:
        async with client.transaction() as rpc:
            rtsp = await rpc("configManager.getConfig", {"name": "RTSP"})
            encode = await rpc("configManager.getConfig", {"name": "Encode"})
    except CameraRejected:
        return
    except CameraError:
        raise PlatformNotReady("Il servizio video locale non risponde") from None
    settings = (rtsp.get("params") or {}).get("table")
    channels = (encode.get("params") or {}).get("table")
    if not isinstance(settings, dict) or settings.get("Enable") is False:
        return
    port = settings.get("Port")
    if type(port) is not int or not 1 <= port <= 65535:
        return
    if not isinstance(channels, list) or len(channels) != 1 or not isinstance(channels[0], dict):
        return
    cameras = []
    for subtype, key in enumerate(("MainFormat", "ExtraFormat")):
        formats = channels[0].get(key)
        if not isinstance(formats, list) or not formats or not isinstance(formats[0], dict):
            continue
        profile = formats[0]
        if profile.get("VideoEnable") is True and isinstance(profile.get("Video"), dict):
            cameras.append(ImouCamera(entry, port, subtype))
    async_add_entities(cameras)


class ImouCamera(Camera):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, entry, port, subtype):
        super().__init__()
        self._entry = entry
        self.ptz_controller = get_ptz(entry)
        self._port = port
        self._subtype = subtype
        self._attr_translation_key = "main_stream" if subtype == 0 else "sub_stream"
        self._attr_unique_id = f"{entry.entry_id}_{self._attr_translation_key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})
        self.stream_options["rtsp_transport"] = "tcp"

    async def stream_source(self):
        data = self._entry.data
        username = quote(data[CONF_USERNAME], safe="")
        password = quote(data[CONF_PASSWORD], safe="")
        return (
            f"rtsp://{username}:{password}@{data[CONF_HOST]}:{self._port}"
            f"/cam/realmonitor?channel=1&subtype={self._subtype}"
        )

    async def async_camera_image(self, width=None, height=None):
        # The HA stream worker uses PyAV's in-process FFmpeg decoder.
        # Never invoke an external program with an authenticated stream URI.
        try:
            stream = await self.async_create_stream()
            if stream is None:
                return None
            image = await stream.async_get_image(width=width, height=height)
            if image:
                return image
            # A newly started RTSP worker may not have received its first keyframe.
            async with asyncio.timeout(8):
                return await stream.async_get_image(
                    width=width, height=height, wait_for_next_keyframe=True
                )
        except Exception:
            # A decoder error may refer to the authenticated input URL.
            raise HomeAssistantError("Foto non disponibile dal flusso video locale") from None

    async def async_goto_preset(self, preset):
        try:
            await self.ptz_controller.preset(preset)
        except CameraError:
            raise HomeAssistantError("La telecamera non ha confermato il richiamo del preset") from None

    async def async_save_preset(self, preset, confirm_overwrite=False):
        try:
            await self.ptz_controller.preset(preset, save=True, confirm_overwrite=confirm_overwrite)
        except CameraError:
            raise HomeAssistantError("La telecamera non ha confermato il salvataggio del preset") from None
