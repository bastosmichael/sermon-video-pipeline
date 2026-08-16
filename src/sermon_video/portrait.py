#!/usr/bin/env python3
"""
Portrait viral clips from source Videos/ (not kinetic typography).

For each Videos/*.(mp4|mov|m4v) with a matching .lyrics.txt:
  - Score continuous windows using the same intensity/controversy logic as
    the kinetic pipeline
  - Cut those windows from the source video
  - Reframe to portrait 9:16 focused on the speaker (YuNet face detection)
  - Write:
      Videos/shorts/<stem> Part N.mp4   (≤179s)
      Videos/tiktok/<stem> Part N.mp4   (≤600s)
      manifests + <stem>.portrait.v1.ok marker when both kinds are done

Usage (from repo root):
  python3 kinetic-pipeline/scripts/video_portrait_clips.py --dir Videos
  python3 kinetic-pipeline/scripts/video_portrait_clips.py --dir Videos --limit 1
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2

# Reuse kinetic intensity window selection from same package
from sermon_video import kinetic as kt  # noqa: E402

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT = Path.cwd()
SHORTS_MAX_SEC = kt.SHORTS_MAX_SEC  # 179
TIKTOK_MAX_SEC = kt.TIKTOK_MAX_SEC  # 600
OUT_W, OUT_H = 1080, 1920
MARKER_SUFFIX = ".portrait.v1.ok"
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".MP4", ".MOV", ".M4V"}

YUNET_MODEL = PACKAGE_DIR / "models" / "face_detection_yunet_2023mar.onnx"


# Extra scoring for inspiring / viral leadership moments (tech, military, purpose).
# Applied on top of kinetic intensity when --focus inspire|both.
INSPIRE_KEYWORDS: Sequence[Tuple[str, float]] = [
    (r"\b(inspire|inspiring|motivat|purpose|legacy|vision|dream)\w*\b", 3.0),
    (r"\b(lead|leader|leadership|leaders)\b", 2.2),
    (r"\b(do the hard thing|hard thing|discipline|courage|brave)\b", 3.2),
    (r"\b(never give up|don't quit|keep going|press on|resilien)\w*\b", 3.0),
    (r"\b(breakthrough|transform|innovate|build|building|ship it)\w*\b", 2.4),
    (r"\b(veteran|marine|service|serve|semper|military|deploy)\w*\b", 2.0),
    (r"\b(freedom|free|opportunity|rise up|stand up|get up)\b", 2.3),
    (r"\b(wealth|steward|generosity|give back|impact)\w*\b", 2.0),
    (r"\b(web3|blockchain|crypto|startup|cto|engineer)\w*\b", 1.4),
    (r"\b(truth|integrity|character|honor|duty)\b", 2.1),
    (r"\b(you need|you must|you've got to|listen|hear me|pay attention)\b", 1.8),
    (r"[!]{1,}", 1.0),
]


def inspire_score(text: str) -> float:
    t = text.lower()
    score = 0.0
    for pattern, weight in INSPIRE_KEYWORDS:
        hits = re.findall(pattern, t, flags=re.I)
        if hits:
            score += weight * len(hits)
    words = text.split()
    if 4 <= len(words) <= 18 and score > 1.0:
        score *= 1.2
    return score


def rescore_lines_for_focus(lines: List[kt.LyricLine], focus: str) -> List[kt.LyricLine]:
    """Bias line scores toward inspiring and/or viral punchy moments."""
    if focus not in ("inspire", "viral", "both"):
        return lines
    out: List[kt.LyricLine] = []
    for ln in lines:
        base = float(ln.score)
        insp = inspire_score(ln.text)
        if focus == "inspire":
            # Lead with inspiration; keep a little kinetic energy
            new = insp * 1.35 + base * 0.45
        elif focus == "viral":
            new = base * 1.15 + insp * 0.55
        else:  # both
            new = base * 0.75 + insp * 1.15
        out.append(
            kt.LyricLine(
                start=ln.start,
                end=ln.end,
                text=ln.text,
                topic=ln.topic,
                score=new,
            )
        )
    return out


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    line = f"{ts} {msg}"
    print(line, flush=True)
    log_path = ROOT / "tools" / "state" / "video_portrait.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def probe_video(path: Path) -> Tuple[int, int, float]:
    r = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-show_entries", "format=duration",
            "-of", "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {path}\n{r.stderr}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams") or [{}]
    w = int(streams[0].get("width") or 0)
    h = int(streams[0].get("height") or 0)
    dur = float((data.get("format") or {}).get("duration") or 0.0)
    if w <= 0 or h <= 0 or dur <= 0:
        raise RuntimeError(f"bad probe for {path}: {w}x{h} dur={dur}")
    return w, h, dur


def has_videotoolbox() -> bool:
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return False
    return "h264_videotoolbox" in (r.stdout or "")


USE_VT = has_videotoolbox()


def extract_frame(video: Path, t: float, out_jpg: Path) -> Optional[Path]:
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, t):.3f}",
            "-i", str(video),
            "-frames:v", "1",
            "-q:v", "2",
            str(out_jpg),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0 or not out_jpg.exists() or out_jpg.stat().st_size < 500:
        return None
    return out_jpg


def detect_faces(img) -> List[Tuple[float, float, float, float, float]]:
    """Return list of (x, y, w, h, score) in image pixels."""
    if not YUNET_MODEL.exists():
        return []
    h, w = img.shape[:2]
    det = cv2.FaceDetectorYN_create(str(YUNET_MODEL), "", (w, h), 0.55, 0.3, 5000)
    det.setInputSize((w, h))
    _, faces = det.detect(img)
    if faces is None or len(faces) == 0:
        return []
    out = []
    for f in faces:
        x, y, fw, fh = float(f[0]), float(f[1]), float(f[2]), float(f[3])
        score = float(f[-1]) if len(f) > 4 else 0.0
        if fw < 8 or fh < 8:
            continue
        out.append((x, y, fw, fh, score))
    return out


def speaker_focus_point(
    video: Path,
    start: float,
    end: float,
    src_w: int,
    src_h: int,
    work: Path,
) -> Tuple[float, float]:
    """
    Sample frames across the window; return (cx, cy) for speaker focus.
    Prefer largest/highest-scoring faces; fall back to upper-center.
    """
    samples = 7
    span = max(1.0, end - start)
    centers: List[Tuple[float, float, float]] = []  # cx, cy, weight
    for i in range(samples):
        t = start + span * (0.12 + 0.76 * i / max(1, samples - 1))
        jpg = work / f"face_{int(t * 10)}.jpg"
        if not extract_frame(video, t, jpg):
            continue
        img = cv2.imread(str(jpg))
        if img is None:
            continue
        faces = detect_faces(img)
        if not faces:
            continue
        # Prefer largest face (area * score)
        faces.sort(key=lambda f: f[2] * f[3] * (0.5 + f[4]), reverse=True)
        x, y, fw, fh, sc = faces[0]
        cx = x + fw / 2.0
        # Bias slightly below face center to include shoulders
        cy = y + fh * 0.85
        centers.append((cx, cy, sc * fw * fh))

    if not centers:
        return src_w * 0.5, src_h * 0.38

    # Weighted median-ish: pick center of top-weighted faces
    centers.sort(key=lambda c: c[2], reverse=True)
    top = centers[: max(1, len(centers) // 2 + 1)]
    tw = sum(c[2] for c in top) or 1.0
    cx = sum(c[0] * c[2] for c in top) / tw
    cy = sum(c[1] * c[2] for c in top) / tw
    return cx, cy


def portrait_crop_box(
    src_w: int,
    src_h: int,
    face_cx: float,
    face_cy: float,
) -> Tuple[int, int, int, int]:
    """Return (x, y, w, h) 9:16 crop inside source, focused on speaker."""
    aspect = 9.0 / 16.0
    # Prefer full height (typical landscape sermon cameras)
    crop_h = src_h
    crop_w = int(round(crop_h * aspect))
    if crop_w > src_w:
        crop_w = src_w
        crop_h = int(round(crop_w / aspect))
    if crop_w < 16 or crop_h < 16:
        return 0, 0, src_w, src_h

    # Face in upper portion of frame
    x = int(round(face_cx - crop_w / 2.0))
    y = int(round(face_cy - crop_h * 0.32))
    x = max(0, min(x, src_w - crop_w))
    y = max(0, min(y, src_h - crop_h))
    return x, y, crop_w, crop_h


def clip_name(stem: str, index: int) -> str:
    return f"{stem} Part {index}.mp4"


def clear_prior(cdir: Path, stem: str) -> None:
    for pat in (
        f"{stem}.clip*.mp4",
        f"{stem}.clip*.json",
        f"{stem} Part *.mp4",
        f"{stem} Part *.json",
        f"{stem} Part *.mp4.partial.mp4",
    ):
        for p in cdir.glob(pat):
            p.unlink(missing_ok=True)  # type: ignore[arg-type]


def encode_portrait_clip(
    video: Path,
    start: float,
    end: float,
    crop: Tuple[int, int, int, int],
    out_path: Path,
    source_pixels: int = 0,
) -> None:
    cx, cy, cw, ch = crop
    dur = max(1.0, end - start)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    partial = out_path.with_suffix(out_path.suffix + ".partial.mp4")
    if partial.exists():
        partial.unlink()

    vf = (
        f"crop={cw}:{ch}:{cx}:{cy},"
        f"scale={OUT_W}:{OUT_H}:flags=lanczos,"
        f"setsar=1"
    )
    # Low-res sources don't benefit from high bitrate (saves disk)
    if source_pixels and source_pixels < 400_000:
        vbitrate = "2M"
        crf = "23"
    elif source_pixels and source_pixels < 900_000:
        vbitrate = "3M"
        crf = "21"
    else:
        vbitrate = "5M"
        crf = "20"
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", str(video),
        "-t", f"{dur:.3f}",
        "-vf", vf,
        "-map", "0:v:0",
        "-map", "0:a:0?",
    ]
    if USE_VT:
        cmd += [
            "-c:v", "h264_videotoolbox",
            "-b:v", vbitrate,
            "-allow_sw", "1",
        ]
    else:
        cmd += [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", crf,
            "-pix_fmt", "yuv420p",
        ]
    cmd += [
        "-c:a", "aac",
        "-b:a", "192k",
        "-ac", "2",
        "-ar", "48000",
        "-movflags", "+faststart",
        str(partial),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if r.returncode != 0 or not partial.exists() or partial.stat().st_size < 50_000:
        err = (r.stderr or r.stdout or "")[-800:]
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed for {out_path.name}: {err}")
    partial.replace(out_path)


def multi_complete(cdir: Path, stem: str, kind: str, min_bytes: int, max_dur: float) -> bool:
    man = cdir / f"{stem}.manifest.json"
    if not man.exists():
        return False
    try:
        data = json.loads(man.read_text(encoding="utf-8"))
    except Exception:
        return False
    clips = data.get("clips") or []
    if not clips:
        return False
    for c in clips:
        name = c.get("file")
        if not name:
            return False
        p = cdir / Path(name).name
        if not p.exists() or p.stat().st_size < min_bytes:
            return False
        # light duration check via size only for speed; optional ffprobe
        vd = kt.probe_duration(p)
        if vd < 15.0 or vd > max_dur + 1.0:
            return False
        if kind == "shorts" and vd >= 180.0:
            return False
    return True


def render_kind(
    video: Path,
    lines: List[kt.LyricLine],
    duration: float,
    stem: str,
    kind: str,
    window_sec: float,
    max_clips: int,
    force: bool,
    work: Path,
    focus: str = "both",
) -> List[dict]:
    cdir = video.parent / kind
    cdir.mkdir(parents=True, exist_ok=True)
    min_bytes = 400_000 if kind == "shorts" else 1_000_000
    if not force and multi_complete(cdir, stem, kind, min_bytes, window_sec):
        log(f"SKIP {kind:9s} complete {stem}")
        man = cdir / f"{stem}.manifest.json"
        return json.loads(man.read_text(encoding="utf-8")).get("clips") or []

    # Prefer quality over quantity for inspire-focused cuts
    min_rel = 0.58 if focus in ("inspire", "both") else 0.52
    max_c = max_clips
    if focus == "inspire":
        max_c = min(max_clips, 6 if kind == "tiktok" else 10)

    windows = kt.select_tiktok_windows(
        lines,
        audio_duration=duration,
        window_sec=window_sec,
        max_clips=max_c,
        min_relative_score=min_rel,
        min_gap_sec=45.0 if kind == "tiktok" else 30.0,
    )
    if not windows:
        windows = [(0.0, min(window_sec, duration), 0.0)]

    # Clamp durations
    fixed: List[Tuple[float, float, float]] = []
    for s0, e0, sc in windows:
        if e0 - s0 > window_sec:
            e0 = s0 + window_sec
        e0 = min(e0, duration)
        if e0 - s0 < 20.0:
            continue
        fixed.append((s0, e0, sc))
    if not fixed:
        e0 = min(window_sec, duration)
        fixed = [(0.0, e0, 0.0)]

    src_w, src_h, _ = probe_video(video)
    clear_prior(cdir, stem)
    meta: List[dict] = []

    for i, (s0, e0, sc) in enumerate(fixed, start=1):
        name = clip_name(stem, i)
        out_path = cdir / name
        face_cx, face_cy = speaker_focus_point(video, s0, e0, src_w, src_h, work)
        crop = portrait_crop_box(src_w, src_h, face_cx, face_cy)
        log(
            f"ENC {kind:9s} {stem} Part {i} "
            f"window={s0:.1f}-{e0:.1f}s ({e0 - s0:.0f}s score={sc:.2f}) "
            f"crop={crop} face=({face_cx:.0f},{face_cy:.0f})"
        )
        encode_portrait_clip(
            video, s0, e0, crop, out_path, source_pixels=src_w * src_h
        )
        side = {
            "file": name,
            "index": i,
            "start": s0,
            "end": e0,
            "duration": e0 - s0,
            "score": sc,
            "crop": {"x": crop[0], "y": crop[1], "w": crop[2], "h": crop[3]},
            "face_focus": {"cx": face_cx, "cy": face_cy},
            "source": video.name,
            "output_size": [OUT_W, OUT_H],
            "mode": "portrait_crop_from_source",
        }
        (cdir / f"{stem} Part {i}.json").write_text(
            json.dumps(side, indent=2) + "\n", encoding="utf-8"
        )
        meta.append(side)
        log(f"OK {kind:9s} {stem} Part {i} -> {kind}/{name}")

    manifest = {
        "stem": stem,
        "kind": kind,
        "style": "portrait-speaker-crop-v1",
        "source": video.name,
        "clips": meta,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    (cdir / f"{stem}.manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    log(f"OK {kind:9s} set {stem} clips={len(meta)}")
    return meta


def find_lyrics_path(video: Path) -> Optional[Path]:
    """Locate timed .lyrics.txt beside the video or one directory up (e.g. Kyle Pope/)."""
    candidates = [
        video.parent / f"{video.stem}.lyrics.txt",
        video.parent.parent / f"{video.stem}.lyrics.txt",
    ]
    for lyr in candidates:
        if lyr.exists() and lyr.stat().st_size >= 40:
            return lyr
    return None


def discover_videos(dir_path: Path) -> List[Path]:
    """Unique source videos with lyrics; skip podcast/duplicate prefixes when possible."""
    found: List[Path] = []
    for p in sorted(dir_path.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or p.suffix not in VIDEO_EXTS:
            continue
        if ".partial" in p.name or p.name.endswith(".part") or ".ba" in p.suffixes:
            continue
        # skip incomplete downloads
        if p.name.endswith(".baFc53A3") or p.name.endswith(".mp4.part"):
            continue
        if find_lyrics_path(p) is None:
            continue
        found.append(p)

    # Prefer canonical names over podcast__/Pastor__ duplicates of same lyrics
    by_lyrics: Dict[str, Path] = {}
    for p in found:
        key = p.stem
        # normalize duplicate prefixes
        bare = re.sub(r"^(podcast__)+", "", key)
        bare = re.sub(r"^video__", "", bare)
        bare = re.sub(r"^Pastor__", "", bare)
        # also map "You Need Rebuke, Sehmish" vs dated
        score = 0
        if p.stem.startswith("podcast__"):
            score -= 10
        if p.stem.startswith("Pastor__"):
            score -= 5
        if re.match(r"^\d{2}-\d{2}-\d{2}", p.stem) or re.match(r"^\d{4}-", p.stem):
            score += 3
        score += min(5, p.stat().st_size // (50 * 1024 * 1024))
        prev = by_lyrics.get(bare)
        if prev is None:
            by_lyrics[bare] = p
            continue
        prev_score = 0
        if prev.stem.startswith("podcast__"):
            prev_score -= 10
        if prev.stem.startswith("Pastor__"):
            prev_score -= 5
        if re.match(r"^\d{2}-\d{2}-\d{2}", prev.stem) or re.match(r"^\d{4}-", prev.stem):
            prev_score += 3
        prev_score += min(5, prev.stat().st_size // (50 * 1024 * 1024))
        # Also de-dupe identical files by size+duration preference for higher res
        try:
            pw, ph, _ = probe_video(p)
            qw, qh, _ = probe_video(prev)
            score += pw * ph / 100_000
            prev_score += qw * qh / 100_000
        except Exception:
            pass
        if score > prev_score:
            by_lyrics[bare] = p

    # Second pass: drop "You Need Rebuke" if dated version exists
    stems = {p.stem: p for p in by_lyrics.values()}
    drop: List[str] = []
    for s, p in stems.items():
        if s.startswith("You Need Rebuke") and any(
            "You Need Rebuke" in o and o != s for o in stems
        ):
            drop.append(s)
    for s in drop:
        stems.pop(s, None)

    return sorted(stems.values(), key=lambda p: p.name.lower())


def process_one(video: Path, force: bool = False, focus: str = "both") -> bool:
    stem = video.stem
    dir_path = video.parent
    lyr = find_lyrics_path(video)
    marker = dir_path / f"{stem}{MARKER_SUFFIX}"
    if marker.exists() and not force:
        if multi_complete(dir_path / "shorts", stem, "shorts", 400_000, SHORTS_MAX_SEC) and multi_complete(
            dir_path / "tiktok", stem, "tiktok", 1_000_000, TIKTOK_MAX_SEC
        ):
            log(f"SKIP complete {stem}")
            return True

    if lyr is None:
        log(f"FAIL {stem}: no lyrics")
        return False
    lines = kt.parse_lyrics(lyr)
    if not lines:
        log(f"FAIL {stem}: empty lyrics")
        return False
    lines = rescore_lines_for_focus(lines, focus)

    try:
        _w, _h, duration = probe_video(video)
    except Exception as e:
        log(f"FAIL {stem}: probe {e}")
        return False

    with tempfile.TemporaryDirectory(prefix="vportrait_") as td:
        work = Path(td)
        try:
            render_kind(
                video, lines, duration, stem, "tiktok",
                TIKTOK_MAX_SEC, max_clips=8, force=force, work=work, focus=focus,
            )
            render_kind(
                video, lines, duration, stem, "shorts",
                SHORTS_MAX_SEC, max_clips=16, force=force, work=work, focus=focus,
            )
        except Exception as e:
            log(f"FAIL {stem}: {e}")
            return False

    ok = multi_complete(dir_path / "shorts", stem, "shorts", 400_000, SHORTS_MAX_SEC) and multi_complete(
        dir_path / "tiktok", stem, "tiktok", 1_000_000, TIKTOK_MAX_SEC
    )
    if ok:
        marker.write_text(
            json.dumps(
                {
                    "stem": stem,
                    "style": "portrait-speaker-crop-v1",
                    "focus": focus,
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "source": video.name,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        log(f"OK marker {stem}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=Path("."), help="Folder of landscape videos + lyrics")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="Process only N videos (0=all)")
    ap.add_argument("--only", type=str, default="", help="Substring filter on stem")
    ap.add_argument(
        "--focus",
        choices=("inspire", "viral", "both"),
        default="both",
        help="Window selection bias: inspire (leadership/purpose), viral (punchy), or both",
    )
    args = ap.parse_args()
    dir_path = args.dir.expanduser().resolve()
    if not dir_path.is_dir():
        print(f"error: not a directory: {dir_path}", file=sys.stderr)
        return 2
    if not YUNET_MODEL.exists():
        print(f"error: missing face model {YUNET_MODEL}", file=sys.stderr)
        return 2

    videos = discover_videos(dir_path)
    if args.only:
        videos = [v for v in videos if args.only.lower() in v.stem.lower()]
    if args.limit > 0:
        videos = videos[: args.limit]

    log(
        f"======== video portrait batch start n={len(videos)} "
        f"dir={dir_path} focus={args.focus} ========"
    )
    ok_n = fail_n = 0
    for i, video in enumerate(videos, start=1):
        log(f"[{i}/{len(videos)}] {video.name}")
        if process_one(video, force=args.force, focus=args.focus):
            ok_n += 1
        else:
            fail_n += 1
    log(f"======== done ok={ok_n} fail={fail_n} ========")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
