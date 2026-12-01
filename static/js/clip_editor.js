// TODO: Slow-motion sub-edit: pick a sub-range inside the selection & a speed, and have the generated clip end with
// that moment replayed in slow motion (needs a matching option on POST /api/clips/{stem}/generate).

// The clip editor & viewer (after common.js)

// Same as clip_library.format_time: 24.8 -> "0.00.24.8"
function rangeTime(seconds) {
  let centis = Math.round(seconds * 100);
  const hours = Math.floor(centis / 360000); centis -= hours * 360000;
  const minutes = Math.floor(centis / 6000); centis -= minutes * 6000;
  const secs = Math.floor(centis / 100); centis -= secs * 100;
  const text = `${hours}.${String(minutes).padStart(2, "0")}.${String(secs).padStart(2, "0")}`;
  return centis ? `${text}.${String(centis).padStart(2, "0")}`.replace(/0+$/, "") : text;
}
// Same as clip_library.preset_suffix
function presetSuffix(preset) {
  if (preset.name === "MCC") return "";
  return preset.name.replace(/^MCC\s*-\s*/, "").replace(/[^\w+]+/g, "-").replace(/^-+|-+$/g, "");
}
const clockTime = seconds => {
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${(seconds - minutes * 60).toFixed(2).padStart(5, "0")}`;
};
const NVIDIA_NAME = /(\d{4})\.(\d\d)\.(\d\d) - (\d\d)\.(\d\d)\.(\d\d)\.\d+\.DVR$/;
// alwaysYear false leaves out the current year
function when(clip, alwaysYear = true) {
  const date = new Date(clip.modified);
  const year = alwaysYear || date.getFullYear() !== new Date().getFullYear() ? "numeric" : undefined;
  return date.toLocaleString(undefined, { month: "short", day: "numeric", year, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}
const displayName = clip => clip.unnamed ? `Unnamed clip` : clip.stem;
// The clip's map: from its carnage report, or else guessed from the video (marked with a "?")
const guessLabel = clip => clip.map_guess ? `${clip.map_guess}?` : "";
const clipMapLabel = clip => clip.game?.map_name ? mapLabel(clip.game) : guessLabel(clip) || (clip.game ? mapLabel(clip.game, "Unknown map") : "");
const GUESS_TITLE = "Guessed from the video (no carnage report names the map)";
const minutesSeconds = seconds => {
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
};

const state = {
  clips: [],
  presets: [],
  jobs: [],
  clip: null,        // ClipDetail of the selected clip
  selecting: null,   // Stem of the clip being loaded, if any
  ranges: { main: { start: 0, end: 0 }, slow: { start: 0, end: 0 } },  // Seconds in the original
  slowmo: false,     // Whether the slow range is replayed (slowed down) after the main one
  slowSpeed: 0.5,
  slowZoom: 1,       // Magnification of the middle of the frame during the slow-mo, e.g. 2.5 = 250%
  active: "main",    // The range being edited & played: "main", or "slow" while slow-mo is on
  playThrough: false, // Play the edit as it'll be encoded: the main range, then the slow-mo (set on opening a clip)
  viewing: null,     // null = original, otherwise an output file name
  cropPreview: true,
  loop: true,
  speed: 1,          // playback speed; kept when switching clips, not across page loads
  slowPlayback: null, // Playback speed during the slow-mo, if one was picked while it played (otherwise its own speed)
  mode: "editor",    // "editor", or "viewer": just watch whole clips, as big as possible
  waitingFor: null,  // { id, stem } of a rename/generate job that will rename the selected clip
};

////////////////////////////////////////////////////////////////////////////////////////////////////
// Clip list

const list = $("#clip-list");

function renderList() {
  const query = $("#search").value.trim().toLowerCase();
  const show = $("#show").value;
  const searchText = clip => [clip.stem, clip.game?.map_name, clip.game?.map_variant, clip.game?.game_type, guessLabel(clip)].join(" ").toLowerCase();
  const clips = state.clips.filter(clip =>
    (show === "all" || (show === "unnamed") === clip.unnamed) && (!query || searchText(clip).includes(query)));
  $("#subtitle").textContent = `${state.clips.length} clips · ${state.clips.filter(c => c.unnamed).length} unnamed`;
  list.innerHTML = clips.map(clip => {
    return `<div class="clip ${(state.selecting ?? state.clip?.stem) === clip.stem ? "active" : ""}" data-stem="${esc(clip.stem)}">
      <img loading="lazy" src="/api/clips/${enc(clip.stem)}/thumb?v=${Date.parse(clip.modified)}" alt="">
      <div>
        <div class="name ${clip.unnamed ? "unnamed" : ""}">${esc(displayName(clip))}</div>
        <div class="when">${esc(when(clip))}</div>
        <div class="badges">${badgesHtml(clip)}</div>
      </div>
    </div>`;
  }).join("") || `<div class="empty">No clips</div>`;
}

function badgesHtml(clip) {
  const edits = clip.outputs.filter(o => o.kind === "edit").length;
  const badges = [];
  if (clip.game?.map_name) badges.push(`<span class="badge" title="Recorded in ${esc(clip.game.game_type)} on ${esc(mapLabel(clip.game))}">${esc(clip.game.map_name)}</span>`);
  else if (clip.map_guess) badges.push(`<span class="badge" title="${GUESS_TITLE}">${esc(guessLabel(clip))}</span>`);
  else if (clip.game) badges.push(`<span class="badge" title="Recorded in ${esc(clip.game.game_type)} on ${esc(mapLabel(clip.game, "Unknown map"))}">${esc(clip.game.game_type)}</span>`);
  if (clip.job) {
    const label = clip.job.status === "running" ? `${clip.job.kind} ${progressLabel(clip.job)}` : `${clip.job.kind} queued`;
    badges.push(`<span class="badge busy">${esc(label)}</span>`);
  }
  if (clip.outputs.some(o => o.kind === "auto")) badges.push(`<span class="badge ok">auto</span>`);
  if (edits) badges.push(`<span class="badge ok">${edits} edit${edits > 1 ? "s" : ""}</span>`);
  if (clip.failed_auto) badges.push(`<span class="badge bad" title="${esc(clip.failed_auto)}">auto failed</span>`);
  return badges.join("");
}

// Cheap per-poll update: only touch the badges that changed, instead of rebuilding the whole list
function updateBadges() {
  const byStem = new Map(state.clips.map(clip => [clip.stem, clip]));
  for (const item of list.querySelectorAll(".clip")) {
    const clip = byStem.get(item.dataset.stem);
    const badges = item.querySelector(".badges");
    const html = clip ? badgesHtml(clip) : "";
    if (badges && badges.innerHTML !== html) badges.innerHTML = html;
  }
}

// e.g. "45%", or "45% · 2nd pass" when the first pass came out over the size limit and is being redone at a lower bitrate
const ordinal = n => n + ({ 1: "st", 2: "nd", 3: "rd" }[n % 100 > 10 && n % 100 < 14 ? 0 : n % 10] ?? "th");
const progressLabel = job => `${Math.round(job.progress * 100)}%${job.attempt > 1 ? ` · ${ordinal(job.attempt)} pass` : ""}`;

list.addEventListener("click", event => {
  const item = event.target.closest(".clip");
  if (item) selectClip(item.dataset.stem);
});
$("#search").addEventListener("input", renderList);
$("#show").addEventListener("change", renderList);

// Scroll the list (only the list, not the page) so the open clip is in the middle; unless `always`, only when it's
// off-screen
function revealActiveClip(always = false) {
  const item = list.querySelector(".clip.active");
  if (!item) return;
  const offset = item.getBoundingClientRect().top - list.getBoundingClientRect().top;
  if (!always && offset >= 0 && offset + item.offsetHeight <= list.clientHeight) return;
  list.scrollTop += offset - (list.clientHeight - item.offsetHeight) / 2;
}

// Open the next/previous clip in the list as shown (search & filter applied). The highlight moves straight away, so
// holding N/P steps on before each clip has loaded.
function stepClip(direction) {
  const items = [...list.querySelectorAll(".clip")];
  if (!items.length) return;
  const index = items.findIndex(item => item.classList.contains("active"));
  const next = items[index < 0 ? (direction > 0 ? 0 : items.length - 1) : clamp(index + direction, 0, items.length - 1)];
  if (index >= 0 && next === items[index]) return;
  items[index]?.classList.remove("active");
  next.classList.add("active");
  revealActiveClip(true);
  selectClip(next.dataset.stem).then(() => revealActiveClip(true));
}

async function loadClips() {
  state.clips = await api("/api/clips");
  renderList();
}

////////////////////////////////////////////////////////////////////////////////////////////////////
// Editor

const editor = $("#editor");
let video = null;

// fromHistory: opened by Back/Forward, so the history entry already exists
async function selectClip(stem, keepRange = false, fromHistory = false) {
  const previous = state.clip;
  // Only the last clip asked for opens, even if an earlier one (e.g. stepped past with N/P) loads after it
  state.selecting = stem;
  let clip;
  try {
    clip = await api(`/api/clips/${enc(stem)}`);
  } catch (error) {
    if (state.selecting !== stem) return;
    state.selecting = null;
    unloadVideo();
    state.clip = null;
    editor.innerHTML = `<div class="empty error">${esc(error.message)}</div>`;
    renderList();
    return;
  }
  if (state.selecting !== stem) return;
  state.selecting = null;
  state.clip = clip;
  // Each clip opened gets a history entry, so Back/Forward step through them. Reopening the same clip under a
  // new name (keepRange, after a rename) replaces its entry instead.
  if (!fromHistory && decodeURIComponent(location.hash.slice(1)) !== state.clip.stem) {
    const hash = `#${enc(state.clip.stem)}`;
    if (keepRange && previous) history.replaceState(null, "", hash); else history.pushState(null, "", hash);
  }
  // A freshly opened clip starts on its newest edit's range (& slow-mo) when it has one (outputs come newest first)
  if (!keepRange || !previous) {
    const newest = state.clip.outputs.find(output => output.range);
    const [start, end] = newest?.range ?? [0, state.clip.duration];
    state.ranges.main = clampRange(start, end);
    state.slowmo = Boolean(newest?.slowmo);
    state.ranges.slow = newest?.slowmo ? clampRange(newest.slowmo.start, newest.slowmo.end) : { start: 0, end: 0 };
    if (newest?.slowmo) { state.slowSpeed = newest.slowmo.speed; state.slowZoom = newest.slowmo.zoom; }
    state.active = "main";
    state.playThrough = true;
    state.slowPlayback = null;
    state.startAt = newest ? null : state.clip.duration / 2;  // An unedited clip starts halfway through (once)
  }
  state.viewing = null;
  renderEditor();
  renderList();
  if (fromHistory) revealActiveClip();  // Reload or Back/Forward, so the clip may be off-screen in the list
}

