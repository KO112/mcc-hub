// Shared by every page (loaded before the page's own script, at the end of <body>): small helpers, the API & storage
// wrappers, and Alt+H

const $ = (selector, root = document) => root.querySelector(selector);
const esc = text => String(text ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
const enc = encodeURIComponent;
const clamp = (value, lo, hi) => Math.min(Math.max(value, lo), hi);

// localStorage, which can throw (e.g. with site data blocked): a failed read is null, a failed write is skipped
const store = {
  get: key => { try { return localStorage.getItem(key); } catch { return null; } },
  set: (key, value) => { try { localStorage.setItem(key, value); } catch {} },
  remove: key => { try { localStorage.removeItem(key); } catch {} },
};

// Fetch JSON from the app, sending `options.body` as JSON. An error response throws its `detail` (FastAPI's message)
async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: options.body ? { "Content-Type": "application/json" } : undefined,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).detail ?? detail; } catch {}
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return response.status === 204 ? null : response.json();
}

// A carnage report's map, with its variant when that's named differently
function mapLabel(game, unknown = "Unknown") {
  if (game.map_name && game.map_variant && game.map_variant !== game.map_name) return `${game.map_name} (${game.map_variant})`;
  return game.map_name || game.map_variant || unknown;
}

// The encode queue in the header, e.g. "2 encoding · 1 queued" (from /api/jobs)
function jobsSummary(jobs) {
  const running = jobs.filter(j => j.status === "running").length, queued = jobs.filter(j => j.status === "queued").length;
  return (running ? `${running} encoding` : "Idle") + (queued ? ` · ${queued} queued` : "");
}

// Alt+H (on any page, remembered) hides the Compare tab. The editor also hides its Crop Preview button & the
// resolutions, listening for the "hide-crop-button" event this sends
document.body.classList.toggle("hide-crop-button", store.get("hideCropButton") === "1");
document.addEventListener("keydown", event => {
  if (event.code !== "KeyH" || !event.altKey || event.ctrlKey || event.shiftKey || event.metaKey || event.isComposing) return;
  const hidden = document.body.classList.toggle("hide-crop-button");
  store.set("hideCropButton", hidden ? "1" : "0");
  document.dispatchEvent(new CustomEvent("hide-crop-button", { detail: { hidden } }));
  event.preventDefault();
});
