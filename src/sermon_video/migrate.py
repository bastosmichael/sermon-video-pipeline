#!/usr/bin/env python3
"""
Migrate legacy flat kinetic outputs into landscape/ and portrait/ subdirs.

Legacy layout (next to MP3):
  <stem>.mp4
  <stem>.portrait.mp4

New layout:
  landscape/<stem>.mp4
  portrait/<stem>.mp4
  tiktok/   (already used; left alone)
  shorts/   (created empty if missing)

Safe to re-run: keeps the larger file if both old and new exist.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path.cwd()


def move_prefer_larger(src: Path, dest: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        return "missing"
    if dest.exists():
        if src.stat().st_size > dest.stat().st_size:
            dest.unlink()
            src.rename(dest)
            return "replaced"
        src.unlink()
        return "kept_dest"
    src.rename(dest)
    return "moved"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=Path("."), help="Sermon folder")
    args = ap.parse_args()
    root = args.dir if args.dir.is_absolute() else ROOT / args.dir
    if not root.exists():
        print(f"error: {root} not found", file=sys.stderr)
        return 1

    for sub in ("landscape", "portrait", "tiktok", "shorts"):
        (root / sub).mkdir(parents=True, exist_ok=True)

    stats = {"landscape": 0, "portrait": 0, "partial_deleted": 0, "skipped": 0}

    for p in list(root.glob("*.partial.mp4")) + list(root.glob("*.mp4.partial.mp4")):
        p.unlink(missing_ok=True)
        stats["partial_deleted"] += 1

    for p in root.glob("*.mp4"):
        name = p.name
        if name.endswith(".portrait.mp4") or ".tiktok." in name:
            continue
        if name.endswith(".partial.mp4"):
            continue
        # skip if already in a subdir (glob is maxdepth 1 so ok)
        r = move_prefer_larger(p, root / "landscape" / name)
        if r in ("moved", "replaced"):
            stats["landscape"] += 1
        else:
            stats["skipped"] += 1

    for p in root.glob("*.portrait.mp4"):
        if ".partial" in p.name:
            p.unlink(missing_ok=True)
            stats["partial_deleted"] += 1
            continue
        stem = p.name[: -len(".portrait.mp4")]
        r = move_prefer_larger(p, root / "portrait" / f"{stem}.mp4")
        if r in ("moved", "replaced"):
            stats["portrait"] += 1
        else:
            stats["skipped"] += 1

    print(f"migrated landscape: {stats['landscape']}")
    print(f"migrated portrait:  {stats['portrait']}")
    print(f"partials deleted:   {stats['partial_deleted']}")
    print(f"skipped:            {stats['skipped']}")
    print(f"landscape total:    {len(list((root / 'landscape').glob('*.mp4')))}")
    print(f"portrait total:     {len(list((root / 'portrait').glob('*.mp4')))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
