# sermon-video-pipeline

[![CI](https://github.com/bastosmichael/sermon-video-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/bastosmichael/sermon-video-pipeline/actions/workflows/ci.yml)

Resumable **sermon video pipeline** CLI:

1. **Kinetic typography** — MP3 + timestamped `.lyrics.txt` → landscape / portrait / shorts / tiktok word-cloud videos  
2. **Face-aware portrait clips** — landscape source video + lyrics → YuNet-framed shorts / tiktok cuts

Sibling to [`youtube-bulk-uploader`](https://github.com/bastosmichael/youtube-bulk-uploader) and [`sermon-transcriber`](https://github.com/bastosmichael/sermon-transcriber): same `scan` / `status` / `process` / `run` / `export` style.

## Install

```bash
git clone git@github.com:bastosmichael/sermon-video-pipeline.git
cd sermon-video-pipeline
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

System requirements:

- **ffmpeg** + **ffprobe** on `PATH`
- Python **3.10+**
- OpenCV (pulled via `opencv-python-headless`) for YuNet face detection
- Optional: VideoToolbox / hardware encoders when available

Entry points:

```bash
sermon-video --help
svid --help          # short alias (like ytbulk / sermon-tx)
```

## Quick start

```bash
# Discover jobs
svid scan --dir /path/to/library

# Progress
svid status --dir /path/to/library -v

# Kinetic typography only (mp3 + lyrics)
svid process --dir /path/to/library --mode kinetic --workers 1

# Face-aware portrait shorts/tiktok from landscape video
svid process --dir /path/to/library --mode portrait --focus both

# Both modes, multi-round until empty
svid run --dir /path/to/library --mode all --max-rounds 20

# Verify portrait outputs
svid verify --dir /path/to/library
```

## What it produces

### Kinetic (`--mode kinetic`)

Given:

```
Speaker/
  Some Sermon.mp3
  Some Sermon.lyrics.txt    # [mm:ss.xx] line text
```

Writes next to the source:

| Product | Size | Length | Notes |
|---------|------|--------|-------|
| `landscape/<stem>.mp4` | 1920×1080 | full | dense word-cloud kinetic type |
| `portrait/<stem>.mp4` | 1080×1920 | full | same style, portrait |
| `tiktok/<stem> Part N.mp4` | 1080×1920 | ≤10 min | continuous high-intensity windows |
| `shorts/<stem> Part N.mp4` | 1080×1920 | **&lt;3:00** (≈179s) | continuous viral windows |
| `<stem>.stomp.v5.ok` | marker | | all four product types done |

TikTok/shorts are **single continuous audio cuts**, not multi-clip stitches.

### Portrait (`--mode portrait`)

Given landscape `Videos/*.mp4` (or any folder of `.mp4`/`.mov`) **with matching `.lyrics.txt`**:

| Product | Size | Length |
|---------|------|--------|
| `shorts/<stem> Part N.mp4` | 1080×1920 | ≤179s |
| `tiktok/<stem> Part N.mp4` | 1080×1920 | ≤600s |
| `<stem>.portrait.v1.ok` | marker | |

Speaker framing uses **YuNet** ONNX face detection (bundled under `sermon_video/models/`).

Lyrics typically come from [`sermon-transcriber`](https://github.com/bastosmichael/sermon-transcriber).

## Commands (parity with ytbulk / sermon-tx)

| Command | Analog | Purpose |
|---------|--------|---------|
| `scan` | `ytbulk scan` | Discover kinetic/portrait jobs |
| `status` | `ytbulk status` | Progress counts |
| `process` | `ytbulk upload` | One batch pass |
| `run` | `ytbulk run` | Multi-round until empty |
| `verify` | — | Probe portrait clip geometry/duration |
| `export` | `ytbulk export` | JSONL inventory |
| `migrate` | — | Move legacy flat `*.mp4` into `landscape/` / `portrait/` |

### Global flags

| Flag | Default | Meaning |
|------|---------|---------|
| `--state-dir` | `./.sermon_video` | Logs + progress JSON |

### Process / run flags

| Flag | Default | Meaning |
|------|---------|---------|
| `--dir` | `.` | Media root |
| `--mode` | `all` | `kinetic` / `portrait` / `all` |
| `--workers` | `1` | Parallel kinetic workers |
| `--variants` | all four | Kinetic: `landscape portrait tiktok shorts` |
| `--focus` | `both` | Portrait scoring: `inspire` / `viral` / `both` |
| `--only` | | Path/stem substring filter |
| `--force` | | Re-render completed jobs |
| `--limit` | `0` | Cap jobs this pass |

## Docs

- [docs/USAGE.md](docs/USAGE.md) — full command reference
- [docs/PIPELINE.md](docs/PIPELINE.md) — products, markers, face crop details

## Development

```bash
pip install -e ".[dev]"
ruff check src tests
pytest -q
```

CI: Python 3.10–3.12, ruff + pytest (no heavy render in unit tests; ffmpeg optional for CLI smoke).

## License

MIT — see [LICENSE](LICENSE).
