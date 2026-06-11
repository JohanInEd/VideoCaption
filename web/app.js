"use strict";

/* Mirrors HIGHLIGHT_COLORS in add_captions.py */
const COLORS = {
  yellow: "#FFE000",
  green:  "#00FF66",
  cyan:   "#00E5FF",
  orange: "#FF9100",
  red:    "#FF3B30",
  pink:   "#FF4FA3",
};

const $  = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const els = {
  drop:       $("#drop"),
  fileInput:  $("#file-input"),
  uploads:    $("#uploads"),
  model:      $("#opt-model"),
  language:   $("#opt-language"),
  device:     $("#opt-device"),
  animation:  $("#opt-animation"),
  font:       $("#opt-font"),
  maxWords:   $("#opt-max-words"),
  popScale:   $("#opt-pop-scale"),
  fontScale:  $("#opt-font-scale"),
  uppercase:  $("#opt-uppercase"),
  customWrap: $(".custom-color"),
  customColor: $("#opt-custom-color"),
  swatches:   $("#swatches"),
  jobs:       $("#jobs"),
  empty:      $("#empty"),
  toast:      $("#toast"),
};

let highlight = "yellow";          // color name, or "#RRGGBB" when custom

/* ------------------------------ options UI ------------------------------ */

for (const [name, hex] of Object.entries(COLORS)) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "swatch" + (name === highlight ? " sel" : "");
  b.style.background = hex;
  b.title = name;
  b.addEventListener("click", () => {
    highlight = name;
    $$(".swatch").forEach(s => s.classList.toggle("sel", s === b));
    els.customWrap.classList.remove("sel");
  });
  els.swatches.appendChild(b);
}

els.customColor.addEventListener("input", () => {
  highlight = els.customColor.value.toUpperCase();
  $$(".swatch").forEach(s => s.classList.remove("sel"));
  els.customWrap.classList.add("sel");
});

const hlHex = () => COLORS[highlight] || highlight;
const positionValue = () =>
  ($('#opt-position input:checked') || {}).value || "lower";

els.maxWords.addEventListener("input", () => {
  $("#out-max-words").textContent = els.maxWords.value;
});
els.popScale.addEventListener("input", () => {
  $("#out-pop-scale").textContent = els.popScale.value + "%";
});
els.fontScale.addEventListener("input", () => {
  $("#out-font-scale").textContent =
    (parseFloat(els.fontScale.value) * 100).toFixed(1) + "% of height";
});

function currentParams() {
  return {
    model:      els.model.value,
    language:   els.language.value,
    device:     els.device.value,
    position:   positionValue(),
    animation:  els.animation.value,
    highlight:  highlight,
    font:       els.font.value.trim(),
    font_scale: els.fontScale.value,
    max_words:  els.maxWords.value,
    pop_scale:  els.popScale.value,
    uppercase:  String(els.uppercase.checked),
  };
}

/* ----------------------------- style preview ---------------------------- */

const PV_WORDS = ["make", "your", "videos", "pop"];
let pvIdx = 0;

(function buildPreview() {
  const box = $("#preview");
  for (const w of PV_WORDS) {
    const span = document.createElement("span");
    span.className = "pv-w";
    span.textContent = w;
    box.appendChild(span);
  }
})();

function applyPreviewStyle() {
  const box = $("#preview");
  box.style.fontSize = Math.round(parseFloat(els.fontScale.value) * 430) + "px";
  box.style.textTransform = els.uppercase.checked ? "uppercase" : "none";
  box.classList.toggle("center", positionValue() === "center");
}
["input", "change"].forEach(ev => {
  els.fontScale.addEventListener(ev, applyPreviewStyle);
  els.uppercase.addEventListener(ev, applyPreviewStyle);
  $("#opt-position").addEventListener(ev, applyPreviewStyle);
});
applyPreviewStyle();

