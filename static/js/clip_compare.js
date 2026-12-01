// The Compare page (after common.js)

const DRIFT = 0.05;       // While playing, re-seek the hidden video when it's more than ~3 frames off
const MAX_ZOOM = 4;       // Times actual pixels
const state = {
  clips: [], tested: {}, variants: [], clip: null, encodes: [], variant: store.get("compareVariant"),
  showEncode: false, blind: false, blindSwap: false, revealed: false, playing: false, loop: true,
  scale: 1, tx: 0, ty: 0, base: { width: 0, height: 0 }, mouse: null,
};
const A = $("#va"), B = $("#vb");  // The original & the selected encode
const view = $("#view"), layer = $("#layer");
const shown = () => state.showEncode ? B : A;
const hidden = () => state.showEncode ? A : B;
const variantInfo = key => state.variants.find(v => v.key === key);
const selected = () => state.encodes.find(e => e.variant === state.variant && e.status === "done" && e.file_name);
const fmtTime = s => `${Math.floor(s / 60)}:${(s % 60).toFixed(2).padStart(5, "0")}`;

////////////////////////////////////////////////////////////////////////////////////////////////////
// Clips & encodes

async function loadClips() {
  const [clips, tested, variants] = await Promise.all([api("/api/clips"), api("/api/compare"), api("/api/compare/variants")]);
  state.clips = clips; state.tested = tested; state.variants = variants;
  const option = c => `<option value="${esc(c.stem)}">${esc(c.stem)}${tested[c.stem.toLowerCase()] ? ` (${tested[c.stem.toLowerCase()].length})` : ""}</option>`;
  const withEncodes = clips.filter(c => tested[c.stem.toLowerCase()]);
  const without = clips.filter(c => !tested[c.stem.toLowerCase()]);
  $("#clip").innerHTML = (withEncodes.length ? `<optgroup label="Tested">${withEncodes.map(option).join("")}</optgroup>` : "")
    + `<optgroup label="Untested">${without.map(option).join("")}</optgroup>`;
  if (state.clip) $("#clip").value = state.clip.stem;
}

const clipOrder = () => [...$("#clip").options].map(o => o.value);

async function selectClip(stem) {
  const detail = await api(`/api/compare/${enc(stem)}`);
  const changed = state.clip?.stem !== detail.stem;
  state.clip = detail;
  state.encodes = detail.encodes;
  $("#clip").value = detail.stem;
  history.replaceState(null, "", `#${enc(detail.stem)}`);
  store.set("compareClip", detail.stem);
  $("#subtitle").textContent = `${detail.width}×${detail.height} · ${detail.fps.toFixed(2)} fps · ${detail.size_mb.toFixed(1)} MiB`;
  if (changed) {
    pause();
    A.src = `/media/clips/${enc(detail.file_name)}`;
    B.removeAttribute("src"); B.load();
    state.loadedEncode = null;
  }
  if (!selected()) state.variant = state.encodes.find(e => e.status === "done")?.variant ?? state.variant;
  renderVariants();
  loadEncode(changed);
  schedulePoll();
}

function loadEncode(resetZoom = false) {
  const encode = selected();
  const file = encode?.file_name ?? null;
  if (file !== state.loadedEncode) {
    state.loadedEncode = file;
    if (file) {
      const time = A.currentTime;
      B.src = `/media/compare/${enc(file)}`;
      B.addEventListener("loadedmetadata", () => { B.currentTime = time; if (state.playing) B.play().catch(() => {}); }, { once: true });
    } else {
      B.removeAttribute("src"); B.load();
      state.showEncode = false;
      stack();
    }
  }
  state.aspect = state.clip.width / state.clip.height;
  $("#empty").style.display = file ? "none" : "";
  $("#empty").textContent = state.encodes.some(e => e.status === "done")
    ? "Pick an encode above" : "No test encodes of this clip yet: encode one above (they're kept in the clips folder's Compare\\ subfolder)";
  layout(resetZoom);
  renderLabel();
}

