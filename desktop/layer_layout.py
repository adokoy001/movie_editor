"""Place overlay thumbnails below the main subject of a shot."""
from dataclasses import replace
from math import ceil

from editor import Overlay, RATIOS


def arrange_lower_rows(layers: tuple[Overlay, ...], ratio: str) -> tuple[Overlay, ...]:
    """Arrange visible layers left to right, preserving stacking order and hidden layers."""
    active = [index for index, layer in enumerate(layers) if layer.enabled]
    if not active:
        return layers

    stage_w, stage_h = RATIOS[ratio]
    max_columns = {"9:16": 3, "1:1": 4, "16:9": 5}[ratio]
    rows = ceil(len(active) / max_columns)
    columns = ceil(len(active) / rows)
    margin, gap = 0.025, 0.012
    width = min(0.45, (1 - 2 * margin - (columns - 1) * gap) / columns)
    # Aim for landscape thumbnails, leaving the upper half clear for the main shot.
    height = min(0.23, width * stage_w / stage_h * 9 / 16,
                 (0.50 - margin - (rows - 1) * gap) / rows)
    result = list(layers)
    for offset, index in enumerate(active):
        row, col = divmod(offset, columns)
        row_size = min(columns, len(active) - row * columns)
        x = (1 - row_size * width - (row_size - 1) * gap) / 2 + col * (width + gap)
        y = 1 - margin - (rows - row) * height - (rows - row - 1) * gap
        result[index] = replace(layers[index], x=x, y=y, width=width, height=height)
    return tuple(result)
