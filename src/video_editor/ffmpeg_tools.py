from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from functools import lru_cache
from typing import Callable, Iterable, List, Optional

from .models import ProjectClip, Segment, VideoInfo

ProgressCallback = Callable[[float], None]
LogCallback = Callable[[str], None]

_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


class FFmpegNotFoundError(RuntimeError):
    pass


class FFmpegExecutionError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _available_ffmpeg_encoders() -> set[str]:
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        check=False,
    )
    encoders: set[str] = set()
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("Encoders:"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            encoders.add(parts[1])
    return encoders


def _choose_video_encoder() -> tuple[str, list[str]]:
    encoders = _available_ffmpeg_encoders()
    if "h264_nvenc" in encoders:
        return "h264_nvenc", ["-rc", "constqp", "-qp", "0", "-preset", "p4"]
    return "libx264", ["-crf", "0", "-preset", "veryfast"]


def _choose_hq_video_encoder() -> tuple[str, list[str]]:
    encoders = _available_ffmpeg_encoders()
    if "h264_nvenc" in encoders:
        # VBR HQ with a quality floor. This gives smaller files while keeping visual fidelity.
        return "h264_nvenc", ["-rc", "vbr_hq", "-cq", "19", "-preset", "p5"]
    return "libx264", ["-preset", "slow", "-crf", "18"]


def ensure_ffmpeg_available() -> None:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise FFmpegNotFoundError(
            "FFmpeg/FFprobe not found in PATH. Install FFmpeg and add it to PATH."
        )


def probe_video(input_path: str) -> VideoInfo:
    ensure_ffmpeg_available()

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        input_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise FFmpegExecutionError(result.stderr.strip() or "Unable to probe input video")

    payload = json.loads(result.stdout)
    streams = payload.get("streams", [])
    fmt = payload.get("format", {})

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})

    fps_value = 0.0
    frame_rate_text = str(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0/1")
    if "/" in frame_rate_text:
        num_s, den_s = frame_rate_text.split("/", 1)
        try:
            num = float(num_s)
            den = float(den_s)
            if den > 0:
                fps_value = num / den
        except ValueError:
            fps_value = 0.0

    return VideoInfo(
        path=input_path,
        duration_seconds=float(fmt.get("duration", 0.0)),
        width=int(video_stream.get("width", 0) or 0),
        height=int(video_stream.get("height", 0) or 0),
        frame_rate=fps_value,
        codec_name=str(video_stream.get("codec_name", "unknown")),
        audio_codec_name=str(audio_stream.get("codec_name", "none")),
        container_name=str(fmt.get("format_name", "unknown")),
        size_bytes=int(fmt.get("size", 0) or 0),
    )


def _extract_ffmpeg_time_seconds(line: str) -> Optional[float]:
    match = _TIME_RE.search(line)
    if not match:
        return None
    h = int(match.group(1))
    m = int(match.group(2))
    s = float(match.group(3))
    return h * 3600 + m * 60 + s


def _run_ffmpeg_with_progress(
    cmd: List[str],
    *,
    expected_seconds: float,
    progress_cb: Optional[ProgressCallback],
    log_cb: Optional[LogCallback],
) -> None:
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        universal_newlines=True,
    )

    if not process.stderr:
        raise FFmpegExecutionError("Unable to read FFmpeg stderr")

    for raw_line in process.stderr:
        line = raw_line.strip()
        if log_cb and line:
            log_cb(line)
        if progress_cb and expected_seconds > 0:
            current = _extract_ffmpeg_time_seconds(line)
            if current is not None:
                ratio = min(1.0, max(0.0, current / expected_seconds))
                progress_cb(ratio)

    code = process.wait()
    if code != 0:
        raise FFmpegExecutionError(f"FFmpeg command failed with code {code}")


