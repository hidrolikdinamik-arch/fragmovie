"""Klip işlerinin kuyruğu. CS2 aynı anda tek kayıt yapabildiği için işler sırayla çalışır.

Her iş <output_dir>/web/<iş kimliği>/ klasöründedir: is.json (durum) ve videolar.
"""

from __future__ import annotations

import ctypes
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT

STATE_FILE = "is.json"
LOG_LINES = 60
ACTIVE = ("queued", "running")
_KEEP_AWAKE = 0x80000000 | 0x1 | 0x2  # ES_CONTINUOUS | SYSTEM_REQUIRED | DISPLAY_REQUIRED


class _KillOnClose:
    """Windows iş nesnesi: site hangi yolla kapanırsa kapansın içindeki süreçler de kapanır."""

    class _Limits(ctypes.Structure):
        _fields_ = [
            ("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32), ("sets", ctypes.c_size_t * 2),
            ("active", ctypes.c_uint32), ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32 * 2),
            ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4),
        ]  # fmt: skip

    def __init__(self) -> None:
        self._api = ctypes.WinDLL("kernel32", use_last_error=True)
        self._api.CreateJobObjectW.restype = ctypes.c_void_p
        self._job = ctypes.c_void_p(self._api.CreateJobObjectW(None, None))
        limits = self._Limits(flags=0x2000)  # KILL_ON_JOB_CLOSE
        if not self._api.SetInformationJobObject(self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())

    def add(self, process: subprocess.Popen[bytes]) -> None:
        self._api.AssignProcessToJobObject(self._job, ctypes.c_void_p(int(process._handle)))  # type: ignore[attr-defined]


def _kill(image_or_pid: list[str]) -> None:
    subprocess.run(["taskkill", "/T", "/F", *image_or_pid], capture_output=True)


