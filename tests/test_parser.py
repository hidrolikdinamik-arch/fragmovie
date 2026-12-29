import json

import pytest

from fragmovie import parser as fp
from fragmovie.config import build_config

from fake_demo import ENEMIES, MATE, ME, FakeDemo, slot

S = 64  # bir saniyedeki tick
E1, E2, E3, E4, E5 = ENEMIES


@pytest.fixture
def demo_file(tmp_path):
    path = tmp_path / "mac.dem"
    path.write_bytes(fp.CS2_DEMO_MAGIC + b"\0" * 16)
    return path


@pytest.fixture
def analyze(demo_file):
    def run(demo, player=ME, *, clips=None, pov=None, **top):
        config = build_config({"clips": clips or {}, "opponent_pov": {"opponent_pov_duration": 2.5, **(pov or {})}, **top})
        return fp.analyze_demo(demo_file, player, config, parser_factory=demo)

    return run


def spans(block):
    return [
        (s["kind"], s["start_tick"], s["end_tick"], s["target"]["spec_slot"])
        for s in block["segments"]
    ]


NO_POV = {"add_opponent_pov_after_kill": False}


# ------------------------------------------------------------- süreler / bloklar


def test_single_kill_uses_five_before_two_after(analyze):
    plan = analyze(FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0), pov=NO_POV)
    assert [b["name"] for b in plan["blocks"]] == ["round_1_1K"]
    assert spans(plan["blocks"][0]) == [("player_pov", 5000 - 5 * S, 5000 + 2 * S, slot(ME))]


@pytest.mark.parametrize("gap, pieces", [(7 * S, 1), (7 * S + 1, 2)])
def test_long_gaps_are_cut_but_the_round_stays_one_scene(analyze, gap, pieces):
    demo = FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0).kill(5000 + gap, ME, E2, played=0)
    (block,) = analyze(demo, pov=NO_POV, clips={"pre_kill_seconds": 2})["blocks"]
    assert (block["name"], len(block["segments"])) == ("round_1_2K", pieces)


def test_spread_out_4k_is_a_single_4k(analyze):
    """Gerçek demoda görüldü: araları 12, 22 ve 24 sn olan 4K, dört ayrı 1K çıkıyordu."""
    demo = FakeDemo().round(1000, 6)
    ticks = [5000, 5000 + 12 * S, 5000 + 34 * S, 5000 + 58 * S]
    for tick, enemy in zip(ticks, ENEMIES):
        demo.kill(tick, ME, enemy, played=5)
    for clips in ({}, {"min_round_kills": 4}):
        (block,) = analyze(demo, pov=NO_POV, clips=clips)["blocks"]
        assert block["name"] == "round_6_4K"
        assert spans(block) == [("player_pov", t - 5 * S, t + 2 * S, slot(ME)) for t in ticks]
    assert analyze(demo, clips={"min_round_kills": 5})["blocks"] == []


def test_gap_is_measured_between_consecutive_kills_and_five_is_ace(analyze):
    demo = FakeDemo().round(1000, 4)
    for i, enemy in enumerate(ENEMIES):
        demo.kill(5000 + i * 6 * S, ME, enemy, played=3)
    (block,) = analyze(demo, pov=NO_POV)["blocks"]
    assert block["name"] == "round_4_ACE"
    assert spans(block) == [("player_pov", 5000 - 5 * S, 5000 + 24 * S + 2 * S, slot(ME))]


def test_kills_in_different_rounds_never_merge(analyze):
    demo = (FakeDemo().round(1000, 1).round(5100, 2)
            .kill(5000, ME, E1, played=1).kill(5200, ME, E2, played=1))
    plan = analyze(demo, pov=NO_POV)
    assert [b["name"] for b in plan["blocks"]] == ["round_1_1K", "round_2_1K"]
    # İkinci klip önceki round'un görüntüsüne taşmaz.
    assert plan["blocks"][1]["segments"][0]["start_tick"] == max(5100, 5000 + 2 * S)


