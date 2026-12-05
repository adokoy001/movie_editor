"""Run from the repository root: python -m unittest discover -s desktop -v"""
import json
import math
import shutil
import struct
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path

from editor import (FPS, Cancelled, Clip, EditorError, Project, load_project, new_clip,
                    probe, render, save_project, still_frame)


class ProjectChecks(unittest.TestCase):
    def test_split_save_relocate(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve() / "edit"
            folder.mkdir()
            source = folder / "撮影 001.mp4"
            source.touch()
            c = Clip(source, False, 9, 59, 72, "こんにちは")
            project = Project((c,), "9:16").split(0, 17)
            self.assertEqual(project.frames, 50)
            self.assertEqual(project.at(17), (1, 0))
            self.assertEqual(project.clips[1].start, 26)
            path = folder / "scene.koma.json"
            save_project(path, project)
            self.assertEqual(load_project(path), project)
            moved = folder.rename(folder.with_name("moved"))
            self.assertEqual(load_project(moved / path.name).clips[1].path, moved / source.name)
            self.assertEqual(json.loads((moved / path.name).read_text(encoding="utf-8"))["clips"][0]["file"], source.name)

    def test_invalid_clip_and_source_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "original.mp4"
            source.write_bytes(b"original")
            project = Project((Clip(source, False, 0, 30),))
            with self.assertRaises(EditorError):
                save_project(source, project)
            self.assertEqual(source.read_bytes(), b"original")
            with self.assertRaises(EditorError):
                project.split(0, 30)
            with self.assertRaises(EditorError):
                replace(project.clips[0], end=0).check()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe")
class ExportChecks(unittest.TestCase):
    @staticmethod
    def ff(*args):
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)],
                              capture_output=True, check=True).stdout

    def test_export_mixed_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            movie, picture = folder / "赤 (1).mp4", folder / "青%01.png"
            bgm, out = folder / "BGM.wav", folder / "混合.mp4"
            self.ff("-f", "lavfi", "-i", "color=red:s=160x90:r=30:d=1.4",
                    "-f", "lavfi", "-i", "sine=f=440:d=1.4", "-c:v", "libx264", "-c:a", "aac", movie)
            self.ff("-f", "lavfi", "-i", "color=blue:s=96x96", "-frames:v", "1", "-update", "1", picture)
            self.ff("-f", "lavfi", "-i", "sine=f=880:d=2.2", bgm)
            a = replace(new_clip(movie, probe(movie)), start=9, end=33, volume=75)
            b = replace(new_clip(picture, probe(picture)), end=18, caption="限界テスト 100% : 'clip'")
            project = Project((a, b), "9:16", bgm, 35)
            self.assertTrue(still_frame(b, probe(picture), "9:16", 0).startswith(b"\x89PNG"))
            render(project, out, 480, threading.Event())
            meta = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams",
                                                       "-of", "json", str(out)]))["streams"]
            video, audio = meta
            self.assertEqual((video["codec_name"], video["width"], video["height"], int(video["nb_frames"])),
                             ("h264", 480, 854, 42))
            self.assertEqual(audio["codec_name"], "aac")
            self.assertAlmostEqual(float(audio["duration"]), 42 / FPS, delta=.025)
            def pixel(frame):
                return self.ff("-i", out, "-vf", f"select=eq(n\\,{frame}),crop=2:2:240:426",
                               "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-")[:3]
            self.assertGreater(pixel(23)[0], 200)
            self.assertGreater(pixel(24)[2], 200)
            frame_data = self.ff("-ss", "0.95",
                                 "-i", out, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
            bottom = frame_data[(854*8//10)*480*3:]
            white = sum(r > 170 and g > 170 and b > 170 for r, g, b in zip(bottom[::3], bottom[1::3], bottom[2::3]))
            self.assertGreater(white, 15)
            raw = self.ff("-i", out, "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-")
            samples = struct.unpack(f"<{len(raw)//2}h", raw)
            def tone(t, hz):
                part = samples[round(t*48000):round(t*48000)+4800]
                k = math.tau * hz / 48000
                return abs(sum(v*complex(math.cos(k*i), math.sin(k*i)) for i,v in enumerate(part))) / len(part)
            self.assertGreater(tone(.25, 440), 400)
            self.assertGreater(tone(.25, 880), 150)
            self.assertGreater(tone(1, 880), 150)
            self.assertLess(tone(1, 440), 40)

    def test_cancel_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, out = folder / "still.png", folder / "output.mp4"
            self.ff("-f", "lavfi", "-i", "color=red:s=32x32", "-frames:v", "1", "-update", "1", source)
            out.write_bytes(b"previous export")
            stop = threading.Event()
            with self.assertRaises(Cancelled):
                render(Project((new_clip(source, probe(source)),)), out, 480, stop,
                       lambda *_: stop.set())
            self.assertEqual(out.read_bytes(), b"previous export")
            self.assertFalse(list(folder.glob(".koma-render-*")))


if __name__ == "__main__":
    unittest.main()
