# AddCaptionVideos — CapCut-style animated captions

Automated pipeline that takes any video with speech and outputs the same video
with big, bold, word-by-word animated captions: the currently spoken word
animates in perfect sync with the audio. Four animation presets: **pop**
(highlight colour + scale-up, default), **karaoke** (colour sweeps across the
word), **box** (rounded pill behind the word) and **bounce** (overshoot +
settle).

## Architecture

```
 input.mp4
    │
    ├─[1] ffmpeg ──────────► audio.wav (16 kHz mono PCM)
    │                            │
    │                       [2] faster-whisper
    │                            │  word_timestamps=True + VAD
    │                            ▼
    │                       [(0.51s–0.84s) "NEVER", (0.84s–1.02s) "GONNA", ...]
    │                            │
    │                       [3] page grouping (≤4 words, split on pauses/sentences)
    │                            │
    │                       [4] ASS generator
    │                            │  one Dialogue event per spoken word;
    │                            │  active word animated per --animation preset
    │                            ▼
    │                        subs.ass
    │                            │
    └─[5] ffmpeg -vf ass=subs.ass  (libass burn-in)
              -c:a copy            (original audio, untouched → perfect sync)
              ▼
       input_captioned.mp4
```

**Why ASS/libass instead of drawing frames in Python (MoviePy/PIL)?**
Timing lives in the subtitle file at centisecond precision and libass renders
inside ffmpeg's frame loop — 10–50× faster than Python compositing, immune to
fps/VFR drift, and the styling (stroke, shadow, scale animation) is declarative.

## Dependencies

| Package          | Role                                                            |
|------------------|-----------------------------------------------------------------|
| `faster-whisper` | Whisper STT via CTranslate2 — word timestamps, runs well on CPU |
| `imageio-ffmpeg` | Ships an ffmpeg binary (with libass) — no PATH setup needed     |

```powershell
pip install -r requirements.txt
```

A GPU is optional: pass `--device cuda` if you have CUDA + cuDNN installed.

### Font

The `fonts/` folder is passed to libass via `fontsdir`, so any `.ttf`/`.otf`
dropped there is usable without installing it system-wide.
`Montserrat-ExtraBold.ttf` is included and used by default; otherwise the
script falls back to **Arial Black**. Override with `--font "Impact"` etc.

## Usage

```powershell
# basic — auto language detection, yellow highlight, lower-third
python add_captions.py myvideo.mp4

# Spanish video, green highlight, centered, bigger model for accuracy
python add_captions.py myvideo.mp4 --language es --highlight-color green `
    --position center --model medium

# CapCut-style background pill behind the spoken word (or: karaoke / bounce)
python add_captions.py myvideo.mp4 --animation box

# inspect / hand-tweak the generated subtitles
python add_captions.py myvideo.mp4 --keep-ass

# EDIT MODE: export the transcript, fix it by hand, re-render without Whisper
python add_captions.py myvideo.mp4 --export-words words.json
#   ... edit words.json (fix text, add/remove words, tweak timings) ...
python add_captions.py myvideo.mp4 --words-json words.json   # ~seconds, encode only
```

Output defaults to `<input>_captioned.mp4`.

### Main options

| Flag                | Default  | Meaning                                          |
|---------------------|----------|--------------------------------------------------|
| `--model`           | `small`  | `tiny`/`base`/`small`/`medium`/`large-v3`        |
| `--language`        | auto     | ISO code (`en`, `es`, ...) — skip auto-detection |
| `--position`        | `lower`  | `lower` third or `center` of frame               |
| `--animation`       | `pop`    | active word: `pop`/`karaoke`/`box`/`bounce`      |
| `--highlight-color` | `yellow` | `yellow/green/cyan/orange/red/pink` or `#RRGGBB` |
| `--font-scale`      | `0.055`  | font size as fraction of video height            |
| `--max-words`       | `4`      | words per caption page                           |
| `--pop-scale`       | `115`    | active word zooms to this % (`pop`/`bounce` only)|
| `--no-uppercase`    | off      | keep original casing                             |
| `--keep-ass`        | off      | save the `.ass` subtitle file next to the output |
| `--export-words`    | —        | save the word-level transcript as editable JSON  |
| `--words-json`      | —        | skip Whisper; render from an (edited) words JSON |

## Web app (upload videos from the browser)

```powershell
python server.py            # starts http://127.0.0.1:8765 and opens the browser
python server.py --host 0.0.0.0   # also reachable from your phone on the same LAN
python server.py --port 9000 --no-browser
```

