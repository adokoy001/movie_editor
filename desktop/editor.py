"""KOMA Desktop project format and local media renderer. Time is measured in frames."""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import sys
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

FPS = 30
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
class Clip:
    path: Path
    still: bool
    start: int
    end: int
    volume: int = 100
    caption: str = ""

    @property
    def frames(self) -> int:
        return self.end - self.start

    def check(self) -> None:
        integer(self.start, 0, 2**31 - 2)
        integer(self.end, self.start + 1, 2**31 - 1)
        integer(self.volume, 0, 100)
        if type(self.still) is not bool or not isinstance(self.caption, str) or len(self.caption) > 160:
            raise EditorError("クリップ設定を読み取れません。")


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
        return replace(self, clips=(*self.clips[:index], replace(c, end=mid),
                                    replace(c, start=mid), *self.clips[index + 1:]))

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

    data = {"format": "koma-desktop", "version": 1, "fps": FPS, "ratio": project.ratio,
            "music": relative(project.music) if project.music else None,
            "music_volume": project.music_volume, "clips": [
                {"file": relative(c.path), "still": c.still, "in": c.start, "out": c.end,
                 "volume": c.volume, "caption": c.caption} for c in project.clips]}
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
        if (data["format"], data["version"], data["fps"]) != ("koma-desktop", 1, FPS):
            raise EditorError("対応していないプロジェクト形式です。")
        clips = tuple(Clip(media(c["file"]), c["still"], c["in"], c["out"], c["volume"],
                           c["caption"]) for c in data["clips"])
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
    if not path.is_file():
        raise EditorError(f"素材が見つかりません：{path}")
    result = subprocess.run(
        [binary("ffprobe"), "-v", "error", "-protocol_whitelist", "file", "-show_streams",
         "-show_format", "-of", "json", str(path.resolve())],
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


def source_args(c: Clip, start: int) -> list[str]:
    args = ["-protocol_whitelist", "file"]
    if c.still:
        args += ["-loop", "1", "-framerate", str(FPS), "-f", "image2", "-pattern_type", "none"]
    elif start:
        args += ["-ss", seconds(start)]
    return args + ["-i", str(c.path.resolve())]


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


def picture_filter(clip: Clip, w: int, h: int, folder: Path) -> str:
    # Preserve display aspect (including anamorphic sources) in a square-pixel output.
    parts = [f"scale=w='max(2,trunc(min({w},{h}*dar)/2)*2)':"
             f"h='max(2,trunc(min({h},{w}/dar)/2)*2)'",
             "setsar=1", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"]
    if clip.caption.strip():
        # A plain text file keeps punctuation, quotes and '%' out of filter syntax.
        # Wrap on an approximate display-cell width to keep longer Japanese lines visible.
        size = max(12, round(min(w, h) * .055))
        cells = max(8, int(w * 0.85 / (size * .6)))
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
        parts.append(f"drawtext={caption_font(folder)}textfile=caption.txt:expansion=none:fontsize={size}:"
                     f"fontcolor=white:box=1:boxcolor=black@0.7:boxborderw={max(3,size//5)}:"
                     "x=(w-tw)/2:y=h-th-h*0.07:fix_bounds=1")
    return ",".join(parts)


def still_frame(c: Clip, info: MediaInfo, ratio: str, frame: int) -> bytes:
    w, h = dimensions(ratio, 280)
    if frame < 0 or frame >= c.frames:
        raise EditorError("プレビュー位置が範囲外です。")
    with tempfile.TemporaryDirectory(prefix="koma-frame-") as tmp:
        vf = picture_filter(c, w, h, Path(tmp))
        result = subprocess.run(
            [binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
             *source_args(c, c.start + frame), "-map", f"0:{info.video}", "-vf", vf, "-an",
             "-frames:v", "1", "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"],
            cwd=tmp, capture_output=True, timeout=20, **quiet_flags())
        if result.returncode or not result.stdout:
            raise EditorError("プレビュー画像を取得できません。")
        return result.stdout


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
        if c.path not in sources:
            sources[c.path] = probe(c.path)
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
            args = source_args(c, c.start)
            if info.audio is None or c.still:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                audio = "1:a:0"
            else:
                audio = f"0:{info.audio}"
            name = f"clip-{i:06d}.mkv"
            vf = picture_filter(c, w, h, folder) + f",fps={FPS},tpad=stop_mode=clone:stop=-1,format=yuv420p"
            af = f"aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo,volume={c.volume/100},apad"
            args += ["-map", f"0:{info.video}", "-map", audio, "-vf", vf, "-af", af,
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