def _build_concat_filter(segment_list: list[Segment], has_audio: bool) -> str:
    filter_parts: List[str] = []
    concat_inputs: List[str] = []

    for index, seg in enumerate(segment_list):
        filter_parts.append(
            f"[0:v]trim=start={seg.start_seconds:.6f}:end={seg.end_seconds:.6f},setpts=PTS-STARTPTS[v{index}]"
        )
        concat_inputs.append(f"[v{index}]")
        if has_audio:
            filter_parts.append(
                f"[0:a]atrim=start={seg.start_seconds:.6f}:end={seg.end_seconds:.6f},asetpts=PTS-STARTPTS[a{index}]"
            )
            concat_inputs.append(f"[a{index}]")

    concat_streams = "".join(concat_inputs)
    concat_filter = f"{';'.join(filter_parts)};{concat_streams}concat=n={len(segment_list)}:v=1:a={1 if has_audio else 0}[outv]"
    if has_audio:
        concat_filter += "[outa]"
    return concat_filter


def estimate_high_quality_output_size_bytes(
    *,
    source_info: VideoInfo,
    kept_duration_seconds: float,
    quality_percent: int,
) -> int:
    if source_info.duration_seconds <= 0 or source_info.size_bytes <= 0 or kept_duration_seconds <= 0:
        return 0

    clamped_quality = max(45, min(95, int(quality_percent)))
    source_bitrate_bps = (source_info.size_bytes * 8.0) / source_info.duration_seconds

    # Keep a conservative quality floor so the "compressed" mode remains visually high quality.
    target_ratio = max(0.45, clamped_quality / 100.0)
    estimated_bitrate_bps = source_bitrate_bps * target_ratio
    estimated_size_bytes = int((estimated_bitrate_bps * kept_duration_seconds) / 8.0)
    return max(0, estimated_size_bytes)


