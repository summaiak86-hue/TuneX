"use strict";
/* TuneX frontend. All API/user text is inserted with textContent only —
   no innerHTML with data anywhere (XSS-safe by construction). */
const $ = (s) => document.querySelector(s);
const audio = $("#audio");
const registry = new Map();       // track id -> track object
let queue = [], qIndex = -1, shuffle = false, repeat = "off"; // off|all|one
let current = null, listened = 0, lastTick = 0, sleepTimer = null;
let categories = [], searchSource = "all", lastQuery = "", playlistsCache = [];
let lyricsLines = [];             // [{t, text}]
let spotifyStatus = null, spotifyPlayer = null, spotifyDeviceId = "", spotifySdkLoading = null;
let spotifyPlaying = false, spotifyEndedGuard = "";

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}
function toast(msg, ms = 4200) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), ms);
}
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ("Request failed: " + r.status));
  return data;
}
const fmt = (s) => {
  if (!isFinite(s) || s < 0) s = 0;
  s = Math.round(s);
  return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
};
const artUrl = (u) => u && u.startsWith("https://") ? "/api/art?u=" + encodeURIComponent(u) : u;
const SOURCE_LABEL = { spotify: "● Spotify · stream", jamendo: "Jamendo · full", audius: "Audius · full",
  itunes: "iTunes · 30s preview", local: "Local file", radio: "Live radio", podcast: "Podcast" };

function register(tracks) { (tracks || []).forEach((t) => registry.set(t.id, t)); return tracks || []; }

function trackRow(t, opts = {}) {
  register([t]);
  const row = el("div", "track" + (current && current.id === t.id ? " playing" : ""));
  row.dataset.trackId = t.id;
  const art = el("div", "art", (t.title || "?").trim().charAt(0).toUpperCase());
  if (t.artwork) { const img = el("img"); img.alt = ""; img.loading = "lazy";
    img.onerror = () => img.remove(); img.src = artUrl(t.artwork); art.append(img); }
  row.append(art);
  const mid = el("div");
  mid.append(el("div", "t", t.title), el("div", "a",
    t.artist + (t.album ? " · " + t.album : "") + (t.duration ? " · " + fmt(t.duration) : "")));
  const badges = el("div", "badges");
  badges.append(el("span", "badge " + (t.source === "spotify" ? "spotify" : t.preview ? "preview" : "full"), SOURCE_LABEL[t.source] || t.source));
  if (t.downloadable) badges.append(el("span", "badge dl", "Download allowed"));
  if (t.downloaded) badges.append(el("span", "badge dl", "Downloaded ✓"));
  if (t.licence) badges.append(el("span", "badge", t.licence.slice(0, 60)));
  mid.append(badges);
  row.append(mid);
  const actions = el("div", "actions");
  const btn = (label, action, title, disabled, reason) => {
    const b = el("button", action === "play" ? "play-btn" : "", label);
    b.dataset.action = action; b.dataset.trackId = t.id;
    if (opts.context) b.dataset.context = opts.context;
    if (opts.playlistId) b.dataset.playlistId = opts.playlistId;
    b.title = disabled ? (reason || "Unavailable") : (title || label);
    if (disabled) b.disabled = true;
    actions.append(b); return b;
  };
  btn(current && current.id === t.id && !audio.paused ? "❚❚ Pause" : "▶ Play", "play", "Play this track");
  btn(t.liked ? "♥ Liked" : "♡ Like", "like", "Like / unlike");
  btn("+ Queue", "queue", "Add to end of queue");
  btn("Play next", "next", "Play after current track");
  if (t.downloaded) btn("Offline ✓", "play", "Downloaded — plays offline");
  else if (t.downloadable) btn("⬇ Download", "download", "Licensed download with licence note");
  // No download button at all where download is not licensed (incl. Spotify).
  btn("＋ Playlist", "add-playlist", "Add to a playlist");
  if (opts.context === "playlist") {
    btn("↑", "move-up", "Move up in playlist");
    btn("↓", "move-down", "Move down in playlist");
    btn("Remove", "remove-playlist", "Remove from this playlist");
  }
  if (opts.context === "queue") btn("Remove", "remove-queue", "Remove from queue");
  if (opts.context === "local") btn("Delete file", "delete-local", "Delete this local file from TuneX");
  row.append(actions);
  return row;
}
function renderTracks(container, tracks, opts = {}) {
  container.textContent = "";
  if (!tracks.length) { container.append(el("p", "muted", opts.empty || "Nothing here yet.")); return; }
  tracks.forEach((t) => container.append(trackRow(t, opts)));
}
function errorBoxes(container, errors) {
  container.textContent = "";
  Object.entries(errors || {}).forEach(([src, msg]) => {
    const b = el("div", "error-box", src + " unavailable: " + msg + " — other sources still work.");
    const retry = el("button", "", "Retry");
    retry.onclick = () => { if (lastQuery) runSearch(lastQuery); else loadHome(); };
    b.append(" ", retry); container.append(b);
  });
}

/* ------------------------------------------------------------- navigation */
function showPage(name) {
  document.querySelectorAll(".page").forEach((p) => p.classList.toggle("active", p.id === "page-" + name));
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.page === name));
  if (name === "library") loadLibrary();
  if (name === "playlists") loadPlaylists();
  if (name === "downloads") loadDownloads();
  if (name === "radio" && !$("#radio-body").children.length) loadRadio({ country: "PK" });
  if (name === "podcasts" && !$("#podcasts-body").children.length) loadPodcasts("urdu podcast");
  if (name === "stats") loadStats();
  if (name === "settings") loadSettings();
  window.scrollTo({ top: 0 });
}
document.querySelectorAll("#nav button").forEach((b) => b.onclick = () => showPage(b.dataset.page));

/* ------------------------------------------------------------------- home */
async function loadHome() {
  const h = new Date().getHours();
  $("#greeting").textContent = h < 12 ? "Good morning — subah bakhair" :
    h < 18 ? "Good afternoon" : "Good evening — shaam bakhair";
  try {
    const d = await api("/api/home");
    categories = d.categories;
    errorBoxes($("#home-errors"), d.errors);
    spotifyStatus = d.spotify || spotifyStatus;
    $("#source-status").textContent =
      (spotifyStatus && spotifyStatus.configured ? "Spotify search ✓ · " : "Spotify: setup in Settings · ") +
      (d.jamendo_configured ? "Jamendo ✓ · Audius/iTunes/radio ✓"
                            : "Jamendo key not set · Audius/iTunes/radio ✓");
    const cw = $("#continue-wrap"); cw.textContent = "";
    if (d.continue.length) {
      cw.append(el("h2", "", "Continue listening"));
      const list = el("div", "track-list"); renderTracks(list, d.continue); cw.append(list);
    }
    renderTracks($("#trending"), d.trending, { empty: "Trending unavailable right now — search still works." });
    buildCategoryChips();
    buildLanguageRails();
  } catch (e) { toast("Home failed: " + e.message); }
}
$("#refresh-home").onclick = () => { toast("Refreshing rails…"); loadHome(); };

