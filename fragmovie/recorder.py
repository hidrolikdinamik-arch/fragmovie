"""plan.json'daki parçaları HLAE + CS2 ile kaydeder.

Kullanım:
    python -m fragmovie.recorder            (config.json'daki demonun planı)
    python -m fragmovie.recorder --plan plan.json
    python -m fragmovie.recorder --dry-run  (betiği yazar, oyunu açmaz)

CS2'de tick'e komut bağlayan VDM dosyaları yoktur. Bunun yerine HLAE'nin oyun
içinde çalıştırdığı ingame.js demoyu ileri geri sarar, kamerayı doğrular ve
kaydı başlatıp durdurur. Tamamlanan parçalar sonraki çalıştırmada atlanır.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG_PATH, ConfigError, load_config
from .quality import frozen_takes
from .takes import (
    Take,
    ToolError,
    check_encoder,
    encoder_args,
    ffmpeg_tools,
    is_complete,
    list_takes,
    record_fps,
)

TEMPLATE = Path(__file__).with_name("ingame.js")
JOBS_PLACEHOLDER = "/*__JOBS__*/ null"
MAX_SESSIONS = 3  # donuk çıkan parçalar için CS2 en fazla bu kadar açılır
SCRIPT_START_TIMEOUT = 300  # CS2'nin ilk açılışı shader derlediği için uzun sürebilir


# ------------------------------------------------------------- komut üretimi


def _game_path(path: Path) -> str:
    """Konsol komutunda kullanılacak yol; HLAE şablonları {} karakterlerini özel sayar."""
    return str(path).replace("\\", "/").replace("{", "{{").replace("}", "}}")


def _signed32(value: int) -> int:
    return value - (1 << 32) if value >= 1 << 31 else value


def voice_commands(user_ids: tuple[int, ...] | None) -> list[str]:
    if user_ids is None:
        low = high = -1
    else:
        mask = sum(1 << uid for uid in set(user_ids))
        low, high = _signed32(mask & 0xFFFFFFFF), _signed32(mask >> 32 & 0xFFFFFFFF)
    return [f"tv_listen_voice_indices {low}", f"tv_listen_voice_indices_h {high}"]


def crosshair_commands(hud: dict[str, Any]) -> list[str]:
    if hud["crosshair_code"]:
        return [f"apply_crosshair_code {hud['crosshair_code']}"]
    # Boyut değişince oyun cl_crosshair_screen_height'ı kendi yazar; bu yüzden en sona kalmalı.
    ordered = sorted(hud["crosshair"].items(), key=lambda item: item[0] == "cl_crosshair_screen_height")
    return [f"{name} {value:g}" for name, value in ordered]


def setup_commands(config: dict[str, Any]) -> list[str]:
    """Demo açıldıktan sonra bir kez çalışır (sv_cheats demo yüklenince sıfırlanır)."""
    clean = config["hud_mode"] == "clean_fragmovie"
    hud = config["hud"]
    return [
        "sv_cheats 1",
        f"cl_draw_only_deathnotices {int(clean)}",
        *crosshair_commands(hud),
        f"spec_show_xray {int(hud['xray'])}",
        f"cl_drawhud_force_radar {0 if hud['radar'] else -1}",
        f"cl_hud_radar_scale {hud['radar_scale']}",
        "cl_radar_scale_dynamic 0",
        f"cl_radar_scale {hud['radar_zoom']}",
        f"cl_radar_always_centered {int(hud['radar_centered'])}",
        f"cl_radar_rotate {int(hud['radar_rotate'])}",
        f"cl_radar_square_with_scoreboard {int(hud['radar_square_with_scoreboard'])}",
        f"cl_radar_square_when_spectating {int(hud['radar_square'])}",
        "cl_radar_square_always 0",
        # X-Ray kapalıyken radar da yalnız oyuncunun bildiği rakipleri göstersin.
        f"cl_radar_show_all_players_when_spectating {int(hud['xray'])}",
        f"viewmodel_fov {hud['viewmodel_fov']}",
        *(f"viewmodel_offset_{axis} {hud[f'viewmodel_{axis}']}" for axis in "xyz"),
        f"r_player_visibility_mode {int(hud['player_contrast'])}",
        f"hud_scaling {hud['scale']}",
        f"cl_hud_color {hud['color']}",
        f"cl_teamcounter_playercount_instead_of_avatars {int(hud['player_count'])}",
        f"tv_nochat {int(not hud['text_chat'])}",
        f"cl_demo_predict {int(hud['trueview'])}",
        f"cl_trueview_show_status {int(hud['trueview_status'])}",
        "r_show_build_info 0",
        "cl_hud_telemetry_frametime_show 0",
        "cl_hud_telemetry_ping_show 0",
        "cl_hud_telemetry_net_misdelivery_show 0",
        "cl_hud_telemetry_serverrecvmargin_graph_show 0",
        # Pencere arkada kalsa da ses ve hız kesilmesin.
        "volume 1",
        "snd_voipvolume 1",
        "snd_mute_losefocus 0",
        "engine_no_focus_sleep 0",
        "mirv_streams record screen enabled 1",
        "mirv_streams record startMovieWav 1",
        f"mirv_streams record fps {record_fps(config['video'])}",
    ]


def take_commands(take: Take, number: int, config: dict[str, Any]) -> list[str]:
    preset = f"fragmovie{number}"
    hud = config["hud"]
    # Seçilen nişangah yalnız oyuncunun sahnelerinde; Enemy POV'da rakibin demodaki kendi nişangahı.
    own = bool(hud["crosshair_code"] or hud["crosshair"]) and take.kind != "opponent_pov"
    # RGB -> YUV dönüşümü açıkça BT.709; aksi halde FFmpeg BT.601 kullanır ve renkler kayar.
    options = " ".join(
        [*encoder_args(config["video"]), "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"]
    )
    return [
        *voice_commands(take.voice_user_ids),
        f"cl_show_observer_crosshair {0 if own else 2}",
        f'mirv_streams record name "{_game_path(take.folder)}"',
        f'mirv_streams settings add ffmpeg {preset} "{options} {{QUOTE}}{_game_path(take.video)}{{QUOTE}}"',
        f"mirv_streams record screen settings {preset}",
        "mirv_deathmsg clear",
    ]


def build_script(takes: list[Take], demo: Path, config: dict[str, Any]) -> str:
    data = {
        # Demo arayüzü ancak demo açılmadan önce kapatılabiliyor.
        "beforeDemo": ["demo_ui_mode 0", f'playdemo "{demo.as_posix()}"'],
        "setup": setup_commands(config),
        "jobs": [
            {
                "label": f"{t.kind} {t.start_tick}-{t.end_tick}",
                "start": t.start_tick,
                "end": t.end_tick,
                "slot": t.spec_slot,
                "steamId": t.steam_id64,
                "prepare": take_commands(t, n, config),
            }
            for n, t in enumerate(takes, start=1)
        ],
    }
    template = TEMPLATE.read_text(encoding="utf-8")
    assert template.count(JOBS_PLACEHOLDER) == 1
    # ensure_ascii: betik motoruna giden dosyada kodlama sorunu olmasın.
    return template.replace(JOBS_PLACEHOLDER, json.dumps(data, indent=2))


# ----------------------------------------------------------------- oyunu açma


def _find_cs2(config: dict[str, Any]) -> Path:
    configured = config["paths"]["cs2_exe"]
    if configured:
        candidates = [Path(configured)]
    else:
        candidates = [
            lib / "steamapps/common/Counter-Strike Global Offensive/game/bin/win64/cs2.exe"
            for lib in _steam_libraries()
        ]
    for exe in candidates:
        if exe.is_file():
            return exe
    raise ToolError(
        f"cs2.exe bulunamadı: {configured}" if configured
        else "CS2 kurulu değil. Steam'den Counter-Strike 2'yi kur ya da paths.cs2_exe'yi ayarla."
    )  # fmt: skip


def _steam_libraries() -> list[Path]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        return []
    libraries = [steam]
    vdf = steam / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        for line in vdf.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split('"')
            if len(parts) >= 5 and parts[1] == "path":
                libraries.append(Path(parts[3].replace("\\\\", "\\")))
    return libraries


def _find_hlae(config: dict[str, Any]) -> tuple[Path, Path]:
    configured = config["paths"]["hlae_exe"]
    if not configured:
        raise ToolError(
            "HLAE yolu ayarlı değil. https://github.com/advancedfx/advancedfx/releases adresinden "
            "indir, bir klasöre aç ve paths.hlae_exe'ye HLAE.exe'nin yolunu yaz."
        )
    exe = Path(configured)
    hook = exe.parent / "x64" / "AfxHookSource2.dll"
    for path in (exe, hook):
        if not path.is_file():
            raise ToolError(f"HLAE dosyası bulunamadı: {path}")
    return exe, hook


def _register_ffmpeg(hlae: Path, ffmpeg: str) -> None:
    """HLAE, FFmpeg'in yerini kendi klasöründeki ffmpeg/ffmpeg.ini'den okur."""
    ini = hlae.parent / "ffmpeg" / "ffmpeg.ini"
    wanted = f"[Ffmpeg]\nPath={Path(ffmpeg)}"
    if not ini.is_file() or ini.read_text(encoding="utf-8", errors="replace").strip() != wanted:
        ini.parent.mkdir(exist_ok=True)
        ini.write_text(wanted, encoding="utf-8")


GRAPHICS_KEYS = {
    "shadow_quality": "videocfg_shadow_quality", "dynamic_shadows": "videocfg_dynamic_shadows",
    "texture_detail": "videocfg_texture_detail", "texture_filtering": "r_texturefilteringquality",
    "shader_detail": "shaderquality", "particle_detail": "videocfg_particle_detail",
    "ao_detail": "videocfg_ao_detail", "hdr_detail": "videocfg_hdr_detail", "fsr_detail": "videocfg_fsr_detail",
    "msaa": "msaa_samples", "cmaa": "r_csgo_cmaa_enable",
}  # fmt: skip


def graphics_missing(text: str, graphics: dict[str, int]) -> list[str]:
    """cs2_video.txt'de istenen değerde olmayan ayarlar."""
    found = dict(re.findall(r'"setting\.(\w+)"\s+"([^"]*)"', text))
    return [name for name, value in graphics.items() if found.get(GRAPHICS_KEYS[name]) != str(value)]


