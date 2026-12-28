import json
import shutil
import subprocess
from pathlib import Path

import pytest

from fragmovie import recorder
from fragmovie.config import build_config
from fragmovie.takes import Take, ToolError, list_takes, raw_dir

HERE = Path(__file__).parent
node = shutil.which("node")
needs_node = pytest.mark.skipif(not node, reason="node kurulu değil")

ME, ENEMY = 3, 7


def make_take(start, end, slot, folder=Path("D:/raw")):
    return Take(1, "player_pov", start, end, (end - start) / 64, str(1000 + slot), "x", slot,
                (0, 2), folder / f"{start}-{end}_{slot}")


# Bitişik parçalar, geri sarma ve önceki kaydın hemen ardından başlayan parça bir arada.
TAKES = [
    make_take(5000, 5448, ME),
    make_take(5072, 5232, ENEMY),   # geri sarma
    make_take(5232, 5400, ME),      # önceki bittiği yerde başlıyor
    make_take(5450, 5600, ME),      # 50 tick sonra
    make_take(90000, 90448, ENEMY), # uzağa atlama
]


@pytest.fixture
def play(tmp_path):
    def run(takes=TAKES, **scenario):
        script = tmp_path / "record.js"
        script.write_text(recorder.build_script(takes, Path("D:/d/mac.dem"), build_config({})), encoding="utf-8")
        out = subprocess.run([node, str(HERE / "fake_cs2.js"), str(script), json.dumps(scenario)],
                             capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert out.returncode == 0, out.stderr
        return json.loads(out.stdout)

    return run


def assert_recorded(result, takes, tolerance=3):
    assert [r["name"] for r in result["recordings"]] == [t.folder.as_posix() for t in takes]
    for rec, take in zip(result["recordings"], takes):
        assert rec["slots"] == [take.spec_slot]  # tek bir karede bile başka oyuncu yok
        assert take.start_tick <= rec["start"] <= take.start_tick + tolerance
        assert take.end_tick <= rec["end"] <= take.end_tick + 1


@needs_node
@pytest.mark.parametrize("scenario", [
    {}, {"seekOvershoot": 0}, {"seekOvershoot": 40}, {"ignoreSpec": 3}, {"slowMenu": True},
    {"blindAfterSeek": 100}, {"noTargetAfterSeek": 40},
])
def test_script_records_every_take_from_the_right_eyes(play, scenario):
    result = play(**scenario)
    assert result["log"][-1] == "BITTI" and result["quit"]
    assert_recorded(result, TAKES)


@needs_node
def test_script_survives_stutter(play):
    result = play(hitchEvery=97)
    assert result["log"][-1] == "BITTI"
    # Takılma tam başlangıca denk gelirse kayıt en çok bir takılma kadar geç başlar.
    assert_recorded(result, TAKES, tolerance=33)


@needs_node
def test_wrong_camera_is_skipped_not_recorded(play):
    result = play(brokenSlots=[ENEMY])
    assert_recorded(result, [t for t in TAKES if t.spec_slot == ME])
    assert sum("ATLANDI" in line for line in result["log"]) == 2


@needs_node
def test_demo_closing_early_quits_with_an_error(play):
    result = play(dieAtTick=5300)
    assert result["quit"] and "HATA demo" in result["log"][-1]


@needs_node
def test_demo_ui_is_disabled_before_the_demo_opens(play):
    assert play()["commands"][:2] == ["demo_ui_mode 0", 'playdemo "D:/d/mac.dem"']


@pytest.mark.parametrize("ids, low, high", [
    (None, -1, -1), ((), 0, 0), ((0, 1, 2, 4, 8), 279, 0), ((31,), -(2**31), 0), ((33, 63), 0, 2 - 2**31),
])
def test_voice_masks(ids, low, high):
    assert recorder.voice_commands(ids) == [f"tv_listen_voice_indices {low}", f"tv_listen_voice_indices_h {high}"]


@pytest.mark.parametrize("mode, value", [("clean_fragmovie", 1), ("full_hud", 0)])
def test_hud_mode(mode, value):
    assert f"cl_draw_only_deathnotices {value}" in recorder.setup_commands(build_config({"hud_mode": mode}))


def test_screen_settings_reach_the_game_and_keep_recordings_apart(tmp_path):
    code = "CSGO-aaaaa-bbbbb-ccccc-ddddd-eeeee"
    default = build_config({})
    custom = build_config({"hud": {"xray": False, "radar": False, "text_chat": False, "crosshair_code": code},
                           "video": {"fps": 60, "motion_blur": 2}})
    assert {"spec_show_xray 1", "cl_drawhud_force_radar 0", "cl_hud_radar_scale 1.3", "tv_nochat 0",
            "cl_show_observer_crosshair 2", "mirv_streams record fps 120"} <= set(recorder.setup_commands(default))
    assert {"spec_show_xray 0", "cl_drawhud_force_radar -1", "tv_nochat 1", "cl_show_observer_crosshair 0",
            f"apply_crosshair_code {code}", "mirv_streams record fps 120"} <= set(recorder.setup_commands(custom))
    assert raw_dir(tmp_path / "p", default) != raw_dir(tmp_path / "p", custom)
    named = build_config({"show_player_name": False})
    assert raw_dir(tmp_path / "p", default) == raw_dir(tmp_path / "p", named)


@pytest.mark.parametrize("mode, expected", [("both", None), ("team_only", (0, 1)), ("none", ())])
def test_takes_follow_voice_mode(tmp_path, mode, expected):
    target = {"steam_id64": "1", "name": "a", "user_id": 2, "spec_slot": 3}
    plan = {"tickrate": 64, "blocks": [{"index": 1, "voice_user_ids": {"team": [0, 1], "enemy": [5]},
            "segments": [{"kind": "player_pov", "start_tick": 0, "end_tick": 64, "target": target}]}]}
    (take,) = list_takes(plan, tmp_path / "plan.json", build_config({"voice_mode": mode}))
    assert (take.voice_user_ids, take.seconds) == (expected, 1)


def test_console_commands_fit_the_engine_limit():
    # Source konsolu 512 bayttan uzun komutu keser; gerçekçi en uzun yolla denenir.
    folder = Path("D:/cs2-fragmovie/work/1-0000abcd/raw/"
                  "1920x1080_clean_fragmovie_voice-team_only_hevc_nvenc_cq16_480fps_0123abcd")
    take = make_take(105914, 106362, 10, folder)
    assert max(map(len, recorder.take_commands(take, 100, build_config({"video": {"codec": "hevc_nvenc"}})))) < 512


def test_launch_command_quotes_survive_windows_quoting():
    args = recorder.launch_command(Path("C:/H L/HLAE.exe"), Path("C:/H L/x64/a.dll"), Path("D:/cs2.exe"),
                                   Path("D:/is yeri/record.js"), "1280x960")
    line = subprocess.list2cmdline(args)
    assert '+mirv_script_load \\"D:/is yeri/record.js\\"' in line
    assert "-insecure" in line and "-width 1280 -height 960" in line


def test_missing_game_and_hlae_are_explained(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "_steam_libraries", lambda: [tmp_path])
    with pytest.raises(ToolError, match="CS2 kurulu değil"):
        recorder._find_cs2(build_config({}))
    with pytest.raises(ToolError, match="HLAE yolu ayarlı değil"):
        recorder._find_hlae(build_config({}))