`server.py` is a FastAPI backend + static frontend (`web/`) on top of the same
pipeline — **`add_captions.py` is reused unchanged**, executed as a subprocess
per job so crashes stay isolated, Whisper's RAM is freed after every job, and
cancelling is just a process kill.

- **Drag & drop multiple videos** — each becomes a job; jobs queue up and run
  one at a time (transcription is CPU-bound, parallel jobs would thrash).
- **All CLI style options in the UI** with a live animated preview: model,
  language, device, position, animation preset (the preview approximates
  pop/karaoke/box/bounce, and options a preset ignores grey out), highlight
  color (swatches + custom picker), words per page, pop scale, font
  size/family, uppercase. The chosen preset shows as a chip on the job card
  and is reused by edited-text re-renders.
- **Live progress** parsed from the script's own stdout: stage banners,
  per-segment transcription (shown live under the progress bar), detected
  language. Encode stage shows a striped indeterminate bar.
- **Result card**: inline video player (range-request streaming, seekable),
  `Download video`, `Edit text`, `Subtitles (.ass)`, delete. Jobs persist in
  `webapp_data/jobs/<id>/` (input, output.mp4, output.ass, words.json,
  job.json) and are restored after a server restart.
- **Edit text (fix the AI transcript)**: every finished job keeps its
  word-level transcript. Click `Edit text` → each word is a small editable
  box: retype a word to fix it, type spaces inside a box to split its time
  across several words, empty a box to remove it, `+ Add words at end`
  appends words Whisper missed. `Save & re-render` re-burns the video
  **without re-transcribing** (seconds, encode-only); `Reset to AI text`
  restores the original transcript (kept as `words.orig.json`).
- Cancelling a running job kills the whole worker process tree
  (`taskkill /T` on Windows) and removes its directory.

API (all JSON): `POST /api/jobs` (multipart: `file` + option fields),
`GET /api/jobs`, `GET /api/jobs/{id}`, `DELETE /api/jobs/{id}`,
`GET /api/jobs/{id}/video|download|ass`,
`GET /api/jobs/{id}/words[?original=1]`,
`POST /api/jobs/{id}/words` (`{"words": [{start, end, text}, ...]}` →
queues an edited re-render).

> Tip: with `--model tiny`, auto-detect can mis-identify the language (it
> heard Greek in an English TTS clip) — pick the language explicitly or use
> `small`+ for real footage. `webapp_data/` grows with every kept job;
> delete jobs from the UI to reclaim space.

## How the animation works (stage 4 detail)

For a page `NEVER GONNA GIVE YOU`, the generator emits one event per word,
tiled over the page's lifetime:

```
Dialogue: 0,0:00:00.51,0:00:00.84,Caption,,0,0,0,,{\an5\pos(360,947)\fad(80,0)}{\1c&H00E0FF&\fscx100\fscy100\t(0,90,\fscx115\fscy115)}NEVER{\r} GONNA GIVE YOU
Dialogue: 0,0:00:00.84,0:00:01.02,Caption,,0,0,0,,{\an5\pos(360,947)\fad(0,0)}NEVER {\1c&H00E0FF&...}GONNA{\r} GIVE YOU
...
```

Each event starts exactly at its word's Whisper timestamp, so the animation
always lands on the spoken word. `{\r}` resets styling so the other words
stay white with the black stroke + drop shadow from the `Caption` style.

Each `--animation` preset is just a different override-tag template around
the active word (see `style_word()` / `build_ass()`; reference outputs in
`samples/anim_*.ass`):

* **pop** (shown above) — `\1c` recolour + `\t` scale 100→`pop_scale`%.
* **karaoke** — `{\1c<hl>\2c&HFFFFFF&\kf<duration-cs>}WORD{\r\k0}`: libass
  sweeps the fill from secondary (white) to primary (highlight) over the
  word's spoken duration; the trailing `\k0` closes the karaoke syllable so
  later words don't join the sweep, and already-spoken words keep `\1c<hl>`
  (they stay filled, like real karaoke).
* **box** — the text line is plain on layer 1; a second layer-0 event repeats
  the same line with every word invisible (`\alpha&HFF&`) except the active
  one, drawn as `{\alpha&H00&\1c<hl>\3c<hl>\bord<pad>\shad0}`: fill + fat
  outline merge into a rounded pill that sits exactly behind the word
  (identical line metrics on both layers).
* **bounce** — chained transforms
  `\t(0,90,\fscx130…)\t(90,220,\fscx115…)`: overshoot ~15% past
  `pop_scale`, then settle.

## Troubleshooting