/* karaoke and box ignore the pop scale — grey the slider out for them */
function syncAnimUi() {
  const noPop = ["karaoke", "box"].includes(els.animation.value);
  els.popScale.disabled = noPop;
  els.popScale.closest(".opt").classList.toggle("dim", noPop);
}
els.animation.addEventListener("change", syncAnimUi);
syncAnimUi();

/* step the active word every tick, approximating the selected preset */
setInterval(() => {
  const words = $$(".pv-w");
  const anim = els.animation.value;
  const idx = pvIdx % words.length;
  const pop = parseInt(els.popScale.value, 10) / 100;
  words.forEach((w, j) => {
    w.className = "pv-w";
    w.style.color = "";
    w.style.transform = "";
    w.style.background = "";
    w.style.backgroundImage = "";
    if (anim === "karaoke" && j < idx) w.style.color = hlHex();  // stays filled
  });
  const w = words[idx];
  if (anim === "karaoke") {
    w.classList.add("kf");
    w.style.backgroundImage = `linear-gradient(90deg, ${hlHex()} 50%, #fff 50%)`;
  } else if (anim === "box") {
    w.classList.add("boxed");
    w.style.background = hlHex();
  } else if (anim === "bounce") {
    w.style.color = hlHex();
    w.style.setProperty("--pv-pop", pop);
    w.style.setProperty("--pv-over", pop + 0.15);
    w.classList.add("bounce");
  } else {                                       // pop
    w.style.color = hlHex();
    w.style.transform = `scale(${pop})`;
  }
  pvIdx++;
}, 520);

/* -------------------------------- uploads ------------------------------- */

els.drop.addEventListener("click", () => els.fileInput.click());
els.drop.addEventListener("keydown", e => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); els.fileInput.click(); }
});
els.fileInput.addEventListener("change", () => {
  uploadFiles(els.fileInput.files);
  els.fileInput.value = "";
});
["dragover", "dragenter"].forEach(ev =>
  els.drop.addEventListener(ev, e => { e.preventDefault(); els.drop.classList.add("over"); }));
["dragleave", "drop"].forEach(ev =>
  els.drop.addEventListener(ev, e => { e.preventDefault(); els.drop.classList.remove("over"); }));
els.drop.addEventListener("drop", e => uploadFiles(e.dataTransfer.files));

function uploadFiles(fileList) {
  for (const f of fileList) uploadFile(f);
}

function uploadFile(file) {
  const row = document.createElement("div");
  row.className = "upl";
  const name = document.createElement("span");
  name.className = "upl-name";
  name.textContent = file.name;
  const bar = document.createElement("div");
  bar.className = "upl-bar";
  bar.appendChild(document.createElement("i"));
  row.append(name, bar);
  els.uploads.appendChild(row);

  const fd = new FormData();
  fd.append("file", file);
  for (const [k, v] of Object.entries(currentParams())) fd.append(k, v);

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/jobs");
  xhr.upload.onprogress = e => {
    if (e.lengthComputable)
      bar.firstChild.style.width = (e.loaded / e.total * 100) + "%";
  };
  xhr.onload = () => {
    row.remove();
    if (xhr.status >= 200 && xhr.status < 300) {
      tickSoon();
    } else {
      let msg = "upload failed (" + xhr.status + ")";
      try { msg = JSON.parse(xhr.responseText).detail || msg; } catch {}
      toast(file.name + ": " + msg);
    }
  };
  xhr.onerror = () => { row.remove(); toast(file.name + ": network error"); };
  xhr.send(fd);
}

/* ------------------------------- job list ------------------------------- */

const cards = new Map();           // job id -> {card, done, logOpen}
let pollTimer = null;

async function tick() {
  clearTimeout(pollTimer);
  let active = false;
  try {
    const res = await fetch("/api/jobs");
    const data = await res.json();
    render(data.jobs);
    active = data.jobs.some(j => j.status === "queued" || j.status === "processing");
  } catch { /* server unreachable — keep retrying quietly */ }
  pollTimer = setTimeout(tick, active ? 1200 : 4000);
}
function tickSoon() { clearTimeout(pollTimer); tick(); }