function renderVariants() {
  const original = state.clip.size_mb;
  const chips = state.encodes.map(encode => {
    const info = variantInfo(encode.variant);
    const ready = encode.status === "done";
    let stats;
    if (ready) {
      stats = `<b>${encode.size_mb.toFixed(1)} MiB</b> · ${(100 * encode.size_mb / original).toFixed(0)}% · `
        + (encode.vmaf != null ? `VMAF <b>${encode.vmaf.toFixed(2)}</b>` : encode.scoring ? "Measuring VMAF…"
          : `<button class="small" data-encode="${encode.variant}" title="Score it against the original">Measure VMAF</button>`);
    } else if (encode.status === "encoding") {
      stats = `Encoding ${(encode.progress * 100).toFixed(0)}% <span class="bar"><div style="width:${encode.progress * 100}%"></div></span>`;
    } else if (encode.status === "queued") {
      stats = "Queued…";
    } else {
      stats = `<button class="small" data-encode="${encode.variant}">${encode.status === "failed" ? "Retry" : "Encode"}</button> ${esc(info.note)}`;
    }
    return `<div class="variant ${ready ? "ready" : ""} ${ready && encode.variant === state.variant ? "on" : ""}" data-variant="${encode.variant}" title="${esc(info.note)}">
      <span class="name">${esc(info.label)}${ready ? `<button class="x" data-recycle="${encode.variant}" title="Move this encode to the Recycle Bin">×</button>` : ""}</span>
      <span class="stats">${stats}</span>
      ${encode.status === "failed" ? `<span class="error">${esc(encode.error)}</span>` : ""}
    </div>`;
  });
  const missing = state.encodes.filter(e => e.status === "missing" || e.status === "failed").length;
  $("#variants").innerHTML = chips.join("") + (missing > 1 ? `<button class="all" id="encode-all">Encode All</button>` : "");
}

$("#variants").addEventListener("click", async event => {
  const target = event.target;
  try {
    if (target.dataset.encode) {
      await api(`/api/compare/${enc(state.clip.stem)}/${target.dataset.encode}`, { method: "POST" });
    } else if (target.id === "encode-all") {
      for (const e of state.encodes.filter(e => e.status === "missing" || e.status === "failed")) {
        await api(`/api/compare/${enc(state.clip.stem)}/${e.variant}`, { method: "POST" });
      }
    } else if (target.dataset.recycle) {
      const label = variantInfo(target.dataset.recycle).label;
      if (!confirm(`Move the ${label} encode of ${state.clip.stem} to the Recycle Bin?`)) return;
      if (target.dataset.recycle === state.variant) { state.loadedEncode = null; B.removeAttribute("src"); B.load(); }
      await api(`/api/compare/${enc(state.clip.stem)}/${target.dataset.recycle}`, { method: "DELETE" });
    } else {
      const chip = target.closest(".variant.ready");
      if (chip) chooseVariant(chip.dataset.variant);
      return;
    }
  } catch (error) {
    alert(error.message);
  }
  await refresh();
});

function chooseVariant(key) {
  state.variant = key;
  store.set("compareVariant", key);
  // Show the encode just picked (not in a blind test, where that would give away which is which)
  if (!state.blind) {
    state.showEncode = true;
    stack();
  }
  renderVariants();
  loadEncode();
}

function stepVariant(direction) {
  const ready = state.encodes.filter(e => e.status === "done");
  if (!ready.length) return;
  const index = ready.findIndex(e => e.variant === state.variant);
  chooseVariant(ready[(index + direction + ready.length) % ready.length].variant);
}

async function refresh() {
  const before = state.encodes.filter(e => e.status === "done").length;
  await selectClip(state.clip.stem);
  if (state.encodes.filter(e => e.status === "done").length !== before) await loadClips();  // Update the counts
}

let pollTimer = null;
function schedulePoll() {
  clearTimeout(pollTimer);
  if (state.encodes.some(e => ["queued", "encoding"].includes(e.status) || e.scoring)) {
    pollTimer = setTimeout(() => refresh().catch(console.error), 1000);
  }
}

////////////////////////////////////////////////////////////////////////////////////////////////////
// Keeping the two videos on the same frame. Both always play together; whichever is on top leads, and the other is
// re-seeked if it drifts. Paused, both are seeked to the middle of the same frame (the encodes keep the original's
// timestamps, or round them by a few ms), and the hidden one is re-seeked if it still shows a different frame.

const frameLength = () => 1 / (state.clip?.fps || 60);
// The middle of the frame showing at `time`, on the originals' 1001/60000 s grid (close enough to their timing to land
// well inside the right frame)
function frameMiddle(time) {
  const fps = Math.round((state.clip?.fps || 60) * 1.001) / 1.001;
  return (Math.floor(time * fps + 1e-6) + 0.5) / fps;
}

