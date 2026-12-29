import pytest

from fragmovie import prosettings, recorder, web
from fragmovie.config import build_config
from fragmovie.takes import Take, ToolError, raw_dir

# Sayfanın gerçek işaretlemesiyle aynı; değerler elle yazıldı.
FIELDS = {
    "cl_crosshairstyle": "Static Cross", "cl_crosshair_length": "2", "cl_crosshair_thickness": "2",
    "cl_crosshair_gap": "1", "cl_crosshair_drawoutline": "Half", "cl_crosshairdot": "No",
    "cl_crosshaircolor_r": "255", "cl_crosshaircolor_g": "255", "cl_crosshaircolor_b": "0",
    "cl_crosshair_screen_height": "960", "cl_ironsight_dot_scale": "1",
    "viewmodel_fov": "68", "viewmodel_offset_x": "2.5", "viewmodel_offset_y": "0", "viewmodel_offset_z": "-1.5",
    "resolution": "1280x960", "aspect_ratio": "4:3", "scaling_mode": "Stretched", "boost_player_contrast": "Disabled",
    "multisampling_anti-aliasing_mode": "8x MSAA", "global_shadow_quality": "High", "high_dynamic_range": "Quality",
    "ambient_occlusion": "Unknown", "hud_scaling": "1", "cl_hud_color": "Pink", "cl_radar_always_centered": "No",
    "cl_radar_rotate": "Yes", "cl_radar_square_with_scoreboard": "Yes", "cl_radar_hud_scale": "1.15", "cl_radar_scale": "0.7",
}  # fmt: skip


def page(**changes):
    rows = "".join(f'<tr class="x" data-field="{k}"><th>Ad</th><td>{v}</td></tr>' for k, v in {**FIELDS, **changes}.items())
    other = '<table><tr data-field="resolution"><th>R</th><td>800x600</td></tr></table>'
    return (f'<h1>donk</h1><div id="valorant-settings">{other}</div><div id="cs2-settings"><table>{rows}</table></div>'
            f'<div id="equipment-settings">{other}</div>')


def test_profile_becomes_settings():
    result = prosettings.read_settings(page())
    hud, video = result["settings"]["hud"], result["settings"]["video"]
    assert result["player"] == "donk"
    assert (hud["viewmodel_fov"], hud["viewmodel_x"], hud["viewmodel_y"], hud["viewmodel_z"]) == (68, 2.5, 0, -1.5)
    assert (hud["radar_centered"], hud["radar_rotate"], hud["radar_scale"], hud["radar_zoom"]) == (False, True, 1.15, 0.7)
    assert (hud["color"], hud["player_contrast"], hud["xray"]) == (11, False, False)
    assert (hud["crosshair"]["cl_crosshairstyle"], hud["crosshair"]["cl_crosshair_drawoutline"]) == (4, 2)
    assert (video["resolution"], video["stretch_to_16_9"]) == ("1280x960", True)
    assert video["graphics"] == {"shadow_quality": 2, "hdr_detail": -1, "msaa": 8, "cmaa": 0}
    assert "Ambient occlusion: Unknown" in result["skipped"]  # tahmin edilmez


def test_values_outside_the_games_limits_are_clamped_and_told():
    result = prosettings.read_settings(page(cl_radar_scale="0.1"))
    assert result["settings"]["hud"]["radar_zoom"] == 0.25
    assert any("sınırı 0.25" in a["value"] for a in result["applied"])


@pytest.mark.parametrize("change", [{"cl_crosshair_length": "x; quit"}, {"cl_crosshairstyle": "Classic Static"}])
def test_unusable_crosshair_falls_back_to_the_demo(change):
    result = prosettings.read_settings(page(**change))
    assert result["settings"]["hud"]["crosshair"] == {}
    assert any("Crosshair" in s for s in result["skipped"])


def test_black_bars_are_not_stretched_and_bad_resolution_is_skipped():
    assert prosettings.read_settings(page(scaling_mode="Black Bars"))["settings"]["video"]["stretch_to_16_9"] is False
    assert "resolution" not in prosettings.read_settings(page(resolution="99999x1"))["settings"]["video"]


def test_page_without_cs2_settings_is_an_error():
    with pytest.raises(ToolError, match="CS2 ayarları bulunamadı"):
        prosettings.read_settings("<h1>x</h1><div id='valorant-settings'></div>")


