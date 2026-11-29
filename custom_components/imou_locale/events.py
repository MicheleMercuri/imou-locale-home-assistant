"""Push notifications and read-only camera diagnostics on the shared LAN session."""

from collections import deque
from collections.abc import Callable
from datetime import datetime
import logging
from math import isfinite

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.util import dt as dt_util

from .api import CameraError, CameraRejected, InvalidAuth
from ._vendor.protocol import CompletedDuringCancellation
from .const import DOMAIN

# Feature names refer to the camera's own config tables. Additional event types
# are discovered only when the camera actually sends a notification for them.
EVENTS = {
    "VideoMotion": ("motion_active", "motion_detection"),
    "SmartMotionVehicle": ("vehicle_active", "vehicle_detection"),
    "SmartMotionHuman": ("human_active", "human_detection"),
    "AudioMutation": ("audio_active", "audio_detection"),
    "VideoBlind": ("video_blind_active", None),
    "SmartMotionAnimal": ("pet_active", None),
}
STORAGE = {"storage_total", "storage_used", "storage_free", "storage_free_estimated",
           "storage_used_percent", "storage_error"}
PTZ = {"ptz_pan", "ptz_tilt", "ptz_moving"}
MOTION_DETECTORS = {"motion_active", "human_active", "vehicle_active"}
MOTION_WATCHDOG_SECONDS = 15 * 60
PULSE_SECONDS = 3
STATE_TTL_SECONDS = 60
MAX_ATTACH_EVENTS = 128
_LOGGER = logging.getLogger(__name__)


def _number(value):
    if type(value) is int or type(value) is float and isfinite(value):
        return value
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return None
        if isfinite(parsed):
            return parsed
    return None


def _storage_values(params):
    """Only a single unambiguous storage partition is supported."""
    if not isinstance(params, dict):
        return {}
    devices = params.get("info")
    if not isinstance(devices, list) or len(devices) != 1 or not isinstance(devices[0], dict):
        return {}
    parts = devices[0].get("Detail")
    if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
        return {}
    part = parts[0]
    out = {}
    if part.get("IsError") is True:
        out["storage_error"] = True
    total = _number(part.get("TotalBytes"))
    if total is None or total <= 0 or int(total) != total:
        return out
    out["storage_total"] = int(total)
    if part.get("IsError") is False:
        out["storage_error"] = False
    for field, key in (("UsedBytes", "storage_used"), ("FreeBytes", "storage_free")):
        value = _number(part.get(field))
        if value is not None and 0 <= value <= total and int(value) == value:
            out[key] = int(value)
    if "storage_used" in out:
        out["storage_used_percent"] = round(100 * out["storage_used"] / total, 1)
    if "storage_free" in out:
        out["storage_free_estimated"] = False
    elif "storage_used" in out and out.get("storage_error") is not True:
        out["storage_free"] = out["storage_total"] - out["storage_used"]
        out["storage_free_estimated"] = True
    return out


def _ptz_values(params):
    status = params.get("status") if isinstance(params, dict) else None
    if not isinstance(status, dict):
        return {}
    out = {}
    coordinates = status.get("Position", status.get("Postion"))
    if isinstance(coordinates, str):
        coordinates = coordinates.split(",")
    if isinstance(coordinates, list) and len(coordinates) >= 2:
        for key, value in zip(("ptz_pan", "ptz_tilt"), coordinates):
            if (number := _number(value)) is not None:
                out[key] = number
    motion_status = [status[key] for key in ("MoveStatus", "PanTiltStatus", "ZoomStatus") if key in status]
    if any(value in ("Move", "Moving") for value in motion_status):
        out["ptz_moving"] = True
    elif motion_status and "MoveStatus" in status and all(value == "Idle" for value in motion_status):
        out["ptz_moving"] = False
    return out