function seekBoth(time) {
  const t = state.playing ? clamp(time, 0, A.duration || 0) : clamp(frameMiddle(time), 0, A.duration || 0);
  A.currentTime = t;
  if (B.getAttribute("src")) B.currentTime = t;
  renderTime(t);
}

function play() {
  if (!A.getAttribute("src")) return;
  state.playing = true;
  A.play().catch(() => {});
  if (B.getAttribute("src")) B.play().catch(() => {});
  $("#play").textContent = "⏸";
}

function pause() {
  state.playing = false;
  A.pause(); B.pause();
  $("#play").textContent = "▶";
  if (A.getAttribute("src")) seekBoth(shown().frameTime ?? shown().currentTime);
}

const togglePlay = () => state.playing ? pause() : play();

function stepFrame(direction) {
  if (state.playing) pause();
  seekBoth((shown().frameTime ?? shown().currentTime) + direction * frameLength());
}

let resyncAfter = 0;
function watchFrames(video) {
  const onFrame = (now, meta) => {
    video.frameTime = meta.mediaTime;
    const other = video === A ? B : A;
    if (!state.playing && other.getAttribute("src") && !video.seeking && !other.seeking && other.frameTime != null
        && Math.abs(other.frameTime - meta.mediaTime) > frameLength() / 2) {
      hidden().currentTime = shown().frameTime + frameLength() / 2;  // Paused on different frames: line the hidden one up
    }
    if (video === shown()) renderTime(meta.mediaTime);
    video.requestVideoFrameCallback(onFrame);
  };
  video.requestVideoFrameCallback(onFrame);
}
watchFrames(A);
watchFrames(B);

// While playing, keep the hidden one with the one on top (on a timer: frame callbacks stop while the page isn't shown)
setInterval(() => {
  const lead = shown(), other = hidden();
  if (!state.playing || !other.getAttribute("src") || other.seeking || lead.seeking || performance.now() < resyncAfter) return;
  if (other.paused && !other.ended) other.play().catch(() => {});
  if (Math.abs(other.currentTime - lead.currentTime) > DRIFT) {
    other.currentTime = lead.currentTime + 0.03;  // A little ahead: it takes a moment to get there
    resyncAfter = performance.now() + 1000;
  }
}, 200);

for (const video of [A, B]) {
  video.addEventListener("ended", () => {
    if (video !== shown()) return;
    if (state.loop) { seekBoth(0); play(); } else pause();
  });
  video.addEventListener("seeking", renderLabel);
  video.addEventListener("seeked", renderLabel);
  video.addEventListener("loadeddata", renderLabel);
  video.addEventListener("loadedmetadata", () => { $("#scrub").max = A.duration || 1; layout(); renderTime(A.currentTime); });
}

function renderTime(t) {
  $("#time").textContent = `${fmtTime(t)} / ${fmtTime(A.duration || 0)}`;
  if (document.activeElement !== $("#scrub") || !scrubbing) $("#scrub").value = t;
}

let scrubbing = false;
$("#scrub").addEventListener("pointerdown", () => { scrubbing = true; });
$("#scrub").addEventListener("pointerup", () => { scrubbing = false; });
$("#scrub").addEventListener("input", event => seekBoth(Number(event.target.value)));
$("#play").addEventListener("click", togglePlay);

////////////////////////////////////////////////////////////////////////////////////////////////////
// Flipping & the label

// The shown one goes on top (both need the class: otherwise the encode, later in the page, would cover the original)
function stack() {
  A.classList.toggle("top", !state.showEncode);
  B.classList.toggle("top", state.showEncode);
}
stack();

function flip() {
  if (!B.getAttribute("src")) return;
  state.showEncode = !state.showEncode;
  stack();
  // The one now on top leads while playing (see watchFrames); paused, both are already on the same frame
  renderLabel();
}

function renderLabel() {
  const label = $("#label");
  const encode = selected();
  if (!state.clip || !encode) { label.style.display = "none"; return; }
  label.style.display = "";
  const loading = shown().seeking || shown().readyState < 2 ? " <small>Loading…</small>" : "";
  if (state.blind && !state.revealed) {
    // In a blind test the two are "1" and "2", randomly assigned when it starts
    const number = (state.showEncode !== state.blindSwap) ? 2 : 1;
    label.className = "label blind";
    label.innerHTML = `Video ${number}${loading}`;
  } else if (state.showEncode) {
    label.className = "label enc";
    label.innerHTML = `${esc(variantInfo(encode.variant).label)}<small>${encode.size_mb.toFixed(1)} MiB · ${(100 * encode.size_mb / state.clip.size_mb).toFixed(0)}%${encode.vmaf != null ? ` · VMAF ${encode.vmaf.toFixed(2)}` : ""}</small>${loading}`;
  } else {
    label.className = "label orig";
    label.innerHTML = `Original<small>${state.clip.size_mb.toFixed(1)} MiB</small>${loading}`;
  }
  $("#flip").textContent = state.blind && !state.revealed ? "Flip" : state.showEncode ? "Flip to Original" : "Flip to Encode";
}

