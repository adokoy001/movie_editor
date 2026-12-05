"""Exercise the actual Tk widgets when a desktop display is available."""
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from editor import Clip, EditorError, MediaInfo, Project, load_project
from koma import CAPTION_SIZES, CORNERS, FITS, LAYOUTS, Studio


class DesktopWindowCheck(unittest.TestCase):
    def setUp(self):
        try:
            self.window = tk.Tk()
        except tk.TclError as e:
            if os.environ.get("KOMA_REQUIRE_GUI"):
                raise
            self.skipTest(str(e))
        # Exercise the actual widgets without decoding placeholder media.
        frame_patch = patch.object(Studio, "queue_frame")
        frame_patch.start()
        self.addCleanup(frame_patch.stop)
        self.studio = Studio(self.window)
        self.addCleanup(self.studio.dispose)

    def test_composition_controls_duplicate_remove_undo_and_relink(self):
        studio = self.studio
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            source, secondary = folder / "base.png", folder / "second.mp4"
            source.touch()
            secondary.touch()
            studio.reset(Project((Clip(source, True, 0, 60),)), None)
            with patch("koma.filedialog.askopenfilename", return_value=str(secondary)), \
                    patch.object(studio, "inspect", return_value=MediaInfo(90, 0, 1)):
                studio.add_overlay()
            self.assertEqual(studio.project.clips[0].layout, "splitH")
            self.assertEqual(len(studio.project.clips), 1)
            for key, value in (("layout", LAYOUTS["pip"]), ("corner", CORNERS["tr"]),
                               ("fit", FITS["cover"]), ("overlay_in", "0.5"), ("fade_in", "0.1"),
                               ("fade_out", "0.2"), ("caption", "見本"), ("caption_size", CAPTION_SIZES["large"]),
                               ("caption_color", "#aabbcc")):
                studio.values[key].set(value)
            studio.commit_fields()
            edited = studio.project.clips[0]
            self.assertEqual((edited.overlay, edited.overlay_in, edited.layout, edited.corner, edited.fit),
                             (secondary, 15, "pip", "tr", "cover"))
            self.assertEqual((edited.fade_in, edited.fade_out, edited.caption_size, edited.caption_color),
                             (3, 6, "large", "#aabbcc"))
            studio.duplicate()
            self.window.update()
            self.assertEqual(studio.project.clips, (edited, edited))
            self.assertEqual(studio.index, 1)
            studio.remove_overlay()
            self.assertIsNone(studio.project.clips[1].overlay)
            self.assertEqual(studio.project.clips[1].layout, "single")
            self.assertEqual(studio.project.clips[0], edited)
            studio.undo(False)
            self.assertEqual(studio.project.clips[1], edited)
            project_file = folder / "work.koma.json"
            with patch("koma.filedialog.asksaveasfilename", return_value=str(project_file)):
                studio.save()
            moved = secondary.rename(folder / "moved.mp4")
            with patch("koma.filedialog.askopenfilename", side_effect=[str(project_file), str(moved)]), \
                    patch.object(studio, "inspect", return_value=MediaInfo(90, 0, 1)):
                studio.open()
            self.assertEqual([c.overlay for c in studio.project.clips], [moved, moved])
            self.assertEqual(studio.project.clips[0].corner, "tr")

    def test_layer_manager_edits_undo_and_relinks_shared_sources(self):
        studio = self.studio
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(studio, "inspect", return_value=MediaInfo(90, 0, 1)):
            folder = Path(tmp).resolve()
            source = folder / "base.png"
            source.touch()
            paths = [folder / f"素材 {i}.mp4" for i in range(10)]
            for path in paths:
                path.touch()
            initial = Project((Clip(source, True, 0, 60),))
            studio.reset(initial, None)
            dialog = studio.manage_layers()
            with patch("koma.filedialog.askopenfilenames", return_value=tuple(map(str, paths + [paths[0]]))), \
                    self.assertRaises(EditorError):
                dialog.add()
            self.assertFalse(dialog.layers)
            with patch("koma.filedialog.askopenfilenames", return_value=tuple(map(str, paths))):
                dialog.add_button.invoke()
            self.assertEqual([layer.path for layer in dialog.layers], paths)
            self.assertTrue(dialog.add_button.instate(["disabled"]))
            dialog.arrange_button.invoke()
            self.assertTrue(all(layer.y >= .5 for layer in dialog.layers))
            # The list displays the frontmost layer first; select from the actual listbox.
            self.window.update()
            dialog.listbox.selection_clear(0, "end")
            dialog.listbox.selection_set(7)
            dialog.listbox.event_generate("<<ListboxSelect>>")
            self.window.update()
            self.assertEqual(dialog.index, 2)
            for key, value in (("x", "10"), ("y", "11"), ("width", "32"), ("height", "33"),
                               ("start", "0.2"), ("opacity", "65"), ("fit", FITS["cover"])):
                dialog.values[key].set(value)
            dialog.enabled.set(False)
            dialog.preview()
            self.assertEqual(studio.project, initial)
            dialog.front_button.invoke()
            dialog.apply()
            layers = studio.project.clips[0].layers
            expected_order = [*paths[:2], paths[3], paths[2], *paths[4:]]
            self.assertEqual([layer.path for layer in layers], expected_order)
            edited = layers[3]
            self.assertEqual((edited.x, edited.y, edited.width, edited.height), (.1, .11, .32, .33))
            self.assertEqual((edited.start, edited.fit, edited.opacity, edited.enabled), (6, "cover", 65, False))
            studio.undo(False)
            self.assertEqual(studio.project, initial)
            studio.undo(True)
            self.assertEqual(studio.project.clips[0].layers, layers)
            for cancel in (True, False):
                dialog = studio.manage_layers()
                dialog.select(3)
                if cancel:
                    with patch("koma.filedialog.askopenfilename", return_value=str(paths[9])):
                        dialog.swap_button.invoke()
                    self.assertEqual(dialog.layers[3].path, paths[9])
                    self.assertEqual(dialog.layers[3].opacity, edited.opacity)
                dialog.remove_button.invoke()
                self.assertEqual(len(dialog.layers), 9)
                if cancel:
                    dialog.cancel()
                else:
                    dialog.apply()
                    self.assertEqual(len(studio.project.clips[0].layers), 9)
                    studio.undo(False)
                self.assertEqual(studio.project.clips[0].layers, layers)

            # The same hidden and visible files must relink on both duplicated cuts.
            studio.duplicate()
            project_file = folder / "test.koma.json"
            with patch("koma.filedialog.asksaveasfilename", return_value=str(project_file)):
                self.assertTrue(studio.save())
            replacements = {p: p.rename(folder / ("moved-" + p.name)) for p in (paths[2], paths[9])}

            def locate(*args, **options):
                if options["title"] == "プロジェクトを開く":
                    return str(project_file)
                return next(str(target) for old, target in replacements.items() if old.name in options["title"])

            with patch("koma.filedialog.askopenfilename", side_effect=locate) as chooser:
                studio.open()
            self.assertEqual(chooser.call_count, 3)
            self.assertEqual(len(studio.project.clips), 2)
            for clip in studio.project.clips:
                self.assertEqual([layer.path for layer in clip.layers],
                                 [replacements.get(path, path) for path in expected_order])
                self.assertFalse(clip.layers[3].enabled)

    def test_timeline_shortcuts_and_project_save(self):
        studio, window = self.studio, self.window
        with tempfile.TemporaryDirectory() as tmp:
            source = (Path(tmp) / "image.png").resolve()
            studio.reset(Project((Clip(source, True, 0, 30),)), None)
            studio.seek(11)
            studio.split()
            window.update()
            self.assertEqual(len(studio.track.get_children()), 2)
            self.assertEqual(studio.project.clips[1].start, 11)
            studio.values["caption"].set("テロップ")
            studio.commit_fields()
            studio.move(-1)
            window.update()
            self.assertEqual(studio.project.clips[0].caption, "テロップ")
            studio.undo(False)
            self.assertEqual(studio.project.clips[1].caption, "テロップ")
            out = Path(tmp) / "sample.koma.json"
            with patch("koma.filedialog.asksaveasfilename", return_value=str(out)):
                self.assertTrue(studio.save())
            self.assertEqual(studio.project, load_project(out))
            self.assertEqual(studio.project, studio.saved)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe")
    def test_snapshot_and_subtitles_from_window(self):
        studio = self.studio
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            clips = []
            for color in ("red", "blue"):
                path = folder / (color + ".png")
                image = tk.PhotoImage(master=self.window, width=16, height=16)
                image.put(color, to=(0, 0, 16, 16))
                image.write(str(path), format="png")
                clips.append(Clip(path, True, 0, 30))
            studio.reset(Project(tuple(clips), "1:1"), None)
            studio.seek(41)
            studio.values["caption"].set("二番目")
            srt, png = folder / "export.srt", folder / "playhead.png"
            with patch("koma.filedialog.asksaveasfilename", side_effect=[str(srt), str(png)]):
                studio.save_subtitles()
                self.assertIn("00:00:01,000 --> 00:00:02,000\n二番目", srt.read_text(encoding="utf-8"))
                studio.quality.set("480")
                studio.snapshot()
            self.addCleanup(studio.worker.join, 25)
            status, *details = studio.events.get(timeout=25)
            self.assertEqual(status, "done", details)
            frame = tk.PhotoImage(master=self.window, file=str(png))
            self.assertEqual((frame.width(), frame.height()), (480, 480))
            red, green, blue = frame.get(100, 100)
            self.assertLess(max(red, green), 20)
            self.assertGreater(blue, 235)


if __name__ == "__main__":
    unittest.main()
