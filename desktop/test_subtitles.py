import tempfile
import unittest
from pathlib import Path

from editor import Clip, EditorError, Project
from subtitles import export_srt, timeline_subtitles, timestamp


class SubtitleChecks(unittest.TestCase):
    def test_edit_order_trim_gaps_and_contiguous_captions(self):
        # The material's in-points differ from its position on the edited timeline.
        def clip(frames, text):
            return Clip(Path("source.mp4"), False, 100, 100 + frames, caption=text)

        project = Project((clip(4, ""), clip(9, "日曜日"), clip(18, "日曜日"),
                           clip(1, ""), clip(1, "日曜日"), clip(3, "朝\n\n海")))
        self.assertEqual(timeline_subtitles(project), (
            "1\n00:00:00,133 --> 00:00:01,033\n日曜日\n\n"
            "2\n00:00:01,067 --> 00:00:01,100\n日曜日\n\n"
            "3\n00:00:01,100 --> 00:00:01,200\n朝\n海\n\n"
        ))
        self.assertEqual(timestamp(108000 + 2), "01:00:00,067")

    def test_save_utf8_and_preserve_existing_on_empty_export(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "編集中.srt"
            source = Path(folder) / "元.mp4"
            project = Project((Clip(source, False, 0, 30, caption="雪"),))
            export_srt(project, output)
            saved = output.read_bytes()
            self.assertIn("雪".encode(), saved)
            with self.assertRaises(EditorError):
                export_srt(Project(), output)
            self.assertEqual(output.read_bytes(), saved)
