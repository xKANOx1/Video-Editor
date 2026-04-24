import json
from pathlib import Path
from tkinter import Tk

from video_editor.app import VideoEditorApp
from video_editor.models import ProjectClip, Segment


def segs_to_list(segs):
    return [[round(s.start_seconds, 3), round(s.end_seconds, 3)] for s in segs]


a = str(Path('.tmp_test_exports/a.mp4').resolve())
b = str(Path('.tmp_test_exports/b.mp4').resolve())

root = Tk()
root.withdraw()

results = {}
try:
    app = VideoEditorApp(root)
    app._add_media_paths([a, b])

    app.keep_ranges = [Segment(0, 1)]
    app.cut_ranges = [Segment(0.2, 0.3)]
    app._record_history()

    app._set_active_media(b)
    app.keep_ranges = [Segment(0.5, 1.5)]
    app.cut_ranges = [Segment(0.6, 0.7)]
    app._record_history()

    app._set_active_media(a)

    recovered = {
        'a': {
            'keep': segs_to_list(app.keep_ranges),
            'cut': segs_to_list(app.cut_ranges),
        },
        'b': {
            'keep': segs_to_list(app.source_keep_ranges.get(b, [])),
            'cut': segs_to_list(app.source_cut_ranges.get(b, [])),
        },
    }

    app.project_clips = [
        ProjectClip(source_path=b, start_seconds=0, end_seconds=1),
        ProjectClip(source_path=a, start_seconds=1, end_seconds=2),
    ]
    app._start_sequence_preview()

    first_clip_source = str(Path(app.preview_sequence_clips[0].source_path).resolve()) if app.preview_sequence_clips else None
    preview_index = app.preview_sequence_index

    expected_a = {'keep': [[0, 1]], 'cut': [[0.2, 0.3]]}
    expected_b = {'keep': [[0.5, 1.5]], 'cut': [[0.6, 0.7]]}

    pass_persist = recovered['a'] == expected_a and recovered['b'] == expected_b
    pass_preview_first = first_clip_source == b and preview_index == 0

    results = {
        'recovered_ranges': recovered,
        'preview': {
            'first_clip_source': first_clip_source,
            'preview_sequence_index': preview_index,
        },
        'PASS_FAIL': {
            'persistencia_rangos_por_video': 'PASS' if pass_persist else 'FAIL',
            'primer_clip_preview_respeta_orden': 'PASS' if pass_preview_first else 'FAIL',
        },
    }
finally:
    try:
        root.destroy()
    except Exception:
        pass

print(json.dumps(results, ensure_ascii=False))
