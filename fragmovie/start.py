"""Sitedeki "Programı başlat" düğmesinin açtığı dosya: programı penceresiz, arka planda başlatır.

Windows bunu cs2fragmovie:// adresi açılınca çalıştırır (install.py kaydeder). Adresin kendisi buraya
bilerek verilmez: herhangi bir site bu adresi açabilir, ama programı başlatmaktan fazlasını yapamaz.
"""

import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path


def start() -> None:
    root = Path(__file__).resolve().parent.parent
    # pythonw değil: onun açtığı her FFmpeg ekranda siyah pencere olarak görünürdü.
    python = Path(sys.executable).with_name("python.exe")
    with (root / "program.log").open("w", encoding="utf-8") as log:
        subprocess.Popen(
            [str(python), "-X", "utf8", "-m", "fragmovie.web", "--background"], cwd=root,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip


def open_page() -> None:
    """Masaüstü kısayolu: program hazır olunca sayfayı da açar."""
    url = "http://127.0.0.1:8777"
    for _ in range(60):
        try:
            urllib.request.urlopen(f"{url}/api/merhaba", timeout=2).close()
            break
        except OSError:
            time.sleep(0.5)
    webbrowser.open(url)


if __name__ == "__main__":
    start()
    if sys.argv[1:] == ["--open"]:
        open_page()
