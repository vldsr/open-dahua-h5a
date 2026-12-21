"""Clock management on an existing authenticated DVRIP session."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import time
from typing import Any

from .exceptions import DahuaH5AError, DahuaRpcError
from .protocol import DahuaNetSdkProtocolClient

_LOGGER = logging.getLogger(__name__)
_READ = "global.getCurrentTime"
_WRITE = "global.setCurrentUTC"


@dataclass(frozen=True)
class ClockSample:
    camera_local: str | None
    camera_utc: int
    system_utc: int
    drift_seconds: int


class CameraClock:
    """Serialize read/write/verify and cache capability per client."""

    def __init__(self, protocol: DahuaNetSdkProtocolClient) -> None:
        self.protocol = protocol
        self._lock = asyncio.Lock()
        self._probed = False
        self._rejections = 0
        self._warnings: set[str] = set()
        self.readable = True
        self.writable = True
        self.sample: ClockSample | None = None
        self.last_sync: int | None = None

    def _warn(self, message: str) -> None:
        if message not in self._warnings:
            _LOGGER.warning("%s", message)
            self._warnings.add(message)

    async def _probe(self) -> None:
        self._probed = True
        try:
            response = await self.protocol.rpc("global.listMethod", reconnect=False)
        except (DahuaH5AError, OSError, asyncio.TimeoutError):
            return
        if not isinstance(response, dict) or response.get("result") is not True:
            return
        params = response.get("params")
        methods = params.get("method") if isinstance(params, dict) else None
        if isinstance(methods, list) and _READ in methods and _WRITE not in methods:
            self.writable = False
            self._warn("Camera does not support global.setCurrentUTC")

    def _reject_write(self) -> None:
        self._rejections += 1
        if self._rejections >= 3:
            self.writable = False
            self._warn("Camera UTC writes disabled after three unsuccessful corrections")

    async def _call(self, method: str, params: dict | None = None) -> Any:
        try:
            response = await self.protocol.rpc(method, params, reconnect=False)
            if not isinstance(response, dict):
                raise DahuaH5AError("Invalid clock response")
            if response.get("result") is True:
                return response.get("params")
            raise DahuaRpcError(method, response.get("error"))
        except DahuaRpcError as err:
            error = str(err.error).lower().replace(" ", "")
            unsupported = any(
                token in error for token in
                ("interfacenotfound", "methodnotfound", "notsupported", "-32601")
            )
            if method == _READ and unsupported:
                self.readable = self.writable = False
            if method == _WRITE:
                if unsupported:
                    self.writable = False
                    self._warn("Camera does not support global.setCurrentUTC")
                else:
                    self._reject_write()
            raise DahuaH5AError(f"Camera rejected {method}") from None

    async def _read(self) -> ClockSample:
        self.sample = None
        start = time.monotonic()
        params = await self._call(_READ)
        # Compare integer seconds at the midpoint of the round trip.
        system = int(time.time() - (time.monotonic() - start) / 2)
        utc = params.get("utc") if isinstance(params, dict) else None
        if type(utc) is not int or not 0 <= utc < 4102444800:
            raise DahuaH5AError("Invalid camera UTC timestamp")
        local = params.get("time")
        self.sample = ClockSample(
            local if isinstance(local, str) else None, utc, system, utc - system
        )
        _LOGGER.debug("Camera time drift: %d seconds", self.sample.drift_seconds)
        return self.sample

    async def check(
        self,
        *,
        automatic: bool = False,
        force: bool = False,
        threshold: int = 5,
        on_before: Callable[[ClockSample], None] | None = None,
    ) -> tuple[ClockSample, ClockSample | None]:
        """Return the initial reading and, after a correction, the verified reading."""
        async with self._lock:
            if not self._probed:
                await self._probe()
            if not self.readable:
                raise DahuaH5AError("Camera does not support reading UTC")
            before = await self._read()
            if on_before is not None:
                on_before(before)
            if not force:
                if not automatic or not self.writable:
                    return before, None
                if abs(before.drift_seconds) <= threshold:
                    _LOGGER.debug("Camera time is within configured threshold")
                    return before, None
            if not self.writable:
                raise DahuaH5AError("Camera UTC write unavailable")
            target = int(time.time())
            # Reject an uninitialized host clock or a jump during sampling.
            if not (
                1577836800 <= target < 4102444800
                and 1577836800 <= before.system_utc < 4102444800
                and abs(target - before.system_utc) <= 5
            ):
                raise DahuaH5AError("Unreliable system UTC timestamp")
            await self._call(_WRITE, {"utc": target})
            try:
                after = await self._read()
                if abs(after.drift_seconds) > threshold:
                    self._reject_write()
                    raise DahuaH5AError("Camera time verification failed")
            except (DahuaH5AError, OSError, asyncio.TimeoutError):
                self._warn("Camera time verification failed")
                raise
            self._rejections = 0
            self.last_sync = target
            self._warnings.clear()
            _LOGGER.info(
                "Camera time synchronized successfully. Previous drift: %d seconds. "
                "Current drift: %d seconds.", before.drift_seconds, after.drift_seconds
            )
            return before, after