function closeClip() {
  state.selecting = null;
  unloadVideo();
  video = null;
  state.clip = null;
  editor.innerHTML = `<div class="empty">Select a clip</div>`;
  renderList();
}

// A plain click closes the clip without reloading (Ctrl/middle-click still opens a new tab)
$("#home").addEventListener("click", event => {
  if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (location.hash) history.pushState(null, "", location.pathname);
  closeClip();
});

window.addEventListener("popstate", () => {
  const mode = pathMode();
  if (mode && mode !== state.mode) setMode(mode);
  const stem = decodeURIComponent(location.hash.slice(1));
  if (stem) selectClip(stem, false, true); else closeClip();
});

function currentPreset() {
  return state.presets.find(p => p.name === $("#preset")?.value) ?? state.presets.find(p => p.name === state.clip.suggested_preset) ?? state.presets[0];
}

function renderEditor() {
  const clip = state.clip;
  // The Video Speed Controller extension starts a new video at the speed it was last asked for, which may have been the
  // slow-mo's: make it the normal speed, which the new video starts at (unless it's reopening on the slow-mo)
  if (video?.isConnected && video.vsc && !inSlowmo()) setSpeed(state.speed);
  const presetOptions = state.presets.map(p =>
    `<option ${p.name === clip.suggested_preset ? "selected" : ""}>${esc(p.name)}</option>`).join("");
  editor.innerHTML = `
    <section id="player">
      <div class="stage"><div class="viewport" id="viewport"><video id="video" preload="auto" playsinline></video></div></div>
      <div class="transport">
        <button id="play" title="Play / pause (Space)">▶</button>
        <span class="time" id="time"></span>
        <div class="scrub" id="scrub" title="Selected portion"><div class="track"></div><div class="fill"></div><div class="knob"></div></div>
        <span class="volume">
          <button id="mute" class="toggle" title="Mute">🔊</button>
          <input type="range" id="volume" min="0" max="1" step="0.01" title="Playback volume (doesn't change the clip)">
        </span>
        <select id="speed" title="Playback speed (the slow-mo switches to its own)"></select>
        <span id="viewing-note" class="hint editor-only"></span>
        <button id="loop" class="toggle ${state.loop ? "on" : ""}" title="Loop the selection">Loop</button>
        <button id="crop" class="toggle ${state.cropPreview ? "on" : ""}" title="Preview the preset's crop (Alt+C)">Crop Preview</button>
        <button id="fullscreen" title="Full screen (F)">⛶</button>
      </div>

      ${rangeHtml("main")}
      <div class="slowmo-head editor-only">
        <button class="small toggle ${state.slowmo ? "on" : ""}" id="slowmo" title="Replay part of the clip in slow motion at the end">Slow-Mo Ending</button>
        <!-- min="0" so the arrows step in quarters (0.25, 0.5…): the 0.1 minimum is enforced on change instead -->
        <label class="slow-speed" title="Slow-mo speed, e.g. 0.5 = half speed (at least ${MIN_SLOW_SPEED})">Speed
          <input type="number" id="slow-speed" min="0" step="0.25" value="${state.slowSpeed}"> ×</label>
        <label class="slow-zoom" title="Magnify the middle of the frame during the slow-mo (previewed while it plays)">Zoom
          <input type="number" id="slow-zoom" min="100" max="1000" step="50" value="${zoomPercent(state.slowZoom)}"> %</label>
      </div>
      ${rangeHtml("slow")}

      <div class="generate editor-only">
        <div class="form">
          <label for="preset">Preset</label>
          <select id="preset">${presetOptions}</select>
          <div></div><div class="hint" id="preset-info"></div>
        </div>
        <div class="form naming">
          <label for="name">Name</label>
          <input id="name" placeholder="${esc(clip.unnamed ? "e.g. Flick Snipe" : clip.stem)}" autocomplete="off">
          <button id="rename" title="Rename the clip & its encodes without generating anything">Rename Only</button>
          <div></div><div class="hint" id="name-hint">Renames all versions and guarantee a numbered suffix to avoid conflicts.</div>
          <button class="primary" id="generate">Generate Clip</button>
          <div></div><div class="hint">Output: <code id="output-name"></code><div id="generate-status"></div></div>
        </div>
      </div>
    </section>

    <section id="versions" class="editor-only">
      <div id="outputs"></div>
    </section>`;

  setupPlayer();
  setupTimeline();
  setupForm();
  renderOutputs();
  setActiveRange(state.active);
  updateRange();
  layoutRange();
}

// The start/end controls & timeline for one range ("main" or "slow")
function rangeHtml(key) {
  return `
      <div class="range editor-only" data-range="${key}">
        <div class="range-group">
          <label>Start <input type="number" class="start" min="0" step="0.1"></label>
          <button class="small set-start" title="Set start to the current frame (I)">⇤ Set to Playhead</button>
        </div>
        <div class="timeline">
          <div class="track"></div><div class="sel"></div>
          <div class="handle" data-handle="start" title="Start (I)"></div>
          <div class="handle" data-handle="end" title="End (O)"></div>
          <div class="playhead"></div>
        </div>
        <div class="range-group">
          <label>End <input type="number" class="end" min="0" step="0.1"></label>
          <button class="small set-end" title="Set end to the current frame (O)">Set to Playhead ⇥</button>
        </div>
        <div class="range-group">
          <button class="small reset-range">Whole Clip</button>
          <span class="hint range-length"></span>
        </div>
      </div>`;
}

////////////////////////////////////////////////////////////////////////////////////////////////////
// Player: playback is kept inside [start, end]

