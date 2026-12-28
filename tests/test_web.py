import bz2
import gzip
import json
import subprocess
import sys
import time
import winreg

import pytest
from fastapi.testclient import TestClient

from fragmovie import install, library, web
from fragmovie.config import PROJECT_ROOT, build_config
from fragmovie.jobs import JobQueue, read_progress
from fragmovie.parser import CS2_DEMO_MAGIC, DemoError
from fragmovie.web import create_app

DEMO = CS2_DEMO_MAGIC + b"x" * 5000
PLAN = {
    "player": {"name": "../ben", "steam_id64": "1"}, "map": "de_test", "tickrate": 64, "total_seconds": 2.0,
    "warnings": [], "blocks": [
        {"index": 1, "id": "500-1", "tick": 500, "name": "round_1_1K", "label": "1K", "round": 1, "seconds": 2.0, "kills": [],
         "death": None, "voice_user_ids": {"team": [], "enemy": []}, "segments": [
             {"kind": "player_pov", "start_tick": 400, "end_tick": 528,
              "target": {"steam_id64": "1", "name": "ben", "user_id": 0, "spec_slot": 1}}]}],
}  # fmt: skip


def worker(tmp_path, code):
    script = tmp_path / "worker.py"
    script.write_text("import sys, json, time, pathlib\ncfg = json.load(open(sys.argv[2], encoding='utf-8'))\n"
                      "out = pathlib.Path(cfg['paths']['output_dir'])\n" + code, encoding="utf-8")
    return [sys.executable, "-u", str(script)]


OK = "print('1/1 parça kaydedilecek'.encode('ascii','replace').decode())\n(out/'film.mp4').write_bytes(b'0123456789')\n"


@pytest.fixture
def make(tmp_path, monkeypatch):
    def plan(self, demo_id, player, config, only):
        self.demo_path(demo_id)
        return {**PLAN, "blocks": [b for b in PLAN["blocks"] if only is None or b["id"] in only]}

    monkeypatch.setattr(library.Library, "plan", plan)

    def build(code=OK):
        base = build_config({"paths": {"work_dir": str(tmp_path / "work"), "output_dir": str(tmp_path / "out")}})
        app = create_app(base, JobQueue(tmp_path / "out" / "web", worker(tmp_path, code)))
        return TestClient(app, base_url="http://127.0.0.1:8777")

    return build


def finish(client, state="done"):
    for _ in range(100):
        job = client.get("/api/jobs").json()[0]
        if job["state"] not in ("queued", "running"):
            assert job["state"] == state, job
            return job
        time.sleep(0.05)
    raise AssertionError("iş bitmedi")


def start(client):
    client.put("/api/demos?name=mac.dem", content=DEMO)
    return client.post("/api/jobs", json={"demo": "mac", "player": "1", "only": ["500-1"]})


@pytest.mark.parametrize("name, pack", [("a b.dem", bytes), ("a b.dem.gz", gzip.compress), ("a b.dem.bz2", bz2.compress)])
def test_upload_unpacks_and_reuses_same_demo(make, tmp_path, name, pack):
    client = make()
    for _ in range(2):
        assert client.put("/api/demos", params={"name": name}, content=pack(DEMO)).json() == {"id": "a_b"}
    other = client.put("/api/demos", params={"name": name}, content=pack(DEMO + b"y"))
    assert other.json() == {"id": "a_b_2"}
    assert (tmp_path / "work/a_b/a_b.dem").read_bytes() == DEMO
    assert sorted(d["id"] for d in client.get("/api/demos").json()) == ["a_b", "a_b_2"]
    assert not list((tmp_path / "work/_yukleme").iterdir())


@pytest.mark.parametrize("name, data", [("x.exe", DEMO), ("x.dem", b"bozuk"), ("x.dem.gz", b"bozuk"), ("", DEMO)])
def test_bad_upload_is_rejected_and_cleaned(make, tmp_path, name, data):
    response = make().put("/api/demos", params={"name": name}, content=data)
    assert response.status_code == 400 and response.json()["detail"]
    assert not [p for p in (tmp_path / "work").rglob("*") if p.is_file()]


def test_upload_name_cannot_escape():
    assert library.clean_stem("..\\..\\C:/x/../evil?.dem") == "evil"
    with pytest.raises(DemoError):
        library.clean_stem("..")


def test_other_sites_cannot_use_the_server(make):
    client = make()
    assert client.get("/api/demos", headers={"host": "kotu.example"}).status_code == 400
    assert client.post("/api/jobs", json={}, headers={"origin": "http://kotu.example"}).status_code == 403
    assert client.get("/api/demos", headers={"origin": "http://127.0.0.1:8777"}).status_code == 200