function buildLanguageRails() {
  const wrap = $("#language-rails"); wrap.textContent = "";
  categories.forEach((cat) => {
    const block = el("div", "cat-block");
    const head = el("div", "rail-head");
    const h = el("h2", "", cat.label + "  "); h.append(el("span", "muted", cat.native));
    head.append(h);
    const playAll = el("button", "ghost", "▶ Play rail");
    playAll.disabled = true; playAll.title = "Loads with the rail";
    head.append(playAll); block.append(head);
    const chips = el("div", "chip-row");
    const list = el("div", "track-list"); list.append(el("p", "muted", "Loading " + cat.label + "…"));
    cat.terms.forEach((term, i) => {
      const c = el("button", "chip" + (i === 0 ? " active" : ""), term);
      c.onclick = () => {
        chips.querySelectorAll(".chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active"); loadRail(cat, term, list, playAll);
      };
      chips.append(c);
    });
    block.append(chips, list); wrap.append(block);
    loadRail(cat, cat.terms[0], list, playAll);
  });
}
async function loadRail(cat, term, list, playAll) {
  list.textContent = ""; list.append(el("p", "muted", "Loading “" + term + "”…"));
  try {
    const d = await api("/api/category?cat=" + encodeURIComponent(cat.id) +
                        "&term=" + encodeURIComponent(term));
    const errs = Object.entries(d.errors || {});
    renderTracks(list, d.tracks.slice(0, 6),
      { empty: "No results for “" + term + "” right now." +
               (errs.length ? " (" + errs.map(([s, m]) => s + ": " + m).join("; ") + ")" : "") });
    playAll.disabled = !d.tracks.length;
    playAll.title = d.tracks.length ? "Play this rail as a queue" : "Nothing to play in this rail yet";
    playAll.onclick = () => playQueue(d.tracks, 0);
  } catch (e) {
    list.textContent = ""; list.append(el("p", "muted", "Rail failed: " + e.message));
  }
}

/* ----------------------------------------------------------------- search */
function buildCategoryChips() {
  const wrap = $("#category-chips"); wrap.textContent = "";
  categories.forEach((cat) => {
    const block = el("div", "cat-block");
    const h = el("h3", "", cat.label + "  "); h.append(el("span", "", cat.native));
    block.append(h);
    const chips = el("div", "chip-row");
    cat.terms.forEach((term) => {
      const c = el("button", "chip", term);
      c.onclick = () => { $("#global-q").value = term; runSearch(term); };
      chips.append(c);
    });
    block.append(chips); wrap.append(block);
  });
  const rc = $("#radio-chips"); rc.textContent = "";
  const pk = el("button", "chip active", "Pakistan stations");
  pk.onclick = () => { markChip(rc, pk); loadRadio({ country: "PK" }); };
  rc.append(pk);
  ["urdu", "punjabi", "pashto", "sindhi", "english", "arabic", "turkish", "hindi"].forEach((lang) => {
    const c = el("button", "chip", lang[0].toUpperCase() + lang.slice(1));
    c.onclick = () => { markChip(rc, c); loadRadio({ language: lang }); };
    rc.append(c);
  });
  const pc = $("#podcast-chips"); pc.textContent = "";
  ["urdu podcast", "punjabi podcast", "pashto podcast", "turkish podcast",
   "arabic podcast", "history podcast", "comedy podcast"].forEach((term) => {
    const c = el("button", "chip", term);
    c.onclick = () => { $("#podcast-q").value = term; loadPodcasts(term); };
    pc.append(c);
  });
}
function markChip(wrap, chip) {
  wrap.querySelectorAll(".chip").forEach((x) => x.classList.remove("active"));
  chip.classList.add("active");
}
document.querySelectorAll("#source-chips .chip").forEach((c) => c.onclick = () => {
  markChip($("#source-chips"), c); searchSource = c.dataset.source;
  if (lastQuery) runSearch(lastQuery);
});
$("#dl-only").onchange = () => { if (lastQuery) runSearch(lastQuery); };
$("#global-search").onsubmit = (e) => {
  e.preventDefault();
  const qv = $("#global-q").value.trim();
  if (qv) runSearch(qv); else toast("Type a song, artist or language term first.");
};
async function runSearch(qv) {
  lastQuery = qv; showPage("search");
  const box = $("#search-results");
  box.textContent = ""; box.append(el("p", "muted", "Searching Jamendo, Audius and iTunes for “" + qv + "”…"));
  const recent = JSON.parse(localStorage.getItem("tunex-recent") || "[]")
    .filter((x) => x !== qv); recent.unshift(qv);
  localStorage.setItem("tunex-recent", JSON.stringify(recent.slice(0, 8)));
  renderRecent();
  try {
    const src = searchSource === "all" ? "spotify,jamendo,audius,itunes" : searchSource;
    const d = await api("/api/search?q=" + encodeURIComponent(qv) + "&source=" + src +
                        ($("#dl-only").checked ? "&downloadable=1" : ""));
    errorBoxes($("#search-errors"), d.errors);
    renderTracks(box, d.tracks, { empty: "No results for “" + qv + "”. Try a language chip above, " +
      "a Roman Urdu spelling, or turn off “Downloadable only”." });
    if (d.tracks.length) {
      const playAll = el("button", "primary", "▶ Play all results (" + d.tracks.length + ")");
      playAll.onclick = () => playQueue(d.tracks, 0);
      box.prepend(playAll);
    }
  } catch (e) {
    box.textContent = ""; box.append(el("p", "muted", "Search failed: " + e.message));
  }
}
function renderRecent() {
  const wrap = $("#recent-searches"); wrap.textContent = "";
  const recent = JSON.parse(localStorage.getItem("tunex-recent") || "[]");
  if (!recent.length) return;
  wrap.append(el("span", "muted", "Recent: "));
  recent.forEach((r) => {
    const c = el("button", "chip", r);
    c.onclick = () => { $("#global-q").value = r; runSearch(r); };
    wrap.append(c, " ");
  });
}

