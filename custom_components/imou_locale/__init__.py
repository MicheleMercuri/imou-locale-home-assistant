"""Local integration for Imou cameras."""
import asyncio
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CameraError, CameraRejected, InvalidAuth, MotionClient, MotionUnavailable
from .const import DOMAIN
from .events import DiagnosticsEvents

PLATFORMS = [
    Platform.SWITCH, Platform.SELECT, Platform.NUMBER, Platform.BINARY_SENSOR,
    Platform.SENSOR, Platform.CAMERA, Platform.BUTTON,
]


class MotionCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        super().__init__(hass, logging.getLogger(__name__), config_entry=entry, name=DOMAIN,
                         update_interval=timedelta(seconds=30), always_update=False)
        self.client = MotionClient(entry.data[CONF_HOST], entry.data[CONF_PORT],
                                   entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD],
                                   on_connect=self._request_motion_read)
        self.events = DiagnosticsEvents(hass, self.client)
        self._settings_lock = asyncio.Lock()
        self._motion_generation: int | None = None
        self._motion_read_task: asyncio.Task | None = None
        self._closing = False
        self._remove_disconnect_listener = self.client.transport.register_disconnect_callback(self._lost_session)
        entry.async_on_unload(self.async_close)

    def _lost_session(self):
        if not self._closing:
            had_confirmed_motion = self._motion_generation is not None
            was_available = self.last_update_success
            self._motion_generation = None
            self.async_set_update_error(UpdateFailed("Collegamento locale con la telecamera interrotto"))
            if had_confirmed_motion and not was_available:
                self.async_update_listeners()

    @property
    def motion_assumed(self):
        return (not self.client.transport.connected
                or self._motion_generation != self.client.transport.connection_generation)

    def _confirm_motion(self, value):
        changed = self.data is not None and (
            self.motion_assumed or self.data.get("motion_detection") is not value
        )
        self._motion_generation = self.client.transport.connection_generation
        if changed:
            self.data = {**self.data, "motion_detection": value}
            self.async_update_listeners()

    def _mark_motion_uncertain(self):
        if self._motion_generation is not None:
            self._motion_generation = None
            self.async_update_listeners()

    def _request_motion_read(self):
        if self.data is None or self._closing:
            return
        if self._motion_read_task is None or self._motion_read_task.done():
            self._motion_read_task = self.config_entry.async_create_background_task(
                self.hass, self._reconcile_motion(), "Imou motion detection read-back"
            )

    async def _reconcile_motion(self):
        # The operation which opened this session (including a safety stop)
        # finishes first. Its own verified read may already have reconciled us.
        async with self._settings_lock:
            if not self._closing and self.motion_assumed:
                try:
                    await self._read_motion()
                except HomeAssistantError:
                    pass  # The regular configuration poll will try again.

    async def _read_motion(self):
        try:
            value = await self.client.read()
        except InvalidAuth:
            self._mark_motion_uncertain()
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth") from None
        except CameraError:
            self._mark_motion_uncertain()
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="motion_read_failed") from None
        self._confirm_motion(value)

    async def async_refresh_motion(self):
        """Honor a forced entity update with a fresh MotionDetect read."""
        async with self._settings_lock:
            await self._read_motion()

    async def async_close(self):
        self._closing = True
        self._remove_disconnect_listener()
        try:
            await self.events.close()
        finally:
            await self.client.close()

    async def _async_update_data(self):
        async with self._settings_lock:
            try:
                try:
                    values = await self.client.read_features()
                except (InvalidAuth, MotionUnavailable, CameraRejected):
                    raise
                except CameraError:
                    # A sleeping camera can miss the first TCP login. Retry only an
                    # initial read, without replaying commands or rejected credentials.
                    if self.data is not None:
                        raise
                    await asyncio.sleep(1)
                    values = await self.client.read_features()
            except InvalidAuth:
                self._mark_motion_uncertain()
                self.events.disconnected()
                raise ConfigEntryAuthFailed("Camera rejected the local credentials") from None
            except CameraError:
                self._mark_motion_uncertain()
                self.events.disconnected()
                raise UpdateFailed("Impossibile leggere la configurazione dalla telecamera") from None
            generation = self.client.transport.connection_generation
            try:
                await self.events.refresh(values)
            except InvalidAuth:
                self.events.disconnected()
                raise ConfigEntryAuthFailed("Camera rejected the local credentials") from None
            except CameraError:
                self.events.disconnected()
            if (not self.client.transport.connected
                    or generation != self.client.transport.connection_generation):
                self.events.disconnected()
                raise UpdateFailed("Collegamento interrotto durante la verifica degli stati")
            self._confirm_motion(values["motion_detection"])
            return values

    def _uncertain_write(self, key):
        # A missing acknowledgement does not establish whether the write succeeded.
        if key == "motion_detection":
            self._mark_motion_uncertain()
            self._request_motion_read()
            return
        self.data = {k: v for k, v in self.data.items() if k != key}
        self.async_update_listeners()
        if not self._closing:
            self.config_entry.async_create_background_task(
                self.hass, self.async_request_refresh(), "Imou configuration read-back"
            )

    async def async_set_feature(self, key, value):
        async with self._settings_lock:
            try:
                confirmed = await self.client.write_feature(key, value)
            except asyncio.CancelledError:
                self._uncertain_write(key)
                raise
            except InvalidAuth:
                self._mark_motion_uncertain()
                self.events.disconnected()
                self.async_set_update_error(UpdateFailed("Camera rejected the local credentials"))
                self.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth") from None
            except CameraError:
                # A timeout can follow a successful write. Do not replay the command.
                self._uncertain_write(key)
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="write_failed") from None
            if key == "motion_detection":
                self._confirm_motion(confirmed)
            else:
                self.data = {**self.data, key: confirmed}
                self.async_update_listeners()

    async def async_set_motion(self, enabled: bool):
        await self.async_set_feature("motion_detection", enabled)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    from .ptz import async_register_ptz_services
    from .region_services import async_register_region_services
    from .position import async_register_position_service
    from .recordings_service import async_register_recordings_service

    async_register_ptz_services(hass)
    async_register_region_services(hass)
    async_register_position_service(hass)
    async_register_recordings_service(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = MotionCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
