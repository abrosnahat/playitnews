"use strict";

// ─── Event delegation (replaces inline on*="…" handlers) ─────────────────────
// Markup declares `data-action="fnName" data-args="<json>"` for clicks and
// `data-on-<event>="fnName" data-args-<event>="<json>"` for other events.
// Args may contain the sentinels "$el" (the element), "$ev" (the event) and
// "$checked" (el.checked). Templates build the args attribute with A(...),
// using the EL / EV constants. Nested data-action elements behave like
// bubbling inline handlers: ancestors run too unless data-stop is set or the
// handler called event.stopPropagation().
const EL = "$el";
const EV = "$ev";

function A(...args) {
  return escA(JSON.stringify(args));
}

function _resolveArgs(raw, el, ev) {
  if (!raw) return [];
  let args;
  try {
    args = JSON.parse(raw);
  } catch {
    return [];
  }
  return args.map((a) => (a === EL ? el : a === EV ? ev : a === "$checked" ? el.checked : a));
}

function _dispatch(ev, attr, argsAttr, el) {
  const name = el.getAttribute(attr);
  const fn = window[name];
  if (typeof fn !== "function") {
    console.warn("No handler for", attr, name);
    return;
  }
  fn(..._resolveArgs(el.getAttribute(argsAttr), el, ev));
}

document.addEventListener("click", (ev) => {
  for (let el = ev.target.closest("[data-action]"); el; el = el.parentElement && el.parentElement.closest("[data-action]")) {
    _dispatch(ev, "data-action", "data-args", el);
    if (el.dataset.stop || ev.cancelBubble) break;
  }
});

for (const [event, capture] of [["change", false], ["input", false], ["keydown", false],
                                ["blur", true], ["loadedmetadata", true], ["error", true]]) {
  document.addEventListener(event, (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const el = capture ? (t.hasAttribute(`data-on-${event}`) ? t : null) : t.closest(`[data-on-${event}]`);
    if (el) _dispatch(ev, `data-on-${event}`, `data-args-${event}`, el);
  }, capture);
}

// Tiny handlers that used to be inline expressions.
function stop() {}
function pickFile(inputId) {
  document.getElementById(inputId).click();
}
function removeChip(btn) {
  btn.parentNode.remove();
}
function mediaImgError(img) {
  const item = img.parentElement;
  if (item && item.parentElement) item.parentElement.removeChild(item);
}

// ─── Inline SVG icons (Lucide-style, stroke = currentColor) ───────────────
const ICON = {
  gamepad:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="6" x2="10" y1="11" y2="11"/><line x1="8" x2="8" y1="9" y2="13"/><line x1="15" x2="15.01" y1="12" y2="12"/><line x1="18" x2="18.01" y1="10" y2="10"/><path d="M17.32 5H6.68a4 4 0 0 0-3.978 3.59c-.006.052-.01.101-.017.152C2.604 9.416 2 14.456 2 16a3 3 0 0 0 3 3c1 0 1.5-.5 2-1l1.414-1.414A2 2 0 0 1 9.828 16h4.344a2 2 0 0 1 1.414.586L17 18c.5.5 1 1 2 1a3 3 0 0 0 3-3c0-1.545-.604-6.584-.685-7.258-.007-.05-.011-.1-.017-.151A4 4 0 0 0 17.32 5z"/></svg>',
  zap:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>',
  layers:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/></svg>',
  refresh:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>',
  inbox:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>',
  clock:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>',
  externalLink:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>',
  check:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>',
  x:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>',
  download:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/></svg>',
  repeat:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>',
  film:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/></svg>',
  rotateCcw:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/></svg>',
  instagram:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="20" height="20" x="2" y="2" rx="5" ry="5"/><path d="M16 11.37A4 4 0 1 1 12.63 8 4 4 0 0 1 16 11.37z"/><line x1="17.5" x2="17.51" y1="6.5" y2="6.5"/></svg>',
  youtube:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 17a24.12 24.12 0 0 1 0-10 2 2 0 0 1 1.4-1.4 49.56 49.56 0 0 1 16.2 0A2 2 0 0 1 21.5 7a24.12 24.12 0 0 1 0 10 2 2 0 0 1-1.4 1.4 49.55 49.55 0 0 1-16.2 0A2 2 0 0 1 2.5 17"/><path d="m10 15 5-3-5-3z"/></svg>',
  vk:
    '<svg viewBox="0 0 24 24" fill="currentColor" stroke="none"><path d="M12.79 16.5c-5.06 0-7.95-3.47-8.07-9.25h2.54c.08 4.24 1.95 6.04 3.43 6.41V7.25h2.39v3.66c1.46-.16 3-1.82 3.5-3.66h2.39a6.99 6.99 0 0 1-3.21 4.59c1.61.83 2.93 2.31 3.6 4.66h-2.63c-.52-1.63-1.93-2.89-3.65-3.08v3.08h-.69z"/></svg>',
  threads:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22c5 0 8-3.5 8-9.5S17 3 12 3 4 6.5 4 12c0 3.5 1.8 6 5 7"/><path d="M9.5 12.2c0-2 1.2-3.4 3.2-3.4 2.3 0 3.3 1.6 3.3 4 0 3.3-2 5.7-5.3 5.7-2.6 0-4-1.3-4.4-2.8"/></svg>',
  globe:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/></svg>',
  upload:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/></svg>',
  gear:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/></svg>',
  ban:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/></svg>',
  image:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg>',
  monitor:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/></svg>',
  mic:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><path d="M12 19v3"/></svg>',
  megaphone:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m3 11 18-5v12L3 14v-3z"/><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6"/></svg>',
};

// ─── Global fetch wrapper (adds ngrok bypass header) ──────────────────────
const _origFetch = window.fetch.bind(window);
window.fetch = (url, opts = {}) => {
  opts.headers = Object.assign(
    { "ngrok-skip-browser-warning": "1" },
    opts.headers || {},
  );
  return _origFetch(url, opts);
};

// ─── State ────────────────────────────────────────────────────────────────
const currentFilter = "active";
let currentProject = "all";
let PROJECTS = [];            // [{name,title,platforms:{key:{label}}, ...}]
const PROJECT_MAP = {};      // name -> project object
let currentPage = 1;
const PER_PAGE = 20;
let totalPages = 1;
let totalPosts = 0;
let posts = [];
let activeSSE = null;
const progressLogs = {}; // postId -> { kind:'video'|'publish', events:[{type,message}] }
const _cardHashes = {}; // postId -> JSON fingerprint for dirty-check