/* ------------------------------------------------------------ player core */
function saveQueue() {
  localStorage.setItem("tunex-queue", JSON.stringify({ queue, qIndex, shuffle, repeat }));
}
async function refreshSpotifyStatus() {
  try { spotifyStatus = await api("/api/spotify/status"); } catch (e) { /* offline */ }
  return spotifyStatus;
}
function hideSpotifyEmbed() {
  $("#spotify-panel").hidden = true;
  $("#spotify-embed").removeAttribute("src");
}
function showSpotifyEmbed(t, note) {
  $("#spotify-panel-title").textContent = "Spotify · " + t.title;
  $("#spotify-panel-note").textContent = note || "Press play in Spotify player · streaming only, no download";
  $("#spotify-embed").src = t.embed_url;
  $("#spotify-panel").hidden = false;
}
async function ensureSpotifySdk() {
  await refreshSpotifyStatus();
  if (!spotifyStatus || !spotifyStatus.authorized || !spotifyStatus.premium) return false;
  if (spotifyPlayer && spotifyDeviceId) return true;
  if (!spotifySdkLoading) {
    spotifySdkLoading = new Promise((resolve) => {
      const done = (ok) => resolve(ok);
      window.onSpotifyWebPlaybackSDKReady = () => {
        spotifyPlayer = new Spotify.Player({
          name: "TuneX",
          getOAuthToken: async (cb) => {
            try { const d = await api("/api/spotify/token"); cb(d.access_token); }
            catch (e) { toast("Spotify Premium login expired — reconnect in Settings."); cb(""); }
          },
          volume: Math.min(1, Math.max(0, audio.volume || 0.85)),
        });
        spotifyPlayer.addListener("ready", ({ device_id }) => { spotifyDeviceId = device_id; done(true); });
        spotifyPlayer.addListener("not_ready", () => { spotifyDeviceId = ""; });
        spotifyPlayer.addListener("initialization_error", ({ message }) => { toast("Spotify player: " + message); done(false); });
        spotifyPlayer.addListener("authentication_error", ({ message }) => { toast("Spotify login: " + message); done(false); });
        spotifyPlayer.addListener("account_error", () => { toast("Spotify Web Playback needs Premium — Embed fallback opened."); done(false); });
        spotifyPlayer.addListener("player_state_changed", (state) => {
          if (!state) return;
          spotifyPlaying = !state.paused;
          $("#btn-play").textContent = state.paused ? "▶" : "❚❚";
          $("#time-cur").textContent = fmt(state.position / 1000);
          $("#time-dur").textContent = fmt(state.duration / 1000);
          const uri = state.track_window && state.track_window.current_track && state.track_window.current_track.uri;
          if (state.paused && state.position === 0 && uri && spotifyEndedGuard !== uri + ":" + qIndex) {
            spotifyEndedGuard = uri + ":" + qIndex;
            if (current && current.source === "spotify") playNext(true);
          }
        });
        spotifyPlayer.connect().then((ok) => { if (!ok) done(false); });
        setTimeout(() => done(!!spotifyDeviceId), 8000);
      };
      const script = document.createElement("script");
      script.src = "https://sdk.scdn.co/spotify-player.js";
      script.onerror = () => done(false);
      document.body.append(script);
    });
  }
  return spotifySdkLoading;
}
async function startSpotify(t) {
  audio.pause(); audio.removeAttribute("src"); audio.load();
  $("#btn-play").textContent = "▶";
  $("#seek").disabled = true;
  $("#seek").title = "Seek inside Spotify player";
  $("#speed").disabled = true;
  if (await ensureSpotifySdk()) {
    try {
      await api("/api/spotify/play", { method: "POST",
        body: JSON.stringify({ uri: t.spotify_uri, device_id: spotifyDeviceId }) });
      hideSpotifyEmbed();
      spotifyPlaying = true;
      $("#btn-play").textContent = "❚❚";
      toast("Playing on Spotify Premium inside TuneX — streaming only.");
      return;
    } catch (e) {
      toast("Spotify Premium playback failed (" + e.message + ") — Embed opened.");
    }
  }
  showSpotifyEmbed(t);
  toast("Spotify Embed ready — press play in the Spotify player. No download for Spotify.");
}
function playQueue(tracks, index) {
  register(tracks);
  queue = tracks.slice(); qIndex = index;
  startCurrent(); saveQueue(); renderQueue();
}
function startCurrent() {
  const t = queue[qIndex];
  if (!t) return;
  reportListened();
  current = t; listened = 0; lastTick = 0; spotifyEndedGuard = "";
  if (t.source === "spotify") {
    startSpotify(t);
    api("/api/history", { method: "POST", body: JSON.stringify({ track: t, seconds: 1 }) }).catch(() => {});
  } else {
    hideSpotifyEmbed();
    if (spotifyPlayer && spotifyPlaying) spotifyPlayer.pause().catch(() => {});
    spotifyPlaying = false;
    $("#speed").disabled = false;
    audio.src = t.stream_url;
    audio.playbackRate = parseFloat($("#speed").value);
    audio.play().catch((e) => toast("Could not play: " + e.message +
      (t.source === "radio" ? " (station stream may be down — try another)" : "")));
  }
  $("#now-title").textContent = t.title;
  $("#now-artist").textContent = t.artist + (t.album ? " · " + t.album : "");
  $("#now-badge").textContent = (SOURCE_LABEL[t.source] || t.source) +
    (t.licence ? " · " + t.licence.slice(0, 70) : "");
  const art = $("#now-art");
  art.onerror = () => art.removeAttribute("src");
  if (t.artwork) art.src = artUrl(t.artwork); else art.removeAttribute("src");
  $("#btn-like").textContent = t.liked ? "♥ Liked" : "♡ Like";
  $("#btn-like").setAttribute("aria-pressed", t.liked ? "true" : "false");
  $("#seek").disabled = t.source === "radio" || t.source === "spotify";
  $("#seek").title = t.source === "radio" ? "Live radio cannot be seeked"
    : t.source === "spotify" ? "Seek inside Spotify player" : "Seek";
  document.title = "▶ " + t.title + " — TuneX";
  loadLyrics(t);
  refreshPlayingRows(); renderQueue();
}
function refreshPlayingRows() {
  document.querySelectorAll(".track").forEach((r) =>
    r.classList.toggle("playing", !!current && r.dataset.trackId === current.id));
}
function nextIndex(auto) {
  if (!queue.length) return -1;
  if (auto && repeat === "one") return qIndex;
  if (shuffle && queue.length > 1) {
    let n; do { n = Math.floor(Math.random() * queue.length); } while (n === qIndex);
    return n;
  }
  if (qIndex + 1 < queue.length) return qIndex + 1;
  return repeat === "all" || !auto ? 0 : -1;
}
function playNext(auto = false) {
  const n = nextIndex(auto);
  if (n < 0) { toast("End of queue. Turn on Repeat: all to loop."); return; }
  qIndex = n; startCurrent(); saveQueue();
}
function playPrev() {
  if (current && current.source !== "spotify" && audio.currentTime > 4) { audio.currentTime = 0; return; }
  qIndex = qIndex > 0 ? qIndex - 1 : queue.length - 1;
  if (qIndex >= 0) { startCurrent(); saveQueue(); }
}
$("#btn-play").onclick = () => {
  if (!current) {
    if (queue.length) { qIndex = Math.max(qIndex, 0); startCurrent(); }
    else toast("Nothing queued yet — press Play on any song, or a rail's Play button.");
    return;
  }
  if (current.source === "spotify") {
    if (spotifyPlayer && spotifyDeviceId) {
      spotifyPlayer.togglePlay().catch((e) => toast("Spotify: " + e.message));
    } else {
      showSpotifyEmbed(current);
      toast("Press play in the Spotify Embed player.");
    }
    return;
  }
  if (audio.paused) audio.play().catch((e) => toast("Could not play: " + e.message));
  else audio.pause();
};
$("#btn-next").onclick = () => playNext(false);
$("#btn-prev").onclick = playPrev;
$("#btn-shuffle").onclick = (e) => {
  shuffle = !shuffle;
  e.currentTarget.setAttribute("aria-pressed", shuffle ? "true" : "false");
  toast("Shuffle " + (shuffle ? "on" : "off")); saveQueue();
};
$("#btn-repeat").onclick = (e) => {
  repeat = repeat === "off" ? "all" : repeat === "all" ? "one" : "off";
  e.currentTarget.textContent = "Repeat: " + repeat; saveQueue();
};
audio.addEventListener("play", () => { $("#btn-play").textContent = "❚❚"; });
audio.addEventListener("pause", () => { $("#btn-play").textContent = "▶"; reportListened(); });
audio.addEventListener("ended", () => { reportListened(); playNext(true); });
audio.addEventListener("error", () => {
  if (current) toast("Stream error for “" + current.title + "” — source may be down. Press Next.");
});
audio.addEventListener("timeupdate", () => {
  const d = audio.duration;
  $("#time-cur").textContent = fmt(audio.currentTime);
  $("#time-dur").textContent = current && current.source === "radio" ? "LIVE" : fmt(d);
  if (isFinite(d) && d > 0 && document.activeElement !== $("#seek"))
    $("#seek").value = Math.round(audio.currentTime / d * 1000);
  if (!audio.paused) {
    const now = audio.currentTime;
    if (lastTick && now > lastTick && now - lastTick < 5) listened += now - lastTick;
    lastTick = now;
    if (listened >= 20) reportListened();
  }
  highlightLyric(audio.currentTime);
});
$("#seek").addEventListener("input", (e) => {
  if (isFinite(audio.duration) && audio.duration > 0)
    audio.currentTime = e.target.value / 1000 * audio.duration;
});
$("#volume").addEventListener("input", (e) => {
  audio.volume = e.target.value / 100; audio.muted = false;
  if (spotifyPlayer) spotifyPlayer.setVolume(e.target.value / 100).catch(() => {});
  localStorage.setItem("tunex-volume", e.target.value);
});
$("#btn-mute").onclick = (e) => {
  audio.muted = !audio.muted;
  if (spotifyPlayer) spotifyPlayer.setVolume(audio.muted ? 0 : $("#volume").value / 100).catch(() => {});
  e.currentTarget.textContent = audio.muted ? "Unmute" : "Mute";
};
$("#speed").onchange = (e) => {
  audio.playbackRate = parseFloat(e.target.value);
  localStorage.setItem("tunex-speed", e.target.value);
};
function reportListened() {
  if (!current || listened < 3) { listened = 0; return; }
  const secs = Math.round(listened); listened = 0;
  api("/api/history", { method: "POST", body: JSON.stringify({ track: current, seconds: secs }) })
    .catch(() => {});
}
$("#btn-like").onclick = () => { if (current) toggleLike(current); else toast("Play a song first."); };

