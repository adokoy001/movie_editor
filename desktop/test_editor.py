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
                    probe, render, save_frame, save_project, still_frame)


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

    def test_legacy_and_composite_project_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve() / "元プロジェクト"
            folder.mkdir()
            source, secondary = folder / "赤.mp4", folder / "副映像 01.mp4"
            source.touch()
            secondary.touch()
            path = folder / "timeline.koma.json"
            legacy = {
                "format": "koma-desktop", "version": 1, "fps": FPS, "ratio": "16:9",
                "music": None, "music_volume": 35, "clips": [
                    {"file": source.name, "still": False, "in": 7, "out": 67,
                     "volume": 50, "caption": "字幕"}]}
            path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
            project = load_project(path)
            self.assertEqual(project.clips, (Clip(source, False, 7, 67, 50, "字幕"),))
            edited = replace(project.clips[0], overlay=secondary, overlay_in=12,
                             layout="pip", corner="tl", fit="cover", fade_in=3, fade_out=5,
                             caption_size="large", caption_color="#aabbcc")
            project = replace(project, clips=(edited,))
            save_project(path, project)
            self.assertEqual(load_project(path), project)
            moved = folder.rename(folder.with_name("移動先"))
            restored = load_project(moved / path.name)
            self.assertEqual(restored.clips[0], replace(edited, path=moved / source.name,
                                                       overlay=moved / secondary.name))
            pieces = restored.split(0, 21)
            self.assertEqual(pieces.clips[0].overlay_in, 12)
            self.assertEqual(pieces.clips[1].overlay_in, 33)
            self.assertEqual(pieces.clips[1].corner, "tl")
            self.assertEqual((pieces.clips[0].fades, pieces.clips[1].fades), ((3, 0), (0, 5)))
            self.assertEqual(pieces.frames, restored.frames)
            with self.assertRaises(EditorError):
                save_project(moved / secondary.name, restored)
            self.assertEqual((moved / secondary.name).read_bytes(), b"")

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
            preview = still_frame(b, probe(picture), "9:16", 0, edge=198)
            self.assertTrue(preview.startswith(b"\x89PNG"))
            # The responsive monitor requests even sizes between export presets.
            self.assertEqual(struct.unpack_from(">II", preview, 16), (198, 352))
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

    def rgb_frames(self, path, side=64):
        """Decode a small square proxy for pixel checks on our square test projects."""
        return self.ff("-i", path, "-vf", f"scale={side}:{side}", "-an", "-f", "rawvideo",
                       "-pix_fmt", "rgb24", "-")

    def assert_color(self, rgb, frame, x, y, color, side=64):
        offset = (frame * side * side + int(y * side) * side + int(x * side)) * 3
        actual = rgb[offset:offset + 3]
        self.assertEqual(len(actual), 3, f"missing frame {frame}")
        for value, expected in zip(actual, color):
            self.assertAlmostEqual(value, expected, delta=45,
                                   msg=f"frame {frame} at ({x}, {y}): {tuple(actual)}")

    def amplitude(self, samples, t, hz):
        # Fifty ms contains an integer number of periods of all our test tones.
        part = samples[round(t * 48000):round(t * 48000) + 2400]
        self.assertEqual(len(part), 2400)
        step = math.tau * hz / 48000
        return abs(sum(v * complex(math.cos(step * i), math.sin(step * i))
                       for i, v in enumerate(part))) / len(part)

    def audio_samples(self, path):
        data = self.ff("-i", path, "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-")
        return struct.unpack(f"<{len(data) // 2}h", data)

    def test_split_panes_offset_last_frame_and_silent_secondary(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            movie, secondary, out = folder / "primary.mp4", folder / "secondary.mp4", folder / "cuts.mp4"
            self.ff("-f", "lavfi", "-i", "color=red:s=120x120:r=30:d=1.5",
                    "-f", "lavfi", "-i", "sine=f=440:d=1.5", "-c:v", "libx264", "-c:a", "aac", movie)
            # Its final magenta sample falls between ticks of the 30 fps editing timeline.
            self.ff("-f", "lavfi", "-i",
                    "color=blue:s=120x120:r=120:d=0.5,drawbox=c=lime:t=fill:enable='gte(n,24)',"
                    "drawbox=c=magenta:t=fill:enable='eq(n,59)'",
                    "-f", "lavfi", "-i", "sine=f=1320:d=0.5", "-c:v", "libx264", "-c:a", "aac", secondary)
            clip = Clip(movie, False, 8, 38, overlay=secondary, overlay_in=3, layout="splitH")
            project = Project((clip,), "1:1").split(0, 6)
            # The third segment starts after the last frame of the second source.
            project = project.split(1, 15)
            render(project, out, 480, threading.Event())
            frames = self.rgb_frames(out)
            self.assertEqual(len(frames), 30 * 64 * 64 * 3)
            for frame, right in ((0, (0, 0, 255)), (4, (0, 255, 0)), (6, (0, 255, 0)),
                                 (20, (255, 0, 255)), (21, (255, 0, 255)), (29, (255, 0, 255))):
                with self.subTest(frame=frame):
                    self.assert_color(frames, frame, .25, .5, (255, 0, 0))
                    self.assert_color(frames, frame, .75, .5, right)
                    self.assert_color(frames, frame, .25, .08, (0, 0, 0))
            samples = self.audio_samples(out)
            self.assertGreater(self.amplitude(samples, .1, 440), 500)
            self.assertLess(self.amplitude(samples, .1, 1320), 50)
            # Seeking directly into that held portion must agree with sequential video export.
            snapshot = folder / "held.png"
            save_frame(project, 29, snapshot, edge=480)
            self.assert_color(self.rgb_frames(snapshot), 0, .75, .5, (255, 0, 255))
            vertical = Project((replace(clip, layout="splitV", fit="cover"),), "1:1")
            save_frame(vertical, 0, snapshot, edge=480)
            rgb = self.rgb_frames(snapshot)
            self.assert_color(rgb, 0, .06, .08, (255, 0, 0))
            self.assert_color(rgb, 0, .06, .92, (0, 0, 255))

    def test_picture_in_picture_corners_in_export_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            primary, inset = folder / "base.png", folder / "inset.png"
            for name, path in (("red", primary), ("blue", inset)):
                self.ff("-f", "lavfi", "-i", f"color={name}:s=120x120", "-frames:v", "1",
                        "-update", "1", path)
            corners = {"tl": (.18, .18), "tr": (.82, .18), "bl": (.18, .82), "br": (.82, .82)}
            clips = tuple(Clip(primary, True, 0, 4, overlay=inset, layout="pip", corner=corner)
                          for corner in corners)
            project = Project(clips, "1:1")
            movie = folder / "pip.mp4"
            render(project, movie, 480, threading.Event())
            frames = self.rgb_frames(movie)
            for index, name in enumerate(corners):
                frame = 4 * index + 2
                snapshot = folder / f"{name}.png"
                save_frame(project, frame, snapshot, edge=480)
                still = self.rgb_frames(snapshot)
                for corner, (x, y) in corners.items():
                    expected = (0, 0, 255) if name == corner else (255, 0, 0)
                    with self.subTest(active=name, sample=corner):
                        self.assert_color(frames, frame, x, y, expected)
                        self.assert_color(still, 0, x, y, expected)
                self.assert_color(still, 0, .5, .5, (255, 0, 0))

    def test_visual_and_source_audio_fades_leave_bgm_and_caption_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            source, music, out = folder / "source.mp4", folder / "bgm.wav", folder / "fade.mp4"
            self.ff("-f", "lavfi", "-i", "color=red:s=160x90:r=30:d=1",
                    "-f", "lavfi", "-i", "sine=f=440:d=1", "-c:v", "libx264", "-c:a", "aac", source)
            self.ff("-f", "lavfi", "-i", "sine=f=880:d=1.4", music)
            clip = Clip(source, False, 0, 30, caption="KOMA", fit="cover", fade_in=9, fade_out=9,
                        caption_color="#00ffff", caption_size="large")
            project = Project((clip,), "1:1", music, 70)
            render(project, out, 480, threading.Event())
            side = 160
            frames = self.rgb_frames(out, side)
            self.assert_color(frames, 0, .1, .1, (0, 0, 0), side)
            self.assert_color(frames, 15, .1, .1, (255, 0, 0), side)
            self.assert_color(frames, 29, .1, .1, (0, 0, 0), side)

            def cyan_pixels(raw):
                return sum(r < 100 and g > 145 and b > 145
                           for r, g, b in zip(raw[::3], raw[1::3], raw[2::3]))
            self.assertGreater(cyan_pixels(frames[:side * side * 3]), 10)
            counts = []
            for size in ("small", "large"):
                png = folder / (size + ".png")
                styled = Project((replace(clip, caption_size=size),), "1:1")
                save_frame(styled, 0, png, edge=480)
                counts.append(cyan_pixels(self.rgb_frames(png, side=160)))
            self.assertGreater(counts[1], counts[0] * 1.4)
            samples = self.audio_samples(out)
            base = self.amplitude(samples, .45, 440)
            bg = self.amplitude(samples, .45, 880)
            self.assertGreater(base, 600)
            self.assertGreater(bg, 350)
            for t in (.01, .94):
                self.assertLess(self.amplitude(samples, t, 440), .43 * base)
                self.assertAlmostEqual(self.amplitude(samples, t, 880), bg, delta=bg * .18)
            self.assertGreater(self.amplitude(samples, .15, 440), base * .38)
            self.assertLess(self.amplitude(samples, .15, 440), base * .82)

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
