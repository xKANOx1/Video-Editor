# Lossless Video Editor (Desktop)

A desktop app focused on three goals:

1. Works with very large files without UI freezing.
2. Supports one or multiple trims (multi-cut).
3. Exports without quality loss using FFmpeg.

Now it also supports building one project from multiple source videos with custom clip order.

## Features

- No in-memory video loading: metadata only, processing done by FFmpeg.
- Background export thread so the app stays responsive.
- Multi-cut workflow with segment normalization (sort + merge overlaps).
- Multi-source media pool: load and switch between multiple videos in one project.
- Ordered project sequence: insert clips from different source videos and reorder them (up/down).
- Cut workflow is delete-based: mark the ranges you want to remove, and the app exports everything else.
- Undo/redo support for cut edits.
- Selected cut range is highlighted on the timeline.
- Real-time visual preview inside the app (play, pause, seek).
- Playback speed control (0.25x to 2.0x).
- Timeline bar showing all kept segments.
- Result preview mode that plays the final edited sequence before export.
- Stable fixed preview viewport to avoid UI resizing while playing.
- Export Lossless uses frame-accurate trim/concat with lossless-quality video settings.
- Additional compressed HQ export mode with adjustable target size percentage.
- Live approximate output size estimate for compressed export.
- If available, FFmpeg will use `h264_nvenc` automatically for faster GPU export.
- Progress bar and live FFmpeg logs.

## Requirements

- Windows 10/11 (or any OS with Python + tkinter + FFmpeg)
- Python 3.10+
- FFmpeg and FFprobe available in PATH

Check FFmpeg installation:

```powershell
ffmpeg -version
ffprobe -version
```

Or use the helper script:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\check_ffmpeg.ps1
```

## Run

From the workspace root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -r requirements.txt
python src/main.py
```

Quick start script:

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

## Usage

1. Click **Add Video(s)** and load one or more source videos.
2. Use **Play/Pause** and the seek bar to inspect the source.
3. Select the active source from the media pool and mark Start/End (`SS`, `MM:SS`, or `HH:MM:SS.mmm`).
4. Use **Add Clip to Sequence** to insert the clip into the project timeline.
5. Reorder clips with **Move Up / Move Down**.
6. Keep **Export Lossless** for maximum fidelity.
7. Use **Compressed size target** + **Export Compressed HQ** to reduce file size while preserving visual quality.

## Quality Notes

- Export Lossless uses frame-accurate trim/concat and preserves visual quality.
- Lossless output can be significantly larger than compressed exports.
- Compressed HQ mode uses high-quality H.264 settings and a conservative quality floor.
- For best compatibility and fully lossless audio, use `.mkv` as the output container.

## Project Structure

- `src/main.py`: app entrypoint
- `src/video_editor/app.py`: Tkinter UI + background job wiring
- `src/video_editor/ffmpeg_tools.py`: FFmpeg probe and lossless export engine
- `src/video_editor/models.py`: data models and segment normalization
- `src/video_editor/time_utils.py`: time parsing and formatting helpers