def test_job_from_start_to_download(make, tmp_path):
    client = make()
    created = start(client)
    assert created.status_code == 200, created.text
    job = finish(client)
    assert job["files"][0]["path"] == "film.mp4"
    url = f"/api/jobs/{job['id']}/files/film.mp4"
    part = client.get(url, headers={"range": "bytes=2-4"})
    assert part.status_code == 206 and part.content == b"234"
    assert "attachment" in client.get(url + "?download=true").headers["content-disposition"]
    assert client.get(f"/api/jobs/{job['id']}/files/ayar.json").status_code == 404
    assert client.get(f"/api/jobs/{job['id']}/files/%2e%2e/%2e%2e/x").status_code == 404
    client.delete(f"/api/jobs/{job['id']}")
    assert client.get("/api/jobs").json() == [] and not (tmp_path / "out/web" / job["id"]).exists()


def test_empty_selection_and_bad_settings(make):
    client = make()
    client.put("/api/demos?name=mac.dem", content=DEMO)
    body = {"demo": "mac", "player": "1"}
    assert client.post("/api/jobs", json={**body, "only": []}).status_code == 400
    for clips in ({"pre_kill_seconds": -1}, {"pre_kill_seconds": 999}, {"pre_kill_seconds": 0, "post_kill_seconds": 0}):
        assert client.post("/api/demos/mac/plan", json={**body, "settings": {"clips": clips}}).status_code == 400
    assert client.post("/api/demos/yok/plan", json=body).status_code == 404


def test_paths_cannot_be_changed_from_the_page(make, tmp_path):
    client = make()
    client.put("/api/demos?name=mac.dem", content=DEMO)
    settings = {"paths": {"ffmpeg_exe": "kotu.exe"}, "video": {"output_cq": 29}}
    job = client.post("/api/jobs", json={"demo": "mac", "player": "1", "only": ["500-1"], "settings": settings}).json()
    saved = json.loads((tmp_path / "out/web" / job["id"] / "ayar.json").read_text(encoding="utf-8"))
    assert saved["paths"]["ffmpeg_exe"] == "ffmpeg" and saved["video"]["output_cq"] == 29
    finish(client)


def test_failure_shows_the_error_and_can_be_retried(make):
    client = make("flag = out/'bir'\nif not flag.exists():\n    flag.touch(); print('HATA: CS2 acik'); print('kapat'); sys.exit(1)\n" + OK)
    start(client)
    job = finish(client, "failed")
    assert job["error"] == "CS2 acik\nkapat"
    client.post(f"/api/jobs/{job['id']}/retry")
    finish(client)


def test_running_job_can_be_cancelled_and_protects_its_demo(make):
    client = make("print('basladi'); time.sleep(60)")
    job = start(client).json()
    for _ in range(100):
        if client.get("/api/jobs").json()[0]["log"]:
            break
        time.sleep(0.05)
    assert client.delete("/api/demos/mac").status_code == 409
    assert client.delete(f"/api/jobs/{job['id']}").status_code == 409
    client.post(f"/api/jobs/{job['id']}/cancel")
    finish(client, "cancelled")
    for _ in range(100):
        if client.app and client.delete("/api/demos/mac").status_code == 200:
            return
        time.sleep(0.05)
    raise AssertionError("demo silinemedi")


def test_interrupted_job_is_marked_after_restart(tmp_path):
    folder = tmp_path / "x"
    folder.mkdir()
    (folder / "is.json").write_text(json.dumps({"id": "x", "created": 1, "state": "running", "demo": "d"}))
    (job,) = JobQueue(tmp_path).list()
    assert job["state"] == "failed" and "yarım" in job["error"]


def test_progress_lines():
    job = {"total": 0}
    seen = []
    for line in ["2/5 parça kaydedilecek (9 sn görüntü).", "CS2 açılıyor. x", "KAYIT 2/2 player_pov", "BITTI",
                 "Görüntüler kontrol ediliyor.", "[1/1] film.mp4", "blok 3/4"]:
        read_progress(job, line)
        seen.append((job["stage"], job["done"], job["total"], job.get("game_open")))
    assert seen[1] == ("CS2 açılıyor", 0, 2, True) and seen[2] == ("Kaydediliyor", 1, 2, True)
    assert seen[4][3] is False and seen[6] == ("Video hazırlanıyor", 3, 4, False)