/* ------------------------------------------------------------- queue panel */
function openPanel(which) {
  $("#app").classList.add("panel-open");
  document.querySelectorAll("[data-panel]").forEach((b) =>
    b.classList.toggle("active", b.dataset.panel === which));
  $("#panel-queue").hidden = which !== "queue";
  $("#panel-lyrics").hidden = which !== "lyrics";
  if (which === "queue") renderQueue();
}
document.querySelectorAll("[data-panel]").forEach((b) => b.onclick = () => openPanel(b.dataset.panel));
$("#panel-close").onclick = () => $("#app").classList.remove("panel-open");
$("#btn-queue").onclick = () => openPanel("queue");
$("#btn-lyrics").onclick = () => openPanel("lyrics");
function renderQueue() {
  const box = $("#queue-list");
  if (!box) return;
  box.textContent = "";
  if (!queue.length) {
    box.append(el("p", "muted", "Queue is empty. Use “+ Queue” on any song, or Play a rail."));
    return;
  }
  queue.forEach((t, i) => {
    const row = trackRow(t, { context: "queue" });
    if (i === qIndex) row.classList.add("playing");
    const label = el("span", "badge full", i === qIndex ? "Now playing" : "#" + (i + 1));
    row.querySelector(".badges").prepend(label);
    row.querySelector('[data-action="play"]').onclick = () => { qIndex = i; startCurrent(); saveQueue(); };
    row.querySelector('[data-action="remove-queue"]').onclick = () => {
      queue.splice(i, 1);
      if (i < qIndex) qIndex--;
      saveQueue(); renderQueue(); toast("Removed from queue.");
    };
    box.append(row);
  });
}
$("#queue-clear").onclick = () => {
  queue = []; qIndex = -1; saveQueue(); renderQueue(); toast("Queue cleared (current song keeps playing).");
};
$("#queue-save").onclick = async () => {
  if (!queue.length) { toast("Queue is empty — nothing to save."); return; }
  const name = prompt("Playlist name for this queue:", "My Mix " + new Date().toLocaleDateString());
  if (!name) return;
  try {
    const d = await api("/api/playlists", { method: "POST", body: JSON.stringify({ name }) });
    for (const t of queue)
      await api("/api/playlists/" + d.playlist.id + "/tracks",
                { method: "POST", body: JSON.stringify({ track: t }) }).catch(() => {});
    toast("Saved queue as playlist “" + name + "”.");
  } catch (e) { toast(e.message); }
};

/* ------------------------------------------------------------------ lyrics */
async function loadLyrics(t) {
  lyricsLines = [];
  $("#lyrics-for").textContent = "Lyrics for “" + t.title + "” — " + t.artist + " (LRCLIB)";
  const body = $("#lyrics-body"); body.textContent = "";
  if (["radio", "local", "podcast"].includes(t.source)) {
    body.append(el("p", "muted", "No lyrics lookup for " + (SOURCE_LABEL[t.source] || t.source) + "."));
    return;
  }
  body.append(el("p", "muted", "Fetching lyrics…"));
  try {
    const d = await api("/api/lyrics?title=" + encodeURIComponent(t.title) +
      "&artist=" + encodeURIComponent(t.artist) + "&album=" + encodeURIComponent(t.album || "") +
      "&duration=" + (t.duration || 0));
    if (current !== t) return; // user already skipped
    body.textContent = "";
    if (d.instrumental) { body.append(el("p", "muted", "Instrumental track — no lyrics.")); return; }
    if (d.synced) {
      d.synced.split("\n").forEach((line) => {
        const m = line.match(/\[(\d+):(\d+(?:\.\d+)?)\]\s?(.*)/);
        if (m) lyricsLines.push({ t: (+m[1]) * 60 + (+m[2]), text: m[3] || "♪" });
      });
      lyricsLines.forEach((l, i) => {
        const div = el("div", "line", l.text);
        div.dataset.i = i;
        div.title = "Tap to seek to " + fmt(l.t);
        div.onclick = () => { audio.currentTime = l.t; audio.play().catch(() => {}); };
        body.append(div);
      });
      if (!lyricsLines.length) body.append(el("p", "muted", "Synced lyrics were empty."));
    } else if (d.plain) {
      body.append(el("pre", "", d.plain));
    } else {
      body.append(el("p", "muted", "No lyrics found on LRCLIB for this exact track. " +
        "TuneX never shows another song's words."));
    }
  } catch (e) {
    body.textContent = ""; body.append(el("p", "muted", "Lyrics failed: " + e.message));
  }
}
function highlightLyric(now) {
  if (!lyricsLines.length) return;
  let idx = -1;
  for (let i = 0; i < lyricsLines.length; i++) if (lyricsLines[i].t <= now) idx = i;
  document.querySelectorAll("#lyrics-body .line").forEach((n, i) =>
    n.classList.toggle("current", i === idx));
}