function videoUrl() {
  return state.viewing ? `/media/edited/${enc(state.viewing)}` : `/media/clips/${enc(state.clip.file_name)}`;
}

function setupPlayer() {
  video = $("#video");
  video.muted = store.get("muted") === "1";
  video.volume = clamp(Number(store.get("volume") ?? 1) || 0, 0, 1);
  video.addEventListener("volumechange", renderVolume);
  renderVolume();
  setSpeed(segmentSpeed());
  video.addEventListener("ratechange", event => {
    if (event.target !== video) return;  // A clip switched away from
    rememberSpeed();
    renderSpeed();
  });
  video.src = videoUrl();
  video.addEventListener("loadedmetadata", () => {
    layoutViewport();
    const startAt = state.viewing ? null : state.startAt;
    state.startAt = null;
    video.currentTime = startAt ?? playbackRange()[0];
  });
  videoObserver?.disconnect();
  videoObserver = new ResizeObserver(() => video?.isConnected && viewAspect && (stageNarrowed() ? layoutViewport() : fitVideo()));
  videoObserver.observe(video);
  video.addEventListener("click", togglePlay);
  video.addEventListener("play", () => {
    const [lo, hi] = playbackRange();
    if (video.currentTime < lo || video.currentTime >= hi - 0.02) {
      if (playingThrough() && video.currentTime >= hi - 0.02) setActiveRange("main");  // Finished: from the top
      video.currentTime = playbackRange()[0];
    }
    $("#play").textContent = "❚❚";
  });
  video.addEventListener("pause", () => $("#play").textContent = "▶");
  $("#play").onclick = togglePlay;
  $("#mute").onclick = () => {
    video.muted = !video.muted;
    if (!video.muted && video.volume === 0) video.volume = 0.5;
  };
  $("#volume").oninput = event => {
    const volume = Number(event.target.value);
    // Dragging to 0 mutes without forgetting the last volume, so unmuting brings it back
    if (volume > 0) { video.volume = volume; video.muted = false; } else video.muted = true;
  };
  // Hand focus back once done so the shortcuts work again (a focused slider would also eat the arrow keys)
  $("#volume").onchange = event => event.target.blur();
  $("#speed").onchange = event => { setSpeed(Number(event.target.value)); event.target.blur(); };
  $("#loop").onclick = event => { state.loop = !state.loop; event.target.classList.toggle("on", state.loop); };
  $("#crop").onclick = event => { state.cropPreview = !state.cropPreview; event.target.classList.toggle("on", state.cropPreview); layoutViewport(); };
  $("#fullscreen").onclick = toggleFullscreen;

  const scrub = $("#scrub");
  const seekScrub = event => {
    const rect = scrub.getBoundingClientRect();
    seekTransport(clamp((event.clientX - rect.left) / rect.width, 0, 1) * transportLength());
  };
  scrub.addEventListener("pointerdown", event => {
    scrub.setPointerCapture(event.pointerId);
    seekScrub(event);
    scrub.onpointermove = seekScrub;
  });
  scrub.addEventListener("pointerup", () => scrub.onpointermove = null);
  requestAnimationFrame(tick);
}

// When viewing an encode, the whole file plays; otherwise only the selection (main or slow-mo)
function playbackRange() {
  const range = activeRange();
  return state.viewing ? [0, video.duration || 0] : [range.start, range.end];
}

// Whether the main range plays into the slow-mo, like the encode will: always in viewer mode, and in the editor from
// opening the clip until a range is picked (clicked, edited, or switched to with S)
const playingThrough = () => !state.viewing && state.slowmo && (state.mode === "viewer" || state.playThrough);
const inSlowmo = () => !state.viewing && state.slowmo && state.active === "slow";

// The seek bar & time cover the whole edit while playing through (with the slow-mo as long as it'll be in the encode),
// otherwise the range playing. Times are seconds along it.
function editLengths() {
  const { main, slow } = state.ranges;
  return { main: main.end - main.start, slow: (slow.end - slow.start) / state.slowSpeed };
}
function transportLength() {
  if (playingThrough()) { const lengths = editLengths(); return lengths.main + lengths.slow; }
  const [lo, hi] = playbackRange();
  return hi - lo;
}
function transportTime() {
  if (!playingThrough()) return video.currentTime - playbackRange()[0];
  const { main, slow } = state.ranges;
  return state.active === "slow" ? editLengths().main + (video.currentTime - slow.start) / state.slowSpeed : video.currentTime - main.start;
}
function seekTransport(t) {
  t = clamp(t, 0, transportLength());
  if (!playingThrough()) { video.currentTime = playbackRange()[0] + t; return; }
  const key = t < editLengths().main ? "main" : "slow";
  if (state.active !== key) setActiveRange(key);
  const { main, slow } = state.ranges;
  video.currentTime = key === "main" ? main.start + t : slow.start + (t - editLengths().main) * state.slowSpeed;
}

const activeRange = () => state.ranges[state.slowmo ? state.active : "main"];
const rangeEl = key => $(`.range[data-range="${key}"]`);
const clampRange = (start, end) => {
  start = clamp(start, 0, state.clip.duration);
  return { start, end: clamp(end, start, state.clip.duration) };
};

// The range can only be edited on the original, in editor mode
const editingRange = () => !state.viewing && state.mode === "editor";

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else $(".stage")?.requestFullscreen();
}

function togglePlay() {
  if (video.paused) video.play(); else video.pause();
}

// Volume & speed only affect playback here, never the encode
function renderVolume() {
  const silent = video.muted || video.volume === 0;
  $("#mute").textContent = silent ? "🔇" : video.volume < 0.5 ? "🔉" : "🔊";
  $("#mute").classList.toggle("on", silent);
  $("#volume").value = video.muted ? 0 : video.volume;
  store.set("muted", video.muted ? "1" : "0");
  store.set("volume", String(video.volume));
}

const SPEEDS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4, 8];
const MIN_SLOW_SPEED = 0.1;  // Same as clip_encoder.SlowMo.speed
const speedLabel = rate => `${Number.isInteger(rate * 10) ? rate.toFixed(1) : rate.toFixed(2)}×`;

function setSpeed(rate) {
  // The Video Speed Controller extension puts its own speed back after page-made changes it can't tie to a click in the
  // last 300 ms (picking from this menu takes longer), and always after changes back to 1×. So while it's managing the
  // video, ask it to make the change, the way its own popup does (it then remembers the speed as its own too)
  if (video.vsc) {
    document.documentElement.dispatchEvent(new CustomEvent("VSC_MESSAGE", { detail: { type: "VSC_SET_SPEED", payload: { speed: rate } } }));
  } else {
    video.playbackRate = rate;
  }
  // Survives the src change when switching between the original and an encode
  video.defaultPlaybackRate = rate;
  renderSpeed();
}

// The slow-mo plays slowed down, as in the encode (or at whatever speed was picked while it played)
const segmentSpeed = () => inSlowmo() ? state.slowPlayback ?? state.slowSpeed : state.speed;
function applySpeed() {
  if (Math.abs(video.playbackRate - segmentSpeed()) > 0.001) setSpeed(segmentSpeed());
}

// On ratechange, so the speeds follow the menu & speed-control browser extensions (without fighting them)
function rememberSpeed() {
  const rate = Math.round(video.playbackRate * 100) / 100;
  if (inSlowmo()) state.slowPlayback = rate === state.slowSpeed ? null : rate;
  else state.speed = rate;
}

function renderSpeed() {
  const rate = Math.round(video.playbackRate * 100) / 100;
  const rates = SPEEDS.includes(rate) ? SPEEDS : [...SPEEDS, rate].sort((a, b) => a - b);
  $("#speed").innerHTML = rates.map(r => `<option value="${r}" ${r === rate ? "selected" : ""}>${speedLabel(r)}</option>`).join("");
}

