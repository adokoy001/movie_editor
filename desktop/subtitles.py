"""Export timeline captions as UTF-8 SubRip subtitles."""
import os
import tempfile
from pathlib import Path

from editor import FPS, EditorError, Project, ensure_output


def timestamp(frame: int) -> str:
    ms = (frame * 1000 + FPS // 2) // FPS
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    seconds, ms = divmod(ms, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"


def timeline_subtitles(project: Project) -> str:
    cues: list[tuple[int, int, str]] = []
    position = 0
    for clip in project.clips:
        start, position = position, position + clip.frames
        text = "\n".join(line.strip() for line in clip.caption.splitlines() if line.strip())
        if not text:
            continue
        if cues and cues[-1][1] == start and cues[-1][2] == text:
            cues[-1] = (cues[-1][0], position, text)
        else:
            cues.append((start, position, text))
    return "".join(
        f"{i}\n{timestamp(start)} --> {timestamp(end)}\n{text}\n\n"
        for i, (start, end, text) in enumerate(cues, 1)
    )


def export_srt(project: Project, path: Path) -> None:
    project.check()
    ensure_output(path, project)
    if path.suffix.lower() != ".srt":
        raise EditorError("字幕の保存先は .srt を選んでください。")
    text = timeline_subtitles(project)
    if not text:
        raise EditorError("テロップを入力したクリップがありません。")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8",
                                         newline="\n", delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(text)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
