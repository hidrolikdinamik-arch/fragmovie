"""Dağıtım dosyalarını hazırlar:

    paket/CS2-Fragmovie-Kur.exe   sitedeki "Programı indir" düğmesinin indirdiği kurulum (GitHub Release'e)
    paket/CS2-Fragmovie.zip       aynı programın zip'i; kurulum exe'si çalışmazsa yedek
    paket/CS2-Fragmovie-git.zip   depoya yüklenecek kaynak kod; Vercel siteyi buradan yayınlar

    .venv\\Scripts\\python.exe paketle.py

Python, HLAE ve FFmpeg pakete bu bilgisayardan kopyalanır. Demolar, videolar ve kişisel
ayarlar girmez; paketin ayarları burada sıfırdan yazılır.
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

from fragmovie.config import PROJECT_ROOT, load_config
from fragmovie.takes import ffmpeg_tools

NAME = "CS2-Fragmovie"
OUT = PROJECT_ROOT / "paket"
STAGE = OUT / NAME
# Yalnızca test ve kurulum için gerekenler
UNUSED = ("pip", "pytest", "_pytest", "pluggy", "iniconfig", "pygments", "httpx", "httpcore", "certifi", "py.py")

LAUNCHER = """@echo off
chcp 65001 >nul
title CS2 Fragmovie
cd /d "%~dp0"
if not exist "arac\\python\\python.exe" (
  echo Once zip dosyasina sag tiklayip "Tumunu ayikla" de, sonra cikan klasordeki baslat.bat'i ac.
  pause
  exit /b 1
)
arac\\python\\python.exe -m fragmovie.web
pause
"""

SETUP = """@echo off
chcp 65001 >nul
title CS2 Fragmovie kurulum
cd /d "%~dp0"
if not exist "arac\\python\\python.exe" (
  echo Once zip dosyasina sag tiklayip "Tumunu ayikla" de, sonra cikan klasordeki KUR.bat'i ac.
  pause
  exit /b 1
)
arac\\python\\python.exe -m fragmovie.install {args}
pause
"""

GUIDE = """CS2 FRAGMOVIE
=============

Demodan 120 FPS fragmovie çıkarır. Her şey kendi bilgisayarında çalışır, demoların internete gitmez.

GEREKENLER
- Windows 10 veya 11 (64 bit)
- NVIDIA ekran kartı ve güncel sürücüsü (AMD/Intel ile çalışmaz)
- Steam'de kurulu Counter-Strike 2; Steam açık ve hesabın girili olsun
- Boş disk alanı: en az 20 GB önerilir
Python, HLAE ve FFmpeg paketin içinde, ayrıca bir şey kurma.

KURULUM (yalnızca bir kez)
1. Zip'e sağ tıkla > Özellikler. Altta "Engellemeyi kaldır" (Unblock) kutusu varsa işaretle, Tamam de.
2. Zip'e sağ tıkla, "Tümünü ayıkla" de. Kısa, Türkçe harf içermeyen bir klasör seç: C:\\fragmovie gibi.
3. Klasördeki KUR.bat'a çift tıkla. Eksik bir şey varsa bu pencerede yazar.
4. Tarayıcıda site açılır. Bu klasörü silme; taşırsan KUR.bat'ı yeniden çalıştır.

KULLANMA
Siteyi aç, "Programı başlat"a bas. Siyah pencere açılmaz; site 10 dakika kapalı kalınca program da kapanır.
Düğme çalışmazsa baslat.bat'a çift tıkla, o da aynı işi yapar. Kaldırmak için: KALDIR.bat
Demoyu sürükle, oyuncuyu ve sahneleri seç, "Videoyu çıkar"a bas.

İNTERNETTEKİ SİTEDEN KULLANMA
Siteyi internet adresinden de açabilirsin; videoyu yine bu program çıkarır. İlk seferde site izin ister: açılan sayfada adresi kontrol edip "İzin ver"e bas. Tarayıcı
yerel ağa erişim sorarsa ona da izin ver. Chrome ya da Edge kullan.

BİLMEN GEREKENLER
- baslat.bat ile açtıysan siyah pencere programın kendisidir, kapatırsan süren kayıt durur.
- Kayıtta CS2 kendisi açılıp kapanır. Oyun penceresini kapatma. Oyun önceden açıksa kapat.
- CS2 kayıt için "-insecure" ile açılır, çünkü HLAE oyuna eklenir. O oturumda VAC'lı sunucuya
  girilemez. Kayıt bitip oyun kapandıktan sonra oyunu her zamanki gibi Steam'den aç.
- FACEIT gibi bir anti-cheat açıksa kayıttan önce onu kapat.
- Windows "bilgisayarınızı korudu" diyebilir, çünkü dosyalar imzasız. Antivirüs de HLAE'ye
  takılabilir, çünkü HLAE oyuna DLL ekleyerek çalışır.
- Bir CS2 güncellemesinden sonra kayıt bozulursa HLAE'nin yeni sürümü gerekir:
  https://github.com/advancedfx/advancedfx/releases
  Zip'in içindekileri arac\\hlae klasörünün üstüne kopyala.

