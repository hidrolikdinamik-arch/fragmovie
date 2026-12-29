"""CS2 demosunu tarar ve kayıt planını (hangi tick aralığı, kimin gözünden) üretir.

Kullanım:
    python -m fragmovie.parser --demo mac.dem --player 7656119XXXXXXXXXX
    python -m fragmovie.parser --demo mac.dem --list-players

Üretilen plan.json'ı recorder.py okur.

Numaralandırma (demo_gototick dışındaki iki komut farklı tabandan sayar):
    user_id   = demodaki userid & 0xFF, 0 tabanlı -> tv_listen_voice_indices bit'i
    spec_slot = user_id + 1, 1 tabanlı            -> spec_player <slot>
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import json
import shutil
import sys
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pandas as pd
from demoparser2 import DemoParser

from .config import DEFAULT_CONFIG_PATH, ConfigError, load_config

PLAN_VERSION = 2
CS2_DEMO_MAGIC = b"PBDEMS2\x00"
CSGO_DEMO_MAGIC = b"HL2DEMO\x00"
PLAYING_TEAMS = (2, 3)  # 2 = T, 3 = CT; diğerleri izleyici / atanmamış
# Sen öldükten sonra kamera kısa süre cesette kalır, sonra başka oyuncuya atlar.
OWN_DEATH_TAIL_SECONDS = 1.0
# Herkesin killeri art arda gösterilirken her kill'den önce en az bu kadar görüntü olsun.
MIN_LEAD_SECONDS = 2.0
EVERYONE = "*"  # oyuncu yerine yazılırsa maçtaki herkes


class DemoError(RuntimeError):
    """Demo okunamadı ya da istenen oyuncu bulunamadı."""


# --------------------------------------------------------------------------- veri


@dataclass(frozen=True)
class PlayerRef:
    steam_id64: str  # botlarda "0"
    name: str
    user_id: int | None

    @property
    def key(self) -> str:
        """Oyuncunun demo içindeki kimliği; botların SteamID'si ortak olduğu için yerleri kullanılır."""
        return self.steam_id64 if self.steam_id64 != "0" else f"bot{self.user_id}"

    @property
    def spec_slot(self) -> int | None:
        return None if self.user_id is None else self.user_id + 1

    def to_json(self) -> dict[str, Any]:
        return {
            "steam_id64": self.steam_id64,
            "name": self.name,
            "user_id": self.user_id,
            "spec_slot": self.spec_slot,
        }


@dataclass(frozen=True)
class Elimination:
    """Tek bir player_death olayı."""

    tick: int
    round: int
    round_start_tick: int | None
    attacker: PlayerRef | None  # düşme, bomba vb. durumlarda None
    victim: PlayerRef
    same_team: bool
    weapon: str
    headshot: bool
    attacker_team: int | None = None
    victim_team: int | None = None

    @property
    def is_enemy_kill(self) -> bool:
        return self.attacker is not None and not self.same_team and self.attacker.key != self.victim.key

    @property
    def round_key(self) -> tuple[int, int | None]:
        return self.round, self.round_start_tick

    def to_json(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "attacker": self.attacker.to_json() if self.attacker else None,
            "victim": self.victim.to_json(),
            "attacker_team": self.attacker_team,
            "victim_team": self.victim_team,
            "weapon": self.weapon,
            "headshot": self.headshot,
        }


@dataclass(frozen=True)
class Segment:
    """Kesintisiz kaydedilecek tek parça."""

    kind: str  # "player_pov" | "opponent_pov"
    start_tick: int
    end_tick: int
    target: PlayerRef
    event: Elimination | None = None  # rakip POV'unda gösterilen ölüm
    required: bool = False  # kill başka türlü görünmüyor; POV sınırına takılmaz


@dataclass(frozen=True)
class Round:
    number: int
    start_tick: int | None
    end_tick: int | None = None
    winner: int | None = None  # 2 = T, 3 = CT

    @property
    def key(self) -> tuple[int, int | None]:
        return self.number, self.start_tick


@dataclass(frozen=True)
class Clutch:
    """Oyuncunun takımında tek başına kaldığı an."""

    round: Round
    player: PlayerRef
    tick: int
    enemies: int
    won: bool | None  # round sonucu demoda yoksa None


@dataclass
class Block:
    """Tek bir sahne: bir oyuncunun round'daki killeri, ölümü, entry'si, clutch'ı ya da tüm round."""

    owner: PlayerRef | None  # None = tüm round, her kill kendi sahibinin gözünden
    kills: list[Elimination]
    death: Elimination | None = None
    entry: bool = False
    clutch: Clutch | None = None
    segments: list[Segment] = field(default_factory=list)

    @property
    def tick(self) -> int:
        return self.clutch.tick if self.clutch else self.first_event.tick

    @property
    def round_key(self) -> tuple[int, int | None]:
        return self.clutch.round.key if self.clutch else self.first_event.round_key

    @property
    def first_event(self) -> Elimination:
        return self.kills[0] if self.kills else self.death  # type: ignore[return-value]

    @property
    def id(self) -> str:
        return f"{self.tick}-{self.owner.key if self.owner else 'round'}"

    @property
    def won(self) -> bool | None:
        """Entry ve clutch'ta sonuç; diğer sahnelerde None."""
        if self.clutch:
            return self.clutch.won
        return bool(self.kills) if self.entry else None

    @property
    def label(self) -> str:
        if self.clutch:
            return f"1v{self.clutch.enemies}"
        if self.entry:
            return "entry"
        if not self.kills:
            return "death"
        if self.owner is None:
            return f"{len(self.kills)}_kill"
        return "ACE" if len(self.kills) == 5 else f"{len(self.kills)}K"

    @property
    def file_label(self) -> str:
        label = f"clutch_{self.label}" if self.clutch else self.label
        return label if self.won is None else f"{label}_{'kazandi' if self.won else 'kaybetti'}"