function tick() {
  if (!video || !video.isConnected) return;
  const [lo, hi] = playbackRange();
  if (!video.paused && !dragging && video.currentTime >= hi - 0.01) {
    if (playingThrough() && state.active === "main") {  // On into the slow-mo
      setActiveRange("slow");
      video.currentTime = state.ranges.slow.start;
    } else if (state.loop) {
      if (playingThrough()) setActiveRange("main");
      video.currentTime = playbackRange()[0];
    } else { video.pause(); video.currentTime = hi; }
  }
  const t = clamp(transportTime(), 0, transportLength());
  const span = Math.max(transportLength(), 0.001);
  $("#scrub .fill").style.width = `${t / span * 100}%`;
  $("#scrub .knob").style.left = `${t / span * 100}%`;
  $("#time").textContent = `${clockTime(t)} / ${clockTime(span)}`;
  if (!state.viewing && state.clip) {
    for (const playhead of document.querySelectorAll(".timeline .playhead")) playhead.style.left = `${video.currentTime / state.clip.duration * 100}%`;
  }
  requestAnimationFrame(tick);
}

// Show either the whole frame, or just the part the preset keeps (scaled to its output aspect ratio). While the slow-mo
// plays, its zoom is previewed too (on the preset's crop, as the encode does it, even with Crop Preview off)
function layoutViewport(settled = false) {
  const viewport = $("#viewport");
  if (!viewport || !video.videoWidth) return;
  const width = video.videoWidth, height = video.videoHeight;
  const preset = currentPreset();
  const zoom = preset && inSlowmo() ? state.slowZoom : 1;
  const preview = (cropPreviewOn() || zoom > 1) && !state.viewing && preset;
  let crop = preview ? preset.crop : { Top: 0, Bottom: 0, Left: 0, Right: 0 };
  const cropWidth = width - crop.Left - crop.Right, cropHeight = height - crop.Top - crop.Bottom;
  let aspect = cropWidth / cropHeight;
  if (preview && preset.sizing_mode === "Manual" && preset.width && preset.height) aspect = preset.width / preset.height;
  if (zoom > 1) {  // The middle 1/zoom of the crop, same shape
    const x = cropWidth * (1 - 1 / zoom) / 2, y = cropHeight * (1 - 1 / zoom) / 2;
    crop = { Top: crop.Top + y, Bottom: crop.Bottom + y, Left: crop.Left + x, Right: crop.Right + x };
  }
  // The editor caps the video's height, unless the black bars beside it would fit Versions: then that moves to the
  // right and, like viewer mode & full screen, the video fills the stage (flex-sized to the space left)
  const stage = viewport.parentElement;
  const editorHeight = window.innerHeight * 0.62;
  const style = getComputedStyle(editor);
  const sideWidth = parseFloat(style.getPropertyValue("--versions-width")) + 16;
  const playerWidth = editor.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 34;  // Minus the section's padding & border
  // document.fullscreenElement is faked by in-window full screen extensions, which also reset the page layout around
  // the stage, so the editor can't be measured meanwhile
  const fullscreen = document.fullscreenElement === stage;
  stage.classList.toggle("fullscreen", fullscreen);
  if (!fullscreen) editor.classList.toggle("side", state.mode === "editor" && playerWidth - sideWidth >= editorHeight * aspect);
  const out = outputSize(preset, width, height);
  const kept = preset?.crop ?? crop;  // What the encode keeps, whether or not it's previewed
  const area = `${width - kept.Left - kept.Right}×${height - kept.Top - kept.Bottom}`;
  $("#viewing-note").textContent = state.viewing
    ? `Viewing encode ${state.viewing} (${video.videoWidth}×${video.videoHeight})`
    : zoom > 1 ? `Showing the slow-mo's ${zoomPercent(zoom)}% zoom on the middle of the ${area} area, encoded at ${out.width}×${out.height}`
    : `${cropPreviewOn() ? "Showing" : "Crop preview off. Output keeps"} the ${area} area, encoded at ${out.width}×${out.height}`;
  // The rows under the video may rewrap at the new width: settle them first, so the space left for the video is final
  layoutRange();
  layoutTransport();
  const fill = state.mode === "viewer" || editor.classList.contains("side") || fullscreen;
  const maxHeight = fill ? stage.clientHeight : editorHeight;
  const boxWidth = Math.min(stage.clientWidth, maxHeight * aspect);
  viewport.style.width = `${boxWidth}px`;
  viewport.style.height = `${boxWidth / aspect}px`;
  // The crop happens inside the video element, so it survives anything else resizing the element (e.g. an
  // extension's in-window full screen)
  video.style.objectViewBox = crop.Top || crop.Right || crop.Bottom || crop.Left
    ? `inset(${crop.Top}px ${crop.Right}px ${crop.Bottom}px ${crop.Left}px)` : "";
  viewAspect = aspect;
  fitVideo();
  if (!settled && stageNarrowed()) layoutViewport(true);
}

// Whether the stage got narrower than the box sized for the video: the editor started scrolling (the box made it
// taller than the window, or the Versions list grew) and its scrollbar took the width, squeezing the video, which would
// then stop being stretched to the output's shape (see fitVideo)
function stageNarrowed() {
  const viewport = $("#viewport");
  return viewport.parentElement.clientWidth < parseFloat(viewport.style.width) - 0.5;
}

// In the box sized for it, fill stretches the kept area to the output's shape (the Unsquish presets); once
// something else has resized the video, contain keeps it undistorted instead
let viewAspect = 0, videoObserver = null;
function fitVideo() {
  const { width, height } = video.getBoundingClientRect();
  video.style.objectFit = height && Math.abs(width / height / viewAspect - 1) < 0.01 ? "fill" : "contain";
}

// Put the crop note on the controls row when the seek bar still keeps at least NOTE_INLINE_MIN_SCRUB pixels
const NOTE_INLINE_MIN_SCRUB = 300;
function layoutTransport() {
  const transport = $(".transport"), note = $("#viewing-note");
  if (!transport || !note) return;
  const gap = parseFloat(getComputedStyle(transport).columnGap);
  const fixed = [...transport.children].filter(child => child !== note && child.id !== "scrub");
  const text = document.createRange();
  text.selectNodeContents(note);
  const used = fixed.reduce((width, child) => width + child.offsetWidth, 0) + text.getBoundingClientRect().width + gap * (fixed.length + 1);
  transport.classList.toggle("note-inline", transport.clientWidth > 0 && transport.clientWidth - used >= NOTE_INLINE_MIN_SCRUB);
}
window.addEventListener("resize", () => video?.isConnected && layoutViewport());
document.addEventListener("fullscreenchange", () => {
  if (!video?.isConnected) return;
  layoutViewport();
  // Windowed sends this before undoing its styles on the way out, so lay out again once it has
  setTimeout(() => video?.isConnected && layoutViewport());
});

////////////////////////////////////////////////////////////////////////////////////////////////////
// Editor / viewer mode (named by the path: /editor or /viewer) & sidebar width (both remembered)

const pathMode = () => location.pathname.match(/^\/(editor|viewer)\/?$/)?.[1] ?? null;

// Switching modes with the tabs or V adds a history entry (`push`), like the carnage report tabs
function setMode(mode, push = false) {
  state.mode = mode;
  store.set("mode", mode);
  document.title = `Clip ${mode === "viewer" ? "Viewer" : "Editor"} — MCC Hub`;
  $("#home").href = `/${mode}`;
  if (location.pathname !== `/${mode}`) history[push ? "pushState" : "replaceState"](null, "", `/${mode}${location.hash}`);
  document.body.classList.toggle("viewer", mode === "viewer");
  for (const tab of document.querySelectorAll("#mode-tabs button")) tab.classList.toggle("on", tab.dataset.mode === mode);
  if (!video?.isConnected) return;
  layoutViewport();
  const [lo, hi] = playbackRange();
  if (video.currentTime < lo || video.currentTime > hi) video.currentTime = lo;
}
$("#mode-tabs").addEventListener("click", event => {
  const mode = event.target.dataset.mode;
  if (mode === "compare") location.href = `/compare${state.clip ? `#${enc(state.clip.stem)}` : ""}`;
  else if (mode && mode !== state.mode) setMode(mode, true);
});
setMode(pathMode() ?? (store.get("mode") === "viewer" ? "viewer" : "editor"));

