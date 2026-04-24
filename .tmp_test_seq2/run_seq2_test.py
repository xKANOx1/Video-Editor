import json
import subprocess
from pathlib import Path

from video_editor.ffmpeg_tools import probe_video, export_lossless_sequence, export_high_quality_sequence
from video_editor.models import ProjectClip


def parse_fps(rate_text: str) -> float:
    if not rate_text or '/' not in rate_text:
        return 0.0
    n, d = rate_text.split('/', 1)
    try:
        n_f = float(n)
        d_f = float(d)
        return n_f / d_f if d_f else 0.0
    except Exception:
        return 0.0


def ffprobe_out(path: Path) -> dict:
    cmd = [
        'ffprobe', '-v', 'error',
        '-show_streams', '-show_format',
        '-print_format', 'json',
        str(path)
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f'ffprobe failed for {path}: {r.stderr.strip()}')
    payload = json.loads(r.stdout)
    v = next((s for s in payload.get('streams', []) if s.get('codec_type') == 'video'), {})
    fmt = payload.get('format', {})
    fps = parse_fps(str(v.get('avg_frame_rate') or v.get('r_frame_rate') or '0/1'))
    return {
        'duration': float(fmt.get('duration', 0.0) or 0.0),
        'fps': fps,
        'avg_frame_rate': str(v.get('avg_frame_rate', '')),
        'r_frame_rate': str(v.get('r_frame_rate', '')),
    }


base = Path('.tmp_test_seq2')
s1 = base / 's1.mp4'
s2 = base / 's2.mp4'
out_lossless = base / 'out_lossless_seq.mp4'
out_hq = base / 'out_hq_seq.mp4'
out_hq_90 = base / 'out_hq_seq_90.mp4'

info1 = probe_video(str(s1))
info2 = probe_video(str(s2))
print(f'probe_video s1 fps={info1.frame_rate:.6f}')
print(f'probe_video s2 fps={info2.frame_rate:.6f}')

clips = [
    ProjectClip(str(s1), 0.0, 1.5),
    ProjectClip(str(s2), 0.2, 2.2),
]
source_infos = {
    str(s1): info1,
    str(s2): info2,
}

all_logs = []

for out in [out_lossless, out_hq, out_hq_90]:
    if out.exists():
        out.unlink()

export_lossless_sequence(
    clips=clips,
    output_path=str(out_lossless),
    target_fps=None,
    log_cb=lambda line: all_logs.append(f'lossless:{line}')
)

export_high_quality_sequence(
    clips=clips,
    output_path=str(out_hq),
    source_infos=source_infos,
    quality_percent=95,
    target_fps=None,
    log_cb=lambda line: all_logs.append(f'hq95:{line}')
)

export_high_quality_sequence(
    clips=clips,
    output_path=str(out_hq_90),
    source_infos=source_infos,
    quality_percent=95,
    target_fps=90,
    log_cb=lambda line: all_logs.append(f'hq90:{line}')
)

outs = {
    'out_lossless_seq.mp4': ffprobe_out(out_lossless),
    'out_hq_seq.mp4': ffprobe_out(out_hq),
    'out_hq_seq_90.mp4': ffprobe_out(out_hq_90),
}

has_no_packets = any('no packets' in line.lower() for line in all_logs)

for name, meta in outs.items():
    print(f"ffprobe {name} duration={meta['duration']:.6f}s fps={meta['fps']:.6f} avg_frame_rate={meta['avg_frame_rate']} r_frame_rate={meta['r_frame_rate']}")

for name, meta in outs.items():
    exists = (base / name).exists()
    dur_ok = abs(meta['duration'] - 3.5) <= 0.4
    fps_ok = True
    if name == 'out_hq_seq_90.mp4':
        fps_ok = abs(meta['fps'] - 90.0) <= 2.0
    passed = exists and dur_ok and fps_ok and (not has_no_packets)
    print(f"RESULT {name} PASS={passed} exists={exists} duration_ok={dur_ok} fps_ok={fps_ok} reported_fps={meta['fps']:.6f}")

print(f"RESULT no_packets_error_present={has_no_packets}")