function render(jobs) {
  const seen = new Set();
  // oldest first + prepend → newest ends up on top; existing cards never move
  for (const job of [...jobs].reverse()) {
    seen.add(job.id);
    let entry = cards.get(job.id);
    if (!entry) {
      entry = buildCard(job);
      cards.set(job.id, entry);
      els.jobs.prepend(entry.card);
    }
    updateCard(entry, job);
  }
  for (const [id, entry] of cards) {
    if (!seen.has(id)) { entry.card.remove(); cards.delete(id); }
  }
  els.empty.style.display = jobs.length ? "none" : "block";
}

function chip(text, dotColor) {
  const c = document.createElement("span");
  c.className = "chip";
  if (dotColor) {
    const d = document.createElement("i");
    d.className = "dot";
    d.style.background = dotColor;
    c.appendChild(d);
  }
  c.appendChild(document.createTextNode(text));
  return c;
}

function buildCard(job) {
  const card = document.createElement("article");
  card.className = "job";
  card.dataset.id = job.id;
  card.innerHTML = `
    <div class="job-head">
      <div class="job-title">
        <strong class="job-name"></strong>
        <span class="badge"></span>
      </div>
      <div class="job-actions">
        <button class="icon-btn log-btn" title="Show log">&#8801;</button>
        <button class="icon-btn del-btn" title="Delete job">&#10005;</button>
      </div>
    </div>
    <div class="chips"></div>
    <div class="prog-row">
      <div class="prog"><i></i></div>
      <span class="prog-label"></span>
      <div class="live-line" hidden></div>
    </div>
    <pre class="log" hidden></pre>
    <div class="err" hidden></div>
    <div class="result" hidden></div>`;

  $(".job-name", card).textContent = job.name;

  const p = job.params || {};
  const anim = p.animation || "pop";
  const chipsEl = $(".chips", card);
  chipsEl.append(
    chip("model " + (p.model || "?")),
    chip(p.language ? "lang " + p.language : "auto language"),
    chip(p.position === "center" ? "centered" : "lower third"),
    chip("anim " + anim),
    chip(p.max_words + " words/page"),
  );
  if (anim === "pop" || anim === "bounce")   // others ignore the pop scale
    chipsEl.append(chip("pop " + p.pop_scale + "%"));
  chipsEl.append(
    chip(COLORS[p.highlight] ? p.highlight : p.highlight,
         COLORS[p.highlight] || p.highlight),
  );
  if (job.duration) chipsEl.append(chip(fmtDur(job.duration)));

  const entry = { card, done: false, logOpen: false, lastJob: job };

  $(".log-btn", card).addEventListener("click", () => {
    entry.logOpen = !entry.logOpen;
    $(".log-btn", card).classList.toggle("active", entry.logOpen);
    updateCard(entry, entry.lastJob);
  });
  $(".del-btn", card).addEventListener("click", async () => {
    const running = ["queued", "processing"].includes(entry.lastJob.status);
    if (!confirm(`Delete job "${job.name}"${running ? " (still running)" : ""}?`)) return;
    try { await fetch("/api/jobs/" + job.id, { method: "DELETE" }); } catch {}
    tickSoon();
  });

  return entry;
}

