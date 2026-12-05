"""KOMA Desktop — launch with: python desktop/koma.py"""
from __future__ import annotations

import base64
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk

from editor import (FPS, RATIOS, Cancelled, EditorError, Project, binary, load_project,
                    new_clip, probe, render, same_file, save_frame, save_project, still_frame)
from layer_editor import FITS, LayerEditor
from subtitles import export_srt


LAYOUTS = {"single": "主素材のみ", "splitH": "左右に並べる", "splitV": "上下に並べる", "pip": "ワイプ"}
CORNERS = {"tl": "左上", "tr": "右上", "bl": "左下", "br": "右下"}
CAPTION_SIZES = {"small": "小", "normal": "標準", "large": "大"}
CHOICES = {"layout": LAYOUTS, "corner": CORNERS, "fit": FITS, "caption_size": CAPTION_SIZES}


def display_time(frame: int) -> str:
    return f"{frame // (60 * FPS):02d}:{(frame // FPS) % 60:02d}.{frame % FPS:02d}"


class Studio:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.project = self.saved = Project()
        self.path = None
        self.history, self.future = [], []
        self.index, self.cursor = -1, 0
        self.info = {}
        self.events = queue.Queue()
        self.thumbs = ThreadPoolExecutor(max_workers=1)
        self.thumb_future = self.debounce = None
        self.thumb_id = self.preview_edge = 0
        self.worker = self.stop = None
        self.closing = False
        self.preview_dir = tempfile.TemporaryDirectory(prefix="koma-preview-", ignore_cleanup_errors=True)
        self.preview_cache = None
        self.layer_editor = None
        self.preview_number = 0
        self.player = None
        root.geometry("1020x700")
        root.minsize(740, 580)
        self.build()
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.receive_id = root.after(60, self.receive)
        try:
            binary("ffmpeg")
            binary("ffprobe")
        except EditorError as e:
            self.status.set(str(e))

    def build(self):
        root = self.root
        menu = tk.Menu(root)
        file_menu = tk.Menu(menu, tearoff=False)
        for text, fn in (("新規", self.new), ("開く…", self.open), ("保存", self.save),
                         ("名前を付けて保存…", lambda: self.save(True)), ("現在のフレームをPNG保存…", self.snapshot),
                         ("字幕を書き出す（SRT）…", self.save_subtitles),
                         ("動画を書き出す…", self.export)):
            file_menu.add_command(label=text, command=lambda cb=fn: self.action(cb))
        menu.add_cascade(label="ファイル", menu=file_menu)
        root.configure(menu=menu)
        self.status = tk.StringVar(value="動画または画像を追加して編集を始められます。")
        self.ratio = tk.StringVar(value="16:9")
        self.quality = tk.StringVar(value="720")
        self.music_level = tk.StringVar(value="35")
        self.clock = tk.StringVar()
        self.name = tk.StringVar()
        self.music_name = tk.StringVar()
        self.overlay_name = tk.StringVar()
        self.values = {k: tk.StringVar() for k in ("start", "end", "volume", "caption", "overlay_in",
                                                    "fade_in", "fade_out", "caption_color", *CHOICES)}
        self.body = ttk.Frame(root, padding=12)
        self.body.pack(expand=True, fill="both")
        head = ttk.Frame(self.body)
        head.pack(fill="x", pady=(0, 8))
        ttk.Label(head, text="KOMA", font=("TkDefaultFont", 20, "bold")).pack(side="left")
        ttk.Label(head, text="動画編集室  /  Desktop").pack(side="left", padx=9)
        for text, callback in (("書き出し", self.export), ("PNG保存", self.snapshot), ("保存", self.save), ("開く", self.open),
                               ("新規", self.new)):
            self.button(head, text, callback).pack(side="right", padx=2)

        panes = ttk.Panedwindow(self.body, orient="horizontal")
        panes.pack(fill="both", expand=True)
        monitor = ttk.Frame(panes, padding=5)
        props = ttk.Frame(panes, padding=7)
        panes.add(monitor, weight=3)
        panes.add(props, weight=1)
        viewport = ttk.Frame(monitor, width=320, height=170)
        viewport.pack(expand=True, fill="both")
        self.picture = tk.Label(viewport, bg="#151b17", fg="#d4dfce",
                                text="素材を追加するとここに映像が表示されます")
        self.picture.place(relwidth=1, relheight=1)
        self.picture.bind("<Configure>", self.resize_monitor)
        transport = ttk.Frame(monitor)
        transport.pack(fill="x", pady=5)
        self.button(transport, "◀ 1コマ", lambda: self.seek(self.cursor - 1)).pack(side="left")
        self.button(transport, "1コマ ▶", lambda: self.seek(self.cursor + 1)).pack(side="left")
        ttk.Label(transport, textvariable=self.clock).pack(side="left", padx=6)
        self.button(transport, "音付きプレビュー", self.play).pack(side="right")
        self.slider = ttk.Scale(monitor, from_=0, to=1, command=self.slide)
        self.slider.pack(fill="x")

        ttk.Label(props, text="クリップ設定", font=("TkDefaultFont", 12, "bold")).pack(anchor="w")
        ttk.Label(props, textvariable=self.name, wraplength=235).pack(anchor="w", pady=(3, 7))
        inspector = ttk.Notebook(props)
        inspector.pack(fill="x")
        self.entries = {}
        def tab(title):
            page = ttk.Frame(inspector, padding=6)
            page.columnconfigure(1, weight=1)
            inspector.add(page, text=title)
            return page

        def field(page, row, key, label):
            title = ttk.Label(page, text=label)
            title.grid(row=row, column=0, sticky="w", pady=2)
            if key in CHOICES:
                widget = ttk.Combobox(page, textvariable=self.values[key], width=13, state="readonly",
                                      values=tuple(CHOICES[key].values()))
                widget.bind("<<ComboboxSelected>>", lambda _e: self.action(self.commit_fields))
            else:
                widget = ttk.Entry(page, textvariable=self.values[key], width=14)
                widget.bind("<Return>", lambda _e: self.action(self.commit_fields))
            widget.grid(row=row, column=1, sticky="ew", padx=(5, 0))
            self.entries[key] = widget
            return title, widget

        cut = tab("カット")
        for row, (key, label) in enumerate((("start", "開始（秒）"), ("end", "終了（秒）"),
                ("volume", "元の音量（%）"), ("fade_in", "フェードイン（秒）"), ("fade_out", "フェードアウト（秒）"))):
            field(cut, row, key, label)
        composite = tab("合成")
        overlay_tools = ttk.Frame(composite)
        overlay_tools.grid(row=0, column=0, columnspan=2, sticky="w")
        self.pick_overlay = self.button(overlay_tools, "副素材…", self.add_overlay)
        self.pick_overlay.configure(width=0)
        self.pick_overlay.grid(row=0, column=0)
        self.clear_overlay = self.button(overlay_tools, "外す", self.remove_overlay)
        self.clear_overlay.configure(width=0)
        self.clear_overlay.grid(row=0, column=1, padx=3)
        self.quick_controls = [self.pick_overlay, self.clear_overlay]
        self.edit_layers = self.button(overlay_tools, "レイヤー編集…", self.manage_layers)
        self.edit_layers.configure(width=0)
        self.edit_layers.grid(row=0, column=2)
        ttk.Label(composite, textvariable=self.overlay_name, width=23, anchor="w").grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(3, 2))
        for row, (key, label) in enumerate((("layout", "画面配置"), ("overlay_in", "副素材の開始（秒）"),
                                           ("corner", "ワイプ位置"), ("fit", "枠への合わせ方")), start=2):
            widgets = field(composite, row, key, label)
            if key != "fit":
                self.quick_controls.extend(widgets)
            else:
                self.fit_title = widgets[0]
        captions = tab("テロップ")
        for row, (key, label) in enumerate((("caption", "文字"), ("caption_size", "大きさ"),
                                           ("caption_color", "文字色（#RRGGBB）"))):
            field(captions, row, key, label)
        self.choose_color = self.button(captions, "文字色を選ぶ", self.pick_color)
        self.choose_color.grid(row=3, column=1, sticky="e", pady=4)
        self.button(props, "設定を反映", self.commit_fields).pack(anchor="e", pady=5)
        options = ttk.Frame(props)
        options.pack(fill="x", pady=(8, 3))
        ttk.Label(options, text="画面比率").pack(side="left")
        aspect = ttk.Combobox(options, state="readonly", values=list(RATIOS),
                              textvariable=self.ratio, width=6)
        aspect.pack(side="left", padx=5)
        aspect.bind("<<ComboboxSelected>>", lambda _e: self.action(self.commit_fields))
        ttk.Label(options, text="出力").pack(side="left")
        ttk.Combobox(options, state="readonly", values=("480", "720", "1080"),
                     textvariable=self.quality, width=5).pack(side="left", padx=4)
        ttk.Label(options, text="p").pack(side="left")

        tools = ttk.Frame(self.body)
        tools.pack(fill="x", pady=(8, 3))
        for text, callback in (("＋ 動画・画像", self.add), ("分割", self.split), ("複製", self.duplicate),
                               ("前へ", lambda: self.move(-1)), ("後へ", lambda: self.move(1)),
                               ("削除", self.delete), ("元に戻す", lambda: self.undo(False)),
                               ("やり直す", lambda: self.undo(True))):
            btn = self.button(tools, text, callback)
            btn.configure(width=max(6, len(text) * 2 + 1))
            btn.pack(side="left", padx=(0, 3))
        table = ttk.Frame(self.body)
        table.pack(fill="x")
        self.track = ttk.Treeview(table, show="headings", columns=("name", "layout", "start", "length", "caption"),
                                  height=5, selectmode="browse")
        for key, label, width in (("name", "主素材", 175), ("layout", "画面配置", 100), ("start", "開始位置", 95),
                                  ("length", "長さ", 90), ("caption", "テロップ", 200)):
            self.track.heading(key, text=label)
            self.track.column(key, width=width, minwidth=60, stretch=key in ("name", "caption"))
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.track.yview)
        self.track.configure(yscrollcommand=scroll.set)
        self.track.pack(side="left", expand=True, fill="x")
        scroll.pack(side="right", fill="y")
        self.track.bind("<<TreeviewSelect>>", self.pick)
        music = ttk.Frame(self.body)
        music.pack(fill="x", pady=6)
        self.button(music, "BGMを選択", self.add_music).pack(side="left")
        self.button(music, "外す", self.remove_music).pack(side="left", padx=3)
        ttk.Label(music, textvariable=self.music_name).pack(side="left", padx=6)
        ttk.Label(music, text="音量（%）").pack(side="left")
        gain = ttk.Entry(music, width=5, textvariable=self.music_level)
        gain.pack(side="left", padx=4)
        gain.bind("<Return>", lambda _e: self.action(self.commit_fields))
        self.bar = ttk.Progressbar(self.body, maximum=100)
        self.bar.pack(fill="x", pady=(3, 2))
        foot = ttk.Frame(self.body)
        foot.pack(fill="x")
        ttk.Label(foot, textvariable=self.status, wraplength=660).pack(side="left")
        self.abort = ttk.Button(foot, text="中止", command=self.cancel, state="disabled")
        self.abort.pack(side="right")
        modifier = "Command" if sys.platform == "darwin" else "Control"
        for key, fn in (("s", self.save), ("o", self.open), ("n", self.new),
                        ("z", lambda: self.undo(False)), ("y", lambda: self.undo(True))):
            root.bind(f"<{modifier}-{key}>", lambda e, cb=fn: self.shortcut(e, cb))

    def shortcut(self, event, callback):
        if event.keysym in ("z", "y") and isinstance(event.widget, ttk.Entry):
            return
        self.action(callback)
        return "break"

    def button(self, parent, text, callback):
        return ttk.Button(parent, text=text, command=lambda: self.action(callback))

    def action(self, callback):
        if self.worker or self.closing or self.layer_editor:
            return
        try:
            callback()
        except (EditorError, OSError, ValueError, subprocess.SubprocessError) as e:
            messagebox.showerror("KOMA Desktop", str(e), parent=self.root)

    def remember(self, new):
        if new != self.project:
            self.history.append((self.project, self.index, self.cursor))
            self.history = self.history[-60:]
            self.future.clear()
            self.project = new

    def offset(self, index):
        return sum(c.frames for c in self.project.clips[:index])

    def refresh(self):
        p = self.project
        self.index = min(max(self.index, 0), len(p.clips) - 1)
        self.cursor = min(max(0, self.cursor), max(0, p.frames - 1))
        self.root.title(("* " if p != self.saved else "") +
                        (self.path.name if self.path else "新規プロジェクト") + " — KOMA Desktop")
        self.ratio.set(p.ratio)
        self.music_level.set(str(p.music_volume))
        self.music_name.set(p.music.name if p.music else "BGMなし")
        self.track.delete(*self.track.get_children())
        total = 0
        for i, c in enumerate(p.clips):
            layout = f"レイヤー {len(c.layers)}枚" if c.layers else LAYOUTS[c.layout]
            self.track.insert("", "end", iid=str(i), values=(c.path.name, layout, display_time(total),
                              display_time(c.frames), c.caption))
            total += c.frames
        if self.index >= 0:
            self.track.selection_set(str(self.index))
            self.track.see(str(self.index))
        self.fill_fields()
        self.slider.configure(to=max(1, p.frames - 1))
        self.slider.set(self.cursor)
        self.update_clock()
        self.queue_frame()

    def fill_fields(self):
        c = self.project.clips[self.index] if self.index >= 0 else None
        self.name.set(c.path.name if c else "クリップを選択してください")
        if c and c.layers:
            self.overlay_name.set(f"表示中のレイヤー：{sum(layer.enabled for layer in c.layers)} / {len(c.layers)}")
        else:
            self.overlay_name.set(f"副素材（無音）：{c.overlay.name}" if c and c.overlay else "副素材なし")
        for widget in self.quick_controls:
            if c and c.layers:
                widget.grid_remove()
            else:
                widget.grid()
        self.fit_title.configure(text="主素材の合わせ方" if c and c.layers else "枠への合わせ方")
        self.edit_layers.configure(state="normal" if c else "disabled")
        self.pick_overlay.configure(state="normal" if c and not c.layers else "disabled")
        self.clear_overlay.configure(state="normal" if c and c.overlay else "disabled")
        self.choose_color.configure(state="normal" if c else "disabled")
        for key, entry in self.entries.items():
            enabled = bool(c)
            value = getattr(c, key) if c else ""
            if c:
                if key in ("start", "end", "overlay_in", "fade_in", "fade_out"):
                    value = f"{value / FPS:.3f}"
                elif key in CHOICES:
                    value = CHOICES[key][value]
                if key == "layout":
                    enabled = bool(c.overlay)
                elif key == "overlay_in":
                    enabled = bool(c.overlay and c.layout != "single")
                elif key == "corner":
                    enabled = bool(c.overlay and c.layout == "pip")
            self.values[key].set(value)
            state = "readonly" if key in CHOICES else "normal"
            entry.configure(state=state if enabled else "disabled")

    def commit_fields(self, refresh=True):
        try:
            music_volume = int(self.music_level.get())
            if not 0 <= music_volume <= 100:
                raise ValueError
            p = replace(self.project, ratio=self.ratio.get(), music_volume=music_volume)
            if self.index >= 0:
                c = p.clips[self.index]
                if self.values["caption"].get() != c.caption and len(self.values["caption"].get()) > 160:
                    raise EditorError("テロップは160文字までです。")
                times = {key: round(float(self.values[key].get()) * FPS)
                         for key in ("start", "end", "overlay_in", "fade_in", "fade_out")}
                if not 0 <= times["start"] < times["end"]:
                    raise EditorError("開始から終了までを1コマ以上にしてください。")
                if min(times["fade_in"], times["fade_out"], times["overlay_in"]) < 0:
                    raise EditorError("フェード時間と副素材の開始位置は0秒以上にしてください。")
                half = (times["end"] - times["start"]) // 2
                for key in ("fade_in", "fade_out"):
                    times[key] = min(times[key], half)
                choices = {key: next(code for code, label in labels.items() if label == self.values[key].get())
                           for key, labels in CHOICES.items()}
                updated = replace(c, **times, **choices, volume=int(self.values["volume"].get()),
                                  caption=self.values["caption"].get(), caption_color=self.values["caption_color"].get().lower())
                if not updated.still and updated.end != c.end and updated.end > self.inspect(updated.path).frames:
                    raise EditorError("終了位置が素材の長さを超えています。")
                p = replace(p, clips=p.clips[:self.index] + (updated,) + p.clips[self.index + 1:])
            p.check()
        except (ValueError, OverflowError):
            raise EditorError("時刻には秒数、音量には0〜100の整数を入力してください。") from None
        except StopIteration:
            raise EditorError("クリップ設定の選択肢を選び直してください。") from None
        if p != self.project:
            self.remember(p)
            if refresh:
                self.refresh()
        elif refresh:
            self.fill_fields()

    def add_overlay(self):
        if self.index < 0 or self.project.clips[self.index].layers:
            return
        self.commit_fields()
        file = filedialog.askopenfilename(parent=self.root, title="副素材の動画・画像を選択")
        if not file:
            return
        path = Path(file).resolve()
        new_clip(path, self.inspect(path))
        c = self.project.clips[self.index]
        updated = replace(c, overlay=path, overlay_in=0, layout="splitH" if c.layout == "single" else c.layout)
        self.set_selected(updated)

    def remove_overlay(self):
        if self.index >= 0 and not self.project.clips[self.index].layers:
            self.commit_fields()
            self.set_selected(replace(self.project.clips[self.index], overlay=None, overlay_in=0, layout="single"))

    def manage_layers(self):
        if self.index < 0:
            return
        if not self.layer_editor:
            self.commit_fields()
            self.layer_editor = LayerEditor(self)
            self.queue_frame()
        self.layer_editor.window.lift()
        return self.layer_editor

    def set_selected(self, clip):
        clips = self.project.clips
        self.remember(replace(self.project, clips=(*clips[:self.index], clip, *clips[self.index + 1:])))
        self.refresh()

    def pick_color(self):
        if self.index >= 0:
            c = self.project.clips[self.index]
            _, color = colorchooser.askcolor(color=c.caption_color, title="テロップの文字色", parent=self.root)
            if color:
                self.values["caption_color"].set(color)
                self.commit_fields()

    def inspect(self, path):
        if path not in self.info:
            self.info[path] = probe(path)
        return self.info[path]

    def pick(self, _event):
        selection = self.track.selection()
        if not selection:
            return
        i = int(selection[0])
        if i == self.index:
            return
        if self.worker:
            if self.index >= 0:
                self.track.selection_set(str(self.index))
            return
        def select():
            try:
                self.commit_fields(False)
            except Exception:
                self.track.selection_set(str(self.index))
                raise
            self.index, self.cursor = i, self.offset(i)
            self.refresh()
        self.action(select)

    def slide(self, value):
        if not self.worker and self.project.frames:
            pos = min(self.project.frames - 1, round(float(value)))
            if pos != self.cursor:
                self.seek(pos)

    def seek(self, pos):
        if not self.project.frames:
            return
        pos = min(max(0, pos), self.project.frames - 1)
        i, _ = self.project.at(pos)
        if i != self.index:
            try:
                self.commit_fields(False)
            except (EditorError, OSError, ValueError) as e:
                self.slider.set(self.cursor)
                self.status.set(str(e))
                return
            pos = min(pos, self.project.frames - 1)
            self.index, _ = self.project.at(pos)
            self.cursor = pos
            self.refresh()
        else:
            self.cursor = pos
            self.slider.set(pos)
            self.update_clock()
            self.queue_frame()

    def update_clock(self):
        self.clock.set(display_time(self.cursor) + " / " + display_time(self.project.frames))

    def monitor_edge(self):
        x, y = RATIOS[self.project.ratio]
        w, h = self.picture.winfo_width() - 4, self.picture.winfo_height() - 4
        edge = min(w / x, h / y) * min(x, y)
        return max(32, min(480, 2 * int(edge / 2)))

    def resize_monitor(self, _event):
        if self.project.clips and self.monitor_edge() != self.preview_edge:
            self.queue_frame()

    def queue_frame(self):
        self.thumb_id += 1
        if self.debounce:
            self.root.after_cancel(self.debounce)
            self.debounce = None
        if self.thumb_future:
            self.thumb_future.cancel()
        if not self.project.clips:
            self.picture.configure(image="", text="動画または画像を追加してください")
            self.picture.image = None
            return
        i, offset = self.project.at(self.cursor)
        c, ratio, token = self.project.clips[i], self.project.ratio, self.thumb_id
        if self.layer_editor:
            c = self.layer_editor.draft()
            offset = max(0, min(c.frames - 1, self.cursor - self.offset(self.index)))
        edge = self.preview_edge = self.monitor_edge()
        info = self.info.get(c.path)
        def read():
            try:
                data = still_frame(c, info or probe(c.path), ratio, offset, edge=edge)
                self.events.put(("thumb", token, data))
            except Exception as e:
                self.events.put(("thumb-error", token, str(e)))
        def submit():
            self.debounce = None
            self.thumb_future = self.thumbs.submit(read)
        self.debounce = self.root.after(90, submit)

    def add(self):
        self.commit_fields()
        files = filedialog.askopenfilenames(parent=self.root, title="動画・画像を追加")
        if not files:
            return
        new, errors = [], []
        for file in files:
            path = Path(file).resolve()
            try:
                new.append(new_clip(path, self.inspect(path)))
            except (EditorError, OSError, subprocess.SubprocessError) as e:
                errors.append(str(e))
        if new:
            i, frame = len(self.project.clips), self.project.frames
            self.remember(replace(self.project, clips=(*self.project.clips, *new)))
            self.index, self.cursor = i, frame
            self.refresh()
        if errors:
            messagebox.showwarning("読み込めなかった素材", "\n".join(errors), parent=self.root)

    def change_clips(self, clips, index):
        self.remember(replace(self.project, clips=tuple(clips)))
        self.index = min(index, len(clips) - 1)
        self.cursor = self.offset(self.index) if self.index >= 0 else 0
        self.refresh()

    def move(self, step):
        self.commit_fields()
        i, j = self.index, self.index + step
        if i >= 0 and 0 <= j < len(self.project.clips):
            clips = list(self.project.clips)
            clips[i], clips[j] = clips[j], clips[i]
            self.change_clips(clips, j)

    def delete(self):
        self.commit_fields()
        i = self.index
        if i >= 0:
            self.change_clips(self.project.clips[:i] + self.project.clips[i + 1:], i)

    def duplicate(self):
        self.commit_fields()
        clips, i = self.project.clips, self.index
        if i >= 0:
            self.change_clips((*clips[:i + 1], clips[i], *clips[i + 1:]), i + 1)

    def split(self):
        self.commit_fields()
        if self.index >= 0:
            i, local = self.project.at(self.cursor)
            self.remember(self.project.split(i, local))
            self.index = i + 1
            self.refresh()

    def undo(self, forward):
        self.commit_fields()
        source, dest = (self.future, self.history) if forward else (self.history, self.future)
        if source:
            dest.append((self.project, self.index, self.cursor))
            self.project, self.index, self.cursor = source.pop()
            self.refresh()

    def add_music(self):
        self.commit_fields()
        file = filedialog.askopenfilename(parent=self.root, title="BGMを選択")
        if file:
            path = Path(file).resolve()
            if self.inspect(path).audio is None:
                raise EditorError("この素材に音声トラックがありません。")
            self.remember(replace(self.project, music=path))
            self.refresh()

    def remove_music(self):
        self.commit_fields()
        self.remember(replace(self.project, music=None))
        self.refresh()

    def save(self, choose=False):
        self.commit_fields()
        path = self.path
        if not path or choose:
            file = filedialog.asksaveasfilename(parent=self.root, title="プロジェクトを保存",
                       defaultextension=".koma.json", filetypes=[("KOMA project", "*.koma.json")])
            if not file:
                return False
            path = Path(file)
        save_project(path, self.project)
        self.saved, self.path = self.project, path
        self.refresh()
        self.status.set("保存しました：" + path.name)
        return True

    def can_replace(self):
        self.commit_fields()
        if self.project == self.saved:
            return True
        result = messagebox.askyesnocancel("変更を保存", "現在のプロジェクトを保存しますか？", parent=self.root)
        return result is False or (result is True and self.save())

    def reset(self, p, path, *, saved=None):
        self.history.clear()
        self.future.clear()
        self.info.clear()
        if self.preview_cache:
            try:
                self.preview_cache[1].unlink(missing_ok=True)
            except OSError:
                pass
        self.preview_cache = None
        self.index, self.cursor = 0, 0
        self.saved = p if saved is None else saved
        self.project = p
        self.path = path
        self.refresh()

    def new(self):
        if self.can_replace():
            self.reset(Project(), None)

    def open(self):
        if not self.can_replace():
            return
        file = filedialog.askopenfilename(parent=self.root, title="プロジェクトを開く",
                                         filetypes=[("KOMA project", "*.json"), ("All files", "*")])
        if not file:
            return
        path = Path(file)
        original = load_project(path)
        replacements = {}
        paths = [c.path for c in original.clips]
        paths.extend(c.overlay for c in original.clips if c.overlay)
        paths.extend(layer.path for c in original.clips for layer in c.layers)
        if original.music:
            paths.append(original.music)
        for missing in dict.fromkeys(paths):
            if not missing.is_file():
                found = filedialog.askopenfilename(parent=self.root, title="素材を再指定：" + missing.name)
                if not found:
                    return
                replacements[missing] = Path(found).resolve()
        if replacements:
            clips = []
            for c in original.clips:
                if c.path in replacements:
                    asset = replacements[c.path]
                    visual = new_clip(asset, self.inspect(asset))
                    if visual.still != c.still or (not c.still and visual.end < c.end):
                        raise EditorError("カットと種類・長さが合う素材を選んでください：" + asset.name)
                for secondary in (c.overlay, *(layer.path for layer in c.layers)):
                    if secondary in replacements:
                        asset = replacements[secondary]
                        new_clip(asset, self.inspect(asset))
                clips.append(replace(c, path=replacements.get(c.path, c.path),
                                     overlay=replacements.get(c.overlay, c.overlay),
                                     layers=tuple(replace(layer, path=replacements.get(layer.path, layer.path))
                                                  for layer in c.layers)))
            music = replacements.get(original.music, original.music)
            if original.music in replacements and self.inspect(music).audio is None:
                raise EditorError("BGMには音声を含む素材を選んでください。")
            updated = replace(original, clips=tuple(clips), music=music)
            self.reset(updated, path, saved=original)
            self.status.set("素材を再指定しました。保存すると参照先を更新します。")
        else:
            self.reset(original, path)

    def output_path(self, title, name, suffix, filetype):
        file = filedialog.asksaveasfilename(parent=self.root, title=title, initialfile=name,
                                            defaultextension=suffix, filetypes=[(filetype, "*" + suffix)])
        if not file:
            return None
        path = Path(file)
        if self.path and same_file(self.path, path):
            raise EditorError("プロジェクトとは別の出力先を選んでください。")
        return path

    def snapshot(self):
        self.commit_fields()
        if not self.project.frames:
            raise EditorError("動画または画像を追加してください。")
        path = self.output_path("現在のフレームをPNGで保存", f"koma-frame-{self.cursor:06d}.png", ".png", "PNG")
        if path:
            self.start_job(path, int(self.quality.get()), "png")

    def save_subtitles(self):
        self.commit_fields()
        if not any(c.caption.strip() for c in self.project.clips):
            raise EditorError("テロップを入力してから字幕を書き出してください。")
        path = self.output_path("字幕を書き出す", "koma.srt", ".srt", "SubRip")
        if path:
            export_srt(self.project, path)
            self.status.set("字幕を書き出しました：" + str(path))

    def export(self):
        self.commit_fields()
        if not self.project.frames:
            raise EditorError("動画または画像を追加してください。")
        path = self.output_path("MP4に書き出す", "koma.mp4", ".mp4", "MP4 video")
        if path:
            self.start_job(path, int(self.quality.get()), "video")

    def play(self):
        self.commit_fields()
        if not self.project.frames:
            raise EditorError("動画または画像を追加してください。")
        if self.preview_cache and self.preview_cache[0] == self.project:
            self.open_player(self.preview_cache[1])
            return
        self.preview_number += 1
        path = Path(self.preview_dir.name) / f"preview-{self.preview_number}.mp4"
        self.start_job(path, 360, "preview")

    def open_player(self, path):
        if self.player and self.player.poll() is None:
            self.player.terminate()
        ffplay = shutil.which("ffplay")
        if ffplay:
            self.player = subprocess.Popen([ffplay, "-hide_banner", "-loglevel", "error",
                "-autoexit", "-window_title", "KOMA — プレビュー", str(path)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **(
                    {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
        elif os.name == "nt":
            os.startfile(str(path))
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])

    def start_job(self, path, edge, kind):
        self.stop = None if kind == "png" else threading.Event()
        stop, project, frame = self.stop, self.project, self.cursor
        self.abort.configure(state="normal" if stop else "disabled")
        self.bar["value"] = 0
        self.status.set({"preview": "音付きプレビューを準備中…", "png": "PNGを保存中…",
                         "video": "書き出しを準備中…"}[kind])
        def run():
            try:
                if kind == "png":
                    save_frame(project, frame, path, edge)
                else:
                    render(project, path, edge, stop, lambda f, label: self.events.put(("progress", f, label)))
                self.events.put(("done", path, kind, project))
            except Exception as e:
                self.events.put(("failed", str(e), isinstance(e, Cancelled)))
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def cancel(self):
        if self.stop:
            self.stop.set()
            self.status.set("中止しています…")

    def receive(self):
        self.receive_id = None
        try:
            while True:
                kind, *args = self.events.get_nowait()
                if kind in ("thumb", "thumb-error") and args[0] == self.thumb_id:
                    if kind == "thumb":
                        img = tk.PhotoImage(data=base64.b64encode(args[1]).decode("ascii"), format="png")
                        self.picture.configure(image=img, text="")
                        self.picture.image = img
                        if self.layer_editor:
                            self.layer_editor.show_image(img)
                    else:
                        self.picture.configure(image="", text=args[1])
                        self.picture.image = None
                        if self.layer_editor:
                            self.layer_editor.show_image(None, args[1])
                elif kind == "progress" and not self.closing:
                    self.bar["value"] = 100 * args[0]
                    self.status.set(args[1])
                elif kind in ("done", "failed"):
                    self.worker = self.stop = None
                    self.abort.configure(state="disabled")
                    if self.closing:
                        if kind == "failed" and not args[1]:
                            messagebox.showerror("KOMA Desktop", args[0], parent=self.root)
                        self.dispose()
                        return
                    if kind == "done":
                        path, job_kind, project = args
                        self.bar["value"] = 100
                        self.status.set("プレビューの準備ができました。" if job_kind == "preview" else "書き出しました：" + str(path))
                        if job_kind == "preview":
                            old = self.preview_cache
                            self.preview_cache = (project, path)
                            self.action(lambda: self.open_player(path))
                            if old and old[1] != path:
                                try:
                                    old[1].unlink(missing_ok=True)
                                except OSError:
                                    pass
                    else:
                        self.bar["value"] = 0
                        self.status.set(args[0])
                        if not args[1]:
                            messagebox.showerror("KOMA Desktop", args[0], parent=self.root)
        except queue.Empty:
            pass
        self.receive_id = self.root.after(60, self.receive)

    def close(self):
        if self.closing:
            return
        if self.layer_editor:
            self.layer_editor.window.lift()
            return
        if self.worker and self.stop and not messagebox.askyesno(
                "処理を中止", "進行中の処理を中止して閉じますか？", parent=self.root):
            return
        try:
            if not self.can_replace():
                return
        except (EditorError, ValueError, OSError) as e:
            messagebox.showerror("KOMA Desktop", str(e), parent=self.root)
            return
        if self.worker:
            self.closing = True
            if self.stop:
                self.cancel()
            else:
                self.status.set("PNGの保存が終わり次第、閉じます。")
        else:
            self.dispose()

    def dispose(self):
        if self.receive_id:
            self.root.after_cancel(self.receive_id)
        if self.debounce:
            self.root.after_cancel(self.debounce)
        self.thumbs.shutdown(wait=False, cancel_futures=True)
        if self.player and self.player.poll() is None:
            self.player.terminate()
            try:
                self.player.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.player.kill()
                self.player.wait()
        try:
            self.preview_dir.cleanup()
        except OSError:
            pass  # An operating-system video player may still hold its preview file.
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    studio = Studio(root)
    if "--check-startup" in sys.argv[1:]:
        root.after(350, studio.dispose)
    root.mainloop()
