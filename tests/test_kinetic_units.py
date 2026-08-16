"""Unit tests that do not render video or call ffmpeg."""

from pathlib import Path

from sermon_video import kinetic as kt
from sermon_video import portrait as pt


def test_constants():
    assert kt.SHORTS_MAX_SEC == 179.0
    assert kt.TIKTOK_MAX_SEC == 600.0
    assert pt.SHORTS_MAX_SEC == 179.0
    assert pt.OUT_W == 1080
    assert pt.OUT_H == 1920


def test_yunet_model_bundled():
    assert pt.YUNET_MODEL.exists(), f"missing model at {pt.YUNET_MODEL}"
    assert pt.YUNET_MODEL.stat().st_size > 50_000


def test_fonts_bundled():
    fonts = list((kt.PACKAGE_DIR / "fonts").glob("*.ttf"))
    assert len(fonts) >= 3


def test_discover_jobs_empty(tmp_path: Path):
    assert kt.discover_jobs(tmp_path) == []


SAMPLE_LYRICS = (
    "[00:01.00] Hello everyone and welcome to the message today\n"
    "[00:05.50] Second line with power and purpose for the people\n"
    "[00:12.00] Never give up and lead with courage and integrity\n"
)


def test_discover_jobs_with_mp3_and_lyrics(tmp_path: Path):
    audio = tmp_path / "Sermon.mp3"
    lyrics = tmp_path / "Sermon.lyrics.txt"
    audio.write_bytes(b"\x00" * 64)
    lyrics.write_text(SAMPLE_LYRICS, encoding="utf-8")
    assert lyrics.stat().st_size > 50
    jobs = kt.discover_jobs(tmp_path)
    assert len(jobs) == 1
    assert jobs[0].name == "Sermon.mp3"


def test_discover_jobs_skips_without_lyrics(tmp_path: Path):
    (tmp_path / "lonely.mp3").write_bytes(b"\x00" * 32)
    assert kt.discover_jobs(tmp_path) == []


def test_parse_lyrics(tmp_path: Path):
    p = tmp_path / "a.lyrics.txt"
    p.write_text(SAMPLE_LYRICS + "not a lyric line\n", encoding="utf-8")
    lines = kt.parse_lyrics(p)
    assert len(lines) >= 2
    assert lines[0].start < lines[1].start
    assert "Hello" in lines[0].text


def test_intensity_score_higher_for_strong_language():
    mild = kt.intensity_score("hello everyone welcome")
    strong = kt.intensity_score("You must repent! Judgment is coming! Power and salvation!")
    assert strong > mild


def test_inspire_score():
    assert pt.inspire_score("hello world") < pt.inspire_score(
        "Never give up! Lead with purpose and courage."
    )


def test_discover_videos(tmp_path: Path):
    vid = tmp_path / "Talk.mp4"
    lyr = tmp_path / "Talk.lyrics.txt"
    vid.write_bytes(b"\x00" * 32)
    lyr.write_text(SAMPLE_LYRICS, encoding="utf-8")
    found = pt.discover_videos(tmp_path)
    assert len(found) == 1
    assert found[0].name == "Talk.mp4"


def test_find_lyrics_path(tmp_path: Path):
    vid = tmp_path / "X.mp4"
    lyr = tmp_path / "X.lyrics.txt"
    vid.write_bytes(b"x")
    lyr.write_text(SAMPLE_LYRICS, encoding="utf-8")
    assert pt.find_lyrics_path(vid) == lyr


def test_marker_suffix():
    assert pt.MARKER_SUFFIX == ".portrait.v1.ok"