def apply_graphics(profile: Path, graphics: dict[str, int], steam: list[Path]) -> bool:
    """Yalnızca kayıtta kullanılan ayrı profile yazar; oyuncunun kendi CS2 ayarlarına dokunmaz.

    CS2'nin bu bilgisayar için seçtiği ilk hali saklanır ki sonraki kayıt öncekinin ayarını devralmasın.
    """
    current, original = profile / "cfg" / "cs2_video.txt", profile / "cfg" / "cs2_video.ilk.txt"
    if not original.is_file():
        if current.is_file():
            shutil.copyfile(current, original)
        elif graphics:
            own = [f for lib in steam for f in lib.glob("userdata/*/730/local/cfg/cs2_video.txt")]
            if not own:
                return False
            shutil.copyfile(max(own, key=lambda f: f.stat().st_mtime), original)
        else:
            return True
    text = original.read_text(encoding="utf-8", errors="replace")
    for name, value in graphics.items():
        key = f"setting.{GRAPHICS_KEYS[name]}"
        text, count = re.subn(rf'("{re.escape(key)}"\s+)"[^"]*"', rf'\g<1>"{value}"', text)
        if not count:
            text = re.sub(r"\}\s*$", f'\t"{key}"\t\t"{value}"\n}}\n', text)
    current.write_text(text, encoding="utf-8", newline="\n")
    return True