function updateCard(entry, job) {
  entry.lastJob = job;
  const { card } = entry;

  const badge = $(".badge", card);
  badge.textContent = job.status;
  badge.className = "badge " + job.status;

  // progress
  const progRow = $(".prog-row", card);
  const running = job.status === "queued" || job.status === "processing";
  progRow.style.display = running ? "" : "none";
  if (running) {
    const pct = Math.round((job.progress || 0) * 100);
    $(".prog i", card).style.width = pct + "%";
    $(".prog", card).classList.toggle(
      "indet", job.status === "processing" && job.stage === 5);
    $(".prog-label", card).textContent =
      job.status === "queued" ? "Waiting in queue…"
                              : `${job.stage_label} — ${pct}%`;
    const live = $(".live-line", card);
    const last = (job.log || []).at(-1);
    live.hidden = !(job.status === "processing" && last);
    if (!live.hidden) live.textContent = last;
  }

  // log
  const pre = $(".log", card);
  const showLog = entry.logOpen || job.status === "error";
  pre.hidden = !showLog;
  if (showLog) {
    const pinned = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    const text = (job.log || []).join("\n");
    if (pre.textContent !== text) {
      pre.textContent = text;
      if (pinned) pre.scrollTop = pre.scrollHeight;
    }
  }

  // error
  const err = $(".err", card);
  err.hidden = job.status !== "error";
  if (job.status === "error") err.textContent = job.error || "Processing failed.";

  // job went back to the queue (edited re-render) — clear the stale result
  if (entry.done && job.status !== "done") {
    entry.done = false;
    const res = $(".result", card);
    res.hidden = true;
    res.innerHTML = "";
    const ed = $(".editor", card);
    if (ed) ed.remove();
  }

  // finished result (built once so the <video> never resets while polling)
  if (job.status === "done" && !entry.done) {
    entry.done = true;
    const res = $(".result", card);
    res.hidden = false;

    // ?t= busts the browser cache after a re-render (same URL, new file)
    const v = Math.round(job.finished || 0);
    const video = document.createElement("video");
    video.controls = true;
    video.preload = "metadata";
    video.src = `/api/jobs/${job.id}/video?t=${v}`;

    const row = document.createElement("div");
    row.className = "dl-row";
    const dl = document.createElement("a");
    dl.className = "btn primary";
    dl.href = `/api/jobs/${job.id}/download?t=${v}`;
    dl.textContent = "Download video";
    row.appendChild(dl);
    if (job.has_words) {
      const ed = document.createElement("button");
      ed.className = "btn";
      ed.textContent = "Edit text";
      ed.title = "Fix the transcript and re-render (no re-transcription)";
      ed.addEventListener("click", () => toggleEditor(entry));
      row.appendChild(ed);
    }
    if (job.has_ass) {
      const ass = document.createElement("a");
      ass.className = "btn";
      ass.href = `/api/jobs/${job.id}/ass?t=${v}`;
      ass.textContent = "Subtitles (.ass)";
      row.appendChild(ass);
    }
    const meta = document.createElement("span");
    meta.className = "meta";
    const bits = [];
    if (job.started && job.finished) bits.push("done in " + fmtDur(job.finished - job.started));
    if (job.detected_language) bits.push("language: " + job.detected_language);
    if (job.edited) bits.push("edited text");
    meta.textContent = bits.join(" · ");
    row.appendChild(meta);

    res.append(video, row);
  }
}

/* ----------------------------- text editor ------------------------------ */
/* Word-level transcript editor: every word is a small input.
   - retype a word to fix it
   - put spaces inside one box to split its time across several words
   - empty a box to drop that word
   - "+ Add words at end" appends words the AI missed at the tail            */

const fmtTs = s => (Math.round(s * 100) / 100) + "s";

function wordInput(w) {
  const inp = document.createElement("input");
  inp.type = "text";
  inp.className = "word-in";
  inp.value = w.text;
  inp.dataset.start = w.start;
  inp.dataset.end = w.end;
  inp.title = fmtTs(w.start) + " – " + fmtTs(w.end);
  const fit = () => { inp.style.width = Math.max(2, inp.value.length + 1) + "ch"; };
  inp.addEventListener("input", fit);
  fit();
  return inp;
}

/* One box containing "two words": share its time span out proportionally. */
function splitSpan(tokens, start, end) {
  const total = tokens.reduce((s, t) => s + t.length, 0) || tokens.length;
  const span = Math.max(end - start, 0.05 * tokens.length);
  const out = [];
  let t = start;
  for (const tok of tokens) {
    const d = Math.max(span * (tok.length / total), 0.05);
    out.push({ start: +t.toFixed(3), end: +(t + d).toFixed(3), text: tok });
    t += d;
  }
  return out;
}

