/* =============================================================================
   SOCIAL ATLAS — 프론트엔드 로직
   크롤 제어 · 실시간 그래프 동기화 · 이웃 하이라이트 · 노드 확장 · 내보내기
   ========================================================================== */
"use strict";

const $ = (sel) => document.querySelector(sel);

// ----- fcose 레이아웃 등록 (실패 시 내장 cose 로 폴백) ------------------------
let LAYOUT_NAME = "cose";
try {
  if (window.cytoscapeFcose) {
    cytoscape.use(window.cytoscapeFcose);
    LAYOUT_NAME = "fcose";
  }
} catch (e) { /* 폴백 유지 */ }

let HAS_DAGRE = false;
try {
  if (window.cytoscapeDagre) { cytoscape.use(window.cytoscapeDagre); HAS_DAGRE = true; }
} catch (e) { /* breadthfirst 로 폴백 */ }

// 커뮤니티(클러스터) 색상 팔레트 — 절제된 톤
const COMM_PALETTE = [
  "#E4002B", "#2F6F9F", "#C98A2B", "#4E8C57", "#8E5BA8",
  "#3F8F8B", "#B5563F", "#637088", "#A8902B", "#7A4DA8",
  "#1F8A70", "#9C4368",
];

// ----- 색상 (styles.css 와 동기) ---------------------------------------------
const C = {
  ink: "#15151A", ink3: "#8C8C93", dot: "#E4002B",
  line: "#E6E2D8", paper: "#F3F1EB",
};

// ----- 상태 ------------------------------------------------------------------
const state = {
  seeds: [],
  direction: "both",
  depth: 1,
  jobId: null,
  poll: null,
  lastVersion: -1,
  selectedId: null,
  firstLayout: true,
  addedSinceLayout: 0,
  view: "map",            // map | tree | flow | list
  communityMode: false,
  mutualMode: false,
  analytics: { communities: 0, mutualPairs: 0 },
  sort: { key: "degree", dir: -1 },
};

// ----- Cytoscape 초기화 ------------------------------------------------------
const cy = cytoscape({
  container: $("#cy"),
  minZoom: 0.08,
  maxZoom: 3.2,
  wheelSensitivity: 0.25,
  pixelRatio: 2,
  style: [
    {
      selector: "node",
      style: {
        "background-color": C.ink,
        width: "data(size)", height: "data(size)",
        label: "data(handle)",
        "font-family": "Pretendard, sans-serif",
        "font-size": 10, "font-weight": 600,
        color: C.ink,
        "text-valign": "bottom", "text-halign": "center", "text-margin-y": 5,
        "text-opacity": 0,
        "text-background-color": "#F3F1EB", "text-background-opacity": 0.85,
        "text-background-padding": 2,
        "border-width": 0,
        "transition-property": "background-color, opacity, border-width, width, height",
        "transition-duration": "0.25s",
      },
    },
    { selector: "node[depth >= 2]", style: { "background-color": C.ink3 } },
    { selector: "node[seed = 1]", style: { "background-color": C.dot } },
    // 커뮤니티 모드: 프로필 사진 + 그룹 색 테두리 (아바타 없으면 그룹 색으로 채움)
    {
      selector: "node.commMode",
      style: {
        "background-image": "data(avatar)",
        "background-fit": "cover",
        "background-color": "data(commColor)",
        "background-image-crossorigin": "anonymous",
        "border-width": 4,
        "border-color": "data(commColor)",
        "border-opacity": 1,
      },
    },
    { selector: "node.commMode[seed = 1]", style: { "border-width": 5, "border-color": C.dot } },
    {
      selector: "edge",
      style: {
        width: 1,
        "line-color": "#D8D4C9",
        "curve-style": "bezier",
        "target-arrow-shape": "triangle",
        "target-arrow-color": "#CFCBC0",
        "arrow-scale": 0.65,
        opacity: 0.55,
        "transition-property": "line-color, opacity, width",
        "transition-duration": "0.25s",
      },
    },
    // 상호 팔로우(맞팔) 엣지
    { selector: "edge.mutual", style: { "line-color": C.ink, "target-arrow-color": C.ink, width: 1.8, opacity: 0.9 } },
    // 시드/선택/하이라이트 라벨 표시
    { selector: "node[seed = 1], node.hl, node:selected", style: { "text-opacity": 1 } },
    // 강조
    {
      selector: "node.hl",
      style: { "border-width": 2, "border-color": C.dot, "z-index": 20 },
    },
    { selector: "node:selected", style: { "border-width": 3, "border-color": C.dot } },
    { selector: "edge.hl", style: { "line-color": C.dot, "target-arrow-color": C.dot, opacity: 0.95, width: 1.6, "z-index": 20 } },
    // 흐리게
    { selector: ".faded", style: { opacity: 0.1, "text-opacity": 0 } },
    // 필터로 숨김
    { selector: ".hidden-el", style: { display: "none" } },
  ],
  elements: [],
});