// While the Crop Preview button is hidden (Alt+H, see common.js), the preview stays on: hiding turns it back on, and
// Alt+C is ignored. The resolutions (crop note & Versions) and the Compare tab are hidden too.
document.addEventListener("hide-crop-button", event => {
  if (event.detail.hidden && !state.cropPreview) {
    state.cropPreview = true;
    $("#crop")?.classList.add("on");
  }
  if (video?.isConnected) layoutViewport();  // The controls row lost or gained the button & note
});
const cropPreviewOn = () => state.cropPreview;
const zoomPercent = zoom => Number((zoom * 100).toFixed(1));

const layoutEl = $(".layout");
const resizer = $("#resizer");
function setSidebarWidth(width) {
  if (width) layoutEl.style.setProperty("--sidebar-width", `${clamp(width, 200, window.innerWidth * 0.6)}px`);
  else layoutEl.style.removeProperty("--sidebar-width");
  if (video?.isConnected) layoutViewport();
}
setSidebarWidth(Number(store.get("sidebarWidth")) || null);
resizer.addEventListener("pointerdown", event => {
  event.preventDefault(); // No text selection while dragging
  resizer.setPointerCapture(event.pointerId);
  resizer.classList.add("dragging");
  resizer.onpointermove = move => setSidebarWidth(move.clientX - layoutEl.getBoundingClientRect().left);
});
resizer.addEventListener("pointerup", () => {
  resizer.onpointermove = null;
  resizer.classList.remove("dragging");
  store.set("sidebarWidth", String(parseFloat(layoutEl.style.getPropertyValue("--sidebar-width")) || ""));
});
resizer.addEventListener("dblclick", () => { setSidebarWidth(null); store.remove("sidebarWidth"); });

// Mirrors clip_encoder.video_filters
function outputSize(preset, width, height) {
  const crop = preset?.crop ?? { Top: 0, Bottom: 0, Left: 0, Right: 0 };
  const w = width - crop.Left - crop.Right, h = height - crop.Top - crop.Bottom;
  const even = value => Math.max(2, Math.round(value / 2) * 2);
  if (preset?.sizing_mode === "Manual" && preset.width && preset.height) return { width: preset.width, height: preset.height };
  const scale = Math.min(preset?.width ? preset.width / w : 1, preset?.height ? preset.height / h : 1, 1);
  return { width: even(w * scale), height: even(h * scale) };
}

////////////////////////////////////////////////////////////////////////////////////////////////////
// Range selection timeline

let dragging = null;

function setupTimeline() {
  const duration = state.clip.duration;
  const step = duration > 40 ? 10 : 5;
  rangeObserver?.disconnect();
  rangeObserver = new ResizeObserver(() => { layoutRange(); layoutTransport(); });
  for (const key of ["main", "slow"]) {
    const range = rangeEl(key);
    const timeline = range.querySelector(".timeline");
    for (let t = 0; t <= duration; t += step) {
      timeline.insertAdjacentHTML("beforeend", `<span class="tick" style="left:${t / duration * 100}%">${t}s</span>`);
    }
    const timeAt = event => {
      const rect = timeline.getBoundingClientRect();
      return clamp((event.clientX - rect.left) / rect.width, 0, 1) * duration;
    };
    // Clicking anywhere on a range makes it the one being edited
    range.addEventListener("pointerdown", () => pickRange(key), true);
    range.addEventListener("focusin", () => pickRange(key));
    timeline.addEventListener("pointerdown", event => {
      if (state.viewing) showOriginal();
      const t = timeAt(event);
      const { start, end } = activeRange();
      // Grab the clicked handle, or else whichever handle is nearest the click
      dragging = event.target.dataset.handle ?? (Math.abs(t - start) <= Math.abs(t - end) ? "start" : "end");
      timeline.setPointerCapture(event.pointerId);
      wasPlaying = !video.paused;
      video.pause();
      moveHandle(t);
    });
    timeline.addEventListener("pointermove", event => dragging && moveHandle(timeAt(event)));
    timeline.addEventListener("pointerup", () => {
      if (!dragging) return;
      reviewEdge(dragging);
      dragging = null;
      if (wasPlaying) video.play();
    });
    rangeObserver.observe(range);
  }
}

// Make "main" or "slow" the range that I/O, the arrow keys & playback work on (at its playback speed)
function setActiveRange(key) {
  const zoomWasShown = inSlowmo();
  state.active = state.slowmo ? key : "main";
  if (video?.isConnected && state.slowZoom > 1 && inSlowmo() !== zoomWasShown) layoutViewport();
  $("#player").classList.toggle("slowmo", state.slowmo);
  for (const range of document.querySelectorAll(".range")) range.classList.toggle("active", range.dataset.range === state.active);
  if (!video || state.viewing) return;
  applySpeed();
  const [lo, hi] = playbackRange();
  if (video.currentTime < lo || video.currentTime > hi) video.currentTime = lo;
}

// The editor's user picked a range to work on, so it loops on its own instead of playing through
function pickRange(key) {
  state.playThrough = false;
  setActiveRange(key);
}

// S: the editor switches to looping the other range; viewer mode skips to it and plays on
function switchRange() {
  if (!state.slowmo || state.viewing) return;
  const key = state.active === "slow" ? "main" : "slow";
  if (state.mode === "editor") pickRange(key); else setActiveRange(key);
  video.currentTime = activeRange().start;
}

function toggleSlowmo() {
  state.playThrough = false;
  state.slowmo = !state.slowmo;
  $("#slowmo").classList.toggle("on", state.slowmo);
  // Start on the main range's last 2 s
  const slow = state.ranges.slow, main = state.ranges.main;
  if (state.slowmo && slow.end - slow.start < 0.1) state.ranges.slow = { start: round2(Math.max(main.start, main.end - 2)), end: main.end };
  setActiveRange(state.slowmo ? "slow" : "main");
  updateRange();
  layoutViewport();  // The controls under the video got taller or shorter
}
let wasPlaying = false;
let rangeObserver = null;

// Put the handles inline (between the start & end controls) when the controls take up no more than 2/3 of the width
function layoutRange() {
  for (const range of document.querySelectorAll(".range")) {
    const groups = [...range.querySelectorAll(".range-group")];
    const gap = parseFloat(getComputedStyle(range).columnGap);
    const controls = groups.reduce((width, group) => width + group.offsetWidth, 0) + gap * (groups.length - 1);
    range.classList.toggle("inline", range.clientWidth > 0 && controls <= range.clientWidth * 2 / 3);
  }
}

function moveHandle(t) {
  const minLength = 0.1;
  const range = activeRange();
  if (dragging === "start") range.start = round2(clamp(t, 0, range.end - minLength));
  else range.end = round2(clamp(t, range.start + minLength, state.clip.duration));
  video.currentTime = dragging === "start" ? range.start : lastFrameTime();
  updateRange();
}

// After moving the end, pause on the selection's last frame; after moving the start, go to its first
function reviewEdge(handle) {
  if (handle === "end") {
    wasPlaying = false;  // Don't resume after dragging the end handle, or it'd loop straight back to the start
    video.pause();
    video.currentTime = lastFrameTime();
  } else {
    video.currentTime = activeRange().start;
  }
}

// Half a frame before the end shows the last frame the encode keeps (the frame at `end` itself is cut)
const lastFrameTime = () => Math.max(activeRange().start, activeRange().end - 0.5 / (state.clip.fps || 60));

const round2 = value => Math.round(value * 100) / 100;

function updateRange() {
  const duration = state.clip.duration;
  for (const [key, { start, end }] of Object.entries(state.ranges)) {
    const range = rangeEl(key);
    range.querySelector(".sel").style.left = `${start / duration * 100}%`;
    range.querySelector(".sel").style.width = `${(end - start) / duration * 100}%`;
    range.querySelector('[data-handle="start"]').style.left = `${start / duration * 100}%`;
    range.querySelector('[data-handle="end"]').style.left = `${end / duration * 100}%`;
    const startInput = range.querySelector(".start"), endInput = range.querySelector(".end");
    if (document.activeElement !== startInput) startInput.value = start.toFixed(2);
    if (document.activeElement !== endInput) endInput.value = end.toFixed(2);
    range.querySelector(".range-length").textContent = `${(end - start).toFixed(2)} s selected`;
  }
  updateOutputName();
}

