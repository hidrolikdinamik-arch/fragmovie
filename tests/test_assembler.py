import json
import subprocess
from pathlib import Path

import pytest

from fragmovie import assembler
from fragmovie.assembler import Source, fade_frames, output_size
from fragmovie.config import build_config, load_config
from fragmovie.takes import ToolError, check_encoder, ffmpeg_tools, list_takes

SOURCE = lambda frames: Source(Path("v.mp4"), Path("a.wav"), frames)


@pytest.fixture(scope="module")
def tools():
    try:
        config = load_config()
        ffmpeg, ffprobe = ffmpeg_tools(config)
        check_encoder(ffmpeg, config["video"])
    except ToolError as exc:
        pytest.skip(f"NVENC'li FFmpeg yok: {exc}")
    return ffmpeg, ffprobe


@pytest.mark.parametrize("video, size", [
    ({"resolution": "1280x960"}, (1280, 960)),
    ({"resolution": "1280x960", "stretch_to_16_9": True}, (1920, 1080)),
    ({"resolution": "1920x1440", "stretch_to_16_9": True}, (2560, 1440)),
])
def test_output_size(video, size):
    assert output_size(build_config({"video": video})["video"]) == size


@pytest.mark.parametrize("transition, lengths, fade", [
    (0.3, (840, 300), 36), (0, (840, 300), 0), (2, (840, 300), 150), (0.3, (840,), 0),
])
def test_fade_never_exceeds_half_of_the_shortest_block(transition, lengths, fade):
    assert fade_frames([[SOURCE(n)] for n in lengths], 120, transition) == fade