// ----- 크기 계산 -------------------------------------------------------------
function sizeFor(degree, maxDeg, seed) {
  const base = 15 + (Math.sqrt(degree) / Math.sqrt(Math.max(maxDeg, 1))) * 34;
  return Math.round(Math.min(seed ? base + 8 : base, 56));
}

function nodeData(n) {
  return {
    id: n.id,
    handle: "@" + (n.username || n.id),
    name: n.name || n.username || n.id,
    avatar: n.avatar || "",
    degree: n.degree || 0,
    depth: n.depth || 0,
    seed: n.seed ? 1 : 0,
    size: 16,
    raw: n,
  };
}

// ----- 그래프 동기화 ---------------------------------------------------------
function syncGraph(data) {
  let added = 0;
  cy.batch(() => {
    data.nodes.forEach((n) => {
      const el = cy.getElementById(n.id);
      if (el.empty()) { cy.add({ group: "nodes", data: nodeData(n) }); added++; }
      else { const d = nodeData(n); d.size = el.data("size"); el.data(d); }
    });
    data.edges.forEach((e) => {
      const id = `e_${e.source}_${e.target}`;
      if (cy.getElementById(id).empty() &&
          !cy.getElementById(e.source).empty() &&
          !cy.getElementById(e.target).empty()) {
        cy.add({ group: "edges", data: { id, source: e.source, target: e.target } });
      }
    });
    const maxDeg = cy.nodes().reduce((m, x) => Math.max(m, x.data("degree") || 0), 1);
    cy.nodes().forEach((x) => x.data("size", sizeFor(x.data("degree") || 0, maxDeg, x.data("seed"))));
  });
  state.addedSinceLayout += added;
  return added;
}

let layoutRef = null;
function runLayout(force) {
  if (cy.nodes().length === 0) return;
  if (state.view === "list") return;
  if (!force && state.addedSinceLayout === 0) return;
  if (layoutRef) { try { layoutRef.stop(); } catch (e) {} }
  let opts;
  if (state.view === "tree") {
    opts = {
      name: "breadthfirst", directed: false, roots: cy.nodes("[seed = 1]"),
      spacingFactor: 1.15, animate: true, animationDuration: 600, padding: 40,
      circle: false, grid: false,
    };
  } else if (state.view === "flow") {
    opts = HAS_DAGRE
      ? { name: "dagre", rankDir: "TB", nodeSep: 26, edgeSep: 8, rankSep: 65,
          animate: true, animationDuration: 600, padding: 40 }
      : { name: "breadthfirst", directed: true, roots: cy.nodes("[seed = 1]"),
          spacingFactor: 1.2, animate: true, animationDuration: 600, padding: 40 };
  } else {
    opts = LAYOUT_NAME === "fcose"
      ? { name: "fcose", animate: true, animationDuration: 650, randomize: state.firstLayout,
          nodeRepulsion: 7000, idealEdgeLength: 95, gravity: 0.3, gravityRange: 3.5,
          packComponents: true, nodeSeparation: 80, numIter: 2500 }
      : { name: "cose", animate: true, animationDuration: 650, nodeRepulsion: 9000, idealEdgeLength: 95 };
    state.firstLayout = false;
  }
  layoutRef = cy.layout(opts);
  layoutRef.run();
  state.addedSinceLayout = 0;
}

