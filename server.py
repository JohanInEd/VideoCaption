#!/usr/bin/env python3
"""
server.py — local web app for add_captions.py (backend API + frontend host).

    python server.py                # opens http://127.0.0.1:8765 in the browser
    python server.py --port 9000 --no-browser
    python server.py --host 0.0.0.0 # reachable from other devices on the LAN

DESIGN
  * The verified CLI pipeline (add_captions.py) is reused UNCHANGED: every job
    runs it as a subprocess (`python -u add_captions.py in -o out ...`).
    That isolates crashes, frees the Whisper model's RAM after each job, and
    makes cancellation a simple kill.
  * One worker thread processes jobs sequentially (transcription is CPU-bound;
    parallel jobs would just thrash). Uploads are accepted any time and queue up.
  * Progress is parsed from the script's own stdout: "[N/5]" stage banners and
    the per-segment "[ 12.34 ->  15.67] text" lines (combined with the input
    duration probed at upload time) give a meaningful percentage.
  * Jobs live in webapp_data/jobs/<id>/ (input, output.mp4, output.ass,
    job.json) and are reloaded on restart, so finished work survives.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from add_captions import ANIMATIONS, HIGHLIGHT_COLORS, find_ffmpeg

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "add_captions.py"
WEB_DIR = ROOT / "web"
JOBS_DIR = ROOT / "webapp_data" / "jobs"

MODELS = ("tiny", "base", "small", "medium", "large-v3")
DEVICES = ("auto", "cpu", "cuda")
POSITIONS = ("lower", "center")
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi",
              ".mpg", ".mpeg", ".wmv", ".flv", ".ts", ".3gp"}

MAX_LOG_LINES = 400

# stdout patterns of add_captions.py
_STAGE_RE = re.compile(r"^\[(\d)/5\]")
_SEG_RE = re.compile(r"^\s*\[\s*([\d.]+)\s*->\s*([\d.]+)\s*\]")
_LANG_RE = re.compile(r"detected language: (\w+)")
_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")

#: stage number -> (label, progress when the stage begins)
STAGES = {
    1: ("Probing video", 0.02),
    2: ("Extracting audio", 0.05),
    3: ("Transcribing speech", 0.08),
    4: ("Building subtitles", 0.82),
    5: ("Encoding video", 0.86),
}

FFMPEG = find_ffmpeg()


# --------------------------------------------------------------------------
# Job model
# --------------------------------------------------------------------------

class Job:
    def __init__(self, job_id: str, name: str, params: dict,
                 duration: float | None = None, created: float | None = None):
        self.id = job_id
        self.name = name                      # original filename (display only)
        self.params = params
        self.duration = duration              # input duration in seconds
        self.created = created or time.time()
        self.status = "queued"                # queued/processing/done/error/canceled
        self.stage = 0
        self.stage_label = "Waiting in queue"
        self.progress = 0.0
        self.error: str | None = None
        self.detected_language: str | None = None
        self.log: list[str] = []
        self.started: float | None = None
        self.finished: float | None = None
        self.input_file: str | None = None    # filenames inside the job dir
        self.output_file: str | None = None
        self.ass_file: str | None = None
        self.words_file: str | None = None    # editable transcript JSON
        self.edited = False                   # True once re-rendered with edits
        # runtime-only (never serialized)
        self._proc: subprocess.Popen | None = None
        self._deleted = False

    def to_dict(self, log_lines: int = MAX_LOG_LINES) -> dict:
        return {
            "id": self.id, "name": self.name, "params": self.params,
            "duration": self.duration, "created": self.created,
            "status": self.status, "stage": self.stage,
            "stage_label": self.stage_label, "progress": round(self.progress, 4),
            "error": self.error, "detected_language": self.detected_language,
            "started": self.started, "finished": self.finished,
            "input_file": self.input_file, "output_file": self.output_file,
            "ass_file": self.ass_file, "has_ass": bool(self.ass_file),
            "words_file": self.words_file, "has_words": bool(self.words_file),
            "edited": self.edited,
            "log": self.log[-log_lines:] if log_lines else [],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        job = cls(d["id"], d.get("name", "video"), d.get("params", {}),
                  d.get("duration"), d.get("created"))
        for k in ("status", "stage", "stage_label", "progress", "error",
                  "detected_language", "started", "finished",
                  "input_file", "output_file", "ass_file",
                  "words_file", "edited"):
            if k in d:
                setattr(job, k, d[k])
        job.log = list(d.get("log", []))[-MAX_LOG_LINES:]
        return job


JOBS: dict[str, Job] = {}
LOCK = threading.RLock()
job_queue: "queue.Queue[str]" = queue.Queue()


def save_job(job: Job) -> None:
    """Persist job.json inside the job's directory (atomic-ish replace)."""
    with LOCK:
        if job._deleted:
            return
        jdir = JOBS_DIR / job.id
        if not jdir.is_dir():
            return
        data = json.dumps(job.to_dict(), ensure_ascii=False, indent=1)
    try:
        tmp = jdir / "job.json.tmp"
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(jdir / "job.json")
    except OSError:
        pass                                   # persistence is best-effort


