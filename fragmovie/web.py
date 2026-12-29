"""Yerel web arayüzü.

    python -m fragmovie.web            http://127.0.0.1:8777 adresinde açılır

Yalnızca bu bilgisayardan erişilir; demolar ve videolar internete gönderilmez. İnternetteki bir sayfa
(ör. Vercel) bu programı ancak kullanıcı /izin sayfasında onaylarsa kullanabilir.
"""

from __future__ import annotations

import argparse
import http.client
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import prosettings, recorder
from .access import AllowedSites, permission_page
from .config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, ConfigError, build_config, load_config
from .jobs import JobQueue
from .library import Library
from .parser import DemoError
from .takes import ToolError, check_encoder, ffmpeg_tools, list_takes, record_fps

IDLE_SECONDS = 600  # arka planda açılan program, sayfa bu kadar süre açık değilse kapanır
STATIC = Path(__file__).with_name("static")
PORT = 8777
VERSION = 5  # static/index.html içindeki NEEDS ile aynı olmalı; API değişince ikisi de artar
# GTX 1050 Ti'de ölçüldü: oyunun açılması ~3 dk, sonra 1 sn görüntü (120 kare) ~5,5 sn sürüyor.
STARTUP_SECONDS, SECONDS_PER_SECOND = 200, 5.5
# Sayfadan değiştirilebilen ayarlar; yollar gibi diğerleri yalnızca config.json'dadır.
EDITABLE = ("clips", "opponent_pov", "voice_mode", "hud_mode", "hud", "show_player_name", "video", "output_mode", "transition_seconds")


SCENE_TYPES = {"entry_kills": "Entry killer", "entry_attempts": "Entry denemeleri", "clutches": "Clutchlar"}


def scene_type_name(clips: dict[str, Any]) -> str:
    fewest = clips["min_round_kills"]
    return SCENE_TYPES.get(clips["scene_type"]) or ("Tüm killer" if fewest == 1 else f"{fewest}K ve üstü")