// ----- 연관성 분석: 중심성 · 커뮤니티 · 상호 팔로우 --------------------------
function recomputeAnalytics() {
  const nodes = cy.nodes();
  const edges = cy.edges();
  if (nodes.length === 0) { state.analytics = { communities: 0, mutualPairs: 0 }; return; }

  // 1) 방향 차수 (in = 맵 내 팔로워, out = 맵 내 팔로잉)
  const indeg = {}, outdeg = {};
  nodes.forEach((n) => { indeg[n.id()] = 0; outdeg[n.id()] = 0; });
  const eset = new Set();
  edges.forEach((e) => {
    const s = e.data("source"), t = e.data("target");
    outdeg[s]++; indeg[t]++; eset.add(s + ">" + t);
  });

  // 2) 상호 팔로우(맞팔) 판정
  let mutualPairs = 0;
  const mutualCount = {};
  nodes.forEach((n) => (mutualCount[n.id()] = 0));
  edges.forEach((e) => {
    const s = e.data("source"), t = e.data("target");
    const mutual = eset.has(t + ">" + s);
    e.toggleClass("mutual", mutual);
    if (mutual) { mutualCount[s]++; if (s < t) mutualPairs++; }
  });

  // 3) 커뮤니티 탐지 (라벨 전파)
  const { comm, count } = labelPropagation(nodes, edges);

  cy.batch(() => {
    nodes.forEach((n) => {
      const id = n.id();
      n.data("indeg", indeg[id]);
      n.data("outdeg", outdeg[id]);
      n.data("mutual", mutualCount[id]);
      n.data("community", comm[id]);
      n.data("commColor", COMM_PALETTE[comm[id] % COMM_PALETTE.length]);
    });
  });

  // 4) 커뮤니티 간 연결(엮임) 분석
  const sizes = {}, repDeg = {}, repNode = {}, internal = {}, external = {};
  for (let c = 0; c < count; c++) { sizes[c] = 0; internal[c] = 0; external[c] = 0; }
  nodes.forEach((n) => {
    const c = comm[n.id()];
    sizes[c]++;
    const d = n.data("degree") || 0;
    if (repNode[c] === undefined || d > repDeg[c]) { repDeg[c] = d; repNode[c] = n; }
  });
  const pairCount = {};
  edges.forEach((e) => {
    const ca = comm[e.data("source")], cb = comm[e.data("target")];
    if (ca === cb) { internal[ca]++; }
    else {
      external[ca]++; external[cb]++;
      const k = Math.min(ca, cb) + "_" + Math.max(ca, cb);
      pairCount[k] = (pairCount[k] || 0) + 1;
    }
  });
  const reps = {};
  Object.keys(repNode).forEach((c) => {
    const r = repNode[c].data("raw") || {};
    reps[c] = { name: r.name || r.username || repNode[c].id(), username: r.username || "", avatar: r.avatar || "" };
  });
  const pairs = Object.keys(pairCount).map((k) => {
    const [a, b] = k.split("_").map(Number);
    return { a, b, count: pairCount[k] };
  }).sort((x, y) => y.count - x.count);
  const summary = [];
  for (let c = 0; c < count; c++) {
    let tp = -1, tpc = 0;
    pairs.forEach((p) => {
      if (p.a === c || p.b === c) {
        const other = p.a === c ? p.b : p.a;
        if (p.count > tpc) { tpc = p.count; tp = other; }
      }
    });
    summary.push({ id: c, size: sizes[c] || 0, internal: internal[c] || 0, external: external[c] || 0, topPartner: tp, topPartnerCount: tpc });
  }
  summary.sort((a, b) => b.external - a.external);
  const crossTotal = pairs.reduce((s, p) => s + p.count, 0);

  state.analytics = { communities: count, mutualPairs, reps, pairs, summary, crossTotal };
  if (state.communityMode) cy.nodes().addClass("commMode");
  if (state.mutualMode) applyMutualMode(true);
  updateLegendCommunities();
  if (state.view === "list") renderList();
}

// 라벨 전파 커뮤니티 탐지 (무방향, 결정론적 타이브레이크)
function labelPropagation(nodes, edges) {
  const adj = {};
  nodes.forEach((n) => (adj[n.id()] = []));
  edges.forEach((e) => {
    const s = e.data("source"), t = e.data("target");
    if (adj[s]) adj[s].push(t);
    if (adj[t]) adj[t].push(s);
  });
  const ids = nodes.map((n) => n.id()).sort();
  const label = {};
  ids.forEach((id) => (label[id] = id));

  for (let it = 0; it < 12; it++) {
    let changed = false;
    for (const id of ids) {
      const cnt = {};
      for (const nb of adj[id]) cnt[label[nb]] = (cnt[label[nb]] || 0) + 1;
      const keys = Object.keys(cnt);
      if (keys.length === 0) continue;
      let best = label[id], bestC = -1;
      for (const l of keys) {
        if (cnt[l] > bestC || (cnt[l] === bestC && l < best)) { best = l; bestC = cnt[l]; }
      }
      if (best !== label[id]) { label[id] = best; changed = true; }
    }
    if (!changed) break;
  }

  // 0..k 로 재번호 (큰 그룹부터)
  const sizes = {};
  ids.forEach((id) => (sizes[label[id]] = (sizes[label[id]] || 0) + 1));
  const order = Object.keys(sizes).sort((a, b) => sizes[b] - sizes[a]);
  const map = {};
  order.forEach((l, i) => (map[l] = i));
  const comm = {};
  ids.forEach((id) => (comm[id] = map[label[id]]));
  return { comm, count: order.length };
}

