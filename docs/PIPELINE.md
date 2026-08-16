# Pipeline details

## Kinetic typography (v5)

**Inputs:** audio (`.mp3` / similar) + LRC-style `.lyrics.txt` with lines like:

```
[00:12.40] Turn with me to John three sixteen
[00:18.10] For God so loved the world
```

**Renderer:** dense **word-cloud** kinetic type (STOMP-style). Words appear in speech order and pack into multi-row / multi-column clouds that fill the frame.

**Selection for shorts/tiktok:** continuous windows ranked by intensity / controversy / empowering language — **not** multi-clip stitches. Each Part N is one continuous cut.

| Constant | Value |
|----------|-------|
| `SHORTS_MAX_SEC` | 179.0 |
| `TIKTOK_MAX_SEC` | 600.0 |
| Marker | `<stem>.stomp.v5.ok` |

**Fonts (bundled, first match wins):**

- `fonts/Inter-Bold.ttf`
- `fonts/Lora-Bold.ttf`
- `fonts/CormorantGaramond-Bold.ttf`
- System Arial Black / Bold fallbacks

Override with `--font-path /path/to/font.ttf`.

**Topic colors:** optional branding JSON under `branding/` can tint scripture / warfare / gospel keywords.

## Portrait face-aware clips

**Inputs:** landscape video (`.mp4` / `.mov` / `.m4v`) + matching `.lyrics.txt`.

**Steps per source:**

1. Score continuous lyric windows (same intensity logic as kinetic, plus optional inspire keywords)
2. Cut windows with ffmpeg
3. Sample frames and run **YuNet** face detection (`models/face_detection_yunet_2023mar.onnx`)
4. Crop/reframe to 1080×1920 centered on the speaker
5. Write `shorts/` + `tiktok/` parts, manifests, and marker

| Constant | Value |
|----------|-------|
| Output | 1080×1920 |
| Marker | `<stem>.portrait.v1.ok` (`MARKER_SUFFIX`) |
| Model | OpenCV `FaceDetectorYN` + bundled ONNX |

**Manifests** include per-clip `crop` and `face_focus` metadata for QA.

## Verify

`svid verify --dir …` probes each completed set:

- 1080×1920 geometry
- duration bounds (shorts &lt;180s, tiktok ≤601s)
- non-tiny file sizes
- crop / face_focus fields present
- writes `portrait_verify_report.json` in the media directory

## Package layout

```
src/sermon_video/
  cli.py           # scan/status/process/run/verify/export/migrate
  kinetic.py       # typography renderer
  portrait.py      # face-aware portrait cuts
  verify.py
  migrate.py
  status_legacy.py
  models/*.onnx
  fonts/*.ttf
  branding/*.json
tests/             # unit + CLI smoke (no heavy render)
docs/
.github/workflows/ci.yml
```

## Upstream relationship

| Package | Role |
|---------|------|
| `sermon-transcriber` | produce `.lyrics.txt` |
| `sermon-video-pipeline` | render kinetic + portrait clips |
| `youtube-bulk-uploader` | upload `shorts/` / `tiktok/` to YouTube |
