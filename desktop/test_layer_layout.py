import unittest
from dataclasses import replace
from itertools import combinations
from pathlib import Path

from editor import Overlay, RATIOS
from layer_layout import arrange_lower_rows


class LowerRowChecks(unittest.TestCase):
    def test_all_counts_and_canvas_shapes(self):
        for ratio in RATIOS:
            for n in range(1, 11):
                with self.subTest(ratio=ratio, count=n):
                    layers = tuple(Overlay(Path(f"angle-{i}.mp4"), start=i, opacity=80) for i in range(n))
                    placed = arrange_lower_rows(layers, ratio)
                    self.assertEqual([layer.path for layer in placed], [layer.path for layer in layers])
                    for old, layer in zip(layers, placed):
                        layer.check()
                        self.assertGreaterEqual(layer.y, .5 - 1e-9)
                        self.assertEqual(replace(layer, x=old.x, y=old.y, width=old.width, height=old.height), old)
                    for a, b in combinations(placed, 2):
                        self.assertTrue(a.x + a.width <= b.x or b.x + b.width <= a.x
                                        or a.y + a.height <= b.y or b.y + b.height <= a.y)

    def test_hidden_layers_keep_their_positions_and_do_not_reserve_space(self):
        a = Overlay(Path("one.png"))
        hidden = replace(a, path=Path("hidden.png"), x=.17, y=.21, enabled=False)
        b = replace(a, path=Path("two.png"))
        self.assertEqual(arrange_lower_rows((hidden,), "9:16"), (hidden,))
        first, second = arrange_lower_rows((a, b), "9:16")
        self.assertEqual(arrange_lower_rows((a, hidden, b), "9:16"), (first, hidden, second))
