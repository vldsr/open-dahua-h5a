"""Remux Dahua archive packets and extract JPEG previews with PyAV."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from threading import Event
from time import monotonic

import av

_RTSP_OPTIONS = {
    "rtsp_transport": "tcp",
    "analyzeduration": "500000",
    "probesize": "131072",
}
_RTSP_TIMEOUT = (8.0, 6.0)
INIT_SEGMENT = "init.mp4"
SEGMENT_PATTERN = "segment_%d.m4s"


def remux_recording(url: str, duration: float, playlist: Path, stop: Event) -> None:
    """Copy H.264/H.265 video and optional AAC audio to a finite fMP4 HLS event."""
    deadline = monotonic() + 2 * duration + 30
    options = {
        "hls_segment_type": "fmp4",
        "hls_fmp4_init_filename": INIT_SEGMENT,
        "hls_time": "1",
        "hls_playlist_type": "event",
        "hls_flags": "independent_segments+temp_file",
        "hls_segment_filename": playlist.with_name(SEGMENT_PATTERN).as_posix(),
        # After gaps, FFmpeg can write negative composition offsets even
        # for packets with PTS >= DTS. fMP4 needs a signed trun for these.
        "hls_segment_options": "movflags=+negative_cts_offsets",
        "avoid_negative_ts": "make_zero",
    }
    with av.open(url, format="rtsp", options=_RTSP_OPTIONS, timeout=_RTSP_TIMEOUT) as source:
        video = next(iter(source.streams.video), None)
        if video is None or video.codec_context.name not in ("h264", "hevc"):
            raise ValueError("Unsupported archive video codec")
        audio = next(
            (stream for stream in source.streams.audio if stream.codec_context.name == "aac"),
            None,
        )
        streams = (video,) if audio is None else (video, audio)
        with av.open(playlist.as_posix(), mode="w", format="hls", options=options) as output:
            add_from_template = getattr(output, "add_stream_from_template", None)
            if add_from_template is None:
                # Home Assistant 2024.11 ships the older ha-av interface.
                output_streams = {stream.index: output.add_stream(template=stream) for stream in streams}
            else:
                output_streams = {stream.index: add_from_template(stream) for stream in streams}
            if video.codec_context.name == "hevc":
                output_streams[video.index].codec_context.codec_tag = "hvc1"

            start = None
            for packet in source.demux(*streams):
                if stop.is_set():
                    return
                if monotonic() >= deadline:
                    raise TimeoutError("Camera playback timed out")
                if not packet.size or packet.time_base is None:
                    continue
                is_video = packet.stream.index == video.index
                first_keyframe = start is None and is_video and packet.is_keyframe
                if start is None and not first_keyframe:
                    continue
                # Dahua RTSP can omit timestamps on the first keyframe.
                if first_keyframe and packet.pts is None and packet.dts is None:
                    frame_ticks = packet.duration or int(1 / (video.average_rate or 25) / packet.time_base)
                    packet.pts = (video.start_time or 0) - frame_ticks
                if packet.dts is None:
                    packet.dts = packet.pts
                if packet.dts is None:
                    continue
                if packet.pts is None:
                    packet.pts = packet.dts
                timestamp = packet.dts * packet.time_base
                if first_keyframe:
                    start = timestamp
                if timestamp - start >= duration:
                    if is_video:
                        break
                    continue
                packet.stream = output_streams[packet.stream.index]
                output.mux(packet)


def read_thumbnail(url: str, offset: float, stop: Event) -> bytes:
    """Encode a small JPEG around the requested timestamp."""
    deadline = monotonic() + 20
    first_time = None
    preview = None
    with av.open(url, format="rtsp", options=_RTSP_OPTIONS, timeout=_RTSP_TIMEOUT) as source:
        for frame in source.decode(video=0):
            if stop.is_set():
                return b""
            if monotonic() >= deadline:
                raise TimeoutError("Camera thumbnail timed out")
            preview = frame
            if frame.time is not None:
                if first_time is None:
                    first_time = frame.time
                if frame.time - first_time >= offset:
                    break
    if preview is None:
        return b""
    encoder = av.CodecContext.create("mjpeg", "w")
    encoder.width = 320
    encoder.height = max(2, round(preview.height / preview.width * 160) * 2)
    encoder.pix_fmt = "yuvj420p"
    encoder.time_base = Fraction(1, 25)
    preview = preview.reformat(width=encoder.width, height=encoder.height, format=encoder.pix_fmt)
    preview.pts = 0
    return b"".join(bytes(packet) for packet in encoder.encode(preview))