* **`pip install` fails building wheels** — you're likely on a Python version
  too new for prebuilt `ctranslate2`/`av` wheels. Use Python 3.11/3.12.
* **No speech detected** — the audio may be music-only; VAD filtered it out.
* **Captions show a generic font** — put a `.ttf` in `fonts/` or pass
  `--font` with a font installed on your system.
* **Slow transcription** — use `--model tiny`/`base`, or `--device cuda`.

---

## Project status & session context (for resuming work)

_Last updated: 2026-06-11 (fourth session: animation presets added). Built
and verified end-to-end in Claude Code sessions; read this section first when
resuming._

### Current state — WORKING (CLI + web app + edit mode + animation presets)

- [add_captions.py](add_captions.py) is complete and verified on this machine
  (Windows 11, Python 3.14.0, deps installed with `pip install --user`:
  faster-whisper 1.2.1, ctranslate2 4.8.0, imageio-ffmpeg 0.6.0).
- End-to-end test passed: `samples/sample.mp4` (720x1280 vertical test clip —
  Windows SAPI TTS speech over a gradient background, generated just for testing)
  → `samples/sample_captioned.mp4`. Visual check via extracted frames
  (`samples/frame1.png`, `frame2.png`): Montserrat ExtraBold, stroke + shadow,
  active word yellow + popped. Output duration identical to source (9.19 s),
  audio stream-copied bit-identical.
- `samples/sample_captioned.ass` is kept as a reference of the generated markup.
- `fonts/Montserrat-ExtraBold.ttf` was downloaded from the JulietaUla/Montserrat
  GitHub repo; libass picks it up via `fontsdir` (no system install).
- **Web app verified 2026-06-11**: [server.py](server.py) (FastAPI + uvicorn +
  python-multipart, installed `--user`) and [web/](web/index.html) frontend.
  Tested via API (curl) and via the browser UI (Claude preview panel):
  upload → queue → progress (stage + per-segment transcription + detected
  language) → done card with seekable inline player (HTTP 206 range works,
  starlette 1.0) → downloads (`*_captioned.mp4` / `.ass`). Validation paths
  (bad model/color/extension, non-video file) return clean 422s and clean up
  their job dir. Mid-processing cancel kills the whole process tree (verified
  no orphan python/ffmpeg). Restart persistence restores finished jobs from
  `webapp_data/jobs/*/job.json`. Mobile layout (375px) checked. One demo job
  (`d3cb6062855b`, sample.mp4) was left in `webapp_data/` on purpose.
- `.claude/launch.json` defines the `captions-web` preview config
  (`autoPort: true`; server.py reads the `PORT` env var as its default).
- **Edit mode verified 2026-06-11 (third session)**: the pipeline exports the
  word transcript (`--export-words`, server always passes it) and can render
  from an edited JSON (`--words-json`, skips ffmpeg-extract + Whisper — a 9 s
  clip re-renders in ~2.6 s). Server: `GET/POST /api/jobs/{id}/words`
  (validation `clean_words`, first edit backs up `words.orig.json`, POST
  re-queues the same job with `job.edited=True`; worker then uses
  `--words-json`). UI: `Edit text` button on done cards → word-chip editor
  (retype / space-splits-span proportionally by char count / empty-removes /
  append-at-end clamped to video duration / reset-to-original). Verified in
  the browser: edited words burned correctly (frame checks at 4.0 s + 8.8 s),
  cache-busted `?t=` video reload, "edited text" meta, 422/404/409 error
  paths, mobile 375 px layout. Old jobs without `words.json` simply show no
  Edit button. Test job `57e888484d08` left in `webapp_data/` on purpose
  (has words.json + words.orig.json).
- **Animation presets verified 2026-06-11 (fourth session)**: `--animation
  pop|karaoke|box|bounce` (argparse-validated, default pop), threaded through
  `Config` into `build_ass()`/`style_word()`; `[N/5]` stage banners untouched.
  All four rendered from `samples/sample.mp4` (tiny/en/cpu; pop transcribed
  once with `--export-words`, the rest re-rendered via `--words-json`) and
  frame-checked: karaoke sweep progresses across "AMAZING" (frames at 3.55 /
  3.66 / 3.80 s), box pill hugs the word with rounded corners, bounce visibly
  overshoots at +90 ms vs settled. Markup references kept in
  `samples/anim_{karaoke,box,bounce}.ass`. Server: `animation` form field
  validated against `ANIMATIONS` (bad value → 422), stored in job params,
  passed as `--animation` for both fresh runs and edited re-renders. Web UI
  verified in the browser preview: "Word animation" dropdown, preset-aware
  style preview (karaoke = gradient `background-clip:text` sweep, box = pill
  span, bounce = CSS keyframes with `--pv-pop`/`--pv-over` vars), "Word pop"
  slider greys out for karaoke/box, job chip `anim <preset>` (pop % chip
  hidden for presets that ignore it; legacy jobs without the param show
  `anim pop`). Browser flow tested: upload with box → pill burned in; Edit
  text "tricks"→"tips" → re-render skipped Whisper and kept the box preset
  (frame-checked at 4.0 s). Box demo job `2b51231ee0f1` left in
  `webapp_data/`.