def export_lossless_multi_cut(
    *,
    input_path: str,
    segments: Iterable[Segment],
    output_path: str,
    target_fps: Optional[float] = None,
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> None:
    ensure_ffmpeg_available()

    segment_list = list(segments)
    if not segment_list:
        raise ValueError("No segments to export")

    total_duration = sum(max(0.0, s.duration) for s in segment_list)
    if total_duration <= 0:
        raise ValueError("Segments duration must be > 0")

    output_parent = Path(output_path).resolve().parent
    output_parent.mkdir(parents=True, exist_ok=True)

    probe = probe_video(input_path)
    has_audio = probe.audio_codec_name != "none"
    concat_filter = _build_concat_filter(segment_list, has_audio)

    ext = Path(output_path).suffix.lower()
    video_encoder, video_opts = _choose_video_encoder()
    video_codec = ["-c:v", video_encoder] + video_opts
    audio_codec = ["-c:a", "flac"] if has_audio else ["-an"]
    if ext in {".mp4", ".m4v"}:
        audio_codec = ["-c:a", "aac", "-b:a", "320k"] if has_audio else ["-an"]

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-y",
        "-i",
        input_path,
        "-filter_complex",
        concat_filter,
        "-map",
        "[outv]",
    ]
    if has_audio:
        cmd += ["-map", "[outa]"]
    if target_fps and target_fps > 0:
        cmd += ["-r", f"{target_fps:.3f}"]
    cmd += video_codec + audio_codec + [output_path]

    _run_ffmpeg_with_progress(
        cmd,
        expected_seconds=total_duration,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    if progress_cb:
        progress_cb(1.0)


def export_high_quality_multi_cut(
    *,
    input_path: str,
    segments: Iterable[Segment],
    output_path: str,
    quality_percent: int,
    target_fps: Optional[float] = None,
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> None:
    ensure_ffmpeg_available()

    segment_list = list(segments)
    if not segment_list:
        raise ValueError("No segments to export")

    total_duration = sum(max(0.0, s.duration) for s in segment_list)
    if total_duration <= 0:
        raise ValueError("Segments duration must be > 0")

    output_parent = Path(output_path).resolve().parent
    output_parent.mkdir(parents=True, exist_ok=True)

    probe = probe_video(input_path)
    has_audio = probe.audio_codec_name != "none"
    concat_filter = _build_concat_filter(segment_list, has_audio)

    clamped_quality = max(45, min(95, int(quality_percent)))
    source_bitrate_bps = (probe.size_bytes * 8.0) / max(0.001, probe.duration_seconds)
    target_total_bitrate_bps = source_bitrate_bps * (clamped_quality / 100.0)

    # Reserve audio bitrate first to avoid starving voice/music clarity.
    target_audio_bitrate_bps = 192_000 if has_audio else 0
    target_video_bitrate_bps = max(500_000, target_total_bitrate_bps - target_audio_bitrate_bps)
    target_video_k = max(500, int(target_video_bitrate_bps / 1000))

    video_encoder, video_opts = _choose_hq_video_encoder()
    audio_codec = ["-c:a", "aac", "-b:a", "192k"] if has_audio else ["-an"]

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-y",
        "-i",
        input_path,
        "-filter_complex",
        concat_filter,
        "-map",
        "[outv]",
    ]
    if has_audio:
        cmd += ["-map", "[outa]"]
    if target_fps and target_fps > 0:
        cmd += ["-r", f"{target_fps:.3f}"]

    cmd += [
        "-c:v",
        video_encoder,
        "-b:v",
        f"{target_video_k}k",
        "-maxrate",
        f"{int(target_video_k * 1.2)}k",
        "-bufsize",
        f"{int(target_video_k * 2.0)}k",
        "-pix_fmt",
        "yuv420p",
    ] + video_opts + audio_codec + [output_path]

    _run_ffmpeg_with_progress(
        cmd,
        expected_seconds=total_duration,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    if progress_cb:
        progress_cb(1.0)


def export_lossless_sequence(
    *,
    clips: Iterable[ProjectClip],
    output_path: str,
    target_fps: Optional[float] = None,
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> None:
    ensure_ffmpeg_available()

    clip_list = [c for c in clips if c.duration > 0]
    if not clip_list:
        raise ValueError("No clips to export")

    total_duration = sum(c.duration for c in clip_list)
    if total_duration <= 0:
        raise ValueError("Clips duration must be > 0")

    output_parent = Path(output_path).resolve().parent
    output_parent.mkdir(parents=True, exist_ok=True)

    cmd: List[str] = ["ffmpeg", "-hide_banner", "-y"]
    has_audio_all = True
    source_infos: dict[str, VideoInfo] = {}
    normalized_clips: list[ProjectClip] = []
    for clip in clip_list:
        info = probe_video(clip.source_path)
        source_infos[clip.source_path] = info
        if info.audio_codec_name == "none":
            has_audio_all = False
        start = max(0.0, min(info.duration_seconds, clip.start_seconds))
        end = max(0.0, min(info.duration_seconds, clip.end_seconds))
        if end <= start:
            continue
        normalized_clips.append(ProjectClip(clip.source_path, start, end))
        cmd += ["-i", clip.source_path]

    clip_list = normalized_clips
    if not clip_list:
        raise ValueError("No valid clips to export after range normalization")

    max_width = max((info.width for info in source_infos.values() if info.width > 0), default=1920)
    max_height = max((info.height for info in source_infos.values() if info.height > 0), default=1080)
    target_width = max(2, (max_width // 2) * 2)
    target_height = max(2, (max_height // 2) * 2)

    chosen_fps = target_fps if target_fps and target_fps > 0 else 0.0
    if chosen_fps <= 0:
        chosen_fps = max((source_infos[c.source_path].frame_rate for c in clip_list if c.source_path in source_infos), default=30.0)
    chosen_fps = max(1.0, min(240.0, chosen_fps))

    filter_parts: List[str] = []
    concat_inputs: List[str] = []
    for idx, clip in enumerate(clip_list):
        src_info = source_infos.get(clip.source_path)
        need_scale = bool(
            src_info
            and src_info.width > 0
            and src_info.height > 0
            and (src_info.width != target_width or src_info.height != target_height)
        )
        video_chain = f"trim=start={clip.start_seconds:.6f}:end={clip.end_seconds:.6f},setpts=PTS-STARTPTS"
        if need_scale:
            video_chain += (
                f",scale={target_width}:{target_height}:force_original_aspect_ratio=decrease"
                f",pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black"
            )
        video_chain += f",fps={chosen_fps:.3f},format=yuv420p"
        filter_parts.append(
            f"[{idx}:v]{video_chain}[v{idx}]"
        )
        concat_inputs.append(f"[v{idx}]")
        if has_audio_all:
            filter_parts.append(
                f"[{idx}:a]atrim=start={clip.start_seconds:.6f}:end={clip.end_seconds:.6f},asetpts=PTS-STARTPTS,"
                f"aformat=sample_rates=48000:channel_layouts=stereo[a{idx}]"
            )
            concat_inputs.append(f"[a{idx}]")

    concat_filter = (
        f"{';'.join(filter_parts)};{''.join(concat_inputs)}"
        f"concat=n={len(clip_list)}:v=1:a={1 if has_audio_all else 0}[outv]"
    )
    if has_audio_all:
        concat_filter += "[outa]"

    cmd += ["-filter_complex", concat_filter, "-map", "[outv]"]
    if has_audio_all:
        cmd += ["-map", "[outa]"]

    video_encoder, video_opts = _choose_video_encoder()
    cmd += ["-r", f"{chosen_fps:.3f}"]
    cmd += ["-c:v", video_encoder] + video_opts
    if has_audio_all:
        cmd += ["-c:a", "flac"]
    else:
        cmd += ["-an"]
    cmd += [output_path]

    _run_ffmpeg_with_progress(
        cmd,
        expected_seconds=total_duration,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    if progress_cb:
        progress_cb(1.0)


def estimate_high_quality_sequence_size_bytes(
    *,
    clips: Iterable[ProjectClip],
    source_infos: dict[str, VideoInfo],
    quality_percent: int,
) -> int:
    clamped_quality = max(45, min(95, int(quality_percent)))
    total = 0
    for clip in clips:
        if clip.duration <= 0:
            continue
        info = source_infos.get(clip.source_path)
        if not info or info.duration_seconds <= 0 or info.size_bytes <= 0:
            continue
        source_bitrate = (info.size_bytes * 8.0) / info.duration_seconds
        target_ratio = max(0.45, clamped_quality / 100.0)
        total += int((source_bitrate * target_ratio * clip.duration) / 8.0)
    return max(0, total)


def export_high_quality_sequence(
    *,
    clips: Iterable[ProjectClip],
    output_path: str,
    source_infos: dict[str, VideoInfo],
    quality_percent: int,
    target_fps: Optional[float] = None,
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> None:
    ensure_ffmpeg_available()

    clip_list = [c for c in clips if c.duration > 0]
    if not clip_list:
        raise ValueError("No clips to export")

    total_duration = sum(c.duration for c in clip_list)
    if total_duration <= 0:
        raise ValueError("Clips duration must be > 0")

    output_parent = Path(output_path).resolve().parent
    output_parent.mkdir(parents=True, exist_ok=True)

    cmd: List[str] = ["ffmpeg", "-hide_banner", "-y"]
    has_audio_all = True
    local_source_infos: dict[str, VideoInfo] = {}
    normalized_clips: list[ProjectClip] = []
    for clip in clip_list:
        info = source_infos.get(clip.source_path)
        if not info:
            info = probe_video(clip.source_path)
        local_source_infos[clip.source_path] = info
        if info and info.audio_codec_name == "none":
            has_audio_all = False
        start = max(0.0, min(info.duration_seconds, clip.start_seconds))
        end = max(0.0, min(info.duration_seconds, clip.end_seconds))
        if end <= start:
            continue
        normalized_clips.append(ProjectClip(clip.source_path, start, end))
        cmd += ["-i", clip.source_path]

    clip_list = normalized_clips
    if not clip_list:
        raise ValueError("No valid clips to export after range normalization")

    max_width = max((info.width for info in local_source_infos.values() if info.width > 0), default=1920)
    max_height = max((info.height for info in local_source_infos.values() if info.height > 0), default=1080)
    target_width = max(2, (max_width // 2) * 2)
    target_height = max(2, (max_height // 2) * 2)

    chosen_fps = target_fps if target_fps and target_fps > 0 else 0.0
    if chosen_fps <= 0:
        chosen_fps = max((local_source_infos[c.source_path].frame_rate for c in clip_list if c.source_path in local_source_infos), default=30.0)
    chosen_fps = max(1.0, min(240.0, chosen_fps))

    filter_parts: List[str] = []
    concat_inputs: List[str] = []
    for idx, clip in enumerate(clip_list):
        src_info = local_source_infos.get(clip.source_path)
        need_scale = bool(
            src_info
            and src_info.width > 0
            and src_info.height > 0
            and (src_info.width != target_width or src_info.height != target_height)
        )
        video_chain = f"trim=start={clip.start_seconds:.6f}:end={clip.end_seconds:.6f},setpts=PTS-STARTPTS"
        if need_scale:
            video_chain += (
                f",scale={target_width}:{target_height}:force_original_aspect_ratio=decrease"
                f",pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black"
            )
        video_chain += f",fps={chosen_fps:.3f},format=yuv420p"
        filter_parts.append(
            f"[{idx}:v]{video_chain}[v{idx}]"
        )
        concat_inputs.append(f"[v{idx}]")
        if has_audio_all:
            filter_parts.append(
                f"[{idx}:a]atrim=start={clip.start_seconds:.6f}:end={clip.end_seconds:.6f},asetpts=PTS-STARTPTS,"
                f"aformat=sample_rates=48000:channel_layouts=stereo[a{idx}]"
            )
            concat_inputs.append(f"[a{idx}]")

    concat_filter = (
        f"{';'.join(filter_parts)};{''.join(concat_inputs)}"
        f"concat=n={len(clip_list)}:v=1:a={1 if has_audio_all else 0}[outv]"
    )
    if has_audio_all:
        concat_filter += "[outa]"

    clamped_quality = max(45, min(95, int(quality_percent)))
    total_source_bits = 0.0
    for clip in clip_list:
        info = local_source_infos.get(clip.source_path)
        if not info or info.duration_seconds <= 0:
            continue
        total_source_bits += (info.size_bytes * 8.0 / info.duration_seconds) * clip.duration
    baseline_bitrate = total_source_bits / max(0.001, total_duration)
    target_total_bitrate = baseline_bitrate * (clamped_quality / 100.0)

    target_audio_bitrate_bps = 192_000 if has_audio_all else 0
    target_video_bitrate_bps = max(500_000, target_total_bitrate - target_audio_bitrate_bps)
    target_video_k = max(500, int(target_video_bitrate_bps / 1000))

    video_encoder, video_opts = _choose_hq_video_encoder()

    cmd += ["-filter_complex", concat_filter, "-map", "[outv]"]
    if has_audio_all:
        cmd += ["-map", "[outa]"]
    cmd += ["-r", f"{chosen_fps:.3f}"]

    cmd += [
        "-c:v",
        video_encoder,
        "-b:v",
        f"{target_video_k}k",
        "-maxrate",
        f"{int(target_video_k * 1.2)}k",
        "-bufsize",
        f"{int(target_video_k * 2.0)}k",
        "-pix_fmt",
        "yuv420p",
    ] + video_opts

    if has_audio_all:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-an"]

    cmd += [output_path]

    _run_ffmpeg_with_progress(
        cmd,
        expected_seconds=total_duration,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    if progress_cb:
        progress_cb(1.0)
