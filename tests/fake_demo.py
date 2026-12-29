"""demoparser2.DemoParser'ın yerine geçen, elle kurulan sahte demo.

Sütun adları ve tipleri demoparser2 0.42.2 kaynağındakiyle aynıdır
(player_death SteamID'leri metin, parse_ticks / parse_player_info uint64).
Her çağrı gerçek sınıfın imzasına karşı denetlenir; kütüphane API'si
değişirse testler de kırılır.
"""

import inspect

import pandas as pd
from demoparser2 import DemoParser

BASE = 76561198000000000
ME, MATE = str(BASE + 1), str(BASE + 2)
ENEMIES = [str(BASE + n) for n in range(11, 16)]
NAMES = {ME: "oyuncu", MATE: "mate", **{sid: f"enemy{i}" for i, sid in enumerate(ENEMIES, 1)}}
# Üst baytı dolu userid'ler: bağlantı sayacının ayıklandığını da sınar.
USER_IDS = {ME: 0x0300, MATE: 0x0101, **{sid: 0x0205 + i for i, sid in enumerate(ENEMIES)}}


def slot(sid):
    return (USER_IDS[sid] & 0xFF) + 1


class FakeDemo:
    def __init__(self, map_name="de_mirage"):
        self.map_name = map_name
        self.deaths, self.rounds, self.ends, self.match_ends, self.calls = [], [], [], [], []
        self.freeze_ends = []

    def round(self, tick, number, warmup=False):
        self.rounds.append({"round": number, "tick": tick, "total_rounds_played": number - 1,
                            "is_warmup_period": warmup})
        return self

    def freeze_end(self, tick, number):
        self.freeze_ends.append({"tick": tick, "total_rounds_played": number - 1, "is_warmup_period": False})
        return self

    def round_end(self, tick, number, winner):
        self.ends.append({"round": number + 1, "tick": tick, "total_rounds_played": number,
                          "is_warmup_period": False, "reason": "t_killed", "winner": winner})
        return self

    def match_end(self, tick):
        self.match_ends.append({"tick": tick, "total_rounds_played": 16, "is_warmup_period": False})
        return self

    def kill(self, tick, attacker, victim, *, played, weapon="ak47", headshot=False,
             warmup=False, attacker_team=None, **override):
        team = lambda sid: 3 if sid in (ME, MATE) else 2
        row = {
            "assister_name": None, "assister_steamid": None,
            "assister_team_num": None, "assister_user_id": None,
            "attacker_name": NAMES.get(attacker), "attacker_steamid": attacker,
            "attacker_team_num": attacker_team or (team(attacker) if attacker else None),
            "attacker_user_id": USER_IDS.get(attacker),
            "headshot": headshot, "is_warmup_period": warmup, "tick": tick,
            "total_rounds_played": played,
            "user_name": NAMES.get(victim), "user_steamid": victim,
            "user_team_num": team(victim), "user_user_id": USER_IDS.get(victim),
            "weapon": weapon,
        }
        self.deaths.append(row | override)
        return self

    # --- demoparser2 arayüzü -------------------------------------------------

    def __call__(self, path):
        return self

    def _check(self, method, *args, **kwargs):
        inspect.signature(getattr(DemoParser, method)).bind(self, *args, **kwargs)
        self.calls.append(method)

    def parse_events(self, event_name, **kwargs):
        self._check("parse_events", event_name, **kwargs)
        frames = {"player_death": self.deaths, "round_start": self.rounds, "round_end": self.ends,
                  "cs_win_panel_match": self.match_ends, "round_freeze_end": self.freeze_ends}
        return [(n, pd.DataFrame(frames[n])) for n in event_name if frames[n]]

    def parse_header(self):
        self._check("parse_header")
        return {"map_name": self.map_name}

    def parse_player_info(self):
        self._check("parse_player_info")
        return pd.DataFrame({
            "steamid": pd.array([int(s) for s in NAMES], dtype="uint64[pyarrow]"),
            "name": list(NAMES.values()),
            "team_number": pd.array([3 if s in (ME, MATE) else 2 for s in NAMES], dtype="int32[pyarrow]"),
        })

    def parse_ticks(self, wanted_props, **kwargs):
        self._check("parse_ticks", wanted_props, **kwargs)
        rows = [
            {"user_id": USER_IDS[s], "team_num": 3 if s in (ME, MATE) else 2, "tick": t,
             "steamid": int(s), "name": NAMES[s], "is_alive": True}
            for t in kwargs["ticks"] for s in NAMES
        ]
        caster = [{"user_id": 40, "team_num": 1, "tick": t, "steamid": BASE + 99, "name": "caster", "is_alive": False}
                  for t in kwargs["ticks"]]
        return pd.DataFrame(rows + caster).astype({"steamid": "uint64"})
