"""Browse and play recordings stored on Dahua H5A cameras."""

from __future__ import annotations

import asyncio
from calendar import monthrange
from collections import OrderedDict
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from functools import partial
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event
from typing import TypeVar

from aiohttp import web
import av
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api import DahuaH5AClient, DahuaH5AError, DahuaRpcError, Recording
from .const import DOMAIN
from .recording_media import INIT_SEGMENT, read_thumbnail, remux_recording

_TITLE = "Dahua H5A Recordings"
_PLAYLIST_TYPE = "application/x-mpegURL"
_PLAYBACK_PATH = "/api/dahua_h5a/recordings/{entry_id}/{filename}/{asset}"
_PLAYLIST = "index.m3u8"
_THUMBNAIL = "thumbnail.jpg"
_THUMBNAIL_CACHE_SIZE = 128
_SEGMENT_NAME = re.compile(r"segment_[0-9]+\.m4s")
_INITIALIZATION_TAG = f'#EXT-X-MAP:URI="{INIT_SEGMENT}"'
_RECORDING_CACHE_GRACE = timedelta(hours=1)
_PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}
_MediaResult = TypeVar("_MediaResult")


def _parse_recording_filename(filename: str) -> Recording:
    start, end = filename.removesuffix(".mp4").split("__")
    recording = Recording(
        datetime.strptime(start, "%Y-%m-%d_%H-%M-%S"),
        datetime.strptime(end, "%Y-%m-%d_%H-%M-%S"),
    )
    if recording.end <= recording.start or recording.filename != filename:
        raise ValueError("Invalid recording filename")
    return recording


def _folder(
    title: str,
    identifier: str | None,
    children: list[BrowseMediaSource] | None = None,
) -> BrowseMediaSource:
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=identifier,
        media_class=MediaClass.DIRECTORY,
        media_content_type="",
        title=title,
        can_play=False,
        can_expand=True,
        children=children,
    )


async def async_get_media_source(hass: HomeAssistant) -> DahuaH5AMediaSource:
    """Set up the camera archive media source."""
    hass.http.register_view(RecordingView(hass))
    return DahuaH5AMediaSource(hass)


