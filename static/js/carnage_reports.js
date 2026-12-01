// The carnage report pages (after common.js)

// "/" comes here, so links from before the routes forward on: "/#<clip>" to the clip (in the last mode used), and
// "#/games/<id>" (from before the carnage reports moved into this app) to its page
if (location.hash.startsWith("#/")) location.replace(location.hash.slice(1).replace(/^\/players\b/, "/stats"));
else if (location.hash.length > 1) location.replace(`/${store.get("mode") === "viewer" ? "viewer" : "editor"}${location.hash}`);

const TEAM_COLORS = { Red: "--red", Blue: "--blue", Green: "--green", Orange: "--orange", Purple: "--purple", Gold: "--gold", Brown: "--brown", Pink: "--pink" };
const app = document.getElementById("app");
// Shown in the Player Stats, Player Pairings & Games views (moved into whichever is open)
// The game type filter: a click picks one type, Ctrl+click adds or removes one & Shift+click adds every type from the
// last one clicked to this one. None picked = all game types
const gameTypes = { all: [], picked: new Set(), anchor: null, options: [] };
const gameTypeButton = el("button", {
  type: "button", class: "multi-button", "aria-haspopup": "listbox", "aria-expanded": "false", "aria-label": "Game types",
  onclick: () => openGameTypes(gameTypeList.hidden),
});
const allGameTypesOption = gameTypeOption("All Game Types", null);
allGameTypesOption.classList.add("all");
const gameTypeList = el("div", { class: "multi-list", role: "listbox", "aria-multiselectable": "true", hidden: true },
  allGameTypesOption, el("div", { class: "hint" }, "Ctrl+click to add or remove one · Shift+click to add a range"));
const minMinutesInput = el("input", { type: "number", min: 0, step: 0.5, "aria-label": "Minimum length in minutes" });
const minPlayersInput = el("input", { type: "number", min: 0, step: 1, "aria-label": "Minimum number of players" });
const filters = el("div", { class: "filters" },
  el("div", { class: "filter" }, "Game Type", el("div", { class: "multi" }, gameTypeButton, gameTypeList)),
  el("label", { class: "filter", title: "Leave out games shorter than this (0 = keep all)" }, "Min Length", minMinutesInput, "min"),
  el("label", { class: "filter", title: "Leave out games with fewer players than this in their carnage report (0 = keep all)" },
    "Min Players", minPlayersInput));
minMinutesInput.value = store.get("minMinutes") ?? "3";
minPlayersInput.value = store.get("minPlayers") ?? "4";

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value);
  }
  node.append(...children.flat().filter(child => child !== null && child !== undefined));
  return node;
}

function gameTypeOption(label, index) {
  return el("div", {
    class: "multi-option", role: "option", "aria-selected": "false",
    onmousedown: event => event.preventDefault(),  // No text selection on Shift+click
    onclick: event => pickGameType(index, event),
  }, el("span", { class: "check" }, "✓"), label);
}
function openGameTypes(open) {
  gameTypeList.hidden = !open;
  gameTypeButton.setAttribute("aria-expanded", String(open));
}
// The picked types, in the list's order
function pickedGameTypes() {
  return gameTypes.all.filter(type => gameTypes.picked.has(type));
}
function pickGameType(index, event) {
  const { all, picked } = gameTypes;
  if (index === null) {  // All Game Types
    picked.clear();
    gameTypes.anchor = null;
    openGameTypes(false);
  } else if (event.shiftKey && gameTypes.anchor !== null) {  // Adds the range (keeping where it started from)
    for (let i = Math.min(gameTypes.anchor, index); i <= Math.max(gameTypes.anchor, index); i++) picked.add(all[i]);
  } else if (event.ctrlKey || event.metaKey || event.shiftKey) {
    if (!picked.size) all.forEach(type => picked.add(type));  // From all of them (all shown checked), e.g. to leave one out
    if (!picked.delete(all[index]) || event.shiftKey) picked.add(all[index]);
    gameTypes.anchor = index;
  } else {
    picked.clear();
    picked.add(all[index]);
    gameTypes.anchor = index;
    openGameTypes(false);
  }
  if (picked.size === all.length) picked.clear();  // Every type = all game types
  store.set("gameTypes", JSON.stringify(pickedGameTypes()));
  showGameTypes();
  route();
}
function showGameTypes() {
  const picked = pickedGameTypes();
  gameTypeButton.textContent = !picked.length ? "All Game Types" : picked.length === 1 ? picked[0] : `${picked.length} Game Types`;
  gameTypeButton.title = picked.length > 1 ? picked.join("\n") : "";
  allGameTypesOption.setAttribute("aria-selected", String(!picked.length));
  // With all game types, every type is checked too
  gameTypes.options.forEach((option, i) => option.setAttribute("aria-selected", String(!picked.length || gameTypes.picked.has(gameTypes.all[i]))));
}
// Clicking elsewhere or Escape closes the list
document.addEventListener("click", event => {
  if (!gameTypeList.hidden && !event.composedPath().includes(gameTypeButton.parentElement)) openGameTypes(false);
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !gameTypeList.hidden) { openGameTypes(false); gameTypeButton.focus(); }
});