/* ----------------------------------------------------------- track actions */
async function toggleLike(t) {
  try {
    const d = await api("/api/liked/toggle", { method: "POST", body: JSON.stringify({ track: t }) });
    t.liked = d.liked;
    toast(d.liked ? "Liked ♥ " + t.title : "Removed from Liked.");
    if (current && current.id === t.id) {
      $("#btn-like").textContent = d.liked ? "♥ Liked" : "♡ Like";
      $("#btn-like").setAttribute("aria-pressed", d.liked ? "true" : "false");
    }
    document.querySelectorAll('[data-action="like"][data-track-id="' + CSS.escape(t.id) + '"]')
      .forEach((b) => b.textContent = d.liked ? "♥ Liked" : "♡ Like");
  } catch (e) { toast(e.message); }
}
async function downloadTrack(t, btn) {
  btn.disabled = true; btn.textContent = "Downloading…";
  try {
    const d = await api("/api/downloads", { method: "POST",
      body: JSON.stringify({ source: t.source, source_id: t.source_id }) });
    t.downloaded = true;
    toast(d.already ? "Already downloaded: " + t.title
      : "Downloaded ✓ " + t.title + " (" + (d.download.size / 1048576).toFixed(1) +
        " MB, licence note saved). Find it in Downloads.");
    btn.textContent = "Offline ✓"; btn.disabled = false;
  } catch (e) {
    toast("Download blocked/failed: " + e.message, 7000);
    btn.disabled = false; btn.textContent = "⬇ Download";
  }
}
function closeMenus() { document.querySelectorAll(".menu").forEach((m) => m.remove()); }
document.addEventListener("click", (e) => { if (!e.target.closest(".menu")) closeMenus(); });
async function addToPlaylistMenu(t, anchor) {
  closeMenus();
  const menu = el("div", "menu");
  menu.append(el("strong", "", "Add to playlist"));
  try {
    const d = await api("/api/playlists");
    playlistsCache = d.playlists;
    if (!d.playlists.length) menu.append(el("span", "muted", "No playlists yet — create one below."));
    d.playlists.forEach((p) => {
      const b = el("button", "", p.name + " (" + p.count + ")");
      b.onclick = async () => {
        closeMenus();
        try {
          await api("/api/playlists/" + p.id + "/tracks",
                    { method: "POST", body: JSON.stringify({ track: t }) });
          toast("Added to “" + p.name + "”.");
        } catch (e) { toast(e.message); }
      };
      menu.append(b);
    });
    const create = el("button", "", "＋ New playlist with this song");
    create.onclick = async () => {
      closeMenus();
      const name = prompt("New playlist name:", "My Mix");
      if (!name) return;
      try {
        const d2 = await api("/api/playlists", { method: "POST", body: JSON.stringify({ name }) });
        await api("/api/playlists/" + d2.playlist.id + "/tracks",
                  { method: "POST", body: JSON.stringify({ track: t }) });
        toast("Created “" + name + "” with this song.");
      } catch (e) { toast(e.message); }
    };
    menu.append(create);
  } catch (e) { menu.append(el("span", "muted", e.message)); }
  const r = anchor.getBoundingClientRect();
  menu.style.left = Math.min(r.left, innerWidth - 230) + "px";
  menu.style.top = (r.bottom + scrollY + 6) + "px";
  document.body.append(menu);
}
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-action]");
  if (!btn || btn.disabled) return;
  const t = registry.get(btn.dataset.trackId);
  if (!t) return;
  const action = btn.dataset.action;
  if (action === "play") {
    if (current && current.id === t.id) { $("#btn-play").click(); return; }
    if (btn.dataset.context === "queue") return; // queue rows handle their own play
    const list = btn.closest(".track-list");
    const ids = list ? [...list.querySelectorAll(".track")].map((r) => r.dataset.trackId) : [t.id];
    const tracks = ids.map((id) => registry.get(id)).filter(Boolean);
    playQueue(tracks.length ? tracks : [t], Math.max(tracks.indexOf(t), 0));
  } else if (action === "like") toggleLike(t);
  else if (action === "queue") { queue.push(t); saveQueue(); renderQueue(); toast("Queued: " + t.title); }
  else if (action === "next") {
    queue.splice(qIndex + 1, 0, t); saveQueue(); renderQueue(); toast("Plays next: " + t.title);
  } else if (action === "download") downloadTrack(t, btn);
  else if (action === "add-playlist") addToPlaylistMenu(t, btn);
  else if (action === "remove-playlist" || action === "move-up" || action === "move-down") {
    const pid = btn.dataset.playlistId;
    try {
      if (action === "remove-playlist") {
        await api("/api/playlists/" + pid + "/tracks?track_id=" + encodeURIComponent(t.id),
                  { method: "DELETE" });
        toast("Removed from playlist.");
      } else {
        const p = playlistsCache.find((x) => x.id == pid);
        const order = p.tracks.map((x) => x.id);
        const i = order.indexOf(t.id), j = action === "move-up" ? i - 1 : i + 1;
        if (j < 0 || j >= order.length) { toast("Already at the " + (j < 0 ? "top" : "bottom") + "."); return; }
        [order[i], order[j]] = [order[j], order[i]];
        await api("/api/playlists/" + pid + "/reorder",
                  { method: "POST", body: JSON.stringify({ order }) });
      }
      loadPlaylists();
    } catch (err) { toast(err.message); }
  } else if (action === "delete-local") {
    if (!confirm("Delete local file “" + t.title + "” from TuneX?")) return;
    try {
      await api("/api/local/" + t.source_id, { method: "DELETE" });
      toast("Local file deleted."); loadLibrary();
    } catch (err) { toast(err.message); }
  }
});

/* ----------------------------------------------------------------- library */
let libraryTab = "liked";
document.querySelectorAll("#library-tabs .chip").forEach((c) => c.onclick = () => {
  markChip($("#library-tabs"), c); libraryTab = c.dataset.tab; loadLibrary();
});
async function loadLibrary() {
  const body = $("#library-body"), actions = $("#library-actions");
  body.textContent = ""; actions.textContent = "";
  body.append(el("p", "muted", "Loading library…"));
  try {
    const d = await api("/api/library");
    body.textContent = "";
    if (libraryTab === "liked")
      renderTracks(body, d.liked, { empty: "No liked songs yet — tap ♡ Like on any track." });
    else if (libraryTab === "history") {
      const clear = el("button", "", "Clear history");
      clear.onclick = async () => {
        if (!confirm("Clear all listening history?")) return;
        await api("/api/history", { method: "DELETE" }); toast("History cleared."); loadLibrary();
      };
      actions.append(clear);
      renderTracks(body, d.history, { empty: "Nothing played yet. Home rails are waiting." });
    } else {
      const label = el("label", "chip", "＋ Add audio files (MP3/M4A/OGG/WAV/FLAC, max 60 MB each)");
      const input = el("input"); input.type = "file"; input.accept = "audio/*"; input.multiple = true;
      input.hidden = true; label.append(input); actions.append(label);
      const note = el("p", "muted", "Or drag & drop audio files anywhere on this page.");
      actions.append(note);
      input.onchange = () => uploadFiles([...input.files]);
      const tracks = d.local.map((lf) => lf.track).filter(Boolean);
      renderTracks(body, tracks, { context: "local",
        empty: "No local files yet — add your own MP3s and they play offline, forever." });
    }
  } catch (e) { body.textContent = ""; body.append(el("p", "muted", "Library failed: " + e.message)); }
}
async function uploadFiles(files) {
  for (const f of files) {
    try {
      const r = await fetch("/api/local/upload", { method: "POST",
        headers: { "X-Filename": encodeURIComponent(f.name) }, body: f });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || r.status);
      toast("Added local file: " + d.track.title);
    } catch (e) { toast("Upload failed for " + f.name + ": " + e.message, 7000); }
  }
  if (libraryTab === "local") loadLibrary();
}
document.addEventListener("dragover", (e) => e.preventDefault());
document.addEventListener("drop", (e) => {
  e.preventDefault();
  const files = [...e.dataTransfer.files].filter((f) => f.type.startsWith("audio") ||
    /\.(mp3|m4a|ogg|wav|flac)$/i.test(f.name));
  if (files.length) { showPage("library"); libraryTab = "local";
    markChip($("#library-tabs"), document.querySelector('[data-tab="local"]')); uploadFiles(files); }
  else toast("Drop audio files only (MP3/M4A/OGG/WAV/FLAC).");
});