class DahuaH5AMediaSource(MediaSource):
    """Expose a calendar of recordings for each configured camera."""

    name = _TITLE

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse cameras, calendar months, or a day's videos."""
        cameras = self.hass.data.get(DOMAIN, {})
        if not item.identifier:
            return _folder(
                _TITLE, None,
                [_folder(camera.config_entry.title, entry_id) for entry_id, camera in cameras.items()],
            )

        entry_id, _, location = item.identifier.partition("/")
        camera = cameras.get(entry_id)
        if camera is None:
            raise BrowseError("Camera is unavailable")

        today = dt_util.now().date()
        if not location or location.startswith("month/"):
            try:
                month = date.fromisoformat(location[6:]) if location else today.replace(day=1)
            except ValueError as err:
                raise BrowseError("Invalid archive month") from err
            if month.day != 1 or month > today:
                raise BrowseError("Invalid archive month")
            last_day = min(month.replace(day=monthrange(month.year, month.month)[1]), today)
            children = [
                _folder(day.isoformat(), f"{entry_id}/{day.isoformat()}")
                for day in (month.replace(day=n) for n in range(last_day.day, 0, -1))
            ]
            if month > date.min:
                previous = (month - timedelta(days=1)).replace(day=1)
                children.append(_folder(f"{previous:%Y-%m}", f"{entry_id}/month/{previous.isoformat()}"))
            title = f"{month:%Y-%m}" if location else camera.config_entry.title
            return _folder(title, item.identifier, children)

        try:
            day = date.fromisoformat(location)
        except ValueError as err:
            raise BrowseError("Invalid archive date") from err
        try:
            recordings = await camera.async_list_recordings(
                datetime.combine(day, time.min), datetime.combine(day, time(23, 59, 59)),
            )
        except DahuaRpcError as err:
            code = err.error.get("code") if isinstance(err.error, dict) else err.error
            detail = f"{err.method}, RPC {code}" if type(code) is int else err.method
            raise BrowseError(f"Could not read the camera archive ({detail})") from err
        except DahuaH5AError as err:
            raise BrowseError(f"Could not read the camera archive ({type(err).__name__})") from err
        filenames = sorted({recording.filename for recording in recordings}, reverse=True)
        return _folder(
            day.isoformat(), item.identifier,
            [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"{entry_id}/{day.isoformat()}/{filename}",
                    media_class=MediaClass.VIDEO,
                    media_content_type=_PLAYLIST_TYPE,
                    title=filename,
                    thumbnail=async_sign_path(
                        self.hass,
                        _PLAYBACK_PATH.format(entry_id=entry_id, filename=filename, asset=_THUMBNAIL),
                        _RECORDING_CACHE_GRACE,
                    ),
                    can_play=True,
                    can_expand=False,
                )
                for filename in filenames
            ],
        )

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Return a signed Home Assistant URL without camera credentials."""
        entry_id, _, location = (item.identifier or "").partition("/")
        if entry_id not in self.hass.data.get(DOMAIN, {}):
            raise Unresolvable("Camera is unavailable")
        folder, separator, filename = location.rpartition("/")
        try:
            # Existing automations may still use the original ID without a date folder.
            if separator and date.fromisoformat(folder).isoformat() != folder:
                raise ValueError("Invalid archive date")
            recording = _parse_recording_filename(filename)
        except ValueError as err:
            raise Unresolvable("Invalid recording") from err
        path = _PLAYBACK_PATH.format(entry_id=entry_id, filename=filename, asset=_PLAYLIST)
        # The player reloads this URL as new fragments become available.
        expires = _RECORDING_CACHE_GRACE + 3 * (recording.end - recording.start)
        return PlayMedia(async_sign_path(self.hass, path, expires), _PLAYLIST_TYPE)


@dataclass
class _RecordingStream:
    """Share one archive session and its HLS files across requests."""

    task: asyncio.Task[None] = field(init=False)
    playlist: Path | None = None


class RecordingView(HomeAssistantView):
    """Serve the camera's archived video and its thumbnail."""

    url = _PLAYBACK_PATH
    name = "api:dahua_h5a:recordings"

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._streams: dict[tuple[DahuaH5AClient, Recording], _RecordingStream] = {}
        self._thumbnails: OrderedDict[tuple[DahuaH5AClient, Recording], bytes] = OrderedDict()
        self._thumbnail_lock = asyncio.Lock()

    async def get(
        self, request: web.Request, entry_id: str, filename: str, asset: str,
    ) -> web.StreamResponse:
        camera = self.hass.data.get(DOMAIN, {}).get(entry_id)
        if camera is None:
            raise web.HTTPNotFound
        try:
            recording = _parse_recording_filename(filename)
        except ValueError:
            raise web.HTTPNotFound from None

        key = (camera.client, recording)
        if asset == _THUMBNAIL:
            return web.Response(
                body=await self._get_thumbnail(key),
                content_type="image/jpeg",
                headers={"Cache-Control": "private, max-age=3600"},
            )

        if asset != _PLAYLIST:
            stream = self._streams.get(key)
            if stream is None or stream.playlist is None or (
                asset != INIT_SEGMENT and not _SEGMENT_NAME.fullmatch(asset)
            ):
                raise web.HTTPNotFound
            return web.FileResponse(
                stream.playlist.with_name(asset),
                headers={**_PRIVATE_HEADERS, "Content-Type": "video/mp4"},
            )

        for _ in range(2):
            stream = self._streams.get(key)
            if stream is None:
                stream = self._streams[key] = _RecordingStream()
                stream.task = self.hass.async_create_background_task(
                    self._prepare_stream(*key, stream), "Prepare Dahua H5A recording", eager_start=False,
                )
            playlist = await self._read_playlist(stream)
            if playlist is not None:
                break
            # The temporary files can disappear independently of the in-memory cache.
            if self._streams.get(key) is stream:
                self._streams.pop(key)
        else:
            raise web.HTTPBadGateway(text="Camera recording is empty")

        duration = recording.end - recording.start
        expires = _RECORDING_CACHE_GRACE + duration
        lines = playlist.splitlines()
        # An in-progress EVENT playlist otherwise starts near the live edge in some players.
        lines.insert(1, "#EXT-X-START:TIME-OFFSET=0,PRECISE=YES")
        for index, line in enumerate(lines):
            if _SEGMENT_NAME.fullmatch(line):
                path = _PLAYBACK_PATH.format(entry_id=entry_id, filename=filename, asset=line)
                lines[index] = async_sign_path(self.hass, path, expires)
            elif line == _INITIALIZATION_TAG:
                path = _PLAYBACK_PATH.format(entry_id=entry_id, filename=filename, asset=INIT_SEGMENT)
                lines[index] = f'#EXT-X-MAP:URI="{async_sign_path(self.hass, path, expires)}"'
        return web.Response(
            text="\n".join(lines) + "\n",
            content_type=_PLAYLIST_TYPE,
            headers={
                **_PRIVATE_HEADERS,
                "X-Dahua-Recording-Duration": str(int(duration.total_seconds())),
            },
        )

    async def _read_playlist(self, stream: _RecordingStream) -> str | None:
        """Wait for the first atomically published segment."""
        while True:
            finished = stream.task.done()
            if finished:
                stream.task.result()
            if stream.playlist is not None:
                with suppress(FileNotFoundError):
                    return await self.hass.async_add_executor_job(
                        partial(stream.playlist.read_text, encoding="utf-8"),
                    )
            if finished:
                return None
            # asyncio.wait leaves the shared producer running if a viewer disconnects.
            await asyncio.wait({stream.task}, timeout=0.1)

    async def _prepare_stream(
        self, client: DahuaH5AClient, recording: Recording, stream: _RecordingStream,
    ) -> None:
        """Produce segments in the background and retain them for seeking."""
        key = (client, recording)
        directory = None
        try:
            directory = await self.hass.async_add_executor_job(
                partial(TemporaryDirectory, prefix="dahua-h5a-")
            )
            stream.playlist = Path(directory.name) / _PLAYLIST
            await self._run_media_job(
                partial(
                    remux_recording, client.get_recording_url(recording),
                    (recording.end - recording.start).total_seconds(), stream.playlist,
                )
            )
            if not await self.hass.async_add_executor_job(stream.playlist.is_file):
                raise web.HTTPBadGateway(text="Camera recording is empty")
        except BaseException:
            if self._streams.get(key) is stream:
                self._streams.pop(key)
            if directory is not None:
                await self.hass.async_add_executor_job(directory.cleanup)
            raise

        keep_for = _RECORDING_CACHE_GRACE + (recording.end - recording.start)
        asyncio.get_running_loop().call_later(
            keep_for.total_seconds(), self._expire_stream, key, stream, directory,
        )

    def _expire_stream(
        self, key: tuple[DahuaH5AClient, Recording], stream: _RecordingStream,
        directory: TemporaryDirectory,
    ) -> None:
        """Release the temporary stream files after the playback window."""
        if self._streams.get(key) is stream:
            self._streams.pop(key)
        self.hass.async_add_executor_job(directory.cleanup)

    async def _get_thumbnail(self, key: tuple[DahuaH5AClient, Recording]) -> bytes:
        """Extract one frame on demand and share it across gallery requests."""
        if key not in self._thumbnails:
            # Limit archive connections when a gallery requests many covers at once.
            async with self._thumbnail_lock:
                if key not in self._thumbnails:
                    client, recording = key
                    duration = (recording.end - recording.start).total_seconds()
                    offset = min(5.0, duration - 0.5)
                    image = await self._run_media_job(
                        partial(read_thumbnail, client.get_recording_url(recording), offset),
                    )
                    if not image:
                        raise web.HTTPBadGateway(text="Camera recording has no thumbnail frame")
                    self._thumbnails[key] = image
                    if len(self._thumbnails) > _THUMBNAIL_CACHE_SIZE:
                        self._thumbnails.popitem(last=False)
        self._thumbnails.move_to_end(key)
        return self._thumbnails[key]

    async def _run_media_job(self, job: Callable[[Event], _MediaResult]) -> _MediaResult:
        """Run blocking media I/O off the event loop and stop it before cleanup."""
        stop = Event()
        future = self.hass.async_add_executor_job(job, stop)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            stop.set()
            with suppress(av.FFmpegError, OSError, ValueError):
                await future
            raise
        except TimeoutError:
            raise web.HTTPGatewayTimeout(text="Camera playback timed out") from None
        except (av.FFmpegError, OSError, ValueError):
            raise web.HTTPBadGateway(text="Camera recording is unavailable") from None
