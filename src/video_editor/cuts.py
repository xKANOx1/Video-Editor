from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List

from .models import Segment


def normalize_and_merge_ranges(segments: Iterable[Segment]) -> List[Segment]:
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


def invert_cut_ranges(total_duration: float, cut_ranges: Iterable[Segment]) -> List[Segment]:
    cuts = normalize_and_merge_ranges(cut_ranges)
    keep_ranges: List[Segment] = []
    cursor = 0.0

    for cut in cuts:
        start = max(0.0, min(total_duration, cut.start_seconds))
        end = max(0.0, min(total_duration, cut.end_seconds))
        if end <= start:
            continue
        if cursor < start:
            keep_ranges.append(Segment(cursor, start))
        cursor = max(cursor, end)

    if cursor < total_duration:
        keep_ranges.append(Segment(cursor, total_duration))

    return [seg for seg in keep_ranges if seg.duration > 0]