Videolar output\\web, demolar ve ham kayıtlar work klasöründedir.
"""


REPO_FILES = (".gitignore", ".vercelignore", "README.md", "baslat.bat", "config.schema.json", "paketle.py",
              "requirements.txt", "vercel.json", "vercel-build.js")  # fmt: skip
SETTINGS = {
    "$schema": "./config.schema.json",
    "opponent_pov": {"opponent_pov_max_count": 2},
    "paths": {"hlae_exe": "arac/hlae/HLAE.exe", "ffmpeg_exe": "arac/ffmpeg/ffmpeg.exe",
              "work_dir": "work", "output_dir": "output"},
}  # fmt: skip


def _ignore(*extra: str):
    return shutil.ignore_patterns("__pycache__", *extra)


def main() -> None:
    config = load_config()
    ffmpeg, ffprobe = ffmpeg_tools(config)
    if STAGE.exists():
        shutil.rmtree(STAGE)
    tools = STAGE / "arac"

    python = tools / "python"
    base = Path(sys.base_prefix)
    python.mkdir(parents=True)
    for file in [*base.glob("*.dll"), base / "python.exe", base / "pythonw.exe", base / "LICENSE.txt"]:
        shutil.copy2(file, python)
    shutil.copytree(base / "DLLs", python / "DLLs", ignore=_ignore())
    shutil.copytree(base / "Lib", python / "Lib",
                    ignore=_ignore("site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip"))  # fmt: skip
    unused = [p for n in UNUSED for p in (n, f"{n}-*.dist-info")]
    shutil.copytree(PROJECT_ROOT / ".venv/Lib/site-packages", python / "Lib/site-packages", ignore=_ignore(*unused))
    for heavy in ("pandas/tests", "pyarrow/tests", "pyarrow/include"):
        shutil.rmtree(python / "Lib/site-packages" / heavy, ignore_errors=True)
    # ._pth: bilgisayardaki başka bir Python'un paketleri ve ayarları karışmasın.
    (python / f"python{sys.version_info[0]}{sys.version_info[1]}._pth").write_text(
        "Lib\nDLLs\nLib\\site-packages\n..\\..\n", encoding="utf-8"
    )

    shutil.copytree(Path(config["paths"]["hlae_exe"]).parent, tools / "hlae", ignore=_ignore("ffmpeg.ini"))
    (tools / "ffmpeg").mkdir()
    shutil.copy2(ffmpeg, tools / "ffmpeg/ffmpeg.exe")
    shutil.copy2(ffprobe, tools / "ffmpeg/ffprobe.exe")

    shutil.copytree(PROJECT_ROOT / "fragmovie", STAGE / "fragmovie", ignore=_ignore())
    shutil.copy2(PROJECT_ROOT / "config.schema.json", STAGE)
    _write_settings(STAGE)
    (STAGE / "baslat.bat").write_text(LAUNCHER, encoding="ascii", newline="\r\n")
    (STAGE / "KUR.bat").write_text(SETUP.replace(" {args}", ""), encoding="ascii", newline="\r\n")
    (STAGE / "KALDIR.bat").write_text(SETUP.replace("{args}", "--remove"), encoding="ascii", newline="\r\n")
    (STAGE / "OKU-BENI.txt").write_text(GUIDE, encoding="utf-8-sig", newline="\r\n")
    print("Dosyalar kopyalandı.", flush=True)
    _zip(STAGE, OUT, OUT / f"{NAME}.zip")
    _installer(OUT / f"{NAME}.zip", OUT / f"{NAME}-Kur.exe")

    repo = OUT / "git"
    if repo.exists():
        shutil.rmtree(repo)
    for folder in ("fragmovie", "kurulum", "tests"):
        shutil.copytree(PROJECT_ROOT / folder, repo / folder, ignore=_ignore("site.json"))
    for name in REPO_FILES:
        shutil.copy2(PROJECT_ROOT / name, repo)
    _write_settings(repo)
    _zip(repo, repo, OUT / f"{NAME}-git.zip")


def _installer(package: Path, target: Path) -> None:
    """kurulum/Kur.cs'yi Windows'un kendi derleyicisiyle derler, sonuna program zip'ini ekler."""
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = PROJECT_ROOT / "kurulum"
    libraries = ("System.Core", "Microsoft.CSharp", "System.Drawing", "System.Windows.Forms",
                 "System.IO.Compression", "System.IO.Compression.FileSystem")  # fmt: skip
    partial = target.with_suffix(".part")
    result = subprocess.run(
        [str(compiler), "/nologo", "/target:winexe", "/optimize", f"/out:{partial}",
         f"/win32manifest:{source / 'Kur.manifest'}", *(f"/r:{name}.dll" for name in libraries), str(source / "Kur.cs")],
        capture_output=True, text=True, errors="replace",
    )  # fmt: skip
    if result.returncode:
        sys.exit("HATA: kurulum programı derlenemedi:\n" + result.stdout)
    with partial.open("ab") as out, package.open("rb") as program:
        shutil.copyfileobj(program, out, 1 << 22)
        out.write(struct.pack("<q", package.stat().st_size) + b"FRAGMOV1")
    partial.replace(target)
    print(f"Hazır: {target} ({target.stat().st_size / 1e6:.1f} MB)", flush=True)


def _write_settings(folder: Path) -> None:
    (folder / "config.json").write_text(json.dumps(SETTINGS, indent=2) + "\n", encoding="utf-8")


def _zip(folder: Path, relative_to: Path, target: Path) -> None:
    """Klasörü, içinde kişisel bilgi olmadığını denetleyip zip'ler ve siler."""
    name = os.environ["USERNAME"].lower()  # yollarda da geçer
    needles = [name.encode(), name.encode("utf-16-le")]
    leaks = [p for p in folder.rglob("*") if p.is_file() and any(n in p.read_bytes().lower() for n in needles)]
    if leaks:
        sys.exit("HATA: kullanıcı adı şu dosyalarda geçiyor:\n" + "\n".join(map(str, leaks)))
    partial = target.with_suffix(".part")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(relative_to))
    partial.replace(target)
    shutil.rmtree(folder)
    print(f"Hazır: {target} ({target.stat().st_size / 1e6:.1f} MB)", flush=True)


if __name__ == "__main__":
    main()