class JobQueue:
    def __init__(self, root: Path, command: list[str] | None = None):
        self.root = root
        self.command = command or [sys.executable, "-u", "-m", "fragmovie.job"]
        self._jobs: dict[str, dict[str, Any]] = {}
        self._wake = threading.Condition()
        self._process: subprocess.Popen[bytes] | None = None
        self._children = _KillOnClose()
        root.mkdir(parents=True, exist_ok=True)
        for file in root.glob(f"*/{STATE_FILE}"):
            try:
                job = json.loads(file.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if job["state"] in ACTIVE:
                job.update(state="failed", error="Site kapatıldığı için yarım kaldı. Devam ettirebilirsin.")
            self._jobs[job["id"]] = job
        threading.Thread(target=self._loop, daemon=True).start()

    # -------------------------------------------------------------- sorgu

    def list(self) -> list[dict[str, Any]]:
        with self._wake:
            return [self._view(j) for j in sorted(self._jobs.values(), key=lambda j: j["created"], reverse=True)]

    def _view(self, job: dict[str, Any]) -> dict[str, Any]:
        folder = self.root / job["id"]
        files = [
            {"name": p.name, "path": p.relative_to(folder).as_posix(), "size": p.stat().st_size}
            for p in sorted(folder.rglob("*.mp4"), key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p.name)])
            if not p.name.endswith(".part.mp4")
        ] if job["state"] == "done" else []
        return {**job, "files": files}

    def busy(self) -> bool:
        with self._wake:
            return any(j["state"] in ACTIVE for j in self._jobs.values())

    def uses_demo(self, demo_id: str) -> bool:
        with self._wake:
            return any(j["demo"] == demo_id and j["state"] in ACTIVE for j in self._jobs.values())

    def file(self, job_id: str, name: str) -> Path:
        with self._wake:
            job = self._view(self._jobs[job_id])
        if name not in [f["path"] for f in job["files"]]:
            raise KeyError(name)
        return self.root / job_id / name

    # ------------------------------------------------------------- işlemler

    def new_folder(self, label: str) -> tuple[str, Path]:
        base = time.strftime("%Y-%m-%d_%H%M%S_") + (re.sub(r"[^\w\-]+", "_", label).strip("_")[:50] or "klip")
        job_id, number = base, 1
        while (self.root / job_id).exists():
            number += 1
            job_id = f"{base}_{number}"
        (self.root / job_id).mkdir()
        return job_id, self.root / job_id

    def submit(self, job_id: str, info: dict[str, Any]) -> dict[str, Any]:
        job = {"id": job_id, "created": time.time(), "log": [], **info}
        with self._wake:
            self._jobs[job_id] = job
            self._queue(job)
            return self._view(job)

    def _queue(self, job: dict[str, Any]) -> None:
        job.update(state="queued", stage="Sırada", done=0, total=0, error="", log=[])
        self._save(job)
        self._wake.notify_all()

    def retry(self, job_id: str) -> None:
        with self._wake:
            job = self._jobs[job_id]
            if job["state"] not in ACTIVE:
                self._queue(job)

    def cancel(self, job_id: str) -> None:
        with self._wake:
            job = self._jobs[job_id]
            if job["state"] == "queued":
                job.update(state="cancelled", stage="")
                self._save(job)
            elif job["state"] == "running":
                job["state"] = "cancelled"
                if self._process:
                    _kill(["/PID", str(self._process.pid)])
                if job.get("game_open"):
                    # Kayıt, CS2 zaten açıksa başlamaz; açık olan oyun bu işin açtığıdır.
                    _kill(["/IM", "cs2.exe"])

    def delete(self, job_id: str) -> None:
        with self._wake:
            if self._jobs[job_id]["state"] in ACTIVE:
                raise ValueError("Süren iş silinemez, önce iptal et.")
            shutil.rmtree(self.root / job_id)
            Path(self._jobs[job_id]["plan"]).unlink(missing_ok=True)
            del self._jobs[job_id]

    def stop(self) -> None:
        """Site kapanırken süren işi ve onun açtığı oyunu kapatır."""
        with self._wake:
            running = [j["id"] for j in self._jobs.values() if j["state"] == "running"]
        for job_id in running:
            self.cancel(job_id)

    # ------------------------------------------------------------- çalışma

    def _save(self, job: dict[str, Any]) -> None:
        file = self.root / job["id"] / STATE_FILE
        temp = file.with_suffix(".tmp")
        temp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        temp.replace(file)

    def _loop(self) -> None:
        while True:
            with self._wake:
                while not (waiting := [j for j in self._jobs.values() if j["state"] == "queued"]):
                    self._wake.wait()
                job = min(waiting, key=lambda j: j["created"])
                job.update(state="running", stage="Hazırlanıyor", started=time.time(), game_open=False)
                self._save(job)
            ctypes.windll.kernel32.SetThreadExecutionState(_KEEP_AWAKE)
            try:
                self._run(job)
            except Exception as exc:  # kuyruk tek bir iş yüzünden durmasın
                with self._wake:
                    job.update(state="failed", error=f"Beklenmeyen hata: {exc}")
            finally:
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            with self._wake:
                job.update(finished=time.time(), game_open=False)
                self._save(job)

    def _run(self, job: dict[str, Any]) -> None:
        folder = self.root / job["id"]
        with self._wake:
            if job["state"] != "running":
                return
            self._process = subprocess.Popen(
                [*self.command, "--config", str(folder / "ayar.json"), "--plan", job["plan"]],
                cwd=PROJECT_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )  # fmt: skip
            process = self._process
            self._children.add(process)
        errors: list[str] = []
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            with self._wake:
                job["log"] = [*job["log"], line][-LOG_LINES:]
                read_progress(job, line)
            if errors or line.startswith("HATA"):
                errors.append(line.removeprefix("HATA: "))
        code = process.wait()
        with self._wake:
            self._process = None
            if job["state"] == "cancelled":
                job["stage"] = ""
            elif code == 0:
                job.update(state="done", stage="")
            else:
                job.update(state="failed", error="\n".join(errors) or f"İşlem {code} koduyla durdu.")


def read_progress(job: dict[str, Any], line: str) -> None:
    """Kayıt ve birleştirme adımlarının ekrana yazdıklarından ilerlemeyi çıkarır."""
    if m := re.match(r"(\d+)/(\d+) parça kaydedilecek", line):
        job.update(stage="CS2 açılıyor", done=0, total=int(m[1]))
    elif line.startswith("CS2 açılıyor"):
        job["game_open"] = True
    elif line.startswith("YUKLENDI"):
        job["stage"] = "Demo yükleniyor"
    elif m := re.match(r"KAYIT (\d+)/(\d+)", line):
        job.update(stage="Kaydediliyor", done=int(m[1]) - 1, total=int(m[2]))
    elif line.startswith("BITTI"):
        job.update(stage="CS2 kapanıyor", done=job["total"])
    elif line.startswith("Görüntüler kontrol"):
        job.update(stage="Görüntü kontrol ediliyor", game_open=False)
    elif "görüntü donmuş" in line:
        job["stage"] = "Donan parçalar yenileniyor"
    elif m := re.match(r"\[(\d+)/(\d+)\]", line):
        job.update(stage="Video hazırlanıyor", done=int(m[1]) - 1, total=int(m[2]), game_open=False)
    elif (m := re.match(r"blok (\d+)/(\d+)", line)) and int(m[2]) > 1:
        job.update(done=int(m[1]), total=int(m[2]))
    elif line.startswith("UYARI"):
        job["warning"] = line.removeprefix("UYARI: ")
