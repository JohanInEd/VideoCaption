#!/usr/bin/env python3
r"""
add_captions.py — Automated "CapCut-style" animated captions for any video.

PIPELINE (5 stages)
===================
  1. AUDIO EXTRACTION   ffmpeg demuxes the audio track to 16 kHz mono WAV
                        (the format Whisper models expect).
  2. TRANSCRIPTION      faster-whisper (CTranslate2 port of OpenAI Whisper)
                        transcribes with word_timestamps=True, giving a
                        strict (start, end) interval for every single word.
  3. CAPTION LAYOUT     Words are grouped into short "pages" (max N words,
                        broken on silences / sentence punctuation) — the
                        classic CapCut look of 3-5 big words at a time.
  4. ASS GENERATION     For every spoken word we emit one ASS Dialogue event
                        that shows the whole page, with the *active* word
                        wrapped in the override tags of the chosen --animation
                        preset: "pop" (recolour + scale, default), "karaoke"
                        (\kf colour sweep), "box" (pill behind the word on a
                        lower layer) or "bounce" (overshoot + settle).
                        Because each event starts exactly at the word's
                        timestamp, highlighting is sample-accurate.
  5. COMPOSITING        ffmpeg burns the ASS track onto the video with libass
                        (-vf ass=...) and copies the ORIGINAL audio stream
                        untouched (-c:a copy), so A/V sync cannot drift.

WHY ASS + libass INSTEAD OF DRAWING FRAMES IN PYTHON?
  * libass renders subtitles per-frame inside ffmpeg → no Python frame loop,
    10-50x faster than MoviePy/PIL compositing.
  * Timing lives in the subtitle file, not in frame indices → perfect sync
    at any fps, including variable-frame-rate phone footage.
  * Styling (bold font, stroke, shadow, scale animation) is declarative.

USAGE
  python add_captions.py input.mp4
  python add_captions.py input.mp4 -o out.mp4 --model small --language es
  python add_captions.py input.mp4 --position center --highlight-color green

EDIT MODE (fix the AI transcript, then re-render without re-transcribing)
  python add_captions.py input.mp4 --export-words words.json
  ... hand-edit words.json (text / timings / add / remove) ...
  python add_captions.py input.mp4 --words-json words.json
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

#: Named highlight colours (RGB hex). Anything CapCut-ish works well.
HIGHLIGHT_COLORS = {
    "yellow":  "#FFE000",
    "green":   "#00FF66",
    "cyan":    "#00E5FF",
    "orange":  "#FF9100",
    "red":     "#FF3B30",
    "pink":    "#FF4FA3",
}

#: Active-word animation presets (each is a different ASS template in build_ass):
#:   pop     — recolour + quick scale-up (the original behaviour)
#:   karaoke — the highlight colour sweeps across the word over its duration
#:   box     — a rounded pill in the highlight colour appears behind the word
#:   bounce  — scale overshoots past the target, then settles (springy pop)
ANIMATIONS = ("pop", "karaoke", "box", "bounce")

SCRIPT_DIR = Path(__file__).resolve().parent
FONTS_DIR = SCRIPT_DIR / "fonts"          # drop .ttf/.otf files here

# Windows consoles often default to cp1252, which cannot print transcribed
# text in other alphabets (or even arrows) — switch to UTF-8, never crash.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


@dataclass
class Config:
    """Every knob of the visual style in one place."""
    model: str = "small"            # whisper size: tiny/base/small/medium/large-v3
    language: str | None = None     # None = auto-detect
    device: str = "auto"            # auto / cpu / cuda
    # -- layout -------------------------------------------------------------
    max_words: int = 4              # words per caption "page"
    max_gap: float = 0.6            # silence (s) that forces a new page
    hang_time: float = 0.40         # seconds a page lingers after its last word
    position: str = "lower"         # "lower" (lower third) or "center"
    # -- typography ----------------------------------------------------------
    font: str | None = None         # None = auto (Montserrat if in fonts/, else Arial Black)
    font_scale: float = 0.055       # font size as fraction of video height
    uppercase: bool = True          # CapCut captions are usually ALL CAPS
    # -- animation -----------------------------------------------------------
    animation: str = "pop"          # active-word preset, one of ANIMATIONS
    highlight: str = "#FFE000"      # active-word colour (RGB hex)
    pop_scale: int = 115            # active word grows to this % ...
    pop_ms: int = 90                # ... over this many milliseconds
    fade_in_ms: int = 80            # page entrance fade
    fade_out_ms: int = 60           # page exit fade
    # -- output --------------------------------------------------------------
    crf: int = 18                   # x264 quality (lower = better)
    preset: str = "medium"          # x264 speed/size tradeoff
    keep_ass: bool = False          # also save the generated .ass next to output
    # -- transcript I/O --------------------------------------------------------
    words_json: Path | None = None    # load words from JSON, skip Whisper entirely
    export_words: Path | None = None  # save the word-level transcript as JSON


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Page:
    """A group of words shown on screen together."""
    words: list[Word] = field(default_factory=list)
    end: float = 0.0                # display end (last word end + hang time)

    @property
    def start(self) -> float:
        return self.words[0].start


# --------------------------------------------------------------------------
# Stage 0 — locate ffmpeg & probe the video
# --------------------------------------------------------------------------

def find_ffmpeg() -> str:
    """Prefer a system ffmpeg; fall back to the binary bundled with imageio-ffmpeg."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("ffmpeg not found. Install it, or `pip install imageio-ffmpeg`.")


