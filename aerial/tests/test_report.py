import numpy as np
from PIL import Image

from aerial import common, report


def test_received_survives_a_wifi_drop():
    counts = iter([{'Wi-Fi': 1000}, {'Wi-Fi': 1500}, {}, {'Wi-Fi': 40}, {'Wi-Fi': 100, 'Ethernet': 7}])
    got = common.Received(lambda: next(counts))
    assert [got() for _ in range(4)] == [500, 500, 540, 607]


def test_no_dark_line_where_the_tiles_end():
    tile = Image.new('RGB', (256, 256), (90, 100, 80))
    for scale in (1, 2, 4):
        left, top = 256 * scale * 10, 256 * scale * 20
        # only the tiles from row 20 down exist, and the picture starts 100 pixels above them
        px, ok = report.patch(lambda z, x, y: tile if y >= 20 else None, 17, left + 30, top - 100, 400, scale)
        assert px.shape == (400, 400, 3) and not ok[:100].any() and ok[100:].all()
        assert abs(px[ok].astype(int) - (90, 100, 80)).max() <= 1