/* --------------------------------------------------------------- playlists */
$("#new-playlist").onsubmit = async (e) => {
  e.preventDefault();
  const name = $("#new-playlist-name").value.trim();
  if (!name) { toast("Give the playlist a name first."); return; }
  try {
    await api("/api/playlists", { method: "POST", body: JSON.stringify({ name }) });
    $("#new-playlist-name").value = "";
    toast("Playlist “" + name + "” created."); loadPlaylists();
  } catch (err) { toast(err.message); }
};
async function loadPlaylists() {
  const body = $("#playlists-body");
  body.textContent = ""; body.append(el("p", "muted", "Loading playlists…"));
  try {
    const d = await api("/api/playlists");
    playlistsCache = d.playlists;
    body.textContent = "";
    if (!d.playlists.length)
      body.append(el("p", "muted", "No playlists yet. Create one above, or use “＋ Playlist” on any song."));
    d.playlists.forEach((p) => {
      const head = el("div", "playlist-head");
      head.append(el("h2", "", p.name),
        el("span", "muted", p.count + " tracks · " + fmt(p.duration)));
      const mk = (label, fn, title) => {
        const b = el("button", "", label); b.title = title || label; b.onclick = fn; head.append(b); return b;
      };
      const play = mk("▶ Play", () => playQueue(p.tracks, 0));
      const shuf = mk("Shuffle play", () => {
        shuffle = true; $("#btn-shuffle").setAttribute("aria-pressed", "true");
        playQueue(p.tracks, Math.floor(Math.random() * p.tracks.length));
      });
      play.disabled = shuf.disabled = !p.count;
      if (!p.count) play.title = shuf.title = "Playlist is empty — add songs first";
      mk("Rename", async () => {
        const name = prompt("Rename playlist:", p.name);
        if (!name) return;
        try { await api("/api/playlists/" + p.id, { method: "PUT", body: JSON.stringify({ name }) });
          loadPlaylists(); } catch (e) { toast(e.message); }
      });
      mk("Duplicate", async () => {
        try { await api("/api/playlists/" + p.id + "/duplicate", { method: "POST", body: "{}" });
          toast("Duplicated as “" + p.name + " copy”."); loadPlaylists(); }
        catch (e) { toast(e.message); }
      });
      mk("Export M3U", () => {
        const m3u = "#EXTM3U\n" + p.tracks.map((t) =>
          "#EXTINF:" + (t.duration || -1) + "," + t.artist + " - " + t.title + "\n" + t.stream_url).join("\n");
        downloadBlob(m3u, p.name + ".m3u", "audio/x-mpegurl");
        toast("Exported " + p.name + ".m3u");
      });
      mk("Delete", async () => {
        if (!confirm("Delete playlist “" + p.name + "”? Songs stay in your library.")) return;
        await api("/api/playlists/" + p.id, { method: "DELETE" });
        toast("Playlist deleted."); loadPlaylists();
      });
      body.append(head);
      const list = el("div", "track-list");
      renderTracks(list, p.tracks, { context: "playlist", playlistId: p.id,
        empty: "Empty playlist — search a song and use its “＋ Playlist” button." });
      body.append(list);
    });
  } catch (e) { body.textContent = ""; body.append(el("p", "muted", "Playlists failed: " + e.message)); }
}
function downloadBlob(text, name, type) {
  const a = el("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}

/* --------------------------------------------------------------- downloads */
async function loadDownloads() {
  const body = $("#downloads-body");
  body.textContent = ""; body.append(el("p", "muted", "Loading downloads…"));
  try {
    const d = await api("/api/downloads");
    body.textContent = "";
    body.append(el("p", "muted", d.downloads.length + " file(s) · " +
      (d.total_bytes / 1048576).toFixed(1) + " MB on this computer (data/downloads)."));
    if (!d.downloads.length) {
      body.append(el("p", "muted", "Nothing downloaded yet. Search, find a track with the " +
        "“Download allowed” badge, and tap ⬇ Download — it will play here with no internet."));
      return;
    }
    d.downloads.forEach((dl) => {
      const t = dl.track || { id: dl.track_key, title: dl.filename, artist: "", source: "local",
                              duration: 0, artwork: "", licence: "", preview: false, downloadable: false };
      t.stream_url = "/media/download/" + dl.id;
      t.downloaded = true; t.downloadable = false;
      t.download_reason = "Already downloaded";
      const row = trackRow(t);
      const del = el("button", "", "Delete download");
      del.onclick = async () => {
        if (!confirm("Delete downloaded file “" + t.title + "” and its licence note?")) return;
        await api("/api/downloads/" + dl.id, { method: "DELETE" });
        toast("Download deleted."); loadDownloads();
      };
      row.querySelector(".actions").append(del);
      body.append(row);
      const det = el("details");
      det.append(el("summary", "muted", "Licence & attribution — " + dl.filename +
        (dl.exists ? "" : "  (file missing on disk!)")));
      det.append(el("pre", "muted", dl.licence || ""));
      body.append(det);
    });
  } catch (e) { body.textContent = ""; body.append(el("p", "muted", "Downloads failed: " + e.message)); }
}

/* ------------------------------------------------------------------- radio */
$("#radio-search").onsubmit = (e) => {
  e.preventDefault();
  const qv = $("#radio-q").value.trim();
  if (qv) loadRadio({ q: qv }); else toast("Type a station name first.");
};
async function loadRadio(params) {
  const body = $("#radio-body");
  body.textContent = ""; body.append(el("p", "muted", "Loading stations…"));
  try {
    const qs = new URLSearchParams(params).toString();
    const d = await api("/api/radio?" + qs);
    body.textContent = "";
    if (!d.stations.length) {
      body.append(el("p", "muted", "No working stations found for that filter. Try Pakistan or another language."));
      return;
    }
    d.stations.forEach((s) => {
      const card = el("div", "station");
      card.append(el("div", "t", s.name),
        el("div", "muted", [s.language, s.country, s.codec, s.bitrate ? s.bitrate + " kbps" : "",
                             s.tags].filter(Boolean).join(" · ").slice(0, 140)));
      const row = el("div", "btn-row");
      const play = el("button", "primary", "▶ Play live");
      play.onclick = () => playQueue([{
        id: "radio:" + s.stationuuid, source: "radio", source_id: s.stationuuid,
        title: s.name, artist: s.language || s.country || "Live radio", album: "",
        duration: 0, artwork: s.favicon || "", stream_url: s.url, preview: false,
        downloadable: false, download_reason: "Live radio is streaming-only",
        licence: "Public radio stream", genre: s.tags, page_url: s.homepage, liked: false,
      }], 0);
      const fav = el("button", "", s.favourite ? "★ Favourite" : "☆ Favourite");
      fav.onclick = async () => {
        try {
          const r = await api("/api/radio/favourite", { method: "POST",
            body: JSON.stringify({ station: s }) });
          fav.textContent = r.favourite ? "★ Favourite" : "☆ Favourite";
          toast(r.favourite ? "Station favourited." : "Favourite removed.");
        } catch (e) { toast(e.message); }
      };
      const dl = el("button", "", "⬇ Download");
      dl.disabled = true; dl.title = "Live radio cannot be downloaded — it is a stream, not a licensed file";
      row.append(play, fav, dl);
      card.append(row); body.append(card);
    });
  } catch (e) {
    body.textContent = "";
    const b = el("div", "error-box", "Radio failed: " + e.message);
    const retry = el("button", "", "Retry");
    retry.onclick = () => loadRadio(params);
    b.append(" ", retry); body.append(b);
  }
}

/* ---------------------------------------------------------------- podcasts */
$("#podcast-search").onsubmit = (e) => {
  e.preventDefault();
  const qv = $("#podcast-q").value.trim();
  if (qv) loadPodcasts(qv); else toast("Type a podcast topic first.");
};
async function loadPodcasts(term) {
  const body = $("#podcasts-body");
  body.textContent = ""; body.append(el("p", "muted", "Searching podcasts for “" + term + "”…"));
  try {
    const d = await api("/api/podcasts?q=" + encodeURIComponent(term));
    body.textContent = "";
    if (!d.podcasts.length) { body.append(el("p", "muted", "No podcasts found for “" + term + "”.")); return; }
    d.podcasts.forEach((p) => {
      const card = el("div", "podcast");
      const img = el("img"); img.alt = ""; img.loading = "lazy";
      img.onerror = () => img.remove(); if (p.artwork) img.src = artUrl(p.artwork);
      const mid = el("div");
      mid.append(el("div", "t", p.title),
        el("div", "muted", p.artist + " · " + p.genre + " · " + p.episodes + " episodes"));
      const eps = el("div", "track-list");
      const btn = el("button", "primary", "Episodes");
      btn.onclick = async () => {
        btn.disabled = true; btn.textContent = "Loading feed…";
        try {
          const r = await api("/api/podcasts/feed", { method: "POST",
            body: JSON.stringify({ feed_url: p.feed_url }) });
          const tracks = r.episodes.map((ep, i) => ({
            id: "podcast:" + p.id + ":" + i, source: "podcast", source_id: p.id + ":" + i,
            title: ep.title, artist: p.title, album: ep.published, duration: ep.duration,
            artwork: p.artwork, stream_url: ep.url, preview: false, downloadable: false,
            download_reason: "Podcast episodes stream from the publisher's feed here",
            licence: "Publisher RSS feed", genre: p.genre, page_url: "", liked: false,
          }));
          renderTracks(eps, tracks, { empty: "This feed has no playable episodes." });
          btn.textContent = "Episodes (" + tracks.length + ")";
        } catch (e) { toast("Feed failed: " + e.message, 7000); btn.textContent = "Retry episodes"; }
        btn.disabled = false;
      };
      card.append(img, mid, btn);
      body.append(card, eps);
    });
  } catch (e) { body.textContent = ""; body.append(el("p", "muted", "Podcasts failed: " + e.message)); }
}

/* ------------------------------------------------------------------- stats */
async function loadStats() {
  const body = $("#stats-body");
  try {
    const d = await api("/api/stats");
    body.textContent = "";
    const grid = el("div", "stat-grid");
    [["Minutes listened", d.minutes], ["Plays recorded", d.plays],
     ["Liked songs", d.counts.liked], ["Playlists", d.counts.playlists],
     ["Downloads", d.counts.downloads], ["Local files", d.counts.local_files]
    ].forEach(([label, v]) => {
      const s = el("div", "stat"); s.append(el("b", "", String(v)), el("span", "muted", label));
      grid.append(s);
    });
    body.append(grid);
    body.append(el("h2", "", "Last 7 days"));
    const max = Math.max(1, ...d.days.map((x) => x.minutes));
    if (!d.days.length) body.append(el("p", "muted", "No listening recorded yet — play something for 20+ seconds."));
    d.days.forEach((day) => {
      const row = el("div", "bar-row");
      const bar = el("div", "bar"); const fill = el("i");
      fill.style.width = Math.round(day.minutes / max * 100) + "%"; bar.append(fill);
      row.append(el("span", "muted", day.day), bar, el("span", "", day.minutes + " min"));
      body.append(row);
    });
    body.append(el("h2", "", "Top tracks"));
    const list = el("div", "track-list");
    renderTracks(list, d.top_tracks.map((x) => x.track), { empty: "No top tracks yet." });
    body.append(list);
    body.append(el("h2", "", "Top artists"));
    if (!d.top_artists.length) body.append(el("p", "muted", "No artists yet."));
    d.top_artists.forEach((a) => body.append(el("p", "", a.artist + " — " + a.minutes + " min")));
    const exp = el("button", "", "Export stats + library (JSON)");
    exp.onclick = exportLibrary;
    body.append(exp);
  } catch (e) { body.textContent = ""; body.append(el("p", "muted", "Stats failed: " + e.message)); }
}
async function exportLibrary() {
  try {
    const d = await api("/api/export");
    downloadBlob(JSON.stringify(d, null, 2), "tunex-library.json", "application/json");
    toast("Library exported (no API keys inside).");
  } catch (e) { toast(e.message); }
}

/* ---------------------------------------------------------------- settings */
async function loadSettings() {
  try {
    const d = await api("/api/settings");
    $("#jamendo-state").textContent = d.jamendo_configured
      ? "A client_id is saved (" + d.jamendo_hint + "). Jamendo full tracks + licensed downloads are on."
      : "No client_id saved yet — Jamendo is off, everything else works. Paste yours below.";
    spotifyStatus = d.spotify || null;
    $("#spotify-redirect").textContent = spotifyStatus ? spotifyStatus.redirect_uri : "";
    $("#spotify-state").textContent = !spotifyStatus || !spotifyStatus.configured
      ? "Not set up yet — unified search still works from Jamendo/Audius/iTunes; Spotify appears after Client ID + .env secret + owner Premium."
      : spotifyStatus.authorized
        ? "Connected" + (spotifyStatus.display_name ? " as " + spotifyStatus.display_name : "") +
          " · " + (spotifyStatus.premium ? "Premium Web Playback SDK on" : "account is not Premium — Embed playback") +
          " · search on (" + spotifyStatus.client_id_hint + ")."
        : "Search on (" + spotifyStatus.client_id_hint + "). Embed playback ready; connect Premium for SDK playback.";
    $("#set-datasaver").checked = d.data_saver;
    $("#set-private").checked = d.private_session;
    $("#set-theme").value = d.theme;
    document.documentElement.dataset.theme = d.theme;
  } catch (e) { toast(e.message); }
}
$("#jamendo-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("/api/settings", { method: "PUT",
      body: JSON.stringify({ jamendo_client_id: $("#jamendo-id").value.trim() }) });
    $("#jamendo-id").value = "";
    toast("Jamendo key saved locally."); loadSettings(); loadHome();
  } catch (err) { toast(err.message); }
};
$("#spotify-form").onsubmit = async (e) => {
  e.preventDefault();
  const patch = { spotify_client_id: $("#spotify-id").value.trim() };  // secret stays in .env only
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(patch) });
    toast("Spotify Client ID saved. Secret stays in .env — restart after editing it.");
    loadSettings();
  } catch (err) { toast(err.message); }
};
$("#spotify-test").onclick = async () => {
  $("#spotify-result").textContent = "Testing Spotify search…";
  try {
    const d = await api("/api/settings/test-spotify", { method: "POST", body: "{}" });
    $("#spotify-result").textContent = (d.ok ? "✓ " : "✗ ") + d.message;
  } catch (e) { $("#spotify-result").textContent = "✗ " + e.message; }
};
$("#spotify-connect").onclick = async () => {
  await refreshSpotifyStatus();
  if (!spotifyStatus || !spotifyStatus.configured) {
    toast("Save Client ID, put SPOTIFY_CLIENT_SECRET in .env, restart, and add the Redirect URI in Spotify Dashboard.");
    return;
  }
  window.location.href = "/api/spotify/login";
};
$("#spotify-disconnect").onclick = async () => {
  try {
    await api("/api/spotify/logout", { method: "POST", body: "{}" });
    if (spotifyPlayer) spotifyPlayer.disconnect();
    spotifyPlayer = null; spotifyDeviceId = ""; spotifySdkLoading = null;
    toast("Spotify disconnected. Embed playback still works.");
    loadSettings();
  } catch (e) { toast(e.message); }
};
$("#spotify-panel-close").onclick = () => hideSpotifyEmbed();
$("#jamendo-test").onclick = async () => {
  $("#jamendo-result").textContent = "Testing…";
  try {
    const d = await api("/api/settings/test-jamendo", { method: "POST", body: "{}" });
    $("#jamendo-result").textContent = (d.ok ? "✓ " : "✗ ") + d.message;
  } catch (e) { $("#jamendo-result").textContent = "✗ " + e.message; }
};
async function saveSetting(patch, msg) {
  try { await api("/api/settings", { method: "PUT", body: JSON.stringify(patch) }); toast(msg); }
  catch (e) { toast(e.message); }
}
$("#set-datasaver").onchange = (e) => saveSetting({ data_saver: e.target.checked },
  "Data saver " + (e.target.checked ? "on — fewer results per rail/search." : "off."));
