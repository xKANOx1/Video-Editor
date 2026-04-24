from __future__ import annotations


def parse_time_to_seconds(value: str) -> float:
    text = value.strip()
    if not text:
        raise ValueError("Time value is empty")

    if ":" not in text:
        seconds = float(text)
        if seconds < 0:
            raise ValueError("Time must be >= 0")
        return seconds

    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError("Use SS, MM:SS or HH:MM:SS.mmm")

    parts = [p.strip() for p in parts]
    if any(not p for p in parts):
        raise ValueError("Invalid time format")

    parts = [float(p) for p in parts]
    while len(parts) < 3:
        parts.insert(0, 0.0)

    hours, minutes, seconds = parts
    # Accept flexible values like 30:90 (interpreted as 31:30).
    total = hours * 3600 + minutes * 60 + seconds
    if total < 0:
        raise ValueError("Time must be >= 0")
    return total


def format_seconds(value: float) -> str:
    total_ms = int(round(max(0.0, value) * 1000))
    hours = total_ms // 3_600_000
    total_ms %= 3_600_000
    minutes = total_ms // 60_000
    total_ms %= 60_000
    seconds = total_ms // 1000
    millis = total_ms % 1000
    return f"{hours:02}:{minutes:02}:{seconds:02}.{millis:03}"


def format_bytes(num_bytes: int) -> str:
    value = float(num_bytes)
    units = ["B", "KB", "MB", "GB", "TB"]
    unit = units[0]
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            break
        value /= 1024.0
    return f"{value:.2f} {unit}"