def _cs2_running() -> bool:
    out = subprocess.run(
        ["tasklist", "/fi", "imagename eq cs2.exe", "/fo", "csv", "/nh"], capture_output=True, text=True
    ).stdout
    return any(row and row[0].lower() == "cs2.exe" for row in csv.reader(out.splitlines()))


def launch_command(hlae: Path, hook: Path, cs2: Path, script: Path, resolution: str) -> list[str]:
    width, height = resolution.split("x")
    game_args = [
        "-insecure", "-novid", "-sw", "-noborder", "-width", width, "-height", height,
        "-condebug", "-conclearlog", "-afxDisableSteamStorage",
        "+mirv_script_load", f'"{script.as_posix()}"',
    ]  # fmt: skip
    return [
        str(hlae), "-noGui", "-autoStart", "-noConfig", "-customLoader",
        "-hookDllPath", str(hook), "-programPath", str(cs2), "-cmdLine", " ".join(game_args),
    ]  # fmt: skip


def _follow_game(console_log: Path, started_at: float, takes: list[Take]) -> None:
    """Betiğin konsola yazdıklarını izler; oyun kapanınca döner."""
    position, script_seen, game_seen = 0, False, False
    buffer = ""
    while True:
        time.sleep(1)
        if console_log.is_file() and console_log.stat().st_mtime >= started_at:
            if console_log.stat().st_size < position:
                position = 0
            with console_log.open("rb") as fh:
                fh.seek(position)
                chunk = fh.read()
            position += len(chunk)
            *lines, buffer = (buffer + chunk.decode("utf-8", errors="replace")).split("\n")
            for line in lines:
                if "[fragmovie]" in line:
                    script_seen = True
                    print("  " + line.split("[fragmovie]", 1)[1].strip(), flush=True)
        running = _cs2_running()
        game_seen = game_seen or running
        waited = time.time() - started_at
        if game_seen and not running:
            return
        if not game_seen and waited > 60:
            raise ToolError("CS2 açılmadı. Steam'in açık olduğundan emin ol; HLAE hata penceresine bak.")
        # Günlük okunamasa bile oluşan kayıt dosyası betiğin çalıştığını gösterir.
        script_seen = script_seen or any(t.video.exists() for t in takes)
        if not script_seen and waited > SCRIPT_START_TIMEOUT:
            raise ToolError(
                "CS2 açıldı ama kayıt betiği başlamadı. HLAE sürümü CS2 güncellemesinin gerisinde "
                "kalmış olabilir. Oyunu kapatıp HLAE'yi güncelle ve yeniden dene."
            )