function toggleBlind() {
  state.blind = !state.blind;
  state.revealed = false;
  if (state.blind) {
    state.blindSwap = Math.random() < 0.5;
    if (Math.random() < 0.5) flip();  // Don't always start on the original
  }
  $("#blind").classList.toggle("on", state.blind);
  renderLabel();
}

function reveal() {
  if (!state.blind) return;
  state.revealed = !state.revealed;
  renderLabel();
}

$("#flip").addEventListener("click", flip);
$("#blind").addEventListener("click", toggleBlind);
$("#loop").addEventListener("click", () => { state.loop = !state.loop; $("#loop").classList.toggle("on", state.loop); });

////////////////////////////////////////////////////////////////////////////////////////////////////
// Zoom & pan: one transform on the layer holding both videos, so they always line up

const actualScale = () => (state.clip?.width || 1) / (state.base.width * devicePixelRatio || 1);

function layout(resetZoom = false) {
  const vw = view.clientWidth, vh = view.clientHeight;
  if (!vw || !vh || !state.aspect) return;
  const previous = state.base.width;
  const width = Math.min(vw, vh * state.aspect);
  state.base = { width, height: width / state.aspect };
  layer.style.width = `${state.base.width}px`;
  layer.style.height = `${state.base.height}px`;
  if (resetZoom || !previous) state.scale = 1;
  else { const ratio = width / previous; state.tx *= ratio; state.ty *= ratio; }
  applyTransform();
}

function applyTransform() {
  const vw = view.clientWidth, vh = view.clientHeight;
  const width = state.base.width * state.scale, height = state.base.height * state.scale;
  state.tx = width <= vw ? (vw - width) / 2 : clamp(state.tx, vw - width, 0);
  state.ty = height <= vh ? (vh - height) / 2 : clamp(state.ty, vh - height, 0);
  layer.style.transform = `translate(${state.tx}px, ${state.ty}px) scale(${state.scale})`;
  const pixels = state.scale / actualScale();
  $("#zoom").textContent = state.scale === 1 ? `Fit (${(pixels * 100).toFixed(0)}% of actual pixels)` : `${(pixels * 100).toFixed(0)}% of actual pixels`;
}

function zoomTo(scale, x = view.clientWidth / 2, y = view.clientHeight / 2) {
  const next = clamp(scale, 1, Math.max(1, actualScale() * MAX_ZOOM));
  state.tx = x - (x - state.tx) * next / state.scale;
  state.ty = y - (y - state.ty) * next / state.scale;
  state.scale = next;
  applyTransform();
}

const zoomPoint = () => state.mouse ? [state.mouse.x, state.mouse.y] : [];
const toggleActual = (x, y) => zoomTo(Math.abs(state.scale - actualScale()) < 0.01 ? 1 : actualScale(), x, y);

view.addEventListener("wheel", event => {
  event.preventDefault();
  const rect = view.getBoundingClientRect();
  zoomTo(state.scale * Math.exp(-event.deltaY * 0.0015), event.clientX - rect.left, event.clientY - rect.top);
}, { passive: false });

view.addEventListener("pointermove", event => {
  const rect = view.getBoundingClientRect();
  state.mouse = { x: event.clientX - rect.left, y: event.clientY - rect.top };
});
view.addEventListener("pointerleave", () => { state.mouse = null; });

view.addEventListener("pointerdown", event => {
  if (event.button !== 0) return;
  const start = { x: event.clientX, y: event.clientY, tx: state.tx, ty: state.ty };
  view.setPointerCapture(event.pointerId);
  view.classList.add("dragging");
  const move = e => { state.tx = start.tx + e.clientX - start.x; state.ty = start.ty + e.clientY - start.y; applyTransform(); };
  const up = () => { view.classList.remove("dragging"); view.removeEventListener("pointermove", move); view.removeEventListener("pointerup", up); };
  view.addEventListener("pointermove", move);
  view.addEventListener("pointerup", up);
});