// ─── Load post list ────────────────────────────────────────────────────────
async function loadPosts(spin) {
  const rBtn = document.getElementById("refreshBtn");
  if (spin && rBtn) rBtn.classList.add("spinning");
  try {
    const res = await fetch(
      `/api/posts?status=${currentFilter}&project=${encodeURIComponent(currentProject)}&page=${currentPage}&per_page=${PER_PAGE}`,
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    const text = await res.text();
    let data;
    try {
      data = JSON.parse(text);
    } catch (e) {
      console.error("JSON parse error:", e, "Body:", text.slice(0, 200));
      toast(`JSON parse error: ${e.message}`, "error");
      return;
    }
    posts = data.posts;
    totalPages = data.pages;
    totalPosts = data.total;
    try {
      renderFeed();
      renderPagination();
    } catch (e) {
      console.error("renderFeed error:", e);
      document.getElementById("feed").innerHTML =
        `<div class="feed-inner"><div class="empty-state" style="color:var(--red)">Render error: ${esc(e.message)}</div></div>`;
      return;
    }
    document.getElementById("countBadge").textContent =
      `${totalPosts} posts`;
  } catch (e) {
    console.error("loadPosts error:", e);
    toast(`Failed to load posts: ${e.message}`, "error");
  } finally {
    if (rBtn) rBtn.classList.remove("spinning");
  }
}

function renderPagination() {
  const el = document.getElementById("pagination");
  if (currentView !== "posts") return;
  if (totalPages <= 1) {
    el.style.display = "none";
    return;
  }
  el.style.display = "flex";

  const p = currentPage;
  const t = totalPages;

  const show = new Set(
    [1, t, p, p - 1, p - 2, p + 1, p + 2].filter((n) => n >= 1 && n <= t),
  );
  const sorted = [...show].sort((a, b) => a - b);

  let html = `<button class="pg-btn" data-action="goPage" data-args="${A(p - 1)}" ${p === 1 ? "disabled" : ""}>‹</button>`;

  let prev = 0;
  for (const n of sorted) {
    if (n - prev > 1) html += `<span class="pg-info">…</span>`;
    html += `<button class="pg-btn${n === p ? " active" : ""}" data-action="goPage" data-args="${A(n)}">${n}</button>`;
    prev = n;
  }

  html += `<button class="pg-btn" data-action="goPage" data-args="${A(p + 1)}" ${p === t ? "disabled" : ""}>›</button>`;
  html += `<span class="pg-info">${(p - 1) * PER_PAGE + 1}–${Math.min(p * PER_PAGE, totalPosts)} / ${totalPosts}</span>`;

  el.innerHTML = html;
}

function goPage(n) {
  if (n < 1 || n > totalPages || n === currentPage) return;
  currentPage = n;
  document.getElementById("feed").scrollTop = 0;
  loadPosts();
}

// ─── Project tabs ──────────────────────────────────────────────────────────
async function loadProjects() {
  try {
    const res = await fetch("/api/projects");
    if (!res.ok) return;
    const data = await res.json();
    PROJECTS = data.projects || [];
    for (const p of PROJECTS) PROJECT_MAP[p.name] = p;
    renderProjectTabs();
  } catch (e) {
    console.error("loadProjects error:", e);
  }
}

function renderProjectTabs() {
  const nav = document.getElementById("projectTabs");
  if (!nav) return;
  if (currentView !== "posts") return;
  // Only show tabs when more than one project is configured.
  if (PROJECTS.length < 2) {
    nav.style.display = "none";
    return;
  }
  nav.style.display = "flex";
  const tabs = [{ name: "all", title: "All" }, ...PROJECTS];
  nav.innerHTML = tabs
    .map(
      (t) =>
        `<button class="proj-tab${t.name === currentProject ? " active" : ""}" data-action="switchProject" data-args="${A(t.name)}">${esc(t.title || t.name)}</button>`,
    )
    .join("");
}

function switchProject(name) {
  if (name === currentProject) return;
  currentProject = name;
  currentPage = 1;
  renderProjectTabs();
  document.getElementById("feed").scrollTop = 0;
  loadPosts(true);
}

function _cardFingerprint(p) {
  return JSON.stringify([
    p.status,
    p.en_video_exists,
    p.ru_video_exists,
    p.generated_video_path,
    p.generated_video_path_ru,
    (p.image_paths || []).join(","),
  ]);
}

function renderFeed() {
  const feed = document.getElementById("feed");
  if (!posts.length) {
    feed.innerHTML = `<div class="feed-inner"><div class="empty-state">
<div class="empty-icon">${ICON.inbox}</div>
<div class="empty-title">No active posts</div>
<div>New posts will appear here automatically.</div>
    </div></div>`;
    return;
  }

  let inner = feed.querySelector(".feed-inner");
  // Rebuild from scratch if missing or if it still holds skeletons
  if (!inner || inner.querySelector(".skeleton-card")) {
    inner = document.createElement("div");
    inner.className = "feed-inner";
    feed.innerHTML = "";
    feed.appendChild(inner);
  }

  const newIds = new Set(posts.map((p) => p.id));

  // Remove cards no longer in this page
  for (const el of [...inner.children]) {
    if (!newIds.has(Number(el.dataset.pid))) el.remove();
  }

  // Insert / update in order
  posts.forEach((p, i) => {
    const fp = _cardFingerprint(p);
    const cur = inner.children[i];

    if (cur && Number(cur.dataset.pid) === p.id) {
      if (_cardHashes[p.id] !== fp) {
        _cardHashes[p.id] = fp;
        cur.outerHTML = renderCard(p);
      }
    } else {
      _cardHashes[p.id] = fp;
      const tmp = document.createElement("div");
      tmp.innerHTML = renderCard(p);
      const newEl = tmp.firstElementChild;
      if (cur) inner.insertBefore(newEl, cur);
      else inner.appendChild(newEl);
    }
  });
}

function renderCard(p) {
  const isPending = p.status === "pending";
  const isActionable = p.status === "sent" || p.status === "approved";
  const isManual = !p.article_url; // manual posts have no source article URL
  const projPlatforms = (PROJECT_MAP[p.project] || {}).platforms || null;
  const tgEnFooter = (projPlatforms && projPlatforms["telegram-en"] && projPlatforms["telegram-en"].footer) || "@playitgamesnews";
  const tgRuFooter = (projPlatforms && projPlatforms["telegram-ru"] && projPlatforms["telegram-ru"].footer) || "@readitgames";
  const hasTgEn = !projPlatforms || ("telegram-en" in projPlatforms);
  const hasTgRu = !projPlatforms || ("telegram-ru" in projPlatforms);
  const hasEnVid = p.en_video_exists;
  const hasRuVid = p.ru_video_exists;

  const dtObj = new Date((p.created_at || "").replace(" ", "T"));
  const dt = isNaN(dtObj)
    ? p.created_at || ""
    : dtObj.toLocaleString("ru-RU", {
        day: "2-digit",
        month: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      });

  // All images + source videos row
  const allImgs = p.image_paths || [];
  const allVids = p.video_paths || [];
  const galleryUrls = allImgs.map((x) => "/api/media?path=" + enc(x));
  const imagesHtml =
    allImgs.length > 0 || allVids.length > 0
      ? `<div class="card-images" data-gallery-id="${p.id}">${allImgs
          .map(
            (img, i) =>
              `<span class="media-item"><img src="/api/media?path=${enc(img)}" loading="lazy" data-on-error="mediaImgError" data-args-error="${A(EL)}" data-action="openGallery" data-args="${A(p.id, i)}"><button class="media-del" title="Remove this image" data-action="deleteMedia" data-args="${A(p.id, 'image', enc(img), EL)}" data-stop="1">${ICON.x}</button></span>`,
          )
          .join("")}${allVids
          .map(
            (vid) =>
              `<span class="media-item"><video controls playsinline preload="none"><source src="/api/media?path=${enc(vid)}" type="video/mp4"></video><button class="media-del" title="Remove this video" data-action="deleteMedia" data-args="${A(p.id, 'video', enc(vid), EL)}" data-stop="1">${ICON.x}</button></span>`,
          )
          .join("")}</div>`
      : "";
  _galleryMap[p.id] = galleryUrls;

  const progressHtml = _renderProgress(p.id);

  // One row: [RU text | RU vid | EN text | EN vid]
  const tgPublished = p.status === "sent" || p.status === "approved";
  const enText = p.post_text || "";
  const ruText = p.ru_post_text || "";
  let langRowHtml = "";
  if (enText || ruText || hasEnVid || hasRuVid) {
    const ruTextCol =
      !tgPublished && ruText
        ? `<div class="text-col"><span class="text-lang-label">🇷🇺 Russian</span><div class="text-body">${sanitizeTg(ruText)}</div></div>`
        : "";
    const ruVidEl = hasRuVid
      ? `<div class="vid-item"><span class="text-lang-label">🇷🇺 Russian</span><video controls playsinline preload="none" poster="/api/media?path=${enc(p.image_paths?.[0] || "")}"><source src="/api/media?path=${enc(p.generated_video_path_ru)}" type="video/mp4"></video></div>`
      : tgPublished
        ? ""
        : `<div class="vid-item"></div>`;
    const enTextCol =
      !tgPublished && enText
        ? `<div class="text-col"><span class="text-lang-label">🇬🇧 English</span><div class="text-body">${sanitizeTg(enText)}</div></div>`
        : "";
    const enVidEl = hasEnVid
      ? `<div class="vid-item"><span class="text-lang-label">🇬🇧 English</span><video controls playsinline preload="none" poster="/api/media?path=${enc(p.image_paths?.[0] || "")}"><source src="/api/media?path=${enc(p.generated_video_path)}" type="video/mp4"></video></div>`
      : tgPublished
        ? ""
        : `<div class="vid-item"></div>`;
    const gridCols = tgPublished
      ? hasRuVid && hasEnVid
        ? "grid-template-columns:1fr 1fr"
        : "grid-template-columns:1fr"
      : "";
    langRowHtml = `<div class="card-lang-row" style="${gridCols}">${ruTextCol}${ruVidEl}${enTextCol}${enVidEl}</div>`;
  }

  let btnHtml = "";
  if (isPending && !isManual) {
    btnHtml = `<div class="btn-group">
<button class="btn btn-success" style="flex:2" data-action="approvePost" data-args="${A(p.id, EL)}">${ICON.check} Approve</button>
<button class="btn btn-danger" data-action="cancelPost" data-args="${A(p.id)}">${ICON.x} Cancel</button>
    </div>
    <div class="btn-row">
<button class="btn btn-outline btn-sm" style="flex:1" data-action="redownloadMedia" data-args="${A(p.id, EL)}" title="Re-scrape the article and re-download its images and videos">${ICON.download} Re-download images + videos</button>
    </div>`;
  }
  if (isActionable || isManual) {
    const ytSkip = p.yt_skip_count || 0;
    const pub = new Set(p.published_platforms || []);
    const done = (k) =>
      pub.has(k)
        ? ` <span class="pub-done" title="Already published">${ICON.check}</span>`
        : "";
    // Only show publish buttons for platforms this post's project has.
    const _projPlat = (PROJECT_MAP[p.project] || {}).platforms || null;
    const hasPlat = (k) => !_projPlat || (k in _projPlat);
    btnHtml += isManual
      ? `<div class="btn-row">
<button class="btn btn-danger btn-sm" style="flex:1" data-action="cancelPost" data-args="${A(p.id)}">${ICON.x} Remove</button>
    </div>`
      : `<div class="btn-row">
<button class="btn btn-danger btn-sm" style="flex:1" data-action="markDone" data-args="${A(p.id, EL)}">${ICON.check} Done — remove</button>
${hasTgEn ? `<button class="btn btn-outline btn-sm" style="flex:1" data-action="republishEn" data-args="${A(p.id, EL)}">${ICON.repeat} EN → ${tgEnFooter}</button>` : ""}
${hasTgRu ? `<button class="btn btn-outline btn-sm" style="flex:1" data-action="republishRu" data-args="${A(p.id, EL)}">${ICON.repeat} RU → ${tgRuFooter}</button>` : ""}
<button class="btn btn-outline btn-sm" style="flex:1" data-action="redownloadMedia" data-args="${A(p.id, EL)}" title="Re-scrape the article and re-download its images and videos">${ICON.download} Re-download media</button>
    </div>`;
    btnHtml += `<div class="btn-section">
<div class="btn-section-label">${ICON.film} Generate video</div>
<div class="yt-query-row">
  <input id="ytq_${p.id}" class="input" type="text" placeholder="YouTube search query (auto) — or paste a YouTube/Shorts, Instagram Reel, TikTok, VK link" value="">
  <span class="yt-skip-badge" title="YT skip offset">skip: ${ytSkip}</span>
  <button class="btn btn-outline btn-sm" data-action="resetYtSkip" data-args="${A(p.id)}" title="Reset skip to 0">${ICON.rotateCcw}</button>
</div>
<div class="switch-grid">
  <label class="switch-row">
    <input id="incImg_${p.id}" type="checkbox" checked>
    <span class="switch-head"><span class="switch-icon">${ICON.image}</span><span class="switch-label">Include article images</span></span>
    <span class="switch-track"></span>
  </label>
  <label class="switch-row">
    <input id="cta_${p.id}" type="checkbox">
    <span class="switch-head"><span class="switch-icon">${ICON.megaphone}</span><span class="switch-label">Add Telegram CTA</span></span>
    <span class="switch-track"></span>
  </label>
</div>
<div class="btn-group">
  <button class="btn btn-primary" data-action="generateVideo" data-args="${A(p.id, 'both')}">${ICON.film} EN+RU</button>
  <button class="btn btn-tinted" data-action="generateVideo" data-args="${A(p.id, 'en')}">🇬🇧 EN only</button>
  <button class="btn btn-tinted" data-action="generateVideo" data-args="${A(p.id, 'ru')}">🇷🇺 RU only</button>
</div>
    </div>`;
    if (hasEnVid || hasRuVid) {
      let pubBtns = "";
      if (hasEnVid) {
        if (hasPlat("instagram"))
          pubBtns += `<button class="btn btn-ig${pub.has("instagram") ? " btn-published" : ""}" data-action="publishTo" data-args="${A(p.id, 'instagram', EL)}">${ICON.instagram} Instagram EN${done("instagram")}</button>`;
        if (hasPlat("youtube"))
          pubBtns += `<button class="btn btn-yt${pub.has("youtube") ? " btn-published" : ""}" data-action="publishTo" data-args="${A(p.id, 'youtube', EL)}">${ICON.youtube} YouTube EN${done("youtube")}</button>`;
      }
      if (hasRuVid) {
        if (hasPlat("instagram-ru"))
          pubBtns += `<button class="btn btn-ig${pub.has("instagram-ru") ? " btn-published" : ""}" data-action="publishTo" data-args="${A(p.id, 'instagram-ru', EL)}">${ICON.instagram} Instagram RU${done("instagram-ru")}</button>`;
        if (hasPlat("youtube-ru"))
          pubBtns += `<button class="btn btn-yt${pub.has("youtube-ru") ? " btn-published" : ""}" data-action="publishTo" data-args="${A(p.id, 'youtube-ru', EL)}">${ICON.youtube} YouTube RU${done("youtube-ru")}</button>`;
        if (hasPlat("vk"))
          pubBtns += `<button class="btn btn-vk${pub.has("vk") ? " btn-published" : ""}" data-action="publishTo" data-args="${A(p.id, 'vk', EL)}">${ICON.vk} VK${done("vk")}</button>`;
      }
      if (hasEnVid && hasRuVid && pubBtns)
        pubBtns += `<button class="btn btn-tinted" data-action="publishTo" data-args="${A(p.id, 'all-combined', EL)}">${ICON.globe} Publish All</button>`;
      if (pubBtns)
        btnHtml += `<div class="btn-section">
  <div class="btn-section-label">${ICON.upload} Publish</div>
  <div class="btn-group">${pubBtns}</div>
</div>`;
    }
  }

  return `<div class="card" id="card-${p.id}" data-pid="${p.id}">
    <div class="card-header">
<span class="status-dot ${esc(p.status)}"></span>
<div class="card-info">
  <div class="card-title">${esc(p.article_title || "Untitled")}</div>
  <div class="card-meta">
    <span class="badge badge-${p.status}">${p.status}</span>
    <span class="meta-chip">${ICON.clock} ${dt}</span>
    ${p.article_url ? `<a href="${esc(p.article_url)}" target="_blank" rel="noopener">Source ${ICON.externalLink}</a>` : ""}
    <span class="card-id">#${p.id}</span>
  </div>
</div>
    </div>
    ${imagesHtml}
    <div id="progressArea_${p.id}">${progressHtml}</div>
    ${langRowHtml}
    ${btnHtml ? `<div class="card-actions">${btnHtml}</div>` : ""}
  </div>`;
}

async function refreshCard(id) {
  try {
    const res = await fetch(`/api/posts/${id}`);
    if (!res.ok) return;
    const detail = await res.json();
    const idx = posts.findIndex((p) => p.id === id);
    if (idx !== -1) posts[idx] = { ...posts[idx], ...detail };
    const p = idx !== -1 ? posts[idx] : detail;
    delete _cardHashes[id];
    const cardEl = document.getElementById(`card-${id}`);
    if (cardEl) {
      _cardHashes[id] = _cardFingerprint(p);
      cardEl.outerHTML = renderCard(p);
    }
  } catch (e) {
    console.error("refreshCard:", e);
  }
}

// ─── Approve ───────────────────────────────────────────────────────────────
async function approvePost(id, btn) {
  const orig = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> Publishing…';
  try {
    const res = await fetch(`/api/posts/${id}/approve`, {
      method: "POST",
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    toast(`Post #${id} published to Telegram!`, "success");
    await loadPosts();
  } catch (e) {
    toast(`Approve failed: ${e.message}`, "error");
    btn.disabled = false;
    btn.innerHTML = orig;
  }
}

// ─── Cancel ────────────────────────────────────────────────────────────────
async function cancelPost(id) {
  if (!confirm(`Cancel post #${id}?`)) return;
  try {
    const res = await fetch(`/api/posts/${id}/cancel`, {
      method: "POST",
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    toast(`Post #${id} cancelled`, "info");
    await loadPosts();
  } catch (e) {
    toast(`Cancel failed: ${e.message}`, "error");
  }
}

// ─── Progress engine ──────────────────────────────────────────────────────
// progressLogs[id] = { kind: 'video'|'publish', events: [{type, message}] }
const _rawOpen = {}; // postId -> raw-log <details> open state

const VS_META = {
  scripts:   { label: "Сценарии",      icon: ICON.film },
  clips:     { label: "Подбор видео",  icon: ICON.youtube },
  render_en: { label: "Рендер EN",     icon: ICON.globe },
  render_ru: { label: "Рендер RU",     icon: ICON.globe },
  finish:    { label: "Готово",        icon: ICON.check },
};
const VS_ENTRY = { scripts: 5, clips: 26, render_en: 55, render_ru: 78, finish: 100 };

function _stageFor(msg) {
  const m = (msg || "").split("\n")[0];
  if (/step\s*1\/4|writing scripts/i.test(m)) return "scripts";
  if (/step\s*2\/4|synthesizing voices|step\s*3\/4|searching youtube|found\s+\d+\s+video clips/i.test(m)) return "clips";
  if (/rendering[^\n]*\bEN\b[^\n]*video/i.test(m)) return "render_en";
  if (/rendering[^\n]*\bRU\b[^\n]*video/i.test(m)) return "render_ru";
  if (/step\s*4\/4|^done!?$|generation complete/i.test(m)) return "finish";
  return null;
}

const _SUB_RULES = [
  [/translating title/i, ICON.globe, "Перевод заголовка…"],
  [/\bEN title:\s*(.+)/i, ICON.globe, (x) => "EN: " + x[1].slice(0, 64)],
  [/\bRU title:\s*(.+)/i, ICON.globe, (x) => "RU: " + x[1].slice(0, 64)],
  [/generating script/i, ICON.film, "Генерация сценария…"],
  [/script \((\d+) words\)/i, ICON.check, (x) => "Сценарий готов (" + x[1] + " слов)", "done"],
  [/using article[^\n]*video as source/i, ICON.download, "Источник: видео из статьи"],
  [/no article video — downloading|downloading\s+\d+\s+yt video|downloading full yt video/i, ICON.download, "Скачивание геймплея…"],
  [/full yt video ready|yt video ready/i, ICON.check, "Геймплей скачан", "done"],
  [/scene analysis/i, ICON.film, "Анализ сцен…"],
  [/east text detector/i, ICON.monitor, "Загрузка детектора текста…"],
  [/clip selection/i, ICON.film, "Выбор лучших моментов…"],
  [/cut\s+(\d+)\s+[^\n]*clips|prepared\s+(\d+)\s+[^\n]*clips/i, ICON.check, (x) => "Подготовлено клипов: " + (x[1] || x[2]), "done"],
  [/synthesizing voice with edge-tts/i, ICON.mic, "Синтез голоса (edge-tts)…"],
  [/whisper \(cloudflare/i, ICON.mic, "Тайминг субтитров (Whisper)…"],
  [/processing audio with duration/i, ICON.mic, "Распознавание аудио…"],
  [/TTS:\s*(\d+) word cues[^\n]*?([\d.]+)\s*s/i, ICON.check, (x) => "Голос готов (" + x[1] + " слов, " + x[2] + " с)", "done"],
  [/assembling video/i, ICON.film, "Сборка видео…"],
  [/background music added/i, ICON.check, "Фоновая музыка добавлена", "done"],
  [/burning\s+(\d+)\s+[^\n]*subtitle/i, ICON.film, "Прожиг субтитров…"],
];

function _prettifySub(msg) {
  const m = (msg || "").split("\n")[0].trim();
  for (const r of _SUB_RULES) {
    const mm = m.match(r[0]);
    if (mm) {
      const text = typeof r[2] === "function" ? r[2](mm) : r[2];
      return { icon: r[1], text, kind: r[3] || "step" };
    }
  }
  return null;
}

function _addSub(stage, sub) {
  if (!stage || !sub) return;
  const arr = stage.substeps;
  const last = arr[arr.length - 1];
  if (last && last.text === sub.text && last.kind === sub.kind) return;
  arr.push(sub);
}

function _computeGenState(events) {
  const hasEN = events.some((e) => /\bEN video\b/i.test(e.message || ""));
  const hasRU = events.some((e) => /\bRU video\b/i.test(e.message || ""));
  const order = ["scripts", "clips"];
  if (hasEN) order.push("render_en");
  if (hasRU) order.push("render_ru");
  order.push("finish");
  const next = {
    scripts: 26, clips: 55,
    render_en: hasRU ? 78 : 100, render_ru: 100, finish: 100,
  };
  const stages = {};
  order.forEach((k) => (stages[k] = { status: "pending", substeps: [] }));

  let cur = null, pct = 0, finished = false, overallErr = false;
  const enter = (k) => {
    const idx = order.indexOf(k);
    for (let i = 0; i < idx; i++) {
      if (stages[order[i]].status !== "error") stages[order[i]].status = "done";
    }
    if (stages[k].status !== "error") stages[k].status = "active";
    cur = k;
    pct = Math.max(pct, VS_ENTRY[k]);
  };

  for (const e of events) {
    const type = e.type;
    const msg = e.message || "";
    const m0 = msg.split("\n")[0];
    const st = _stageFor(msg);
    if (st) {
      enter(st);
      if (st === "finish") {
        order.forEach((k) => { if (stages[k].status !== "error") stages[k].status = "done"; });
        pct = 100;
        finished = true;
      }
      continue;
    }
    if (/✅ EN video:/i.test(m0)) {
      if (stages.render_en) stages.render_en.status = "done";
      _addSub(stages.render_en || stages[cur], { icon: ICON.check, text: "EN видео готово", kind: "done" });
      continue;
    }
    if (/✅ RU video:/i.test(m0)) {
      if (stages.render_ru) stages.render_ru.status = "done";
      _addSub(stages.render_ru || stages[cur], { icon: ICON.check, text: "RU видео готово", kind: "done" });
      continue;
    }
    if (/❌[^\n]*EN video generation failed/i.test(m0)) {
      if (stages.render_en) stages.render_en.status = "error";
      continue;
    }
    if (/❌[^\n]*RU video generation failed/i.test(m0)) {
      if (stages.render_ru) stages.render_ru.status = "error";
      continue;
    }
    if (type === "error") {
      overallErr = true;
      if (cur && stages[cur] && stages[cur].status === "active") stages[cur].status = "error";
      _addSub(stages[cur] || stages.scripts, { icon: ICON.x, text: m0.replace(/^[❌⛔]\s*/, ""), kind: "error" });
      continue;
    }
    if (type === "done" || type === "video_ready" || type === "closed") continue;
    const pretty = _prettifySub(msg);
    if (pretty && cur) {
      _addSub(stages[cur], pretty);
      if (pretty.kind !== "done") pct = Math.min(pct + 2, (next[cur] || 100) - 3);
    }
  }

  order.forEach((k) => {
    const s = stages[k];
    const n = s.substeps.length;
    s.substeps.forEach((ss, i) => {
      ss._live = ss.kind === "step" && s.status === "active" && i === n - 1;
    });
  });

  let current = { icon: ICON.gear, text: "Запуск…" };
  if (finished) current = { icon: ICON.check, text: "Генерация завершена" };
  else if (overallErr) current = { icon: ICON.x, text: "Ошибка генерации" };
  else if (cur) {
    const s = stages[cur];
    const last = s.substeps[s.substeps.length - 1];
    current = last ? { icon: last.icon, text: last.text } : { icon: VS_META[cur].icon, text: VS_META[cur].label };
  }
  return { order, stages, pct, done: finished, error: overallErr, current,
           meta: VS_META, title: "Генерация видео", icon: ICON.film, showCancel: true };
}

// ─── Publish progress engine ───────────────────────────────────────────────
const PUB_META = {
  prep:   { label: "Подготовка",   icon: ICON.gear },
  ig_en:  { label: "Instagram EN", icon: ICON.instagram },
  yt_en:  { label: "YouTube EN",   icon: ICON.youtube },
  ig_ru:  { label: "Instagram RU", icon: ICON.instagram },
  yt_ru:  { label: "YouTube RU",   icon: ICON.youtube },
  vk:     { label: "VK",           icon: ICON.vk },
  th_en:  { label: "Threads EN",  icon: ICON.threads },
  th_ru:  { label: "Threads RU",  icon: ICON.threads },
  finish: { label: "Готово",       icon: ICON.check },
};

function _detectPubPlatform(events) {
  for (const e of events) {
    const mm = (e.message || "").match(/publishing to ([a-z0-9-]+)/i);
    if (mm) return mm[1].toLowerCase();
  }
  return "";
}

function _pubTargetsFor(platform) {
  switch (platform) {
    case "all-combined": return ["ig_en", "yt_en", "th_en", "ig_ru", "yt_ru", "th_ru", "vk"];
    case "all":          return ["ig_en", "yt_en", "th_en"];
    case "all-ru":       return ["ig_ru", "yt_ru", "th_ru", "vk"];
    case "instagram":            return ["ig_en"];
    case "instagram-ru":         return ["ig_ru"];
    case "youtube":              return ["yt_en"];
    case "youtube-ru":           return ["yt_ru"];
    case "vk":                   return ["vk"];
    case "threads":              return ["th_en"];
    case "threads-ru":           return ["th_ru"];
    default: return [];
  }
}

const _PUB_NOW = [
  [/translating[^\n]*title/i, ICON.globe, "Перевод заголовка…"],
  [/generating[^\n]*thumbnail/i, ICON.image, "Генерация обложки…"],
  [/thumbnail saved/i, ICON.check, "Обложка готова"],
  [/uploading video to github/i, ICON.upload, "Загрузка видео на CDN…"],
  [/uploaded\s+\S+\s*→/i, ICON.check, "Файл загружен на CDN"],
  [/public (video|cover) url/i, ICON.check, "Публичная ссылка готова"],
  [/creating instagram container/i, ICON.instagram, "Создание Instagram-контейнера…"],
  [/container id:[^\n]*waiting/i, ICON.instagram, "Обработка медиа в Instagram…"],
  [/publishing container/i, ICON.instagram, "Публикация Reels…"],
  [/published instagram reel/i, ICON.check, "Instagram Reel опубликован"],
  [/youtube token refreshed/i, ICON.youtube, "Обновление токена YouTube…"],
  [/uploading to youtube/i, ICON.youtube, "Загрузка на YouTube…"],
  [/youtube upload:\s*(\d+)%/i, ICON.youtube, (x) => "YouTube: загрузка " + x[1] + "%"],
  [/youtube upload complete/i, ICON.check, "YouTube: видео загружено"],
  [/starting instagram[^\n]*upload/i, ICON.instagram, "Старт загрузки в Instagram…"],
  [/starting youtube[^\n]*upload/i, ICON.youtube, "Старт загрузки на YouTube…"],
  [/uploading reel to instagram/i, ICON.instagram, "Загрузка Reels…"],
  [/uploading short to youtube/i, ICON.youtube, "Загрузка Shorts…"],
  [/starting vk[^\n]*upload/i, ICON.vk, "Старт загрузки во ВК…"],
  [/uploading video to vk/i, ICON.vk, "Загрузка видео во ВК…"],
  [/vk video\.save/i, ICON.vk, "VK: запрос адреса загрузки…"],
  [/vk:\s*загружаю видеофайл/i, ICON.vk, "VK: загрузка файла…"],
  [/vk:\s*видео загружено/i, ICON.check, "VK: видео загружено"],
  [/creating threads container/i, ICON.threads, "Создание Threads-контейнера…"],
  [/published threads post/i, ICON.check, "Threads: опубликовано"],
  [/uploading video to threads/i, ICON.threads, "Загрузка в Threads…"],
  [/publishing to /i, ICON.upload, "Подготовка публикации…"],
];

// Maps a single publish message to the target it belongs to (en/ru, ig/yt).
function _pubMsgTarget(m) {
  const s = (m || "").toLowerCase();
  const mm = s.match(/starting (instagram|youtube|vk|threads)\s+(en|ru)?\s*upload/);
  if (mm) {
    const ru = mm[2] === "ru";
    if (mm[1] === "vk") return "vk";
    if (mm[1] === "threads") return ru ? "th_ru" : "th_en";
    return mm[1] === "instagram" ? (ru ? "ig_ru" : "ig_en") : (ru ? "yt_ru" : "yt_en");
  }
  const ru = /\bru\b/.test(s);
  if (/uploading reel to instagram/.test(s)) return ru ? "ig_ru" : "ig_en";
  if (/uploading short to youtube/.test(s)) return ru ? "yt_ru" : "yt_en";
  if (/uploading video to vk/.test(s)) return "vk";
  if (/uploading video to threads/.test(s)) return ru ? "th_ru" : "th_en";
  return null;
}

function _pubNow(msg) {
  const m = (msg || "").split("\n")[0].trim();
  for (const r of _PUB_NOW) {
    const mm = m.match(r[0]);
    if (mm) return { icon: r[1], text: typeof r[2] === "function" ? r[2](mm) : r[2] };
  }
  return null;
}

// Which channel a detail/progress message belongs to: ig | yt | vk | threads
function _pubChannel(m) {
  const s = (m || "").toLowerCase();
  if (/youtube|short to youtube/.test(s)) return "yt";
  if (/\bvk\b|video to vk|vk video\.save/.test(s)) return "vk";
  if (/threads/.test(s)) return "threads";
  if (/instagram|reel|container|github|cdn|public (video|cover) url|uploaded\s+\S+\s*→/.test(s)) return "ig";
  return null;
}

function _parsePubResult(line) {
  // "✅ Instagram EN: id | ❌ YouTube RU: reason | ..."
  if (!line) return null;
  const map = {
    "Instagram EN": "ig_en", "YouTube EN": "yt_en",
    "Instagram RU": "ig_ru", "YouTube RU": "yt_ru",
    "VK": "vk",
  };
  const out = {};
  line.split(" | ").forEach((part) => {
    const ok = part.trim().startsWith("✅");
    for (const [label, key] of Object.entries(map)) {
      const idx = part.indexOf(label + ":");
      if (idx !== -1) {
        out[key] = { ok, value: part.slice(idx + label.length + 1).trim() };
        break;
      }
    }
  });
  return out;
}

function _computePubState(events, platform) {
  platform = platform || _detectPubPlatform(events);
  let targets = _pubTargetsFor(platform);
  if (!targets.length) {
    const seen = new Set();
    events.forEach((e) => {
      const m = e.message || "";
      if (/instagram en upload|uploading reel to instagram(?! ru)/i.test(m)) seen.add("ig_en");
      if (/youtube en upload|uploading short to youtube(?! ru)/i.test(m)) seen.add("yt_en");
      if (/instagram ru upload|to instagram ru/i.test(m)) seen.add("ig_ru");
      if (/youtube ru upload|to youtube ru/i.test(m)) seen.add("yt_ru");
      if (/vk ru upload|video to vk|vk video\.save/i.test(m)) seen.add("vk");
    });
    targets = ["ig_en", "yt_en", "ig_ru", "yt_ru", "vk"].filter((t) => seen.has(t));
  }
  const order = ["prep", ...targets, "finish"];
  const stages = {};
  order.forEach((k) => (stages[k] = { status: "pending", substeps: [] }));

  // ordered groups for per-target completion tracking (uploads run concurrently)
  const igOrder = targets.filter((t) => t === "ig_en" || t === "ig_ru");
  const ytOrder = targets.filter((t) => t === "yt_en" || t === "yt_ru");
  const vkOrder = targets.filter((t) => t === "vk");

  let finished = false, overallErr = false, uploadsStarted = false, started = false;
  let latestYt = null, resultLine = null;
  let igDone = 0, ytDone = 0, vkDone = 0;
  const startedSet = new Set();
  // latest live activity text per channel (from detail logs)
  const chanNow = { ig: null, yt: null, vk: null, threads: null };
  let current = { icon: ICON.upload, text: "Запуск публикации…" };

  for (const e of events) {
    started = true;
    const m = (e.message || "").split("\n")[0];
    if (e.type === "done") { finished = true; resultLine = m.replace(/^[✅\s]*Done:\s*/i, ""); continue; }
    if (e.type === "error") { overallErr = true; current = { icon: ICON.x, text: m.replace(/^[❌⛔]\s*/, "") }; continue; }
    if (/starting (instagram|youtube)[^\n]*upload|uploading reel to instagram|uploading short to youtube|starting vk[^\n]*upload|uploading video to vk/i.test(m)) uploadsStarted = true;
    const tgt = _pubMsgTarget(m);
    if (tgt && targets.includes(tgt)) startedSet.add(tgt);
    if (/published instagram reel/i.test(m)) igDone++;
    if (/youtube upload complete/i.test(m)) ytDone++;
    if (/vk:\s*видео загружено/i.test(m)) vkDone++;
    const ytp = m.match(/youtube upload:\s*(\d+)%/i);
    if (ytp) latestYt = +ytp[1];
    const pn = _pubNow(m);
    if (pn) {
      current = pn;
      const ch = _pubChannel(m);
      if (ch) chanNow[ch] = pn.text;
    }
  }

  // per-target done flags from completion counts (in group order)
  const tDone = {};
  igOrder.forEach((t, i) => (tDone[t] = i < igDone));
  ytOrder.forEach((t, i) => (tDone[t] = i < ytDone));
  vkOrder.forEach((t, i) => (tDone[t] = i < vkDone));

  const resMap = _parsePubResult(resultLine);
  stages.prep.status = finished ? "done" : (uploadsStarted ? "done" : (overallErr && !uploadsStarted ? "error" : (started ? "active" : "pending")));

  let firstLiveYt = false;
  targets.forEach((t) => {
    if (finished) {
      stages[t].status = resMap && resMap[t] ? (resMap[t].ok ? "done" : "error") : "done";
      const r = resMap && resMap[t];
      if (r) {
        const v = r.value || "";
        const isUrl = /^https?:\/\//i.test(v);
        stages[t].substeps.push({
          icon: r.ok ? ICON.check : ICON.x,
          text: r.ok ? (isUrl ? v.replace(/^https?:\/\//i, "") : "Опубликовано · " + v.slice(0, 40)) : (v || "Ошибка"),
          kind: r.ok ? "done" : "error",
        });
      }
    } else if (overallErr) {
      stages[t].status = tDone[t] ? "done" : (startedSet.has(t) || uploadsStarted ? "error" : "pending");
      if (tDone[t]) stages[t].substeps.push({ icon: ICON.check, text: "Готово", kind: "done" });
    } else if (tDone[t]) {
      stages[t].status = "done";
      stages[t].substeps.push({ icon: ICON.check, text: "Готово", kind: "done" });
    } else if (startedSet.has(t) || uploadsStarted) {
      stages[t].status = "active";
      const ch = t.startsWith("ig_") ? "ig" : t.startsWith("yt_") ? "yt" : t.startsWith("th_") ? "threads" : "vk";
      let live = chanNow[ch] || "Загрузка…";
      if ((t === "yt_en" || t === "yt_ru") && latestYt != null && !firstLiveYt) {
        live = "Загрузка… " + latestYt + "%";
        firstLiveYt = true;
      }
      stages[t].substeps.push({ icon: PUB_META[t].icon, text: live, kind: "step", _live: true });
    }
  });
  if (finished) stages.finish.status = "done";

  let pct;
  if (finished) pct = 100;
  else {
    const total = Math.max(targets.length, 1);
    const doneCount = targets.filter((t) => stages[t].status === "done").length;
    let base = uploadsStarted ? 18 : (started ? 8 : 4);
    base = Math.max(base, 18 + (74 * doneCount) / total);
    if (latestYt != null && uploadsStarted && doneCount < total) {
      base += (latestYt / 100) * (74 / total) * 0.5;
    }
    pct = Math.min(Math.round(base), 96);
  }

  if (finished) current = { icon: ICON.check, text: "Публикация завершена" };
  else if (overallErr && current.icon !== ICON.x) current = { icon: ICON.x, text: "Ошибка публикации" };

  return { order, stages, pct, done: finished, error: overallErr && !finished, current,
           meta: PUB_META, title: "Публикация", icon: ICON.upload, showCancel: false };
}


function _subHTML(ss) {
  const cls = ss.kind === "done" ? "is-done" : ss.kind === "error" ? "is-error" : ss._live ? "is-live" : "";
  const ic = ss._live ? '<span class="gen-spin gen-spin-sm"></span>' : ss.icon;
  return `<li class="gen-sub ${cls}"><span class="gen-sub-ic">${ic}</span><span>${esc(ss.text)}</span></li>`;
}

function _stepIcon(key, status, meta) {
  const M = meta || VS_META;
  return status === "active" ? '<span class="gen-spin"></span>'
    : status === "done" ? ICON.check
    : status === "error" ? ICON.x
    : M[key].icon;
}

function _rawLineHTML(e) {
  const t = e.type, m = e.message || "";
  const cls = t === "error" ? "rl-error"
    : t === "done" || m.startsWith("✅") ? "rl-done"
    : t === "detail" ? "rl-detail" : "rl-line";
  return `<div class="${cls}">${esc(m)}</div>`;
}

function _genTop(id, s) {
  const orbCls = s.done ? "is-done" : s.error ? "is-error" : "is-run";
  const orbIc = s.done ? ICON.check : s.error ? ICON.x : "";
  const cancel = (s.showCancel && !s.done && !s.error)
    ? `<button class="btn btn-danger btn-sm gen-cancel" id="cancelVidBtn_${id}" data-action="cancelVideo" data-args="${A(id)}">${ICON.ban} Cancel</button>`
    : "";
  return `<div class="gen-top">
<div class="gen-name">${s.icon}<span>${s.title}</span></div>
<div class="gen-meta"><span class="gen-pct" id="genPct_${id}">${s.pct}%</span>
  <span class="gen-orb ${orbCls}" id="genOrb_${id}">${orbIc}</span></div>
${cancel}
    </div>`;
}

function _computeState(st) {
  return st.kind === "publish"
    ? _computePubState(st.events, st.platform)
    : _computeGenState(st.events);
}

function _renderProgress(id) {
  const st = progressLogs[id];
  if (!st || !st.events) return "";
  const s = _computeState(st);
  const steps = s.order.map((k) => {
    const stage = s.stages[k];
    const subs = stage.substeps.map(_subHTML).join("");
    return `<li class="gen-step is-${stage.status}" data-key="${k}">
  <span class="gen-step-ic">${_stepIcon(k, stage.status, s.meta)}</span>
  <div class="gen-step-main"><div class="gen-step-label">${s.meta[k].label}</div>
    <ul class="gen-substeps">${subs}</ul></div>
</li>`;
  }).join("");
  const raw = st.events.map(_rawLineHTML).join("");
  return `<div class="gen" id="gen_${id}">
${_genTop(id, s)}
<div class="gen-track"><div class="gen-fill${s.done || s.error ? " is-static" : ""}" id="genFill_${id}" style="width:${s.pct}%"></div></div>
<div class="gen-now" id="genNow_${id}"><span class="gen-now-ic">${s.current.icon}</span><span class="gen-now-tx">${esc(s.current.text)}</span></div>
<ol class="gen-steps" id="genSteps_${id}">${steps}</ol>
<details class="gen-rawwrap"${_rawOpen[id] ? " open" : ""} id="genRawWrap_${id}" ontoggle="_rawOpen[${id}]=this.open"><summary>${ICON.layers} Подробный лог</summary><div class="gen-raw" id="genRaw_${id}">${raw}</div></details>
    </div>`;
}

// Incremental reconcile for smooth live animation (no full re-render flicker).
function _vpReconcile(id) {
  const area = document.getElementById(`progressArea_${id}`);
  if (!area) return;
  const st = progressLogs[id];
  if (!st) return;
  let root = document.getElementById(`gen_${id}`);
  // Fresh start (no events yet) — always (re)build from scratch so a new
  // run clears any leftover panel from a previous one.
  if (!root || !st.events.length) {
    area.innerHTML = _renderProgress(id);
    const r0 = document.getElementById(`genRaw_${id}`);
    if (r0) r0.scrollTop = r0.scrollHeight;
    return;
  }
  const s = _computeState(st);
  const fill = document.getElementById(`genFill_${id}`);
  if (fill) {
    fill.style.width = s.pct + "%";
    fill.classList.toggle("is-static", s.done || s.error);
  }
  const pctEl = document.getElementById(`genPct_${id}`);
  if (pctEl) pctEl.textContent = s.pct + "%";
  const orb = document.getElementById(`genOrb_${id}`);
  if (orb) {
    orb.className = "gen-orb " + (s.done ? "is-done" : s.error ? "is-error" : "is-run");
    orb.innerHTML = s.done ? ICON.check : s.error ? ICON.x : "";
  }
  if (s.done || s.error) {
    const cb = document.getElementById(`cancelVidBtn_${id}`);
    if (cb) cb.remove();
  }
  const now = document.getElementById(`genNow_${id}`);
  if (now) now.innerHTML = `<span class="gen-now-ic">${s.current.icon}</span><span class="gen-now-tx">${esc(s.current.text)}</span>`;

  const stepsEl = document.getElementById(`genSteps_${id}`);
  if (stepsEl) {
    s.order.forEach((k, ki) => {
      const stage = s.stages[k];
      let li = stepsEl.querySelector(`li[data-key="${k}"]`);
      if (!li) {
        li = document.createElement("li");
        li.dataset.key = k;
        li.className = "gen-step gen-enter is-" + stage.status;
        li.innerHTML = `<span class="gen-step-ic"></span><div class="gen-step-main"><div class="gen-step-label">${s.meta[k].label}</div><ul class="gen-substeps"></ul></div>`;
        let ref = null;
        for (let j = ki + 1; j < s.order.length; j++) {
          const c = stepsEl.querySelector(`li[data-key="${s.order[j]}"]`);
          if (c) { ref = c; break; }
        }
        stepsEl.insertBefore(li, ref);
      } else {
        li.className = "gen-step is-" + stage.status;
      }
      const icEl = li.querySelector(".gen-step-ic");
      if (icEl) icEl.innerHTML = _stepIcon(k, stage.status, s.meta);
      const ul = li.querySelector(".gen-substeps");
      // Publish substeps are recomputed each tick (live %/result) — rebuild.
      if (st.kind === "publish") {
        const html = stage.substeps.map(_subHTML).join("");
        if (ul.dataset.sig !== html) { ul.dataset.sig = html; ul.innerHTML = html; }
      } else {
        for (let i = ul.childElementCount; i < stage.substeps.length; i++) {
          ul.insertAdjacentHTML("beforeend", _subHTML(stage.substeps[i]));
        }
        Array.from(ul.children).forEach((el, i) => {
          const ss = stage.substeps[i];
          if (!ss) return;
          const cls = "gen-sub " + (ss.kind === "done" ? "is-done" : ss.kind === "error" ? "is-error" : ss._live ? "is-live" : "");
          if (el.className !== cls) {
            el.className = cls;
            const sic = el.querySelector(".gen-sub-ic");
            if (sic) sic.innerHTML = ss._live ? '<span class="gen-spin gen-spin-sm"></span>' : ss.icon;
          }
        });
      }
    });
  }

  const rawEl = document.getElementById(`genRaw_${id}`);
  if (rawEl) {
    for (let i = rawEl.childElementCount; i < st.events.length; i++) {
      rawEl.insertAdjacentHTML("beforeend", _rawLineHTML(st.events[i]));
    }
    rawEl.scrollTop = rawEl.scrollHeight;
  }
}

// Push a streamed event and update the UI. kind defaults to 'video'.
function _streamPush(id, type, message) {
  let st = progressLogs[id];
  if (!st || !st.kind) st = progressLogs[id] = { kind: "video", events: [] };
  st.events.push({ type, message: message || "" });
  _vpReconcile(id);
}


// ─── Generate video ────────────────────────────────────────────────────────
async function generateVideo(id, lang) {
  const area = document.getElementById(`progressArea_${id}`);
  if (!area) return;
  const ytqEl = document.getElementById(`ytq_${id}`);
  const ytQuery = ytqEl ? ytqEl.value.trim() : "";
  const incImgEl = document.getElementById(`incImg_${id}`);
  const includeImages = !!(incImgEl && incImgEl.checked);
  const ctaEl = document.getElementById(`cta_${id}`);
  const addCta = !!(ctaEl && ctaEl.checked);
  progressLogs[id] = { kind: "video", events: [] };
  _vpReconcile(id);

  if (activeSSE) {
    activeSSE.close();
    activeSSE = null;
  }

  try {
    const res = await fetch(`/api/posts/${id}/generate-video`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        lang,
        include_images: includeImages,
        add_cta: addCta,
        ...(ytQuery ? { yt_query: ytQuery } : {}),
      }),
    });
    const data = await res.json();
    if (data.error) {
      _streamPush(id, "error", `Error: ${data.error}`);
      if (res.status === 409) {
        const root = document.getElementById(`gen_${id}`);
        if (root) {
          const btn = document.createElement("button");
          btn.className = "btn btn-danger btn-sm";
          btn.style.marginTop = "10px";
          btn.innerHTML = ICON.refresh + " Сбросить и повторить";
          btn.onclick = async () => {
            btn.disabled = true;
            await fetch(`/api/posts/${id}/reset-task`, {
              method: "POST",
            });
            progressLogs[id] = { kind: "video", events: [] };
            generateVideo(id, lang);
          };
          root.appendChild(btn);
        }
      }
      return;
    }
  } catch (e) {
    _streamPush(id, "error", `Failed to start: ${e.message}`);
    return;
  }

  _bindVideoStream(id);
}

// Open (or re-open) the video-generation SSE stream for a post. Used both
// right after "Generate" and when reconnecting after a page reload — in the
// latter case `after` skips events already shown from task-status.
function _bindVideoStream(id, { after = 0 } = {}) {
  if (activeSSE) {
    activeSSE.close();
    activeSSE = null;
  }
  let taskDone = false;
  let finished = false;

  const finish = (withRefresh) => {
    if (finished) return;
    finished = true;
    if (activeSSE) {
      activeSSE.close();
      activeSSE = null;
    }
    const btn = document.getElementById(`cancelVidBtn_${id}`);
    if (btn) btn.remove();
    if (withRefresh) {
      toast("Video generation complete!", "success");
      // The DB write and the final event race by a few hundred ms; refresh a
      // couple of times so the card picks up the new video paths.
      const refresh = (n) => {
        refreshCard(id);
        if (n < 3) setTimeout(() => refresh(n + 1), 2000);
      };
      setTimeout(() => refresh(0), 800);
    }
  };

  const url = `/api/posts/${id}/video-stream` + (after ? `?after=${after}` : "");
  activeSSE = new EventSource(url);
  activeSSE.onmessage = (ev) => {
    let event;
    try {
      event = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (event.type === "heartbeat") return;
    if (event.message && event.type !== "video_ready" && event.type !== "closed") {
      _streamPush(id, event.type, event.message);
    }
    if (event.type === "done" || event.type === "video_ready") taskDone = true;
    if (event.type === "closed" || event.type === "done" || event.type === "video_ready") {
      finish(true);
    }
  };
  activeSSE.onerror = () => {
    if (taskDone) {
      finish(true);
    } else {
      _streamPush(id, "error", "Connection lost");
      finish(false);
    }
  };
  return activeSSE;
}

// ─── Cancel video generation ──────────────────────────────────────────────────
async function cancelVideo(id) {
  const btn = document.getElementById(`cancelVidBtn_${id}`);
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Cancelling…";
  }
  try {
    await fetch(`/api/posts/${id}/cancel-video`, { method: "POST" });
  } catch (e) {
    /* ignore */
  }
}

// ─── Reset YT skip counter ─────────────────────────────────────────────────────
async function resetYtSkip(id) {
  try {
    await fetch(`/api/posts/${id}/reset-yt-skip`, { method: "POST" });
    const badge = document.querySelector(`#card-${id} .yt-skip-badge`);
    if (badge) badge.textContent = "skip: 0";
    toast("YT skip reset to 0", "info");
  } catch (e) {
    toast(`Reset failed: ${e.message}`, "error");
  }
}

// ─── Publish to social ─────────────────────────────────────────────────────
async function publishTo(id, platform, btn) {
  const orig = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span>';

  progressLogs[id] = { kind: "publish", platform, events: [] };
  _vpReconcile(id);

  const restore = () => { btn.disabled = false; btn.innerHTML = orig; };

  try {
    const res = await fetch(`/api/posts/${id}/publish/${platform}`, {
      method: "POST",
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
  } catch (e) {
    _streamPush(id, "error", `Failed to start: ${e.message}`);
    restore();
    return;
  }

  _bindPubStream(id, restore);
}

// Open (or re-open) the publish SSE stream for a post and feed the engine.
function _bindPubStream(id, onEnd, { after = 0 } = {}) {
  const sse = new EventSource(`/api/posts/${id}/publish-stream` + (after ? `?after=${after}` : ""));
  let ended = false;
  const finish = (ok) => {
    if (ended) return;
    ended = true;
    sse.close();
    if (onEnd) onEnd();
    if (ok) {
      toast("Published!", "success");
      setTimeout(() => loadPosts(), 1500);
    }
  };
  sse.onmessage = (ev) => {
    let event;
    try {
      event = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (event.type === "heartbeat") return;
    if (event.message && event.type !== "closed") {
      _streamPush(id, event.type, event.message);
    }
    if (event.type === "done") finish(true);
    else if (event.type === "closed") finish(false);
  };
  sse.onerror = () => finish(false);
  return sse;
}

// ─── Toast ─────────────────────────────────────────────────────────────────
function toast(msg, type = "info", duration = 6000) {
  const wrap = document.getElementById("toastWrap");
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  const span = document.createElement("span");
  span.textContent = msg;
  el.appendChild(span);
  wrap.appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity 0.3s, transform 0.3s";
    el.style.opacity = "0";
    el.style.transform = "translateX(20px)";
    setTimeout(() => el.remove(), 300);
  }, duration);
}

// ─── Utilities ─────────────────────────────────────────────────────────────
function esc(s) {
  const d = document.createElement("div");
  d.textContent = s || "";
  return d.innerHTML;
}
function enc(s) {
  return encodeURIComponent(s || "");
}

async function markDone(id, btn) {
  if (!confirm("Remove this post from the feed?")) return;
  btn.disabled = true;
  btn.textContent = "Removing…";
  try {
    const res = await fetch(`/api/posts/${id}/mark-done`, {
      method: "POST",
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    const card = document.getElementById(`card-${id}`);
    if (card) {
      card.style.transition = "opacity 0.3s, transform 0.3s";
      card.style.opacity = "0";
      card.style.transform = "scale(0.97)";
      setTimeout(() => card.remove(), 300);
    }
  } catch (e) {
    toast(`Error: ${e.message}`, "error");
    btn.disabled = false;
    btn.innerHTML = ICON.check + " Done — remove";
  }
}

async function republishRu(id, btn) {
  if (!confirm("Republish RU text to @readitgames?")) return;
  btn.disabled = true;
  btn.textContent = "Sending…";
  try {
    const res = await fetch(`/api/posts/${id}/republish-ru`, {
      method: "POST",
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    toast(`Post #${id} sent to @readitgames`, "success");
    btn.innerHTML = ICON.check + " Sent to @readitgames";
  } catch (e) {
    toast(`Error: ${e.message}`, "error");
    btn.disabled = false;
    btn.innerHTML = ICON.repeat + " RU → @readitgames";
  }
}

async function republishEn(id, btn) {
  if (!confirm("Republish EN text to @playitgamesnews?")) return;
  btn.disabled = true;
  btn.textContent = "Sending…";
  try {
    const res = await fetch(`/api/posts/${id}/republish-en`, {
      method: "POST",
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    toast(`Post #${id} sent to @playitgamesnews`, "success");
    btn.innerHTML = ICON.check + " Sent to @playitgamesnews";
  } catch (e) {
    toast(`Error: ${e.message}`, "error");
    btn.disabled = false;
    btn.innerHTML = ICON.repeat + " EN → @playitgamesnews";
  }
}

async function deleteMedia(postId, kind, encPath, btn) {
  const path = decodeURIComponent(encPath);
  const label = kind === "image" ? "image" : "video";
  if (!confirm(`Remove this ${label} from post #${postId}?\nThe file will be deleted from disk.`)) return;
  btn.disabled = true;
  const item = btn.closest(".media-item");
  if (item) item.style.opacity = "0.4";
  try {
    const res = await fetch(`/api/posts/${postId}/media`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, path }),
    });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    toast(`${label} removed from post #${postId}`, "success");
    await loadPosts();
  } catch (e) {
    toast(`Error: ${e.message}`, "error");
    btn.disabled = false;
    if (item) item.style.opacity = "";
  }
}

async function redownloadMedia(id, btn) {
  if (!confirm("Re-scrape the article and re-download all its images and videos?\nExisting cached files for this post will be deleted and the short video will be cleared so it gets rebuilt.")) return;
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = "Downloading…";
  try {
    const res = await fetch(`/api/posts/${id}/redownload-media`, {
      method: "POST",
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    toast(`Post #${id}: ${data.images} image(s), ${data.videos} video(s) re-downloaded`, "success");
    btn.innerHTML = ICON.check + ` ${data.images} img / ${data.videos} vid`;
    setTimeout(() => loadPosts(), 800);
  } catch (e) {
    toast(`Error: ${e.message}`, "error");
    btn.disabled = false;
    btn.innerHTML = original;
  }
}

/* ── Lightbox ──────────────────────────────────────────────────── */
let _lbUrls = [],
  _lbIdx = 0;
const _galleryMap = {}; // postId -> [urls]
function openGallery(postId, idx) {
  _lbUrls = _galleryMap[postId] || [];
  _lbIdx = idx;
  if (!_lbUrls.length) return;
  _lbShow();
  document.addEventListener("keydown", _lbKey);
}
function _lbShow() {
  const lb = document.getElementById("lightbox");
  const img = document.getElementById("lb-img");
  const vid = document.getElementById("lb-vid");
  const url = _lbUrls[_lbIdx];
  const isVid = /\.(mp4|mov|m4v)(\?|$)/i.test(url);
  if (isVid) {
    img.style.display = "none";
    img.removeAttribute("src");
    vid.style.display = "";
    vid.src = url;
    vid.currentTime = 0;
    vid.play().catch(() => {});
  } else {
    vid.pause();
    vid.removeAttribute("src");
    vid.style.display = "none";
    img.style.display = "";
    img.src = url;
  }
  document.getElementById("lb-counter").textContent =
    _lbUrls.length > 1 ? `${_lbIdx + 1} / ${_lbUrls.length}` : "";
  document.getElementById("lb-prev").style.display =
    _lbUrls.length > 1 ? "" : "none";
  document.getElementById("lb-next").style.display =
    _lbUrls.length > 1 ? "" : "none";
  lb.classList.add("open");
  document.body.style.overflow = "hidden";
}
function closeLightbox() {
  const vid = document.getElementById("lb-vid");
  if (vid) {
    vid.pause();
    vid.removeAttribute("src");
  }
  document.getElementById("lightbox").classList.remove("open");
  document.body.style.overflow = "";
  document.removeEventListener("keydown", _lbKey);
}
function lbClose(e) {
  if (e.target === document.getElementById("lightbox")) closeLightbox();
}
function lbStep(dir) {
  _lbIdx = (_lbIdx + dir + _lbUrls.length) % _lbUrls.length;
  _lbShow();
}
function _lbKey(e) {
  if (e.key === "Escape") closeLightbox();
  else if (e.key === "ArrowRight") lbStep(1);
  else if (e.key === "ArrowLeft") lbStep(-1);
}
/* ─────────────────────────────────────────────────────────────── */

/** Allow safe Telegram HTML tags; escape everything else. */
const ALLOWED_TG = new Set([
  "b", "strong", "i", "em", "u", "s", "strike", "del", "code", "pre",
]);
function sanitizeTg(html) {
  const saved = [];
  let s = html;
  s = s.replace(
    /<(\/?)([a-zA-Z][a-zA-Z0-9]*)([^>]*)>/g,
    (match, slash, tag) => {
      if (ALLOWED_TG.has(tag.toLowerCase())) {
        const idx = saved.length;
        saved.push(match);
        return `\x00${idx}\x00`;
      }
      return "";
    },
  );
  const d = document.createElement("div");
  d.textContent = s;
  s = d.innerHTML;
  s = s.replace(/\x00(\d+)\x00/g, (_, i) => saved[+i]);
  return s;
}

// ─── Manual post modal ─────────────────────────────────────────────────────
function openManualModal() {
  const m = document.getElementById("manualModal");
  m.classList.add("open");
  document.getElementById("mfTitle").focus();
}

function closeManualModal() {
  document.getElementById("manualModal").classList.remove("open");
}

function manualBackdrop(ev) {
  if (ev.target.id === "manualModal") closeManualModal();
}

function manualFilePicked() {
  const input = document.getElementById("mfFile");
  const drop = document.getElementById("mfFileDrop");
  const label = document.getElementById("mfFileLabel");
  const yt = document.getElementById("mfYoutube");
  if (input.files && input.files.length) {
    const f = input.files[0];
    const mb = (f.size / (1024 * 1024)).toFixed(1);
    label.textContent = `${f.name} · ${mb} MB`;
    drop.classList.add("has-file");
    // A file and a URL are mutually exclusive — file wins.
    if (yt) yt.value = "";
  } else {
    label.textContent = "Click to choose a video file (mp4, mov, mkv, webm…)";
    drop.classList.remove("has-file");
  }
}

function manualImagesPicked() {
  const input = document.getElementById("mfImages");
  const drop = document.getElementById("mfImageDrop");
  const label = document.getElementById("mfImageLabel");
  if (input.files && input.files.length) {
    if (input.files.length === 1) {
      const f = input.files[0];
      const mb = (f.size / (1024 * 1024)).toFixed(1);
      label.textContent = `${f.name} · ${mb} MB`;
    } else {
      label.textContent = `${input.files.length} pictures selected`;
    }
    drop.classList.add("has-file");
  } else {
    label.textContent = "Click to choose picture(s) (jpg, png, webp…)";
    drop.classList.remove("has-file");
  }
}

async function submitManualPost() {
  const title = document.getElementById("mfTitle").value.trim();
  const body = document.getElementById("mfBody").value.trim();
  const youtube = document.getElementById("mfYoutube").value.trim();
  const lang =
    document.querySelector('#mfLang input[name="mflang"]:checked')?.value || "both";
  const fileInput = document.getElementById("mfFile");
  const file = fileInput.files && fileInput.files[0];
  const imagesInput = document.getElementById("mfImages");
  const images = imagesInput.files ? Array.from(imagesInput.files) : [];

  if (!title) {
    toast("Please enter a title", "error");
    return;
  }
  if (!body) {
    toast("Please paste the article text", "error");
    return;
  }

  const submitBtn = document.getElementById("mfSubmit");
  submitBtn.disabled = true;
  submitBtn.textContent = "Creating…";

  try {
    const fd = new FormData();
    fd.append("title", title);
    fd.append("body", body);
    fd.append("lang", lang);
    if (youtube) fd.append("youtube_url", youtube);
    if (file) fd.append("video", file);
    images.forEach((img) => fd.append("images", img));

    const res = await fetch("/api/posts/manual", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok || data.error) {
      toast(data.error || `HTTP ${res.status}`, "error");
      return;
    }
    toast("Post created — generating video…", "success");
    closeManualModal();
    // Reset the form for next time.
    document.getElementById("mfTitle").value = "";
    document.getElementById("mfBody").value = "";
    document.getElementById("mfYoutube").value = "";
    fileInput.value = "";
    manualFilePicked();
    imagesInput.value = "";
    manualImagesPicked();
    // Jump to the active feed and let the card pick up the running task.
    currentPage = 1;
    await loadPosts(true);
    _reconnectActiveTasks();
  } catch (e) {
    toast(`Failed: ${e.message}`, "error");
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Generate video";
  }
}

async function createCareerPost() {
  const name = (prompt("Fighter full name (Latin), e.g. Islam Makhachev") || "").trim();
  if (!name) return;
  const btn = document.getElementById("careerBtn");
  btn.disabled = true;
  toast(`Collecting verified facts for ${name}…`, "success");
  try {
    const res = await fetch("/api/posts/career", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fighter: name, lang: "both" }),
    });
    const data = await res.json();
    if (!res.ok || data.error) {
      toast(data.error || `HTTP ${res.status}`, "error");
      return;
    }
    toast(`${data.facts} facts found — generating video…`, "success");
    currentPage = 1;
    await loadPosts(true);
    _reconnectActiveTasks();
  } catch (e) {
    toast(`Failed: ${e.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

// ─── Text-to-speech modal ────────────────────────────────────────────────
let _ttsVoicesData = null;

async function loadTtsVoices() {
  if (_ttsVoicesData) return _ttsVoicesData;
  try {
    const res = await fetch("/api/tts/voices");
    _ttsVoicesData = await res.json();
  } catch (e) {
    _ttsVoicesData = { voices: [], default_en: "", default_ru: "" };
  }
  return _ttsVoicesData;
}

const _TTS_GENDER = { female: "♀ Female", male: "♂ Male" };

let _ttsPreviewAudio = null;

function _ttsStopPreview(btn) {
  if (_ttsPreviewAudio) {
    _ttsPreviewAudio.pause();
    _ttsPreviewAudio = null;
  }
  if (btn) {
    btn.disabled = false;
    btn.textContent = "▶ Preview";
  }
}

async function previewTtsVoice() {
  const btn = document.getElementById("ttsPreview");
  if (_ttsPreviewAudio) {
    _ttsStopPreview(btn);
    return;
  }
  const voice = document.getElementById("ttsVoice").value;
  const lang = document.querySelector('#ttsLang input[name="ttslang"]:checked')?.value || "en";
  if (!voice) return;

  btn.disabled = true;
  btn.textContent = "Loading…";
  try {
    // Samples are generated on first request and cached server-side, so fetch fully before playing.
    const res = await fetch(`/api/tts/sample?voice=${enc(voice)}&lang=${enc(lang)}`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || `HTTP ${res.status}`);
    }
    const url = URL.createObjectURL(await res.blob());
    const audio = new Audio(url);
    _ttsPreviewAudio = audio;
    const done = () => {
      URL.revokeObjectURL(url);
      if (_ttsPreviewAudio === audio) _ttsStopPreview(btn);
    };
    audio.addEventListener("ended", done);
    audio.addEventListener("error", done);
    btn.disabled = false;
    btn.textContent = "■ Stop";
    await audio.play();
  } catch (e) {
    _ttsStopPreview(btn);
    toast(`Preview failed: ${e.message}`, "error");
  }
}

function _ttsApplyDefaultVoice() {
  const lang = document.querySelector('#ttsLang input[name="ttslang"]:checked')?.value || "en";
  const sel = document.getElementById("ttsVoice");
  const def = lang === "ru" ? _ttsVoicesData?.default_ru : _ttsVoicesData?.default_en;
  if (def && sel.querySelector(`option[value="${def}"]`)) sel.value = def;
}

async function openTtsModal() {
  const data = await loadTtsVoices();
  const sel = document.getElementById("ttsVoice");
  if (!sel.options.length) {
    sel.innerHTML = data.voices
      .map((v) => `<option value="${escA(v.name)}">${escA(v.name)} — ${_TTS_GENDER[v.gender] || v.gender}, ${escA(v.style)}</option>`)
      .join("");
    document
      .querySelectorAll('#ttsLang input[name="ttslang"]')
      .forEach((el) => el.addEventListener("change", _ttsApplyDefaultVoice));
    sel.addEventListener("change", () => _ttsStopPreview(document.getElementById("ttsPreview")));
  }
  _ttsApplyDefaultVoice();
  document.getElementById("ttsResultWrap").style.display = "none";
  document.getElementById("ttsModal").classList.add("open");
  document.getElementById("ttsText").focus();
}

function closeTtsModal() {
  _ttsStopPreview(document.getElementById("ttsPreview"));
  document.getElementById("ttsModal").classList.remove("open");
}

function ttsBackdrop(ev) {
  if (ev.target.id === "ttsModal") closeTtsModal();
}

async function submitTts() {
  const text = document.getElementById("ttsText").value.trim();
  const lang = document.querySelector('#ttsLang input[name="ttslang"]:checked')?.value || "en";
  const voice = document.getElementById("ttsVoice").value;

  if (!text) {
    toast("Please enter some text", "error");
    return;
  }

  const submitBtn = document.getElementById("ttsSubmit");
  submitBtn.disabled = true;
  submitBtn.textContent = "Generating…";
  try {
    const res = await fetch("/api/tts/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, lang, voice }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Generation failed");

    const url = "/api/media?path=" + enc(data.audio_path);
    const audio = document.getElementById("ttsAudio");
    audio.src = url;
    const dl = document.getElementById("ttsDownload");
    dl.href = url;
    document.getElementById("ttsResultWrap").style.display = "block";
    toast("Voice generated", "success");
  } catch (e) {
    toast(`Failed: ${e.message}`, "error");
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Generate voice";
  }
}

// ─── Footage review ────────────────────────────────────────────────────────
let currentView = "posts";
const FV = { page: 1, q: "", flagged: false, timer: null };
const FV_PER_PAGE = 12;

function escA(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/"/g, "&quot;")
    .replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function switchView(view) {
  currentView = view;
  const isPosts = view === "posts";
  document.getElementById("tabPosts").classList.toggle("active", isPosts);
  document.getElementById("tabFootage").classList.toggle("active", !isPosts);
  document.getElementById("feed").style.display = isPosts ? "" : "none";
  document.getElementById("postsHeaderRight").style.display = isPosts ? "" : "none";
  document.getElementById("footageView").style.display = isPosts ? "none" : "";
  if (isPosts) {
    renderProjectTabs();
    renderPagination();
  } else {
    document.getElementById("projectTabs").style.display = "none";
    document.getElementById("pagination").style.display = "none";
    loadFootage();
  }
}

async function loadFootage(spin, statsOnly) {
  const params = new URLSearchParams({
    page: FV.page, per_page: FV_PER_PAGE, q: FV.q, flagged: FV.flagged ? "1" : "0",
  });
  try {
    const res = await fetch(`/api/footage/review?${params}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (statsOnly) return fvUpdateStats(data);
    if (data.page > data.pages) { FV.page = data.pages; return loadFootage(); }
    renderFootage(data);
  } catch (e) {
    console.error("loadFootage error:", e);
    toast(`Failed to load footage: ${e.message}`, "error");
  }
}

function fvTagsInput(name, values, listId, placeholder) {
  const chips = (values || []).map(fvChipHtml).join("");
  return `<div class="tags-box" data-tags="${name}">${chips}<input type="text" list="${listId}" placeholder="${placeholder}" data-on-keydown="fvTagKey" data-args-keydown="${A(EV, EL)}" data-on-change="fvTagCommit" data-args-change="${A(EL)}" data-on-blur="fvTagCommit" data-args-blur="${A(EL)}" /></div>`;
}
function fvChipHtml(v) {
  return `<span class="tag-chip" data-v="${escA(v)}">${esc(v)}<button type="button" title="Remove" data-action="removeChip" data-args="${A(EL)}">×</button></span>`;
}
function fvTagCommit(input) {
  const box = input.parentNode;
  const have = new Set([...box.querySelectorAll(".tag-chip")].map((c) => c.dataset.v.toLowerCase()));
  for (const part of input.value.split(",")) {
    const v = part.trim();
    if (v && !have.has(v.toLowerCase())) {
      input.insertAdjacentHTML("beforebegin", fvChipHtml(v));
      have.add(v.toLowerCase());
    }
  }
  input.value = "";
}
function fvTagKey(e, input) {
  if (e.key === "Enter" || e.key === ",") {
    e.preventDefault();
    fvTagCommit(input);
  } else if (e.key === "Backspace" && !input.value) {
    const last = input.parentNode.querySelectorAll(".tag-chip");
    if (last.length) last[last.length - 1].remove();
  }
}
function fvGetTags(card, name) {
  const box = card.querySelector(`[data-tags="${name}"]`);
  fvTagCommit(box.querySelector("input"));
  return [...box.querySelectorAll(".tag-chip")].map((c) => c.dataset.v);
}

function fvCardHtml(r) {
  const warn = (r.needs_review || []).length
    ? `<div class="fwarn">⚠ ${esc(r.needs_review.join("; "))}</div>` : "";
  const meta = [r.id, r.upload_date, r.indexed_at ? `indexed ${r.indexed_at.slice(0, 10)}` : "",
    r.duration ? `${Math.round(r.duration)}s` : "", r.file]
    .filter(Boolean).map(esc).join(" · ");
  return `<div class="fcard" data-id="${escA(r.id)}">
    <div class="fvideo">${r.missing
      ? `<div class="fmissing">Video file is missing on disk.<br>Delete this entry or re-download the clip.</div>`
      : `<video src="/api/media?path=${enc(r.media_path)}" controls preload="metadata" muted loop playsinline data-on-loadedmetadata="fvVideoReady" data-args-loadedmetadata="${A(EL)}" data-on-error="fvVideoError" data-args-error="${A(EL)}"></video>
      <div class="ftrim">
        <div class="ftrim-row">
          <input type="number" min="0" step="0.1" data-f="trim-start" placeholder="Start, s" />
          <button class="btn btn-outline btn-sm" type="button" title="Set start to current playback position" data-action="fvSetTrim" data-args="${A(EL, 'start')}">⇤ Here</button>
        </div>
        <div class="ftrim-row">
          <input type="number" min="0" step="0.1" data-f="trim-end" placeholder="End, s" />
          <button class="btn btn-outline btn-sm" type="button" title="Set end to current playback position" data-action="fvSetTrim" data-args="${A(EL, 'end')}">Here ⇥</button>
        </div>
        <button class="btn btn-outline" type="button" data-action="fvTrim" data-args="${A(EL)}">✂ Trim clip</button>
      </div>`}
    </div>
    <div class="fform">
      <div><div class="ftitle">${esc(r.title) || "(no title)"}</div><div class="fmeta">${meta}</div></div>
      ${warn}
      <div class="field"><label>Fighters</label>${fvTagsInput("fighter", r.fighter, "fvFighters", "Add fighter (Enter)")}</div>
      <div class="field"><label>Actions</label>${fvTagsInput("action", r.action, "fvActions", "Add action (Enter)")}</div>
      <div class="field"><label>Event</label><input type="text" data-f="event" value="${escA(r.event)}" placeholder="e.g. UFC 324" /></div>
      <div class="field"><label>Description</label><textarea data-f="description">${esc(r.description)}</textarea></div>
      <div class="fv-actions">
        <button class="btn btn-success" data-action="fvSave" data-args="${A(EL)}">${ICON.check} Save &amp; mark checked</button>
        <button class="btn btn-danger" data-action="fvDelete" data-args="${A(EL)}">Delete clip</button>
      </div>
    </div>
  </div>`;
}

function fvUpdateStats(data) {
  document.getElementById("fvStats").textContent =
    `${data.pending} unchecked (${data.flagged} suspicious) · ${data.reviewed} checked · ${data.all} total` +
    (data.total !== data.pending ? ` · ${data.total} match filter` : "");
  const badge = document.getElementById("footageTabCount");
  badge.textContent = data.pending;
  badge.style.display = data.pending ? "" : "none";
}

function renderFootage(data) {
  const list = document.getElementById("fvList");
  document.getElementById("fvFighters").innerHTML = data.fighters.map((f) => `<option value="${escA(f)}">`).join("");
  document.getElementById("fvActions").innerHTML = data.actions.map((a) => `<option value="${escA(a)}">`).join("");
  fvUpdateStats(data);
  list.innerHTML = data.items.length
    ? data.items.map(fvCardHtml).join("")
    : `<div class="empty-state"><div class="empty-icon">${ICON.check}</div><div class="empty-title">Nothing to review</div><div>All matching clips are checked.</div></div>`;
  document.getElementById("footageView").scrollTop = 0;
  fvRenderPagination(data);
}

function fvRenderPagination(data) {
  const el = document.getElementById("fvPagination");
  if (data.pages <= 1) { el.style.display = "none"; return; }
  el.style.display = "flex";
  const p = data.page, t = data.pages;
  el.innerHTML =
    `<button class="pg-btn" data-action="fvGoPage" data-args="${A(p - 1)}" ${p === 1 ? "disabled" : ""}>‹</button>` +
    `<span class="pg-info">${p} / ${t}</span>` +
    `<button class="pg-btn" data-action="fvGoPage" data-args="${A(p + 1)}" ${p === t ? "disabled" : ""}>›</button>`;
}
function fvGoPage(n) { FV.page = n; loadFootage(); }
function fvSetFlagged(v) { FV.flagged = v; FV.page = 1; loadFootage(); }
function fvSearchInput() {
  clearTimeout(FV.timer);
  FV.timer = setTimeout(() => {
    FV.q = document.getElementById("fvSearch").value.trim();
    FV.page = 1;
    loadFootage();
  }, 300);
}

async function fvSave(btn) {
  const card = btn.closest(".fcard");
  const id = card.dataset.id;
  const payload = {
    fighter: fvGetTags(card, "fighter"),
    action: fvGetTags(card, "action"),
    event: card.querySelector('[data-f="event"]').value,
    description: card.querySelector('[data-f="description"]').value,
  };
  card.classList.add("busy");
  try {
    const res = await fetch(`/api/footage/${encodeURIComponent(id)}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    toast(data.changed ? "Tags updated and clip marked as checked" : "Clip marked as checked", "success", 2500);
    fvAfterRemove(card);
  } catch (e) {
    card.classList.remove("busy");
    toast(`Failed: ${e.message}`, "error");
  }
}

function fvVideoError(video) {
  const box = video.closest(".fvideo");
  box.innerHTML = `<div class="fmissing">Could not load the video.<br>The file may be missing or corrupted.</div>`;
}

function fvVideoReady(video) {
  const card = video.closest(".fcard");
  const s = card.querySelector('[data-f="trim-start"]');
  const e = card.querySelector('[data-f="trim-end"]');
  if (!s.value) s.value = "0";
  if (!e.value && isFinite(video.duration)) e.value = video.duration.toFixed(1);
}

function fvSetTrim(btn, which) {
  const card = btn.closest(".fcard");
  const t = card.querySelector("video").currentTime.toFixed(1);
  card.querySelector(`[data-f="trim-${which}"]`).value = t;
}

async function fvTrim(btn) {
  const card = btn.closest(".fcard");
  const video = card.querySelector("video");
  const start = parseFloat(card.querySelector('[data-f="trim-start"]').value);
  const end = parseFloat(card.querySelector('[data-f="trim-end"]').value);
  if (!isFinite(start) || !isFinite(end) || end - start < 0.5) {
    toast("Set a valid start/end (at least 0.5s apart)", "error");
    return;
  }
  if (!confirm(`Trim this clip to ${start}s – ${end}s? The original file will be overwritten.`)) return;
  card.classList.add("busy");
  try {
    const res = await fetch(`/api/footage/${encodeURIComponent(card.dataset.id)}/trim`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ start, end }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    toast(`Clip trimmed to ${data.duration}s`, "success", 2500);
    // Reload the (now shorter) file and reset the trim fields
    card.querySelector('[data-f="trim-start"]').value = "";
    card.querySelector('[data-f="trim-end"]').value = "";
    const base = video.getAttribute("src").split("&_=")[0];
    video.src = `${base}&_=${Date.now()}`;
    video.load();
  } catch (e) {
    toast(`Trim failed: ${e.message}`, "error");
  } finally {
    card.classList.remove("busy");
  }
}

async function fvDelete(btn) {
  const card = btn.closest(".fcard");
  if (!confirm("Delete this clip from the footage database (file + index entry)?")) return;
  card.classList.add("busy");
  try {
    const res = await fetch(`/api/footage/${encodeURIComponent(card.dataset.id)}`, { method: "DELETE" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    toast("Clip deleted", "success", 2500);
    fvAfterRemove(card);
  } catch (e) {
    card.classList.remove("busy");
    toast(`Failed: ${e.message}`, "error");
  }
}

function fvAfterRemove(card) {
  card.remove();
  if (document.querySelector("#fvList .fcard")) loadFootage(false, true);
  else loadFootage();
}

// ─── Init ──────────────────────────────────────────────────────────────────
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && document.getElementById("manualModal").classList.contains("open")) {
    closeManualModal();
  }
  if (e.key === "Escape" && document.getElementById("ttsModal").classList.contains("open")) {
    closeTtsModal();
  }
});
loadProjects();
loadPosts().then(() => _reconnectActiveTasks());
setInterval(loadPosts, 60_000);

// ─── Reconnect active tasks after page reload ──────────────────────────────
async function _reconnectActiveTasks() {
  for (const p of posts) {
    try {
      const res = await fetch(`/api/posts/${p.id}/task-status`);
      const data = await res.json();
      if (data.running || data.logs.length) {
        const events = data.logs.map((e) => ({ type: e.type, message: e.message }));
        progressLogs[p.id] = { kind: "video", events };
        delete _cardHashes[p.id];
        const cardEl = document.getElementById(`card-${p.id}`);
        if (cardEl) {
          _cardHashes[p.id] = _cardFingerprint(p);
          cardEl.outerHTML = renderCard(p);
        }
        if (data.running) _bindVideoStream(p.id, { after: data.last_event_id || 0 });
        continue;
      }
      // No video task — check for an active publish task.
      const pres = await fetch(`/api/posts/${p.id}/publish-status`);
      const pdata = await pres.json();
      if (pdata.running || pdata.logs.length) {
        const events = pdata.logs.map((e) => ({ type: e.type, message: e.message }));
        progressLogs[p.id] = { kind: "publish", platform: _detectPubPlatform(events), events };
        delete _cardHashes[p.id];
        const cardEl = document.getElementById(`card-${p.id}`);
        if (cardEl) {
          _cardHashes[p.id] = _cardFingerprint(p);
          cardEl.outerHTML = renderCard(p);
        }
        if (pdata.running) _bindPubStream(p.id, null, { after: pdata.last_event_id || 0 });
      }
    } catch (e) {
      /* ignore */
    }
  }
}
