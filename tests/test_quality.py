from pathlib import Path

import pandas as pd
import pytest

from fragmovie import quality
from fragmovie.takes import Take


@pytest.mark.parametrize("turn, bad", [(1.0, True), (0.0, False)])
def test_frozen_only_when_the_player_really_moved(tmp_path, monkeypatch, turn, bad):
    take = Take(1, "player_pov", 0, 448, 7.0, "7", "a", 1, None, tmp_path)
    calls = []
    monkeypatch.setattr(quality, "frozen_ranges", lambda *_: calls.append(1) or [(1.0, 5.0)])

    class Parser:
        def __init__(self, _): ...
        def parse_ticks(self, _, ticks):
            return pd.DataFrame([{"steamid": 7, "tick": t, "X": 0.0, "Y": 0.0, "yaw": t * turn, "pitch": 0.0} for t in ticks])

    plan = {"tickrate": 64, "demo_path": "x"}
    assert quality.frozen_takes([take], plan, "ffmpeg", Parser) == ([take] if bad else [])
    quality.frozen_takes([take], plan, "ffmpeg", Parser)
    assert len(calls) == (2 if bad else 1)  # sağlam parça bir kez denetlenir