// Editing a range stops playing through, so playback stays on it
function setStart(t) {
  state.playThrough = false;
  const range = activeRange();
  range.start = round2(clamp(t, 0, range.end - 0.1));
  updateRange();
}
function setEnd(t) {
  state.playThrough = false;
  const range = activeRange();
  range.end = round2(clamp(t, range.start + 0.1, state.clip.duration));
  updateRange();
}

////////////////////////////////////////////////////////////////////////////////////////////////////
// Generate / rename form

function setupForm() {
  for (const key of ["main", "slow"]) {
    const range = rangeEl(key);
    range.querySelector(".start").addEventListener("change", event => { setStart(parseFloat(event.target.value) || 0); reviewEdge("start"); });
    range.querySelector(".end").addEventListener("change", event => { setEnd(parseFloat(event.target.value) || state.clip.duration); reviewEdge("end"); });
    range.querySelector(".set-start").onclick = () => setStart(video.currentTime);
    range.querySelector(".set-end").onclick = () => setEnd(video.currentTime);
    range.querySelector(".reset-range").onclick = () => { state.ranges[key] = { start: 0, end: state.clip.duration }; updateRange(); };
  }
  $("#slowmo").onclick = event => { toggleSlowmo(); event.target.blur(); };
  // Any speed from MIN_SLOW_SPEED up, to 2 decimals; a blank or unreadable entry goes back to the speed before
  const speedInput = $("#slow-speed");
  speedInput.addEventListener("change", () => {
    if (Number.isFinite(speedInput.valueAsNumber)) state.slowSpeed = Math.max(round2(speedInput.valueAsNumber), MIN_SLOW_SPEED);
    speedInput.value = state.slowSpeed;
    state.slowPlayback = null;  // Play the slow-mo at its new speed
    applySpeed();
    updateRange();
  });
  // Typing previews as it goes; anything out of 100-1000% is pulled back in once it's committed
  const zoomInput = $("#slow-zoom");
  const setZoom = percent => {
    state.slowZoom = clamp(percent, 100, 1000) / 100;
    if (state.slowmo && (state.active !== "slow" || state.playThrough)) pickRange("slow");  // Show what's being zoomed
    updateRange();
    layoutViewport();
  };
  zoomInput.addEventListener("input", () => Number.isFinite(zoomInput.valueAsNumber) && setZoom(zoomInput.valueAsNumber));
  zoomInput.addEventListener("change", () => {
    setZoom(Number.isFinite(zoomInput.valueAsNumber) ? zoomInput.valueAsNumber : 100);
    zoomInput.value = zoomPercent(state.slowZoom);
  });
  $("#preset").addEventListener("change", () => { layoutViewport(); updateOutputName(); });
  $("#name").addEventListener("input", updateOutputName);
  $("#generate").onclick = generate;
  $("#rename").onclick = rename;
}

