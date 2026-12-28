"""Ham kayıtları FFmpeg + NVENC ile 120 FPS MP4'e çevirir.

Kullanım:
    python -m fragmovie.assembler            (config.json'daki demonun planı)
    python -m fragmovie.assembler --plan plan.json

output_mode "fragmovie" ise tek film, "individual_clips" ise blok başına bir
dosya üretir. Blok içi geçişler (rakip POV) düz kesme, bloklar arası xfade'dir.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG_PATH, ConfigError, load_config
from .recorder import default_plan_path, load_plan
from .takes import (
    Take,
    ToolError,
    check_encoder,
    encoder_args,
    ffmpeg_tools,
    is_complete,
    list_takes,
    probe_seconds,
)


@dataclass(frozen=True)
class Source:
    video: Path
    audio: Path
    frames: int


@dataclass(frozen=True)
class Job:
    output: Path
    blocks: list[list[Source]]


def output_size(video: dict[str, Any]) -> tuple[int, int]:
    width, height = map(int, video["resolution"].split("x"))
    if video["stretch_to_16_9"]:
        return (1920, 1080) if height <= 1080 else (round(height * 16 / 18) * 2, height)
    return width, height


def _frames(block: list[Source]) -> int:
    return sum(source.frames for source in block)


def fade_frames(blocks: list[list[Source]], fps: int, transition: float) -> int:
    """Geçiş süresi (kare). En kısa bloğun yarısını aşamaz."""
    if len(blocks) < 2:
        return 0
    return min(round(transition * fps), *(_frames(block) // 2 for block in blocks))


def video_graph(
    previous: list[Source], current: list[Source], fade: int, is_last: bool, size: tuple[int, int], fps: int
) -> str:
    """Tek bloğun görüntü filtresi; girişler önce previous, sonra current sırasındadır.

    Parça, önceki bloğun son `fade` karesiyle karışarak başlar ve sonraki
    bloğa bırakılacak `fade` kareden önce biter. Böylece parçalar uç uca
    eklenince geçişler tamamlanır ve hiçbir kare iki kez kodlanmaz.
    """
    lines = []
    for index, source in enumerate([*previous, *current]):
        lines.append(
            f"[{index}:v]fps={fps},scale={size[0]}:{size[1]}:flags=lanczos,setsar=1,format=yuv420p,"
            f"trim=end_frame={source.frames},setpts=PTS-STARTPTS[v{index}]"
        )

    def join(first: int, block: list[Source], start: int, end: int, label: str) -> str:
        pads = "".join(f"[v{i}]" for i in range(first, first + len(block)))
        # concat zamanı mikrosaniyeye çevirir ve sonraki fps yuvarlarken son kareyi atar.
        # Bu yüzden kareler önce sıra numarasıyla (N) damgalanır; sondaki fps yalnızca
        # setpts'in sildiği kare hızı bilgisini xfade için geri koyar.
        return (
            f"{pads}concat=n={len(block)}:v=1:a=0,settb=1/{fps},setpts=N,"
            f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,fps={fps}[{label}]"
        )

    end = _frames(current) - (0 if is_last else fade)
    if previous:
        total = _frames(previous)
        lines.append(join(0, previous, total - fade, total, "tail"))
        lines.append(join(len(previous), current, 0, end, "body"))
        lines.append(f"[tail][body]xfade=transition=fade:duration={fade / fps:.6f}:offset=0,format=yuv420p[out]")
    else:
        lines.append(join(0, current, 0, end, "out"))
    return ";\n".join(lines)


def audio_graph(blocks: list[list[Source]], fade: int, fps: int, first_input: int) -> str:
    """Tüm filmin sesi; girişler first_input'tan başlayarak parça sırasındadır."""
    lines = []
    index = 0
    for b, block in enumerate(blocks):
        pads = ""
        for source in block:
            # Ses videodan birkaç ms kısa/uzun olabilir; kayma birikmesin diye eşitlenir.
            lines.append(
                f"[{first_input + index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad,atrim=end={source.frames / fps:.6f},asetpts=PTS-STARTPTS[a{index}]"
            )
            pads += f"[a{index}]"
            index += 1
        lines.append(f"{pads}concat=n={len(block)}:v=0:a=1[b{b}]")
    if fade:
        previous = "b0"
        for b in range(1, len(blocks)):
            lines.append(f"[{previous}][b{b}]acrossfade=d={fade / fps:.6f}:c1=tri:c2=tri[x{b}]")
            previous = f"x{b}"
        lines.append(f"[{previous}]anull[out]")
    else:
        lines.append("".join(f"[b{b}]" for b in range(len(blocks))) + f"concat=n={len(blocks)}:v=0:a=1[out]")
    return ";\n".join(lines)


def _run(ffmpeg: str, args: list[str], what: str) -> None:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )  # fmt: skip
    if result.returncode != 0:
        raise ToolError(f"FFmpeg {what} oluşturamadı:\n{result.stderr.strip()[:1500]}")


