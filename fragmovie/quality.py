"""Kaydı bozuk (görüntüsü donmuş) parçaları bulur.

CS2 dürbün açıkken bazen aynı kareyi göstermeyi sürdürüyor; ses ve killfeed
akmaya devam ettiği için süre kontrolü bunu yakalamaz. Oyuncu gerçekten hareketsiz
de olabilir, bu yüzden donuk bölüm demodaki bakış açısıyla karşılaştırılır.
"""

from __future__ import annotations

import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from typing import Any

from demoparser2 import DemoParser

from .takes import Take

MIN_FREEZE_SECONDS = 1.0
EDGE_SECONDS = 0.25  # video ile demo arasındaki birkaç tick'lik kayma payı
SAMPLE_TICKS = 8
MIN_TURN_DEGREES = 1.5
MIN_MOVE_UNITS = 25.0
CHECKED = "kontrol-edildi"


def frozen_ranges(ffmpeg: str, take: Take) -> list[tuple[float, float]]:
    """Görüntünün ortasının hiç değişmediği aralıklar (saniye); killfeed dışarıda kalır."""
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(take.video), "-an", "-vf",
         "fps=30,scale=320:180,crop=200:120:60:30,"
         f"freezedetect=n=0.0005:d={MIN_FREEZE_SECONDS}", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )  # fmt: skip
    marks = re.findall(r"freeze_(start|end): ([\d.]+)", result.stderr)
    ranges, start = [], None
    for kind, value in marks:
        if kind == "start":
            start = float(value)
        elif start is not None:
            ranges.append((start, float(value)))
            start = None
    if start is not None:
        ranges.append((start, take.seconds))
    return ranges


def _moved(rows: list[dict[str, Any]]) -> bool:
    turn = move = 0.0
    for a, b in zip(rows, rows[1:]):
        yaw = abs(b["yaw"] - a["yaw"]) % 360
        turn += min(yaw, 360 - yaw) + abs(b["pitch"] - a["pitch"])
        move += abs(b["X"] - a["X"]) + abs(b["Y"] - a["Y"])
    return turn > MIN_TURN_DEGREES or move > MIN_MOVE_UNITS


def frozen_takes(
    takes: list[Take],
    plan: dict[str, Any],
    ffmpeg: str,
    parser_factory: Callable[[str], Any] = DemoParser,
) -> list[Take]:
    """Demoda oyuncu hareket ederken görüntüsü duran parçalar."""
    todo = [t for t in takes if not (t.folder / CHECKED).exists()]
    with ThreadPoolExecutor(2) as pool:
        found = dict(zip(todo, pool.map(lambda t: frozen_ranges(ffmpeg, t), todo)))

    rate = plan["tickrate"]
    spans: list[tuple[Take, range]] = []
    for take, ranges in found.items():
        for start, end in ranges:
            first = take.start_tick + round((start + EDGE_SECONDS) * rate)
            last = take.start_tick + round((end - EDGE_SECONDS) * rate)
            spans.append((take, range(first, last, SAMPLE_TICKS)))

    bad: list[Take] = []
    if spans:
        ticks = sorted({tick for _, span in spans for tick in span})
        table = parser_factory(plan["demo_path"]).parse_ticks(["X", "Y", "yaw", "pitch"], ticks=ticks)
        by_player: dict[tuple[str, int], dict[str, Any]] = {
            (str(r["steamid"]), int(r["tick"])): r for r in table.to_dict("records")
        }
        for take, span in spans:
            rows = [r for t in span if (r := by_player.get((take.steam_id64, t))) and r["X"] == r["X"]]
            if take not in bad and _moved(rows):
                bad.append(take)
    for take in todo:
        if take not in bad:
            (take.folder / CHECKED).touch()
    return bad
