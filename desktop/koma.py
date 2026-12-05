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
from tkinter import filedialog, messagebox, ttk

from editor import (FPS, RATIOS, Cancelled, EditorError, Project, binary, load_project,
                    new_clip, probe, render, same_file, save_project, still_frame)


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
        self.thumb_id = 0
        self.worker = self.stop = None
        self.closing = False
        self.preview_dir = tempfile.TemporaryDirectory(prefix="koma-preview-", ignore_cleanup_errors=True)
        self.preview_cache = None
        self.preview_number = 0
        self.player = None
        root.geometry("1020x700")
        root.minsize(740, 580)
        self.build()
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(60, self.receive)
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
                         ("名前を付けて保存…", lambda: self.save(True)), ("動画を書き出す…", self.export)):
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
        self.values = {k: tk.StringVar() for k in ("start", "end", "volume", "caption")}
        self.body = ttk.Frame(root, padding=12)
        self.body.pack(expand=True, fill="both")
        head = ttk.Frame(self.body)
        head.pack(fill="x", pady=(0, 8))
        ttk.Label(head, text="KOMA", font=("TkDefaultFont", 20, "bold")).pack(side="left")
        ttk.Label(head, text="動画編集室  /  Desktop").pack(side="left", padx=9)
        for text, callback in (("書き出し", self.export), ("保存", self.save), ("開く", self.open),
                               ("新規", self.new)):
            self.button(head, text, callback).pack(side="right", padx=2)

        panes = ttk.Panedwindow(self.body, orient="horizontal")
        panes.pack(fill="both", expand=True)
        monitor = ttk.Frame(panes, padding=5)
        props = ttk.Frame(panes, padding=7)
        panes.add(monitor, weight=3)
        panes.add(props, weight=1)
        self.picture = tk.Label(monitor, bg="#151b17", fg="#d4dfce",
                                text="素材を追加するとここに映像が表示されます")
        self.picture.pack(expand=True, fill="both")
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
        form = ttk.Frame(props)
        form.pack(fill="x")
        self.entries = {}
        for row, (key, label) in enumerate((("start", "開始（秒）"), ("end", "終了（秒）"),
                                            ("volume", "元の音量（%）"), ("caption", "テロップ"))):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=2)
            e = ttk.Entry(form, textvariable=self.values[key], width=14)
            e.grid(row=row, column=1, sticky="ew", padx=(5, 0))
            e.bind("<Return>", lambda _e: self.action(self.commit_fields))
            self.entries[key] = e
        form.columnconfigure(1, weight=1)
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
        for text, callback in (("＋ 動画・画像", self.add), ("分割", self.split),
                               ("前へ", lambda: self.move(-1)), ("後へ", lambda: self.move(1)),
                               ("削除", self.delete), ("元に戻す", lambda: self.undo(False)),
                               ("やり直す", lambda: self.undo(True))):
            self.button(tools, text, callback).pack(side="left", padx=(0, 3))
        table = ttk.Frame(self.body)
        table.pack(fill="x")
        self.track = ttk.Treeview(table, show="headings", columns=("name", "start", "length", "caption"),
                                  height=5, selectmode="browse")
        for key, label, width in (("name", "素材", 235), ("start", "開始位置", 95),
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
        if self.worker or self.closing:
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
            self.track.insert("", "end", iid=str(i), values=(c.path.name, display_time(total),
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
        for key, value in zip(self.entries, (f"{c.start/FPS:.3f}", f"{c.end/FPS:.3f}",
                                             str(c.volume), c.caption) if c else ("", "", "", "")):
            self.values[key].set(value)
            self.entries[key].configure(state="normal" if c else "disabled")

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
                updated = replace(c, start=round(float(self.values["start"].get()) * FPS),
                                  end=round(float(self.values["end"].get()) * FPS),
                                  volume=int(self.values["volume"].get()), caption=self.values["caption"].get())
                if not 0 <= updated.start < updated.end:
                    raise EditorError("開始から終了までを1コマ以上にしてください。")
                if not updated.still and updated != c and updated.end > self.inspect(updated.path).frames:
                    raise EditorError("終了位置が素材の長さを超えています。")
                p = replace(p, clips=p.clips[:self.index] + (updated,) + p.clips[self.index + 1:])
            p.check()
        except (ValueError, OverflowError):
            raise EditorError("時刻には秒数、音量には0〜100の整数を入力してください。") from None
        if p != self.project:
            self.remember(p)
            if refresh:
                self.refresh()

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
        info = self.info.get(c.path)
        def read():
            try:
                data = still_frame(c, info or probe(c.path), ratio, offset)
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

    def reset(self, p, path):
        self.history.clear()
        self.future.clear()
        self.info.clear()
        self.index, self.cursor = 0, 0
        self.saved = self.project = p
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
        paths = [c.path for c in original.clips] + ([original.music] if original.music else [])
        for missing in dict.fromkeys(paths):
            if not missing.is_file():
                found = filedialog.askopenfilename(parent=self.root, title="素材を再指定：" + missing.name)
                if not found:
                    return
                replacements[missing] = Path(found).resolve()
        self.reset(original, path)
        if replacements:
            self.project = replace(original, clips=tuple(replace(c, path=replacements.get(c.path, c.path))
                                   for c in original.clips), music=replacements.get(original.music, original.music))
            self.refresh()
            self.status.set("素材を再指定しました。保存すると参照先を更新します。")

    def export(self):
        self.commit_fields()
        if not self.project.frames:
            raise EditorError("動画または画像を追加してください。")
        file = filedialog.asksaveasfilename(parent=self.root, title="MP4に書き出す", defaultextension=".mp4",
                                            filetypes=[("MP4 video", "*.mp4")])
        if file:
            path = Path(file)
            if self.path and same_file(self.path, path):
                raise EditorError("プロジェクトとは別の出力先を選んでください。")
            self.start_job(path, int(self.quality.get()), False)

    def play(self):
        self.commit_fields()
        if not self.project.frames:
            raise EditorError("動画または画像を追加してください。")
        if self.preview_cache and self.preview_cache[0] == self.project:
            self.open_player(self.preview_cache[1])
            return
        self.preview_number += 1
        path = Path(self.preview_dir.name) / f"preview-{self.preview_number}.mp4"
        self.start_job(path, 360, True)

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

    def start_job(self, path, edge, preview):
        self.stop = threading.Event()
        stop, project = self.stop, self.project
        self.abort.configure(state="normal")
        self.bar["value"] = 0
        self.status.set("音付きプレビューを準備中…" if preview else "書き出しを準備中…")
        def run():
            try:
                render(project, path, edge, stop, lambda f, label: self.events.put(("progress", f, label)))
                self.events.put(("done", path, preview, project))
            except Exception as e:
                self.events.put(("failed", str(e), isinstance(e, Cancelled)))
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def cancel(self):
        if self.stop:
            self.stop.set()
            self.status.set("中止しています…")

    def receive(self):
        try:
            while True:
                kind, *args = self.events.get_nowait()
                if kind in ("thumb", "thumb-error") and args[0] == self.thumb_id:
                    if kind == "thumb":
                        img = tk.PhotoImage(data=base64.b64encode(args[1]).decode("ascii"), format="png")
                        self.picture.configure(image=img, text="")
                        self.picture.image = img
                    else:
                        self.picture.configure(image="", text=args[1])
                        self.picture.image = None
                elif kind == "progress" and not self.closing:
                    self.bar["value"] = 100 * args[0]
                    self.status.set(args[1])
                elif kind in ("done", "failed"):
                    self.worker = self.stop = None
                    self.abort.configure(state="disabled")
                    if self.closing:
                        self.dispose()
                        return
                    if kind == "done":
                        path, preview, project = args
                        self.status.set("プレビューの準備ができました。" if preview else "書き出しました：" + str(path))
                        if preview:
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
        self.root.after(60, self.receive)

    def close(self):
        if self.closing:
            return
        if self.worker and not messagebox.askyesno("処理を中止", "進行中の処理を中止して閉じますか？", parent=self.root):
            return
        try:
            if not self.can_replace():
                return
        except (EditorError, ValueError, OSError) as e:
            messagebox.showerror("KOMA Desktop", str(e), parent=self.root)
            return
        if self.worker:
            self.closing = True
            self.cancel()
        else:
            self.dispose()

    def dispose(self):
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