$("#set-private").onchange = (e) => saveSetting({ private_session: e.target.checked },
  e.target.checked ? "Private session on — history will not be recorded." : "Private session off.");
$("#set-theme").onchange = (e) => {
  document.documentElement.dataset.theme = e.target.value;
  saveSetting({ theme: e.target.value }, "Theme: " + e.target.value);
};
$("#theme-toggle").onclick = () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  $("#set-theme").value = next;
  saveSetting({ theme: next }, "Theme: " + next);
};
$("#sleep-timer").onchange = (e) => {
  clearTimeout(sleepTimer);
  const mins = parseInt(e.target.value, 10);
  if (mins) {
    sleepTimer = setTimeout(() => { audio.pause(); toast("Sleep timer: playback paused. Shab bakhair."); },
                             mins * 60000);
    toast("Sleep timer set for " + mins + " minutes.");
  } else toast("Sleep timer off.");
};
$("#export-library").onclick = exportLibrary;
$("#clear-history").onclick = async () => {
  if (!confirm("Clear all listening history?")) return;
  await api("/api/history", { method: "DELETE" }); toast("History cleared.");
};

/* ---------------------------------------------------------------- keyboard */
document.addEventListener("keydown", (e) => {
  const tag = (e.target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "select" || tag === "textarea") {
    if (e.key === "Escape") e.target.blur();
    return;
  }
  if (e.code === "Space") { e.preventDefault(); $("#btn-play").click(); }
  else if (e.key === "n" || e.key === "N") playNext(false);
  else if (e.key === "p" || e.key === "P") playPrev();
  else if (e.key === "ArrowRight") audio.currentTime = Math.min(audio.currentTime + 10, audio.duration || 0);
  else if (e.key === "ArrowLeft") audio.currentTime = Math.max(audio.currentTime - 10, 0);
  else if (e.key === "ArrowUp") { e.preventDefault(); $("#volume").value = Math.min(100, +$("#volume").value + 5); $("#volume").dispatchEvent(new Event("input")); }
  else if (e.key === "ArrowDown") { e.preventDefault(); $("#volume").value = Math.max(0, +$("#volume").value - 5); $("#volume").dispatchEvent(new Event("input")); }
  else if (e.key === "l" || e.key === "L") $("#btn-like").click();
  else if (e.key === "q" || e.key === "Q") openPanel("queue");
  else if (e.key === "/") { e.preventDefault(); $("#global-q").focus(); }
  else if (e.key === "Escape") { closeMenus(); $("#app").classList.remove("panel-open"); }
});

