import json
from video_editor.ffmpeg_tools import export_lossless_multi_cut, export_lossless_sequence, probe_video
from video_editor.models import Segment, ProjectClip

in_a = ".tmp_test_exports/a.mp4"
in_b = ".tmp_test_exports/b.mp4"
out_single = ".tmp_test_exports/out_single_lossless.mkv"
out_seq = ".tmp_test_exports/out_sequence_lossless.mkv"

export_lossless_multi_cut(
    input_path=in_a,
    segments=[Segment(0.0, 1.0), Segment(3.0, 4.0)],
    output_path=out_single,
)

export_lossless_sequence(
    clips=[
        ProjectClip(in_a, 0.0, 1.0),
        ProjectClip(in_b, 2.0, 3.0),
        ProjectClip(in_a, 4.0, 5.0),
    ],
    output_path=out_seq,
)

single_info = probe_video(out_single)
seq_info = probe_video(out_seq)
print(json.dumps({
    "out_single": single_info.__dict__,
    "out_sequence": seq_info.__dict__,
}, indent=2))
