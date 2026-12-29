"""Planın kayıt parçaları (take) ve diskteki dosyaları.

recorder.py bu klasörlere yazar, assembler.py buradan okur.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Kayıt başlangıcı/bitişi birkaç tick oynayabilir; bundan kısa kalan kayıt yarım sayılır.
MISSING_SECONDS_ALLOWED = 0.5


class ToolError(RuntimeError):
    """Dış araç (CS2, HLAE, FFmpeg) eksik ya da hata verdi."""


@dataclass(frozen=True)
class Take:
    """CS2'de tek seferde kaydedilen kesintisiz parça."""

    block_index: int
    kind: str
    start_tick: int
    end_tick: int
    seconds: float
    steam_id64: str
    name: str
    spec_slot: int
    voice_user_ids: tuple[int, ...] | None  # None = herkes
    folder: Path

    @property
    def video(self) -> Path:
        return self.folder / "video.mp4"

    @property
    def audio(self) -> Path | None:
        """HLAE sesi take0000, take0001... altına yazar; en yenisi geçerlidir."""
        found = sorted(self.folder.glob("take*/audio.wav"))
        return found[-1] if found else None


def ffmpeg_tools(config: dict[str, Any]) -> tuple[str, str]:
    ffmpeg = shutil.which(config["paths"]["ffmpeg_exe"])
    if not ffmpeg:
        raise ToolError(f"FFmpeg bulunamadı: {config['paths']['ffmpeg_exe']} (paths.ffmpeg_exe)")
    beside = Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
    ffprobe = str(beside) if beside.is_file() else shutil.which("ffprobe")
    if not ffprobe:
        raise ToolError("ffprobe ne ffmpeg'in yanında ne de PATH'te var.")
    return ffmpeg, ffprobe


def check_encoder(ffmpeg: str, video: dict[str, Any]) -> None:
    """NVENC'in bu sürücüyle açıldığını, uzun bir kayda başlamadan önce sınar."""
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=640x360:r=120:d=0.1",
         "-pix_fmt", "yuv420p", *encoder_args(video), "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )  # fmt: skip
    if result.returncode != 0:
        raise ToolError(
            f"{video['codec']} bu FFmpeg ile açılamadı: {ffmpeg}\n{result.stderr.strip()[:600]}\n"
            "Sürücü sürümüyle ilgiliyse ekran kartı sürücüsünü güncelle ya da paths.ffmpeg_exe'ye "
            "daha eski bir FFmpeg (ör. 7.1) yaz."
        )


def encoder_args(video: dict[str, Any]) -> list[str]:
    """NVENC sabit kalite ayarları; hem ham kayıtta hem son videoda kullanılır."""
    # fmt: off
    return [
        "-c:v", video["codec"], "-preset", "p5", "-rc", "vbr", "-cq", str(video["cq"]), "-b:v", "0",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
    ]
    # fmt: on


def probe_seconds(ffprobe: str, path: Path) -> float:
    """Videonun süresi; dosya yok ya da okunamıyorsa 0."""
    if not path.is_file():
        return 0.0
    result = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8",
    )  # fmt: skip
    try:
        return float(json.loads(result.stdout)["streams"][0]["duration"])
    except (ValueError, KeyError, IndexError):
        return 0.0


def record_fps(video: dict[str, Any]) -> int:
    return video["fps"] * video["motion_blur"]


def raw_dir(plan_path: Path, config: dict[str, Any]) -> Path:
    """Görüntüyü etkileyen ayarlar klasör adındadır: ayar değişince eski kayıt kullanılmaz."""
    video = config["video"]
    look = [config["hud"], video["graphics"]]
    hud = hashlib.sha1(json.dumps(look, sort_keys=True).encode()).hexdigest()[:8]
    key = "_".join(
        [video["resolution"], config["hud_mode"], f"voice-{config['voice_mode']}",
         video["codec"], f"cq{video['cq']}", f"{record_fps(video)}fps", hud]
    )  # fmt: skip
    return plan_path.parent / "raw" / key


def list_takes(plan: dict[str, Any], plan_path: Path, config: dict[str, Any]) -> list[Take]:
    root = raw_dir(plan_path, config)
    takes = []
    for block in plan["blocks"]:
        for segment in block["segments"]:
            voice: tuple[int, ...] | None
            if config["voice_mode"] == "both":
                voice = None
            elif config["voice_mode"] == "team_only":
                # Eski planlarda ses bilgisi sahnenin üzerindedir.
                voice = tuple(segment.get("voice_user_ids", block.get("voice_user_ids"))["team"])
            else:
                voice = ()
            start, end, target = segment["start_tick"], segment["end_tick"], segment["target"]
            takes.append(
                Take(
                    block_index=block["index"],
                    kind=segment["kind"],
                    start_tick=start,
                    end_tick=end,
                    seconds=(end - start) / plan["tickrate"],
                    steam_id64=target["steam_id64"],
                    name=target["name"],
                    spec_slot=target["spec_slot"],
                    voice_user_ids=voice,
                    folder=root / f"{start:07d}-{end:07d}_slot{target['spec_slot']}",
                )
            )
    return takes


def is_complete(take: Take, ffprobe: str) -> bool:
    return (
        take.audio is not None
        and probe_seconds(ffprobe, take.video) >= take.seconds - MISSING_SECONDS_ALLOWED
    )
