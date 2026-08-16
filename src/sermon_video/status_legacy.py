#!/usr/bin/env python3
"""Print kinetic pipeline progress for a sermon directory."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path.cwd()


def clips_ok(root: Path, stem: str, kind: str, min_b: int) -> bool:
    man = root / kind / f"{stem}.manifest.json"
    if not man.exists():
        return False
    try:
        clips = json.loads(man.read_text(encoding="utf-8")).get("clips") or []
    except Exception:
        return False
    if not clips:
        return False
    d = root / kind
    return all(
        (d / c["file"]).exists() and (d / c["file"]).stat().st_size > min_b
        for c in clips
        if c.get("file")
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=Path("."), help="Sermon folder")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()
    root = args.dir if args.dir.is_absolute() else ROOT / args.dir

    done = need = 0
    incomplete = []
    for mp3 in sorted(list(root.glob("*.mp3")) + list(root.glob("*.MP3")), key=lambda p: p.name.lower()):
        s = mp3.stem
        lyr = root / f"{s}.lyrics.txt"
        if not lyr.exists() or lyr.stat().st_size < 50:
            continue
        marker = root / f"{s}.stomp.v5.ok"
        lp = root / "landscape" / f"{s}.mp4"
        pp = root / "portrait" / f"{s}.mp4"
        ok = (
            marker.exists()
            and lp.exists()
            and lp.stat().st_size > 5_000_000
            and pp.exists()
            and pp.stat().st_size > 5_000_000
            and clips_ok(root, s, "tiktok", 3_000_000)
            and clips_ok(root, s, "shorts", 1_200_000)
        )
        if ok:
            done += 1
        else:
            need += 1
            if args.verbose:
                flags = []
                if not (lp.exists() and lp.stat().st_size > 5_000_000):
                    flags.append("landscape")
                if not (pp.exists() and pp.stat().st_size > 5_000_000):
                    flags.append("portrait")
                if not clips_ok(root, s, "tiktok", 3_000_000):
                    flags.append("tiktok")
                if not clips_ok(root, s, "shorts", 1_200_000):
                    flags.append("shorts")
                if not marker.exists():
                    flags.append("marker")
                incomplete.append((s, flags))

    def count_part_clips(kind: str) -> int:
        d = root / kind
        if not d.exists():
            return 0
        # Prefer new " Part N.mp4"; also count legacy ".clipNN.mp4" if any remain
        n = 0
        for p in d.iterdir():
            if not p.is_file() or not p.name.endswith(".mp4"):
                continue
            if p.name.endswith(".partial.mp4"):
                continue
            if " Part " in p.name or ".clip" in p.name:
                n += 1
        return n

    tt = count_part_clips("tiktok")
    sh = count_part_clips("shorts")
    land = len(list((root / "landscape").glob("*.mp4"))) if (root / "landscape").exists() else 0
    port = len(list((root / "portrait").glob("*.mp4"))) if (root / "portrait").exists() else 0

    print(f"dir:        {root}")
    print(f"complete:   {done} / {done + need}")
    print(f"remaining:  {need}")
    print(f"landscape:  {land} files")
    print(f"portrait:   {port} files")
    print(f"tiktok:     {tt} clips")
    print(f"shorts:     {sh} clips")
    if args.verbose and incomplete:
        print("\nincomplete (first 30):")
        for s, flags in incomplete[:30]:
            print(f"  - {s[:70]}  missing={','.join(flags)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
