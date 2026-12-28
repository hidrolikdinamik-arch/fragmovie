"""Web arayüzünün demo arşivi: yükleme, oyuncu listesi, sahne planı."""

from __future__ import annotations

import re
import shutil
import threading
import uuid
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Any

from demoparser2 import DemoParser

from . import parser as fp

DEMO_SUFFIXES = (".dem", ".dem.zst", ".dem.gz", ".dem.bz2")
CACHED_DEMOS = 2


class _CachedParser:
    """Aynı demo için aynı sorguyu bir kez çalıştırır (ayar değiştikçe demo yeniden okunmasın)."""

    def __init__(self, path: str):
        self._parser = DemoParser(path)
        self._results: dict[str, Any] = {}

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._parser, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            key = repr((name, args, kwargs))
            if key not in self._results:
                self._results[key] = method(*args, **kwargs)
            return self._results[key]

        return call


def clean_stem(filename: str) -> str:
    """Yüklenen dosya adından güvenli klasör adı; uzantı tanınmıyorsa hata."""
    name = re.split(r"[\\/]", filename)[-1]
    suffix = next((s for s in DEMO_SUFFIXES if name.lower().endswith(s)), None)
    if suffix is None:
        raise fp.DemoError("Yalnızca .dem, .dem.zst, .dem.gz ve .dem.bz2 dosyaları yüklenebilir.")
    stem = re.sub(r"[^\w\-]+", "_", name[: -len(suffix)]).strip("_")[:80]
    return stem or "demo"


class Library:
    def __init__(self, work_dir: Path):
        self.work = work_dir
        self._parsers: OrderedDict[str, _CachedParser] = OrderedDict()
        self._lock = threading.Lock()

    # ------------------------------------------------------------ dosyalar

    def demo_path(self, demo_id: str) -> Path:
        """Kimlik yalnızca listedeki bir demoysa yolunu verir (yol kaçışına izin yok)."""
        if not re.fullmatch(r"[\w\-]+", demo_id):
            raise KeyError(demo_id)
        path = self.work / demo_id / f"{demo_id}.dem"
        if not path.is_file():
            raise KeyError(demo_id)
        return path

    def list_demos(self) -> list[dict[str, Any]]:
        demos = []
        for path in self.work.glob("*/*.dem"):
            if path.stem == path.parent.name:
                info = path.stat()
                demos.append({"id": path.stem, "size": info.st_size, "added": info.st_mtime})
        return sorted(demos, key=lambda d: d["added"], reverse=True)

    def upload_target(self, filename: str) -> tuple[Path, str]:
        """(geçici dosya, kimlik adayı)"""
        stem = clean_stem(filename)
        folder = self.work / "_yukleme"
        folder.mkdir(parents=True, exist_ok=True)
        suffix = next(s for s in DEMO_SUFFIXES if filename.lower().endswith(s))
        return folder / f"{uuid.uuid4().hex}{suffix}", stem

    def add(self, uploaded: Path, stem: str) -> str:
        """Yüklenen dosyayı açar, denetler ve arşive taşır; kimliğini döndürür."""
        unpacked = uploaded
        try:
            unpacked = fp.unpack_demo(uploaded, uploaded.parent)
            fp.check_demo_file(unpacked)
            with self._lock:
                demo_id, number = stem, 1
                while (existing := self.work / demo_id / f"{demo_id}.dem").is_file():
                    if _same_file(existing, unpacked):
                        return demo_id
                    number += 1
                    demo_id = f"{stem}_{number}"
                existing.parent.mkdir(parents=True, exist_ok=True)
                unpacked.replace(existing)
                return demo_id
        finally:
            uploaded.unlink(missing_ok=True)
            if unpacked != uploaded:
                shutil.rmtree(unpacked.parent, ignore_errors=True)

    def delete(self, demo_id: str) -> None:
        folder = self.demo_path(demo_id).parent
        with self._lock:
            self._parsers.pop(demo_id, None)
        shutil.rmtree(folder)

    # -------------------------------------------------------------- analiz

    def _parser(self, demo_id: str) -> _CachedParser:
        path = self.demo_path(demo_id)
        if demo_id not in self._parsers:
            fp.check_demo_file(path)
            self._parsers[demo_id] = _CachedParser(str(path))
        self._parsers.move_to_end(demo_id)
        while len(self._parsers) > CACHED_DEMOS:
            self._parsers.popitem(last=False)
        return self._parsers[demo_id]

    def players(self, demo_id: str) -> dict[str, Any]:
        with self._lock, fp._library_errors():
            demo = fp.read_demo(self._parser(demo_id))
        kills: Counter[str] = Counter()
        headshots: Counter[str] = Counter()
        deaths: Counter[str] = Counter()
        for e in demo.eliminations:
            deaths[e.victim.steam_id64] += 1
            if e.attacker and e.is_enemy_kill:
                kills[e.attacker.steam_id64] += 1
                headshots[e.attacker.steam_id64] += e.headshot
        players = [
            {"steam_id64": p.steam_id64, "name": p.name, "kills": kills[p.steam_id64],
             "deaths": deaths[p.steam_id64], "headshots": headshots[p.steam_id64]}
            for p in demo.players
            if kills[p.steam_id64] or deaths[p.steam_id64]
        ]  # fmt: skip
        players.sort(key=lambda p: (-p["kills"], p["deaths"]))
        feed: dict[Any, list[dict[str, Any]]] = {}
        for e in demo.eliminations:
            feed.setdefault(e.round_key, []).append(e.to_json())
        rounds = [
            {"round": r.number, "start_tick": r.start_tick, "winner": r.winner, "feed": feed[r.key]}
            for r in demo.rounds
        ]
        return {"map": demo.map_name, "players": players, "rounds": rounds}

    def plan(
        self, demo_id: str, steam_id64: str, config: dict[str, Any], only: set[str] | None
    ) -> dict[str, Any]:
        path = self.demo_path(demo_id)
        with self._lock:
            return fp.analyze_demo(
                path, steam_id64, config, parser_factory=lambda _: self._parser(demo_id), only=only
            )


def _same_file(a: Path, b: Path) -> bool:
    if a.stat().st_size != b.stat().st_size:
        return False
    with a.open("rb") as fa, b.open("rb") as fb:
        while chunk := fa.read(1 << 22):
            if chunk != fb.read(1 << 22):
                return False
    return True