function applyCommunityMode(on) {
  state.communityMode = on;
  $("#t-community").classList.toggle("active", on);
  cy.nodes().toggleClass("commMode", on);
  $("#legend-comm").hidden = !on;
  if (on) updateLegendCommunities();
}

function applyMutualMode(on) {
  state.mutualMode = on;
  $("#t-mutual").classList.toggle("active", on);
  if (on) {
    cy.batch(() => {
      cy.edges().forEach((e) => e.toggleClass("hidden-el", !e.hasClass("mutual")));
      cy.nodes().forEach((n) => {
        const keep = n.data("seed") === 1 || n.connectedEdges(".mutual").length > 0;
        n.toggleClass("hidden-el", !keep);
      });
    });
  } else {
    cy.elements().removeClass("hidden-el");
  }
  if (cy.nodes(":visible").length) cy.animate({ fit: { padding: 60 }, duration: 350 });
}

function updateLegendCommunities() {
  const box = $("#legend-comm");
  if (!state.communityMode) { box.hidden = true; return; }
  const reps = state.analytics.reps || {};
  const sizes = {};
  cy.nodes().forEach((n) => { const c = n.data("community") ?? 0; sizes[c] = (sizes[c] || 0) + 1; });
  const top = Object.keys(sizes).map(Number).sort((a, b) => sizes[b] - sizes[a]).slice(0, 6);
  box.hidden = false;
  box.innerHTML =
    `<div class="legend-note" style="margin:0 0 8px;padding:0;border:none">커뮤니티 ${state.analytics.communities}개 · 대표 계정</div>` +
    top.map((c) => {
      const color = COMM_PALETTE[c % COMM_PALETTE.length];
      const r = reps[c] || {};
      const ava = r.avatar ? `background-image:url('${escapeHtml(r.avatar)}')` : `background:${color}`;
      const label = r.username
        ? `${escapeHtml(r.name)}(@${escapeHtml(r.username)})_그룹${c + 1}`
        : `그룹 ${c + 1}`;
      return `<div class="lc-row" title="${label} · ${sizes[c]}명">` +
             `<span class="lc-ava" style="border-color:${color};${ava}"></span>` +
             `<span class="lc-txt">${label}</span></div>`;
    }).join("");
}

// ----- 하이라이트 ------------------------------------------------------------
function highlight(node) {
  cy.elements().addClass("faded");
  const hood = node.closedNeighborhood();
  hood.removeClass("faded");
  hood.nodes().addClass("hl");
  node.connectedEdges().removeClass("faded").addClass("hl");
}
function clearHighlight() { cy.elements().removeClass("faded hl"); }

// ----- 인스펙터 --------------------------------------------------------------
const fmt = (n) => (n ?? 0).toLocaleString("en-US");

function openInspector(n) {
  $("#inspector").hidden = false;
  $("#insp-name").textContent = n.name || n.username;
  const handle = $("#insp-handle");
  handle.textContent = "@" + (n.username || "");
  handle.href = n.url || "#";
  $("#insp-bio").textContent = n.description || "";
  $("#insp-followers").textContent = fmt(n.followers);
  $("#insp-following").textContent = fmt(n.following);
  const node = cy.getElementById(n.id);
  $("#insp-degree").textContent = fmt(node.data("degree"));
  const meta = [];
  if (n.location) meta.push("📍 " + n.location);
  meta.push("트윗 " + fmt(n.tweets));
  meta.push("깊이 " + (node.data("depth") ?? 0));
  if (n.verified) meta.push("✔ 인증/Blue");
  $("#insp-meta").textContent = meta.join("  ·  ");
  const avatar = $("#insp-avatar");
  avatar.style.backgroundImage = n.avatar ? `url("${n.avatar}")` : "none";
  $("#insp-open").href = n.url || "#";
  $("#insp-expand").dataset.uid = n.id;
}
$("#insp-close").addEventListener("click", () => {
  $("#inspector").hidden = true;
  cy.$(":selected").unselect();
  state.selectedId = null;
  clearHighlight();
});

