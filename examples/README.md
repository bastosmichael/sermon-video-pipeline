# Examples

Point `svid` at any media folder that has:

- **Kinetic:** `*.mp3` + matching `*.lyrics.txt`
- **Portrait:** `*.mp4` / `*.mov` + matching `*.lyrics.txt`

Example tree after a successful kinetic run:

```
Speaker/
  Title.mp3
  Title.lyrics.txt
  Title.stomp.v5.ok
  landscape/Title.mp4
  portrait/Title.mp4
  shorts/Title Part 1.mp4
  shorts/Title.manifest.json
  tiktok/Title Part 1.mp4
  tiktok/Title.manifest.json
```

Generate lyrics with [sermon-transcriber](https://github.com/bastosmichael/sermon-transcriber), then:

```bash
svid process --dir ./Speaker --mode kinetic
svid process --dir ./Speaker --mode portrait   # if you also have source video
```
