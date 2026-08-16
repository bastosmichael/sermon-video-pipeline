# Changelog

## 1.0.0 — 2026-08-16

Initial packaging of the production kinetic + portrait sermon video pipeline.

- Kinetic typography from MP3 + `.lyrics.txt` → landscape / portrait / shorts / tiktok
- Face-aware portrait reframing via YuNet ONNX (bundled model)
- Continuous high-intensity window selection for viral clips
- CLI parity with youtube-bulk-uploader / sermon-transcriber: `scan`, `status`, `process`, `run`, `export`
- Extra commands: `verify`, `migrate`
- Resumable markers: `.stomp.v5.ok`, `.portrait.v1.ok`
- Bundled fonts + topic-color branding data
- CI on Python 3.10–3.12