// ----- Cytoscape 이벤트 ------------------------------------------------------
cy.on("tap", "node", (evt) => {
  const node = evt.target;
  state.selectedId = node.id();
  highlight(node);
  openInspector(node.data("raw"));
});
cy.on("tap", (evt) => {
  if (evt.target === cy) {
    state.selectedId = null;
    clearHighlight();
    $("#inspector").hidden = true;
  }
});
cy.on("mouseover", "node", (evt) => { if (!state.selectedId) highlight(evt.target); });
cy.on("mouseout", "node", () => { if (!state.selectedId) clearHighlight(); });

// ----- 통계/진행 표시 --------------------------------------------------------
function updateMetrics() {
  $("#m-nodes").textContent = fmt(cy.nodes().length);
  $("#m-edges").textContent = fmt(cy.edges().length);
}

function setStatus(s) {
  const led = $("#status-led"), txt = $("#status-text"), fill = $("#progress-fill");
  led.className = "status-led";
  const map = { running: "분석 중…", done: "완료", stopped: "중단됨", error: "오류", pending: "준비 중" };
  txt.textContent = map[s.status] || s.status;
  $("#status-count").textContent = `노드 ${fmt(s.node_count)} · 처리 ${fmt(s.processed)}/${fmt(s.queued)}`;
  if (s.status === "running") {
    led.classList.add("run");
    const ratio = s.queued ? Math.min(100, (s.processed / s.queued) * 100) : 0;
    fill.classList.toggle("indeterminate", ratio < 3);
    fill.style.width = ratio < 3 ? "" : ratio + "%";
  } else {
    fill.classList.remove("indeterminate");
    fill.style.width = "100%";
    if (s.status === "done") led.classList.add("done");
  }
  if (s.status === "error" && s.error) txt.textContent = "오류: " + s.error;
  $("#log").textContent = (s.log || []).join("\n");
  $("#log").scrollTop = $("#log").scrollHeight;
}

// ----- 크롤 흐름 -------------------------------------------------------------
async function startCrawl() {
  if (state.seeds.length === 0) {
    flashInput("시드 계정을 한 명 이상 추가하세요");
    return;
  }
  const body = {
    seeds: state.seeds,
    depth: state.depth,
    direction: state.direction,
    per_node_limit: clampInt($("#per-node").value, 1, 200, 50),
    max_nodes: clampInt($("#max-nodes").value, 1, 5000, 600),
  };
  // 새 분석 시작 — 그래프 초기화
  cy.elements().remove();
  state.firstLayout = true;
  state.lastVersion = -1;
  state.addedSinceLayout = 0;
  state.selectedId = null;
  $("#empty").style.display = "none";
  $("#inspector").hidden = true;
  $("#progress").hidden = false;
  toggleRunningUI(true);

  try {
    const res = await fetch("/api/crawl", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error((await res.json()).detail || res.statusText);
    const { job_id } = await res.json();
    state.jobId = job_id;
    state.poll = setInterval(pollStatus, 1200);
    pollStatus();
  } catch (e) {
    toggleRunningUI(false);
    setStatus({ status: "error", error: String(e.message || e), log: [] });
  }
}

async function pollStatus() {
  if (!state.jobId) return;
  try {
    const s = await (await fetch(`/api/crawl/${state.jobId}`)).json();
    setStatus(s);
    if (s.version !== state.lastVersion) {
      state.lastVersion = s.version;
      const data = await (await fetch(`/api/graph/${state.jobId}`)).json();
      const added = syncGraph(data);
      updateMetrics();
      recomputeAnalytics();
      const finished = ["done", "stopped", "error"].includes(s.status);
      if (added > 0 && (finished || state.addedSinceLayout >= 6)) runLayout(false);
    }
    if (["done", "stopped", "error"].includes(s.status)) {
      clearInterval(state.poll); state.poll = null;
      toggleRunningUI(false);
      runLayout(true);
      setTimeout(() => cy.animate({ fit: { padding: 60 }, duration: 500 }), 700);
    }
  } catch (e) {
    clearInterval(state.poll); state.poll = null;
    toggleRunningUI(false);
  }
}

async function stopCrawl() {
  if (!state.jobId) return;
  await fetch(`/api/crawl/${state.jobId}/stop`, { method: "POST" });
}

async function expandNode(uid) {
  const btn = $("#insp-expand");
  btn.disabled = true; btn.textContent = "확장 중…";
  try {
    const data = await (await fetch("/api/expand", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: state.jobId, user_id: uid,
        direction: state.direction, per_node_limit: clampInt($("#per-node").value, 1, 200, 50),
      }),
    })).json();
    syncGraph(data); updateMetrics(); recomputeAnalytics(); runLayout(true);
  } catch (e) { /* noop */ }
  btn.disabled = false; btn.textContent = "이 노드 확장";
}