def test_worker_dies_with_the_site(tmp_path):
    """Pencere çarpıdan kapatılınca (süreç öldürülünce) kayıt ve onun açtığı oyun ayakta kalmamalı."""
    beat = tmp_path / "nabiz"
    grandchild = f"import time, pathlib\nwhile True: pathlib.Path({str(beat)!r}).write_text(str(time.time())); time.sleep(.05)"
    worker(tmp_path, f"import subprocess\nsubprocess.Popen([sys.executable, '-c', {grandchild!r}])\ntime.sleep(60)")
    (tmp_path / "q" / "a").mkdir(parents=True)
    (tmp_path / "q" / "a" / "ayar.json").write_text(json.dumps({"paths": {"output_dir": str(tmp_path)}}))
    code = (f"import sys, time\nfrom pathlib import Path\nfrom fragmovie.jobs import JobQueue\n"
            f"q = JobQueue(Path({str(tmp_path / 'q')!r}), [sys.executable, {str(tmp_path / 'worker.py')!r}])\n"
            f"q.submit('a', {{'demo': 'd', 'plan': 'p'}})\ntime.sleep(60)")
    site = subprocess.Popen([sys.executable, "-c", code], cwd=PROJECT_ROOT)
    for _ in range(200):
        if beat.exists():
            break
        time.sleep(0.05)
    assert beat.exists()
    site.kill()
    site.wait()
    time.sleep(0.5)
    last = beat.read_text()
    time.sleep(0.4)
    assert beat.read_text() == last


def test_online_page_needs_permission_given_on_the_local_page(make):
    client, site = make(), "https://fragmovie.vercel.app"
    away, home = {"origin": site}, {"origin": "http://127.0.0.1:8777"}
    hello = client.get("/api/merhaba", headers=away)
    assert hello.json()["allowed"] is False and hello.headers["access-control-allow-origin"] == site
    assert "access-control-allow-origin" not in client.get("/api/demos", headers=away).headers
    assert client.options("/api/demos", headers=away).status_code == 403
    assert client.post("/api/izin", json={"site": site}, headers=away).status_code == 403  # kendine izin veremez

    page = client.get("/izin", params={"site": site})
    assert site in page.text and page.headers["x-frame-options"] == "DENY"
    assert client.get("/izin", params={"site": "https://x<script>"}).status_code == 400
    assert client.post("/api/izin", json={"site": site}, headers=home).status_code == 200

    for app in (client, make()):  # yeniden başlatınca da hatırlanır
        assert app.get("/api/merhaba", headers=away).json()["allowed"] is True
        assert app.get("/api/demos", headers=away).headers["access-control-allow-origin"] == site
        assert app.options("/api/demos", headers=away).status_code == 204
        assert app.post("/api/izin", json={"site": "https://kotu.example"}, headers=away).status_code == 403
    assert client.get("/api/merhaba", headers={"origin": "https://kotu.example"}).json()["allowed"] is False


def test_page_and_program_versions_match():
    page = (web.STATIC / "index.html").read_text(encoding="utf-8")
    assert f"NEEDS = {web.VERSION};" in page


def test_only_the_local_side_can_close_the_program_and_never_during_a_job(make):
    client = make("print('basladi'); time.sleep(60)")
    stopped = []
    client.app.state.stop = lambda: stopped.append(1)
    assert client.post("/api/kapat", headers={"origin": "https://kotu.example"}).status_code == 403
    job = start(client).json()
    client.app.state.last_seen -= web.IDLE_SECONDS + 1
    assert client.post("/api/kapat").status_code == 409 and not web.idle(client.app)
    client.post(f"/api/jobs/{job['id']}/cancel")
    finish(client, "cancelled")
    assert not web.idle(client.app)  # sayfa hâlâ açık
    client.app.state.last_seen -= web.IDLE_SECONDS + 1
    assert web.idle(client.app)
    assert client.post("/api/kapat").status_code == 200 and stopped


def test_install_registers_a_command_that_ignores_the_url_and_unblocks_files(tmp_path):
    scheme = "cs2fragmovie-test"
    key = rf"Software\Classes\{scheme}\shell\open\command"
    try:
        install.register(scheme)
        command = winreg.QueryValue(winreg.HKEY_CURRENT_USER, key)
        assert "pythonw.exe" in command and "start.py" in command and "%" not in command
    finally:
        install.unregister(scheme)
    with pytest.raises(FileNotFoundError):
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}")

    dll = tmp_path / "x" / "a.dll"
    dll.parent.mkdir()
    dll.write_bytes(b"veri")
    mark = f"{dll}:Zone.Identifier"
    with open(mark, "w") as out:
        out.write("[ZoneTransfer]\nZoneId=3\n")
    assert install.unblock(tmp_path) == 1 and dll.read_bytes() == b"veri"
    with pytest.raises(OSError):
        open(mark)