def _frame_color(ffmpeg, video, second):
    raw = subprocess.run([ffmpeg, "-v", "error", "-ss", str(second), "-i", str(video), "-frames:v", "1",
                          "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    return "RGB"[max(range(3), key=raw[:3].__getitem__)]


@pytest.fixture
def recorded(tmp_path, tools):
    """İki blok, üç parça: kırmızı + yeşil (rakip POV), ardından mavi."""
    def seg(kind, start, end, slot):
        return {"kind": kind, "start_tick": start, "end_tick": end,
                "target": {"steam_id64": str(slot), "name": "a", "user_id": slot - 1, "spec_slot": slot}}

    voice = {"team": [], "enemy": []}
    plan = {"tickrate": 64, "map": "de_test", "player": {"name": "a:b", "steam_id64": "1"}, "blocks": [
        {"index": 1, "name": "round_1_1K", "voice_user_ids": voice,
         "segments": [seg("player_pov", 0, 128, 1), seg("opponent_pov", 64, 128, 2)]},
        {"index": 2, "name": "round_2_1K", "voice_user_ids": voice, "segments": [seg("player_pov", 640, 768, 1)]},
    ]}
    path = tmp_path / "mac" / "plan.json"
    path.parent.mkdir()
    path.write_text(json.dumps(plan))
    base = {"video": {"resolution": "640x360"}, "paths": {"ffmpeg_exe": tools[0], "output_dir": str(tmp_path / "out")}}
    for take, color in zip(list_takes(plan, path, build_config(base)), ("red", "lime", "blue")):
        (take.folder / "take0000").mkdir(parents=True)
        subprocess.run([tools[0], "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=640x360:r=120:d={take.seconds}",
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", str(take.video)], check=True)
        # Ses kasıtlı olarak videodan kısa.
        subprocess.run([tools[0], "-v", "error", "-f", "lavfi", "-i", f"sine=r=44100:d={take.seconds - 0.02}",
                        str(take.folder / "take0000" / "audio.wav")], check=True)
    return plan, path, base


def _streams(ffprobe, video):
    out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "stream=codec_name,pix_fmt,r_frame_rate,duration",
                          "-of", "json", str(video)], capture_output=True, text=True).stdout
    return json.loads(out)["streams"]


def test_real_fragmovie(recorded, tools):
    plan, path, base = recorded
    (film,) = assembler.assemble(plan, path, build_config(base))
    assert film.name == "a_b_de_test_mac.mp4"
    video, audio = _streams(tools[1], film)
    assert (video["codec_name"], video["pix_fmt"], video["r_frame_rate"]) == ("h264", "yuv420p", "120/1")
    assert float(video["duration"]) == pytest.approx(3 + 2 - 0.3, abs=0.02)
    assert float(audio["duration"]) == pytest.approx(float(video["duration"]), abs=0.05)
    assert [_frame_color(tools[0], film, t) for t in (1.0, 2.4, 4.0)] == ["R", "G", "B"]
    assert not list(film.parent.glob("*.part.mp4"))


def test_joined_film_has_every_frame_exactly_once(recorded, tools):
    """Parçalar yeniden kodlanmadan eklendiği için birleşim yerlerinde kare kaybı/tekrarı olmamalı."""
    plan, path, base = recorded
    for transition, frames in ((0.3, 5 * 120 - 36), (0, 5 * 120)):
        (film,) = assembler.assemble(plan, path, build_config({**base, "transition_seconds": transition}))
        out = subprocess.run([tools[1], "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pts_time",
                              "-of", "csv=p=0", str(film)], capture_output=True, text=True).stdout
        times = [float(line.strip(",")) for line in out.split()]
        assert len(times) == frames
        assert max(abs(t - i / 120) for i, t in enumerate(times)) < 0.0005
    assert not list(path.parent.glob("birlestirme-*"))


@pytest.mark.parametrize("fade, last, scale, split", [
    (36, True, (320, 180), 2), (7, True, (640, 360), 2), (36, False, (320, 180), 2),
    (36, True, (320, 180), 1), (7, False, (640, 360), 1), (0, True, (320, 180), 0),
])
def test_piece_keeps_frames_order_and_pixel_format(tmp_path, tools, fade, last, scale, split):
    """Her karenin parlaklığı kendi numarasıdır; geçişten sonra kareler sırayla ve eksiksiz gelmeli."""
    lengths = (61, 50, 97)
    sources = []
    for i, n in enumerate(lengths):
        path = tmp_path / f"{i}.mp4"
        subprocess.run([tools[0], "-v", "error", "-f", "lavfi", "-i",
                        f"nullsrc=s=320x180:r=120:d={n / 120},geq=lum='20+2*N':cb=128:cr=128,format=yuv420p",
                        "-c:v", "libx264", "-qp", "0", str(path)], check=True)
        sources.append(Source(path, path, n))
    graph = assembler.video_graph(sources[:split], sources[split:], fade, last, scale, 120)
    inputs = [arg for s in sources for arg in ("-i", str(s.video))]
    out = tmp_path / "out.mkv"
    subprocess.run([tools[0], "-v", "error", *inputs, "-filter_complex", graph, "-map", "[out]", "-r", "120",
                    "-c:v", "libx264", "-qp", "0", str(out)], check=True)
    info = subprocess.run([tools[1], "-v", "error", "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", str(out)],
                          capture_output=True, text=True).stdout.strip()
    raw = subprocess.run([tools[0], "-v", "error", "-i", str(out), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"],
                         capture_output=True).stdout
    size = scale[0] * scale[1] * 3 // 2
    luma = [raw[i] for i in range(0, len(raw), size)]
    expected = [20 + 2 * n for count in lengths[split:] for n in range(count)]
    expected = expected[: len(expected) - (0 if last else fade)]
    assert info == "yuv420p"
    assert len(luma) == len(expected)
    assert all(abs(a - b) <= 1 for a, b in zip(luma[fade:], expected[fade:]))


def test_real_individual_clips(recorded, tools):
    plan, path, base = recorded
    clips = assembler.assemble(plan, path, build_config({**base, "output_mode": "individual_clips"}))
    assert [c.name for c in clips] == ["round_1_1K.mp4", "round_2_1K.mp4"]
    assert [round(float(_streams(tools[1], c)[0]["duration"]), 1) for c in clips] == [3.0, 2.0]


def test_missing_recording_is_reported_before_encoding(recorded):
    plan, path, base = recorded
    config = build_config(base)
    list_takes(plan, path, config)[1].video.unlink()
    with pytest.raises(ToolError, match="1/3 parça"):
        assembler.assemble(plan, path, config)


@pytest.mark.parametrize("fps, blur", [(60, 1), (90, 1), (60, 2)])
def test_other_frame_rates_and_motion_blur(recorded, tools, fps, blur):
    plan, path, base = recorded
    old = list_takes(plan, path, build_config(base))[0].folder.parent
    config = build_config({**base, "video": {**base["video"], "fps": fps, "motion_blur": blur}})
    new = list_takes(plan, path, config)[0].folder.parent
    if new != old:
        old.rename(new)
    (film,) = assembler.assemble(plan, path, config)
    video, audio = _streams(tools[1], film)
    assert video["r_frame_rate"] == f"{fps}/1"
    assert float(video["duration"]) == pytest.approx(4.7, abs=0.03)
    assert float(audio["duration"]) == pytest.approx(4.7, abs=0.06)


def _whiteness(ffmpeg, video, second, top, bottom):
    """Karenin verilen yatay şeridindeki açık renkli piksel sayısı."""
    raw = subprocess.run([ffmpeg, "-v", "error", "-ss", str(second), "-i", str(video), "-frames:v", "1", "-vf",
                          f"crop=640:{bottom - top}:0:{top}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    return sum(1 for i in range(0, len(raw), 3) if raw[i + 1] > 60 and raw[i + 2] > 40 and raw[i] > 200)


def test_name_and_enemy_label(tmp_path, tools):
    """Ad her kare durur (filtreyi bozabilecek karakterlerle bile); Enemy POV 2 saniye sonra kaybolur."""
    raw = tmp_path / "v.mp4"
    subprocess.run([tools[0], "-v", "error", "-f", "lavfi", "-i", "color=black:s=640x360:r=120:d=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(raw)], check=True)

    def make(name, enemy):
        sources = [Source(raw, raw, 360, name, enemy)]
        assembler.write_captions(tmp_path, sources)
        out = tmp_path / "out.mp4"
        graph = assembler.video_graph([], sources, 0, True, (640, 360), 120)
        subprocess.run([tools[0], "-v", "error", "-y", "-i", str(raw), "-filter_complex", graph, "-map", "[out]",
                        "-c:v", "libx264", str(out)], check=True, cwd=tmp_path)
        name_band, enemy_band = (286, 306), (260, 284)
        return [[_whiteness(tools[0], out, t, *band) > 20 for t in (0.5, 1.9, 2.2)] for band in (name_band, enemy_band)]

    assert make("a:b'%{n}\\,;[x] ğş", True) == [[True] * 3, [True, True, False]]
    assert make("", False) == [[False] * 3, [False] * 3]
