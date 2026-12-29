"""config.json'ı okur, varsayılanlarla doldurur ve doğrular.

Varsayılanlar ve kurallar yalnızca config.schema.json'da durur.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "config.schema.json"
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"


class ConfigError(ValueError):
    """config.json okunamadı ya da geçersiz."""


def _fill_defaults(value: dict[str, Any], schema: dict[str, Any]) -> None:
    for key, sub in schema.get("properties", {}).items():
        if key not in value and "default" in sub:
            value[key] = copy.deepcopy(sub["default"])
        if sub.get("type") == "object" and isinstance(value.get(key), dict):
            _fill_defaults(value[key], sub)


def load_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def build_config(raw: dict[str, Any], base_dir: Path = PROJECT_ROOT) -> dict[str, Any]:
    """Ham sözlükten eksiksiz ve doğrulanmış bir yapılandırma üretir."""
    schema = load_schema()
    config = copy.deepcopy(raw)
    if isinstance(config, dict):
        _fill_defaults(config, schema)

    errors = sorted(Draft202012Validator(schema).iter_errors(config), key=lambda e: list(e.path))
    if errors:
        lines = [f"  - {'.'.join(map(str, e.path)) or '(kök)'}: {e.message}" for e in errors]
        raise ConfigError("Yapılandırma geçersiz:\n" + "\n".join(lines))

    pov = config["opponent_pov"]
    if pov["opponent_pov_tail_seconds"] > pov["opponent_pov_duration"]:
        raise ConfigError(
            "Yapılandırma geçersiz:\n  - opponent_pov.opponent_pov_tail_seconds, "
            "opponent_pov_duration'dan büyük olamaz."
        )

    paths = config["paths"]
    for key in ("cs2_exe", "hlae_exe", "work_dir", "output_dir"):
        if paths[key]:
            paths[key] = str((base_dir / paths[key]).resolve())
    if "/" in paths["ffmpeg_exe"] or "\\" in paths["ffmpeg_exe"]:  # yalnız isimse PATH'ten bulunur
        paths["ffmpeg_exe"] = str((base_dir / paths["ffmpeg_exe"]).resolve())
    if config["demo_path"]:
        config["demo_path"] = str((base_dir / config["demo_path"]).resolve())
    return config


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError(f"Yapılandırma dosyası bulunamadı: {path}") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"{path} geçerli JSON değil (satır {exc.lineno}, sütun {exc.colno}): {exc.msg}. "
            "Windows yollarında ters eğik çizgiyi çift yaz (C:\\\\...) ya da / kullan."
        ) from None
    return build_config(raw, path.resolve().parent)
