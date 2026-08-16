#!/usr/bin/env python3
"""
Verify portrait viral clip sets for a directory.

Checks for each completed marker (or each discovered video):
  - shorts + tiktok manifests exist and list files present
  - each clip is 1080x1920
  - duration within expected bounds (shorts <180s, tiktok ≤601s)
  - file size reasonable
  - crop/face_focus metadata present in sidecars

Usage:
  sermon-video verify --dir "CTO Studios"
  svid verify --dir "CTO Studios" --only "Semgrep"
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

from sermon_video.portrait import (
    MARKER_SUFFIX,
    SHORTS_MAX_SEC,
    TIKTOK_MAX_SEC,
    discover_videos,
    find_lyrics_path,
)


def probe(path: Path) -> Tuple[int, int, float]:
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
        raise RuntimeError(r.stderr[-400:] if r.stderr else "ffprobe failed")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams") or [{}]
    w = int(streams[0].get("width") or 0)
    h = int(streams[0].get("height") or 0)
    dur = float((data.get("format") or {}).get("duration") or 0.0)
    return w, h, dur


def verify_kind(
    root: Path,
    stem: str,
    kind: str,
    max_dur: float,
    min_bytes: int,
) -> List[str]:
    errs: List[str] = []
    cdir = root / kind
    man = cdir / f"{stem}.manifest.json"
    if not man.exists():
        return [f"{kind}: missing manifest"]
    try:
        data = json.loads(man.read_text(encoding="utf-8"))
    except Exception as e:
        return [f"{kind}: bad manifest ({e})"]
    clips = data.get("clips") or []
    if not clips:
        return [f"{kind}: empty clips list"]
    for c in clips:
        name = c.get("file") or ""
        p = cdir / Path(name).name
        if not p.exists():
            errs.append(f"{kind}: missing {name}")
            continue
        if p.stat().st_size < min_bytes:
            errs.append(f"{kind}: tiny file {name} ({p.stat().st_size} B)")
            continue
        try:
            w, h, dur = probe(p)
        except Exception as e:
            errs.append(f"{kind}: probe fail {name}: {e}")
            continue
        if (w, h) != (1080, 1920):
            errs.append(f"{kind}: bad size {name} {w}x{h} (want 1080x1920)")
        if dur < 15.0:
            errs.append(f"{kind}: too short {name} {dur:.1f}s")
        if dur > max_dur + 1.5:
            errs.append(f"{kind}: too long {name} {dur:.1f}s > {max_dur}")
        if kind == "shorts" and dur >= 180.0:
            errs.append(f"{kind}: shorts >=180s {name} {dur:.1f}s")
        # crop metadata
        crop = c.get("crop") or {}
        if not crop.get("w") or not crop.get("h"):
            errs.append(f"{kind}: missing crop meta {name}")
        face = c.get("face_focus") or {}
        if face.get("cx") is None or face.get("cy") is None:
            errs.append(f"{kind}: missing face_focus {name}")
    return errs


def verify_one(video: Path) -> Dict[str, Any]:
    stem = video.stem
    root = video.parent
    marker = root / f"{stem}{MARKER_SUFFIX}"
    errs: List[str] = []
    if not find_lyrics_path(video):
        errs.append("no lyrics")
    if not marker.exists():
        errs.append("missing marker")
    errs += verify_kind(root, stem, "tiktok", TIKTOK_MAX_SEC, 800_000)
    errs += verify_kind(root, stem, "shorts", SHORTS_MAX_SEC + 0.05, 350_000)
    return {
        "stem": stem,
        "ok": len(errs) == 0,
        "errors": errs,
        "marker": marker.exists(),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=Path("."), help="Folder with portrait shorts/tiktok")
    ap.add_argument("--only", type=str, default="")
    ap.add_argument("--marked-only", action="store_true", help="Only verify videos with markers")
    args = ap.parse_args()
    root = args.dir if args.dir.is_absolute() else Path.cwd() / args.dir
    videos = discover_videos(root)
    if args.only:
        videos = [v for v in videos if args.only.lower() in v.stem.lower()]
    if args.marked_only:
        videos = [v for v in videos if (root / f"{v.stem}{MARKER_SUFFIX}").exists()]

    ok_n = fail_n = pending_n = 0
    failures: List[Dict[str, Any]] = []
    for v in videos:
        marker = root / f"{v.stem}{MARKER_SUFFIX}"
        if not marker.exists() and not args.marked_only:
            pending_n += 1
            continue
        res = verify_one(v)
        if res["ok"]:
            ok_n += 1
            print(f"OK  {v.name[:90]}")
        else:
            fail_n += 1
            failures.append(res)
            print(f"FAIL {v.name[:90]}")
            for e in res["errors"]:
                print(f"     - {e}")

    print(
        f"\nsummary: ok={ok_n} fail={fail_n} pending_unmarked={pending_n} "
        f"discovered={len(videos)}"
    )
    out = root / "portrait_verify_report.json"
    out.write_text(
        json.dumps(
            {"ok": ok_n, "fail": fail_n, "pending": pending_n, "failures": failures},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"report -> {out}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