@pytest.mark.parametrize("link", ["https://prosettings.net/players/Donk/", "prosettings.net/players/donk?a=1#cs2",
                                  "http://www.prosettings.net/players/donk"])
def test_link_forms(link):
    assert prosettings.player_url(link) == "https://prosettings.net/players/donk/"


@pytest.mark.parametrize("link", ["", "donk", "https://prosettings.net/", "https://prosettings.net.kotu.example/players/donk/",
                                  "https://kotu.example/prosettings.net/players/donk/", "https://prosettings.net@127.0.0.1/players/donk/",
                                  "file:///players/donk", "http://[x/players/donk", "https://prosettings.net/players/../x"])
def test_other_addresses_are_refused(link):
    with pytest.raises(ToolError, match="linkini yapıştır"):
        prosettings.player_url(link)


def test_settings_reach_the_game_only_for_the_players_own_scenes(tmp_path):
    settings = prosettings.read_settings(page())["settings"]
    config = web.user_config(build_config({}), settings)
    commands = recorder.setup_commands(config)
    assert {"cl_radar_scale 0.7", "cl_radar_always_centered 0", "cl_radar_rotate 1", "cl_hud_radar_scale 1.15",
            "viewmodel_fov 68", "viewmodel_offset_z -1.5", "cl_crosshair_length 2", "r_player_visibility_mode 0"} <= set(commands)
    cross = [c for c in commands if c.startswith(("cl_crosshair", "cl_ironsight"))]
    assert cross[-1] == "cl_crosshair_screen_height 960"

    def take(kind):
        return Take(1, kind, 0, 64, 1, "1", "x", 1, (), tmp_path)

    assert "cl_show_observer_crosshair 0" in recorder.take_commands(take("player_pov"), 1, config)
    assert "cl_show_observer_crosshair 2" in recorder.take_commands(take("opponent_pov"), 1, config)
    plain = build_config({})
    assert "cl_show_observer_crosshair 2" in recorder.take_commands(take("player_pov"), 1, plain)
    # Grafik ayarı da ham kaydı ayırır.
    changed = build_config({"video": {"graphics": {"msaa": 8}}})
    assert raw_dir(tmp_path / "p", plain) != raw_dir(tmp_path / "p", changed)


VIDEO = '"video.cfg"\n{\n\t"VendorID"\t\t"1"\n\t"setting.msaa_samples"\t\t"4"\n\t"setting.shaderquality"\t\t"1"\n}\n'


def test_graphics_are_written_to_the_recording_profile_and_undone(tmp_path):
    folder = tmp_path / "cfg"
    folder.mkdir()
    file = folder / "cs2_video.txt"
    file.write_text(VIDEO, encoding="utf-8")
    wanted = {"msaa": 8, "hdr_detail": -1}
    assert recorder.apply_graphics(tmp_path, wanted, [])
    text = file.read_text(encoding="utf-8")
    assert '"setting.msaa_samples"\t\t"8"' in text and '"setting.videocfg_hdr_detail"\t\t"-1"' in text
    assert text.count("}") == 1 and '"VendorID"\t\t"1"' in text and '"setting.shaderquality"\t\t"1"' in text
    assert recorder.graphics_missing(text, wanted) == []
    assert recorder.graphics_missing(VIDEO, wanted) == ["msaa", "hdr_detail"]
    assert recorder.apply_graphics(tmp_path, {}, [])  # sonraki kayıt öncekinin ayarını devralmaz
    assert file.read_text(encoding="utf-8") == VIDEO


def test_first_recording_starts_from_the_users_own_file_without_touching_it(tmp_path):
    profile, steam = tmp_path / "profil", tmp_path / "steam"
    (profile / "cfg").mkdir(parents=True)
    assert recorder.apply_graphics(profile, {}, [steam])
    assert not recorder.apply_graphics(profile, {"msaa": 8}, [steam])
    own = steam / "userdata/1/730/local/cfg/cs2_video.txt"
    own.parent.mkdir(parents=True)
    own.write_text(VIDEO, encoding="utf-8")
    assert recorder.apply_graphics(profile, {"msaa": 8}, [steam])
    assert '"8"' in (profile / "cfg/cs2_video.txt").read_text(encoding="utf-8")
    assert own.read_text(encoding="utf-8") == VIDEO