function toggleRunningUI(running) {
  $("#btn-start").disabled = running;
  $("#btn-stop").disabled = !running;
}

// ----- 컨트롤: 칩 입력 -------------------------------------------------------
function renderChips() {
  const box = $("#chips");
  box.innerHTML = "";
  state.seeds.forEach((s, i) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.innerHTML = `@${s}<span class="x" data-i="${i}">✕</span>`;
    box.appendChild(chip);
  });
}
function addSeed(raw) {
  raw.split(/[,\s]+/).forEach((tok) => {
    const h = tok.replace(/^@/, "").trim();
    if (h && !state.seeds.includes(h)) state.seeds.push(h);
  });
  renderChips();
}
$("#seed-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === ",") {
    e.preventDefault();
    if (e.target.value.trim()) { addSeed(e.target.value); e.target.value = ""; }
  }
});
$("#seed-input").addEventListener("blur", (e) => {
  if (e.target.value.trim()) { addSeed(e.target.value); e.target.value = ""; }
});
$("#chips").addEventListener("click", (e) => {
  if (e.target.classList.contains("x")) {
    state.seeds.splice(+e.target.dataset.i, 1);
    renderChips();
  }
});
function flashInput(msg) {
  const inp = $("#seed-input");
  inp.placeholder = msg;
  inp.style.borderColor = C.dot;
  setTimeout(() => { inp.placeholder = "@핸들 입력 후 Enter"; inp.style.borderColor = ""; }, 1800);
}

// ----- 컨트롤: 스텝퍼 / 세그먼트 --------------------------------------------
document.querySelectorAll(".step-btn").forEach((b) =>
  b.addEventListener("click", () => {
    state.depth = Math.max(0, Math.min(4, state.depth + (+b.dataset.step)));
    $("#depth-val").textContent = state.depth;
  })
);
$("#direction").addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  $("#direction").querySelectorAll("button").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  state.direction = btn.dataset.val;
});

// ----- 유틸 ------------------------------------------------------------------
function clampInt(v, lo, hi, def) {
  const n = parseInt(v, 10);
  if (isNaN(n)) return def;
  return Math.max(lo, Math.min(hi, n));
}

// ----- 버튼 / 툴바 -----------------------------------------------------------
$("#btn-start").addEventListener("click", startCrawl);
$("#btn-stop").addEventListener("click", stopCrawl);
$("#insp-expand").addEventListener("click", (e) => expandNode(e.target.dataset.uid));

$("#t-fit").addEventListener("click", () => cy.animate({ fit: { padding: 60 }, duration: 400 }));
$("#t-relayout").addEventListener("click", () => { state.firstLayout = true; runLayout(true); });
$("#t-png").addEventListener("click", () => {
  const png = cy.png({ full: true, scale: 2, bg: C.paper });
  downloadURL(png, "social-atlas.png");
});
$("#t-json").addEventListener("click", () => {
  const data = {
    nodes: cy.nodes().map((n) => n.data("raw")),
    edges: cy.edges().map((e) => ({ source: e.data("source"), target: e.data("target") })),
  };
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  downloadURL(URL.createObjectURL(blob), "social-atlas.json");
});

// ----- 뷰 전환 & 분석 토글 ---------------------------------------------------
function switchView(name) {
  state.view = name;
  $("#view-switch").querySelectorAll("button").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === name)
  );
  const isList = name === "list";
  $("#listview").hidden = !isList;
  $("#legend").style.display = isList ? "none" : "";
  if (isList) {
    recomputeAnalytics();
    renderList();
  } else {
    if (name !== "map") state.firstLayout = true;
    runLayout(true);
    setTimeout(() => { if (cy.nodes(":visible").length) cy.animate({ fit: { padding: 60 }, duration: 450 }); }, 650);
  }
}
$("#view-switch").addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn) switchView(btn.dataset.view);
});
$("#t-community").addEventListener("click", () => applyCommunityMode(!state.communityMode));
$("#t-mutual").addEventListener("click", () => applyMutualMode(!state.mutualMode));

