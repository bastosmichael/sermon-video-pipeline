# Usage guide

CLI design mirrors [`youtube-bulk-uploader`](https://github.com/bastosmichael/youtube-bulk-uploader) (`ytbulk`) and [`sermon-transcriber`](https://github.com/bastosmichael/sermon-transcriber) (`sermon-tx`).

| ytbulk | sermon-tx | svid |
|--------|-----------|------|
| `auth` | *(local ASR)* | *(local render)* |
| `scan` | `scan` | `scan` |
| `status` | `status` | `status` |
| `upload` | `process` | `process` |
| `run` | `run` | `run` |
| `export` | `export` | `export` |
| — | — | `verify` / `migrate` |
| `--db` / `--token` | `--state-dir` | `--state-dir` |

## Install

```bash
pip install -e ".[dev]"
# system:
#   brew install ffmpeg   # macOS
#   sudo apt install ffmpeg
```

Entry points: `sermon-video` and `svid`.

## Typical workflows

### 1. Transcribe first (optional)

```bash
sermon-tx process --dir ~/sermons --model base
# writes <name>.lyrics.txt next to each media file
```

### 2. Kinetic typography from MP3 + lyrics

```bash
svid scan --dir ~/sermons --mode kinetic
svid process --dir ~/sermons --mode kinetic --workers 1
svid status --dir ~/sermons -v
```

Limit variants or preview:

```bash
svid process --dir ~/sermons --mode kinetic \
  --variants shorts tiktok \
  --only "Doug Fisher" \
  --preview-seconds 30
```

### 3. Face-aware portrait clips from landscape video

```bash
svid process --dir ~/sermons/Videos --mode portrait --focus both
svid verify --dir ~/sermons/Videos
```

Focus modes:

| `--focus` | Bias |
|-----------|------|
| `viral` | controversy / intensity (default kinetic scorer) |
| `inspire` | leadership / purpose / courage keywords |
| `both` | blend of the two |

### 4. Continuous multi-round run

```bash
svid run --dir ~/sermons --mode all --max-rounds 50 --round-pause 5
```

### 5. Export inventory

```bash
svid export --dir ~/sermons -o inventory.jsonl
```

### 6. Migrate legacy flat layout

```bash
# before: <stem>.mp4 and <stem>.portrait.mp4 next to the MP3
svid migrate --dir ~/sermons/Doug\ Fisher
# after: landscape/<stem>.mp4 , portrait/<stem>.mp4
```

## State / logs

Default state directory: `./.sermon_video`

| File | Purpose |
|------|---------|
| `kinetic.log` | Render log |
| `kinetic_progress.json` | In-flight progress |
| `kinetic_failed.jsonl` | Failed jobs |

Override with `--state-dir /path/to/state`.

## Resumability

- Kinetic jobs skip when `<stem>.stomp.v5.ok` exists (unless `--force`)
- Portrait jobs skip when `<stem>.portrait.v1.ok` exists (unless `--force`)
- Partial / mid-render files are replaced on the next successful pass

## Filters

```bash
svid process --dir ~/sermons --only "Kyle Pope" --limit 3 --force
```

## Encoding notes

- Prefers hardware encoders when available (e.g. `h264_videotoolbox` on macOS)
- Falls back to `libx264`
- Shorts are capped at **179s** so platform limits at 180s are never exceeded after frame rounding
