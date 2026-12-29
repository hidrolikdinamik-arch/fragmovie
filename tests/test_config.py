import json

import pytest

from fragmovie.config import ConfigError, build_config, load_config


def test_users_config_file_is_valid():
    assert load_config()["video"]["fps"] == 120


def test_requested_defaults():
    config = build_config({})
    assert config["clips"]["pre_kill_seconds"] == 5
    assert config["clips"]["post_kill_seconds"] == 2
    assert config["clips"]["multi_kill_gap_seconds"] == 7
    assert config["opponent_pov"]["opponent_pov_duration"] == 3.5
    assert config["video"]["fps"] == 120


def test_partial_section_keeps_the_other_defaults():
    assert build_config({"clips": {"pre_kill_seconds": 3}})["clips"]["post_kill_seconds"] == 2


@pytest.mark.parametrize("raw, field", [
    ({"voice_mode": "all"}, "voice_mode"),
    ({"video": {"fps": 75}}, "video.fps"),
    ({"hud": {"crosshair_code": "x; quit"}}, "crosshair_code"),
    ({"hud": {"radar_scale": 2}}, "radar_scale"),
    ({"hud": {"radar_zoom": 0.1}}, "radar_zoom"),
    ({"hud": {"crosshair": {"quit": 1}}}, "quit"),
    ({"video": {"resolution": "1080p"}}, "video.resolution"),
    ({"clips": {"pre_kill_seconds": -1}}, "clips.pre_kill_seconds"),
    ({"clips": {"pre_kil_seconds": 5}}, "pre_kil_seconds"),
    ({"opponent_pov": {"opponent_pov_duration": 1, "opponent_pov_tail_seconds": 2}}, "tail"),
    ([], "kök"),
])
def test_invalid_values_name_the_field(raw, field):
    with pytest.raises(ConfigError, match=field):
        build_config(raw)


def test_relative_paths_resolve_next_to_config(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"demo_path": "a/b.dem", "paths": {"work_dir": "w"}}), encoding="utf-8")
    config = load_config(path)
    assert config["demo_path"] == str(tmp_path / "a" / "b.dem")
    assert config["paths"]["work_dir"] == str(tmp_path / "w")
    assert config["paths"]["ffmpeg_exe"] == "ffmpeg"


def test_bad_json_points_to_the_line(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{\n "demo_path": "C:\\demo.dem"\n}', encoding="utf-8")
    with pytest.raises(ConfigError, match="satır 2"):
        load_config(path)


def test_ffmpeg_path_is_relative_to_config_but_bare_name_is_kept(tmp_path):
    inside = build_config({"paths": {"ffmpeg_exe": "arac/ffmpeg.exe"}}, tmp_path)
    assert inside["paths"]["ffmpeg_exe"] == str((tmp_path / "arac/ffmpeg.exe").resolve())
    assert build_config({}, tmp_path)["paths"]["ffmpeg_exe"] == "ffmpeg"
