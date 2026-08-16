"""
CLI for kinetic typography + portrait shorts/tiktoks.

Mirrors youtube-bulk-uploader / sermon-transcriber command style:
  scan | status | process | run | verify | export
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from sermon_video import __version__


def _set_state(path: Optional[str]) -> None:
    from sermon_video import kinetic as kt

    if not path:
        return
    state = Path(path).expanduser().resolve()
    kt.STATE_DIR = state
    kt.LOG_PATH = state / "kinetic.log"
    kt.PROGRESS_PATH = state / "kinetic_progress.json"
    kt.FAILED_PATH = state / "kinetic_failed.jsonl"
    state.mkdir(parents=True, exist_ok=True)


def cmd_scan(args: argparse.Namespace) -> int:
    from sermon_video import kinetic as kt
    from sermon_video import portrait as pt

    d = Path(args.dir).expanduser().resolve()
    print(f"=== scan {d} mode={args.mode} ===")
    if args.mode in ("kinetic", "all"):
        jobs = kt.discover_jobs(d)
        print(f"kinetic jobs (mp3+lyrics): {len(jobs)}")
        for j in jobs[: args.limit or 20]:
            print(f"  [kinetic] {j.name}")
        if len(jobs) > (args.limit or 20):
            print(f"  … +{len(jobs) - (args.limit or 20)} more")
    if args.mode in ("portrait", "all"):
        vids = pt.discover_videos(d)
        print(f"portrait sources (video+lyrics): {len(vids)}")
        for v in vids[: args.limit or 20]:
            print(f"  [portrait] {v.name}")
        if len(vids) > (args.limit or 20):
            print(f"  … +{len(vids) - (args.limit or 20)} more")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    # reuse legacy status for kinetic; add portrait counts
    from sermon_video import portrait as pt
    from sermon_video import status_legacy

    d = Path(args.dir).expanduser().resolve()
    # status_legacy.main expects argv
    argv = ["status", "--dir", str(d)]
    if args.verbose:
        argv.append("-v")
    old = sys.argv
    try:
        sys.argv = argv
        # status_legacy parses its own args from sys.argv in main()
        code = status_legacy.main()
    finally:
        sys.argv = old

    # portrait summary
    try:
        vids = pt.discover_videos(d)
        done = sum(
            1
            for v in vids
            if (v.parent / f"{v.stem}{pt.MARKER_SUFFIX}").exists()
        )
        print("\n=== Portrait clips ===")
        print(f"  sources  : {len(vids)}")
        print(f"  complete : {done}")
        print(f"  pending  : {len(vids) - done}")
    except Exception as e:
        print(f"(portrait status skipped: {e})")
    return int(code or 0)


def _run_module_main(module, extra_argv: List[str]) -> int:
    old = sys.argv
    try:
        sys.argv = [module.__file__ or "sermon-video"] + extra_argv
        return int(module.main() or 0)
    finally:
        sys.argv = old


def cmd_process(args: argparse.Namespace) -> int:
    """One batch pass (like ytbulk upload / sermon-tx process)."""
    d = str(Path(args.dir).expanduser().resolve())
    rc = 0
    if args.mode in ("kinetic", "all"):
        from sermon_video import kinetic as kt

        argv = ["--dir", d, "--workers", str(args.workers)]
        if args.force:
            argv.append("--force")
        if args.only:
            argv += ["--only", args.only]
        if args.limit:
            argv += ["--limit", str(args.limit)]
        if args.variants:
            argv += ["--variants", *args.variants]
        if args.preview_seconds:
            argv += ["--preview-seconds", str(args.preview_seconds)]
        if args.max_coverage_clips:
            argv.append("--max-coverage-clips")
        if args.bg_color:
            argv += ["--bg-color", args.bg_color]
        if args.font_path:
            argv += ["--font-path", args.font_path]
        rc = _run_module_main(kt, argv) or rc
    if args.mode in ("portrait", "all"):
        from sermon_video import portrait as pt

        argv = ["--dir", d, "--focus", args.focus]
        if args.force:
            argv.append("--force")
        if args.only:
            argv += ["--only", args.only]
        if args.limit:
            argv += ["--limit", str(args.limit)]
        rc = _run_module_main(pt, argv) or rc
    return rc


def cmd_run(args: argparse.Namespace) -> int:
    """
    Continuous-style batch (like ytbulk run).

    For kinetic: loops status-driven rounds via re-process until empty or max-rounds.
    For portrait: multi-pass process until no pending or max-rounds.
    """
    import time

    rounds = 0
    while rounds < args.max_rounds:
        rounds += 1
        print(f"\n===== run round {rounds}/{args.max_rounds} mode={args.mode} =====")
        rc = cmd_process(args)
        # cheap pending check
        d = Path(args.dir).expanduser().resolve()
        pending = 0
        if args.mode in ("kinetic", "all"):
            from sermon_video import kinetic as kt

            for audio in kt.discover_jobs(d):
                # use marker heuristic
                if not (audio.parent / f"{audio.stem}.stomp.v5.ok").exists():
                    pending += 1
        if args.mode in ("portrait", "all"):
            from sermon_video import portrait as pt

            for v in pt.discover_videos(d):
                if not (v.parent / f"{v.stem}{pt.MARKER_SUFFIX}").exists():
                    pending += 1
        print(f"pending after round {rounds}: {pending}")
        if pending == 0:
            print("Queue empty.")
            return 0
        if args.limit:
            break
        time.sleep(args.round_pause)
    return rc if "rc" in dir() else 0


def cmd_verify(args: argparse.Namespace) -> int:
    from sermon_video import verify as vz

    argv = ["--dir", str(Path(args.dir).expanduser().resolve())]
    if args.only:
        argv += ["--only", args.only]
    if args.marked_only:
        argv.append("--marked-only")
    return _run_module_main(vz, argv)


def cmd_export(args: argparse.Namespace) -> int:
    from sermon_video import kinetic as kt
    from sermon_video import portrait as pt

    d = Path(args.dir).expanduser().resolve()
    rows = []
    for audio in kt.discover_jobs(d):
        rows.append(
            {
                "kind": "kinetic",
                "path": str(audio),
                "stem": audio.stem,
                "complete": (audio.parent / f"{audio.stem}.stomp.v5.ok").exists(),
            }
        )
    for video in pt.discover_videos(d):
        rows.append(
            {
                "kind": "portrait",
                "path": str(video),
                "stem": video.stem,
                "complete": (video.parent / f"{video.stem}{pt.MARKER_SUFFIX}").exists(),
            }
        )
    out = Path(args.output) if args.output else None
    fh = open(out, "w", encoding="utf-8") if out else sys.stdout
    try:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    finally:
        if out:
            fh.close()
            print(f"Wrote {len(rows)} rows → {out}")
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    from sermon_video import migrate as mg

    argv = ["--dir", str(Path(args.dir).expanduser().resolve())]
    return _run_module_main(mg, argv)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sermon-video",
        description=(
            "Kinetic typography (mp3+lyrics → landscape/portrait/shorts/tiktok) "
            "and face-aware portrait clips from landscape video."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"sermon-video-pipeline v{__version__}",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "--state-dir",
        default=str(Path.cwd() / ".sermon_video"),
        help="Logs/progress directory (default: ./.sermon_video)",
    )

    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--dir", default=".", help="Media folder")
        sp.add_argument(
            "--mode",
            choices=("kinetic", "portrait", "all"),
            default="all",
            help="kinetic=mp3 typography; portrait=face-crop from video; all=both",
        )
        sp.add_argument("--only", default="", help="Substring filter")
        sp.add_argument("--limit", type=int, default=0)
        sp.add_argument("--force", action="store_true")

    s = sub.add_parser("scan", help="Discover kinetic/portrait jobs (offline)")
    add_common(s)
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("status", help="Progress report")
    s.add_argument("--dir", default=".")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("process", help="One batch pass (like ytbulk upload)")
    add_common(s)
    s.add_argument("--workers", type=int, default=1)
    s.add_argument(
        "--variants",
        nargs="+",
        choices=["landscape", "portrait", "tiktok", "shorts"],
        default=None,
    )
    s.add_argument("--preview-seconds", type=float, default=0.0)
    s.add_argument("--max-coverage-clips", action="store_true")
    s.add_argument("--bg-color", default="0,0,0")
    s.add_argument("--font-path", default="")
    s.add_argument(
        "--focus",
        choices=("inspire", "viral", "both"),
        default="both",
        help="Portrait window scoring bias",
    )
    s.set_defaults(func=cmd_process)

    s = sub.add_parser("run", help="Multi-round continuous batch (like ytbulk run)")
    add_common(s)
    s.add_argument("--workers", type=int, default=1)
    s.add_argument("--variants", nargs="+", choices=["landscape", "portrait", "tiktok", "shorts"], default=None)
    s.add_argument("--preview-seconds", type=float, default=0.0)
    s.add_argument("--max-coverage-clips", action="store_true")
    s.add_argument("--bg-color", default="0,0,0")
    s.add_argument("--font-path", default="")
    s.add_argument("--focus", choices=("inspire", "viral", "both"), default="both")
    s.add_argument("--max-rounds", type=int, default=20)
    s.add_argument("--round-pause", type=float, default=5.0)
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("verify", help="Verify portrait shorts/tiktok outputs")
    s.add_argument("--dir", default=".")
    s.add_argument("--only", default="")
    s.add_argument("--marked-only", action="store_true")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("export", help="Export job inventory as JSONL")
    s.add_argument("--dir", default=".")
    s.add_argument("-o", "--output", default=None)
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("migrate", help="Move legacy flat *.mp4 into landscape/portrait/")
    s.add_argument("--dir", default=".")
    s.set_defaults(func=cmd_migrate)

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    _set_state(args.state_dir)
    return int(args.func(args) or 0)