def test_short_gap_setting_does_not_make_clips_overlap(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0).kill(5000 + 3 * S, ME, E2, played=0)
    clips = {"multi_kill_gap_seconds": 1}
    (block,) = analyze(demo, clips=clips, pov=NO_POV)["blocks"]
    assert spans(block) == [("player_pov", 5000 - 5 * S, 5000 + 5 * S, slot(ME))]


# --------------------------------------------------------------- olay filtreleme


def test_ignores_warmup_team_kills_suicides_and_other_players(analyze):
    demo = (FakeDemo().round(100, 1, warmup=True).round(1000, 1)
            .kill(500, ME, E1, played=0, warmup=True)
            .kill(3000, ME, MATE, played=0)
            .kill(4000, MATE, E2, played=0)
            .kill(5000, ME, E3, played=0)
            .kill(9000, ME, ME, played=0, weapon="world"))
    plan = analyze(demo)
    assert [k["tick"] for b in plan["blocks"] for k in b["kills"]] == [5000]
    assert (plan["total_kills"], plan["total_deaths"]) == (1, 1)


def test_team_kills_can_be_included_but_get_no_opponent_pov(analyze):
    demo = FakeDemo().round(1000, 1).kill(3000, ME, MATE, played=0)
    (block,) = analyze(demo, clips={"include_team_kills": True})["blocks"]
    assert [s["kind"] for s in block["segments"]] == ["player_pov"]


def test_kill_after_round_end_stays_in_its_own_round(analyze):
    # Round bitince total_rounds_played hemen artar; yeni round henüz başlamamıştır.
    demo = FakeDemo().round(1000, 5).round(9000, 6).kill(8000, ME, E1, played=5)
    assert analyze(demo)["blocks"][0]["round"] == 5


def test_round_falls_back_when_demo_has_no_round_start(analyze):
    assert analyze(FakeDemo().kill(5000, ME, E1, played=7))["blocks"][0]["name"] == "round_8_1K"


def test_knife_round_dropped_unless_requested(analyze):
    demo = (FakeDemo().round(1000, 1).round(9000, 1)
            .kill(3000, ME, E1, played=0, weapon="knife_karambit")
            .kill(3100, E2, MATE, played=0, weapon="bayonet")
            .kill(12000, ME, E1, played=0))
    assert [b["kills"][0]["tick"] for b in analyze(demo)["blocks"]] == [12000]
    both = analyze(demo, clips={"include_knife_round": True})["blocks"]
    assert [b["name"] for b in both] == ["round_1_1K", "round_1_1K_2"]


def test_knife_kill_in_a_normal_round_is_kept(analyze):
    demo = FakeDemo().round(1000, 1).round(9000, 2).kill(3000, ME, E1, played=0, weapon="knife")
    assert len(analyze(demo)["blocks"]) == 1


def test_deaths_after_the_match_are_not_real(analyze):
    # Gerçek Faceit demosunda görüldü: maç bitince sunucu oyuncuları "world" ile öldürüyor.
    demo = FakeDemo().round(1000, 1).match_end(9000).kill(5000, ME, E1, played=0)
    demo.kill(9100, ME, ME, played=1, weapon="world")
    assert analyze(demo)["total_deaths"] == 0


def test_death_before_the_round_goes_live_does_not_hide_later_kills(analyze):
    """Gerçek demoda görüldü: bekleme süresinde kopup dönen oyuncunun 4K'sı yalnız rakip gözünden çıkıyordu."""
    demo = (FakeDemo().round(1000, 1).freeze_end(4000, 1)
            .kill(2000, ME, ME, played=0, weapon="world").kill(5000, ME, E1, played=0))
    plan = analyze(demo, pov=NO_POV)
    assert spans(plan["blocks"][0]) == [("player_pov", 5000 - 5 * S, 5000 + 2 * S, slot(ME))]
    assert plan["total_deaths"] == 0


# -------------------------------------------------------------------- rakip POV