// Query string for the filters (no game types = all game types, min length or players 0 = any)
function minMinutes() {
  return Math.max(0, Number(minMinutesInput.value) || 0);
}
function minPlayers() {
  return Math.max(0, Math.floor(Number(minPlayersInput.value) || 0));
}
function filtersQuery(prefix = "&") {
  const params = new URLSearchParams();
  for (const type of pickedGameTypes()) params.append("game_type", type);
  if (minMinutes()) params.set("min_minutes", minMinutes());
  if (minPlayers()) params.set("min_players", minPlayers());
  return params.size ? prefix + params : "";
}
function gamesCountLabel(count) {
  const limits = [minMinutes() && `${minMinutes()}+ min`, minPlayers() && `${minPlayers()}+ players`].filter(Boolean);
  const length = limits.length ? ` of ${limits.join(", ")}` : "";
  const types = pickedGameTypes();
  return `${count} ${types.length === 1 ? `${types[0]} ` : ""}game${count === 1 ? "" : "s"}${length} archived`
    + (types.length > 1 ? ` · ${types.length} game types` : "");
}

function fmtValue(value, kind) {
  if (value === null || value === undefined || value === "") return "—";
  if (kind === "pct") return `${Math.round(value * 100)}%`;
  if (kind === "float") return Number(value).toFixed(2);
  return String(value);
}
function fmtDuration(seconds) {
  const m = Math.floor(seconds / 60), s = String(seconds % 60).padStart(2, "0");
  return `${m}:${s}`;
}
function fmtHours(seconds) {
  const minutes = Math.round(seconds / 60), hours = Math.floor(minutes / 60);
  return hours ? `${hours}h ${minutes % 60}m` : `${minutes}m`;
}
function fmtDate(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
function fmtTime(date) {
  return date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}
function gameStart(g) {
  return new Date(g.started_at ? Date.parse(g.started_at) : Date.parse(g.ended_at) - g.duration_seconds * 1000);
}
const playerPath = gamertag => `/players/${encodeURIComponent(gamertag)}`;
function playerLink(gamertag) {
  return el("a", { class: "player", href: playerPath(gamertag), title: `${gamertag}'s games` }, gamertag);
}
// A player with their kills/assists/deaths
function playerKad(p) {
  return el("span", { class: "p" }, playerLink(p.gamertag), el("span", { class: "kad", title: "Kills/assists/deaths" }, `${p.kills}/${p.assists}/${p.deaths}`));
}
// A player with their (kills+assists)/deaths written out, e.g. "(12+3)/10" (& worked out on hover)
function playerKadRatio(p) {
  const ratio = p.deaths ? (p.kills + p.assists) / p.deaths : p.kills + p.assists;
  return el("span", { class: "p" }, playerLink(p.gamertag),
    el("span", { class: `kad ${p.kills >= p.deaths ? "good" : "bad"}`, title: `(Kills+assists)/deaths = ${ratio.toFixed(2)}; green if kills ≥ deaths` },
      `(${p.kills}+${p.assists})/${p.deaths}`));
}
function ratioClass(ratio) {
  return ratio >= 1 ? "good" : "bad";
}
function teamChip(team) {
  return team ? el("span", { class: "chip", style: `background: var(${TEAM_COLORS[team] || "--muted"})` }) : null;
}
// The winning or losing side(s) of a game: each team (its chip & score, then its players), or each player in a
// free-for-all (score, then gamertag), with everyone's kills/assists/deaths. When everyone tied, the first side goes
// with the winners & the rest with the losers (marked as a tie)
function sides(game, won) {
  const all = game.teams.length ? game.teams : game.scoreboard;
  const isWinner = side => game.teams.length ? side.won : side.standing === 0;
  const tie = all.every(isWinner);
  const picked = tie ? (won ? all.slice(0, 1) : all.slice(1)) : all.filter(side => isWinner(side) === won);
  const items = picked.map(side => game.teams.length
    ? el("span", { class: "side", title: `${side.name}${side.won ? " (won)" : ""}` },
      teamChip(side.name), el("b", { class: "score" }, side.score), game.scoreboard.filter(p => p.team === side.name).map(playerKadRatio))
    : el("span", { class: "side" }, el("b", { class: "score" }, side.score), playerKadRatio(side)));
  return tie && won ? [...items, el("span", { class: "badge", title: "Tied for first" }, "Tie")] : items;
}

// Column titles only wrap between words: not at hyphens ("K+A-D") or before a lone symbol ("Win %")
function unbreakable(label) {
  return label.replace(/-/g, "\u2011").replace(/ (?=\S$)/, "\u00a0");  // Non-breaking hyphen & space
}

// Sortable table from a {columns, rows} StatsTable. `sortKey`/`sortAsc` give the default sort (which should match the
// rows' order, as ties keep that order). Clicking a column sorts by it, then reverses, then goes back to the default.
function statsTable(table, { sortKey, sortAsc = false, rowAttrs, playerKeys = [] } = {}) {
  let key = sortKey, asc = sortAsc;
  const wrap = el("div", { class: "table-wrap" });

  // Runs of columns sharing a group, for the row of titles over them
  const runs = [];
  for (const col of table.columns) {
    const run = runs.at(-1);
    if (run && run.group === (col.group ?? null)) { run.span++; run.last = col.key; }
    else runs.push({ group: col.group ?? null, span: 1, first: col.key, last: col.key });
  }
  // Groups are lined off from the columns beside them (not at the table's edges, which already end them)
  const grouped = runs.filter(run => run.group);
  const tableFirst = table.columns[0]?.key, tableLast = table.columns.at(-1)?.key;
  const runStarts = new Set(grouped.map(run => run.first).filter(key => key !== tableFirst));
  const runEnds = new Set(grouped.map(run => run.last).filter(key => key !== tableLast));
  const groupRow = grouped.length
    ? el("tr", { class: "groups" }, runs.map(run => el("th", {
      colspan: run.span,
      class: [runStarts.has(run.first) ? "group-start" : "", run.group && runEnds.has(run.last) ? "group-end" : ""].filter(Boolean).join(" "),
    }, run.group ?? "")))
    : null;
  const cellClass = (col, ...extra) => [
    col.kind === "text" ? "text" : "", runStarts.has(col.key) ? "group-start" : "", runEnds.has(col.key) ? "group-end" : "", ...extra,
  ].filter(Boolean).join(" ");

  function render() {
    const rows = [...table.rows];
    if (key) {
      rows.sort((a, b) => {
        const x = a[key], y = b[key];
        const cmp = typeof x === "string" || typeof y === "string" ? String(x ?? "").localeCompare(String(y ?? "")) : (x ?? -Infinity) - (y ?? -Infinity);
        return asc ? cmp : -cmp;
      });
    }
    const head = el("tr", {}, table.columns.map(col => el("th", {
      class: cellClass(col, col.wrap ? "wrap" : "", col.mono ? "mono" : "", col.key === key ? "sorted" : "", col.key === key && asc ? "asc" : ""),
      onclick: () => {
        const firstAsc = col.kind === "text";  // Text A-Z first, numbers highest first
        if (col.key !== key) { key = col.key; asc = firstAsc; }
        else if (asc === firstAsc) asc = !asc;
        else { key = sortKey; asc = sortAsc; }
        render();
      },
    }, unbreakable(col.label))));
    const body = rows.map(row => el("tr", rowAttrs ? rowAttrs(row) : {}, table.columns.map(col =>
      el("td", { class: cellClass(col) }, col.key === "team" ? teamChip(row.team) : null,
        playerKeys.includes(col.key) && row[col.key] ? playerLink(row[col.key]) : fmtValue(row[col.key], col.kind))
    )));
    wrap.replaceChildren(el("table", {}, el("thead", {}, groupRow, head), el("tbody", {}, body.length ? body : el("tr", {}, el("td", { class: "empty text", colspan: table.columns.length }, "No games in this window")))));
  }
  render();
  return wrap;
}

// A session's heading: when it was played, how many games & how long, then `records` (on the right)
function sessionHeading(games, records, recordsTitle) {
  const start = new Date(Math.min(...games.map(gameStart))), end = new Date(Math.max(...games.map(g => Date.parse(g.ended_at))));
  return el("div", { class: "session-heading" },
    el("span", { class: "chevron" }, "▾"),
    el("strong", {}, start.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" })),
    el("span", { class: "detail" }, [
      new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).formatRange(start, end),
      `${games.length} game${games.length === 1 ? "" : "s"}`,
      fmtHours((end - start) / 1000),
    ].join(" · ")),
    el("span", { class: "records", title: recordsTitle }, records));
}

// The games (newest first) grouped by session, each under a heading row that collapses it (remembered in `storeKey`).
// `heading(games)` makes a session's heading & `gameRow(game)` the cells of each game's row (which opens the game)
function sessionsTable(games, { columns, heading, gameRow, storeKey }) {
  const sessions = [];
  for (const g of games) {  // A session's games are all together, as sessions don't overlap
    if (sessions.at(-1)?.start !== g.session_start) sessions.push({ start: g.session_start, games: [] });
    sessions.at(-1).games.push(g);
  }
  let collapsed;
  try { collapsed = new Set(JSON.parse(store.get(storeKey) || "[]")); } catch { collapsed = new Set(); }
  function toggle(body, start) {
    if (body.classList.toggle("collapsed")) collapsed.add(start); else collapsed.delete(start);
    store.set(storeKey, JSON.stringify([...collapsed]));
  }
  // Links in the row (the game, players) go where they lead instead
  const row = g => el("tr", { class: "link", onclick: event => { if (!event.target.closest("a")) navigate(gamePath(g.game_id)); } }, gameRow(g));
  const sessionBody = session => {
    const body = el("tbody", { class: `session${collapsed.has(session.start) ? " collapsed" : ""}` });
    body.append(
      el("tr", { class: "session-head", title: "Collapse or expand this session", onclick: () => toggle(body, session.start) },
        el("td", { colspan: columns.length }, heading(session.games))),
      ...session.games.map(row));
    return body;
  };
  return el("div", { class: "table-wrap" }, el("table", {},
    el("thead", {}, el("tr", {}, columns.map(c => el("th", { class: c.kind === "text" ? "text" : "", title: c.title, style: "cursor: default" }, c.label)))),
    sessions.map(sessionBody),
  ));
}
function sessionCountLabel(games) {
  const count = new Set(games.map(g => g.session_start)).size;
  return `${count} session${count === 1 ? "" : "s"}`;
}
// A game row's first cell: when it started (the session's heading has the date), linking to the game
function startedCell(g) {
  return el("td", { class: "text", title: `Ended ${fmtDate(g.ended_at)}` }, el("a", { href: gamePath(g.game_id) }, fmtTime(gameStart(g))));
}
function gameTypeCell(g) {
  return el("td", { class: "text" }, g.game_type, g.is_matchmaking ? el("span", { class: "badge" }, "Matchmaking") : null, g.incomplete ? el("span", { class: "badge" }, "Incomplete") : null);
}

// Every game, grouped by session, with each player's record in the session's heading (most wins first)
function gamesTable(games) {
  const kadTitle = "Each player's (kills+assists)/deaths follows their name (hover over it for the ratio)";
  const columns = [
    { label: "Started", kind: "text" },
    { label: "Map", kind: "text" },
    { label: "Game Type", kind: "text" },
    { label: "Duration", kind: "int" },
    { label: "Winners", kind: "text", title: kadTitle },
    { label: "Losers", kind: "text", title: kadTitle },
    { label: "Clips", kind: "int" },
  ];
  const heading = session => {
    const played = {}, won = {};
    for (const g of session) {
      for (const player of g.players) played[player] = (played[player] || 0) + 1;
      for (const player of g.winners) won[player] = (won[player] || 0) + 1;
    }
    const records = Object.keys(played).sort((a, b) => (won[b] || 0) - (won[a] || 0) || a.localeCompare(b));
    return sessionHeading(session,
      records.map(player => el("span", {}, `${player} `, el("b", {}, `${won[player] || 0}–${played[player] - (won[player] || 0)}`))),
      "Each player's wins–losses this session (a tie for first counts as a win)");
  };
  return sessionsTable(games, { columns, heading, storeKey: "collapsedSessions", gameRow: g => [
    startedCell(g),
    el("td", { class: "text" }, mapLabel(g)),
    gameTypeCell(g),
    el("td", {}, fmtDuration(g.duration_seconds)),
    el("td", { class: "text sides" }, sides(g, true)),
    el("td", { class: "text sides" }, sides(g, false)),
    el("td", {}, g.clip_count || ""),
  ] });
}

// Totals over a player's lines (from games' scoreboards)
function kadTotals(lines) {
  const [kills, assists, deaths] = ["kills", "assists", "deaths"].map(k => lines.reduce((sum, p) => sum + p[k], 0));
  return { kills, assists, deaths, wins: lines.filter(p => p.standing === 0).length, kd: deaths ? kills / deaths : kills, kad: deaths ? (kills + assists) / deaths : kills + assists };
}
function ordinal(n) {
  return n + (["th", "st", "nd", "rd"][n % 100 > 10 && n % 100 < 14 ? 0 : n % 10] || "th");
}

// One player's games, grouped by session: their result & stats, & who they played with & against
function playerGamesTable(games, lineOf) {
  const columns = [
    { label: "Started", kind: "text" },
    { label: "Map", kind: "text" },
    { label: "Game Type", kind: "text" },
    { label: "Result", kind: "text", title: "Win or loss (a tie for first counts as a win), then the score (theirs first) or their place" },
    { label: "Kills", kind: "int" },
    { label: "Assists", kind: "int" },
    { label: "Deaths", kind: "int" },
    { label: "K/D", kind: "int" },
    { label: "Duration", kind: "int" },
    { label: "With", kind: "text", title: "Teammates, with their kills/assists/deaths" },
    { label: "Against", kind: "text", title: "Opponents, with their kills/assists/deaths" },
    { label: "Clips", kind: "int" },
  ];
  const others = (g, together) => {
    const mine = lineOf(g);
    return el("span", { class: "side" }, g.scoreboard.filter(p => p !== mine && (g.teams.length > 0 && p.team === mine.team) === together).map(playerKad));
  };
  const result = g => {
    const mine = lineOf(g), won = mine.standing === 0;
    let detail;
    if (g.teams.length) {
      const ours = g.teams.find(t => t.name === mine.team);
      detail = [ours, ...g.teams.filter(t => t !== ours)].map(t => t?.score ?? "?").join("–");
    } else {
      detail = `${ordinal(mine.standing + 1)} of ${g.scoreboard.length}`;
    }
    return el("td", { class: "text" }, el("span", { class: won ? "win" : "loss" }, won ? "W" : "L"), " ", el("span", { class: "kad alone" }, detail));
  };
  const heading = session => {
    const t = kadTotals(session.map(lineOf));
    return sessionHeading(session, [
      el("span", {}, el("b", { class: "win" }, `${t.wins}W`), " / ", el("b", { class: "loss" }, `${session.length - t.wins}L`)),
      el("span", {}, "K/D ", el("b", { class: ratioClass(t.kd) }, t.kd.toFixed(2))),
      el("span", {}, "K/A/D ", el("b", {}, `${t.kills}/${t.assists}/${t.deaths}`)),
    ], "Their wins & losses this session (a tie for first counts as a win), K/D & total kills/assists/deaths");
  };
  return sessionsTable(games, { columns, heading, storeKey: "collapsedPlayerSessions", gameRow: g => {
    const mine = lineOf(g), kd = mine.deaths ? mine.kills / mine.deaths : mine.kills;
    return [
      startedCell(g),
      el("td", { class: "text" }, mapLabel(g)),
      gameTypeCell(g),
      result(g),
      el("td", {}, mine.kills),
      el("td", {}, mine.assists),
      el("td", {}, mine.deaths),
      el("td", { class: ratioClass(kd) }, kd.toFixed(2)),
      el("td", {}, fmtDuration(g.duration_seconds)),
      el("td", { class: "text sides" }, others(g, true)),
      el("td", { class: "text sides" }, others(g, false)),
      el("td", {}, g.clip_count || ""),
    ];
  } });
}

// Player Stats & Player Pairings: a table over the last N games (per player or pairing), sessions, days or weeks
async function renderStats(endpoint, per, sortKey, playerKeys) {
  const mode = el("select", {},
    el("option", { value: "games" }, `games (per ${per})`),
    el("option", { value: "sessions" }, "sessions"),
    el("option", { value: "days" }, "days"),
    el("option", { value: "weeks" }, "weeks"));
  const n = el("input", { type: "number", min: 0, step: 1, "aria-label": "N" });
  mode.value = store.get("statsMode") || "games";
  n.value = store.get("statsN") ?? "0";
  const statsHolder = el("div", {}, el("div", { class: "empty" }, "Loading…"));

  app.replaceChildren(
    el("section", { class: "fit" },
      el("div", { class: "controls" }, el("span", {}, "Last"), n, mode, el("span", { class: "hint" }, "0 = all history"), filters),
      statsHolder),
  );

  async function loadStats() {
    const count = Math.max(0, parseInt(n.value, 10) || 0);
    store.set("statsMode", mode.value); store.set("statsN", String(count));
    try {
      const data = await api(`${endpoint}?mode=${mode.value}&n=${count}${filtersQuery()}`);
      document.getElementById("subtitle").textContent = gamesCountLabel(data.game_count);
      statsHolder.replaceChildren(statsTable(data.stats, { sortKey, playerKeys, rowAttrs: playerKeys.includes("gamertag") ? row => ({
        class: "link", title: `${row.gamertag}'s games`,
        onclick: event => { if (!event.target.closest("a")) navigate(playerPath(row.gamertag)); },
      }) : undefined }));
    } catch (err) {
      statsHolder.replaceChildren(el("div", { class: "empty" }, `Couldn't load stats: ${err.message}`));
    }
  }
  mode.addEventListener("change", loadStats);
  n.addEventListener("change", loadStats);
  loadStats();
}

async function renderGames() {
  const gamesHolder = el("div", {}, el("div", { class: "empty" }, "Loading…"));
  app.replaceChildren(el("section", { class: "fit" }, el("div", { class: "controls" }, filters), gamesHolder));
  try {
    const games = await api(`/api/games${filtersQuery("?")}`);
    document.getElementById("subtitle").textContent = `${gamesCountLabel(games.length)} · ${sessionCountLabel(games)}`;
    gamesHolder.replaceChildren(gamesTable(games));
  } catch (err) {
    gamesHolder.replaceChildren(el("div", { class: "empty" }, `Couldn't load games: ${err.message}`));
  }
}

// One player: their headline numbers over the filtered games, then their match history by session
async function renderPlayer(gamertag) {
  const holder = el("div", {}, el("div", { class: "empty" }, "Loading…"));
  const title = el("h2", {}, gamertag);
  app.replaceChildren(el("section", { class: "fit" }, el("div", { class: "player-head" }, title, filters), holder));
  document.title = `${gamertag} — MCC Hub`;
  let games;
  try {
    games = await api(`/api/games?player=${encodeURIComponent(gamertag)}${filtersQuery()}`);
  } catch (err) {
    holder.replaceChildren(el("div", { class: "empty" }, `Couldn't load games: ${err.message}`));
    return;
  }
  document.getElementById("subtitle").textContent = `${gamesCountLabel(games.length)} · ${sessionCountLabel(games)}`;
  if (!games.length) {
    holder.replaceChildren(el("div", { class: "empty" }, "No games with these filters"));
    return;
  }
  const key = gamertag.toLowerCase(), lineOf = g => g.scoreboard.find(p => p.gamertag.toLowerCase() === key);
  title.textContent = lineOf(games[0]).gamertag;  // As they spell it
  document.title = `${title.textContent} — MCC Hub`;

  const t = kadTotals(games.map(lineOf));
  const card = (label, value, attrs = {}) => el("div", { class: "card", ...attrs }, el("dt", {}, label), el("dd", {}, value));
  holder.replaceChildren(
    el("dl", { class: "cards" },
      card("Games", games.length),
      card("Wins", el("span", { class: "win" }, t.wins)),
      card("Losses", el("span", { class: "loss" }, games.length - t.wins)),
      card("Win %", `${Math.round(t.wins / games.length * 100)}%`, { title: "A tie for first counts as a win" }),
      card("Kills", t.kills),
      card("Assists", t.assists),
      card("Deaths", t.deaths),
      card("K/D", el("span", { class: ratioClass(t.kd) }, t.kd.toFixed(2))),
      card("(K+A)/D", el("span", { class: ratioClass(t.kad) }, t.kad.toFixed(2))),
      card("Time Played", fmtHours(games.reduce((sum, g) => sum + g.duration_seconds, 0)))),
    playerGamesTable(games, lineOf));
}

async function renderGame(gameId) {
  app.replaceChildren(el("div", { class: "empty" }, "Loading…"));
  let game;
  try {
    game = await api(`/api/games/${encodeURIComponent(gameId)}`);
  } catch (err) {
    app.replaceChildren(el("section", {}, el("p", {}, `Couldn't load game: ${err.message}`), el("a", { href: "/games" }, "← All games")));
    return;
  }

  const meta = [
    ["Ended", fmtDate(game.ended_at)],
    ["Started", fmtDate(game.started_at)],
    ["Duration", fmtDuration(game.duration_seconds)],
    ["Game Type", game.game_type],
    ["Map", game.map_name || "Unknown"],
    ["Map Variant", game.map_variant || "Unknown"],
    ["Mode", game.is_matchmaking ? `Matchmaking${game.hopper_name ? ` (${game.hopper_name})` : ""}` : "Custom Game"],
    ["Players", game.player_count],
    ["Completed", game.incomplete ? "No" : "Yes"],
  ];
  if (!game.teams.length) meta.push(["Winner", game.winners.join(", ") || "—"]);

  app.replaceChildren(el("section", {},
    el("p", {}, el("a", { href: "/games" }, "← All games")),
    el("h2", {}, `${game.game_type} on ${mapLabel(game)}`),
    el("dl", { class: "meta" }, meta.map(([label, value]) => el("div", {}, el("dt", {}, label), el("dd", {}, String(value))))),
    game.teams.length ? el("div", { class: "teams" }, game.teams.map(t =>
      el("div", { class: `team${t.won ? " won" : ""}`, style: `background: var(${TEAM_COLORS[t.name] || "--muted"})` }, `${t.name}: ${t.score}`))) : null,
    statsTable(game.stats, { playerKeys: ["gamertag", "killed_most", "most_killed_by"] }),
    el("p", { class: "hint" }, `Source: ${game.file_name}`),
  ), ...(game.clips.length ? [clipsSection(game)] : []));
  document.title = `${game.game_type} on ${mapLabel(game)} — MCC Hub`;
}

// The clips saved during the game, each opening in the clip editor
function clipsSection(game) {
  const moment = clip => {
    const offset = Math.round(clip.offset_seconds);
    return offset <= game.duration_seconds ? `Saved ${fmtDuration(offset)} in` : `Saved ${fmtDuration(offset - game.duration_seconds)} after the end`;
  };
  return el("section", {},
    el("h2", {}, "Clips"),
    el("div", { class: "clips" }, game.clips.map(clip =>
      el("a", { class: "clip-card", href: `/viewer#${encodeURIComponent(clip.stem)}`, title: "Open in the clip viewer" },
        el("img", { loading: "lazy", alt: "", src: `/api/clips/${encodeURIComponent(clip.stem)}/thumb`, onerror: event => event.target.remove() }),
        el("div", {},
          el("div", { class: `name${clip.unnamed ? " unnamed" : ""}` }, clip.unnamed ? "Unnamed clip" : clip.stem),
          el("div", { class: "when" }, moment(clip))),
      ))),
  );
}

////////////////////////////////////////////////////////////////////////////////////////////////////
// Routing: /stats, /pairings, /games, /games/<id> & /players/<gamertag> are all this page, switched between without
// reloading

const PAGE_PATH = /^\/(stats|pairings|games|players)(?:\/([^/]+))?\/?$/;
const TAB_TITLES = { stats: "Player Stats", pairings: "Player Pairings", games: "Games" };
const gamePath = gameId => `/games/${encodeURIComponent(gameId)}`;

function route() {
  let [, tab, id] = location.pathname.match(PAGE_PATH) || [, "stats"];
  if (tab === "players" && !id) tab = "stats";
  document.title = `${TAB_TITLES[tab] ?? "Player"} — MCC Hub`;
  // A player's page comes under Player Stats
  for (const link of document.querySelectorAll("#report-tabs a")) link.classList.toggle("on", link.dataset.tab === (tab === "players" ? "stats" : tab));
  if (tab === "players") renderPlayer(decodeURIComponent(id));
  else if (tab === "games" && id) renderGame(decodeURIComponent(id));
  else if (tab === "games") renderGames();
  else if (tab === "pairings") renderStats("/api/pairings", "pairing", "win_rate", ["player_1", "player_2"]);  // Then by the players (the rows' order)
  else renderStats("/api/stats", "player", "win_rate", ["gamertag"]);  // Then by player (the rows' order)
}
function navigate(path) {
  if (path !== location.pathname) { history.pushState(null, "", path); route(); }
}
// Plain clicks on links to this page's views (Ctrl/middle-click still open a new tab)
document.addEventListener("click", event => {
  const link = event.target.closest("a[href]");
  if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const url = new URL(link.href);
  if (url.origin !== location.origin || !PAGE_PATH.test(url.pathname)) return;
  event.preventDefault();
  navigate(url.pathname);
});
window.addEventListener("popstate", route);

// The clip tabs open the clip editor (in that mode) or the compare page
document.getElementById("mode-tabs").addEventListener("click", event => {
  const mode = event.target.dataset.mode;
  if (mode === "compare") { location.href = "/compare"; return; }
  if (mode) location.href = `/${mode}`;
});

// The clip encodes, in brief (the clip editor has the details)
async function pollJobs() {
  try {
    document.getElementById("queue").textContent = jobsSummary(await api("/api/jobs"));
  } catch {}
  setTimeout(pollJobs, 2000);
}
async function loadGameTypes() {
  let saved;
  try { saved = JSON.parse(store.get("gameTypes") ?? JSON.stringify(store.get("gameType") ? [store.get("gameType")] : [])); } catch { saved = []; }
  try {
    gameTypes.all = await api("/api/game-types");
  } catch (err) {
    console.error("Couldn't load game types", err);
  }
  gameTypes.options = gameTypes.all.map((type, i) => gameTypeOption(type, i));
  allGameTypesOption.after(...gameTypes.options);
  gameTypes.picked = new Set(saved.filter(type => gameTypes.all.includes(type)));  // Leaving out types that no longer exist
  showGameTypes();
}

minMinutesInput.addEventListener("change", () => {
  store.set("minMinutes", String(minMinutes()));
  route();
});
minPlayersInput.addEventListener("change", () => {
  store.set("minPlayers", String(minPlayers()));
  route();
});
loadGameTypes().then(route);
pollJobs();