### Machine-specific notes (this PC)

- **NVIDIA GPU present but no CUDA runtime** (`cublas64_12.dll` missing) —
  CTranslate2's `device="auto"` picks CUDA and then fails at encode time, so the
  script catches that and retries on CPU automatically. Installing cuBLAS/cuDNN 12
  would make `--device cuda` work.
- **Console is cp1252** — printing `→` crashed Python; the script now reconfigures
  stdout to UTF-8 at startup. Keep prints ASCII-safe anyway.
- **No system ffmpeg on PATH** — the imageio-ffmpeg bundled binary is used for
  everything (probe, extract, burn). `find_ffmpeg()` prefers PATH if it appears.
- Optional: set `HF_HUB_DISABLE_SYMLINKS_WARNING=1` to silence a cosmetic
  Hugging Face cache warning on Windows.

### Key design decisions (and why)

- **ASS karaoke + libass burn-in, not Python frame compositing** — timing lives in
  the subtitle file at centisecond precision (frame-accurate at any fps, VFR-safe)
  and renders 10–50× faster. One `Dialogue` event per spoken word; the active word
  is wrapped in the override tags of the `--animation` preset (see "How the
  animation works" above); `{\r}` resets the rest of the line to the white base
  style. Preset gotchas learned: a `\kf` syllable runs to the *next* karaoke tag,
  so the active word needs a trailing `\k0` or later words join the sweep; there
  is no inline BorderStyle override, so the box pill is a second layer-0 event
  (invisible line + fat `\bord` on the active word) instead of BorderStyle 3 —
  rounded corners and the text keeps its stroke/shadow.
- **Original audio is stream-copied** (`-c:a copy`; AAC re-encode only as a retry
  fallback) so A/V sync cannot drift.
- ffmpeg runs with `cwd=` the temp dir and relative paths inside `-vf ass=...`
  to avoid Windows drive-colon escaping problems in filter arguments.

### Key design decisions — web app

- **Subprocess, not import**: each job runs `python -u add_captions.py ...`;
  the verified pipeline stays untouched, model RAM is released per job, and
  cancel = kill the process tree. Progress is parsed from its stdout
  (`[N/5]` stage banners; `[ 1.2 -> 3.4] text` segment lines vs. the input
  duration probed at upload give a transcription percentage).
- **One worker thread** processes the queue sequentially (CPU-bound work).
- Plain-files persistence (`job.json` per job dir, atomic replace), no DB.
- Frontend is dependency-free vanilla JS/CSS; job cards update in place so
  the inline `<video>` never resets while polling (1.2 s active / 4 s idle).

### Tested lightly / not yet exercised

- Only ran with `--model tiny` on clean English TTS. Real footage should use
  `small` (default) or `medium`. With `tiny`, language auto-detect mis-fired
  once (Greek for English TTS) — the UI language picker avoids that.
- Untested paths: real noisy video, `--language es`, rotated phone footage
  (rotation swap implemented in `probe_resolution`), videos longer than ~10 s,
  `--device cuda`, web uploads of very large files (GB-range), `--host
  0.0.0.0` phone access. (`--position center` + green highlight now verified
  via the web UI test.)

### Backlog ideas

- More animation presets (slide-in, shake, fade-per-word; the `style_word()` /
  `ANIMATIONS` plumbing makes new ones cheap — karaoke/box/bounce done 2026-06-11).
- SRT/VTT export alongside the video (the per-word .ass is already downloadable).
- Keyword emphasis (specific words in a different colour), emoji support.
- Web app: re-run a finished job with different *style* settings (the
  edited-text re-render machinery already covers most of this — POST /words
  re-queues without Whisper; changing style on re-run would only need the
  params to be updatable in that POST), job expiry/auto-cleanup,
  batch-folder ingestion for the CLI.
- Edit mode: per-word timing editing in the UI (timings are already
  hand-editable in the exported words.json / via the API).