def test_opponent_pov_replays_the_death_from_the_victims_eyes(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0)
    (block,) = analyze(demo)["blocks"]
    assert spans(block)[1] == ("opponent_pov", 5000 - 2 * S, 5000 + S // 2, slot(E1))


@pytest.mark.parametrize("placement, victims", [("block_end_last", [E2]), ("block_end_all", [E1, E2])])
def test_block_end_placements(analyze, placement, victims):
    demo = FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0).kill(5000 + 3 * S, ME, E2, played=0)
    (block,) = analyze(demo, pov={"opponent_pov_placement": placement})["blocks"]
    kinds = [s["kind"] for s in block["segments"]]
    assert kinds == ["player_pov"] + ["opponent_pov"] * len(victims)
    assert [s["target"]["steam_id64"] for s in block["segments"][1:]] == victims


def order(block):
    names = {slot(p): n for n, p in {"ben": ME, "1": E1, "2": E2, "3": E3, "4": E4, "5": E5}.items()}
    return " ".join(names[s["target"]["spec_slot"]] for s in block["segments"])


def ace(*seconds):
    demo = FakeDemo().round(1000, 1)
    for second, enemy in zip(seconds, ENEMIES):
        demo.kill(5000 + second * S, ME, enemy, played=0)
    return demo