def load_existing_jobs() -> None:
    """Restore jobs from disk on startup; anything mid-flight became an error."""
    if not JOBS_DIR.is_dir():
        return
    for jdir in JOBS_DIR.iterdir():
        jf = jdir / "job.json"
        if not jf.is_file():
            continue
        try:
            job = Job.from_dict(json.loads(jf.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError):
            continue
        if job.status in ("queued", "processing"):
            job.status = "error"
            job.error = "Interrupted by a server restart"
            job.stage_label = "Interrupted"
            job.finished = job.finished or time.time()
        JOBS[job.id] = job
        save_job(job)


# --------------------------------------------------------------------------
# ffmpeg probe (rejects non-video uploads, gives duration for progress %)
# --------------------------------------------------------------------------

def probe_input(path: Path) -> float | None:
    """Return duration in seconds, or None. Raises HTTP 422 if no video stream."""
    proc = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True, errors="replace")
    info = proc.stderr
    if "Video:" not in info:
        raise HTTPException(422, "No video stream found in the uploaded file.")
    m = _DUR_RE.search(info)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


# --------------------------------------------------------------------------
# Worker — runs add_captions.py as a subprocess, parses progress
# --------------------------------------------------------------------------

def kill_proc_tree(proc: subprocess.Popen) -> None:
    """Kill the job's python process AND its ffmpeg children."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _parse_line(job: Job, line: str) -> None:
    """Update stage/progress from one stdout line (called with LOCK held)."""
    m = _STAGE_RE.match(line)
    if m:
        st = int(m.group(1))
        if st in STAGES:
            job.stage = st
            job.stage_label, base = STAGES[st]
            job.progress = max(job.progress, base)
        return
    if job.stage == 3:
        if "loading model" in line:
            job.stage_label = "Loading Whisper model"
            return
        lang = _LANG_RE.search(line)
        if lang:
            job.detected_language = lang.group(1)
        seg = _SEG_RE.match(line)
        if seg and job.duration:
            frac = min(float(seg.group(2)) / job.duration, 1.0)
            job.progress = max(job.progress, 0.08 + 0.72 * frac)
            job.stage_label = "Transcribing speech"


def run_job(job: Job) -> None:
    with LOCK:
        if job.status != "queued":
            return
        job.status = "processing"
        job.started = time.time()
        job.stage_label = "Starting"
    save_job(job)

    jdir = JOBS_DIR / job.id
    inp = jdir / (job.input_file or "")
    outp = jdir / "output.mp4"
    words_path = jdir / "words.json"
    use_saved_words = job.edited and words_path.is_file()
    p = job.params
    cmd = [sys.executable, "-u", str(SCRIPT), str(inp), "-o", str(outp),
           "--position", p["position"], "--highlight-color", p["highlight"],
           "--animation", p.get("animation", "pop"),   # .get(): pre-preset jobs
           "--font-scale", str(p["font_scale"]), "--max-words", str(p["max_words"]),
           "--pop-scale", str(p["pop_scale"]), "--keep-ass"]
    if use_saved_words:
        # re-render with user-edited text: no Whisper, just ASS rebuild + encode
        cmd += ["--words-json", str(words_path)]
    else:
        cmd += ["--model", p["model"], "--device", p["device"],
                "--export-words", str(words_path)]
        if p.get("language"):
            cmd += ["--language", p["language"]]
    if p.get("font"):
        cmd += ["--font", p["font"]]
    if not p.get("uppercase", True):
        cmd += ["--no-uppercase"]

    env = dict(os.environ,
               PYTHONIOENCODING="utf-8",
               HF_HUB_DISABLE_SYMLINKS_WARNING="1")
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        with LOCK:
            job.status = "error"
            job.error = f"Could not start worker process: {e}"
            job.finished = time.time()
        save_job(job)
        return

    with LOCK:
        job._proc = proc
    last_save = 0.0
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip()
        if not line:
            continue
        with LOCK:
            job.log.append(line)
            if len(job.log) > MAX_LOG_LINES:
                del job.log[:-MAX_LOG_LINES]
            _parse_line(job, line)
        if time.time() - last_save > 1.5:
            save_job(job)
            last_save = time.time()

    code = proc.wait()
    with LOCK:
        job._proc = None
        if job._deleted or job.status == "canceled":
            return
        job.finished = time.time()
        if code == 0 and outp.exists():
            job.status = "done"
            job.stage = 5
            job.stage_label = "Finished"
            job.progress = 1.0
            job.output_file = outp.name
            ass = outp.with_suffix(".ass")
            job.ass_file = ass.name if ass.exists() else None
            job.words_file = words_path.name if words_path.exists() else None
        else:
            job.status = "error"
            tail = [l for l in job.log[-5:] if l.strip()]
            job.error = (tail[-1] if tail else "no output") + f" (exit code {code})"
            job.stage_label = "Failed"
    save_job(job)


def worker_loop() -> None:
    while True:
        job_id = job_queue.get()
        with LOCK:
            job = JOBS.get(job_id)
        if job is None:
            continue
        try:
            run_job(job)
        except Exception as e:                  # never let the worker die
            with LOCK:
                if job.status == "processing":
                    job.status = "error"
                    job.error = f"Internal worker error: {e!r}"
                    job.finished = time.time()
            save_job(job)


# --------------------------------------------------------------------------
# Parameter validation
# --------------------------------------------------------------------------

def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def clean_params(model: str, language: str, device: str, position: str,
                 animation: str, highlight: str, font: str, font_scale: float,
                 max_words: int, pop_scale: int, uppercase: bool) -> dict:
    if model not in MODELS:
        raise HTTPException(422, f"model must be one of {MODELS}")
    if device not in DEVICES:
        raise HTTPException(422, f"device must be one of {DEVICES}")
    if position not in POSITIONS:
        raise HTTPException(422, f"position must be one of {POSITIONS}")
    if animation not in ANIMATIONS:
        raise HTTPException(422, f"animation must be one of {ANIMATIONS}")

    language = language.strip().lower()
    if language in ("", "auto"):
        language = ""
    elif not re.fullmatch(r"[a-z]{2,3}", language):
        raise HTTPException(422, "language must be an ISO code like en, es")

    hl = highlight.strip()
    if hl.lower() in HIGHLIGHT_COLORS:
        hl = hl.lower()
    else:
        m = re.fullmatch(r"#?([0-9a-fA-F]{6})", hl)
        if not m:
            raise HTTPException(
                422, f"highlight must be #RRGGBB or one of {list(HIGHLIGHT_COLORS)}")
        hl = "#" + m.group(1).upper()

    font = font.strip()
    if font and not re.fullmatch(r"[\w .\-]{1,64}", font):
        raise HTTPException(422, "font contains unsupported characters")

    return {
        "model": model, "language": language, "device": device,
        "position": position, "animation": animation,
        "highlight": hl, "font": font,
        "font_scale": round(_clamp(font_scale, 0.02, 0.15), 4),
        "max_words": int(_clamp(max_words, 1, 10)),
        "pop_scale": int(_clamp(pop_scale, 100, 200)),
        "uppercase": bool(uppercase),
    }


_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def clean_words(payload: object) -> list[dict]:
    """Validate an edited transcript: [{start, end, text}, ...] sorted by start."""
    words = payload.get("words") if isinstance(payload, dict) else payload
    if not isinstance(words, list) or not words:
        raise HTTPException(422, "body must be {'words': [...]} with at least one word")
    if len(words) > 8000:
        raise HTTPException(422, "too many words (max 8000)")
    out: list[dict] = []
    for i, w in enumerate(words):
        if not isinstance(w, dict):
            raise HTTPException(422, f"word #{i} must be an object")
        try:
            start, end = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(422, f"word #{i} needs numeric start/end")
        if not (math.isfinite(start) and math.isfinite(end)):
            raise HTTPException(422, f"word #{i} has a non-finite timestamp")
        start = max(0.0, start)
        end = max(end, start + 0.04)
        text = " ".join(_CTRL_RE.sub(" ", str(w.get("text", ""))).split())
        if len(text) > 200:
            raise HTTPException(422, f"word #{i} is too long (max 200 chars)")
        if text:                                # silently drop emptied-out words
            out.append({"start": round(start, 3), "end": round(end, 3), "text": text})
    if not out:
        raise HTTPException(422, "every word is empty — nothing to render")
    out.sort(key=lambda d: d["start"])
    return out


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------

app = FastAPI(title="AddCaptionVideos", docs_url=None, redoc_url=None)


def _job_or_404(job_id: str) -> Job:
    with LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return job


def _safe_stem(name: str) -> str:
    stem = re.sub(r"[^\w\- .()\[\]]", "_", Path(name).stem).strip() or "video"
    return stem[:80]


@app.post("/api/jobs", status_code=201)
def create_job(file: UploadFile = File(...),
               model: str = Form("small"),
               language: str = Form(""),
               device: str = Form("auto"),
               position: str = Form("lower"),
               animation: str = Form("pop"),
               highlight: str = Form("yellow"),
               font: str = Form(""),
               font_scale: float = Form(0.055),
               max_words: int = Form(4),
               pop_scale: int = Form(115),
               uppercase: bool = Form(True)):
    params = clean_params(model, language, device, position, animation,
                          highlight, font, font_scale, max_words, pop_scale,
                          uppercase)
    name = Path(file.filename or "video.mp4").name
    ext = Path(name).suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(422, f"unsupported file type '{ext or '?'}' — "
                                 f"use one of {sorted(VIDEO_EXTS)}")

    job_id = uuid.uuid4().hex[:12]
    jdir = JOBS_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    dest = jdir / f"input{ext}"
    try:
        with dest.open("wb") as f:
            shutil.copyfileobj(file.file, f, 1024 * 1024)
        if dest.stat().st_size == 0:
            raise HTTPException(422, "uploaded file is empty")
        duration = probe_input(dest)            # raises 422 if not a video
    except HTTPException:
        shutil.rmtree(jdir, ignore_errors=True)
        raise

    job = Job(job_id, name, params, duration)
    job.input_file = dest.name
    with LOCK:
        JOBS[job_id] = job
    save_job(job)
    job_queue.put(job_id)
    return job.to_dict(log_lines=0)


@app.get("/api/jobs")
def list_jobs():
    with LOCK:
        jobs = sorted(JOBS.values(), key=lambda j: j.created, reverse=True)
        return {"jobs": [j.to_dict(log_lines=250) for j in jobs]}


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: str):
    with LOCK:
        return _job_or_404(job_id).to_dict()


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    job = _job_or_404(job_id)
    with LOCK:
        job._deleted = True
        proc = job._proc
        if job.status in ("queued", "processing"):
            job.status = "canceled"
            job.stage_label = "Canceled"
    if proc is not None:
        kill_proc_tree(proc)
    jdir = JOBS_DIR / job_id
    for _ in range(10):                         # Windows may hold file locks briefly
        try:
            if jdir.exists():
                shutil.rmtree(jdir)
            break
        except OSError:
            time.sleep(0.3)
    else:
        shutil.rmtree(jdir, ignore_errors=True)
    with LOCK:
        JOBS.pop(job_id, None)
    return {"ok": True}


def _serve_file(job: Job, filename: str | None, media_type: str,
                download_name: str | None = None) -> FileResponse:
    if not filename:
        raise HTTPException(404, "file not available")
    path = JOBS_DIR / job.id / filename
    if not path.is_file():
        raise HTTPException(404, "file not found on disk")
    kwargs: dict = {"media_type": media_type}
    if download_name:
        kwargs["filename"] = download_name      # Content-Disposition: attachment
    return FileResponse(path, **kwargs)


@app.get("/api/jobs/{job_id}/video")
def job_video(job_id: str):
    job = _job_or_404(job_id)
    return _serve_file(job, job.output_file, "video/mp4")


@app.get("/api/jobs/{job_id}/download")
def job_download(job_id: str):
    job = _job_or_404(job_id)
    return _serve_file(job, job.output_file, "video/mp4",
                       download_name=f"{_safe_stem(job.name)}_captioned.mp4")


@app.get("/api/jobs/{job_id}/ass")
def job_ass(job_id: str):
    job = _job_or_404(job_id)
    return _serve_file(job, job.ass_file, "application/octet-stream",
                       download_name=f"{_safe_stem(job.name)}_captioned.ass")


@app.get("/api/jobs/{job_id}/words")
def job_words(job_id: str, original: bool = False):
    """The editable transcript; ?original=1 returns the pre-edit AI version."""
    job = _job_or_404(job_id)
    jdir = JOBS_DIR / job.id
    path = jdir / "words.orig.json"
    if not original or not path.is_file():
        path = jdir / "words.json"
    if not path.is_file():
        raise HTTPException(404, "no transcript stored for this job")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(500, "stored transcript is unreadable")
    return {"words": data.get("words", []), "edited": job.edited,
            "duration": job.duration}


@app.post("/api/jobs/{job_id}/words")
def rerender_with_words(job_id: str, payload: dict = Body(...)):
    """
    Save a corrected transcript and queue a re-render. Whisper is skipped
    (add_captions.py --words-json), so this is essentially encode-only.
    The first edit backs up the AI transcript to words.orig.json.
    """
    job = _job_or_404(job_id)
    with LOCK:
        if job.status in ("queued", "processing"):
            raise HTTPException(409, "job is still running — wait for it to finish")
        if not job.input_file or not (JOBS_DIR / job.id / job.input_file).is_file():
            raise HTTPException(409, "original input video is no longer stored")
    words = clean_words(payload)

    jdir = JOBS_DIR / job.id
    words_path = jdir / "words.json"
    orig_path = jdir / "words.orig.json"
    try:
        if words_path.is_file() and not orig_path.is_file():
            shutil.copy2(words_path, orig_path)
        words_path.write_text(json.dumps({"words": words}, ensure_ascii=False,
                                         indent=1), encoding="utf-8")
    except OSError as e:
        raise HTTPException(500, f"could not store the edited transcript: {e}")

    with LOCK:
        job.status = "queued"
        job.stage = 0
        job.stage_label = "Waiting in queue"
        job.progress = 0.0
        job.error = None
        job.started = None
        job.finished = None
        job.log = []
        job.edited = True
        job.words_file = words_path.name
    save_job(job)
    job_queue.put(job.id)
    return job.to_dict(log_lines=0)


# frontend (mounted last so /api/* wins)
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")


# --------------------------------------------------------------------------
# Startup
# --------------------------------------------------------------------------

JOBS_DIR.mkdir(parents=True, exist_ok=True)
load_existing_jobs()
threading.Thread(target=worker_loop, daemon=True, name="caption-worker").start()


def main() -> None:
    ap = argparse.ArgumentParser(description="Web UI for add_captions.py")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (0.0.0.0 to allow other devices)")
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("PORT", "8765")))
    ap.add_argument("--no-browser", action="store_true",
                    help="do not open the browser automatically")
    a = ap.parse_args()

    url = f"http://{'127.0.0.1' if a.host in ('0.0.0.0', '::') else a.host}:{a.port}/"
    print(f"AddCaptionVideos web UI: {url}  (Ctrl+C to stop)")
    if not a.no_browser:
        threading.Timer(1.0, webbrowser.open, args=[url]).start()
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
