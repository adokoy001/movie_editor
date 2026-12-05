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

from editor import (FPS, Cancelled, Clip, EditorError, Overlay, Project, load_project, new_clip,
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
            legacy["version"] = 2
            legacy["clips"][0].update(overlay=secondary.name, overlay_in=12, layout="pip", corner="tl",
                                      fit="cover", fade_in=3, fade_out=5, caption_size="large",
                                      caption_color="#aabbcc")
            path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
            project = load_project(path)
            self.assertEqual(project.clips, (edited,))
            layer, = edited.expanded_layers(project.ratio)
            self.assertEqual((layer.path, layer.start, layer.fit), (secondary, 12, "cover"))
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

    def test_ten_layer_project_validation_split_and_relocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve() / "編集"
            folder.mkdir()
            base = folder / "撮影.mp4"
            base.touch()
            layers = tuple(Overlay(folder / f"副映像 {i}.mp4", start=i, x=.1, y=.2, width=.4,
                                   height=.6, opacity=10 * i, enabled=i != 9) for i in range(10))
            for layer in layers:
                layer.path.touch()
            clip = Clip(base, False, 2, 32, layers=layers)
            project = Project((clip,), "1:1")
            left, right = project.split(0, 7).clips
            self.assertEqual(left.layers, layers)
            self.assertEqual(right.layers, tuple(replace(layer, start=layer.start + 7) for layer in layers))
            path = folder / "layers.koma.json"
            save_project(path, project)
            self.assertEqual(load_project(path), project)
            encoded = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(encoded["version"], 3)
            self.assertEqual([item["file"] for item in encoded["clips"][0]["layers"]],
                             [layer.path.name for layer in layers])
            moved = folder.rename(folder.with_name("移動後"))
            path = moved / path.name
            restored = load_project(path)
            self.assertEqual(restored.clips[0].layers,
                             tuple(replace(layer, path=moved / layer.path.name) for layer in layers))
            # Even a muted/hidden source must not be overwritten by a project save.
            hidden = restored.clips[0].layers[-1].path
            with self.assertRaises(EditorError):
                save_project(hidden, restored)
            self.assertEqual(hidden.read_bytes(), b"")
            with self.assertRaises(EditorError):
                replace(clip, layers=layers + (layers[0],)).check()
            encoded["clips"][0]["layers"].append(encoded["clips"][0]["layers"][0])
            path.write_text(json.dumps(encoded), encoding="utf-8")
            with self.assertRaises(EditorError):
                load_project(path)
            for invalid in ({"width": 0}, {"x": .9}, {"opacity": 101}, {"start": -1}):
                with self.subTest(invalid=invalid), self.assertRaises(EditorError):
                    replace(clip, layers=(replace(layers[0], **invalid),)).check()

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

    def test_ten_video_layers_in_preview_and_mp4(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            source = folder / "primary.mp4"
            background = (16, 24, 32)
            self.ff("-f", "lavfi", "-i", "color=0x101820:s=96x96:r=30:d=1",
                    "-f", "lavfi", "-i", "sine=f=440:d=1", "-c:v", "libx264", "-c:a", "aac", source)
            colors = ("ff0000", "00ff00", "00aaff", "ff00ff", "c06020",
                      "30c090", "fff080", "5520ec", "f02040", "2060f0")
            rgb = [tuple(bytes.fromhex(color)) for color in colors]
            layers = []
            for i, color in enumerate(colors):
                path = folder / f"映像 {i:02}.mp4"
                size = "96x48" if i in (2, 3) else "96x96"
                pattern = f"color=0x{color}:s={size}:r=30:d=0.4"
                if i == 0:
                    pattern += ",drawbox=c=yellow:t=fill:enable='gte(n,5)'"
                if i in (2, 3):
                    # A white left-hand strip disappears under a square center crop.
                    pattern += ",drawbox=x=0:y=0:w=24:h=48:c=white:t=fill"
                audio = []
                if i in (0, 9):
                    tone = 960 if i == 0 else 1320
                    audio = ["-f", "lavfi", "-i", f"sine=f={tone}:d=0.4", "-c:a", "aac"]
                self.ff("-f", "lavfi", "-i", pattern, *audio, "-c:v", "libx264", path)
                if i < 8:
                    layers.append(Overlay(path, start=3 if i == 0 else 0,
                                          x=.015 + (i % 4) * .25, y=.025 + (i // 4) * .27,
                                          width=.22, height=.22, fit="cover" if i == 2 else "contain"))
                elif i == 8:
                    layers.append(Overlay(path, x=.05, y=.6, width=.45, height=.32, fit="cover"))
                else:
                    layers.append(Overlay(path, x=.28, y=.68, width=.55, height=.25, fit="cover", opacity=50))

            clip = Clip(source, False, 0, 24, layers=tuple(layers))
            project = Project((clip,), "1:1").split(0, 6)
            changed = (*layers[:6], replace(layers[6], opacity=0), replace(layers[7], enabled=False),
                       layers[9], layers[8])
            project = replace(project, clips=(*project.clips, replace(clip, end=6, layers=changed)))
            movie, png = folder / "ten.mp4", folder / "frame.png"
            render(project, movie, 480, threading.Event())
            frames = self.rgb_frames(movie)
            self.assertEqual(len(frames), 30 * 64 * 64 * 3)

            def mix(a, b):
                return tuple((left + right) // 2 for left, right in zip(a, b))

            for frame in (0, 6, 23, 25):
                save_frame(project, frame, png, edge=480)
                snapshot = self.rgb_frames(png)
                later = frame >= 24
                samples = [(.92, .95, background), (.13, .78, rgb[8]),
                           (.4, .78, rgb[8] if later else mix(rgb[8], rgb[9])),
                           (.7, .78, mix(background, rgb[9]))]
                for i, layer in enumerate(layers[:8]):
                    expected = rgb[i]
                    if i == 0 and 2 <= frame < 24:
                        expected = (255, 255, 0)
                    if later and i in (6, 7):
                        expected = background
                    samples.append((layer.x + .11, layer.y + .11, expected))
                # The same white strip is cropped in layer 2 and preserved in layer 3.
                samples.extend(((layers[2].x + .025, .13, rgb[2]), (layers[3].x + .025, .13, (255, 255, 255)),
                                (layers[3].x + .11, .05, background)))
                for x, y, color in samples:
                    with self.subTest(frame=frame, x=x, y=y):
                        self.assert_color(frames, frame, x, y, color)
                        self.assert_color(snapshot, 0, x, y, color)
            sound = self.audio_samples(movie)
            self.assertGreater(self.amplitude(sound, .1, 440), 500)
            for tone in (960, 1320):
                self.assertLess(self.amplitude(sound, .1, tone), 50)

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