@dataclass(frozen=True)
class DemoData:
    map_name: str
    players: list[PlayerRef]
    eliminations: list[Elimination]
    rounds: list[Round] = field(default_factory=list)


# ------------------------------------------------------------------- demo okuma


def _clean(value: Any) -> Any:
    """NaN / pd.NA / None -> None."""
    return None if pd.isna(value) else value


def _records(df: Any) -> list[dict[str, Any]]:
    # Olay demoda hiç yoksa demoparser2 DataFrame yerine boş liste döndürebiliyor.
    if not isinstance(df, pd.DataFrame):
        return []
    return [{k: _clean(v) for k, v in row.items()} for row in df.to_dict("records")]


def _steam_id(value: Any) -> str:
    # player_death metin, parse_ticks / parse_player_info uint64 döndürür.
    if value is None:
        return "0"
    if isinstance(value, float):
        raise DemoError("SteamID ondalık sayı olarak geldi; hassasiyet kaybı var.")
    return str(int(value))


def _user_id(value: Any) -> int | None:
    # Üst bitler bağlantı sayacıdır; oyuncunun yeri alt 8 bittedir.
    return None if value is None else int(value) & 0xFF


def _player_ref(row: dict[str, Any], prefix: str) -> PlayerRef | None:
    name, steam_id = row.get(f"{prefix}_name"), row.get(f"{prefix}_steamid")
    if name is None and steam_id is None:
        return None
    return PlayerRef(_steam_id(steam_id), str(name or "?"), _user_id(row.get(f"{prefix}_user_id")))


@contextmanager
def _library_errors() -> Iterator[None]:
    """demoparser2 kendi hatalarını düz Exception olarak atar; anlaşılır hale getirir."""
    try:
        yield
    except DemoError:
        raise
    except Exception as exc:
        raise DemoError(f"demoparser2 demoyu okuyamadı: {exc}") from exc


def _decompressor(suffix: str) -> tuple[Callable[..., Any], tuple[type[Exception], ...]]:
    if suffix == ".gz":
        return gzip.open, (OSError, EOFError, zlib.error)
    if suffix == ".bz2":
        return bz2.open, (OSError, EOFError)
    try:
        from compression import zstd
    except ImportError:
        raise DemoError(".zst dosyasını açmak için Python 3.14 gerekir; ya da dosyayı elle aç.") from None
    return zstd.open, (zstd.ZstdError, EOFError)