def test_close_kills_are_followed_by_their_victims_and_far_ones_get_their_own(analyze):
    # 0-3 yakın; 9 ayrı (görüntü sürüyor, 6 sn); 30-34 yakın (aradaki boşluk kesik).
    (block,) = analyze(ace(0, 3, 9, 30, 34), pov={"opponent_pov_duration": 3.5})["blocks"]
    assert order(block) == "ben 1 2 ben 3 ben 4 5"
    own = [(a - 5000, b - 5000) for kind, a, b, _ in spans(block) if kind == "player_pov"]
    assert own == [(-5 * S, 5 * S), (5 * S, 11 * S), (25 * S, 36 * S)]  # bölünen görüntü kaldığı yerden sürer
    assert spans(block)[1][1:3] == (5000 - 3 * S, 5000 + S // 2)  # ölümden 3 sn önce


def test_all_victims_can_be_shown_after_the_last_kill(analyze):
    (block,) = analyze(ace(0, 3, 9, 30, 34), pov={"opponent_pov_placement": "block_end_all"})["blocks"]
    assert order(block) == "ben ben 1 2 3 4 5"


def test_victims_follow_kills_in_clutches_and_whole_rounds(analyze):
    clutch = clutch_demo("CT")
    (block,) = analyze(clutch, clips={"scene_type": "clutches"})["blocks"]
    assert spans(block) == [
        ("player_pov", 4000 - 5 * S, 5000 + 2 * S, slot(ME)),
        ("opponent_pov", 5000 - 2 * S, 5000 + S // 2, slot(E2)),
        ("player_pov", 5000 + 2 * S, 9000 + 2 * S, slot(ME)),
    ]
    demo = (FakeDemo().round(1000, 1)
            .kill(5000, ME, E1, played=0).kill(5000 + S, E2, MATE, played=0).kill(8000, ME, E3, played=0))
    (block,) = analyze(demo, "*")["blocks"]
    assert [(s["kind"][0], s["target"]["spec_slot"]) for s in block["segments"]] == [
        ("p", slot(ME)), ("p", slot(E2)), ("o", slot(E1)), ("o", slot(MATE)), ("p", slot(ME)), ("o", slot(E3))]


def test_after_each_kill_resumes_exactly_where_it_left(analyze):
    demo = (FakeDemo().round(1000, 1)
            .kill(5000, ME, E1, played=0)
            .kill(5010, ME, E2, played=0)  # araya POV sığmaz: ikisi birlikte gösterilir
            .kill(5000 + 4 * S, ME, E3, played=0))
    (block,) = analyze(demo, pov={"opponent_pov_placement": "after_each_kill"})["blocks"]
    split = 5010 + S // 2
    assert spans(block) == [
        ("player_pov", 5000 - 5 * S, split, slot(ME)),
        ("opponent_pov", 5000 - 2 * S, 5000 + S // 2, slot(E1)),
        ("opponent_pov", 5010 - 2 * S, split, slot(E2)),
        ("player_pov", split, 5000 + 6 * S, slot(ME)),
        ("opponent_pov", 5000 + 2 * S, 5000 + 4 * S + S // 2, slot(E3)),
    ]


def test_missing_victim_slot_skips_only_that_pov(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0, user_user_id=None)
    demo.round(15000, 2).kill(20000, ME, E2, played=1)
    plan = analyze(demo)
    assert [len(b["segments"]) for b in plan["blocks"]] == [1, 2]
    assert "enemy1" in plan["warnings"][0]


def opponent_blocks(plan):
    return [b["index"] for b in plan["blocks"] if any(s["kind"] == "opponent_pov" for s in b["segments"])]


def test_pov_limit_prefers_multi_kill_then_distant_headshot(analyze):
    demo = FakeDemo().round(1000, 1)
    for i in range(8):
        demo.round(4500 + i * 1000, i + 1).kill(5000 + i * 1000, ME, E1, played=i, headshot=i in (3, 5, 7))
    demo.kill(5000 + 4 * 1000 + 100, ME, E2, played=4)  # 5. blok 2K
    last = {"opponent_pov_placement": "block_end_last"}
    assert opponent_blocks(analyze(demo, pov={**last, "opponent_pov_max_count": 1})) == [5]
    assert opponent_blocks(analyze(demo, pov={**last, "opponent_pov_max_count": 2})) == [5, 8]
    assert len(opponent_blocks(analyze(demo))) == 8


def test_pov_limit_rejoins_footage_that_was_split_for_a_pov(analyze):
    demo = FakeDemo().round(1000, 1)
    for i, enemy in enumerate((E1, E2, E3)):
        demo.kill(5000 + i * 4 * S, ME, enemy, played=0, headshot=enemy == E3)
    (block,) = analyze(demo, pov={"opponent_pov_placement": "after_each_kill", "opponent_pov_max_count": 1})["blocks"]
    assert spans(block) == [
        ("player_pov", 5000 - 5 * S, 5000 + 10 * S, slot(ME)),
        ("opponent_pov", 5000 + 6 * S, 5000 + 8 * S + S // 2, slot(E3)),
    ]


# ---------------------------------------------------------------------- ölümler


def test_deaths_are_off_by_default(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, E1, ME, played=0)
    assert analyze(demo)["blocks"] == []


def test_killer_pov_after_death(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, E1, ME, played=0)
    (block,) = analyze(demo, pov={"add_opponent_pov_after_death": True})["blocks"]
    assert block["name"] == "round_1_death"
    assert spans(block) == [("opponent_pov", 5000 - 2 * S, 5000 + S // 2, slot(E1))]


def test_own_death_and_killer_pov_together(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, E1, ME, played=0)
    (block,) = analyze(
        demo, clips={"include_deaths": True}, pov={"add_opponent_pov_after_death": True}
    )["blocks"]
    assert spans(block)[0] == ("player_pov", 5000 - 5 * S, 5000 + S, slot(ME))
    assert spans(block)[1][3] == slot(E1)


def test_death_right_after_kill_joins_that_clip_and_shortens_it(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0).kill(5020, E2, ME, played=0)
    (block,) = analyze(
        demo, clips={"include_deaths": True}, pov={"add_opponent_pov_after_death": True}
    )["blocks"]
    assert block["name"] == "round_1_1K"
    assert spans(block)[0][2] == 5020 + S
    assert [s["target"]["steam_id64"] for s in block["segments"]] == [ME, E1, E2]


def test_death_without_a_killer_has_no_killer_pov(analyze):
    demo = FakeDemo().round(1000, 1).kill(5000, None, ME, played=0, weapon="planted_c4")
    assert analyze(demo, pov={"add_opponent_pov_after_death": True})["blocks"] == []


def test_kill_after_own_death_is_shown_from_the_victim(analyze):
    demo = (FakeDemo().round(1000, 1).kill(5000, E1, ME, played=0)
            .kill(5100, ME, E2, played=0, weapon="inferno"))
    # Ölü oyuncu izlenemez; bu kill sınır ya da "rakip POV yok" ayarı olsa da kurbandan gösterilir.
    plan = analyze(demo, pov=NO_POV)
    assert "öldükten sonra" in plan["warnings"][0]
    assert spans(plan["blocks"][0]) == [("opponent_pov", 5100 - 2 * S, 5100 + S // 2, slot(E2))]


# ------------------------------------------------------- entry, clutch, herkes


def entry_demo():
    return (FakeDemo().round(1000, 1).round(9000, 2).round(19000, 3)
            .kill(3000, ME, MATE, played=0)  # takım kill'i entry sayılmaz
            .kill(4000, ME, E1, played=0).kill(6000, ME, E2, played=0)
            .kill(12000, E1, ME, played=1).kill(13000, MATE, E1, played=1)
            .kill(22000, E2, MATE, played=2).kill(23000, ME, E2, played=2))


def test_entry_kills_and_attempts(analyze):
    kills = analyze(entry_demo(), clips={"scene_type": "entry_kills"}, pov=NO_POV)["blocks"]
    assert [(b["name"], b["tick"]) for b in kills] == [("round_1_entry_kazandi", 4000)]
    won, lost = analyze(entry_demo(), clips={"scene_type": "entry_attempts"}, pov=NO_POV)["blocks"]
    assert (won["won"], lost["won"], lost["name"]) == (True, False, "round_2_entry_kaybetti")
    assert spans(lost) == [("player_pov", 12000 - 5 * S, 12000 + S, slot(ME))]
    # Herkes: her düello iki tarafın da sahnesidir ve ayrı ayrı seçilebilir.
    both = analyze(entry_demo(), "*", clips={"scene_type": "entry_attempts"})["blocks"]
    assert len({b["id"] for b in both}) == len(both) == 6


def clutch_demo(winner, *, dies=False):
    demo = FakeDemo().round(1000, 1).round_end(9000, 1, winner)
    demo.kill(3000, MATE, E1, played=0).kill(4000, E2, MATE, played=0).kill(5000, ME, E2, played=0)
    if dies:
        demo.kill(6000, E3, ME, played=0)
    return demo.kill(9100, E4, E5, played=1)  # round bittikten sonrası sayılmaz


@pytest.mark.parametrize("winner, dies, name, end", [
    ("CT", False, "round_1_clutch_1v4_kazandi", 9000 + 2 * S),
    ("T", True, "round_1_clutch_1v4_kaybetti", 6000 + S),
])
def test_clutch_runs_from_being_alone_to_the_end(analyze, winner, dies, name, end):
    (block,) = analyze(clutch_demo(winner, dies=dies), clips={"scene_type": "clutches"}, pov=NO_POV)["blocks"]
    assert (block["name"], block["label"], block["tick"]) == (name, "1v4", 4000)
    assert spans(block) == [("player_pov", 4000 - 5 * S, end, slot(ME))]
    assert [k["tick"] for k in block["kills"]] == [5000]


def test_everyone_shows_the_whole_round_in_order_from_each_killer(analyze):
    demo = (FakeDemo().round(1000, 1)
            .kill(5000, ME, E1, played=0).kill(5000 + S, E2, MATE, played=0).kill(8000, ME, E2, played=0))
    plan = analyze(demo, "*", pov=NO_POV)
    (block,) = plan["blocks"]
    assert plan["player"]["name"] == "Herkes" and block["name"] == "round_1_3_kill"
    assert spans(block) == [
        ("player_pov", 5000 - 5 * S, 5000 + S, slot(ME)),
        ("player_pov", 5000 - S, 5000 + 3 * S, slot(E2)),
        ("player_pov", 8000 - 5 * S, 8000 + 2 * S, slot(ME)),
    ]
    assert block["segments"][1]["voice_user_ids"]["team"] == [5, 6, 7, 8, 9]  # kill'i alanın takımı
    multi = analyze(demo, "*", clips={"min_round_kills": 2}, pov=NO_POV)["blocks"]
    assert [b["name"] for b in multi] == ["round_1_2K_oyuncu"]


def test_only_selected_scenes_are_kept(analyze, demo_file):
    ids = [b["id"] for b in analyze(entry_demo())["blocks"]]
    assert len(ids) == 2  # 1. ve 3. round
    plan = fp.analyze_demo(demo_file, ME, build_config({}), entry_demo(), only={ids[1]})
    assert [b["round"] for b in plan["blocks"]] == [3]


# ----------------------------------------------------------------- oyuncu / ses


@pytest.mark.parametrize("query", [ME, "oyuncu", "OYUNCU", "yunc"])
def test_player_lookup(analyze, query):
    plan = analyze(FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0), player=query)
    assert plan["player"]["steam_id64"] == ME


@pytest.mark.parametrize("query, message", [("enemy", "birden fazla"), ("yok", "bu demoda yok"), (" ", "belirtilmedi")])
def test_player_lookup_never_guesses(analyze, query, message):
    with pytest.raises(fp.DemoError, match=message):
        analyze(FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0), player=query)


def test_voice_ids_split_by_team_without_spectators(analyze):
    (block,) = analyze(FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0))["blocks"]
    assert block["segments"][0]["voice_user_ids"] == {"team": [0, 1], "enemy": [5, 6, 7, 8, 9]}


def test_plan_is_json_and_keeps_steam_ids_exact(analyze):
    plan = json.loads(json.dumps(analyze(FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0))))
    assert plan["blocks"][0]["kills"][0]["victim"]["steam_id64"] == E1


# ----------------------------------------------------------------- dosya / CLI


@pytest.mark.parametrize("content, message", [
    (fp.CSGO_DEMO_MAGIC, "CS:GO"),
    (b"BZh9" + b"\0" * 8, "CS2 demosu değil"),
    (b"", "CS2 demosu değil"),
])
def test_rejects_files_that_are_not_cs2_demos(tmp_path, content, message):
    path = tmp_path / "x.dem"
    path.write_bytes(content)
    with pytest.raises(fp.DemoError, match=message):
        fp.check_demo_file(path)


def test_zst_demo_is_unpacked_once(tmp_path):
    zstd = pytest.importorskip("compression.zstd")
    packed = tmp_path / "mac.dem.zst"
    packed.write_bytes(zstd.compress(fp.CS2_DEMO_MAGIC + b"veri"))
    target = fp.unpack_demo(packed, tmp_path / "is")
    assert target == tmp_path / "is" / "mac" / "mac.dem"
    assert target.read_bytes() == fp.CS2_DEMO_MAGIC + b"veri"
    stamp = target.stat().st_mtime_ns
    assert fp.unpack_demo(packed, tmp_path / "is").stat().st_mtime_ns == stamp


def test_truncated_zst_is_an_error_and_leaves_nothing(tmp_path):
    zstd = pytest.importorskip("compression.zstd")
    packed = tmp_path / "mac.dem.zst"
    packed.write_bytes(zstd.compress(bytes(range(256)) * 500)[:-20])
    with pytest.raises(fp.DemoError, match="bozuk ya da eksik"):
        fp.unpack_demo(packed, tmp_path / "is")
    assert not list((tmp_path / "is").rglob("*.dem*"))


def test_cli_writes_plan(monkeypatch, demo_file, tmp_path, capsys):
    demo = FakeDemo().round(1000, 1).kill(5000, ME, E1, played=0, headshot=True)
    monkeypatch.setattr(fp.analyze_demo, "__defaults__", (demo,))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"paths": {"work_dir": "is"}}), encoding="utf-8")
    assert fp.main(["--config", str(config), "--demo", str(demo_file), "--player", ME]) == 0
    plan = json.loads((tmp_path / "is" / "mac" / "plan.json").read_text(encoding="utf-8"))
    assert plan["blocks"][0]["name"] == "round_1_1K"
    assert "enemy1 [ak47 HS]" in capsys.readouterr().out


def test_cli_reports_real_library_error_for_broken_demo(demo_file, tmp_path, capsys):
    """Sahte değil, gerçek demoparser2'ye bozuk bir dosya verir."""
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    assert fp.main(["--config", str(config), "--demo", str(demo_file), "--player", ME]) == 1
    assert "HATA: demoparser2" in capsys.readouterr().err