async function fetchWords(jobId, original) {
  const res = await fetch(`/api/jobs/${jobId}/words${original ? "?original=1" : ""}`);
  if (!res.ok) throw new Error("could not load the transcript");
  return (await res.json()).words || [];
}

async function toggleEditor(entry) {
  const card = entry.card;
  const existing = $(".editor", card);
  if (existing) { existing.remove(); return; }

  const job = entry.lastJob;
  let words;
  try { words = await fetchWords(job.id, false); }
  catch { toast("Could not load the transcript for this job."); return; }

  const ed = document.createElement("div");
  ed.className = "editor";
  ed.innerHTML = `
    <p class="ed-hint">Fix what the AI got wrong: click a word and retype it.
      Type <b>spaces</b> inside a box to split it into several words,
      <b>empty</b> a box to remove that word. Hover a word to see its timing.
      Style settings stay the same; only the encode is redone.</p>
    <div class="words-wrap"></div>
    <div class="ed-actions">
      <button class="btn primary ed-save" type="button">Save &amp; re-render</button>
      <button class="btn ed-add" type="button">+ Add words at end</button>
      <button class="btn ed-reset" type="button" title="Discard edits and reload the AI transcript">Reset to AI text</button>
      <button class="btn ed-cancel" type="button">Cancel</button>
    </div>`;

  const wrap = $(".words-wrap", ed);
  const fill = ws => { wrap.innerHTML = ""; for (const w of ws) wrap.appendChild(wordInput(w)); };
  fill(words);

  $(".ed-add", ed).addEventListener("click", () => {
    const inputs = $$(".word-in", ed);
    let start = inputs.length ? parseFloat(inputs[inputs.length - 1].dataset.end) + 0.05 : 0.1;
    let end = start + 0.6;
    if (job.duration) {                          // keep new words inside the video
      start = Math.min(start, Math.max(job.duration - 0.45, 0));
      end = Math.min(end, job.duration);
    }
    const inp = wordInput({ start: +start.toFixed(3), end: +end.toFixed(3), text: "" });
    wrap.appendChild(inp);
    inp.focus();
  });

  $(".ed-reset", ed).addEventListener("click", async () => {
    try { fill(await fetchWords(job.id, true)); }
    catch { toast("Could not load the original transcript."); }
  });

  $(".ed-cancel", ed).addEventListener("click", () => ed.remove());

  $(".ed-save", ed).addEventListener("click", async () => {
    const out = [];
    for (const inp of $$(".word-in", ed)) {
      const tokens = inp.value.trim().split(/\s+/).filter(Boolean);
      if (!tokens.length) continue;              // emptied box = word removed
      const start = parseFloat(inp.dataset.start);
      const end = parseFloat(inp.dataset.end);
      if (tokens.length === 1) out.push({ start, end, text: tokens[0] });
      else out.push(...splitSpan(tokens, start, end));
    }
    if (!out.length) { toast("Add at least one word before re-rendering."); return; }

    const btn = $(".ed-save", ed);
    btn.disabled = true;
    btn.textContent = "Queuing…";
    try {
      const res = await fetch(`/api/jobs/${job.id}/words`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ words: out }),
      });
      if (!res.ok) {
        let msg = "re-render failed (" + res.status + ")";
        try { msg = (await res.json()).detail || msg; } catch {}
        throw new Error(msg);
      }
      ed.remove();
      tickSoon();                                // card flips back to queued
    } catch (e) {
      toast(String(e.message || e));
      btn.disabled = false;
      btn.textContent = "Save & re-render";
    }
  });

  $(".result", card).after(ed);
  ed.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* --------------------------------- misc --------------------------------- */

function fmtDur(s) {
  s = Math.round(s);
  return s < 60 ? s + "s" : Math.floor(s / 60) + "m " + (s % 60) + "s";
}

let toastTimer = null;
function toast(msg) {
  els.toast.textContent = msg;
  els.toast.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.remove("show"), 5000);
}

tick();