# ------------------------------------------------------------------------ akış


def record(plan: dict[str, Any], plan_path: Path, config: dict[str, Any], dry_run: bool = False) -> None:
    """Eksik parçaları kaydeder; görüntüsü donmuş olanları yeni bir oyun oturumunda yeniler."""
    for session in range(1, MAX_SESSIONS + 1):
        _record_missing(plan, plan_path, config, dry_run)
        if dry_run:
            return
        print("Görüntüler kontrol ediliyor.", flush=True)
        bad = frozen_takes(list_takes(plan, plan_path, config), plan, ffmpeg_tools(config)[0])
        if not bad:
            return
        if session == MAX_SESSIONS:
            print(f"UYARI: {len(bad)} parçada görüntü donuyor olabilir; videoyu kontrol et.", flush=True)
            return
        print(f"{len(bad)} parçada görüntü donmuş, yeniden kaydedilecek.", flush=True)
        for take in bad:
            shutil.rmtree(take.folder)


def _record_missing(plan: dict[str, Any], plan_path: Path, config: dict[str, Any], dry_run: bool) -> None:
    ffmpeg, ffprobe = ffmpeg_tools(config)
    takes = list_takes(plan, plan_path, config)
    missing = [t for t in takes if not is_complete(t, ffprobe)]
    if not missing:
        print(f"{len(takes)} parçanın hepsi zaten kayıtlı.")
        return

    script = plan_path.parent / "record.js"
    script.write_text(build_script(missing, Path(plan["demo_path"]), config), encoding="utf-8")
    seconds = sum(t.seconds for t in missing)
    print(f"{len(missing)}/{len(takes)} parça kaydedilecek ({seconds:.0f} sn görüntü).", flush=True)
    if dry_run:
        print(f"Betik: {script}")
        return

    cs2 = _find_cs2(config)
    hlae, hook = _find_hlae(config)
    if _cs2_running():
        raise ToolError("CS2 şu anda açık. Kapatıp yeniden dene.")
    check_encoder(ffmpeg, config["video"])
    _register_ffmpeg(hlae, ffmpeg)
    for take in missing:
        if take.folder.exists():
            shutil.rmtree(take.folder)  # yarım kalmış kayıt
        take.folder.mkdir(parents=True)

    # Kendi oyun ayarların değişmesin: CS2 bu oturumda ayrı bir ayar klasörü kullanır.
    profile = plan_path.parent.parent / "cs2-profile"
    (profile / "cfg").mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "USRLOCALCSGO": str(profile)}
    graphics = config["video"]["graphics"]
    if not apply_graphics(profile, graphics, _steam_libraries()):
        print("UYARI: Grafik ayarları (gölge, doku...) ilk kayıtta uygulanamadı; sonraki videolarda uygulanır.", flush=True)
        graphics = {}

    print("CS2 açılıyor. Kayıt sürerken oyun penceresini kapatma.", flush=True)
    started_at = time.time()
    subprocess.run(launch_command(hlae, hook, cs2, script, config["video"]["resolution"]), env=env, check=False)
    _follow_game(cs2.parents[2] / "csgo" / "console.log", started_at, missing)

    video_txt = profile / "cfg" / "cs2_video.txt"
    if graphics and video_txt.is_file():
        changed = graphics_missing(video_txt.read_text(encoding="utf-8", errors="replace"), graphics)
        if changed:
            print(f"UYARI: CS2 şu grafik ayarlarını kabul etmedi: {', '.join(changed)}", flush=True)

    failed = [t for t in missing if not is_complete(t, ffprobe)]
    if failed:
        listing = "\n".join(f"  {t.kind} {t.name} {t.start_tick}-{t.end_tick}" for t in failed)
        raise ToolError(
            f"{len(failed)} parça kaydedilemedi:\n{listing}\nAynı komutu tekrar çalıştırırsan "
            "yalnızca bunlar kaydedilir."
        )
    print("Tüm parçalar kaydedildi.")


def default_plan_path(config: dict[str, Any]) -> Path:
    name = Path(config["demo_path"]).name.removesuffix(".zst")
    return Path(config["paths"]["work_dir"]) / Path(name).stem / "plan.json"


def load_plan(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ToolError(f"Plan bulunamadı: {path}. Önce fragmovie.parser'ı çalıştır.")
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(prog="fragmovie.recorder", description="Planı CS2'de kaydeder.")
    ap.add_argument("--plan", type=Path)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    ap.add_argument("--dry-run", action="store_true", help="betiği yaz, oyunu açma")
    args = ap.parse_args(argv)
    try:
        config = load_config(args.config)
        plan_path = (args.plan or default_plan_path(config)).resolve()
        record(load_plan(plan_path), plan_path, config, args.dry_run)
    except (ConfigError, ToolError) as exc:
        print(f"HATA: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