class DiagnosticsEvents:
    def __init__(self, hass, client):
        self._hass = hass
        self._client = client
        self._session = None
        self._attached = False
        self._attach_buffer = None
        self._attach_overflow = False
        self._closed = False
        self._ptz_handle = None
        self._listeners = {}
        self._pulses = {}
        self._steady = {}
        self._from_push = set()
        self._expiry = {}
        self._versions = {}
        self._event_keys = {"motion_active"}
        self.known = {"event_stream_online", "motion_active"}
        self.values = {"event_stream_online": False}
        # History belongs to the device, even while its live stream is offline.
        self.last_detections: dict[str, datetime] = {}
        self._unsubscribe = client.transport.register_event_callback(self._on_event)
        self._unsubscribe_disconnect = client.transport.register_disconnect_callback(self.disconnected)

    def subscribe(self, callback: Callable[[], None], *, detection=None):
        listeners = self._listeners.setdefault(detection, set())
        listeners.add(callback)
        return lambda: listeners.discard(callback)

    def _publish(self, *, detection=None):
        for listener in tuple(self._listeners.get(detection, ())):
            try:
                listener()
            except Exception:
                _LOGGER.error("Failed to notify an Imou diagnostic entity")

    def _update(self, keys, values):
        old = {key: self.values[key] for key in keys if key in self.values}
        if old == values:
            return
        for key in old:
            self.values.pop(key)
        self.values.update(values)
        self.known.update(values)
        self._publish()

    def _cancel_pulse(self, key):
        timer = self._pulses.pop(key, None)
        if timer is not None:
            timer.cancel()

    def _expire_pulse(self, key):
        self._pulses.pop(key, None)
        if self._attached and self._same_session():
            # A pulse has no Stop edge. Restore the last *known* persistent
            # state; the first notification after a reconnect may be a pulse.
            self._update({key}, {key: self._steady.get(key)})
        else:
            self.disconnected()

    def _expire_detection(self, key, session, version):
        if session != self._session or version != self._versions.get(key):
            return
        self._pulses.pop(key, None)
        if self._attached and self._same_session():
            self._update({key}, {key: False})

    def _forget_steady(self, key):
        timer = self._expiry.pop(key, None)
        if timer is not None:
            timer.cancel()
        self._steady.pop(key, None)
        self._from_push.discard(key)

    def _expire_state(self, key):
        self._forget_steady(key)
        if not self._same_session():
            self.disconnected()
        elif self._attached and key not in self._pulses:
            self._update({key}, {key: None})

    def _remember(self, key, value, *, from_push):
        self._forget_steady(key)
        self._steady[key] = value
        if from_push:
            self._from_push.add(key)
        self._expiry[key] = self._hass.loop.call_later(STATE_TTL_SECONDS, self._expire_state, key)
        if key not in self._pulses:
            self._update({key}, {key: value})

    def _session_key(self):
        transport = self._client.transport
        return (transport.session_id, transport.connection_generation) if transport.session_id else None

    def _same_session(self):
        return self._session is not None and self._session_key() == self._session

    def _on_event(self, event):
        if not self._same_session() or event.code not in EVENTS:
            return
        # AudioMutation is also documented as a device-level event.
        if event.index != 0 and not (event.code == "AudioMutation" and event.index == -1):
            return
        if event.action not in ("Start", "Stop", "Pulse"):
            return
        key = EVENTS[event.code][0]
        received_at = dt_util.utcnow() if key in MOTION_DETECTORS and event.action != "Stop" else None
        if self._attached:
            self._apply_event(key, event.action, received_at)
        elif self._attach_buffer is not None:
            # Notifications and the attach ACK can arrive in one socket read.
            # Retain only validated state edges until the subscription is confirmed.
            if len(self._attach_buffer) == MAX_ATTACH_EVENTS:
                self._attach_overflow = True
            else:
                self._attach_buffer.append((key, event.action, received_at))

    def _apply_event(self, key, action, received_at):
        self._event_keys.add(key)
        self._versions[key] = self._versions.get(key, 0) + 1
        self._cancel_pulse(key)
        if key in MOTION_DETECTORS:
            active = action != "Stop"
            if active:
                self.last_detections[key] = received_at
                self._pulses[key] = self._hass.loop.call_later(
                    MOTION_WATCHDOG_SECONDS, self._expire_detection, key, self._session, self._versions[key]
                )
            self._update({key}, {key: active})
            if active:
                # A repeat updates only this detector's historical sensor.
                self._publish(detection=key)
        elif action == "Pulse":
            self._pulses[key] = self._hass.loop.call_later(PULSE_SECONDS, self._expire_pulse, key)
            self._update({key}, {key: True})
        else:
            self._remember(key, action == "Start", from_push=True)

    def disconnected(self):
        self._session = self._ptz_handle = None
        self._attached = False
        self._attach_buffer = None
        self._attach_overflow = False
        for timer in (*self._pulses.values(), *self._expiry.values()):
            timer.cancel()
        self._pulses.clear()
        self._expiry.clear()
        self._steady.clear()
        self._from_push.clear()
        self._versions.clear()
        self._event_keys = {"motion_active"}
        if self.values != {"event_stream_online": False}:
            self.values = {"event_stream_online": False}
            self._publish()

    async def close(self):
        self._closed = True
        self._unsubscribe()
        self._unsubscribe_disconnect()
        self.disconnected()

    async def _read_optional(self, method, params=None, *, object_id=None):
        if not self._same_session():
            return {}
        try:
            reply = await self._client.rpc(method, params, object_id=object_id)
        except InvalidAuth:
            self.disconnected()
            raise
        except CameraRejected:
            return {}
        except (CameraError, TimeoutError, OSError):
            self.disconnected()
            raise CameraError("Camera telemetry connection interrupted") from None
        return reply if isinstance(reply, dict) and self._same_session() else {}

    async def _confirm_attach(self, reply, pending):
        """Publish a confirmed subscription together with its buffered events."""
        if not self._same_session() or self._attach_buffer is not pending:
            return
        params = reply.get("params")
        self._attached = (reply.get("result") is True and isinstance(params, dict)
                          and type(params.get("SID")) is int and params["SID"] >= 0)
        if self._attached and self._attach_overflow:
            generation = self._client.transport.connection_generation
            self.disconnected()
            await self._client.reset_session(generation)
            raise CameraError("Sottoscrizione eventi da ristabilire")
        initial = {"event_stream_online": self._attached}
        if self._attached:
            initial.update(dict.fromkeys(self.known & MOTION_DETECTORS, False))
        self._update(set(initial), initial)
        if self._attached:
            for key, action, received_at in pending:
                self._apply_event(key, action, received_at)

    async def refresh(self, feature_values=None):
        if self._closed:
            return
        session = self._session_key()
        if session != self._session:
            self.disconnected()
            self._session = session or None
        if not self._same_session():
            return
        if feature_values is not None:
            for key, feature in EVENTS.values():
                if feature and feature in feature_values:
                    self._event_keys.add(key)
        if new_keys := self._event_keys.difference(self.known):
            self.known.update(new_keys)
            if self._attached:
                self.values.update(dict.fromkeys(new_keys & MOTION_DETECTORS, False))
            self._publish()

        if not self._attached:
            pending = self._attach_buffer = deque()
            self._attach_overflow = False
            try:
                try:
                    reply = await self._read_optional("eventManager.attach", {"codes": list(EVENTS)})
                except CompletedDuringCancellation as cancelled:
                    # The session may already be delivering this subscription.
                    try:
                        await self._confirm_attach(cancelled.response, pending)
                    except CameraError:
                        # Overflow already invalidated the subscription.
                        pass
                    raise
                await self._confirm_attach(reply, pending)
            finally:
                if self._attach_buffer is pending:
                    self._attach_buffer = None
            if not self._same_session():
                return

        for code, (key, _) in EVENTS.items():
            if not self._attached or key not in self._event_keys:
                continue
            version = self._versions.get(key, 0)
            reply = await self._read_optional("eventManager.getEventIndexes", {"code": code})
            if not self._same_session():
                self.disconnected()
                return
            # The polled channel list does not mark the end of a motion event.
            # Only a Stop or the watchdog may clear a latched detection.
            if key in MOTION_DETECTORS or version != self._versions.get(key, 0):
                continue
            params = reply.get("params")
            # With one channel, [0] can mean "channel 0 active" or "its flag
            # is off". A missing field is likewise no evidence of quiet.
            if reply.get("result") is True and isinstance(params, dict) and params.get("indexes") == []:
                self._remember(key, False, from_push=False)
            elif key not in self._from_push:
                self._forget_steady(key)
                if key not in self._pulses:
                    self._update({key}, {key: None})

        reply = await self._read_optional("storage.getDeviceAllInfo")
        self._update(STORAGE, _storage_values(reply.get("params")))
        if self._ptz_handle is None:
            instance = await self._read_optional("ptz.factory.instance", {"channel": 0})
            handle = instance.get("result")
            if type(handle) is int and handle > 0:
                self._ptz_handle = handle
        if self._ptz_handle is not None:
            status = await self._read_optional("ptz.getStatus", object_id=self._ptz_handle)
            if not status:
                self._ptz_handle = None
            self._update(PTZ, _ptz_values(status.get("params")))
        if not self._same_session():
            self.disconnected()


def setup_diagnostics(entry, cls, keys, async_add_entities):
    events = entry.runtime_data.events
    added = set()

    def discover():
        new = sorted((events.known & keys) - added)
        if new:
            added.update(new)
            async_add_entities(cls(entry, key) for key in new)

    discover()
    entry.async_on_unload(events.subscribe(discover))


class DiagnosticValue(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _detection_updates = None

    def __init__(self, entry, key):
        self.key = key
        self._events = entry.runtime_data.events
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self._events.subscribe(self.async_write_ha_state, detection=self._detection_updates))

    @property
    def available(self):
        return self.key in self._events.values

    @property
    def value(self):
        return self._events.values.get(self.key)