/* -------------------------------------------------------------------- init */
(function init() {
  const vol = localStorage.getItem("tunex-volume");
  if (vol !== null) { $("#volume").value = vol; audio.volume = vol / 100; }
  else audio.volume = 0.85;
  const speed = localStorage.getItem("tunex-speed");
  if (speed) $("#speed").value = speed;
  try {
    const saved = JSON.parse(localStorage.getItem("tunex-queue") || "null");
    if (saved && saved.queue && saved.queue.length) {
      queue = register(saved.queue); qIndex = saved.qIndex;
      shuffle = !!saved.shuffle; repeat = saved.repeat || "off";
      $("#btn-shuffle").setAttribute("aria-pressed", shuffle ? "true" : "false");
      $("#btn-repeat").textContent = "Repeat: " + repeat;
      const t = queue[qIndex];
      if (t) {
        current = t;
        $("#now-title").textContent = t.title;
        $("#now-artist").textContent = t.artist + " — press Play to resume your queue";
        $("#now-badge").textContent = SOURCE_LABEL[t.source] || t.source;
        if (t.artwork) $("#now-art").src = artUrl(t.artwork);
        if (t.source !== "spotify" && t.stream_url) audio.src = t.stream_url;
      }
      renderQueue();
    }
  } catch (e) { /* fresh start */ }
  renderRecent();
  const params = new URLSearchParams(location.search);
  if (params.get("spotify") === "connected") toast("Spotify connected — Premium SDK will load when you play a Spotify track.");
  if (params.get("spotify") === "error") toast("Spotify connect failed: " + (params.get("message") || "try again"));
  refreshSpotifyStatus();
  loadHome();
  api("/api/settings").then((d) => { document.documentElement.dataset.theme = d.theme; }).catch(() => {});
})();
