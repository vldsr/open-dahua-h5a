"""DataUpdateCoordinator and real-time event subscriber for Dahua H5A cameras."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    CameraEvent,
    CameraState,
    DahuaAuthError,
    DahuaH5AClient,
    DahuaH5AError,
    DeviceInfo,
    Recording,
)
from .const import (
    CONF_RTSP_PORT,
    CONF_SCAN_INTERVAL,
    CONF_SYNC_ON_RECONNECT,
    CONF_TIME_DRIFT_THRESHOLD,
    CONF_TIME_SYNC_INTERVAL,
    DEFAULT_TIME_DRIFT_THRESHOLD,
    DEFAULT_TIME_SYNC_INTERVAL,
    DEFAULT_PORT,
    DEFAULT_RTSP_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

EVENT_COOLDOWN_SECONDS = 15.0


class DahuaH5ACoordinator(DataUpdateCoordinator[CameraState]):
    """Coordinate periodic state polling and real-time TCP 37777 push events per camera."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator for a single camera entry."""
        self.config_entry = entry
        self.client = DahuaH5AClient(
            host=entry.data[CONF_HOST],
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            port=entry.data.get(CONF_PORT, DEFAULT_PORT),
            rtsp_port=entry.data.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT),
        )
        self.device_info = DeviceInfo()
        self._unsub_events = self.client.register_event_callback(self._on_camera_event)
        scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.data[CONF_HOST]}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self._lock = asyncio.Lock()
        self._event_attached = False
        self.active_events: dict[str, float] = {}
        self.last_event: CameraEvent | None = None

        self.clock = self.client.clock
        self.auto_sync = True
        self._clock_store = Store(hass, 1, f"{DOMAIN}.clock.{entry.entry_id}")
        self._clock_task: asyncio.Task | None = None
        self._has_connected = False
        self._clock_failed = False
        self._stopping = False
        self._interval = entry.options.get(CONF_TIME_SYNC_INTERVAL, DEFAULT_TIME_SYNC_INTERVAL)
        self._threshold = entry.options.get(CONF_TIME_DRIFT_THRESHOLD, DEFAULT_TIME_DRIFT_THRESHOLD)
        self._sync_on_reconnect = entry.options.get(CONF_SYNC_ON_RECONNECT, True)

    async def async_load_clock(self) -> None:
        """Restore the switch before the first authenticated read."""
        try:
            state = await self._clock_store.async_load() or {}
            self.auto_sync = state.get("auto_sync", True) is True
            last_sync = state.get("last_sync")
            if type(last_sync) is int and 0 <= last_sync < 4102444800:
                self.clock.last_sync = last_sync
        except Exception:
            self.auto_sync = False
            _LOGGER.warning("Cannot restore clock settings, automatic sync disabled")

    async def _save_clock(self) -> None:
        await self._clock_store.async_save({
            "auto_sync": self.auto_sync, "last_sync": self.clock.last_sync
        })

    def start_clock(self) -> None:
        """Run one independent polling schedule per loaded entry."""
        if self._clock_task is None and not self._stopping:
            self._clock_task = self.config_entry.async_create_background_task(
                self.hass, self._poll_clock(), f"{DOMAIN} clock {self.config_entry.entry_id}"
            )

    async def _poll_clock(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._interval
        while not self._stopping:
            await asyncio.sleep(max(0, deadline - loop.time()))
            await self.async_check_clock()
            deadline += self._interval
            if deadline <= loop.time():
                deadline = loop.time() + self._interval

    async def _check_clock_locked(self, force: bool = False) -> bool:
        """Keep clock errors isolated from state updates and reauthentication."""
        if self._stopping or not self.clock.readable:
            return False
        if not self.client.protocol.is_connected:
            self.clock.sample = None
            return False
        try:
            _, after = await self.clock.check(
                automatic=self.auto_sync, force=force, threshold=self._threshold
            )
            if after is not None:
                await self._save_clock()
        except Exception as err:
            if not self._clock_failed:
                _LOGGER.warning("Camera time synchronization failed (%s)", type(err).__name__)
            self._clock_failed = True
            return False
        self._clock_failed = False
        return True

    async def async_check_clock(self, *, force: bool = False) -> None:
        async with self._lock:
            success = await self._check_clock_locked(force)
        if not self._stopping:
            self.async_update_listeners()
        if force and not success:
            raise HomeAssistantError("Camera time synchronization failed")

    async def async_set_auto_sync(self, enabled: bool) -> None:
        async with self._lock:
            previous = self.auto_sync
            self.auto_sync = enabled
            try:
                await self._save_clock()
            except Exception:
                self.auto_sync = previous
                raise HomeAssistantError("Could not save automatic time sync setting") from None
            if enabled:
                await self._check_clock_locked()
        self.async_update_listeners()

    async def _ensure_connected(self) -> None:
        """Connect to the camera and attach event listener if not already connected."""
        if not self.client.protocol.is_connected:
            self._event_attached = False
            await self.client.connect()
            self.device_info = await self.client.get_device_info()
            self.clock.sample = None
            if not self._has_connected or self._sync_on_reconnect:
                await self._check_clock_locked()
            self._has_connected = True
        if not self._event_attached:
            try:
                await self.client.attach_events()
                self._event_attached = True
            except DahuaH5AError as err:
                _LOGGER.debug("Could not attach event stream yet: %s", err)

    @callback
    def _on_camera_event(self, event: CameraEvent) -> None:
        """Handle real-time push event from TCP 37777 client.notifyEventStream."""
        now = time.monotonic()
        self.last_event = event
        action = event.action.lower()
        if action in ("start", "pulse"):
            self.active_events[event.code] = now + EVENT_COOLDOWN_SECONDS
        elif action == "stop":
            self.active_events.pop(event.code, None)

        self.hass.bus.async_fire(
            f"{DOMAIN}_event",
            {
                "entry_id": self.config_entry.entry_id,
                "host": self.config_entry.data[CONF_HOST],
                "code": event.code,
                "action": event.action,
                "index": event.index,
                "data": event.data,
            },
        )
        self.async_update_listeners()

    def is_event_active(self, codes: tuple[str, ...]) -> bool:
        """Return True if any of the given event codes is currently active."""
        now = time.monotonic()
        for code in codes:
            expiry = self.active_events.get(code)
            if expiry and expiry > now:
                return True
        if self.data:
            if "VideoMotion" in codes and self.data.motion_active:
                return True
            if "SmartMotionHuman" in codes and self.data.human_active:
                return True
            if "SmartMotionAnimal" in codes and self.data.pet_active:
                return True
            if "AudioMutation" in codes and self.data.audio_alarm_active:
                return True
        return False

    async def _async_update_data(self) -> CameraState:
        """Fetch the latest camera state over TCP 37777, reconnecting if needed."""
        async with self._lock:
            try:
                await self._ensure_connected()
                return await self.client.get_full_state()
            except DahuaAuthError as err:
                await self.client.close()
                self._event_attached = False
                raise ConfigEntryAuthFailed(
                    f"Authentication failed for Dahua H5A ({self.config_entry.data[CONF_HOST]}): {err}"
                ) from err
            except Exception as err:
                _LOGGER.debug(
                    "Reconnecting to Dahua H5A (%s) after error: %s",
                    self.config_entry.data[CONF_HOST],
                    err,
                )
                try:
                    await self.client.close()
                    self._event_attached = False
                    await self._ensure_connected()
                    return await self.client.get_full_state()
                except DahuaAuthError as auth_err:
                    await self.client.close()
                    self._event_attached = False
                    raise ConfigEntryAuthFailed(
                        f"Authentication failed for Dahua H5A ({self.config_entry.data[CONF_HOST]}): {auth_err}"
                    ) from auth_err
                except Exception as retry_err:
                    raise UpdateFailed(
                        f"Error communicating with Dahua H5A ({self.config_entry.data[CONF_HOST]}): {retry_err}"
                    ) from retry_err

    async def async_execute(self, coro_func: Any, *args: Any, **kwargs: Any) -> Any:
        """Execute a camera control command safely and refresh state."""
        try:
            async with self._lock:
                await self._ensure_connected()
                result = await coro_func(*args, **kwargs)
        except DahuaAuthError as err:
            await self.client.close()
            self._event_attached = False
            self.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed(
                f"Authentication failed for Dahua H5A ({self.config_entry.data[CONF_HOST]}): {err}"
            ) from err
        await self.async_request_refresh()
        return result

    async def async_list_recordings(
        self, start: datetime, end: datetime
    ) -> list[Recording]:
        """Read the archive without interrupting the camera's RPC session."""
        async with self._lock:
            await self._ensure_connected()
            return await self.client.list_recordings(start, end)

    async def async_shutdown(self) -> None:
        """Close the persistent TCP 37777 connection cleanly."""
        self._stopping = True
        if self._clock_task is not None:
            self._clock_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._clock_task
            self._clock_task = None
        if self._unsub_events:
            self._unsub_events()
            self._unsub_events = None
        async with self._lock:
            await self.client.close()
