from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from tkinter import (
    END,
    LEFT,
    RIGHT,
    BOTH,
    TclError,
    X,
    Y,
    filedialog,
    messagebox,
    StringVar,
    Tk,
)
from tkinter import Canvas, ttk

import cv2
from PIL import Image, ImageTk

from .ffmpeg_tools import (
    FFmpegExecutionError,
    FFmpegNotFoundError,
    estimate_high_quality_output_size_bytes,
    estimate_high_quality_sequence_size_bytes,
    export_high_quality_sequence,
    export_high_quality_multi_cut,
    export_lossless_sequence,
    export_lossless_multi_cut,
    probe_video,
)
from .cuts import normalize_and_merge_ranges
from .models import ProjectClip, Segment, VideoInfo
from .time_utils import format_bytes, format_seconds, parse_time_to_seconds


class VideoEditorApp:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title("Video Editor - Lossless Multi-Cut")
        self.root.geometry("1250x860")

        self.input_path_var = StringVar()
        self.output_path_var = StringVar()
        self.start_var = StringVar(value="00:00:00.000")
        self.end_var = StringVar(value="00:00:10.000")
        self.compression_estimate_var = StringVar(value="Approx compressed size: -")
        self.compression_percent_var = StringVar(value="70%")
        self.export_fps_var = StringVar(value="Auto (highest source FPS)")
        self.range_mode_var = StringVar(value="Mode: Keep Clip (Start/End)")
        self.range_count_var = StringVar(value="Keep clips: 0 | Remove ranges: 0")

        self.video_info: VideoInfo | None = None
        self.cut_ranges: list[Segment] = []
        self.keep_ranges: list[Segment] = []
        self.active_range_mode = "keep"
        self.history: list[tuple[list[Segment], list[Segment]]] = [([], [])]
        self.history_index = 0
        self.selected_cut_index: int | None = None
        self.selected_keep_index: int | None = None
        self.media_infos: dict[str, VideoInfo] = {}
        self.media_order: list[str] = []
        self.active_media_path: str | None = None
        self.project_clips: list[ProjectClip] = []
        self.selected_project_clip_index: int | None = None
        self.source_keep_ranges: dict[str, list[Segment]] = {}
        self.source_cut_ranges: dict[str, list[Segment]] = {}
        self.source_history: dict[str, list[tuple[list[Segment], list[Segment]]]] = {}
        self.source_history_index: dict[str, int] = {}

        self.ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.export_thread: threading.Thread | None = None
        self.compression_quality_percent = 70

        self.capture: cv2.VideoCapture | None = None
        self.capture_path: str | None = None
        self.playing = False
        self.preview_cut_mode = False
        self.preview_sequence_mode = False
        self.preview_segment_index = 0
        self.preview_ranges: list[Segment] = []
        self.preview_sequence_clips: list[ProjectClip] = []
        self.preview_sequence_index = 0
        self.preview_sequence_clip_elapsed = 0.0
        self.preview_restore_path: str | None = None
        self.preview_restore_seconds = 0.0
        self.current_position_sec = 0.0
        self.frame_rate = 30.0
        self.playback_speed = 1.0
        self.user_seeking = False
        self.timeline_dragging = False
        self.slider_programmatic_update = False
        self.last_frame_render_time = 0.0
        self.playback_last_tick: float | None = None
        self.preview_playhead_sec = 0.0
        self.preview_image_ref: ImageTk.PhotoImage | None = None
        self.preview_max_width = 960
        self.preview_max_height = 300
        self.preview_default_width = 800
        self.preview_default_height = 220
        self.theater_mode = False
        self.overlay_image_ref: ImageTk.PhotoImage | None = None

        self._build_ui()
        self._poll_queue()
        self._playback_loop()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure("Root.TFrame", background="#f3f5f7")
        style.configure("TLabelframe", background="#f3f5f7")
        style.configure("TLabelframe.Label", font=("Segoe UI", 10, "bold"), foreground="#1f2937")
        style.configure("TLabel", background="#f3f5f7", foreground="#111827")
        style.configure("TButton", padding=(10, 6), font=("Segoe UI", 9))
        style.configure("TEntry", padding=(6, 4))
        style.configure("Treeview", rowheight=24)

        self.root.configure(background="#f3f5f7")

        root_shell = ttk.Frame(self.root, style="Root.TFrame")
        root_shell.pack(fill=BOTH, expand=True)

        main_canvas = Canvas(root_shell, background="#f3f5f7", highlightthickness=0)
        main_scroll = ttk.Scrollbar(root_shell, orient="vertical", command=main_canvas.yview)
        main_canvas.configure(yscrollcommand=main_scroll.set)
        main_canvas.pack(side=LEFT, fill=BOTH, expand=True)
        main_scroll.pack(side=RIGHT, fill=Y)

        container = ttk.Frame(main_canvas, padding=12, style="Root.TFrame")
        container_window = main_canvas.create_window((0, 0), window=container, anchor="nw")

        def _resize_content(_event: object) -> None:
            main_canvas.configure(scrollregion=main_canvas.bbox("all"))

        def _track_canvas_width(event: object) -> None:
            main_canvas.itemconfigure(container_window, width=getattr(event, "width", 0))

        def _scroll_main(event: object) -> str | None:
            delta = getattr(event, "delta", 0)
            if delta == 0:
                return None
            units = -1 if delta > 0 else 1
            main_canvas.yview_scroll(units, "units")
            return "break"

        container.bind("<Configure>", _resize_content)
        main_canvas.bind("<Configure>", _track_canvas_width)
        main_canvas.bind_all("<MouseWheel>", _scroll_main, add="+")

        file_frame = ttk.LabelFrame(container, text="Input / Output", padding=10)
        file_frame.pack(fill=X)

        ttk.Label(file_frame, text="Active source video").grid(row=0, column=0, sticky="w")
        ttk.Entry(file_frame, textvariable=self.input_path_var).grid(
            row=1, column=0, sticky="ew", padx=(0, 8)
        )
        ttk.Button(file_frame, text="Add Video(s)", command=self._pick_input).grid(
            row=1, column=1
        )

        ttk.Label(file_frame, text="Output file").grid(
            row=2, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Entry(file_frame, textvariable=self.output_path_var).grid(
            row=3, column=0, sticky="ew", padx=(0, 8)
        )
        ttk.Button(file_frame, text="Save As + Export", command=self._save_as_and_export).grid(
            row=3, column=1
        )

        media_table = ttk.Frame(file_frame)
        media_table.grid(row=4, column=0, columnspan=2, sticky="nsew", pady=(10, 0))

        self.media_list = ttk.Treeview(
            media_table,
            columns=("name", "duration", "size"),
            show="headings",
            height=4,
        )
        self.media_list.heading("name", text="Media Pool")
        self.media_list.heading("duration", text="Duration")
        self.media_list.heading("size", text="Size")
        self.media_list.column("name", width=560, anchor="w")
        self.media_list.column("duration", width=140, anchor="w")
        self.media_list.column("size", width=140, anchor="w")
        media_scroll = ttk.Scrollbar(media_table, orient="vertical", command=self.media_list.yview)
        self.media_list.configure(yscrollcommand=media_scroll.set)
        self.media_list.pack(side=LEFT, fill=BOTH, expand=True)
        media_scroll.pack(side=RIGHT, fill=Y)
        self.media_list.bind("<<TreeviewSelect>>", self._on_media_select)

        file_frame.columnconfigure(0, weight=1)

        preview_frame = ttk.LabelFrame(container, text="Preview", padding=10)
        preview_frame.pack(fill=X, pady=(12, 0))

        preview_viewport = ttk.Frame(
            preview_frame,
            width=self.preview_default_width,
            height=self.preview_default_height,
        )
        preview_viewport.pack(fill=X, expand=False)
        preview_viewport.pack_propagate(False)

        self.preview_label = ttk.Label(
            preview_viewport,
            text="Load a video to preview.",
            anchor="center",
            justify="center",
        )
        self.preview_label.pack(fill=BOTH, expand=True)
        self.preview_label.bind("<MouseWheel>", self._on_preview_wheel)

        controls_row = ttk.Frame(preview_frame)
        controls_row.pack(fill=X, pady=(8, 0))

        self.play_button = ttk.Button(controls_row, text="Play", command=self._toggle_play)
        self.play_button.pack(side=LEFT)

        ttk.Label(controls_row, text="Speed").pack(side=LEFT, padx=(12, 4))
        self.speed_var = StringVar(value="1.0x")
        self.speed_combo = ttk.Combobox(
            controls_row,
            textvariable=self.speed_var,
            width=8,
            state="readonly",
            values=[
                "0.25x",
                "0.5x",
                "0.75x",
                "1.0x",
                "1.25x",
                "1.5x",
                "2.0x",
                "3.0x",
                "4.0x",
                "6.0x",
                "8.0x",
            ],
        )
        self.speed_combo.pack(side=LEFT)
        self.speed_combo.bind("<<ComboboxSelected>>", self._on_speed_changed)

        self.preview_result_button = ttk.Button(
            controls_row,
            text="Preview Result",
            command=self._preview_result,
        )
        self.preview_result_button.pack(side=LEFT, padx=(8, 0))

        self.theater_button = ttk.Button(
            controls_row,
            text="Theater View",
            command=self._toggle_theater_preview,
        )
        self.theater_button.pack(side=LEFT, padx=(8, 0))

        ttk.Button(controls_row, text="Stop", command=self._stop_playback).pack(
            side=LEFT,
            padx=(8, 0),
        )

        self.position_label = ttk.Label(controls_row, text="00:00:00.000 / 00:00:00.000")
        self.position_label.pack(side=RIGHT)

        self.seek_scale = ttk.Scale(
            preview_frame,
            from_=0,
            to=1000,
            command=self._on_seek_scale,
        )
        self.seek_scale.pack(fill=X, pady=(8, 0))
        self.seek_scale.bind("<ButtonPress-1>", self._on_seek_press)
        self.seek_scale.bind("<ButtonRelease-1>", self._on_seek_release)
        self.root.bind_all("<ButtonRelease-1>", self._on_any_release, add="+")

        self.timeline_canvas = Canvas(
            preview_frame,
            height=40,
            bg="#101010",
            highlightthickness=0,
        )
        self.timeline_canvas.pack(fill=X, pady=(8, 0))
        self.timeline_canvas.bind("<Configure>", lambda _e: self._render_timeline())
        self.timeline_canvas.bind("<Button-1>", self._on_timeline_press)
        self.timeline_canvas.bind("<B1-Motion>", self._on_timeline_drag)
        self.timeline_canvas.bind("<ButtonRelease-1>", self._on_timeline_release)
        self.timeline_canvas.bind("<MouseWheel>", self._on_preview_wheel)

        self.root.bind_all("<Key-i>", lambda _e: self._mark_in(), add="+")
        self.root.bind_all("<Key-o>", lambda _e: self._mark_out(), add="+")
        self.root.bind_all("<Key-I>", lambda _e: self._mark_in(), add="+")
        self.root.bind_all("<Key-O>", lambda _e: self._mark_out(), add="+")

        info_frame = ttk.LabelFrame(container, text="Video Info", padding=10)
        info_frame.pack(fill=X, pady=(12, 0))

        self.info_label = ttk.Label(
            info_frame,
            text="Load a video to see metadata.",
            justify=LEFT,
        )
        self.info_label.pack(fill=X)

        cuts_frame = ttk.LabelFrame(container, text="Cut Ranges (remove these parts)", padding=10)
        cuts_frame.pack(fill=BOTH, expand=True, pady=(12, 0), before=preview_frame)

        entry_row = ttk.Frame(cuts_frame)
        entry_row.pack(fill=X)

        ttk.Label(entry_row, text="Start").pack(side=LEFT)
        ttk.Entry(entry_row, textvariable=self.start_var, width=18).pack(side=LEFT, padx=(6, 16))

        ttk.Label(entry_row, text="End").pack(side=LEFT)
        ttk.Entry(entry_row, textvariable=self.end_var, width=18).pack(side=LEFT, padx=(6, 16))

        ttk.Button(entry_row, text="Set Start Here", command=self._set_start_from_current).pack(
            side=LEFT,
            padx=(0, 8),
        )
        ttk.Button(entry_row, text="Set End Here", command=self._set_end_from_current).pack(
            side=LEFT,
            padx=(0, 8),
        )
        ttk.Button(entry_row, text="Mark In", command=self._mark_in).pack(side=LEFT, padx=(0, 8))
        ttk.Button(entry_row, text="Mark Out", command=self._mark_out).pack(side=LEFT, padx=(0, 8))
        ttk.Button(
            entry_row,
            text="Add Clip to Sequence",
            command=self._add_clip_to_sequence,
        ).pack(side=LEFT, padx=(0, 8))
        ttk.Button(
            entry_row,
            text="Add Cut Range",
            command=self._add_cut_range,
        ).pack(side=LEFT, padx=(0, 8))
        action_row = ttk.Frame(cuts_frame)
        action_row.pack(fill=X, pady=(8, 0))
        ttk.Button(action_row, text="Update Selected", command=self._update_selected_segment).pack(
            side=LEFT,
            padx=(0, 8),
        )
        ttk.Button(action_row, text="Undo", command=self._undo).pack(side=LEFT, padx=(0, 8))
        ttk.Button(action_row, text="Redo", command=self._redo).pack(side=LEFT, padx=(0, 8))
        ttk.Button(action_row, text="Delete Selected", command=self._remove_selected).pack(
            side=LEFT,
            padx=(0, 8),
        )
        ttk.Button(action_row, text="Clear Cuts", command=self._clear_segments).pack(side=LEFT)

        status_row = ttk.Frame(cuts_frame)
        status_row.pack(fill=X, pady=(8, 0))
        ttk.Label(status_row, textvariable=self.range_mode_var).pack(side=LEFT)
        ttk.Label(status_row, textvariable=self.range_count_var).pack(side=RIGHT)

        segment_table = ttk.Frame(cuts_frame)
        segment_table.pack(fill=BOTH, expand=True, pady=(10, 8))

        self.segment_list = ttk.Treeview(
            segment_table,
            columns=("type", "start", "end", "duration"),
            show="headings",
            height=6,
        )
        self.segment_list.heading("type", text="Type")
        self.segment_list.heading("start", text="Start")
        self.segment_list.heading("end", text="End")
        self.segment_list.heading("duration", text="Duration")
        self.segment_list.column("type", width=120, anchor="w")
        self.segment_list.column("start", width=180, anchor="w")
        self.segment_list.column("end", width=180, anchor="w")
        self.segment_list.column("duration", width=140, anchor="w")
        segment_scroll = ttk.Scrollbar(segment_table, orient="vertical", command=self.segment_list.yview)
        self.segment_list.configure(yscrollcommand=segment_scroll.set)
        self.segment_list.pack(side=LEFT, fill=BOTH, expand=True)
        segment_scroll.pack(side=RIGHT, fill=Y)
        self.segment_list.bind("<<TreeviewSelect>>", self._on_segment_select)

        note = (
            "Mark the parts you want to delete. The final video will be everything else. "
            "Processing runs in the background and uses FFmpeg stream copy (-c copy) to preserve source quality."
        )
        ttk.Label(cuts_frame, text=note, justify=LEFT, wraplength=980).pack(fill=X)

        sequence_frame = ttk.LabelFrame(container, text="Project Sequence (ordered clips)", padding=10)
        sequence_frame.pack(fill=BOTH, expand=True, pady=(12, 0))

        sequence_controls = ttk.Frame(sequence_frame)
        sequence_controls.pack(fill=X)
        ttk.Button(sequence_controls, text="Move Up", command=self._move_sequence_up).pack(side=LEFT)
        ttk.Button(sequence_controls, text="Move Down", command=self._move_sequence_down).pack(
            side=LEFT,
            padx=(8, 0),
        )
        ttk.Button(sequence_controls, text="Remove Selected", command=self._remove_sequence_selected).pack(
            side=LEFT,
            padx=(8, 0),
        )
        ttk.Button(sequence_controls, text="Clear Sequence", command=self._clear_sequence).pack(
            side=LEFT,
            padx=(8, 0),
        )

        sequence_table = ttk.Frame(sequence_frame)
        sequence_table.pack(fill=BOTH, expand=True, pady=(8, 0))

        self.sequence_list = ttk.Treeview(
            sequence_table,
            columns=("order", "source", "start", "end", "duration"),
            show="headings",
            height=6,
        )
        self.sequence_list.heading("order", text="#")
        self.sequence_list.heading("source", text="Source")
        self.sequence_list.heading("start", text="Start")
        self.sequence_list.heading("end", text="End")
        self.sequence_list.heading("duration", text="Duration")
        self.sequence_list.column("order", width=50, anchor="center")
        self.sequence_list.column("source", width=420, anchor="w")
        self.sequence_list.column("start", width=130, anchor="w")
        self.sequence_list.column("end", width=130, anchor="w")
        self.sequence_list.column("duration", width=130, anchor="w")
        seq_scroll = ttk.Scrollbar(sequence_table, orient="vertical", command=self.sequence_list.yview)
        self.sequence_list.configure(yscrollcommand=seq_scroll.set)
        self.sequence_list.pack(side=LEFT, fill=BOTH, expand=True)
        seq_scroll.pack(side=RIGHT, fill=Y)
        self.sequence_list.bind("<<TreeviewSelect>>", self._on_sequence_select)

        action_frame = ttk.Frame(container)
        action_frame.pack(fill=X, pady=(12, 0))

        self.progress = ttk.Progressbar(action_frame, mode="determinate", maximum=100)
        self.progress.pack(side=LEFT, fill=X, expand=True, padx=(0, 10))

        compression_frame = ttk.Frame(action_frame)
        compression_frame.pack(side=LEFT, fill=X, padx=(0, 10))

        ttk.Label(compression_frame, text="Compressed size target").pack(side=LEFT)
        self.compression_scale = ttk.Scale(
            compression_frame,
            from_=45,
            to=95,
            command=self._on_compression_quality_change,
        )
        self.compression_scale.set(self.compression_quality_percent)
        self.compression_scale.pack(side=LEFT, padx=(8, 8), fill=X)
        ttk.Label(compression_frame, textvariable=self.compression_percent_var, width=5).pack(side=LEFT)
        ttk.Label(compression_frame, textvariable=self.compression_estimate_var).pack(side=LEFT, padx=(10, 0))

        fps_frame = ttk.Frame(action_frame)
        fps_frame.pack(side=LEFT, padx=(0, 10))
        ttk.Label(fps_frame, text="Export FPS").pack(side=LEFT)
        self.fps_combo = ttk.Combobox(
            fps_frame,
            textvariable=self.export_fps_var,
            width=28,
            state="readonly",
            values=["Auto (highest source FPS)", "Source FPS (active video)", "24", "30", "48", "60", "90", "120"],
        )
        self.fps_combo.pack(side=LEFT, padx=(8, 0))

        action_buttons = ttk.Frame(action_frame)
        action_buttons.pack(side=RIGHT)

        self.export_compressed_button = ttk.Button(
            action_buttons,
            text="Export Compressed HQ",
            command=self._start_compressed_export,
        )
        self.export_compressed_button.pack(side=RIGHT)

        self.export_button = ttk.Button(
            action_buttons,
            text="Export Lossless",
            command=self._start_export,
        )
        self.export_button.pack(side=RIGHT, padx=(10, 0))

        log_frame = ttk.LabelFrame(container, text="Logs", padding=10)
        log_frame.pack(fill=X, pady=(12, 0))

        log_table = ttk.Frame(log_frame)
        log_table.pack(fill=BOTH, expand=True)

        self.log_text = ttk.Treeview(log_table, columns=("log",), show="headings", height=4)
        self.log_text.heading("log", text="Message")
        self.log_text.column("log", anchor="w", width=1000)
        log_scroll = ttk.Scrollbar(log_table, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=LEFT, fill=BOTH, expand=True)
        log_scroll.pack(side=RIGHT, fill=Y)

        self.preview_overlay = ttk.Frame(self.root, style="Root.TFrame", padding=12)
        self.overlay_toolbar = ttk.Frame(self.preview_overlay)
        self.overlay_toolbar.pack(fill=X)
        ttk.Label(self.overlay_toolbar, text="Theater Preview", font=("Segoe UI", 10, "bold")).pack(side=LEFT)
        ttk.Button(self.overlay_toolbar, text="Close", command=self._close_theater_preview).pack(side=RIGHT)

        self.overlay_viewport = ttk.Frame(self.preview_overlay)
        self.overlay_viewport.pack(fill=BOTH, expand=True, pady=(8, 0))
        self.overlay_label = ttk.Label(
            self.overlay_viewport,
            text="Preview",
            anchor="center",
            justify="center",
        )
        self.overlay_label.pack(fill=BOTH, expand=True)
        self.root.bind_all("<Escape>", self._on_escape_overlay, add="+")

    def _pick_input(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Select one or more videos",
            filetypes=[
                ("Video files", "*.mp4 *.mov *.mkv *.avi *.mxf *.webm *.m4v"),
                ("All files", "*.*"),
            ],
        )
        if not paths:
            return

        self._add_media_paths(list(paths))

    def _pick_output(self) -> bool:
        initial = self.output_path_var.get().strip() or "edited_output.mkv"
        path = filedialog.asksaveasfilename(
            title="Export as",
            initialfile=Path(initial).name,
            defaultextension=".mkv",
            filetypes=[
                ("Matroska", "*.mkv"),
                ("MP4", "*.mp4"),
                ("MOV", "*.mov"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.output_path_var.set(path)
            return True
        return False

    def _save_as_and_export(self) -> None:
        picked = self._pick_output()
        if not picked:
            return
        self._start_export()

    def _add_media_paths(self, paths: list[str]) -> None:
        loaded = 0
        for path in paths:
            norm = str(Path(path).resolve())
            if norm in self.media_infos:
                continue
            try:
                info = probe_video(norm)
            except FFmpegNotFoundError as exc:
                messagebox.showerror("FFmpeg not found", str(exc))
                return
            except Exception as exc:
                messagebox.showwarning("Load error", f"Could not load {Path(norm).name}: {exc}")
                continue

            self.media_infos[norm] = info
            self.media_order.append(norm)
            loaded += 1

        if loaded == 0 and self.media_order:
            return
        if not self.media_order:
            return

        self._refresh_media_list()
        if self.active_media_path is None:
            self._set_active_media(self.media_order[0])
        else:
            self._set_active_media(self.active_media_path)
        self._log(f"Added {loaded} video(s) to media pool.")

    def _refresh_media_list(self) -> None:
        for item in self.media_list.get_children():
            self.media_list.delete(item)

        for index, path in enumerate(self.media_order):
            info = self.media_infos[path]
            self.media_list.insert(
                "",
                END,
                iid=str(index),
                values=(Path(path).name, format_seconds(info.duration_seconds), format_bytes(info.size_bytes)),
            )

    def _on_media_select(self, _event: object) -> None:
        selected = self.media_list.selection()
        if not selected:
            return
        index = int(selected[0])
        if 0 <= index < len(self.media_order):
            self._set_active_media(self.media_order[index])

    def _set_active_media(self, path: str) -> None:
        norm = str(Path(path).resolve())
        info = self.media_infos.get(norm)
        if not info:
            return

        self._sync_active_source_state()

        self.active_media_path = norm
        try:
            self._open_capture(norm)
        except Exception as exc:
            messagebox.showerror("Preview error", str(exc))
            return

        self.video_info = info
        self.input_path_var.set(norm)
        self.cut_ranges = [
            Segment(seg.start_seconds, seg.end_seconds)
            for seg in self.source_cut_ranges.get(norm, [])
        ]
        self.keep_ranges = [
            Segment(seg.start_seconds, seg.end_seconds)
            for seg in self.source_keep_ranges.get(norm, [])
        ]
        history_snapshots = self.source_history.get(norm)
        if history_snapshots:
            self.history = [
                (
                    [Segment(seg.start_seconds, seg.end_seconds) for seg in cuts],
                    [Segment(seg.start_seconds, seg.end_seconds) for seg in keeps],
                )
                for cuts, keeps in history_snapshots
            ]
            self.history_index = self.source_history_index.get(norm, len(self.history) - 1)
            self.history_index = max(0, min(self.history_index, len(self.history) - 1))
        else:
            self.history = [([], [])]
            self.history_index = 0
        self.selected_cut_index = None
        self.selected_keep_index = None
        self.preview_ranges = []
        duration_label = format_seconds(info.duration_seconds)
        text = (
            f"Duration: {duration_label} ({info.duration_seconds:.3f}s)\n"
            f"Resolution: {info.width}x{info.height}\n"
            f"FPS: {info.frame_rate:.3f}\n"
            f"Video codec: {info.codec_name} | Audio codec: {info.audio_codec_name}\n"
            f"Container: {info.container_name}\n"
            f"File size: {format_bytes(info.size_bytes)}"
        )
        self.info_label.config(text=text)
        self.end_var.set(format_seconds(info.duration_seconds))
        if not self.output_path_var.get().strip():
            p = Path(norm)
            self.output_path_var.set(str(p.with_name(f"{p.stem}_edited{p.suffix}")))
        self._seek_to_seconds(0.0)
        self._render_timeline()
        self._refresh_cut_list()
        self._refresh_fps_options()
        self._update_compressed_estimate()
        self._log(f"Active source: {Path(norm).name}")

    def _refresh_fps_options(self) -> None:
        fps_values: set[str] = {"24", "30", "48", "60", "90", "120"}
        for info in self.media_infos.values():
            if info.frame_rate > 0:
                fps_values.add(str(int(round(info.frame_rate))))

        ordered = [
            "Auto (highest source FPS)",
            "Source FPS (active video)",
        ] + sorted(fps_values, key=lambda v: int(v))
        self.fps_combo.configure(values=ordered)
        if self.export_fps_var.get() not in ordered:
            self.export_fps_var.set("Auto (highest source FPS)")

    def _sync_active_source_state(self) -> None:
        if not self.active_media_path:
            return

        source = self.active_media_path
        self.source_cut_ranges[source] = [
            Segment(seg.start_seconds, seg.end_seconds) for seg in self.cut_ranges
        ]
        self.source_keep_ranges[source] = [
            Segment(seg.start_seconds, seg.end_seconds) for seg in self.keep_ranges
        ]
        self.source_history[source] = [
            (
                [Segment(seg.start_seconds, seg.end_seconds) for seg in cuts],
                [Segment(seg.start_seconds, seg.end_seconds) for seg in keeps],
            )
            for cuts, keeps in self.history
        ]
        self.source_history_index[source] = self.history_index

    def _open_capture(self, path: str) -> None:
        if self.capture is not None:
            self.capture.release()
            self.capture = None

        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            raise RuntimeError("Could not open video for preview")

        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
        if fps <= 0 or fps > 240:
            fps = 30.0

        self.capture = cap
        self.capture_path = path
        self.frame_rate = fps
        self.playing = False
        self.preview_cut_mode = False
        self.preview_sequence_mode = False
        self.preview_segment_index = 0
        self.play_button.config(text="Play")

    def _toggle_play(self) -> None:
        if not self.capture:
            return
        if not self.preview_sequence_mode:
            self.preview_cut_mode = False
        self.playing = not self.playing
        self.playback_last_tick = time.perf_counter() if self.playing else None
        self.play_button.config(text="Pause" if self.playing else "Play")

    def _stop_playback(self) -> None:
        self.playing = False
        self.preview_cut_mode = False
        self._restore_after_sequence_preview()
        self.playback_last_tick = None
        self.play_button.config(text="Play")

    def _on_speed_changed(self, _event: object) -> None:
        text = self.speed_var.get().strip().lower()
        if text.endswith("x"):
            text = text[:-1]
        try:
            speed = float(text)
        except ValueError:
            speed = 1.0
        self.playback_speed = max(0.1, min(8.0, speed))
        if self.playing:
            self.playback_last_tick = time.perf_counter()
        self._log(f"Playback speed set to {self.playback_speed:.2f}x")

    def _toggle_theater_preview(self) -> None:
        if self.theater_mode:
            self._close_theater_preview()
            return
        self.theater_mode = True
        self.preview_overlay.place(relx=0.03, rely=0.03, relwidth=0.94, relheight=0.9)
        self.theater_button.config(text="Exit Theater")

    def _close_theater_preview(self) -> None:
        if not self.theater_mode:
            return
        self.theater_mode = False
        self.preview_overlay.place_forget()
        self.theater_button.config(text="Theater View")

    def _on_escape_overlay(self, _event: object) -> None:
        self._close_theater_preview()

    def _preview_result(self) -> None:
        if not self.video_info or not self.capture:
            return
        if self.project_clips:
            self._start_sequence_preview()
            return
        self.preview_ranges = self._compute_export_segments()
        if not self.preview_ranges:
            messagebox.showinfo("No playable content", "The current cut ranges remove the whole video.")
            return

        self.preview_cut_mode = True
        self.preview_segment_index = 0
        self.preview_playhead_sec = 0.0
        first = self.preview_ranges[0]
        self._seek_to_seconds(first.start_seconds)
        self.playing = True
        self.playback_last_tick = time.perf_counter()
        self.play_button.config(text="Pause")
        self._log("Previewing final result sequence.")

    def _start_sequence_preview(self) -> None:
        valid_clips = [clip for clip in self.project_clips if clip.duration > 0]
        if not valid_clips:
            messagebox.showinfo("No sequence", "Add at least one clip to project sequence.")
            return

        self.preview_restore_path = self.active_media_path
        self.preview_restore_seconds = self.current_position_sec
        self.preview_sequence_clips = valid_clips
        self.preview_sequence_mode = True
        self.preview_cut_mode = False
        self.preview_sequence_index = 0
        self.preview_sequence_clip_elapsed = 0.0

        first = self.preview_sequence_clips[0]
        self._open_preview_clip(first)
        self.playing = True
        self.playback_last_tick = time.perf_counter()
        self.play_button.config(text="Pause")
        self._log("Previewing project sequence in selected clip order.")

    def _open_preview_clip(self, clip: ProjectClip) -> None:
        target_source = str(Path(clip.source_path).resolve())
        if self.capture_path != target_source:
            self._open_capture(target_source)
        self._seek_to_seconds(clip.start_seconds)

    def _restore_after_sequence_preview(self) -> None:
        if not self.preview_sequence_mode:
            return

        restore_path = self.preview_restore_path
        restore_seconds = self.preview_restore_seconds
        self.preview_sequence_mode = False
        self.preview_sequence_clips = []
        self.preview_sequence_index = 0
        self.preview_sequence_clip_elapsed = 0.0
        self.preview_restore_path = None
        self.preview_restore_seconds = 0.0

        if restore_path and restore_path in self.media_infos:
            self._set_active_media(restore_path)
            self._seek_to_seconds(restore_seconds)

    def _on_seek_scale(self, value: str) -> None:
        if not self.video_info or not self.capture:
            return
        if self.slider_programmatic_update:
            return
        try:
            ratio = float(value) / 1000.0
        except ValueError:
            return
        target = ratio * self.video_info.duration_seconds
        self._seek_to_seconds(target)

    def _on_seek_press(self, _event: object) -> None:
        self.user_seeking = True

    def _on_seek_release(self, _event: object) -> None:
        self._commit_seek_from_scale()

    def _on_any_release(self, _event: object) -> None:
        if self.user_seeking:
            self._commit_seek_from_scale()
        if self.timeline_dragging:
            self.timeline_dragging = False

    def _commit_seek_from_scale(self) -> None:
        if not self.video_info or not self.capture:
            self.user_seeking = False
            return

        ratio = self.seek_scale.get() / 1000.0
        target = ratio * self.video_info.duration_seconds
        self._seek_to_seconds(target)
        self.user_seeking = False

    def _on_timeline_press(self, event: object) -> None:
        self.timeline_dragging = True
        self._seek_from_timeline_event(event)

    def _on_timeline_drag(self, event: object) -> None:
        if self.timeline_dragging:
            self._seek_from_timeline_event(event)

    def _on_timeline_release(self, event: object) -> None:
        self.timeline_dragging = False
        self._seek_from_timeline_event(event)

    def _seek_from_timeline_event(self, event: object) -> None:
        if not self.video_info or not self.capture:
            return

        canvas_width = max(1, self.timeline_canvas.winfo_width())
        click_x = getattr(event, "x", 0)
        ratio = max(0.0, min(1.0, click_x / canvas_width))
        target = ratio * self.video_info.duration_seconds
        self._seek_to_seconds(target)

    def _on_preview_wheel(self, event: object) -> str | None:
        if not self.video_info or not self.capture:
            return None

        delta = getattr(event, "delta", 0)
        if delta == 0:
            return None

        direction = 1.0 if delta > 0 else -1.0
        state = int(getattr(event, "state", 0))
        step = 5.0 if (state & 0x1) else 1.0
        self._seek_to_seconds(self.current_position_sec + direction * step)
        return "break"

    def _on_segment_select(self, _event: object) -> None:
        if not self.video_info or not self.capture:
            return
        selected = self.segment_list.selection()
        if not selected:
            return
        item_id = selected[0]
        kind, raw_index = item_id.split(":", 1)
        index = int(raw_index)
        if kind == "cut" and 0 <= index < len(self.cut_ranges):
            self.selected_cut_index = index
            self.selected_keep_index = None
            seg = self.cut_ranges[index]
            self.start_var.set(format_seconds(seg.start_seconds))
            self.end_var.set(format_seconds(seg.end_seconds))
            self._seek_to_seconds(seg.start_seconds)
            self._render_timeline()
        if kind == "keep" and 0 <= index < len(self.keep_ranges):
            self.selected_keep_index = index
            self.selected_cut_index = None
            seg = self.keep_ranges[index]
            self.start_var.set(format_seconds(seg.start_seconds))
            self.end_var.set(format_seconds(seg.end_seconds))
            self._seek_to_seconds(seg.start_seconds)
            self._render_timeline()

    def _record_history(self) -> None:
        cut_snapshot = [Segment(seg.start_seconds, seg.end_seconds) for seg in self.cut_ranges]
        keep_snapshot = [Segment(seg.start_seconds, seg.end_seconds) for seg in self.keep_ranges]
        if self.history_index < len(self.history) - 1:
            self.history = self.history[: self.history_index + 1]
        self.history.append((cut_snapshot, keep_snapshot))
        self.history_index = len(self.history) - 1
        self._sync_active_source_state()

    def _restore_history(self, index: int) -> None:
        if not (0 <= index < len(self.history)):
            return
        self.history_index = index
        cuts, keeps = self.history[index]
        self.cut_ranges = [Segment(seg.start_seconds, seg.end_seconds) for seg in cuts]
        self.keep_ranges = [Segment(seg.start_seconds, seg.end_seconds) for seg in keeps]
        self.preview_cut_mode = False
        self.preview_ranges = []
        self.playing = False
        self.play_button.config(text="Play")
        self.selected_cut_index = None
        self.selected_keep_index = None
        self._refresh_cut_list()
        self._render_timeline()
        self._sync_active_source_state()

    def _undo(self) -> None:
        if self.history_index <= 0:
            self._log("Nothing to undo.")
            return
        self._restore_history(self.history_index - 1)
        self._update_compressed_estimate()
        self._log("Undid last cut change.")

    def _redo(self) -> None:
        if self.history_index >= len(self.history) - 1:
            self._log("Nothing to redo.")
            return
        self._restore_history(self.history_index + 1)
        self._update_compressed_estimate()
        self._log("Redid cut change.")

    def _seek_to_seconds(self, seconds: float) -> None:
        if not self.capture or not self.video_info:
            return

        sec = max(0.0, min(self.video_info.duration_seconds, seconds))
        self.capture.set(cv2.CAP_PROP_POS_MSEC, sec * 1000.0)
        self.current_position_sec = sec
        if self.playing:
            self.playback_last_tick = time.perf_counter()
            if self.preview_cut_mode and self.preview_ranges:
                self.preview_playhead_sec = self._preview_position_from_source_time(sec)
        self._read_and_render_frame(force=True)

    def _playback_loop(self) -> None:
        if not self.root.winfo_exists():
            return
        try:
            if self.playing:
                self._advance_playback()
            else:
                self._update_position_ui()
        finally:
            try:
                self.root.after(15, self._playback_loop)
            except TclError:
                return

    def _read_and_render_frame(self, force: bool) -> None:
        if not self.capture or not self.video_info:
            return

        now = time.perf_counter()
        frame_interval = 1.0 / max(1.0, self.frame_rate * self.playback_speed)
        if not force and (now - self.last_frame_render_time) < frame_interval:
            return

        ok, frame = self.capture.read()
        if not ok:
            self.playing = False
            self.play_button.config(text="Play")
            return

        pos_msec = float(self.capture.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
        self.current_position_sec = max(0.0, pos_msec / 1000.0)
        self.last_frame_render_time = now

        if self.preview_cut_mode and self.preview_ranges:
            self._apply_preview_cut_logic()

        self._render_frame(frame)
        self._update_position_ui()

    def _advance_playback(self) -> None:
        if not self.video_info or not self.capture:
            return

        now = time.perf_counter()
        if self.playback_last_tick is None:
            self.playback_last_tick = now
            return

        elapsed = now - self.playback_last_tick
        if elapsed <= 0:
            return
        self.playback_last_tick = now

        step_seconds = elapsed * self.playback_speed
        if self.preview_sequence_mode and self.preview_sequence_clips:
            self.preview_sequence_clip_elapsed += step_seconds
            while self.preview_sequence_index < len(self.preview_sequence_clips):
                clip = self.preview_sequence_clips[self.preview_sequence_index]
                if self.preview_sequence_clip_elapsed < clip.duration:
                    break
                self.preview_sequence_clip_elapsed -= clip.duration
                self.preview_sequence_index += 1
                if self.preview_sequence_index >= len(self.preview_sequence_clips):
                    self.playing = False
                    self.playback_last_tick = None
                    self.play_button.config(text="Play")
                    self._log("Result preview finished.")
                    self._restore_after_sequence_preview()
                    return
                clip = self.preview_sequence_clips[self.preview_sequence_index]
                self._open_preview_clip(clip)

            if self.preview_sequence_index < len(self.preview_sequence_clips):
                clip = self.preview_sequence_clips[self.preview_sequence_index]
                source_target = clip.start_seconds + self.preview_sequence_clip_elapsed
                self._seek_to_seconds(source_target)
            return

        if self.preview_cut_mode and self.preview_ranges:
            self.preview_playhead_sec += step_seconds
            preview_total = sum(seg.duration for seg in self.preview_ranges)
            if self.preview_playhead_sec >= preview_total:
                self.playing = False
                self.preview_cut_mode = False
                self.playback_last_tick = None
                self.play_button.config(text="Play")
                self._log("Result preview finished.")
                return

            source_target = self._source_time_from_preview_position(self.preview_playhead_sec)
            if source_target is None:
                self.playing = False
                self.playback_last_tick = None
                self.play_button.config(text="Play")
                return
            self._seek_to_seconds(source_target)
            return

        target = self.current_position_sec + step_seconds
        if target >= self.video_info.duration_seconds:
            self.playing = False
            self.playback_last_tick = None
            self.play_button.config(text="Play")
            return
        self._seek_to_seconds(target)

    def _apply_preview_cut_logic(self) -> None:
        if not self.video_info or not self.preview_ranges:
            return

        if self.preview_segment_index >= len(self.preview_ranges):
            self.playing = False
            self.preview_cut_mode = False
            self.play_button.config(text="Play")
            return

        seg = self.preview_ranges[self.preview_segment_index]
        if self.current_position_sec < seg.start_seconds:
            # Avoid nested read recursion by seeking and letting the next playback tick read.
            self.capture.set(cv2.CAP_PROP_POS_MSEC, seg.start_seconds * 1000.0)
            self.current_position_sec = seg.start_seconds
            return

        if self.current_position_sec >= seg.end_seconds:
            self.preview_segment_index += 1
            if self.preview_segment_index >= len(self.preview_ranges):
                self.playing = False
                self.preview_cut_mode = False
                self.play_button.config(text="Play")
                self._log("Result preview finished.")
                return
            next_seg = self.preview_ranges[self.preview_segment_index]
            self.capture.set(cv2.CAP_PROP_POS_MSEC, next_seg.start_seconds * 1000.0)
            self.current_position_sec = next_seg.start_seconds

    def _preview_position_from_source_time(self, source_time: float) -> float:
        if not self.preview_ranges:
            return source_time

        preview_cursor = 0.0
        for seg in self.preview_ranges:
            if source_time < seg.start_seconds:
                return preview_cursor
            if seg.start_seconds <= source_time <= seg.end_seconds:
                return preview_cursor + (source_time - seg.start_seconds)
            preview_cursor += seg.duration
        return preview_cursor

    def _source_time_from_preview_position(self, preview_time: float) -> float | None:
        cursor = 0.0
        for seg in self.preview_ranges:
            next_cursor = cursor + seg.duration
            if preview_time <= next_cursor:
                return seg.start_seconds + (preview_time - cursor)
            cursor = next_cursor
        return None

    def _render_frame(self, frame_bgr: object) -> None:
        if self.theater_mode:
            target_widget = self.overlay_label
            target_width = max(640, self.overlay_label.winfo_width())
            target_height = max(360, self.overlay_label.winfo_height())
        else:
            target_widget = self.preview_label
            target_width = max(320, self.preview_label.winfo_width())
            target_height = max(180, self.preview_label.winfo_height())
            target_width = min(target_width, self.preview_max_width)
            target_height = min(target_height, self.preview_max_height)

        src_h, src_w = frame_bgr.shape[:2]
        image_ratio = src_w / max(1, src_h)
        target_ratio = target_width / max(1, target_height)

        if image_ratio > target_ratio:
            new_w = target_width
            new_h = int(new_w / image_ratio)
        else:
            new_h = target_height
            new_w = int(new_h * image_ratio)

        resized_bgr = cv2.resize(
            frame_bgr,
            (max(1, new_w), max(1, new_h)),
            interpolation=cv2.INTER_AREA,
        )
        rgb = cv2.cvtColor(resized_bgr, cv2.COLOR_BGR2RGB)
        image = Image.fromarray(rgb)

        photo = ImageTk.PhotoImage(image)
        if self.theater_mode:
            self.overlay_image_ref = photo
            target_widget.configure(image=photo, text="")
        else:
            self.preview_image_ref = photo
            target_widget.configure(image=photo, text="")

    def _update_position_ui(self) -> None:
        if not self.video_info:
            self.position_label.config(text="00:00:00.000 / 00:00:00.000")
            return

        current = max(0.0, min(self.video_info.duration_seconds, self.current_position_sec))
        total = self.video_info.duration_seconds
        self.position_label.config(text=f"{format_seconds(current)} / {format_seconds(total)}")

        if not self.user_seeking and total > 0:
            ratio = current / total
            self.slider_programmatic_update = True
            try:
                self.seek_scale.set(ratio * 1000.0)
            except TclError:
                return
            finally:
                self.slider_programmatic_update = False

        self._render_timeline_cursor(current)

    def _render_timeline(self) -> None:
        self.timeline_canvas.delete("all")

        width = max(10, self.timeline_canvas.winfo_width())
        height = max(10, self.timeline_canvas.winfo_height())
        self.timeline_canvas.create_rectangle(0, 0, width, height, fill="#17331f", outline="")

        if not self.video_info or self.video_info.duration_seconds <= 0:
            return

        total = self.video_info.duration_seconds
        for index, seg in enumerate(self.keep_ranges):
            x0 = int((seg.start_seconds / total) * width)
            x1 = int((seg.end_seconds / total) * width)
            if x1 <= x0:
                x1 = x0 + 1
            color = "#22c55e" if index == self.selected_keep_index else "#16a34a"
            self.timeline_canvas.create_rectangle(x0, 5, x1, height - 5, fill=color, outline="")

        for index, seg in enumerate(self.cut_ranges):
            x0 = int((seg.start_seconds / total) * width)
            x1 = int((seg.end_seconds / total) * width)
            if x1 <= x0:
                x1 = x0 + 1
            color = "#f59e0b" if index == self.selected_cut_index else "#d64545"
            self.timeline_canvas.create_rectangle(x0, 5, x1, height - 5, fill=color, outline="")
            if x1 - x0 > 40:
                self.timeline_canvas.create_text(
                    (x0 + x1) // 2,
                    height // 2,
                    text=str(index + 1),
                    fill="#111827" if index == self.selected_cut_index else "#ffffff",
                    font=("Segoe UI", 8, "bold"),
                )

        if not self.cut_ranges and not self.keep_ranges:
            self.timeline_canvas.create_text(
                width // 2,
                height // 2,
                text="No cuts - full video will be exported",
                fill="#ecfdf5",
                font=("Segoe UI", 9, "bold"),
            )

        self._render_timeline_cursor(self.current_position_sec)

    def _render_timeline_cursor(self, current_seconds: float) -> None:
        self.timeline_canvas.delete("cursor")
        if not self.video_info or self.video_info.duration_seconds <= 0:
            return

        width = max(10, self.timeline_canvas.winfo_width())
        height = max(10, self.timeline_canvas.winfo_height())
        x = int((current_seconds / self.video_info.duration_seconds) * width)
        x = max(0, min(width - 1, x))
        self.timeline_canvas.create_line(x, 0, x, height, fill="#f5f5f5", width=2, tags="cursor")

    def _add_cut_range(self) -> None:
        if not self.video_info:
            messagebox.showwarning("No video", "Load a video first.")
            return

        try:
            start = parse_time_to_seconds(self.start_var.get())
            end = parse_time_to_seconds(self.end_var.get())
        except ValueError as exc:
            messagebox.showwarning("Invalid time", str(exc))
            return

        if start >= end:
            messagebox.showwarning("Invalid range", "Start must be less than end.")
            return

        if end > self.video_info.duration_seconds:
            messagebox.showwarning(
                "Out of range",
                "End time exceeds video duration.",
            )
            return

        if self.active_range_mode == "keep":
            self.keep_ranges.append(Segment(start_seconds=start, end_seconds=end))
            self.keep_ranges = normalize_and_merge_ranges(self.keep_ranges)
        else:
            self.cut_ranges.append(Segment(start_seconds=start, end_seconds=end))
            self.cut_ranges = normalize_and_merge_ranges(self.cut_ranges)
        self._refresh_cut_list()
        self._render_timeline()
        self.selected_cut_index = None
        self.selected_keep_index = None
        self._record_history()
        self._update_compressed_estimate()
        self._log(
            "Range added and normalized as keep clip."
            if self.active_range_mode == "keep"
            else "Range added and normalized as remove range."
        )

    def _update_selected_segment(self) -> None:
        if not self.video_info:
            messagebox.showwarning("No video", "Load a video first.")
            return

        selected = self.segment_list.selection()
        if not selected:
            messagebox.showwarning("No selection", "Select a segment to update.")
            return

        try:
            start = parse_time_to_seconds(self.start_var.get())
            end = parse_time_to_seconds(self.end_var.get())
        except ValueError as exc:
            messagebox.showwarning("Invalid time", str(exc))
            return

        if start >= end:
            messagebox.showwarning("Invalid range", "Start must be less than end.")
            return

        if end > self.video_info.duration_seconds:
            messagebox.showwarning("Out of range", "End time exceeds video duration.")
            return

        item_id = selected[0]
        kind, raw_index = item_id.split(":", 1)
        index = int(raw_index)
        if kind == "cut" and 0 <= index < len(self.cut_ranges):
            self.cut_ranges[index] = Segment(start_seconds=start, end_seconds=end)
            self.cut_ranges = normalize_and_merge_ranges(self.cut_ranges)
            self.selected_cut_index = index if index < len(self.cut_ranges) else None
            self.selected_keep_index = None
        elif kind == "keep" and 0 <= index < len(self.keep_ranges):
            self.keep_ranges[index] = Segment(start_seconds=start, end_seconds=end)
            self.keep_ranges = normalize_and_merge_ranges(self.keep_ranges)
            self.selected_keep_index = index if index < len(self.keep_ranges) else None
            self.selected_cut_index = None
        else:
            return
        self._refresh_cut_list()
        self._render_timeline()
        self._record_history()
        self._update_compressed_estimate()
        self._log("Selected range updated.")

    def _set_start_from_current(self) -> None:
        if not self.video_info:
            return
        self.active_range_mode = "keep"
        self.range_mode_var.set("Mode: Keep Clip (Start/End)")
        self.start_var.set(format_seconds(self.current_position_sec))

    def _set_end_from_current(self) -> None:
        if not self.video_info:
            return
        self.active_range_mode = "keep"
        self.range_mode_var.set("Mode: Keep Clip (Start/End)")
        self.end_var.set(format_seconds(self.current_position_sec))

    def _mark_in(self) -> None:
        if not self.video_info:
            return
        self.active_range_mode = "cut"
        self.range_mode_var.set("Mode: Remove Range (Mark In/Out)")
        self.start_var.set(format_seconds(self.current_position_sec))
        self._log(f"Mark In set at {format_seconds(self.current_position_sec)}")

    def _mark_out(self) -> None:
        if not self.video_info:
            return
        self.active_range_mode = "cut"
        self.range_mode_var.set("Mode: Remove Range (Mark In/Out)")
        self.end_var.set(format_seconds(self.current_position_sec))
        self._log(f"Mark Out set at {format_seconds(self.current_position_sec)}")

    def _add_clip_to_sequence(self) -> None:
        if not self.video_info or not self.active_media_path:
            messagebox.showwarning("No video", "Select an active source video first.")
            return

        try:
            start = parse_time_to_seconds(self.start_var.get())
            end = parse_time_to_seconds(self.end_var.get())
        except ValueError as exc:
            messagebox.showwarning("Invalid time", str(exc))
            return

        if start >= end:
            messagebox.showwarning("Invalid range", "Start must be less than end.")
            return
        if end > self.video_info.duration_seconds:
            messagebox.showwarning("Out of range", "End time exceeds active source duration.")
            return

        self.project_clips.append(
            ProjectClip(
                source_path=self.active_media_path,
                start_seconds=start,
                end_seconds=end,
            )
        )
        self._refresh_sequence_list()
        self._sync_active_source_state()
        self._update_compressed_estimate()
        self._log(f"Added clip from {Path(self.active_media_path).name} to project sequence.")

    def _refresh_sequence_list(self) -> None:
        for item in self.sequence_list.get_children():
            self.sequence_list.delete(item)

        for idx, clip in enumerate(self.project_clips, start=1):
            self.sequence_list.insert(
                "",
                END,
                iid=str(idx - 1),
                values=(
                    idx,
                    Path(clip.source_path).name,
                    format_seconds(clip.start_seconds),
                    format_seconds(clip.end_seconds),
                    format_seconds(clip.duration),
                ),
            )

    def _on_sequence_select(self, _event: object) -> None:
        selected = self.sequence_list.selection()
        if not selected:
            self.selected_project_clip_index = None
            return
        index = int(selected[0])
        if 0 <= index < len(self.project_clips):
            self.selected_project_clip_index = index

    def _move_sequence_up(self) -> None:
        idx = self.selected_project_clip_index
        if idx is None or idx <= 0 or idx >= len(self.project_clips):
            return
        self.project_clips[idx - 1], self.project_clips[idx] = self.project_clips[idx], self.project_clips[idx - 1]
        self.selected_project_clip_index = idx - 1
        self._refresh_sequence_list()
        self.sequence_list.selection_set(str(self.selected_project_clip_index))
        self._update_compressed_estimate()

    def _move_sequence_down(self) -> None:
        idx = self.selected_project_clip_index
        if idx is None or idx < 0 or idx >= len(self.project_clips) - 1:
            return
        self.project_clips[idx + 1], self.project_clips[idx] = self.project_clips[idx], self.project_clips[idx + 1]
        self.selected_project_clip_index = idx + 1
        self._refresh_sequence_list()
        self.sequence_list.selection_set(str(self.selected_project_clip_index))
        self._update_compressed_estimate()

    def _remove_sequence_selected(self) -> None:
        idx = self.selected_project_clip_index
        if idx is None or not (0 <= idx < len(self.project_clips)):
            return
        self.project_clips.pop(idx)
        self.selected_project_clip_index = None
        self._refresh_sequence_list()
        self._sync_active_source_state()
        self._update_compressed_estimate()

    def _clear_sequence(self) -> None:
        self.project_clips.clear()
        self.selected_project_clip_index = None
        self._refresh_sequence_list()
        self._sync_active_source_state()
        self._update_compressed_estimate()
        self._log("Project sequence cleared.")

    def _refresh_cut_list(self) -> None:
        for item in self.segment_list.get_children():
            self.segment_list.delete(item)

        for index, seg in enumerate(self.keep_ranges):
            self.segment_list.insert(
                "",
                END,
                iid=f"keep:{index}",
                values=(
                    "Keep",
                    format_seconds(seg.start_seconds),
                    format_seconds(seg.end_seconds),
                    format_seconds(seg.duration),
                ),
            )

        for index, seg in enumerate(self.cut_ranges):
            self.segment_list.insert(
                "",
                END,
                iid=f"cut:{index}",
                values=(
                    "Remove",
                    format_seconds(seg.start_seconds),
                    format_seconds(seg.end_seconds),
                    format_seconds(seg.duration),
                ),
            )

        self.range_count_var.set(
            f"Keep clips: {len(self.keep_ranges)} | Remove ranges: {len(self.cut_ranges)}"
        )

    def _remove_selected(self) -> None:
        selected = self.segment_list.selection()
        if not selected:
            return

        cut_to_remove: list[int] = []
        keep_to_remove: list[int] = []
        for item_id in selected:
            kind, raw_index = item_id.split(":", 1)
            index = int(raw_index)
            if kind == "cut":
                cut_to_remove.append(index)
            elif kind == "keep":
                keep_to_remove.append(index)

        for item_id in sorted(cut_to_remove, reverse=True):
            if 0 <= item_id < len(self.cut_ranges):
                self.cut_ranges.pop(item_id)
        for item_id in sorted(keep_to_remove, reverse=True):
            if 0 <= item_id < len(self.keep_ranges):
                self.keep_ranges.pop(item_id)

        self._refresh_cut_list()
        self._render_timeline()
        self.selected_cut_index = None
        self.selected_keep_index = None
        self._record_history()
        self._update_compressed_estimate()
        self._log("Selected range(s) removed.")

    def _clear_segments(self) -> None:
        self.cut_ranges.clear()
        self.keep_ranges.clear()
        self._refresh_cut_list()
        self._render_timeline()
        self.selected_cut_index = None
        self.selected_keep_index = None
        self._record_history()
        self._update_compressed_estimate()
        self._log("All keep/remove ranges cleared.")

    def _clear_cuts(self) -> None:
        self._clear_segments()

    def _set_export_state(self, running: bool) -> None:
        state = "disabled" if running else "normal"
        self.export_button.config(state=state)
        self.export_compressed_button.config(state=state)
        self.compression_scale.config(state=state)
        self.fps_combo.config(state="disabled" if running else "readonly")

    def _resolve_target_fps(self, export_kind: str, export_payload: object) -> float | None:
        choice = self.export_fps_var.get().strip()
        if choice.startswith("Auto"):
            if export_kind == "sequence":
                payload = dict(export_payload) if isinstance(export_payload, dict) else {}
                clips = payload.get("clips", [])
                fps_values = [
                    self.media_infos.get(c.source_path).frame_rate
                    for c in clips
                    if self.media_infos.get(c.source_path) and self.media_infos.get(c.source_path).frame_rate > 0
                ]
                return max(fps_values) if fps_values else None
            if self.video_info and self.video_info.frame_rate > 0:
                return self.video_info.frame_rate
            return None

        if choice.startswith("Source"):
            if self.video_info and self.video_info.frame_rate > 0:
                return self.video_info.frame_rate
            return None

        try:
            fps = float(choice)
        except ValueError:
            return None
        if fps <= 0:
            return None
        return min(240.0, fps)

    def _on_compression_quality_change(self, value: str) -> None:
        try:
            percent = int(round(float(value)))
        except ValueError:
            return
        self.compression_quality_percent = max(45, min(95, percent))
        self.compression_percent_var.set(f"{self.compression_quality_percent}%")
        self._update_compressed_estimate()

    def _resolve_export_request(self) -> tuple[str, object] | None:
        output_path = self.output_path_var.get().strip()
        if not output_path:
            messagebox.showwarning("Missing output", "Select an output path.")
            return None

        if self.project_clips:
            missing = [c.source_path for c in self.project_clips if not Path(c.source_path).exists()]
            if missing:
                messagebox.showwarning("Missing source", "One or more source clips are no longer available.")
                return None
            return "sequence", {"clips": list(self.project_clips), "output_path": output_path}

        if not self.video_info:
            messagebox.showwarning("No video", "Load a video first.")
            return None

        export_segments = self._compute_export_segments()
        if not export_segments:
            messagebox.showwarning(
                "Nothing to export",
                "Your cut ranges remove the full video. Remove some cuts and try again.",
            )
            return None

        input_path = self.input_path_var.get().strip()
        if not input_path or not Path(input_path).exists():
            messagebox.showwarning("Missing input", "Input video path is invalid.")
            return None

        return "single", {
            "input_path": input_path,
            "segments": export_segments,
            "output_path": output_path,
        }

    def _update_compressed_estimate(self) -> None:
        if self.project_clips:
            estimated_bytes = estimate_high_quality_sequence_size_bytes(
                clips=self.project_clips,
                source_infos=self.media_infos,
                quality_percent=self.compression_quality_percent,
            )
            self.compression_estimate_var.set(
                f"Approx compressed size: {format_bytes(estimated_bytes)} (project sequence)"
            )
            return

        if not self.video_info:
            self.compression_estimate_var.set("Approx compressed size: -")
            return

        export_segments = self._compute_export_segments()
        kept_duration = sum(max(0.0, seg.duration) for seg in export_segments)
        if kept_duration <= 0:
            self.compression_estimate_var.set("Approx compressed size: 0 B")
            return

        estimated_bytes = estimate_high_quality_output_size_bytes(
            source_info=self.video_info,
            kept_duration_seconds=kept_duration,
            quality_percent=self.compression_quality_percent,
        )
        source_slice_bytes = int(
            (self.video_info.size_bytes * kept_duration) / max(0.001, self.video_info.duration_seconds)
        )
        if source_slice_bytes > 0:
            saved_pct = max(0.0, 100.0 * (1.0 - (estimated_bytes / source_slice_bytes)))
            self.compression_estimate_var.set(
                f"Approx compressed size: {format_bytes(estimated_bytes)} (about {saved_pct:.0f}% smaller)"
            )
        else:
            self.compression_estimate_var.set(
                f"Approx compressed size: {format_bytes(estimated_bytes)}"
            )

    def _compute_export_segments(self) -> list[Segment]:
        if not self.video_info:
            return []

        base = normalize_and_merge_ranges(self.keep_ranges)
        if not base:
            base = [Segment(0.0, self.video_info.duration_seconds)]

        cuts = normalize_and_merge_ranges(self.cut_ranges)
        if not cuts:
            return [s for s in base if s.duration > 0]

        result: list[Segment] = []
        for keep in base:
            cursor = keep.start_seconds
            for cut in cuts:
                overlap_start = max(keep.start_seconds, cut.start_seconds)
                overlap_end = min(keep.end_seconds, cut.end_seconds)
                if overlap_end <= overlap_start:
                    continue
                if cursor < overlap_start:
                    result.append(Segment(cursor, overlap_start))
                cursor = max(cursor, overlap_end)
            if cursor < keep.end_seconds:
                result.append(Segment(cursor, keep.end_seconds))
        return [s for s in result if s.duration > 0]

    def _start_export(self) -> None:
        if self.export_thread and self.export_thread.is_alive():
            messagebox.showinfo("Busy", "An export is already running.")
            return

        request = self._resolve_export_request()
        if request is None:
            return
        export_kind, export_payload = request
        target_fps = self._resolve_target_fps(export_kind, export_payload)

        self.progress["value"] = 0
        self._set_export_state(True)
        self._log("Starting lossless export...")

        thread = threading.Thread(
            target=self._export_worker,
            kwargs={
                "mode": "lossless",
                "export_kind": export_kind,
                "export_payload": export_payload,
                "target_fps": target_fps,
            },
            daemon=True,
        )
        self.export_thread = thread
        thread.start()

    def _start_compressed_export(self) -> None:
        if self.export_thread and self.export_thread.is_alive():
            messagebox.showinfo("Busy", "An export is already running.")
            return

        request = self._resolve_export_request()
        if request is None:
            return
        export_kind, export_payload = request
        target_fps = self._resolve_target_fps(export_kind, export_payload)

        self.progress["value"] = 0
        self._set_export_state(True)
        self._log(
            f"Starting compressed HQ export with target {self.compression_quality_percent}%..."
        )

        thread = threading.Thread(
            target=self._export_worker,
            kwargs={
                "mode": "compressed",
                "export_kind": export_kind,
                "export_payload": export_payload,
                "quality_percent": self.compression_quality_percent,
                "target_fps": target_fps,
            },
            daemon=True,
        )
        self.export_thread = thread
        thread.start()

    def _export_worker(
        self,
        *,
        mode: str,
        export_kind: str,
        export_payload: object,
        quality_percent: int = 70,
        target_fps: float | None = None,
    ) -> None:
        def _queue_progress(value: float) -> None:
            self.ui_queue.put(("progress", max(0.0, min(1.0, value))))

        def _queue_log(message: str) -> None:
            self.ui_queue.put(("log", message))

        try:
            payload = dict(export_payload) if isinstance(export_payload, dict) else {}
            output_path = str(payload.get("output_path", ""))
            if export_kind == "sequence":
                clips = payload.get("clips", [])
                if mode == "compressed":
                    export_high_quality_sequence(
                        clips=clips,
                        output_path=output_path,
                        source_infos=self.media_infos,
                        quality_percent=quality_percent,
                        target_fps=target_fps,
                        progress_cb=_queue_progress,
                        log_cb=_queue_log,
                    )
                else:
                    export_lossless_sequence(
                        clips=clips,
                        output_path=output_path,
                        target_fps=target_fps,
                        progress_cb=_queue_progress,
                        log_cb=_queue_log,
                    )
            else:
                input_path = str(payload.get("input_path", ""))
                segments = payload.get("segments", [])
                if mode == "compressed":
                    export_high_quality_multi_cut(
                        input_path=input_path,
                        segments=segments,
                        output_path=output_path,
                        quality_percent=quality_percent,
                        target_fps=target_fps,
                        progress_cb=_queue_progress,
                        log_cb=_queue_log,
                    )
                else:
                    export_lossless_multi_cut(
                        input_path=input_path,
                        segments=segments,
                        output_path=output_path,
                        target_fps=target_fps,
                        progress_cb=_queue_progress,
                        log_cb=_queue_log,
                    )
            self.ui_queue.put(("success", (output_path, mode)))
        except FFmpegNotFoundError as exc:
            self.ui_queue.put(("error", f"FFmpeg not found: {exc}"))
        except FFmpegExecutionError as exc:
            self.ui_queue.put(("error", f"FFmpeg error: {exc}"))
        except Exception as exc:
            self.ui_queue.put(("error", f"Unexpected error: {exc}"))

    def _poll_queue(self) -> None:
        if not self.root.winfo_exists():
            return
        try:
            while True:
                event, payload = self.ui_queue.get_nowait()
                if event == "progress":
                    self.progress["value"] = float(payload) * 100.0
                elif event == "log":
                    self._log(str(payload))
                elif event == "success":
                    self.progress["value"] = 100
                    self._set_export_state(False)
                    output_path, mode = payload
                    if mode == "compressed":
                        self._log("Compressed HQ export finished successfully.")
                        messagebox.showinfo("Done", f"Compressed export completed:\n{output_path}")
                    else:
                        self._log("Export finished successfully.")
                        messagebox.showinfo("Done", f"Export completed:\n{output_path}")
                elif event == "error":
                    self._set_export_state(False)
                    self._log(str(payload))
                    messagebox.showerror("Export failed", str(payload))
        except queue.Empty:
            pass
        finally:
            try:
                self.root.after(120, self._poll_queue)
            except TclError:
                return

    def _log(self, message: str) -> None:
        self.log_text.insert("", END, values=(message,))
        items = self.log_text.get_children()
        if len(items) > 500:
            for item in items[:80]:
                self.log_text.delete(item)
        if items:
            self.log_text.see(items[-1])

    def _on_close(self) -> None:
        self._sync_active_source_state()
        self._close_theater_preview()
        self.playing = False
        if self.capture is not None:
            self.capture.release()
            self.capture = None
        self.root.destroy()


def run_app() -> None:
    root = Tk()
    app = VideoEditorApp(root)
    root.minsize(950, 650)
    root.mainloop()