def unpack_demo(path: Path, work_dir: Path) -> Path:
    """Sıkıştırılmış demoyu (.zst, .gz, .bz2) iş klasörüne açar; açılmışsa yeniden kullanır.

    CS2 de sıkıştırılmış demoyu oynatamadığı için açılmış kopya kayıtta da gerekir.
    """
    suffix = path.suffix.lower()
    if suffix not in (".zst", ".gz", ".bz2"):
        return path
    if not path.is_file():
        raise DemoError(f"Demo bulunamadı: {path}")
    opener, errors = _decompressor(suffix)

    target = work_dir / Path(path.stem).stem / path.stem
    if target.is_file() and target.stat().st_mtime >= path.stat().st_mtime:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    try:
        with opener(path, "rb") as src, partial.open("wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 22)
    except errors as exc:
        partial.unlink(missing_ok=True)
        raise DemoError(f"{path.name} açılamadı, dosya bozuk ya da eksik inmiş: {exc}") from exc
    partial.replace(target)
    return target


def check_demo_file(path: Path) -> None:
    if not path.is_file():
        raise DemoError(f"Demo bulunamadı: {path}")
    with path.open("rb") as fh:
        magic = fh.read(8)
    if magic == CSGO_DEMO_MAGIC:
        raise DemoError("Bu bir CS:GO demosu. Yalnızca CS2 demoları destekleniyor.")
    if magic != CS2_DEMO_MAGIC:
        raise DemoError(f"{path.name} bir CS2 demosu değil.")


def _round_starts(rows: Iterable[dict[str, Any]]) -> list[tuple[int, int]]:
    """Isınma dışındaki round'lar: (başlangıç tick'i, round numarası)."""
    return sorted(
        (int(r["tick"]), int(r["round"]))
        for r in rows
        if r.get("round") is not None and not r.get("is_warmup_period")
    )


def _locate_round(
    tick: int, total_rounds_played: int, starts: list[tuple[int, int]]
) -> tuple[int, int | None]:
    """Olayın round'unu, kendisinden önceki son round_start'a göre bulur.

    total_rounds_played round biter bitmez arttığı için, round sonundaki
    (bir sonraki başlamadan alınan) killer onunla bir sonraki round'a yazılırdı.
    """
    for start_tick, number in reversed(starts):
        if start_tick <= tick:
            return number, start_tick
    return total_rounds_played + 1, None


def _drop_knife_round(
    eliminations: list[Elimination], starts: list[tuple[int, int]]
) -> list[Elimination]:
    """Yalnızca bıçakla oynanmış ve aynı numarayla yeniden başlatılmış round'u atar."""
    dropped: set[int] = set()
    for i, (start_tick, number) in enumerate(starts):
        restarted = any(n == number for _, n in starts[i + 1 :])
        weapons = [e.weapon for e in eliminations if e.round_start_tick == start_tick]
        if restarted and weapons and all("knife" in w or w == "bayonet" for w in weapons):
            dropped.add(start_tick)
    return [e for e in eliminations if e.round_start_tick not in dropped]


def read_players(parser: Any) -> list[PlayerRef]:
    players = {
        _steam_id(r.get("steamid")): str(r.get("name") or "?")
        for r in _records(parser.parse_player_info())
    }
    players.pop("0", None)
    return [PlayerRef(sid, name, None) for sid, name in players.items()]


def read_demo(parser: Any, include_knife_round: bool = False) -> DemoData:
    events = dict(
        parser.parse_events(
            ["player_death", "round_start", "round_freeze_end", "round_end", "cs_win_panel_match"],
            player=["user_id", "team_num"],
            other=["total_rounds_played", "is_warmup_period"],
        )
    )
    starts = _round_starts(_records(events.get("round_start")))

    # Maç bitince sunucu kalan oyuncuları "world" ile öldürür; bunlar gerçek ölüm değildir.
    match_end = max((int(r["tick"]) for r in _records(events.get("cs_win_panel_match"))), default=None)

    live_from: dict[tuple[int, int | None], int] = {}
    for row in _records(events.get("round_freeze_end")):
        key = _locate_round(int(row["tick"]), int(row.get("total_rounds_played") or 0), starts)
        live_from[key] = max(live_from.get(key, 0), int(row["tick"]))

    eliminations: list[Elimination] = []
    for row in _records(events.get("player_death")):
        victim = _player_ref(row, "user")
        if victim is None or row.get("is_warmup_period"):
            continue
        tick = int(row["tick"])
        if match_end is not None and tick > match_end:
            continue
        number, start_tick = _locate_round(tick, int(row.get("total_rounds_played") or 0), starts)
        if tick < live_from.get((number, start_tick), 0):
            continue  # bekleme süresinde kopan oyuncu "world" ile ölür, dönünce yeniden doğar
        attacker_team = row.get("attacker_team_num")
        eliminations.append(
            Elimination(
                tick=tick,
                round=number,
                round_start_tick=start_tick,
                attacker=_player_ref(row, "attacker"),
                victim=victim,
                same_team=attacker_team is not None and attacker_team == row.get("user_team_num"),
                weapon=str(row.get("weapon") or ""),
                headshot=bool(row.get("headshot")),
                attacker_team=None if attacker_team is None else int(attacker_team),
                victim_team=None if row.get("user_team_num") is None else int(row["user_team_num"]),
            )
        )
    eliminations.sort(key=lambda e: e.tick)
    if not include_knife_round:
        eliminations = _drop_knife_round(eliminations, starts)

    header = parser.parse_header()
    rounds = _read_rounds(_records(events.get("round_end")), eliminations, starts)
    return DemoData(str(header.get("map_name", "")), read_players(parser), eliminations, rounds)


def _read_rounds(
    ends: list[dict[str, Any]], eliminations: list[Elimination], starts: list[tuple[int, int]]
) -> list[Round]:
    """En az bir ölümün olduğu round'lar, sonuçlarıyla."""
    results: dict[tuple[int, int | None], tuple[int, int | None]] = {}
    for row in sorted(ends, key=lambda r: int(r["tick"])):
        if row.get("is_warmup_period"):
            continue
        tick = int(row["tick"])
        key = _locate_round(tick, int(row.get("total_rounds_played") or 0) - 1, starts)
        # demoparser2 kazananı "T"/"CT" yazar; eski sürümler takım numarası veriyordu.
        winner = {"T": 2, "CT": 3, "2": 2, "3": 3}.get(str(row.get("winner")))
        results.setdefault(key, (tick, winner))
    keys = dict.fromkeys(e.round_key for e in eliminations)
    return [Round(*key, *results.get(key, (None, None))) for key in keys]


def find_openings(eliminations: list[Elimination]) -> list[Elimination]:
    """Her round'un ilk düellosu (entry): rakibe karşı alınan ilk kill."""
    openings: dict[tuple[int, int | None], Elimination] = {}
    for e in eliminations:
        if e.is_enemy_kill:
            openings.setdefault(e.round_key, e)
    return list(openings.values())


def find_clutches(parser: Any, demo: DemoData) -> list[Clutch]:
    """Bir oyuncunun takımında son kaldığı ve karşısında en az bir rakibin yaşadığı anlar."""
    by_round: dict[tuple[int, int | None], list[Elimination]] = {}
    for e in demo.eliminations:
        by_round.setdefault(e.round_key, []).append(e)
    # Round'un kadrosu ilk ölümden hemen önce hayatta olanlardır.
    before = {key: max(events[0].tick - 1, 0) for key, events in by_round.items()}
    if not before:
        return []
    alive_at: dict[int, dict[str, tuple[PlayerRef, int]]] = {}
    for row in _records(parser.parse_ticks(["user_id", "team_num", "is_alive"], ticks=sorted(set(before.values())))):
        if row.get("is_alive") and row.get("team_num") in PLAYING_TEAMS:
            ref = PlayerRef(_steam_id(row.get("steamid")), str(row.get("name") or "?"), _user_id(row.get("user_id")))
            alive_at.setdefault(int(row["tick"]), {})[ref.key] = (ref, int(row["team_num"]))

    clutches = []
    for info in demo.rounds:
        alive = dict(alive_at.get(before[info.key], {}))
        events = [e for e in by_round[info.key] if info.end_tick is None or e.tick <= info.end_tick]
        for tick in dict.fromkeys(e.tick for e in events):
            teams_hit = set()
            for e in events:
                if e.tick == tick and (gone := alive.pop(e.victim.key, None)):
                    teams_hit.add(gone[1])
            for team in sorted(teams_hit):
                mine = [ref for ref, t in alive.values() if t == team]
                enemies = sum(t != team for _, t in alive.values())
                if len(mine) == 1 and enemies:
                    won = None if info.winner is None else info.winner == team
                    clutches.append(Clutch(info, mine[0], tick, enemies, won))
    return clutches


def find_player(players: list[PlayerRef], query: str) -> PlayerRef:
    """SteamID64 ya da isimle oyuncu bulur; belirsizse tahmin etmez, hata verir."""
    query = query.strip()
    if not query:
        raise DemoError("Oyuncu belirtilmedi (config.json'da 'player' ya da --player).")

    matches = [p for p in players if p.steam_id64 == query]
    if not matches:
        wanted = query.casefold()
        matches = [p for p in players if p.name.casefold() == wanted]
        if not matches:
            matches = [p for p in players if wanted in p.name.casefold()]
    if len(matches) == 1:
        return matches[0]

    problem = "birden fazla oyuncuyla eşleşiyor" if matches else "bu demoda yok"
    listing = "\n".join(f"  {p.steam_id64}  {p.name}" for p in (matches or players))
    raise DemoError(f"'{query}' {problem}:\n{listing}")


# ------------------------------------------------------------------ blok kurma


class PlanBuilder:
    """Demodaki olayları kayıt sahnelerine çevirir. Demo dosyasına dokunmaz."""

    def __init__(self, config: dict[str, Any], demo: DemoData, clutches: list[Clutch] | None = None):
        clips, pov = config["clips"], config["opponent_pov"]
        self._tickrate: int = config["tickrate"]
        self.pre = self._ticks(clips["pre_kill_seconds"])
        self.post = self._ticks(clips["post_kill_seconds"])
        self.max_gap = max(self._ticks(clips["multi_kill_gap_seconds"]), self.post)
        self.own_death_tail = self._ticks(OWN_DEATH_TAIL_SECONDS)
        self.min_lead = min(self.pre, self._ticks(MIN_LEAD_SECONDS))
        self.pov_tail = self._ticks(pov["opponent_pov_tail_seconds"])
        self.pov_lead = self._ticks(pov["opponent_pov_duration"]) - self.pov_tail
        self.placement: str = pov["opponent_pov_placement"]
        self.pov_group = self._ticks(pov["opponent_pov_group_seconds"])
        self.max_povs: int = pov["opponent_pov_max_count"]
        self.pov_after_kill: bool = pov["add_opponent_pov_after_kill"]
        self.pov_after_death: bool = pov["add_opponent_pov_after_death"]
        self.include_deaths: bool = clips["include_deaths"]
        self.include_team_kills: bool = clips["include_team_kills"]
        self.scene_type: str = clips["scene_type"]
        self.min_round_kills: int = clips["min_round_kills"]
        # Tek filmde aynı görüntü iki kez gösterilmesin; ayrı kliplerde sorun değil.
        self.avoid_overlap: bool = config["output_mode"] == "fragmovie"
        self.warnings: list[str] = []
        self._demo = demo
        self._clutches = clutches or []
        self._deaths = {(e.round_key, e.victim.key): e for e in reversed(demo.eliminations)}

    def _ticks(self, seconds: float) -> int:
        return round(seconds * self._tickrate)

    def build(self, player: PlayerRef | None, only: set[str] | None = None) -> list[Block]:
        """player None ise herkesin sahneleri. only verilirse yalnızca bu kimlikteki sahneler kalır."""
        blocks = sorted(self._scenes(player), key=lambda b: b.tick)
        if only is not None:
            blocks = [b for b in blocks if b.id in only]

        previous_end: dict[str, int] = {}
        for block in blocks:
            if block.owner is None:
                block.segments = self._round_segments(block)
                continue
            key = block.owner.key
            not_before = previous_end.get(key, 0) if self.avoid_overlap else 0
            if block.clutch:
                block.segments = self._clutch_segments(block)
            elif block.kills:
                block.segments = self._kill_segments(block, not_before)
            else:
                block.segments = self._death_segments(block, not_before)
            own = [s.end_tick for s in block.segments if s.kind == "player_pov"]
            previous_end[key] = max([previous_end.get(key, 0), *own])
        if self.max_povs:
            self._limit_opponent_povs(blocks)
        return [b for b in blocks if b.segments]

    # ------------------------------------------------------ hangi sahneler

    def _scenes(self, player: PlayerRef | None) -> list[Block]:
        def wanted(ref: PlayerRef | None) -> bool:
            return ref is not None and (player is None or ref.steam_id64 == player.steam_id64)

        if self.scene_type == "clutches":
            return [self._clutch_block(c) for c in self._clutches if wanted(c.player)]

        if self.scene_type in ("entry_kills", "entry_attempts"):
            blocks = []
            for duel in find_openings(self._demo.eliminations):
                if wanted(duel.attacker):
                    blocks.append(self._with_death(Block(duel.attacker, [duel], entry=True)))
                if self.scene_type == "entry_attempts" and wanted(duel.victim):
                    blocks.append(Block(duel.victim, [], death=duel, entry=True))
            return blocks

        kills = [
            e for e in self._demo.eliminations
            if e.attacker and wanted(e.attacker) and e.attacker.key != e.victim.key
            and (self.include_team_kills or not e.same_team)
        ]  # fmt: skip
        whole_rounds = player is None and self.min_round_kills == 1
        groups: dict[Any, list[Elimination]] = {}
        for kill in kills:
            groups.setdefault((kill.round_key, None if whole_rounds else kill.attacker.key), []).append(kill)
        # Aynı round'daki killer, araları ne kadar açık olursa olsun tek sahnedir (4K hep 4K görünür).
        blocks = [
            Block(None, group) if whole_rounds else self._with_death(Block(group[0].attacker, group))
            for group in groups.values()
            if len(group) >= self.min_round_kills
        ]
        if player is not None and (self.include_deaths or self.pov_after_death):
            covered = {id(b.death) for b in blocks if b.death}
            blocks += [
                Block(e.victim, [], death=e)
                for e in self._demo.eliminations
                if wanted(e.victim) and id(e) not in covered
            ]
        return blocks

    def _with_death(self, block: Block) -> Block:
        """Son kill'in hemen ardından gelen kendi ölümü aynı sahnede gösterilir."""
        assert block.owner is not None
        death = self._deaths.get((block.round_key, block.owner.key))
        if death and any(k.tick <= death.tick <= k.tick + self.post for k in block.kills):
            block.death = death
        return block

    def _clutch_block(self, clutch: Clutch) -> Block:
        kills = [
            e for e in self._demo.eliminations
            if e.round_key == clutch.round.key and e.tick >= clutch.tick and e.is_enemy_kill
            and e.attacker and e.attacker.key == clutch.player.key
        ]  # fmt: skip
        return Block(clutch.player, kills, self._deaths.get((clutch.round.key, clutch.player.key)), clutch=clutch)

    def _limit_opponent_povs(self, blocks: list[Block]) -> None:
        """Filmin tamamında en fazla max_povs rakip POV'u bırakır.

        Önce en çok kill'li bloklar, sonra headshot'lar seçilir; eşitlikte
        seçilenlere en uzak olan alınır ki filme yayılsınlar.
        """
        candidates = [
            (i, s) for i, b in enumerate(blocks) for s in b.segments if s.kind == "opponent_pov" and not s.required
        ]
        chosen: list[tuple[int, Segment]] = []
        while candidates and len(chosen) < self.max_povs:

            def score(item: tuple[int, Segment]) -> tuple[int, bool, int]:
                i, segment = item
                distance = min((abs(i - j) for j, _ in chosen), default=0)
                return len(blocks[i].kills), bool(segment.event and segment.event.headshot), distance

            best = max(candidates, key=score)
            candidates.remove(best)
            chosen.append(best)

        kept = {id(s) for _, s in chosen}
        for block in blocks:
            segments: list[Segment] = []
            for s in block.segments:
                if s.kind == "opponent_pov" and not s.required and id(s) not in kept:
                    continue
                last = segments[-1] if segments else None
                if last and last.kind == s.kind == "player_pov" and (last.end_tick, last.target) == (s.start_tick, s.target):
                    # Aradaki POV çıkarıldı: ikiye bölünmüş kendi görüntün yeniden tek parça.
                    segments[-1] = Segment(s.kind, last.start_tick, s.end_tick, s.target)
                else:
                    segments.append(s)
            block.segments = segments

    # -------------------------------------------------- sahnenin parçaları

    def _split_posthumous(self, kills: list[Elimination]) -> tuple[list[Elimination], list[Elimination]]:
        """Killeri, sahibi yaşarken alınanlar ve öldükten sonra gelenler (molotof, bomba) diye ayırır."""
        alive, late = [], []
        for kill in kills:
            assert kill.attacker is not None
            death = self._deaths.get((kill.round_key, kill.attacker.key))
            (late if death and death.tick < kill.tick else alive).append(kill)
        return alive, late

    def _late_povs(self, late: list[Elimination]) -> list[Segment]:
        # Ölü oyuncunun gözünden kayıt yapılamaz; kill kurbanın gözünden gösterilir.
        segments = []
        for kill in late:
            assert kill.attacker is not None
            self.warnings.append(
                f"Round {kill.round}: {kill.attacker.name}, {kill.victim.name} kill'ini öldükten sonra aldı "
                f"({kill.weapon}); kurbanın gözünden gösterilecek."
            )
            segments += [replace(s, required=True) for s in self._victim_povs([kill])]
        return segments

    def _own_end(self, last: Elimination) -> int:
        """Son kill'den sonraki görüntünün bitişi; oyuncu ölürse cesette uzun kalınmaz."""
        assert last.attacker is not None
        death = self._deaths.get((last.round_key, last.attacker.key))
        end = last.tick + self.post
        return min(end, death.tick + self.own_death_tail) if death and death.tick >= last.tick else end

    def _stretches(self, kills: list[Elimination], not_before: int) -> list[tuple[list[Elimination], int, int]]:
        """Killeri kesintisiz görüntülere böler: (killer, başlangıç, bitiş). Uzun boşluklar atlanır."""
        result: list[tuple[list[Elimination], int, int]] = []
        for kill in kills:
            start = self._start(kill, self.pre, not_before)
            if result:
                group, first, end = result[-1]
                if kill.tick - group[-1].tick <= self.max_gap or start <= end:
                    result[-1] = ([*group, kill], first, self._own_end(kill))
                    continue
            result.append(([kill], start, self._own_end(kill)))
        return result

    def _start(self, event: Elimination, lead: int, not_before: int = 0) -> int:
        return min(max(event.tick - lead, event.round_start_tick or 0, not_before), event.tick)

    def _kill_segments(self, block: Block, not_before: int) -> list[Segment]:
        me = block.owner
        assert me is not None
        alive, late = self._split_posthumous(block.kills)
        segments: list[Segment] = []
        for kills, start, end in self._stretches(alive, not_before):
            segments += self._with_povs(kills, start, end, me)
        return segments + self._closing_povs(alive) + self._late_povs(late) + self._killer_pov(block.death)

    @property
    def _povs_between(self) -> bool:
        """Rakip POV'ları sahnenin sonuna bırakılmaz, killerin arasına girer."""
        return self.pov_after_kill and self.placement in ("after_kill_group", "after_each_kill")

    def _with_povs(
        self, kills: list[Elimination], start: int, end: int, me: PlayerRef, long_tail: bool = False
    ) -> list[Segment]:
        """Kesintisiz görüntüyü, araya giren rakip POV'larıyla böler; kaldığı tick'ten sürer.

        long_tail: son kill'den sonra görüntü uzun sürüyorsa (clutch) POV'lar sonu beklemez.
        """
        if not self._povs_between:
            return [Segment("player_pov", start, end, me)]
        segments: list[Segment] = []
        pending: list[Elimination] = []
        cursor = start
        for i, kill in enumerate(kills):
            pending.append(kill)
            if i + 1 == len(kills) and not long_tail:
                break
            following = kills[i + 1].tick if i + 1 < len(kills) else end
            split = kill.tick + self.pov_tail
            if self.placement == "after_kill_group":
                if following - kill.tick <= self.pov_group:
                    continue
                split = max(split, min(kill.tick + self.post, following - self.min_lead))
            if following <= split:
                continue
            if povs := self._victim_povs(pending):
                segments += [Segment("player_pov", cursor, split, me), *povs]
                cursor = split
            pending = []
        return [*segments, Segment("player_pov", cursor, end, me), *self._victim_povs(pending)]

    def _closing_povs(self, kills: list[Elimination]) -> list[Segment]:
        if not self.pov_after_kill or self._povs_between:
            return []
        return self._victim_povs(kills if self.placement == "block_end_all" else kills[-1:])

    def _round_segments(self, block: Block) -> list[Segment]:
        """Round'un tüm killeri sırayla, her biri alanın gözünden."""
        alive, late = self._split_posthumous(block.kills)
        max_gap = min(self.max_gap, self.pov_group) if self._povs_between else self.max_gap
        groups: list[list[Elimination]] = []
        for kill in alive:
            last = groups[-1][-1] if groups else None
            if last and last.attacker.key == kill.attacker.key and kill.tick - last.tick <= max_gap:  # type: ignore[union-attr]
                groups[-1].append(kill)
            else:
                groups.append([kill])

        segments: list[Segment] = []
        previous_end = 0
        pending: list[Elimination] = []
        for i, group in enumerate(groups):
            first, last = group[0], group[-1]
            assert first.attacker is not None
            if first.attacker.user_id is None:
                self.warnings.append(f"Round {first.round}: {first.attacker.name} için slot bulunamadı, kill'i atlandı.")
                continue
            # Aynı anı baştan göstermemek için önceki parçanın bittiği yerden, ama kill'den en az
            # min_lead önce başlanır; sıradaki kill yakınsa bu parça erken biter.
            start = min(self._start(first, self.pre, previous_end), self._start(first, self.min_lead))
            end = self._own_end(last)
            if i + 1 < len(groups):
                end = min(end, max(last.tick + self.own_death_tail, groups[i + 1][0].tick - self.min_lead))
            segments.append(Segment("player_pov", start, end, first.attacker))
            previous_end = end
            pending += group
            # Farklı oyuncuların arka arkaya killeri de bölünmez; POV'lar hepsinin ardından gelir.
            if self._povs_between and (i + 1 == len(groups) or groups[i + 1][0].tick - last.tick > self.pov_group):
                segments += self._victim_povs(pending)
                pending = []
        return segments + self._closing_povs(alive) + self._late_povs(late)

    def _clutch_segments(self, block: Block) -> list[Segment]:
        """Tek kaldığı andan round sonuna ya da ölümüne kadar kesintisiz."""
        clutch, me = block.clutch, block.owner
        assert clutch is not None and me is not None
        if block.death:
            end = block.death.tick + self.own_death_tail
        else:
            last = max([clutch.tick, *(k.tick for k in block.kills)])
            end = max(last, clutch.round.end_tick or last) + self.post
        start = max(clutch.tick - self.pre, clutch.round.start_tick or 0)
        alive, _ = self._split_posthumous(block.kills)
        own = self._with_povs(alive, start, end, me, long_tail=True)
        return [*own, *self._closing_povs(alive), *self._killer_pov(block.death)]

    def _death_segments(self, block: Block, not_before: int) -> list[Segment]:
        death = block.death
        assert death is not None
        segments: list[Segment] = []
        if self.include_deaths or block.entry:
            start = self._start(death, self.pre, not_before)
            end = death.tick + self.own_death_tail
            segments.append(Segment("player_pov", start, end, death.victim))
        return segments + self._killer_pov(death)

    def _victim_povs(self, kills: list[Elimination]) -> list[Segment]:
        return [s for k in kills if not k.same_team for s in self._opponent_pov(k, k.victim)]

    def _killer_pov(self, death: Elimination | None) -> list[Segment]:
        if not self.pov_after_death or death is None or death.attacker is None:
            return []
        if death.same_team or death.attacker.steam_id64 == death.victim.steam_id64 != "0":
            return []
        return self._opponent_pov(death, death.attacker)

    def _opponent_pov(self, event: Elimination, target: PlayerRef) -> list[Segment]:
        """Olayı rakibin gözünden baştan gösterir.

        spec_player yalnızca yaşayan oyuncuya geçebildiği için parça ölümden
        önce başlar; ölümden sonraya sadece pov_tail kadar taşar.
        """
        if target.user_id is None:
            self.warnings.append(
                f"Round {event.round}, tick {event.tick}: {target.name} için slot bulunamadı, "
                "rakip POV'u atlandı."
            )
            return []
        start = self._start(event, self.pov_lead)
        return [Segment("opponent_pov", start, event.tick + self.pov_tail, target, event)]


# ------------------------------------------------------------------------- plan


def _voice_bits(parser: Any, wanted: set[tuple[int, str]]) -> dict[tuple[int, str], dict[str, list[int]]]:
    """(tick, oyuncu) için kimin hangi ses bit'inde olduğunu çıkarır.

    Yeniden bağlanan oyuncunun yeri ve devre arasında takımlar değişebildiği
    için bu bilgi maç başına değil sahne başına okunur.
    """
    rows = _records(parser.parse_ticks(["user_id", "team_num"], ticks=sorted({t for t, _ in wanted})))
    rosters: dict[int, list[tuple[PlayerRef, Any]]] = {}
    for r in rows:
        ref = PlayerRef(_steam_id(r.get("steamid")), "", _user_id(r.get("user_id")))
        if ref.user_id is not None and r.get("team_num") in PLAYING_TEAMS:
            rosters.setdefault(int(r["tick"]), []).append((ref, r["team_num"]))
    result = {}
    for tick, player in wanted:
        playing = rosters.get(tick, [])
        my_team = next((team for ref, team in playing if ref.key == player), None)
        result[tick, player] = {
            "team": sorted({ref.user_id for ref, team in playing if team == my_team}),
            "enemy": sorted({ref.user_id for ref, team in playing if team != my_team}),
        }
    return result


def _listener(block: Block, segment: Segment) -> tuple[int, str]:
    """Parçada kimin takımının sesi duyulacak: sahnenin sahibi, tüm round'da kill'i alan."""
    who = block.owner
    if who is None:
        who = segment.event.attacker if segment.event and segment.event.attacker else segment.target
    return block.tick, who.key


def analyze_demo(
    demo_path: Path,
    player_query: str,
    config: dict[str, Any],
    parser_factory: Callable[[str], Any] = DemoParser,
    *,
    only: set[str] | None = None,
) -> dict[str, Any]:
    """Demoyu okuyup recorder.py'ın kullanacağı planı döndürür."""
    check_demo_file(demo_path)
    with _library_errors():
        parser = parser_factory(str(demo_path))
        demo = read_demo(parser, config["clips"]["include_knife_round"])

    everyone = player_query.strip() == EVERYONE
    me = None if everyone else find_player(demo.players, player_query)
    kills = [e for e in demo.eliminations if e.is_enemy_kill and (me is None or e.attacker.steam_id64 == me.steam_id64)]  # type: ignore[union-attr]
    deaths = [e for e in demo.eliminations if me is None or e.victim.steam_id64 == me.steam_id64]
    if me and any(k.attacker and k.attacker.user_id is None for k in kills):
        raise DemoError(f"{me.name} için oyuncu slot'u demodan okunamadı.")

    with _library_errors():
        clutches = find_clutches(parser, demo) if config["clips"]["scene_type"] == "clutches" else []
    builder = PlanBuilder(config, demo, clutches)
    blocks = builder.build(me, only)
    with _library_errors():
        wanted = {_listener(b, s) for b in blocks for s in b.segments}
        voice = _voice_bits(parser, wanted) if wanted else {}
    if any(not v["team"] for v in voice.values()):
        builder.warnings.append(
            "Bazı sahnelerde takım listesi okunamadı; voice_mode 'team_only' orada sessiz kalır."
        )

    tickrate = config["tickrate"]
    used_names: Counter[str] = Counter()
    json_blocks = []
    for index, block in enumerate(blocks, start=1):
        base = f"round_{block.round_key[0]}_{block.file_label}"
        if everyone and block.owner:
            base += f"_{block.owner.name}"
        used_names[base.casefold()] += 1  # Windows dosya adında büyük/küçük harf ayırmaz
        count = used_names[base.casefold()]
        name = base if count == 1 else f"{base}_{count}"
        json_blocks.append(
            {
                "index": index,
                "id": block.id,
                "tick": block.tick,
                "name": name,
                "round": block.round_key[0],
                "round_start_tick": block.round_key[1],
                "owner": block.owner.to_json() if block.owner else None,
                "label": block.label,
                "won": block.won,
                "seconds": round(
                    sum(s.end_tick - s.start_tick for s in block.segments) / tickrate, 2
                ),
                "kills": [k.to_json() for k in block.kills],
                "death": block.death.to_json() if block.death else None,
                "segments": [
                    {
                        "kind": s.kind,
                        "start_tick": s.start_tick,
                        "end_tick": s.end_tick,
                        "target": s.target.to_json(),
                        "voice_user_ids": voice[_listener(block, s)],
                    }
                    for s in block.segments
                ],
            }
        )

    return {
        "plan_version": PLAN_VERSION,
        "demo_path": str(demo_path.resolve()),
        "map": demo.map_name,
        "tickrate": tickrate,
        "player": {"steam_id64": me.steam_id64, "name": me.name} if me else {"steam_id64": EVERYONE, "name": "Herkes"},
        "total_kills": len(kills),
        "total_deaths": len(deaths),
        "total_seconds": round(sum(b["seconds"] for b in json_blocks), 2),
        "warnings": builder.warnings,
        "blocks": json_blocks,
    }


# -------------------------------------------------------------------------- CLI


def format_summary(plan: dict[str, Any]) -> str:
    lines = [
        f"{plan['player']['name']} ({plan['player']['steam_id64']}) - {plan['map']}",
        f"{plan['total_kills']} kill, {plan['total_deaths']} ölüm -> "
        f"{len(plan['blocks'])} blok, {plan['total_seconds']:.1f} sn görüntü",
        "",
    ]
    for block in plan["blocks"]:
        start = min(s["start_tick"] for s in block["segments"])
        end = max(s["end_tick"] for s in block["segments"])
        victims = ", ".join(
            f"{k['victim']['name']} [{k['weapon']}{' HS' if k['headshot'] else ''}]"
            for k in block["kills"]
        )
        povs = sum(s["kind"] == "opponent_pov" for s in block["segments"])
        lines.append(
            f"  {block['name']:<16} {start:>7}-{end:<7} {block['seconds']:>5.1f} sn  "
            f"{victims or 'ölüm'}{f'  (+{povs} rakip POV)' if povs else ''}"
        )
    lines += [f"UYARI: {w}" for w in plan["warnings"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # Windows konsolu oyuncu isimlerindeki özel karakterlerde çökmesin.
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    ap = argparse.ArgumentParser(prog="fragmovie.parser", description="CS2 demosundan kayıt planı çıkarır.")
    ap.add_argument("--demo", type=Path, help=".dem dosyası (varsayılan: config.json'daki demo_path)")
    ap.add_argument("--player", help="SteamID64 veya oyuncu adı (varsayılan: config.json'daki player)")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    ap.add_argument("-o", "--output", type=Path, help="plan dosyası (varsayılan: <work_dir>/<demo>/plan.json)")
    ap.add_argument("--list-players", action="store_true", help="demodaki oyuncuları listele ve çık")
    args = ap.parse_args(argv)

    try:
        config = load_config(args.config)
        demo = args.demo or (Path(config["demo_path"]) if config["demo_path"] else None)
        if demo is None:
            raise DemoError("Demo belirtilmedi (config.json'da 'demo_path' ya da --demo).")
        demo = unpack_demo(demo, Path(config["paths"]["work_dir"]))
        if args.list_players:
            check_demo_file(demo)
            with _library_errors():
                players = read_players(DemoParser(str(demo)))
            for p in players:
                print(f"{p.steam_id64}  {p.name}")
            return 0
        plan = analyze_demo(demo, args.player or config["player"], config)
    except (ConfigError, DemoError) as exc:
        print(f"HATA: {exc}", file=sys.stderr)
        return 1

    print(format_summary(plan))
    if not plan["blocks"]:
        print("Kaydedilecek bir şey bulunamadı; plan yazılmadı.", file=sys.stderr)
        return 1
    output = args.output or Path(config["paths"]["work_dir"]) / demo.stem / "plan.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nPlan: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
