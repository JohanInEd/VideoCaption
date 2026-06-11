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

setInterval(() => {
  const words = $$(".pv-w");
  words.forEach(w => { w.style.color = ""; w.style.transform = ""; });
  const w = words[pvIdx % words.length];
  w.style.color = hlHex();
  w.style.transform = `scale(${parseInt(els.popScale.value, 10) / 100})`;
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
  const chipsEl = $(".chips", card);
  chipsEl.append(
    chip("model " + (p.model || "?")),
    chip(p.language ? "lang " + p.language : "auto language"),
    chip(p.position === "center" ? "centered" : "lower third"),
    chip(p.max_words + " words/page"),
    chip("pop " + p.pop_scale + "%"),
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

  // finished result (built once so the <video> never resets while polling)
  if (job.status === "done" && !entry.done) {
    entry.done = true;
    const res = $(".result", card);
    res.hidden = false;

    const video = document.createElement("video");
    video.controls = true;
    video.preload = "metadata";
    video.src = `/api/jobs/${job.id}/video`;

    const row = document.createElement("div");
    row.className = "dl-row";
    const dl = document.createElement("a");
    dl.className = "btn primary";
    dl.href = `/api/jobs/${job.id}/download`;
    dl.textContent = "Download video";
    row.appendChild(dl);
    if (job.has_ass) {
      const ass = document.createElement("a");
      ass.className = "btn";
      ass.href = `/api/jobs/${job.id}/ass`;
      ass.textContent = "Subtitles (.ass)";
      row.appendChild(ass);
    }
    const meta = document.createElement("span");
    meta.className = "meta";
    const bits = [];
    if (job.started && job.finished) bits.push("done in " + fmtDur(job.finished - job.started));
    if (job.detected_language) bits.push("language: " + job.detected_language);
    meta.textContent = bits.join(" · ");
    row.appendChild(meta);

    res.append(video, row);
  }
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
