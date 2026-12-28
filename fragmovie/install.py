"""Tek seferlik kurulum (CS2-Fragmovie-Kur.exe ya da KUR.bat) ve kaldırma (KALDIR.bat).

    python -m fragmovie.install
    python -m fragmovie.install --remove

Yalnızca bu kullanıcı için cs2fragmovie:// adresini kaydeder; yönetici izni istemez, Windows'la
birlikte açılan bir şey eklemez.
"""

from __future__ import annotations

import sys
import time
import urllib.error
import urllib.request
import webbrowser
import winreg
from pathlib import Path

from . import recorder
from .config import PROJECT_ROOT, ConfigError, load_config
from .start import start
from .takes import ToolError, check_encoder, ffmpeg_tools
from .web import PORT, running_version

SCHEME = "cs2fragmovie"


def unblock(folder: Path) -> int:
    """İnternetten inen dosyalardaki "engellendi" işaretini kaldırır (Özellikler > Engellemeyi Kaldır ile aynı).

    İşaret durdukça Windows, HLAE'nin kendi DLL'lerini yüklemesine izin vermiyor.
    """
    count = 0
    for path in folder.rglob("*"):
        try:
            Path(f"{path}:Zone.Identifier").unlink()
            count += 1
        except OSError:
            pass  # işaret yok
    return count


def register(scheme: str = SCHEME) -> None:
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    command = f'"{pythonw}" "{Path(__file__).with_name("start.py")}"'
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}") as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, "CS2 Fragmovie")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}\shell\open\command") as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, command)


def unregister(scheme: str = SCHEME) -> None:
    for sub in (r"\shell\open\command", r"\shell\open", r"\shell", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}{sub}")
        except FileNotFoundError:
            pass


def remove_shortcut() -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as key:
            (Path(winreg.QueryValueEx(key, "Desktop")[0]) / "CS2 Fragmovie.lnk").unlink(missing_ok=True)
    except OSError:
        pass


def smart_app_control_on() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as key:
            return winreg.QueryValueEx(key, "VerifiedAndReputablePolicyState")[0] == 1
    except OSError:
        return False


def stop_running() -> bool:
    """Açık kalmış eski program varsa kapatır; kapatamazsa False."""
    if running_version() is None:
        return True
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/kapat", method="POST")
        urllib.request.urlopen(request, timeout=5).close()
    except (urllib.error.URLError, OSError):
        return False
    for _ in range(20):
        if running_version() is None:
            return True
        time.sleep(0.5)
    return False


def problems(config: dict) -> list[str]:
    found = []
    if not str(PROJECT_ROOT).isascii():
        found.append(f"Klasör yolunda Türkçe ya da özel harf var: {PROJECT_ROOT}\n"
                     "C:\\CS2-Fragmovie gibi bir klasöre kur.")
    for check in (
        lambda: recorder._find_cs2(config),
        lambda: recorder._find_hlae(config),
        lambda: check_encoder(ffmpeg_tools(config)[0], config["video"]),
    ):
        try:
            check()
        except ToolError as exc:
            found.append(str(exc))
    if smart_app_control_on():
        found.append("Windows Akıllı Uygulama Denetimi (Smart App Control) açık. İmzasız olduğu için HLAE'yi "
                     "engelleyebilir; kayıt başlamazsa sebebi büyük ihtimalle budur.")
    return found


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    if "--remove" in sys.argv[1:]:
        stop_running()
        unregister()
        remove_shortcut()
        print("Kaldırıldı. Bu klasörü silebilirsin; videoların output klasöründe, önce onları al.")
        return 0

    print("CS2 Fragmovie kuruluyor...\n", flush=True)
    if not stop_running():
        print("HATA: Programın eskisi hâlâ açık ya da kayıt yapıyor. Siyah pencereyi kapatıp kurulumu yeniden aç.")
        return 1
    print(f"[tamam] Engellenen dosyalar açıldı ({unblock(PROJECT_ROOT)} dosya)", flush=True)
    register()
    print("[tamam] Siteden başlatma ayarlandı", flush=True)
    try:
        found = problems(load_config())
    except ConfigError as exc:
        found = [str(exc)]
    for text in found:
        print(f"\n[DİKKAT] {text}")
    if not found:
        print("[tamam] CS2, HLAE ve ekran kartı hazır")

    start()
    for _ in range(60):
        if running_version() is not None:
            webbrowser.open(f"http://127.0.0.1:{PORT}")
            print("\nKurulum bitti, program açık. Bu pencereyi kapatabilirsin.\n"
                  "Siteye dönüp demonu yükle. Sonraki seferde sitedeki \"Programı başlat\" düğmesi yeter.\n"
                  f"Bu klasörü silme ya da taşıma: {PROJECT_ROOT}")
            return 0
        time.sleep(0.5)
    print(f"\nHATA: Program açılmadı. Şu dosyayı gönder: {PROJECT_ROOT / 'program.log'}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
