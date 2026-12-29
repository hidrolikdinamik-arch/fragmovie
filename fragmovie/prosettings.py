"""prosettings.net'teki bir oyuncu sayfasından CS2 ayarlarını okur.

Yalnızca kullanıcı link verdiğinde, yalnızca o sayfa indirilir. Sayfadaki değerler oyunun komut adlarıyla
(data-field) işaretlidir; tanınmayan ya da "Unknown" olan değer tahmin edilmez, atlananlar listesine yazılır.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from .config import build_config, load_schema
from .takes import ToolError

HOSTS = ("prosettings.net", "www.prosettings.net")
MAX_BYTES = 8_000_000

COLORS = ("Team Color", "White", "Bright White", "Light Blue", "Blue", "Purple", "Red", "Orange", "Yellow",
          "Green", "Aqua", "Pink", "Teammate Color")  # fmt: skip
YES_NO = {"yes": 1, "no": 0, "enabled": 1, "disabled": 0, "true": 1, "false": 0}
LEVELS = {"low": 0, "medium": 1, "high": 2, "very high": 3}
CROSSHAIR_WORDS = {
    "cl_crosshairstyle": {
        "dynamic cross": 0, "dynamic circle": 1, "dynamic cross (legacy)": 2, "static circle": 3, "static cross": 4,
        "static cross (shot feedback)": 5, "dot only": 6, "dynamic quad": 7, "static square": 8, "static quad": 9,
    },
    "cl_crosshair_drawoutline": {"no": 0, "yes": 1, "full": 1, "half": 2},
}  # fmt: skip
# Bunlar yoksa sayfada CS2'nin artık kullanmadığı eski nişangah değerleri vardır.
CROSSHAIR_NEEDED = ("cl_crosshairstyle", "cl_crosshair_length", "cl_crosshair_thickness", "cl_crosshair_gap",
                    "cl_crosshaircolor_r", "cl_crosshaircolor_g", "cl_crosshaircolor_b")  # fmt: skip

# sayfadaki alan -> (ayar, görünen ad, sözcük karşılıkları; None = sayı)
HUD_FIELDS: dict[str, tuple[str, str, dict[str, Any] | None]] = {
    "cl_radar_always_centered": ("radar_centered", "Radar ortalama", {"yes": True, "no": False}),
    "cl_radar_rotate": ("radar_rotate", "Radar dönmesi", {"yes": True, "no": False}),
    "cl_radar_square_with_scoreboard": ("radar_square_with_scoreboard", "Skor tablosunda kare radar", {"yes": True, "no": False}),
    "cl_radar_hud_scale": ("radar_scale", "Radar boyutu", None),
    "cl_radar_scale": ("radar_zoom", "Radar yakınlığı", None),
    "hud_scaling": ("scale", "HUD boyutu", None),
    "cl_hud_color": ("color", "HUD rengi", {name.lower(): i for i, name in enumerate(COLORS)}),
    "viewmodel_fov": ("viewmodel_fov", "Viewmodel FOV", None),
    "viewmodel_offset_x": ("viewmodel_x", "Viewmodel X", None),
    "viewmodel_offset_y": ("viewmodel_y", "Viewmodel Y", None),
    "viewmodel_offset_z": ("viewmodel_z", "Viewmodel Z", None),
    "boost_player_contrast": ("player_contrast", "Oyuncu karşıtlığı", {"enabled": True, "disabled": False}),
}  # fmt: skip
# Sayı karşılıkları oyunun kendi video_defaults_*.txt ve ayar menüsü dosyalarından.
GRAPHICS_FIELDS: dict[str, tuple[str, str, dict[str, dict[str, int]]]] = {
    "global_shadow_quality": ("Gölge kalitesi", "shadow_quality", LEVELS),
    "dynamic_shadows": ("Dinamik gölgeler", "dynamic_shadows", {"sun only": 0, "all": 1}),
    "model_texture_detail": ("Model / doku", "texture_detail", {k: v for k, v in LEVELS.items() if v < 3}),
    "texture_filtering_mode": ("Doku filtresi", "texture_filtering", {
        "bilinear": 0, "trilinear": 1, "anisotropic 2x": 2, "anisotropic 4x": 3, "anisotropic 8x": 4, "anisotropic 16x": 5}),
    "shader_detail": ("Shader", "shader_detail", {"low": 0, "high": 1}),
    "particle_detail": ("Parçacık", "particle_detail", LEVELS),
    "ambient_occlusion": ("Ambient occlusion", "ao_detail", {"disabled": 0, "medium": 2, "high": 3}),
    "high_dynamic_range": ("HDR", "hdr_detail", {"performance": 3, "quality": -1}),
    "fidelityfx_super_resolution": ("FSR", "fsr_detail", {
        "disabled (highest quality)": 0, "ultra quality": 1, "quality": 2, "balanced": 3, "performance": 4}),
}  # type: ignore[assignment]  # fmt: skip
ANTIALIASING = {"none": (0, 0), "cmaa2": (0, 1), "2x msaa": (2, 0), "4x msaa": (4, 0), "8x msaa": (8, 0)}


class _Page(HTMLParser):
    """<div id="cs2-settings"> içindeki <tr data-field="..."><th>..</th><td>..</td></tr> satırları."""

    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, str] = {}
        self.name = ""
        self._game = ""
        self._field = ""
        self._reading = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if re.fullmatch(r"[a-z0-9_-]+-settings", values.get("id") or ""):
            self._game = values["id"] or ""
        if tag == "tr":
            self._field = values.get("data-field") or ""
        elif tag == "td" and self._field and self._game == "cs2-settings" and self._field not in self.values:
            self._reading = "td"
            self.values[self._field] = ""
        elif tag == "h1" and not self.name:
            self._reading = "h1"

    def handle_endtag(self, tag: str) -> None:
        if tag == self._reading:
            self._reading = ""

    def handle_data(self, data: str) -> None:
        if self._reading == "td":
            self.values[self._field] += data
        elif self._reading == "h1":
            self.name += data


def player_url(text: str) -> str:
    """Kullanıcının yazdığı linkten temiz sayfa adresi; başka siteye asla gidilmez."""
    text = text.strip()
    if "://" not in text:
        text = "https://" + text
    try:
        url = urlparse(text)
        host = url.hostname
    except ValueError:
        host = None
    match = re.fullmatch(r"/players/([A-Za-z0-9_-]{1,60})/?", url.path) if host in HOSTS else None
    if not match:
        raise ToolError("prosettings.net'teki oyuncu sayfasının linkini yapıştır, örnek: https://prosettings.net/players/donk/")
    return f"https://prosettings.net/players/{match[1].lower()}/"


class _SameSite(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        target = urlparse(newurl)
        if target.scheme != "https" or target.hostname not in HOSTS:
            raise ToolError("prosettings.net başka bir siteye yönlendirdi; ayarlar alınmadı.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "cs2-fragmovie"})
    try:
        with urllib.request.build_opener(_SameSite).open(request, timeout=20) as response:
            data = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise ToolError("prosettings.net'te böyle bir oyuncu sayfası yok. Linki kontrol et.") from None
        raise ToolError(f"prosettings.net sayfayı vermedi (hata {exc.code}). Biraz sonra tekrar dene.") from None
    except OSError:
        raise ToolError("prosettings.net'e ulaşılamadı. İnternet bağlantını kontrol edip tekrar dene.") from None
    if len(data) > MAX_BYTES:
        raise ToolError("prosettings.net sayfası beklenenden büyük; ayarlar alınmadı.")
    return data.decode("utf-8", errors="replace")


def _number(text: str) -> float | None:
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)(?:\s*px)?", text.strip())
    if not match:
        return None
    value = float(match[1])
    return int(value) if value.is_integer() else value


def _within(value: float, limits: dict[str, Any]) -> float:
    return min(max(value, limits["minimum"]), limits["maximum"])


def read_settings(html: str) -> dict[str, Any]:
    page = _Page()
    page.feed(html)
    raw = {k: " ".join(v.split()) for k, v in page.values.items()}
    if not raw:
        raise ToolError("Bu sayfada CS2 ayarları bulunamadı. Oyuncunun CS2 sayfası olduğundan emin ol.")
    limits = load_schema()["properties"]["hud"]["properties"]
    applied: list[dict[str, str]] = []
    skipped: list[str] = []
    # Oyuncunun ekranı: duvar arkası görünmez, radar ve HUD açıktır.
    hud: dict[str, Any] = {"xray": False, "radar": True, "radar_square": False, "crosshair_code": "", "crosshair": {}}
    video: dict[str, Any] = {"graphics": {}}

    def used(label: str, value: str) -> None:
        applied.append({"name": label, "value": value})

    def missed(label: str, value: str) -> None:
        skipped.append(f"{label}: {value or 'yazmıyor'}")

    for field, (key, label, words) in HUD_FIELDS.items():
        text = raw.get(field, "")
        value = words.get(text.lower()) if words else _number(text)
        if value is None:
            missed(label, text)
            continue
        hud[key] = value if words else _within(value, limits[key])
        note = "" if hud[key] == value else f" (oyunun sınırı {hud[key]:g})"
        used(label, {"Yes": "Evet", "No": "Hayır"}.get(text, text) + note)

    crosshair = _crosshair(raw, limits["crosshair"]["properties"])
    if crosshair:
        hud["crosshair"] = crosshair
        used("Crosshair", f"{raw['cl_crosshairstyle']}, uzunluk {crosshair['cl_crosshair_length']:g}, "
                          f"kalınlık {crosshair['cl_crosshair_thickness']:g}, boşluk {crosshair['cl_crosshair_gap']:g}")  # fmt: skip
    else:
        skipped.append("Crosshair: sayfada CS2'nin eski biçiminde yazıyor, demodaki kendi crosshair'i kullanılacak")

    _screen(raw, video, used, missed)

    for field, (label, name, levels) in GRAPHICS_FIELDS.items():
        text = raw.get(field, "")
        if text.lower() in levels:
            video["graphics"][name] = levels[text.lower()]
            used(label, text)
        else:
            missed(label, text)
    text = raw.get("multisampling_anti-aliasing_mode", "")
    if text.lower() in ANTIALIASING:
        video["graphics"]["msaa"], video["graphics"]["cmaa"] = ANTIALIASING[text.lower()]
        used("Kenar yumuşatma", text)
    else:
        missed("Kenar yumuşatma", text)

    settings = {"hud_mode": "full_hud", "hud": hud, "video": video}
    build_config(settings)  # sınır dışı bir değer sayfaya hiç ulaşmasın
    return {"player": " ".join(page.name.split()), "settings": settings, "applied": applied, "skipped": skipped}


def _crosshair(raw: dict[str, str], limits: dict[str, Any]) -> dict[str, float]:
    result: dict[str, float] = {}
    for name, limit in limits.items():
        text = raw.get(name, "")
        value = CROSSHAIR_WORDS.get(name, YES_NO).get(text.lower())
        if value is None and name not in CROSSHAIR_WORDS:
            value = _number(text)  # type: ignore[assignment]
        if value is not None:
            result[name] = _within(value, limit)
    return result if all(name in result for name in CROSSHAIR_NEEDED) else {}


def _screen(raw: dict[str, str], video: dict[str, Any], used: Any, missed: Any) -> None:
    text = raw.get("resolution", "")
    match = re.fullmatch(r"(\d{3,5})\s*x\s*(\d{3,5})", text)
    if not match or not (640 <= int(match[1]) <= 3840 and 480 <= int(match[2]) <= 2160):
        missed("Çözünürlük", text)
        return
    width, height = int(match[1]), int(match[2])
    scaling = raw.get("scaling_mode", "")
    video["resolution"] = f"{width}x{height}"
    video["stretch_to_16_9"] = scaling.lower() == "stretched" and width * 9 != height * 16
    used("Çözünürlük", f"{width}x{height}" + (f" ({raw['aspect_ratio']})" if raw.get("aspect_ratio") else ""))
    if scaling.lower() in ("stretched", "black bars", "native"):
        used("Ölçekleme", {"stretched": "Uzatılmış", "black bars": "Siyah çubuklu", "native": "Doğal"}[scaling.lower()])
    else:
        missed("Ölçekleme", scaling)


def fetch(link: str) -> dict[str, Any]:
    url = player_url(link)
    return {**read_settings(download(url)), "url": url}