def probe_resolution(ffmpeg: str, video: Path) -> tuple[int, int]:
    """
    Read the video's pixel dimensions from `ffmpeg -i` output.
    Honours phone rotation metadata (a 1920x1080 file tagged rotate-90
    is really displayed 1080x1920, and libass sees the rotated frame).
    """
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(video)],
        capture_output=True, text=True, errors="replace",
    )
    info = proc.stderr
    m = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", info)
    if not m:
        sys.exit(f"Could not find a video stream in {video}")
    w, h = int(m.group(1)), int(m.group(2))
    rot = re.search(r"rotation of (-?\d+)", info)
    if rot and abs(int(rot.group(1))) % 180 == 90:
        w, h = h, w
    return w, h


# --------------------------------------------------------------------------
# Stage 1 — audio extraction
# --------------------------------------------------------------------------

def extract_audio(ffmpeg: str, video: Path, wav_out: Path) -> None:
    """Demux + resample the audio track to 16 kHz mono PCM WAV for Whisper."""
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video),
        "-vn",                      # no video
        "-acodec", "pcm_s16le",     # uncompressed 16-bit PCM
        "-ar", "16000",             # Whisper's native sample rate
        "-ac", "1",                 # mono
        str(wav_out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0 or not wav_out.exists():
        sys.exit(f"Audio extraction failed — does the video have an audio track?\n{proc.stderr}")


# --------------------------------------------------------------------------
# Stage 2 — transcription with word-level timestamps
# --------------------------------------------------------------------------

def transcribe(wav: Path, cfg: Config) -> list[Word]:
    """
    Run faster-whisper with automatic CPU fallback: device='auto' picks CUDA
    whenever an NVIDIA GPU exists, but the cuBLAS/cuDNN runtime DLLs are a
    separate install — if they're missing, CTranslate2 raises at encode time
    and we transparently retry on CPU instead of crashing.
    """
    try:
        return _transcribe_on(cfg.device, wav, cfg)
    except RuntimeError as e:
        cuda_problem = any(k in str(e).lower() for k in ("cuda", "cublas", "cudnn"))
        if cfg.device == "cpu" or not cuda_problem:
            raise
        print(f"  GPU unavailable ({e}) - falling back to CPU ...")
        return _transcribe_on("cpu", wav, cfg)


def _transcribe_on(device: str, wav: Path, cfg: Config) -> list[Word]:
    """
    Run faster-whisper and flatten the result into a list of Words.
    word_timestamps=True makes Whisper align every token via cross-attention,
    giving (start, end) per word. vad_filter trims silence/music-only spans,
    which noticeably improves timestamp quality on real-world footage.
    """
    from faster_whisper import WhisperModel

    print(f"  loading model '{cfg.model}' ({device}) ...")
    model = WhisperModel(cfg.model, device=device, compute_type="auto")

    segments, info = model.transcribe(
        str(wav),
        language=cfg.language,
        word_timestamps=True,
        vad_filter=True,
    )
    print(f"  detected language: {info.language} (p={info.language_probability:.2f})")

    words: list[Word] = []
    for seg in segments:                      # generator → transcribes lazily
        for w in seg.words or []:
            token = w.word.strip()
            if token and w.end > w.start:
                words.append(Word(w.start, w.end, token))
        print(f"  [{seg.start:7.2f} -> {seg.end:7.2f}] {seg.text.strip()}")
    return words


# --------------------------------------------------------------------------
# Stage 2/3 alternative — transcript JSON (the "edit mode" round-trip)
# --------------------------------------------------------------------------

def save_words_json(words: list[Word], path: Path) -> None:
    """Persist the transcript so the text can be corrected and re-rendered later."""
    payload = {"words": [{"start": round(w.start, 3), "end": round(w.end, 3),
                          "text": w.text} for w in words]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                    encoding="utf-8")


def load_words_json(path: Path) -> list[Word]:
    """
    Read words back from an --export-words file (possibly hand-edited).
    Lenient on purpose: entries missing fields or with non-positive spans are
    skipped, order is restored by sorting on start time.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(f"Could not read words JSON {path}: {e}")
    items = data.get("words") if isinstance(data, dict) else data
    if not isinstance(items, list):
        sys.exit(f"{path} must be a JSON list or an object with a 'words' list")
    words: list[Word] = []
    for it in items:
        try:
            start, end = float(it["start"]), float(it["end"])
            text = str(it["text"]).strip()
        except (TypeError, KeyError, ValueError):
            continue
        if text and end > start >= 0:
            words.append(Word(start, end, text))
    words.sort(key=lambda w: w.start)
    return words


# --------------------------------------------------------------------------
# Stage 3 — group words into caption pages
# --------------------------------------------------------------------------

_SENTENCE_END = (".", "!", "?", "…", "。")

def group_pages(words: list[Word], cfg: Config) -> list[Page]:
    """
    Split the word stream into short pages, starting a new page when:
      * the page already holds `max_words`,
      * there is a silence longer than `max_gap` (natural pause), or
      * the previous word ended a sentence.
    Then give each page a little 'hang time' so it doesn't vanish the
    instant the last word is spoken (clamped so pages never overlap).
    """
    pages: list[Page] = []
    cur = Page()
    for w in words:
        if cur.words:
            gap = w.start - cur.words[-1].end
            if (len(cur.words) >= cfg.max_words
                    or gap > cfg.max_gap
                    or cur.words[-1].text.endswith(_SENTENCE_END)):
                pages.append(cur)
                cur = Page()
        cur.words.append(w)
    if cur.words:
        pages.append(cur)

    for i, page in enumerate(pages):
        last_end = page.words[-1].end
        end = last_end + cfg.hang_time
        if i + 1 < len(pages):                      # don't bleed into next page
            end = min(end, pages[i + 1].start - 0.02)
        page.end = max(end, last_end)
    return pages


# --------------------------------------------------------------------------
# Stage 4 — ASS subtitle generation (the "CapCut" look)
# --------------------------------------------------------------------------

def rgb_to_ass(hex_rgb: str) -> str:
    """'#RRGGBB' → ASS '&HBBGGRR&' (ASS stores colours in BGR order)."""
    s = hex_rgb.lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        sys.exit(f"Bad colour '{hex_rgb}' — use #RRGGBB or one of {list(HIGHLIGHT_COLORS)}")
    r, g, b = s[0:2], s[2:4], s[4:6]
    return f"&H{b}{g}{r}&".upper()


def ass_time(t: float) -> str:
    """Seconds → ASS 'H:MM:SS.cc' (centisecond precision)."""
    cs = max(0, int(round(t * 100)))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def esc(text: str) -> str:
    """Neutralise characters that have meaning in ASS markup."""
    return text.replace("\\", "").replace("{", "(").replace("}", ")")


def pick_font(cfg: Config) -> str:
    """Use an explicit --font, else Montserrat if a file is in fonts/, else Arial Black."""
    if cfg.font:
        return cfg.font
    if FONTS_DIR.is_dir() and any(FONTS_DIR.glob("Montserrat*")):
        return "Montserrat ExtraBold"
    return "Arial Black"   # ubiquitous on Windows; libass picks a default elsewhere


def style_word(token: str, j: int, i: int, active: Word, hl: str, cfg: Config) -> str:
    """
    Wrap one word of the text line in the override tags of the chosen
    animation preset. `j` is this word's index, `i` the active word's index.

      pop      active word: recolour + \\t scale 100->pop_scale over pop_ms.
      karaoke  active word: \\kf karaoke fill — the fill colour (\\1c =
               highlight) sweeps over the resting colour (\\2c = white) for
               the word's spoken duration; the trailing \\k0 closes the
               syllable so following words don't join the sweep. Words
               already spoken (j < i) stay filled, like real karaoke.
      box      text layer is completely plain — the pill behind the active
               word is a separate lower-layer event (see build_ass).
      bounce   like pop but overshoots ~15% past pop_scale, then settles.
    """
    if cfg.animation == "karaoke":
        if j < i:
            return f"{{\\1c{hl}}}{token}{{\\r}}"
        if j == i:
            dur_cs = max(1, round((active.end - active.start) * 100))
            return f"{{\\1c{hl}\\2c&HFFFFFF&\\kf{dur_cs}}}{token}{{\\r\\k0}}"
        return token

    if cfg.animation == "box" or j != i:
        return token

    if cfg.animation == "bounce":
        over = min(cfg.pop_scale + 15, 220)
        up = max(50, cfg.pop_ms)
        return (
            f"{{\\1c{hl}\\fscx100\\fscy100"
            f"\\t(0,{up},\\fscx{over}\\fscy{over})"
            f"\\t({up},{up + 130},\\fscx{cfg.pop_scale}\\fscy{cfg.pop_scale})}}"
            f"{token}{{\\r}}"
        )

    return (                                    # "pop" (default)
        f"{{\\1c{hl}\\fscx100\\fscy100"
        f"\\t(0,{cfg.pop_ms},\\fscx{cfg.pop_scale}\\fscy{cfg.pop_scale})}}"
        f"{token}{{\\r}}"
    )


def build_ass(pages: list[Page], width: int, height: int, cfg: Config) -> str:
    """
    Emit the complete ASS document.

    Style: bold modern font, thick black outline + soft drop shadow
    (readable on any background), anchored with \\an5 (centre anchor)
    at a fixed \\pos — lower third by default.

    Animation: the page is tiled into consecutive Dialogue events, one per
    spoken word. Event N shows the full page text but wraps word N in the
    override tags of the chosen preset (see style_word). Because each event
    starts exactly at its word's timestamp, the effect is sample-accurate.

    The "box" preset additionally emits one layer-0 event per word: the same
    line with every word invisible (\\alpha&HFF&) except the active one,
    which is drawn as a fat rounded outline (\\bord) in the highlight colour
    — fill + outline merge into a CapCut-style pill that sits exactly behind
    the visible text (identical line metrics), while the text itself rides
    on layer 1.
    """
    font_size = round(height * cfg.font_scale)
    outline = max(2, round(font_size * 0.085))      # prominent stroke
    shadow = max(2, round(font_size * 0.05))        # drop shadow
    margin_x = round(width * 0.05)
    hl = rgb_to_ass(cfg.highlight)

    pos_x = width // 2
    pos_y = round(height * (0.50 if cfg.position == "center" else 0.74))

    header = f"""[Script Info]
; Generated by add_captions.py — CapCut-style word-pop captions
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{pick_font(cfg)},{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,{outline},{shadow},5,{margin_x},{margin_x},0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    # box preset: pill on layer 0, text on layer 1 (otherwise everything is 0)
    text_layer = 1 if cfg.animation == "box" else 0
    box_pad = max(4, round(font_size * 0.28))       # pill padding around glyphs

    events: list[str] = []
    for page in pages:
        n = len(page.words)
        for i, active in enumerate(page.words):
            # --- tile the page's lifetime: this event lasts until the next word
            t0 = page.start if i == 0 else active.start
            t1 = page.words[i + 1].start if i + 1 < n else page.end
            t1 = max(t1, t0 + 0.04)                 # guard against zero-length events

            # --- positioning + page entrance/exit fades
            fad_in = cfg.fade_in_ms if i == 0 else 0
            fad_out = cfg.fade_out_ms if i == n - 1 else 0
            prefix = f"{{\\an5\\pos({pos_x},{pos_y})\\fad({fad_in},{fad_out})}}"
            times = f"{ass_time(t0)},{ass_time(t1)}"

            # --- assemble the line, animating the active word per preset
            tokens = [esc(w.text.upper() if cfg.uppercase else w.text)
                      for w in page.words]
            parts = [style_word(tok, j, i, active, hl, cfg)
                     for j, tok in enumerate(tokens)]
            events.append(
                f"Dialogue: {text_layer},{times},Caption,,0,0,0,,"
                f"{prefix}{' '.join(parts)}"
            )

            if cfg.animation == "box":
                # same line underneath: only the active word is visible, drawn
                # as a solid fat-outlined shape => rounded pill behind the text
                pill = [
                    f"{{\\alpha&H00&\\1c{hl}\\3c{hl}\\bord{box_pad}\\shad0}}{tok}"
                    if j == i else f"{{\\alpha&HFF&}}{tok}"
                    for j, tok in enumerate(tokens)
                ]
                events.append(
                    f"Dialogue: 0,{times},Caption,,0,0,0,,"
                    f"{prefix}{' '.join(pill)}"
                )

    return header + "\n".join(events) + "\n"


# --------------------------------------------------------------------------
# Stage 5 — compositing (burn subtitles, keep original audio)
# --------------------------------------------------------------------------

def burn(ffmpeg: str, video: Path, ass_file: Path, out: Path, cfg: Config) -> None:
    """
    Re-encode the video with the ASS track rendered by libass.
    The original audio stream is stream-copied (-c:a copy) so it is
    bit-identical to the source → guaranteed perfect sync. If the source
    codec can't live in the output container, we retry once with AAC.

    NOTE: ffmpeg filter arguments choke on Windows paths (C\\:\\...), so we
    run ffmpeg with cwd = the temp dir and reference 'subs.ass' relatively.
    """
    workdir = ass_file.parent
    vf = f"ass={ass_file.name}"
    if FONTS_DIR.is_dir():                          # let libass see local fonts
        local_fonts = workdir / "fonts"
        if not local_fonts.exists():
            shutil.copytree(FONTS_DIR, local_fonts)
        vf += ":fontsdir=fonts"

    def run(audio_args: list[str]) -> subprocess.CompletedProcess:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-stats",
            "-i", str(video),
            "-vf", vf,
            "-c:v", "libx264", "-crf", str(cfg.crf), "-preset", cfg.preset,
            "-pix_fmt", "yuv420p",
            *audio_args,
            "-movflags", "+faststart",
            str(out),
        ]
        return subprocess.run(cmd, cwd=workdir, capture_output=True,
                              text=True, errors="replace")

    proc = run(["-c:a", "copy"])
    if proc.returncode != 0:                        # container/codec mismatch → AAC
        print("  audio stream-copy failed, re-encoding audio to AAC ...")
        proc = run(["-c:a", "aac", "-b:a", "192k"])
    if proc.returncode != 0:
        sys.exit(f"ffmpeg compositing failed:\n{proc.stderr}")


# --------------------------------------------------------------------------
# CLI / orchestration
# --------------------------------------------------------------------------

def parse_args() -> tuple[Path, Path, Config]:
    p = argparse.ArgumentParser(
        description="Add CapCut-style animated word-by-word captions to a video.")
    p.add_argument("input", help="input video file")
    p.add_argument("-o", "--output", help="output file (default: <input>_captioned.mp4)")
    p.add_argument("--model", default="small",
                   help="whisper model: tiny/base/small/medium/large-v3 (default small)")
    p.add_argument("--language", default=None, help="ISO code, e.g. en, es (default: auto)")
    p.add_argument("--device", default="auto", help="auto/cpu/cuda")
    p.add_argument("--position", choices=["lower", "center"], default="lower")
    p.add_argument("--animation", choices=list(ANIMATIONS), default="pop",
                   help="active-word animation preset (default pop)")
    p.add_argument("--highlight-color", default="yellow",
                   help=f"{'/'.join(HIGHLIGHT_COLORS)} or #RRGGBB")
    p.add_argument("--font", default=None, help='font family, e.g. "Impact"')
    p.add_argument("--font-scale", type=float, default=0.055,
                   help="font size as fraction of video height")
    p.add_argument("--max-words", type=int, default=4, help="words per caption page")
    p.add_argument("--pop-scale", type=int, default=115, help="active-word zoom %%")
    p.add_argument("--no-uppercase", action="store_true", help="keep original casing")
    p.add_argument("--keep-ass", action="store_true", help="save the .ass next to output")
    p.add_argument("--export-words", default=None, metavar="PATH",
                   help="save the word-level transcript as editable JSON")
    p.add_argument("--words-json", default=None, metavar="PATH",
                   help="skip transcription; load word timings from this JSON "
                        "(format of --export-words) — for edited re-renders")
    a = p.parse_args()

    src = Path(a.input).resolve()
    if not src.is_file():
        sys.exit(f"Input not found: {src}")
    out = Path(a.output).resolve() if a.output else src.with_name(f"{src.stem}_captioned.mp4")

    words_json = Path(a.words_json).resolve() if a.words_json else None
    if words_json and not words_json.is_file():
        sys.exit(f"--words-json file not found: {words_json}")

    cfg = Config(
        model=a.model, language=a.language, device=a.device,
        position=a.position, animation=a.animation,
        font=a.font, font_scale=a.font_scale,
        max_words=a.max_words, pop_scale=a.pop_scale,
        uppercase=not a.no_uppercase, keep_ass=a.keep_ass,
        highlight=HIGHLIGHT_COLORS.get(a.highlight_color.lower(), a.highlight_color),
        words_json=words_json,
        export_words=Path(a.export_words).resolve() if a.export_words else None,
    )
    return src, out, cfg


def main() -> None:
    src, out, cfg = parse_args()
    ffmpeg = find_ffmpeg()

    with tempfile.TemporaryDirectory(prefix="captions_") as tmp:
        tmpdir = Path(tmp)

        print(f"[1/5] Probing video ...")
        width, height = probe_resolution(ffmpeg, src)
        print(f"  {src.name}: {width}x{height}")

        # The [N/5] banners are parsed by server.py for progress — keep them
        # even when a stage is skipped in edit-mode re-renders.
        if cfg.words_json:
            print(f"[2/5] Skipping audio extraction (re-render from saved transcript)")
            print(f"[3/5] Loading words from {cfg.words_json.name} ...")
            words = load_words_json(cfg.words_json)
        else:
            print(f"[2/5] Extracting audio ...")
            wav = tmpdir / "audio.wav"
            extract_audio(ffmpeg, src, wav)

            print(f"[3/5] Transcribing (word-level timestamps) ...")
            words = transcribe(wav, cfg)
        if not words:
            sys.exit("No speech detected — nothing to caption.")
        print(f"  {len(words)} words")
        if cfg.export_words:
            save_words_json(words, cfg.export_words)
            print(f"  transcript saved to {cfg.export_words.name}")

        print(f"[4/5] Building animated subtitles ...")
        pages = group_pages(words, cfg)
        ass_doc = build_ass(pages, width, height, cfg)
        ass_file = tmpdir / "subs.ass"
        ass_file.write_text(ass_doc, encoding="utf-8")
        print(f"  {len(pages)} caption pages, font: {pick_font(cfg)}")
        if cfg.keep_ass:
            kept = out.with_suffix(".ass")
            kept.write_text(ass_doc, encoding="utf-8")
            print(f"  saved {kept}")

        print(f"[5/5] Compositing (burning captions, copying original audio) ...")
        burn(ffmpeg, src, ass_file, out, cfg)

    print(f"\nDone → {out}")


if __name__ == "__main__":
    main()