// ----- 리스트 뷰 렌더링 ------------------------------------------------------
function listRows() {
  return cy.nodes().map((n) => {
    const r = n.data("raw") || {};
    return {
      id: n.id(),
      username: r.username || n.id(),
      name: r.name || r.username || n.id(),
      avatar: r.avatar || "",
      seed: n.data("seed") === 1,
      followers: r.followers || 0,
      degree: n.data("degree") || 0,
      indeg: n.data("indeg") || 0,
      outdeg: n.data("outdeg") || 0,
      mutual: n.data("mutual") || 0,
      community: n.data("community") ?? 0,
      commColor: n.data("commColor") || C.ink,
    };
  });
}

function renderInsights(rows) {
  const box = $("#insights");
  if (rows.length === 0) { box.innerHTML = ""; return; }
  const a = state.analytics;
  const pairs = a.pairs || [];
  const topPair = pairs.length
    ? { v: `그룹${pairs[0].a + 1} ↔ 그룹${pairs[0].b + 1}`, sub: `${fmt(pairs[0].count)} 연결` }
    : { v: "—", sub: "그룹 1개" };
  const cards = [
    { v: fmt(rows.length), l: "노드", sub: "분석된 계정 수" },
    { v: fmt(cy.edges().length), l: "연결", sub: "팔로우 관계 수" },
    { v: fmt(a.communities), l: "커뮤니티", sub: "탐지된 그룹 수", accent: true },
    { v: fmt(a.crossTotal || 0), l: "커뮤니티 간 연결", sub: "그룹을 잇는 관계", accent: true },
    { v: fmt(a.mutualPairs), l: "맞팔 쌍", sub: "상호 팔로우" },
    { v: topPair.v, l: "최다 연결 그룹쌍", sub: topPair.sub, sm: true },
  ];
  box.innerHTML = cards.map((c) =>
    `<div class="insight">
       <div class="i-val ${c.accent ? "accent" : ""}" style="${c.sm ? "font-size:16px" : ""}">${escapeHtml(c.v)}</div>
       <div class="i-lbl">${c.l}</div>
       <div class="i-sub">${c.sub}</div>
     </div>`
  ).join("");
}

// 커뮤니티 간 연결(엮임) 순위
function groupCell(cid) {
  const reps = state.analytics.reps || {};
  const r = reps[cid] || {};
  const color = COMM_PALETTE[cid % COMM_PALETTE.length];
  const ava = r.avatar ? `background-image:url('${escapeHtml(r.avatar)}')` : `background:${color}`;
  const name = r.name ? escapeHtml(r.name) : "그룹 " + (cid + 1);
  return `<span class="g-cell">
    <span class="g-ava" style="border-color:${color};${ava}"></span>
    <span class="g-meta"><span class="g-name">${name}</span>
    <span class="g-tag">그룹 ${cid + 1}${r.username ? " · @" + escapeHtml(r.username) : ""}</span></span>
  </span>`;
}

function renderCommunitySection() {
  const box = $("#comm-section");
  const pairs = state.analytics.pairs || [];
  if ((state.analytics.communities || 0) < 2 || pairs.length === 0) {
    box.innerHTML = `<div class="comm-note">커뮤니티가 1개라 그룹 간 연결이 없습니다.<br>
      <b>깊이 2 이상</b> 또는 <b>시드 여러 개</b>로 분석하면 그룹이 나뉘며, 여기에 어떤 그룹끼리
      얼마나 엮여 있는지 순위가 표시됩니다.</div>`;
    return;
  }
  const maxC = pairs[0].count || 1;
  box.innerHTML = `<div class="table-wrap"><table class="rank-table comm-table">
    <thead><tr>
      <th class="col-rank">#</th><th>그룹 A</th><th class="link-th"></th><th>그룹 B</th>
      <th class="num">연결</th><th class="col-bar">엮임 정도</th>
    </tr></thead><tbody>` +
    pairs.map((p, i) =>
      `<tr>
        <td class="r-rank">${i + 1}</td>
        <td>${groupCell(p.a)}</td>
        <td class="link-cell">↔</td>
        <td>${groupCell(p.b)}</td>
        <td class="num">${fmt(p.count)}</td>
        <td class="col-bar"><span class="bar"><span class="bar-fill" style="width:${Math.round(p.count / maxC * 100)}%"></span></span></td>
      </tr>`
    ).join("") +
    `</tbody></table></div>`;
}

