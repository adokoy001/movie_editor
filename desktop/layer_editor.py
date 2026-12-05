"""Tk dialog for compositing video and image layers."""
import subprocess
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from editor import FPS, MAX_LAYERS, EditorError, Overlay, new_clip
from layer_layout import arrange_lower_rows


FITS = {"contain": "全体を表示", "cover": "枠いっぱいに表示"}
BASE_LAYOUTS = {"single": "画面全体", "splitH": "左半分", "splitV": "上半分"}


class LayerEditor:
    """Edit one clip's muted visual layers as a single undoable change."""

    def __init__(self, studio):
        self.studio = studio
        self.original = studio.project.clips[studio.index]
        self.initial = self.original.expanded_layers(studio.project.ratio)
        self.layers = list(self.initial)  # Back to front; the listbox displays the reverse.
        self.index = len(self.layers) - 1
        self.window = win = tk.Toplevel(studio.root)
        win.title("レイヤー編集 — KOMA")
        win.transient(studio.root)
        win.protocol("WM_DELETE_WINDOW", self.cancel)
        win.bind("<Escape>", lambda _e: self.cancel())
        self.values = {k: tk.StringVar(win) for k in ("x", "y", "width", "height", "opacity", "start", "fit")}
        self.enabled = tk.BooleanVar(win)
        self.base = tk.StringVar(win, BASE_LAYOUTS.get(self.original.layout, BASE_LAYOUTS["single"]))
        self.initial_base = self.base.get()
        self.count = tk.StringVar(win)
        self.widgets = {}
        self.build()
        self.refresh()
        win.grab_set()
        self.listbox.focus_set()

    def build(self):
        content = ttk.Frame(self.window, padding=12)
        content.pack(fill="both", expand=True)
        content.columnconfigure(0, weight=1)
        content.columnconfigure(1, weight=1)
        content.rowconfigure(1, weight=1)
        head = ttk.Frame(content)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(head, text="主素材の配置").pack(side="left")
        self.base_picker = ttk.Combobox(head, textvariable=self.base, values=list(BASE_LAYOUTS.values()),
                                        width=8, state="readonly")
        self.base_picker.pack(side="left", padx=6)
        self.base_picker.bind("<<ComboboxSelected>>", lambda _e: self.run(self.preview))
        ttk.Label(head, textvariable=self.count).pack(side="right")

        left = ttk.Frame(content)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        ttk.Label(left, text="レイヤー（上が前面）").pack(anchor="w")
        listing = ttk.Frame(left)
        listing.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(listing, width=25, height=7, selectmode="browse", exportselection=False)
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listbox.pack(fill="both", expand=True)
        self.listbox.bind("<<ListboxSelect>>", self.on_list)
        buttons = ttk.Frame(left)
        buttons.pack(fill="x", pady=(4, 0))
        for column in range(2):
            buttons.columnconfigure(column, weight=1)
        def list_button(row, col, name, callback):
            widget = ttk.Button(buttons, text=name, width=9, command=lambda: self.run(callback))
            widget.grid(row=row, column=col, sticky="ew", padx=1, pady=1)
            return widget
        self.add_button = list_button(0, 0, "素材を追加…", self.add)
        self.remove_button = list_button(0, 1, "削除", self.remove)
        self.front_button = list_button(1, 0, "前面へ ↑", lambda: self.move(1))
        self.back_button = list_button(1, 1, "背面へ ↓", lambda: self.move(-1))
        self.swap_button = list_button(2, 0, "差し替え…", self.swap)
        self.arrange_button = list_button(2, 1, "下部に整列", self.arrange)

        right = ttk.Frame(content)
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(1, weight=1)
        viewport = ttk.Frame(right, width=210, height=110)
        viewport.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        self.picture = tk.Label(viewport, bg="#151b17", fg="#d4dfce", text="プレビューを準備中…", wraplength=190)
        self.picture.place(relwidth=1, relheight=1)
        self.visible = ttk.Checkbutton(right, text="レイヤーを表示", variable=self.enabled,
                                       command=lambda: self.run(self.preview))
        self.visible.grid(row=1, column=0, columnspan=2, sticky="w")
        for row, (key, label) in enumerate((("x", "左から（%）"), ("y", "上から（%）"),
                ("width", "幅（%）"), ("height", "高さ（%）"), ("opacity", "不透明度（%）"),
                ("start", "素材の開始（秒）"), ("fit", "枠への合わせ方")), start=2):
            ttk.Label(right, text=label).grid(row=row, column=0, sticky="w", pady=1)
            if key == "fit":
                widget = ttk.Combobox(right, values=list(FITS.values()), state="readonly",
                                      textvariable=self.values[key], width=13)
                widget.bind("<<ComboboxSelected>>", lambda _e: self.run(self.preview))
            else:
                widget = ttk.Entry(right, textvariable=self.values[key], width=10)
                widget.bind("<Return>", lambda _e: self.run(self.preview))
            widget.grid(row=row, column=1, sticky="ew", padx=(4, 0), pady=1)
            self.widgets[key] = widget
        bottom = ttk.Frame(content)
        bottom.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(bottom, text="プレビュー", command=lambda: self.run(self.preview)).pack(side="left")
        ttk.Button(bottom, text="適用", command=lambda: self.run(self.apply)).pack(side="right")
        ttk.Button(bottom, text="キャンセル", command=self.cancel).pack(side="right", padx=4)

    def run(self, callback):
        try:
            callback()
        except (EditorError, ValueError, OSError, subprocess.SubprocessError) as e:
            messagebox.showerror("レイヤー編集", str(e), parent=self.window)

    def show_image(self, image, error=""):
        if image:
            w, h = max(1, self.picture.winfo_width()), max(1, self.picture.winfo_height())
            scale = max((image.width() + w - 1) // w, (image.height() + h - 1) // h)
            image = image.subsample(scale) if scale > 1 else image
        self.picture.configure(image=image or "", text=error)
        self.picture.image = image

    def refresh(self):
        self.listbox.delete(0, "end")
        for layer in reversed(self.layers):
            self.listbox.insert("end", ("" if layer.enabled else "［非表示］") + layer.path.name)
        layer = self.layers[self.index] if self.index >= 0 else None
        if layer:
            row = len(self.layers) - 1 - self.index
            self.listbox.selection_set(row)
            self.listbox.see(row)
        self.count.set(f"副素材（無音） {len(self.layers)} / {MAX_LAYERS}")
        if not self.layers:
            self.base.set(BASE_LAYOUTS["single"])
        self.base_picker.configure(state="readonly" if self.layers else "disabled")
        self.enabled.set(bool(layer and layer.enabled))
        self.visible.configure(state="normal" if layer else "disabled")
        for widget, active in ((self.add_button, len(self.layers) < MAX_LAYERS),
                (self.remove_button, layer), (self.swap_button, layer), (self.back_button, self.index > 0),
                (self.front_button, 0 <= self.index < len(self.layers) - 1),
                (self.arrange_button, any(x.enabled for x in self.layers))):
            widget.configure(state="normal" if active else "disabled")
        self.shown = {}
        for key, var in self.values.items():
            value = ""
            if layer:
                if key == "fit":
                    value = FITS[layer.fit]
                elif key == "opacity":
                    value = str(layer.opacity)
                elif key == "start":
                    value = f"{layer.start / FPS:.3f}"
                else:
                    value = f"{100 * getattr(layer, key):.8g}"
            self.shown[key] = value
            var.set(value)
            state = "readonly" if key == "fit" else "normal"
            self.widgets[key].configure(state=state if layer else "disabled")

    def commit_row(self):
        if self.index < 0:
            return
        edits = {"enabled": self.enabled.get()}
        try:
            for key, var in self.values.items():
                text = var.get()
                if text == self.shown[key]:
                    continue
                if key == "fit":
                    edits[key] = next(code for code, label in FITS.items() if label == text)
                elif key == "opacity":
                    edits[key] = int(text)
                elif key == "start":
                    edits[key] = round(float(text) * FPS)
                else:
                    edits[key] = float(text) / 100
        except (ValueError, OverflowError, StopIteration):
            raise EditorError("位置・大きさはパーセント、開始は秒、不透明度は0～100の整数で入力してください。") from None
        updated = replace(self.layers[self.index], **edits)
        updated.check()
        self.layers[self.index] = updated

    def on_list(self, _event):
        selected = self.listbox.curselection()
        if selected:
            self.run(lambda: self.select(len(self.layers) - 1 - selected[0]))

    def select(self, index):
        if index == self.index or not 0 <= index < len(self.layers):
            return
        try:
            self.commit_row()
        except EditorError:
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(len(self.layers) - 1 - self.index)
            raise
        self.index = index
        self.refresh()
        self.studio.queue_frame()

    def add(self):
        self.commit_row()
        if len(self.layers) >= MAX_LAYERS:
            raise EditorError(f"副素材は1クリップに{MAX_LAYERS}枚までです。")
        files = filedialog.askopenfilenames(parent=self.window, title="レイヤーに動画・画像を追加")
        if not files:
            return
        if len(self.layers) + len(files) > MAX_LAYERS:
            raise EditorError(f"追加できるのはあと{MAX_LAYERS-len(self.layers)}枚です。")
        new = []
        for file in files:
            path = Path(file).resolve()
            new_clip(path, self.studio.inspect(path))
            position = len(self.layers) + len(new)
            x, y = (.625 - .29 * (position % 3), .625 - .29 * (position // 3)) if position < 9 else (.18, .18)
            new.append(Overlay(path, x=x, y=y))
        if not self.layers and len(new) > 1:
            new = arrange_lower_rows(tuple(new), self.studio.project.ratio)
        self.layers.extend(new)
        self.index = len(self.layers) - 1
        self.refresh()
        self.studio.queue_frame()

    def swap(self):
        if self.index >= 0:
            self.commit_row()
            file = filedialog.askopenfilename(parent=self.window, title="レイヤーの素材を差し替え")
            if file:
                path = Path(file).resolve()
                new_clip(path, self.studio.inspect(path))
                self.layers[self.index] = replace(self.layers[self.index], path=path)
                self.refresh()
                self.studio.queue_frame()

    def remove(self):
        if self.index >= 0:
            del self.layers[self.index]
            self.index = min(self.index, len(self.layers) - 1)
            self.refresh()
            self.studio.queue_frame()

    def move(self, step):
        i, target = self.index, self.index + step
        if i >= 0 and 0 <= target < len(self.layers):
            self.commit_row()
            self.layers[i], self.layers[target] = self.layers[target], self.layers[i]
            self.index = target
            self.refresh()
            self.studio.queue_frame()

    def arrange(self):
        self.commit_row()
        self.layers = list(arrange_lower_rows(tuple(self.layers), self.studio.project.ratio))
        self.base.set(BASE_LAYOUTS["single"])
        self.refresh()
        self.studio.queue_frame()

    def draft(self):
        if self.initial == tuple(self.layers) and self.base.get() == self.initial_base:
            return self.original
        layout = next(code for code, label in BASE_LAYOUTS.items() if label == self.base.get())
        return replace(self.original, layers=tuple(self.layers), overlay=None, overlay_in=0,
                       layout=layout if self.layers else "single")

    def preview(self):
        self.commit_row()
        self.refresh()
        self.studio.queue_frame()

    def apply(self):
        self.commit_row()
        clip = self.draft()
        clip.check()
        self.window.destroy()
        self.studio.layer_editor = None
        self.studio.set_selected(clip)

    def cancel(self):
        self.window.destroy()
        self.studio.layer_editor = None
        self.studio.queue_frame()