def user_config(base: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    config = json.loads(json.dumps(base))
    for key in EDITABLE:
        if key not in settings:
            continue
        if isinstance(config[key], dict) and isinstance(settings[key], dict):
            config[key].update(settings[key])
        else:
            config[key] = settings[key]
    config = build_config(config)
    clips = config["clips"]
    if max(v for k, v in clips.items() if k.endswith("_seconds")) > 60 or config["opponent_pov"]["opponent_pov_duration"] > 20:
        raise ConfigError("Süreler çok uzun: kill öncesi/sonrası en fazla 60, rakip POV'u 20 saniye olabilir.")
    if clips["pre_kill_seconds"] + clips["post_kill_seconds"] < 1:
        raise ConfigError("Kill öncesi ve sonrası süre toplamı en az 1 saniye olmalı.")
    return config


def running_version() -> int | None:
    """Program bu bilgisayarda zaten açıksa sürümü; ilk sürüm bu adresi bilmediği için 1 sayılır."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/merhaba", timeout=2) as response:
            return int(json.load(response)["version"])
    except urllib.error.HTTPError:
        return 1
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None


def create_app(base: dict[str, Any], queue: JobQueue | None = None) -> FastAPI:
    library = Library(Path(base["paths"]["work_dir"]))
    jobs = queue or JobQueue(Path(base["paths"]["output_dir"]) / "web")

    sites = AllowedSites(Path(base["paths"]["work_dir"]) / "izinli-siteler.json")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        jobs.stop()

    # app.state: programı kapatma (main bağlar) ve boşta kalma süresi
    app = FastAPI(title="CS2 Fragmovie", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    app.state.last_seen = time.monotonic()
    app.state.stop = lambda: None
    app.state.busy = jobs.busy

    @app.middleware("http")
    async def approved_sites_only(request: Request, call_next):
        app.state.last_seen = time.monotonic()
        # Açık olan başka bir web sitesi bu sunucuya komut gönderemesin.
        origin = request.headers.get("origin")
        own = not origin or urlparse(origin).netloc == request.headers.get("host")
        path = request.url.path
        # İzni yalnızca programın kendi sayfası verebilir; /api/merhaba ise izin durumunu herkese söyler.
        shared = not own and path not in ("/api/izin", "/api/kapat") and (origin in sites or path == "/api/merhaba")
        if shared and request.method == "OPTIONS":
            response = Response(status_code=204)
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
            response.headers["Access-Control-Allow-Private-Network"] = "true"
        elif not own and not shared and request.method != "GET":
            response = JSONResponse({"detail": "Bu sitenin izni yok."}, 403)
        else:
            response = await call_next(request)
        if shared:
            response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["X-Frame-Options"] = "DENY"  # izin düğmesi başka sitenin içine gömülemesin
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(DemoError)
    @app.exception_handler(ConfigError)
    @app.exception_handler(ToolError)
    async def expected_error(_: Request, exc: Exception):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(KeyError)
    async def missing(_: Request, exc: Exception):
        return JSONResponse({"detail": "Bulunamadı."}, 404)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/merhaba")
    def hello(request: Request):
        origin = request.headers.get("origin")
        own = not origin or urlparse(origin).netloc == request.headers.get("host")
        return {"version": VERSION, "allowed": own or origin in sites}

    @app.get("/izin")
    def ask_permission(site: str):
        try:
            return HTMLResponse(permission_page(site))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/izin")
    def give_permission(body: dict[str, Any] = Body()):
        try:
            sites.add(str(body["site"]))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return {}

    @app.post("/api/kapat")
    def close_program():
        if jobs.busy():
            raise HTTPException(409, "Kayıt sürüyor.")
        app.state.stop()
        return {}

    @app.get("/api/status")
    def status():
        def check(action) -> str:
            try:
                action()
                return ""
            except ToolError as exc:
                return str(exc)

        def check_paths() -> None:
            # CS2 ve HLAE bu yolları konsol komutu olarak alıyor; ASCII dışı harfler denenmedi.
            for path in (base["paths"]["work_dir"], base["paths"]["hlae_exe"]):
                if not path.isascii():
                    raise ToolError(f"Klasör yolunda Türkçe ya da özel harf var, kayıt çalışmayabilir: {path}\n"
                                    "Programı C:\\fragmovie gibi bir klasöre taşı.")

        return {
            "problems": [p for p in (
                check(check_paths),
                check(lambda: recorder._find_cs2(base)),
                check(lambda: recorder._find_hlae(base)),
                check(lambda: check_encoder(ffmpeg_tools(base)[0], base["video"])),
            ) if p],
            "settings": {k: base[k] for k in EDITABLE},
        }  # fmt: skip

    @app.post("/api/prosettings")
    def pro_settings(body: dict[str, Any] = Body()):
        """prosettings.net linkindeki oyuncunun ayarları; tarayıcı o siteyi kendisi okuyamaz."""
        return prosettings.fetch(str(body.get("url") or ""))

    @app.get("/api/demos")
    def demos():
        return library.list_demos()

    @app.put("/api/demos")
    async def upload(name: str, request: Request):
        target, stem = library.upload_target(name)
        try:
            with target.open("wb") as out:
                async for chunk in request.stream():
                    await run_in_threadpool(out.write, chunk)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return {"id": await run_in_threadpool(library.add, target, stem)}

    @app.delete("/api/demos/{demo_id}")
    def delete_demo(demo_id: str):
        if jobs.uses_demo(demo_id):
            raise HTTPException(409, "Bu demo şu an bir klipte kullanılıyor.")
        library.delete(demo_id)
        return {}

    @app.get("/api/demos/{demo_id}/players")
    def players(demo_id: str):
        return library.players(demo_id)

    def make_plan(demo_id: str, body: dict[str, Any], only: set[str] | None):
        config = user_config(base, body.get("settings") or {})
        return library.plan(demo_id, str(body["player"]), config, only), config

    @app.post("/api/demos/{demo_id}/plan")
    def plan(demo_id: str, body: dict[str, Any] = Body()):
        """Tüm sahneler ve seçilenlerle oluşacak filmin özeti."""
        everything, config = make_plan(demo_id, body, None)
        only = body.get("only")
        chosen = everything if only is None else make_plan(demo_id, body, set(map(str, only)))[0]
        takes = list_takes(chosen, library.demo_path(demo_id), config)
        missing = sum(t.seconds for t in takes if not t.video.is_file())
        return {
            "blocks": everything["blocks"],
            "warnings": chosen["warnings"],
            "chosen": [
                {"id": b["id"], "seconds": b["seconds"],
                 "povs": [s["target"]["name"] for s in b["segments"] if s["kind"] == "opponent_pov"]}
                for b in chosen["blocks"]
            ],
            "seconds": chosen["total_seconds"],
            "work_seconds": round((STARTUP_SECONDS + missing * SECONDS_PER_SECOND * record_fps(config["video"]) / 120 if missing else 0)
                                  + chosen["total_seconds"]),
        }  # fmt: skip

    @app.get("/api/jobs")
    def job_list():
        return jobs.list()

    @app.post("/api/jobs")
    def create_job(body: dict[str, Any] = Body()):
        demo_id = str(body["demo"])
        only = set(map(str, body.get("only") or []))
        chosen, config = make_plan(demo_id, body, only)
        if not chosen["blocks"]:
            raise HTTPException(400, "En az bir sahne seç.")
        job_id, folder = jobs.new_folder(f"{chosen['player']['name']}_{chosen['map']}")
        config["paths"]["output_dir"] = str(folder)
        # Plan demo klasöründe durur ki aynı sahneler yeni kliplerde tekrar kaydedilmesin.
        plan_path = library.demo_path(demo_id).with_name(f"plan-{job_id}.json")
        plan_path.write_text(json.dumps(chosen, ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "ayar.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        return jobs.submit(job_id, {
            "demo": demo_id, "plan": str(plan_path), "player": chosen["player"]["name"], "map": chosen["map"],
            "scenes": len(chosen["blocks"]), "seconds": chosen["total_seconds"], "mode": config["output_mode"],
            "type": scene_type_name(config["clips"]),
        })  # fmt: skip

    @app.post("/api/jobs/{job_id}/{action}")
    def job_action(job_id: str, action: str):
        if action == "cancel":
            jobs.cancel(job_id)
        elif action == "retry":
            jobs.retry(job_id)
        elif action == "reveal":
            if job_id not in {j["id"] for j in jobs.list()}:
                raise KeyError(job_id)
            subprocess.Popen(["explorer", str(jobs.root / job_id)])
        else:
            raise KeyError(action)
        return {}

    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str):
        try:
            jobs.delete(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {}

    @app.get("/api/jobs/{job_id}/files/{name:path}")
    def job_file(job_id: str, name: str, download: bool = False):
        path = jobs.file(job_id, name)
        return FileResponse(path, media_type="video/mp4", filename=path.name if download else None)

    return app


def idle(app: FastAPI) -> bool:
    return time.monotonic() - app.state.last_seen > IDLE_SECONDS and not app.state.busy()


def _close_when_idle(app: FastAPI) -> None:
    while not idle(app):
        if app.state.busy():
            app.state.last_seen = time.monotonic()  # süre, iş bittikten sonra başlasın
        time.sleep(15)
    app.state.stop()


def unblock_tools(base: dict[str, Any]) -> None:
    """KUR.bat çalıştırılmadan baslat.bat ile açılırsa da HLAE'nin dosyaları engelli kalmasın."""
    from .install import unblock

    hlae = Path(base["paths"]["hlae_exe"])
    if base["paths"]["hlae_exe"] and hlae.is_relative_to(PROJECT_ROOT):
        unblock(hlae.parent)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(prog="fragmovie.web", description="Yerel web arayüzünü açar.")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--background", action="store_true", help="siteden başlatma: tarayıcı açmaz, boşta kalınca kapanır")
    args = ap.parse_args()
    try:
        base = load_config(args.config)
    except ConfigError as exc:
        print(f"HATA: {exc}")
        return 1
    url = f"http://127.0.0.1:{args.port}"
    if args.port == PORT and running_version() is not None:
        print("Program zaten açık.")
        if not (args.no_browser or args.background):
            webbrowser.open(url)
        return 0
    unblock_tools(base)
    print(f"CS2 Fragmovie: {url}\nKapatmak için bu pencereyi kapat ya da Ctrl+C'ye bas.", flush=True)
    if not (args.no_browser or args.background):
        threading.Timer(1.5, webbrowser.open, [url]).start()
    app = create_app(base)
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=args.port, log_level="warning", timeout_graceful_shutdown=3))  # fmt: skip
    app.state.stop = lambda: setattr(server, "should_exit", True)
    if args.background:
        threading.Thread(target=_close_when_idle, args=(app,), daemon=True).start()
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