function renderList() {
  const rows = listRows();
  renderInsights(rows);
  renderCommunitySection();
  const body = $("#rank-body");
  if (rows.length === 0) {
    body.innerHTML = `<tr><td colspan="8"><div class="list-empty">데이터가 없습니다. 먼저 분석을 실행하세요.</div></td></tr>`;
    return;
  }
  const { key, dir } = state.sort;
  rows.sort((a, b) =>
    key === "name" ? dir * String(a.name).localeCompare(String(b.name)) : dir * ((a[key] || 0) - (b[key] || 0))
  );
  $("#rank-table").querySelectorAll("th").forEach((th) =>
    th.classList.toggle("sorted", th.dataset.key === key)
  );
  body.innerHTML = rows.map((r, i) =>
    `<tr data-id="${r.id}">
       <td class="r-rank">${i + 1}</td>
       <td><div class="r-acct">
         <span class="r-avatar" style="${r.avatar ? `background-image:url('${escapeHtml(r.avatar)}')` : ""}"></span>
         <span style="min-width:0">
           <div class="r-name">${escapeHtml(r.name)}${r.seed ? '<span class="r-seed">시드</span>' : ""}</div>
           <div class="r-handle">@${escapeHtml(r.username)}</div>
         </span>
       </div></td>
       <td class="num">${fmt(r.followers)}</td>
       <td class="num">${fmt(r.degree)}</td>
       <td class="num">${fmt(r.indeg)}</td>
       <td class="num">${fmt(r.outdeg)}</td>
       <td class="num">${fmt(r.mutual)}</td>
       <td><span class="r-comm"><span class="lc-dot" style="background:${r.commColor}"></span>${r.community + 1}</span></td>
     </tr>`
  ).join("");
}

$("#rank-table").querySelector("thead").addEventListener("click", (e) => {
  const th = e.target.closest("th");
  if (!th || !th.dataset.key || th.dataset.key === "rank") return;
  const key = th.dataset.key;
  if (state.sort.key === key) state.sort.dir *= -1;
  else state.sort = { key, dir: key === "name" ? 1 : -1 };
  renderList();
});
$("#rank-body").addEventListener("click", (e) => {
  const tr = e.target.closest("tr");
  if (!tr || !tr.dataset.id) return;
  const id = tr.dataset.id;
  switchView("map");
  setTimeout(() => {
    const node = cy.getElementById(id);
    if (node.empty()) return;
    cy.animate({ center: { eles: node }, zoom: 1.3, duration: 500 });
    state.selectedId = id;
    highlight(node);
    openInspector(node.data("raw"));
  }, 720);
});

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );
}
$("#search").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const q = e.target.value.replace(/^@/, "").toLowerCase().trim();
  if (!q) return;
  const hit = cy.nodes().filter((n) => (n.data("handle") || "").toLowerCase().includes(q));
  if (hit.length) {
    const node = hit[0];
    cy.animate({ center: { eles: node }, zoom: 1.4, duration: 500 });
    state.selectedId = node.id();
    highlight(node);
    openInspector(node.data("raw"));
  } else { flashSearch(e.target); }
});
function flashSearch(inp) {
  inp.style.color = C.dot;
  setTimeout(() => (inp.style.color = ""), 1000);
}

function downloadURL(url, name) {
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
}

// ----- 인증 상태 -------------------------------------------------------------
async function checkAuth() {
  const pill = $("#auth-pill"), txt = $("#auth-text");
  try {
    const s = await (await fetch("/api/auth/status")).json();
    if (s.active) {
      pill.className = "auth-pill ok";
      txt.textContent = s.account;
    } else {
      pill.className = "auth-pill bad";
      txt.textContent = "계정 비활성 — setup 필요";
    }
  } catch (e) {
    pill.className = "auth-pill bad";
    txt.textContent = "서버 연결 안됨";
  }
}

// ----- 초기화 ----------------------------------------------------------------
renderChips();
checkAuth();