def render(job: Job, config: dict[str, Any], ffmpeg: str, ffprobe: str, work: Path) -> float:
    """Blokları tek tek kodlar, sonra yeniden kodlamadan birleştirir.

    Hepsini tek FFmpeg'de açmak 18 parçada 5-6 GB bellek istiyordu; burada
    aynı anda en fazla iki blok açıktır.
    """
    video = config["video"]
    fps, size = video["fps"], output_size(video)
    fade = fade_frames(job.blocks, fps, config["transition_seconds"])
    expected = (sum(map(_frames, job.blocks)) - fade * (len(job.blocks) - 1)) / fps
    job.output.parent.mkdir(parents=True, exist_ok=True)
    partial = job.output.with_name(job.output.stem + ".part.mp4")

    with tempfile.TemporaryDirectory(prefix="birlestirme-", dir=work) as folder:
        temp = Path(folder)
        # Filtreler dosyadan okunur: uzun metin Windows komut satırı sınırına takılmasın.
        script = temp / "filter.txt"
        pieces = []
        for b, block in enumerate(job.blocks):
            previous = job.blocks[b - 1] if b and fade else []
            graph = video_graph(previous, block, fade, b == len(job.blocks) - 1, size, fps)
            script.write_text(graph, encoding="utf-8")
            inputs = [arg for s in [*previous, *block] for arg in ("-i", str(s.video))]
            piece = temp / f"{b:04d}.mp4"
            _run(ffmpeg, [*inputs, "-/filter_complex", str(script), "-map", "[out]", "-r", str(fps),
                          *encoder_args({**video, "cq": video.get("output_cq", video["cq"])}), str(piece)], f"{b + 1}. bloğu")  # fmt: skip
            pieces.append(piece)
            print(f"  blok {b + 1}/{len(job.blocks)}", flush=True)

        listing = temp / "pieces.txt"
        listing.write_text("".join(f"file '{p.name}'\n" for p in pieces), encoding="utf-8")
        script.write_text(audio_graph(job.blocks, fade, fps, first_input=1), encoding="utf-8")
        sounds = [arg for block in job.blocks for s in block for arg in ("-i", str(s.audio))]
        try:
            _run(ffmpeg, ["-f", "concat", "-i", str(listing), *sounds, "-/filter_complex", str(script),
                          "-map", "0:v", "-map", "[out]", "-c:v", "copy", "-c:a", "aac", "-b:a", "320k",
                          "-movflags", "+faststart", str(partial)], job.output.name)  # fmt: skip
        except ToolError:
            partial.unlink(missing_ok=True)
            raise

    actual = probe_seconds(ffprobe, partial)
    if abs(actual - expected) > 0.05:
        raise ToolError(f"{partial}: süre {actual:.2f} sn çıktı, {expected:.2f} sn olmalıydı.")
    partial.replace(job.output)
    return actual


def _safe_name(text: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text).strip(" .") or "oyuncu"


def plan_jobs(
    plan: dict[str, Any], takes: list[Take], config: dict[str, Any], ffprobe: str, demo_name: str
) -> list[Job]:
    fps = config["video"]["fps"]

    def source(take: Take) -> Source:
        assert take.audio is not None
        return Source(take.video, take.audio, round(probe_seconds(ffprobe, take.video) * fps))

    blocks = {
        index: [source(t) for t in group] for index, group in groupby(takes, key=lambda t: t.block_index)
    }
    out = Path(config["paths"]["output_dir"])
    player = _safe_name(plan["player"]["name"])
    if config["output_mode"] == "individual_clips":
        folder = out / f"{player}_{plan['map']}_{demo_name}"
        return [Job(folder / f"{_safe_name(b['name'])}.mp4", [blocks[b["index"]]]) for b in plan["blocks"]]
    return [Job(out / f"{player}_{plan['map']}_{demo_name}.mp4", list(blocks.values()))]


def assemble(plan: dict[str, Any], plan_path: Path, config: dict[str, Any]) -> list[Path]:
    ffmpeg, ffprobe = ffmpeg_tools(config)
    takes = list_takes(plan, plan_path, config)
    missing = [t for t in takes if not is_complete(t, ffprobe)]
    if missing:
        raise ToolError(f"{len(missing)}/{len(takes)} parça henüz kayıtlı değil. Önce fragmovie.recorder'ı çalıştır.")
    check_encoder(ffmpeg, config["video"])
    jobs = plan_jobs(plan, takes, config, ffprobe, plan_path.parent.name)
    for number, job in enumerate(jobs, start=1):
        print(f"[{number}/{len(jobs)}] {job.output.name}", flush=True)
        seconds = render(job, config, ffmpeg, ffprobe, plan_path.parent)
        print(f"  {seconds:.1f} sn, {job.output.stat().st_size / 1e6:.0f} MB -> {job.output}")
    return [job.output for job in jobs]


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(prog="fragmovie.assembler", description="Ham kayıtlardan video üretir.")
    ap.add_argument("--plan", type=Path)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = ap.parse_args(argv)
    try:
        config = load_config(args.config)
        plan_path = (args.plan or default_plan_path(config)).resolve()
        assemble(load_plan(plan_path), plan_path, config)
    except (ConfigError, ToolError) as exc:
        print(f"HATA: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