view.addEventListener("dblclick", event => {
  const rect = view.getBoundingClientRect();
  toggleActual(event.clientX - rect.left, event.clientY - rect.top);
});

$("#fit").addEventListener("click", () => zoomTo(1));
$("#actual").addEventListener("click", () => toggleActual());
new ResizeObserver(() => layout()).observe(view);

// Full screen. The Windowed extension fakes it (pinning the element in the window), and reports the change before it
// undoes its styles on the way out, so lay out again once it has.
function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen(); else view.requestFullscreen().catch(() => {});
}
document.addEventListener("fullscreenchange", () => {
  view.classList.toggle("fullscreen", document.fullscreenElement === view);
  layout();
  setTimeout(() => layout());
});
$("#fullscreen").addEventListener("click", toggleFullscreen);

////////////////////////////////////////////////////////////////////////////////////////////////////
// Volume (shared with the editor)

function renderVolume() {
  $("#mute").textContent = A.muted || A.volume === 0 ? "🔇" : "🔊";
  $("#mute").classList.toggle("on", A.muted);
  $("#volume").value = A.volume;
}
A.muted = store.get("muted") === "1";
A.volume = clamp(Number(store.get("volume") ?? 1) || 0, 0, 1);
renderVolume();
$("#mute").addEventListener("click", () => { A.muted = !A.muted; store.set("muted", A.muted ? "1" : "0"); renderVolume(); });
$("#volume").addEventListener("input", event => {
  A.volume = Number(event.target.value); A.muted = false;
  store.set("volume", String(A.volume)); store.set("muted", "0"); renderVolume();
});

////////////////////////////////////////////////////////////////////////////////////////////////////
// Tabs, clip picker & keys

$("#mode-tabs").addEventListener("click", event => {
  const mode = event.target.dataset.mode;
  if (!mode || mode === "compare") return;
  location.href = `/${mode}${state.clip ? `#${enc(state.clip.stem)}` : ""}`;
});
$("#clip").addEventListener("change", event => { selectClip(event.target.value); event.target.blur(); });

function stepClip(direction) {
  const order = clipOrder();
  const index = order.indexOf(state.clip?.stem);
  const next = order[clamp(index + direction, 0, order.length - 1)];
  if (next && next !== state.clip?.stem) selectClip(next);
}
$("#prev-clip").addEventListener("click", () => stepClip(-1));
$("#next-clip").addEventListener("click", () => stepClip(1));

document.addEventListener("keydown", event => {
  if (event.target.matches("select, input:not([type=range])") || event.ctrlKey || event.altKey || event.metaKey) return;
  const handled = {
    " ": togglePlay, o: flip, O: flip,
    ",": () => stepFrame(-1), ".": () => stepFrame(1),
    ArrowLeft: () => seekBoth(shown().currentTime - (event.shiftKey ? 5 : 1)),
    ArrowRight: () => seekBoth(shown().currentTime + (event.shiftKey ? 5 : 1)),
    Home: () => seekBoth(0), End: () => { pause(); seekBoth(A.duration); },
    "+": () => zoomTo(state.scale * 1.5, ...zoomPoint()), "=": () => zoomTo(state.scale * 1.5, ...zoomPoint()),
    "-": () => zoomTo(state.scale / 1.5, ...zoomPoint()), _: () => zoomTo(state.scale / 1.5, ...zoomPoint()),
    "1": () => toggleActual(...zoomPoint()), i: () => zoomTo(1), I: () => zoomTo(1),
    "[": () => stepVariant(-1), "]": () => stepVariant(1),
    n: () => stepClip(1), N: () => stepClip(1), p: () => stepClip(-1), P: () => stepClip(-1),
    b: toggleBlind, B: toggleBlind, r: reveal, R: reveal,
    l: () => $("#loop").click(), L: () => $("#loop").click(),
    f: toggleFullscreen, F: toggleFullscreen,
  }[event.key];
  if (!handled) return;
  if (event.target.matches("button, input[type=range]")) event.target.blur();  // Space would also click it
  handled();
  event.preventDefault();
});

(async () => {
  await loadClips();
  const order = clipOrder();
  const wanted = [decodeURIComponent(location.hash.slice(1)), store.get("compareClip"), order[0]];
  const stem = wanted.find(s => s && order.includes(s));
  if (stem) await selectClip(stem);
  else $("#empty").textContent = "No clips";
})();
