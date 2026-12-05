"""Exercise the actual Tk widgets when a desktop display is available."""
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from editor import Clip, Project, load_project
from koma import Studio


class DesktopWindowCheck(unittest.TestCase):
    def test_timeline_shortcuts_and_project_save(self):
        try:
            window = tk.Tk()
        except tk.TclError as e:
            if os.environ.get("KOMA_REQUIRE_GUI"):
                raise
            self.skipTest(str(e))
        with patch.object(Studio, "queue_frame"):
            studio = Studio(window)
            try:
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
            finally:
                studio.dispose()


if __name__ == "__main__":
    unittest.main()
