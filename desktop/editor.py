"""KOMA Desktop project format and local media renderer. Time is measured in frames."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import sys
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG
from typing import Callable

FPS = 30
MAX_LAYERS = 10
RATIOS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}
STILLS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
Progress = Callable[[float, str], None]


class EditorError(Exception):
    pass


class Cancelled(EditorError):
    pass


def integer(value, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise EditorError("プロジェクト内の数値が範囲外です。")
    return value


@dataclass(frozen=True)
class Overlay:
    path: Path
    start: int = 0
    x: float = .625
    y: float = .625
    width: float = .34
    height: float = .34
    fit: str = "contain"
    opacity: int = 100
    enabled: bool = True
    matte: bool = False  # Older split/PiP panes used a black background.

    def check(self) -> None:
        integer(self.start, 0, 2**31 - 1)
        integer(self.opacity, 0, 100)
        if (not isinstance(self.path, Path) or self.fit not in ("contain", "cover")
                or type(self.enabled) is not bool or type(self.matte) is not bool):
            raise EditorError("レイヤーの素材または表示設定を読み取れません。")
        rect = (self.x, self.y, self.width, self.height)
        if (any(type(n) not in (int, float) or not 0 <= n <= 1 for n in rect)
                or self.width == 0 or self.height == 0
                or self.x + self.width > 1 + 1e-9 or self.y + self.height > 1 + 1e-9):
            raise EditorError("レイヤーの位置とサイズを画面内に収めてください。")


@dataclass(frozen=True)
class Clip:
    path: Path
    still: bool
    start: int
    end: int
    volume: int = 100
    caption: str = ""
    overlay: Path | None = None
    overlay_in: int = 0
    layout: str = "single"
    corner: str = "br"
    fit: str = "contain"
    fade_in: int = 0
    fade_out: int = 0
    caption_size: str = "normal"
    caption_color: str = "#ffffff"
    layers: tuple[Overlay, ...] = ()

    @property
    def frames(self) -> int:
        return self.end - self.start

    @property
    def active_overlay(self) -> Path | None:
        return self.overlay if not self.layers and self.layout != "single" else None

    def expanded_layers(self, ratio: str = "16:9") -> tuple[Overlay, ...]:
        """Expose legacy side-by-side and inset panes as editable layers."""
        if self.layers or self.overlay is None:
            return self.layers
        if self.layout == "splitH":
            rect = (.5, 0, .5, 1)
        elif self.layout == "splitV":
            rect = (0, .5, 1, .5)
        else:
            rw, rh = RATIOS[ratio]
            margin = .035 * min(rw, rh)
            mx, my = margin / rw, margin / rh
            rect = (mx if self.corner[1] == "l" else 1 - .34 - mx,
                    my if self.corner[0] == "t" else 1 - .34 - my, .34, .34)
        return (Overlay(self.overlay, self.overlay_in, *rect, fit=self.fit,
                        enabled=self.layout != "single", matte=True),)

    def visible_layers(self, ratio: str) -> tuple[Overlay, ...]:
        return tuple(layer for layer in self.expanded_layers(ratio) if layer.enabled and layer.opacity)

    @property
    def fades(self) -> tuple[int, int]:
        half = self.frames // 2
        return min(self.fade_in, half), min(self.fade_out, half)

    def check(self) -> None:
        integer(self.start, 0, 2**31 - 2)
        integer(self.end, self.start + 1, 2**31 - 1)
        integer(self.volume, 0, 100)
        for frames in (self.overlay_in, self.fade_in, self.fade_out):
            integer(frames, 0, 2**31 - 1)
        if (self.layout not in ("single", "splitH", "splitV", "pip")
                or self.corner not in ("tl", "tr", "bl", "br")
                or self.fit not in ("contain", "cover")
                or self.caption_size not in ("small", "normal", "large")
                or not isinstance(self.caption_color, str)
                or not re.fullmatch("#[0-9a-fA-F]{6}", self.caption_color)
                or (self.overlay is not None and not isinstance(self.overlay, Path))):
            raise EditorError("画面合成またはテロップの設定を読み取れません。")
        if type(self.still) is not bool or not isinstance(self.caption, str) or len(self.caption) > 160:
            raise EditorError("クリップ設定を読み取れません。")
        if not isinstance(self.layers, tuple) or len(self.layers) > MAX_LAYERS:
            raise EditorError(f"レイヤーは1カットにつき最大{MAX_LAYERS}枚です。")
        for layer in self.layers:
            if not isinstance(layer, Overlay):
                raise EditorError("レイヤーを読み取れません。")
            layer.check()


@dataclass(frozen=True)
class Project:
    clips: tuple[Clip, ...] = ()
    ratio: str = "16:9"
    music: Path | None = None
    music_volume: int = 35

    @property
    def frames(self) -> int:
        return sum(c.frames for c in self.clips)

    def check(self) -> None:
        if self.ratio not in RATIOS:
            raise EditorError("対応していない画面比率です。")
        integer(self.music_volume, 0, 100)
        for clip in self.clips:
            clip.check()

    def split(self, index: int, local_frame: int) -> Project:
        c = self.clips[index]
        if not 0 < local_frame < c.frames:
            raise EditorError("カットの途中に再生位置を移動してください。")
        mid = c.start + local_frame
        left = replace(c, end=mid, fade_in=min(c.fade_in, local_frame // 2), fade_out=0)
        overlay_in = min(2**31 - 1, c.overlay_in + local_frame) if c.overlay else 0
        layers = tuple(replace(layer, start=min(2**31 - 1, layer.start + local_frame))
                       for layer in c.layers)
        right = replace(c, start=mid, overlay_in=overlay_in, layers=layers, fade_in=0,
                        fade_out=min(c.fade_out, (c.frames - local_frame) // 2))
        return replace(self, clips=(*self.clips[:index], left, right, *self.clips[index + 1:]))

    def at(self, frame: int) -> tuple[int, int]:
        for i, c in enumerate(self.clips):
            if frame < c.frames:
                return i, max(0, frame)
            frame -= c.frames
        if not self.clips:
            raise EditorError("動画または画像を追加してください。")
        return len(self.clips) - 1, self.clips[-1].frames - 1


def same_file(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return a.resolve() == b.resolve()


def ensure_output(path: Path, project: Project) -> None:
    media = [c.path for c in project.clips]
    media.extend(c.overlay for c in project.clips if c.overlay)
    media.extend(layer.path for c in project.clips for layer in c.layers)
    if project.music:
        media.append(project.music)
    if any(same_file(path, p) for p in media):
        raise EditorError("素材とは別の保存先を選んでください。")


def save_project(path: Path, project: Project) -> None:
    project.check()
    ensure_output(path, project)

    def relative(p: Path) -> str:
        try:
            return Path(os.path.relpath(p.resolve(), path.parent.resolve())).as_posix()
        except ValueError:  # Different Windows drives.
            return str(p.resolve())

    data = {"format": "koma-desktop", "version": 3, "fps": FPS, "ratio": project.ratio,
            "music": relative(project.music) if project.music else None,
            "music_volume": project.music_volume, "clips": [
                {"file": relative(c.path), "still": c.still, "in": c.start, "out": c.end,
                 "volume": c.volume, "caption": c.caption,
                 "overlay": relative(c.overlay) if c.overlay else None,
                 "overlay_in": c.overlay_in, "layout": c.layout, "corner": c.corner,
                 "fit": c.fit, "fade_in": c.fade_in, "fade_out": c.fade_out,
                 "caption_size": c.caption_size, "caption_color": c.caption_color,
                 "layers": [{"file": relative(layer.path), "start": layer.start, "x": layer.x,
                             "y": layer.y, "width": layer.width, "height": layer.height,
                             "fit": layer.fit, "opacity": layer.opacity, "enabled": layer.enabled,
                             "matte": layer.matte} for layer in c.layers]}
                for c in project.clips]}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load_project(path: Path) -> Project:
    def media(name: str) -> Path:
        if not isinstance(name, str) or not name or "\0" in name:
            raise ValueError("invalid media path")
        return (path.parent / name).resolve()

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if (data["format"] != "koma-desktop" or data["version"] not in (1, 2, 3)
                or data["fps"] != FPS):
            raise EditorError("対応していないプロジェクト形式です。")

        def read_layers(rows) -> tuple[Overlay, ...]:
            if not isinstance(rows, list) or len(rows) > MAX_LAYERS:
                raise EditorError(f"レイヤーは1カットにつき最大{MAX_LAYERS}枚です。")
            return tuple(Overlay(media(r["file"]), start=r["start"], x=r["x"], y=r["y"],
                                 width=r["width"], height=r["height"], fit=r["fit"],
                                 opacity=r["opacity"], enabled=r["enabled"],
                                 matte=r.get("matte", False)) for r in rows)

        clips = tuple(Clip(media(c["file"]), c["still"], c["in"], c["out"], c["volume"],
                           c["caption"], overlay=media(c["overlay"]) if c.get("overlay") is not None else None,
                           overlay_in=c.get("overlay_in", 0), layout=c.get("layout", "single"),
                           corner=c.get("corner", "br"), fit=c.get("fit", "contain"),
                           fade_in=c.get("fade_in", 0), fade_out=c.get("fade_out", 0),
                           caption_size=c.get("caption_size", "normal"),
                           caption_color=c.get("caption_color", "#ffffff"),
                           layers=read_layers(c.get("layers", []))) for c in data["clips"])
        project = Project(clips, data["ratio"], media(data["music"]) if data["music"] is not None
                          else None, data["music_volume"])
        project.check()
        return project
    except (KeyError, TypeError, ValueError, RuntimeError) as e:
        raise EditorError("プロジェクトを読み取れません。") from e


def binary(name: str) -> str:
    found = None
    if sys.platform == "darwin":
        # Prefer the full Homebrew formula when basic and full coexist.
        for prefix in ("/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin"):
            found = shutil.which(name, path=prefix)
            if found:
                break
    found = found or shutil.which(name)
    if not found and sys.platform == "darwin":
        found = shutil.which(name, path="/opt/homebrew/bin:/usr/local/bin")
    if not found:
        raise EditorError(f"{name} が見つかりません。FFmpeg を導入してから起動してください。")
    return found


def quiet_flags() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


@dataclass(frozen=True)
class MediaInfo:
    frames: int
    video: int | None
    audio: int | None


def probe(path: Path) -> MediaInfo:
    try:
        stat = path.stat()
    except FileNotFoundError:
        raise EditorError(f"素材が見つかりません：{path}") from None
    if not S_ISREG(stat.st_mode):
        raise EditorError(f"素材ファイルを選んでください：{path}")
    return _probe_file(path.resolve(), stat.st_size, stat.st_mtime_ns)


@lru_cache(maxsize=256)
def _probe_file(path: Path, size: int, mtime_ns: int) -> MediaInfo:
    # Scrubbing a stack should not launch another ffprobe per layer at every frame.
    # The stat values in the cache key invalidate metadata when media is replaced.
    single_image = ["-f", "image2", "-pattern_type", "none"] if path.suffix.lower() in STILLS else []
    result = subprocess.run(
        [binary("ffprobe"), "-v", "error", "-protocol_whitelist", "file", "-show_streams",
         "-show_format", "-of", "json", *single_image, str(path)],
        capture_output=True, timeout=30, **quiet_flags())
    if result.returncode:
        raise EditorError(f"素材を読み込めません：{path.name}")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    for raw in [(video or {}).get("duration"), data.get("format", {}).get("duration")]:
        try:
            length = float(raw)
            if math.isfinite(length) and length > 0:
                frames = max(1, math.ceil(length * FPS - 1e-6))
                break
        except (TypeError, ValueError):
            pass
    else:
        frames = 0
    return MediaInfo(frames, video["index"] if video else None, audio["index"] if audio else None)


def new_clip(path: Path, info: MediaInfo) -> Clip:
    still = path.suffix.lower() in STILLS
    if info.video is None or (not still and not info.frames):
        raise EditorError(f"映像または長さを取得できません：{path.name}")
    return Clip(path.resolve(), still, 0, 3 * FPS if still else info.frames)


def dimensions(ratio: str, short_edge: int) -> tuple[int, int]:
    x, y = RATIOS[ratio]
    return tuple(round(short_edge * n / min(x, y) / 2) * 2 for n in (x, y))


def seconds(frames: int) -> str:
    return f"{frames / FPS:.9f}"


def source_args(path: Path, still: bool, start: int) -> list[str]:
    args = ["-protocol_whitelist", "file", "-threads", "2"]
    if still:
        args += ["-loop", "1", "-framerate", str(FPS), "-f", "image2", "-pattern_type", "none"]
    elif start:
        # Keep decoder preroll. On a low or variable frame-rate source the visible
        # picture at this timestamp can be the keyframe *before* the seek point.
        args += ["-noaccurate_seek", "-ss", seconds(start)]
    return args + ["-i", str(path.resolve())]


def caption_font(folder: Path) -> str:
    """Use a local Japanese font if installed; keep its path out of filter syntax."""
    staged = folder / "caption-font"
    if staged.exists():
        return "fontfile=caption-font:"
    if os.name == "nt":
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        candidates = [fonts / name for name in ("meiryo.ttc", "YuGothM.ttc", "msgothic.ttc")]
    elif sys.platform == "darwin":
        fonts = Path("/System/Library/Fonts")
        candidates = [fonts / "ヒラギノ角ゴシック W3.ttc", fonts / "ヒラギノ角ゴシック W4.ttc",
                      fonts / "Supplemental" / "Arial Unicode.ttf"]
    else:
        candidates = [Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")]
        if not candidates[0].is_file() and shutil.which("fc-match"):
            found = subprocess.run(["fc-match", "-f", "%{file}", "sans-serif:lang=ja"],
                                   capture_output=True, timeout=5, **quiet_flags())
            if found.returncode == 0:
                candidates.append(Path(os.fsdecode(found.stdout)))
    for src in candidates:
        if src.is_file():
            try:
                os.link(src, staged)
            except OSError:
                shutil.copyfile(src, staged)
            return "fontfile=caption-font:"
    return ""


def pane_filter(w: int, h: int, fit: str, matte: bool = True) -> str:
    # Normalize layers to square pixels and to the same 30 fps clock. Extending
    # before resampling also holds the last decoded picture when seeking near EOF.
    clock = f"tpad=stop_mode=clone:stop=-1,fps={FPS}:start_time=0"
    conversion = (":alphablend=uniform_color,format=yuv420p" if matte
                  else ",format=yuva420p")
    if fit == "cover":
        # Crop before upscaling: an ultrawide input should never require an
        # intermediate frame wider than the final pane. SAR matters for DVD media.
        crop = (f"crop=w='min(iw,max(1,round(ih*{w}/{h}/sar)))':"
                f"h='min(ih,max(1,round(iw*sar*{h}/{w})))':exact=1")
        return f"{clock},{crop},scale={w}:{h}{conversion},setsar=1"
    scale = (f"scale=w='max(2,trunc(min({w},{h}*dar)/2)*2)':"
             f"h='max(2,trunc(min({h},{w}/dar)/2)*2)'")
    background = "black" if matte else "black@0"
    return f"{clock},{scale}{conversion},setsar=1,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:{background}"


def caption_filter(clip: Clip, w: int, h: int, folder: Path) -> str:
    # The text file is literal user text, including quotes, percent signs and newlines.
    scale = {"small": .045, "normal": .063, "large": .085}[clip.caption_size]
    size = max(8, round(min(w, h) * scale))
    cells = max(8, int(w * .85 / (size * .6)))
    lines = []
    for paragraph in clip.caption.splitlines():
        line, width = "", 0
        for char in paragraph:
            units = 2 if unicodedata.east_asian_width(char) in "FWA" else 1
            if width + units > cells:
                lines.append(line)
                line, width = "", 0
            line += char
            width += units
        lines.append(line)
    (folder / "caption.txt").write_text("\n".join(lines), encoding="utf-8")
    return (f"drawtext={caption_font(folder)}textfile=caption.txt:expansion=none:fontsize={size}:"
            f"fontcolor=0x{clip.caption_color[1:]}:box=1:boxcolor=black@0.7:boxborderw={max(3,size//5)}:"
            "x=(w-tw)/2:y=h-th-h*0.07:fix_bounds=1")


def layer_axis(position: float, fraction: float, extent: int) -> tuple[int, int]:
    # Use even pixels throughout 4:2:0 composition. Measure from the nearer
    # edge so mirroring an inset keeps its size and its margin identical.
    left = min(extent - 2, 2 * round(position * extent / 2))
    if position + fraction >= 1 - 1e-9:
        return left, extent - left
    size = max(2, 2 * round(fraction * extent / 2))
    if position > .5:
        left = extent - size - 2 * round((1 - position - fraction) * extent / 2)
    return max(0, min(left, extent - size)), size


def scene(c: Clip, sources: dict[Path, MediaInfo], ratio: str, w: int, h: int,
          frame: int, folder: Path) -> tuple[list[str], str]:
    """Build inputs and one video filter graph for a preview, a still or a cut."""
    primary = sources[c.path]
    if primary.video is None:
        raise EditorError(f"映像を読み込めません：{c.path.name}")
    args = source_args(c.path, c.still, c.start + frame)
    main_w, main_h = w, h
    if c.layers or c.active_overlay:
        if c.layout == "splitH":
            main_w = 2 * round(w / 4)
        elif c.layout == "splitV":
            main_h = 2 * round(h / 4)
    graph = f"[0:{primary.video}]" + pane_filter(main_w, main_h, c.fit)
    if (main_w, main_h) != (w, h):
        graph += f",pad={w}:{h}:0:0:black"

    for index, layer in enumerate(c.visible_layers(ratio), 1):
        path = layer.path
        secondary = sources[path]
        still = path.suffix.lower() in STILLS
        if secondary.video is None or (not still and not secondary.frames):
            raise EditorError(f"追加映像を読み込めません：{path.name}")
        overlay_frame = layer.start + frame
        start = min(overlay_frame, max(0, secondary.frames - 1))
        args += source_args(path, still, start)
        x, layer_w = layer_axis(layer.x, layer.width, w)
        y, layer_h = layer_axis(layer.y, layer.height, h)
        sub = pane_filter(layer_w, layer_h, layer.fit, layer.matte)
        if not still and overlay_frame >= secondary.frames:
            # The last video sample can fall between two 30 fps ticks. Seek inside
            # the file, then take the next (padded) tick to hold the true last frame.
            sub += ",trim=start_frame=1,setpts=PTS-STARTPTS"
        if layer.opacity < 100:
            sub += f",format=yuva420p,lut=a=val*{layer.opacity}/100"
        graph += (f"[base{index}];[{index}:{secondary.video}]{sub}[layer{index}];"
                  f"[base{index}][layer{index}]overlay=x={x}:y={y}:alpha=straight")

    fade_in, fade_out = c.fades
    if fade_in or fade_out:
        # The preview graph starts decoding at the playhead. Shift its time into the
        # clip while evaluating fades so a snapshot is the same as the export frame.
        graph += f",settb=1/{FPS},setpts=PTS+{frame}"
        if fade_in:
            graph += f",fade=in:st=0:d={seconds(fade_in)}"
        if fade_out:
            graph += f",fade=out:st={seconds(c.frames-fade_out)}:d={seconds(fade_out)}"
        graph += ",setpts=PTS-STARTPTS"
    if c.caption.strip():
        graph += "," + caption_filter(c, w, h, folder)
    return args, graph + "[picture]"


def still_frame(c: Clip, info: MediaInfo, ratio: str, frame: int, *, edge: int = 280) -> bytes:
    c.check()
    if (not 0 <= frame < c.frames or ratio not in RATIOS
            or type(edge) is not int or not 32 <= edge <= 1080 or edge % 2):
        raise EditorError("プレビューの位置または解像度が範囲外です。")
    w, h = dimensions(ratio, edge)
    sources = {layer.path: probe(layer.path) for layer in c.visible_layers(ratio)}
    sources[c.path] = info
    with tempfile.TemporaryDirectory(prefix="koma-frame-") as tmp:
        args, vf = scene(c, sources, ratio, w, h, frame, Path(tmp))
        result = subprocess.run(
            [binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", *args,
             "-filter_complex_threads", "2", "-filter_complex", vf, "-map", "[picture]", "-an",
             "-frames:v", "1", "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"],
            cwd=tmp, capture_output=True, timeout=20, **quiet_flags())
        if result.returncode or not result.stdout:
            raise EditorError("プレビュー画像を取得できません。" +
                              result.stderr.decode("utf-8", "replace")[-500:])
        return result.stdout


def save_frame(project: Project, frame: int, path: Path, edge: int = 720) -> None:
    project.check()
    ensure_output(path, project)
    if edge not in (280, 360, 480, 720, 1080):
        raise EditorError("対応していない解像度です。")
    if path.suffix.lower() != ".png":
        raise EditorError("画像の拡張子を .png にしてください。")
    if not 0 <= frame < project.frames:
        raise EditorError("画像として保存するフレームを選んでください。")
    index, local = project.at(frame)
    clip = project.clips[index]
    data = still_frame(clip, probe(clip.path), project.ratio, local, edge=edge)
    with tempfile.TemporaryDirectory(prefix=".koma-frame-", dir=path.parent) as tmp:
        staged = Path(tmp) / "frame.png"
        staged.write_bytes(data)
        os.replace(staged, path)


def run_encoder(args: list[str], folder: Path, stop: threading.Event,
                total_frames: int, progress: Callable[[float], None]) -> None:
    # Both pipes stay bounded while the worker remains responsive to cancellation.
    report = folder / "progress.txt"
    report.unlink(missing_ok=True)
    command = [binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
               "-progress", "progress.txt", "-nostats", *args]
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=log, **quiet_flags())
        try:
            while proc.poll() is None:
                if stop.wait(.15):
                    raise Cancelled("書き出しを中止しました。")
                if report.exists():
                    with report.open("rb") as f:
                        f.seek(max(0, report.stat().st_size - 2048))
                        records = f.read().decode("ascii", "ignore").splitlines()
                    for line in reversed(records):
                        if line.startswith("out_time_us=") and line[12:].isdigit():
                            progress(min(1.0, int(line[12:]) * FPS / (1e6 * total_frames)))
                            break
            if proc.returncode:
                log.seek(max(0, log.seek(0, 2) - 1800))
                raise EditorError(log.read().decode("utf-8", "replace").strip() or "FFmpeg が終了しました。")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def render(project: Project, path: Path, edge: int, stop: threading.Event,
           progress: Progress = lambda fraction, label: None) -> None:
    project.check()
    if not project.frames:
        raise EditorError("タイムラインが空です。")
    if edge not in {360, 480, 720, 1080}:
        raise EditorError("対応していない解像度です。")
    ensure_output(path, project)
    if path.suffix.lower() != ".mp4":
        raise EditorError("保存先の拡張子を .mp4 にしてください。")
    if stop.is_set():
        raise Cancelled("書き出しを中止しました。")
    sources = {}
    for c in project.clips:
        for source in (c.path, *(layer.path for layer in c.visible_layers(project.ratio))):
            if source not in sources:
                sources[source] = probe(source)
        info = sources[c.path]
        if info.video is None or c.still != (c.path.suffix.lower() in STILLS):
            raise EditorError(f"映像を読み込めません：{c.path.name}")
        if not c.still and c.end > info.frames:
            raise EditorError(f"カットが素材の長さを超えています：{c.path.name}")
    music = probe(project.music) if project.music else None
    if music and music.audio is None:
        raise EditorError("BGMの音声トラックを読み込めません。")
    w, h = dimensions(project.ratio, edge)
    with tempfile.TemporaryDirectory(prefix=".koma-render-", dir=path.parent) as tmp:
        folder = Path(tmp)
        segments = []
        offset = 0
        for i, c in enumerate(project.clips):
            label = f"{i + 1}/{len(project.clips)}  {c.path.name}"
            progress(.9 * offset / project.frames, label)
            info = sources[c.path]
            args, vf = scene(c, sources, project.ratio, w, h, 0, folder)
            if info.audio is None or c.still:
                audio = f"{1 + len(c.visible_layers(project.ratio))}:a:0"
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            else:
                audio = f"0:{info.audio}"
            name = f"clip-{i:06d}.mkv"
            af = f"aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo,volume={c.volume/100},apad"
            fade_in, fade_out = c.fades
            if fade_in:
                af += f",afade=in:st=0:d={seconds(fade_in)}"
            if fade_out:
                af += f",afade=out:st={seconds(c.frames-fade_out)}:d={seconds(fade_out)}"
            args += ["-filter_complex_threads", "2", "-filter_complex", vf,
                     "-map", "[picture]", "-map", audio, "-af", af,
                     "-t", seconds(c.frames), "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "20", "-bf", "0", "-threads", "2", "-c:a", "pcm_s16le", name]
            run_encoder(args, folder, stop, c.frames, lambda f: progress(
                .9 * (offset + f * c.frames) / project.frames, label))
            segments.extend([f"file '{name}'", f"duration {seconds(c.frames)}"])
            offset += c.frames
        (folder / "list.txt").write_text("\n".join(segments) + "\n", encoding="ascii")
        args = ["-f", "concat", "-safe", "1", "-i", "list.txt"]
        if music:
            args += ["-protocol_whitelist", "file", "-i", str(project.music.resolve()), "-filter_complex",
                     f"[1:{music.audio}]aresample=48000,aformat=channel_layouts=stereo,"
                     f"volume={project.music_volume/100}[bg];"
                     "[0:a:0][bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mix]",
                     "-map", "0:v:0", "-map", "[mix]"]
        else:
            args += ["-map", "0:v:0", "-map", "0:a:0"]
        args += ["-t", seconds(project.frames), "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
                 "-movflags", "+faststart", "output.mp4"]
        progress(.9, "映像と音声をまとめています")
        run_encoder(args, folder, stop, project.frames, lambda f: progress(.9 + .1 * f, "音声ミックス"))
        if stop.is_set():
            raise Cancelled("書き出しを中止しました。")
        os.replace(folder / "output.mp4", path)
        progress(1, "完了")