function updateOutputName() {
  const preset = currentPreset();
  if (!preset || !$("#output-name")) return;
  const typed = $("#name").value.trim().replace(/\s+/g, "-").replace(/[<>:"/\\|?*]/g, "");
  const stem = typed ? (/-\d{2,}$/.test(typed) ? typed : `${typed}-NN`) : state.clip.stem;
  const suffix = presetSuffix(preset);
  const { main, slow } = state.ranges;
  const zoom = state.slowZoom > 1 ? `-zoom-${zoomPercent(state.slowZoom)}` : "";
  const slowmo = state.slowmo ? `-slow-${rangeTime(slow.start)}-${rangeTime(slow.end)}-${state.slowSpeed}x${zoom}` : "";
  $("#output-name").textContent = `Edited\\${stem}-${preset.quality_label}-${rangeTime(main.start)}-${rangeTime(main.end)}${slowmo}${suffix ? "-" + suffix : ""}.mp4`;
  const out = outputSize(preset, state.clip.width, state.clip.height);
  $("#preset-info").textContent = `${out.width}×${out.height} · ${preset.video_encoder} · ${preset.quality_label}${/^\d/.test(preset.quality_label) ? " MiB" : ""}`;
}

async function generate() {
  const name = $("#name").value.trim();
  $("#generate-status").innerHTML = "";
  try {
    const job = await api(`/api/clips/${enc(state.clip.stem)}/generate`, {
      method: "POST", body: {
        preset: currentPreset().name, ...state.ranges.main, name: name || null,
        slowmo: state.slowmo ? { ...state.ranges.slow, speed: state.slowSpeed, zoom: state.slowZoom } : null,
      },
    });
    if (name) state.waitingFor = { id: job.id, stem: state.clip.stem };
    $("#name").value = "";
    $("#generate-status").innerHTML = `<span class="hint">Queued (job ${job.id})…</span>`;
    await pollJobs();
  } catch (error) {
    $("#generate-status").innerHTML = `<span class="error">${esc(error.message)}</span>`;
  }
}

async function rename() {
  const name = $("#name").value.trim();
  if (!name) { $("#name").focus(); return; }
  $("#generate-status").innerHTML = "";
  try {
    const job = await api(`/api/clips/${enc(state.clip.stem)}/rename`, { method: "POST", body: { name } });
    state.waitingFor = { id: job.id, stem: state.clip.stem };
    $("#name").value = "";
    $("#generate-status").innerHTML = `<span class="hint">Renaming…</span>`;
    await pollJobs();
  } catch (error) {
    $("#generate-status").innerHTML = `<span class="error">${esc(error.message)}</span>`;
  }
}

// The original, then its encodes (newest first): each with its file name on one line, its details & buttons under it
function renderOutputs() {
  const clip = state.clip;
  const versions = [
    { file_name: clip.file_name, kind: "original", folder: "clips", size_mb: clip.size_mb, modified: clip.modified, info: clip },
    ...clip.outputs.map(output => ({ ...output, folder: "edited" })),
  ];
  const isPlaying = version => version.folder === "clips" ? !state.viewing : state.viewing === version.file_name;
  const rows = versions.map(version => {
    const info = version.info;
    const resolution = info && `${info.width}×${info.height}`;
    const details = [
      version.slowmo ? `${version.kind} + ${speedLabel(version.slowmo.speed)} slow-mo${version.slowmo.zoom > 1 ? ` at ${zoomPercent(version.slowmo.zoom)}%` : ""}` : version.kind,
      when(version, false),
      ...(info ? [resolution, `${info.fps.toFixed(2)} fps`, info.video_codec.toUpperCase(), `${info.duration.toFixed(2)} s`] : []),
      `${version.size_mb.toFixed(version.size_mb >= 100 ? 0 : 2)} MiB`,  // MiB, like Discord's 20 MiB limit
    ];
    // The original can't be recycled on its own (its encodes would be orphaned): that's Move All to Recycle Bin
    const recycle = version.folder === "clips"
      ? `<button class="small danger" disabled title="Use Move All to Recycle Bin for the original">Recycle</button>`
      : `<button class="small danger" data-action="recycle" title="Move this encode to the Recycle Bin">Recycle</button>`;
    return `<div class="version ${isPlaying(version) ? "playing" : ""}" data-folder="${version.folder}" data-file="${esc(version.file_name)}" title="Click to play">
      <div class="file"><code>${esc(version.file_name)}</code></div>
      <span class="rest">
      <span class="details">${details.map(detail => `<span ${detail === resolution ? `class="resolution"` : ""}>${esc(detail)}</span>`).join("")}</span>
      <span class="buttons">
        <button class="small" data-action="copy" title="Copy the file to the clipboard (paste into Discord etc.)">Copy</button>
        <button class="small" data-action="reveal" title="Show in Explorer">Explorer</button>
        <button class="small" data-action="chrome" title="Open in a new Chrome tab">Chrome</button>
        ${recycle}
      </span>
      </span>
    </div>`;
  }).join("");
  const job = clip.job;
  const failed = clip.failed_auto
    ? `<p class="error">Automatic encode failed: ${esc(clip.failed_auto)}</p>` : "";
  const autoButton = clip.outputs.some(o => o.kind === "auto") || job
    ? "" : `<div class="actions" style="margin-top:10px"><button class="small" id="run-auto">${clip.failed_auto ? "Retry" : "Run"} Automatic Encode</button></div>`;
  $("#outputs").innerHTML = `
    ${gameHtml(clip)}
    <div class="versions-head">
      <h3>Versions</h3>
      <button class="small danger" id="delete-clip" title="Move the original & all its encodes to the Recycle Bin">Move All to Recycle Bin</button>
    </div>
    ${failed}
    ${rows}
    ${autoButton}`;
  $("#outputs").onclick = async event => {
    const target = event.target;
    const row = target.closest(".version");
    const file = `/api/files/${row?.dataset.folder}/${enc(row?.dataset.file ?? "")}`;
    try {
      // A click anywhere on a row but its buttons plays that version (or pauses/resumes it if it's the one showing)
      if (row && !target.closest("button")) {
        if (row.classList.contains("playing")) togglePlay();
        else if (row.dataset.folder === "edited") showOutput(row.dataset.file);
        else { showOriginal(); video.play(); }
      }
      else if (target.dataset.action === "recycle") await recycleOutput(row.dataset.file);
      else if (target.dataset.action === "copy") {
        await api(`${file}/copy`, { method: "POST" });
        target.textContent = "Copied!";
        setTimeout(() => target.textContent = "Copy", 1500);
      }
      else if (target.dataset.action === "reveal") await api(`${file}/reveal`, { method: "POST" });
      else if (target.dataset.action === "chrome") await api(`${file}/chrome`, { method: "POST" });
      else if (target.id === "run-auto") { await api(`/api/clips/${enc(clip.stem)}/auto`, { method: "POST" }); await pollJobs(); }
      else if (target.id === "delete-clip") await deleteClip();
    } catch (error) {
      alert(error.message);
    }
  };
}

// The game the clip was recorded in, with a link to its carnage report and the other clips saved during it
function gameHtml(clip) {
  const game = clip.game;
  if (!game) {
    return clip.map_guess ? `<div class="game">
        <div class="versions-head"><h3>Game</h3></div>
        <div title="${GUESS_TITLE}">${esc(guessLabel(clip))}</div>
        <div class="hint">No carnage report: the map is guessed from the video</div>
      </div>` : "";
  }
  const saved = game.offset_seconds <= game.duration_seconds
    ? `saved ${minutesSeconds(game.offset_seconds)} in`
    : `saved ${minutesSeconds(game.offset_seconds - game.duration_seconds)} after the end`;
  const others = state.clips.filter(other => other.game?.game_id === game.game_id && other.stem !== clip.stem).reverse();  // In the order they were saved
  const links = others.map(other => `<a href="#${enc(other.stem)}">${esc(other.unnamed ? when(other) : other.stem)}</a>`);
  return `<div class="game">
      <div class="versions-head">
        <h3>Game</h3>
        <a href="${esc(game.url)}" title="The game's stats & all the clips saved during it">Carnage Report</a>
      </div>
      <div ${game.map_name ? "" : `title="${GUESS_TITLE}"`}>${esc(game.game_type)} on ${esc(clipMapLabel(clip))}</div>
      <div class="hint">${esc(when({ modified: game.started_at }))} · ${minutesSeconds(game.duration_seconds)} long · ${saved}</div>
      ${links.length ? `<div class="hint">Also from this game: ${links.join(", ")}</div>` : ""}
    </div>`;
}

async function recycleOutput(fileName) {
  if (!confirm(`Move ${fileName} to the Recycle Bin?`)) return;
  if (state.viewing === fileName) showOriginal();  // Windows won't move a file the browser is still streaming
  await api(`/api/clips/${enc(state.clip.stem)}/outputs/${enc(fileName)}`, { method: "DELETE" });
  await refreshClips();
}

// Move the clip & all its encodes to the Recycle Bin, then open the next clip in the list
async function deleteClip() {
  const clip = state.clip;
  const count = clip.outputs.length;
  if (!confirm(`Move ${clip.file_name} and its ${count} encode${count === 1 ? "" : "s"} to the Recycle Bin?`)) return;
  const stems = [...list.querySelectorAll(".clip")].map(item => item.dataset.stem);
  const index = stems.indexOf(clip.stem);
  const next = stems[index + 1] ?? stems[index - 1];
  unloadVideo();  // Windows won't move a file the browser is still streaming
  try {
    await api(`/api/clips/${enc(clip.stem)}`, { method: "DELETE" });
  } catch (error) {
    video.src = videoUrl();
    throw error;
  }
  await loadClips();
  if (next) {
    history.replaceState(null, "", `#${enc(next)}`);  // Back shouldn't lead to the deleted clip
    await selectClip(next);
  } else {
    history.replaceState(null, "", location.pathname);
    closeClip();
  }
}

// The speed is set before the src changes, which resets it to the default speed
function showOutput(fileName) {
  state.viewing = fileName;
  applySpeed();
  video.src = videoUrl();
  video.play();
  renderOutputs();
}

function showOriginal() {
  state.viewing = null;
  applySpeed();
  video.src = videoUrl();
  renderOutputs();
}

function unloadVideo() {
  if (!video) return;
  video.pause();
  video.removeAttribute("src");
  video.load();
}

////////////////////////////////////////////////////////////////////////////////////////////////////
// Jobs

const queueEl = $("#queue");
const jobsPanel = $("#jobs-panel");
queueEl.onclick = () => jobsPanel.classList.toggle("open");
const helpButton = $("#help-button");
const helpPanel = $("#help-panel");
function toggleHelp(open = !helpPanel.classList.contains("open")) {
  helpPanel.classList.toggle("open", open);
  helpButton.classList.toggle("on", open);
}
helpButton.onclick = () => toggleHelp();
document.addEventListener("click", event => {
  if (!jobsPanel.contains(event.target) && !queueEl.contains(event.target)) jobsPanel.classList.remove("open");
  if (!helpPanel.contains(event.target) && !helpButton.contains(event.target)) toggleHelp(false);
});

// The queue bar & jobs panel are re-rendered ~10×/s. Replacing them between a mouse press and its release removes the
// pressed element, and Chrome then drops the click, so hold off while the mouse is down (and skip unchanged markup).
let pointerDown = false;
document.addEventListener("pointerdown", () => { pointerDown = true; }, true);
for (const type of ["pointerup", "pointercancel"]) document.addEventListener(type, () => { pointerDown = false; }, true);
window.addEventListener("blur", () => { pointerDown = false; });
const renderedHTML = new WeakMap();
function setHTML(element, html) {
  if (pointerDown || renderedHTML.get(element) === html) return;
  element.innerHTML = html;
  renderedHTML.set(element, html);
}

let lastFinished = null;
let refreshingClips = null;
let refreshAgain = false;

// Reload the clip list (and the open clip's encodes) once a job finishes. A call made mid-reload queues one more
// reload, since the one in flight may have started before that job finished.
function refreshClips() {
  if (refreshingClips) { refreshAgain = true; return refreshingClips; }
  refreshingClips = (async () => {
    try {
      await loadClips();
      // The full details, since the list leaves out the encodes' resolution, codec etc.
      if (state.clip && state.clips.some(c => c.stem === state.clip.stem)) {
        const fresh = await api(`/api/clips/${enc(state.clip.stem)}`);
        if (!dragging && state.clip?.stem === fresh.stem) { Object.assign(state.clip, fresh); renderOutputs(); }
      }
    } catch (error) {
      console.warn("Couldn't refresh clips:", error);
    } finally {
      refreshingClips = null;
      if (refreshAgain) { refreshAgain = false; refreshClips(); }
    }
  })();
  return refreshingClips;
}
const gpuName = gpu => ({ 0: "4090", 1: "3080 Ti" })[gpu] ?? `GPU ${gpu}`;

async function pollJobs() {
  try {
    state.jobs = await api("/api/jobs");
  } catch { return; }
  const running = state.jobs.filter(j => j.status === "running").sort((a, b) => (a.gpu ?? 0) - (b.gpu ?? 0));
  setHTML(queueEl, running.map(job =>
    `<span class="slot" title="${esc(job.kind)}: ${esc(job.clip)} (${progressLabel(job)})">${gpuName(job.gpu)}<div class="bar ${job.attempt > 1 ? "retry" : ""}"><div style="width:${job.progress * 100}%"></div></div></span>`
  ).join("") + `<span>${esc(jobsSummary(state.jobs))}</span>`);

  setHTML(jobsPanel, state.jobs.slice(0, 60).map(job => {
    const detail = job.kind === "edit" ? `${job.preset} ${clockTime(job.start)}–${clockTime(job.end)}`
      : job.kind === "rename" ? `→ ${job.new_name}` : job.preset;
    const status = job.status === "running" ? `${gpuName(job.gpu)} ${progressLabel(job)}` : job.status;
    return `<div class="job">
      <div class="what"><b>${esc(job.kind)}</b> ${esc(job.clip)} <span class="hint">${esc(detail ?? "")}</span>
        ${job.error ? `<div class="error">${esc(job.error)}</div>` : ""}
        ${job.output && job.status === "done" ? `<div class="hint">${esc(job.output)}</div>` : ""}</div>
      <div>${esc(status)} ${job.status === "queued" ? `<button class="small" data-cancel="${job.id}">Cancel</button>` : ""}</div>
      ${job.status === "running" ? `<div class="bar ${job.attempt > 1 ? "retry" : ""}"><div style="width:${job.progress * 100}%"></div></div>` : ""}
    </div>`;
  }).join("") || `<div class="job hint">No jobs</div>`);

  // Refresh the list (and the open clip) whenever a job finishes, or renames its clip (which an edit with a new name
  // does first, before encoding)
  const finishedKey = state.jobs.filter(j => j.finished_at || j.status === "running").map(j => j.id + j.status + j.clip).join();
  const changed = finishedKey !== lastFinished;
  lastFinished = finishedKey;

  // A job is renaming the open clip: let go of the file while it runs (Windows won't rename an open file),
  // then reopen the clip under its new name
  const waiting = state.waitingFor && state.jobs.find(j => j.id === state.waitingFor.id);
  if (waiting && state.clip?.stem !== state.waitingFor.stem) {
    state.waitingFor = null; // Moved on to another clip
  } else if (waiting && waiting.clip !== state.waitingFor.stem && waiting.status !== "failed") {
    state.waitingFor = null;
    await selectClip(waiting.clip, true);
  } else if (waiting?.status === "running") {
    unloadVideo();
  } else if (waiting && waiting.status !== "queued") {
    state.waitingFor = null;
    if (waiting.status === "failed") $("#generate-status").innerHTML = `<span class="error">${esc(waiting.error)}</span>`;
    if (!video.getAttribute("src")) video.src = videoUrl();
  }

  if (changed) {
    refreshClips(); // Not awaited: the clip list takes ~0.1 s to load, which would stall the progress updates
  } else if (state.clips.length) {
    // Just update the progress badges (running jobs listed first, so they win over queued ones for the same clip)
    const active = new Map();
    for (const job of state.jobs) if (["running", "queued"].includes(job.status) && !active.has(job.clip)) active.set(job.clip, job);
    for (const clip of state.clips) clip.job = active.get(clip.stem) ?? null;
    updateBadges();
  }
  if (state.clip) {
    const mine = state.jobs.find(j => j.clip === state.clip.stem && j.kind !== "auto" && ["queued", "running"].includes(j.status));
    const status = $("#generate-status");
    if (status && mine) status.innerHTML = `<span class="hint">${mine.status === "running" ? `Encoding… ${progressLabel(mine)}` : "Queued…"}</span>`;
    else if (status && /Queued|Encoding|Renaming/.test(status.textContent)) {
      const done = state.jobs.find(j => j.clip === state.clip.stem && j.kind !== "auto" && j.finished_at);
      status.innerHTML = done?.status === "done" ? `<span class="hint">Done: <code>${esc(done.output)}</code></span>` : "";
    }
  }
}

jobsPanel.addEventListener("click", async event => {
  if (event.target.dataset.cancel) {
    await api(`/api/jobs/${event.target.dataset.cancel}`, { method: "DELETE" });
    await pollJobs();
  }
});

////////////////////////////////////////////////////////////////////////////////////////////////////
// Keyboard shortcuts

// Typing in a text box (name, search, start/end) or a dropdown never triggers shortcuts
const isTyping = el => el.isContentEditable || el.matches("textarea, select, input:not([type=range], [type=checkbox], [type=radio], [type=button])");

document.addEventListener("keydown", event => {
  if (isTyping(event.target) || event.isComposing || event.metaKey) return;
  // V, N/P, ? & Esc (closing the help) work even with no clip open (as does Alt+H, in common.js)
  if (event.code === "KeyV" && !event.ctrlKey && !event.altKey && !event.shiftKey) {
    setMode(state.mode === "viewer" ? "editor" : "viewer", true);
    event.preventDefault();
    return;
  }
  if ((event.code === "KeyN" || event.code === "KeyP") && !event.ctrlKey && !event.altKey && !event.shiftKey) {
    stepClip(event.code === "KeyN" ? 1 : -1);
    event.preventDefault();
    return;
  }
  if (event.key === "?" || (event.key === "Escape" && helpPanel.classList.contains("open"))) {
    toggleHelp(event.key === "?" ? undefined : false);
    event.preventDefault();
    return;
  }
  if (!video || !state.clip) return;
  // Ctrl+↑/↓ nudges the start, Alt+↑/↓ the end, to the next 0.1 s (like the inputs' arrows: 17.53 -> 17.6 / 17.5)
  if (event.ctrlKey !== event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
    if (!editingRange()) return;
    const tenths = (event.ctrlKey ? activeRange().start : activeRange().end) * 10;
    const next = (event.key === "ArrowUp" ? Math.floor(tenths + 1e-6) + 1 : Math.ceil(tenths - 1e-6) - 1) / 10;
    if (event.ctrlKey) setStart(next); else setEnd(next);
    reviewEdge(event.ctrlKey ? "start" : "end");
    event.preventDefault();
    return;
  }
  if (event.code === "KeyC" && event.altKey && !event.shiftKey && !event.ctrlKey) {
    if (!document.body.classList.contains("hide-crop-button")) $("#crop").click();
    event.preventDefault();
    return;
  }
  const arrow = { ArrowLeft: -1, ArrowRight: 1 }[event.key] || 0;
  if (event.altKey || (event.ctrlKey && !arrow)) return;
  const frame = 1 / (state.clip.fps || 60);
  const [lo, hi] = playbackRange();
  const step = seconds => { video.currentTime = clamp(video.currentTime + seconds, lo, hi); };  // Within the range playing
  switch (event.key) {
    case " ": togglePlay(); break;
    case "i": case "I": if (editingRange()) setStart(video.currentTime); break;
    case "o": case "O": if (editingRange()) setEnd(video.currentTime); break;
    case "s": case "S": switchRange(); break;
    // ←/→ jump 1 s, 5 s with Shift, 10 s with Ctrl
    case "ArrowLeft": case "ArrowRight": seekTransport(transportTime() + arrow * (event.ctrlKey ? 10 : event.shiftKey ? 5 : 1)); break;
    case ",": video.pause(); step(-frame); break;
    case ".": video.pause(); step(frame); break;
    case "Home": seekTransport(0); break;
    case "End": video.pause(); seekTransport(transportLength()); break;
    case "l": case "L": $("#loop").click(); break;
    case "f": case "F": toggleFullscreen(); break;
    default:
      // 0–9 jump to 0–90% of the way through, like YouTube
      if (!/^[0-9]$/.test(event.key)) return;
      seekTransport(transportLength() * Number(event.key) / 10);
  }
  event.preventDefault();
});

////////////////////////////////////////////////////////////////////////////////////////////////////
// Start

(async () => {
  [state.presets] = await Promise.all([api("/api/presets"), loadClips()]);
  const initial = decodeURIComponent(location.hash.slice(1));
  if (initial && state.clips.some(c => c.stem === initial)) selectClip(initial, false, true);
  await pollJobs();
  // Poll again 100 ms after each response (rather than on a fixed timer, so slow responses never pile up)
  const pollLoop = async () => {
    try { await pollJobs(); } catch (error) { console.error(error); }
    setTimeout(pollLoop, 100);
  };
  setTimeout(pollLoop, 100);
  setInterval(() => loadClips().catch(error => console.warn("Couldn't refresh clips:", error)), 15000);
})();
