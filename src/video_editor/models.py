from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List


@dataclass(frozen=True)
class Segment:
    start_seconds: float
    end_seconds: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end_seconds - self.start_seconds)


@dataclass(frozen=True)
class VideoInfo:
    path: str
    duration_seconds: float
    width: int
    height: int
    frame_rate: float
    codec_name: str
    audio_codec_name: str
    container_name: str
    size_bytes: int


@dataclass(frozen=True)
class ProjectClip:
    source_path: str
    start_seconds: float
    end_seconds: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end_seconds - self.start_seconds)


def normalize_segments(segments: Iterable[Segment]) -> List[Segment]:
    ordered = sorted(segments, key=lambda s: (s.start_seconds, s.end_seconds))
    if not ordered:
        return []

    merged: List[Segment] = [ordered[0]]
    for seg in ordered[1:]:
        prev = merged[-1]
        if seg.start_seconds <= prev.end_seconds:
            merged[-1] = Segment(
                start_seconds=prev.start_seconds,
                end_seconds=max(prev.end_seconds, seg.end_seconds),
            )
        else:
            merged.append(seg)
    return merged
