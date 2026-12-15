/* D6 引用图谱：零依赖 SVG 力导向布局 + 节点/边详情 + Future Work 时间线。
 *
 * 数据全部来自后端只读接口：
 *   GET /api/graph?rank_method=...
 *   GET /api/graph/rank?method=...
 *   GET /api/future-work?exclude_resolved=...
 * 所有引用文本都来自本地语料与结构化 References，不额外调用模型。
 */

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";
const W = 980;
let H = 720;

const SHORT_LABELS = {
  "1706.03762": "Attention",
  "1810.04805": "BERT",
  "1907.11692": "RoBERTa",
  "1910.10683": "T5",
  "2005.14165": "GPT-3",
  "2005.11401": "RAG",
  "2312.10997": "RAG Survey",
  "2002.08909": "REALM",
  "2004.04906": "DPR",
  "2205.14135": "FlashAttn",
  "2003.10555": "ELECTRA",
  "2106.09685": "LoRA",
  "2307.03172": "Lost-Middle",
  "2004.05150": "Longformer",
  "2210.03629": "ReAct",
  "2201.11903": "CoT",
  "2302.13971": "LLaMA",
  "2310.11511": "Self-RAG",
  "2007.01282": "FiD",
};

const GROUP_COLORS = {
  foundation: "#4f8cff",
  retrieval: "#22c55e",
  long_context: "#f5a524",
  reasoning: "#c084fc",
  adaptation: "#f472b6",
};

const state = {
  graph: null,
  nodes: new Map(),
  edges: [],
  positions: new Map(),
  selectedNode: null,
  selectedEdge: null,
  rankMethod: "pagerank",
  filters: { minQuality: 0, hidePerfunctory: false },
  future: null,
};

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function svg(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  Object.entries(attrs).forEach(([key, value]) => el.setAttribute(key, value));
  return el;
}

function shortLabel(node) {
  return SHORT_LABELS[node.id] || String(node.title || node.id).slice(0, 14);
}

function groupColor(group) {
  return GROUP_COLORS[group] || "#94a3b8";
}

function qualityClass(score) {
  if (score >= 65) return "high";
  if (score >= 35) return "medium";
  return "low";
}

function nodeRadius(node) {
  return 8 + Math.min(15, 1.35 * Number(node.in_degree || 0));
}

function edgeVisible(edge) {
  if (Number(edge.quality_score || 0) < state.filters.minQuality) return false;
  if (state.filters.hidePerfunctory && edge.perfunctory) return false;
  return true;
}

/* -------------------- 数据加载 -------------------- */

async function loadGraph() {
  $("graph-status").textContent = "加载图谱中…";
  try {
    // 节点大小与详情固定用 PageRank；排序算法只切换左侧榜单，避免页面显示两个口径。
    const res = await fetch("/api/graph?rank_method=pagerank");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.graph = data;
    state.nodes = new Map((data.nodes || []).map((node) => [node.id, node]));
    state.edges = (data.edges || []).map((edge, index) => ({ ...edge, index }));
    fitViewbox();
    if (!state.positions.size) computeLayout();
    renderGraph();
    renderStats();
    $("graph-empty").hidden = true;
    $("graph-status").textContent = `${data.summary?.nodes || 0} 节点 / ${data.summary?.edges || 0} 边`;
    await loadRanking();
    if (state.selectedNode && state.nodes.has(state.selectedNode)) {
      selectNode(state.selectedNode);
    } else if (state.selectedEdge !== null && state.edges[state.selectedEdge]) {
      selectEdge(state.selectedEdge);
    } else if ((data.metrics?.top_pagerank || []).length) {
      selectNode(data.metrics.top_pagerank[0].id);
    }
  } catch (err) {
    $("graph-status").textContent = `加载失败：${err.message}`;
    $("graph-empty").hidden = false;
    $("graph-empty").textContent = `图谱加载失败：${err.message}`;
  }
}

async function loadRanking() {
  const list = $("rank-list");
  list.innerHTML = "";
  try {
    const res = await fetch(`/api/graph/rank?method=${encodeURIComponent(state.rankMethod)}&top_k=5`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    (data.rows || []).forEach((row, index) => {
      const li = document.createElement("li");
      li.className = "rank-row";
      li.dataset.id = row.id;
      li.title = row.reason || "";
      li.innerHTML = `<span class="rank-no">${index + 1}</span>
        <span class="rank-title">${escapeHtml(row.title)}</span>
        <span class="rank-score">${Number(row.score || 0).toFixed(4)}</span>`;
      li.addEventListener("click", () => selectNode(row.id));
      list.appendChild(li);
    });
  } catch (err) {
    list.innerHTML = `<li class="muted-line">排序加载失败：${escapeHtml(err.message)}</li>`;
  }
}

async function loadFuture() {
  const exclude = $("future-exclude").checked;
  $("future-meta").textContent = "加载 Future Work 语义聚类…";
  try {
    const res = await fetch(
      `/api/future-work?limit=12&exclude_resolved=${exclude ? "true" : "false"}&semantic_dedup=true`
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.future = data;
    renderFuture();
  } catch (err) {
    $("future-meta").textContent = "";
    $("future-list").innerHTML = `<p class="muted-line">Future Work 加载失败：${escapeHtml(err.message)}</p>`;
  }
}

/* -------------------- 布局与渲染 -------------------- */

function fitViewbox() {
  const wrap = document.querySelector(".graph-wrap");
  if (!wrap) return;
  const rect = wrap.getBoundingClientRect();
  const aspect = rect.width / Math.max(1, rect.height);
  // 画布高度跟随面板比例，避免 980x720 的图缩在中部、上下留下大片空白。
  H = Math.max(640, Math.min(1600, W / Math.max(0.35, aspect)));
  $("graph-svg").setAttribute("viewBox", `0 0 ${W} ${H}`);
}

function computeLayout() {
  const nodes = Array.from(state.nodes.values());
  const count = Math.max(1, nodes.length);
  nodes.forEach((node, index) => {
    const angle = (2 * Math.PI * index) / count;
    const radius = 245;
    state.positions.set(node.id, {
      x: W / 2 + Math.cos(angle) * radius * 1.15,
      y: H / 2 + Math.sin(angle) * radius * 0.78,
    });
  });

  for (let iteration = 0; iteration < 620; iteration += 1) {
    const forces = new Map(nodes.map((node) => [node.id, { dx: 0, dy: 0 }]));
    for (let i = 0; i < nodes.length; i += 1) {
      for (let j = i + 1; j < nodes.length; j += 1) {
        const a = state.positions.get(nodes[i].id);
        const b = state.positions.get(nodes[j].id);
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let dist2 = dx * dx + dy * dy;
        if (dist2 < 1) {
          dx = (i - j) || 1;
          dy = 1;
          dist2 = 2;
        }
        const force = Math.min(4.5, 26000 / dist2);
        const dist = Math.sqrt(dist2);
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        forces.get(nodes[i].id).dx -= fx;
        forces.get(nodes[i].id).dy -= fy;
        forces.get(nodes[j].id).dx += fx;
        forces.get(nodes[j].id).dy += fy;
      }
    }
    state.edges.forEach((edge) => {
      if (!edgeVisible(edge)) return;
      const a = state.positions.get(edge.source);
      const b = state.positions.get(edge.target);
      if (!a || !b) return;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.max(1, Math.sqrt(dx * dx + dy * dy));
      const force = (dist - 150) * 0.008;
      const fx = (dx / dist) * force;
      const fy = (dy / dist) * force;
      forces.get(edge.source).dx += fx;
      forces.get(edge.source).dy += fy;
      forces.get(edge.target).dx -= fx;
      forces.get(edge.target).dy -= fy;
    });
    nodes.forEach((node) => {
      const pos = state.positions.get(node.id);
      const force = forces.get(node.id);
      force.dx += (W / 2 - pos.x) * 0.0008;
      force.dy += (H / 2 - pos.y) * 0.0008;
      pos.x = Math.max(58, Math.min(W - 58, pos.x + force.dx * 0.84));
      pos.y = Math.max(48, Math.min(H - 64, pos.y + force.dy * 0.84));
    });
  }

  // 把收敛后的布局等比放大到整个画布（留出节点标签边距），避免都缩在中心。
  const all = Array.from(state.positions.values());
  const minX = Math.min(...all.map((pos) => pos.x));
  const maxX = Math.max(...all.map((pos) => pos.x));
  const minY = Math.min(...all.map((pos) => pos.y));
  const maxY = Math.max(...all.map((pos) => pos.y));
  const spanX = Math.max(1, maxX - minX);
  const spanY = Math.max(1, maxY - minY);
  const scale = Math.min((W - 140) / spanX, (H - 150) / spanY);
  const centerX = (minX + maxX) / 2;
  const centerY = (minY + maxY) / 2;
  all.forEach((pos) => {
    pos.x = W / 2 + (pos.x - centerX) * scale;
    pos.y = H / 2 - 8 + (pos.y - centerY) * scale;
  });
}

function renderGraph() {
  const root = $("graph-svg");
  root.innerHTML = "";
  const defs = svg("defs");
  const marker = svg("marker", {
    id: "arrow",
    viewBox: "0 0 10 10",
    refX: "8",
    refY: "5",
    markerWidth: "5",
    markerHeight: "5",
    orient: "auto-start-reverse",
  });
  marker.appendChild(svg("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "#5b6d85" }));
  defs.appendChild(marker);
  root.appendChild(defs);

  const edgeLayer = svg("g", { id: "edge-layer" });
  const nodeLayer = svg("g", { id: "node-layer" });

  state.edges.forEach((edge) => {
    const source = state.nodes.get(edge.source);
    const target = state.nodes.get(edge.target);
    const a = state.positions.get(edge.source);
    const b = state.positions.get(edge.target);
    if (!source || !target || !a || !b) return;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const dist = Math.max(1, Math.sqrt(dx * dx + dy * dy));
    const ux = dx / dist;
    const uy = dy / dist;
    const x1 = a.x + ux * (nodeRadius(source) + 2);
    const y1 = a.y + uy * (nodeRadius(source) + 2);
    const x2 = b.x - ux * (nodeRadius(target) + 5);
    const y2 = b.y - uy * (nodeRadius(target) + 5);
    const confidence = Math.max(0, Math.min(1, Number(edge.quality_score || 0) / 100));

    const hit = svg("line", {
      x1, y1, x2, y2,
      class: "edge-hit",
      "data-edge": edge.index,
    });
    hit.addEventListener("click", (event) => {
      event.stopPropagation();
      selectEdge(edge.index);
    });
    edgeLayer.appendChild(hit);

    const line = svg("line", {
      x1, y1, x2, y2,
      class: `edge-line${edge.perfunctory ? " perfunctory" : ""}`,
      "data-edge": edge.index,
      "stroke-width": (1.1 + confidence * 3.2).toFixed(2),
      "stroke-opacity": (0.3 + confidence * 0.55).toFixed(2),
      "marker-end": "url(#arrow)",
    });
    const title = svg("title");
    title.textContent = `${edge.source} → ${edge.target} · 含金量 ${Number(edge.quality_score || 0).toFixed(1)}${edge.perfunctory ? "（应付式）" : ""}`;
    line.appendChild(title);
    edgeLayer.appendChild(line);
  });

  Array.from(state.nodes.values())
    .sort((a, b) => Number(a.in_degree || 0) - Number(b.in_degree || 0))
    .forEach((node) => {
      const pos = state.positions.get(node.id);
      const radius = nodeRadius(node);
      const group = svg("g", {
        class: "node-group",
        "data-node": node.id,
        transform: `translate(${pos.x}, ${pos.y})`,
      });
      const circle = svg("circle", {
        r: radius,
        fill: groupColor(node.group),
        "fill-opacity": "0.88",
      });
      group.appendChild(circle);
      const label = svg("text", { y: radius + 14 });
      label.textContent = shortLabel(node);
      group.appendChild(label);
      const title = svg("title");
      title.textContent = `${node.title} (${node.year}) · PageRank=${Number(node.pagerank || node.score || 0).toFixed(4)}`;
      group.appendChild(title);
      group.addEventListener("click", (event) => {
        event.stopPropagation();
        selectNode(node.id);
      });
      group.addEventListener("mouseenter", () => group.classList.add("hover"));
      group.addEventListener("mouseleave", () => group.classList.remove("hover"));
      nodeLayer.appendChild(group);
    });

  root.appendChild(edgeLayer);
  root.appendChild(nodeLayer);
  applyHighlighting();
}

function applyHighlighting() {
  const root = $("graph-svg");
  const edgeLines = root.querySelectorAll(".edge-line");
  const edgeHits = root.querySelectorAll(".edge-hit");
  const nodeGroups = root.querySelectorAll(".node-group");

  edgeLines.forEach((line) => {
    const index = Number(line.dataset.edge);
    const edge = state.edges[index];
    line.classList.remove("selected", "dim");
    if (edge && !edgeVisible(edge)) line.style.display = "none";
    else line.style.display = "";
  });
  edgeHits.forEach((hit) => {
    const index = Number(hit.dataset.edge);
    const edge = state.edges[index];
    hit.style.display = edge && !edgeVisible(edge) ? "none" : "";
  });
  nodeGroups.forEach((group) => group.classList.remove("selected", "dim"));

  if (state.selectedEdge !== null) {
    const edge = state.edges[state.selectedEdge];
    edgeLines.forEach((line) => {
      const index = Number(line.dataset.edge);
      if (index === state.selectedEdge) line.classList.add("selected");
      else line.classList.add("dim");
    });
    if (edge) {
      nodeGroups.forEach((group) => {
        const id = group.dataset.node;
        if (id === edge.source || id === edge.target) group.classList.add("selected");
        else group.classList.add("dim");
      });
    }
    return;
  }

  if (state.selectedNode) {
    const connected = new Set();
    const neighborNodes = new Set([state.selectedNode]);
    state.edges.forEach((edge) => {
      if (edge.source === state.selectedNode || edge.target === state.selectedNode) {
        connected.add(edge.index);
        neighborNodes.add(edge.source);
        neighborNodes.add(edge.target);
      }
    });
    edgeLines.forEach((line) => {
      const index = Number(line.dataset.edge);
      if (!connected.has(index)) line.classList.add("dim");
    });
    nodeGroups.forEach((group) => {
      const id = group.dataset.node;
      if (neighborNodes.has(id)) {
        if (id === state.selectedNode) group.classList.add("selected");
      } else {
        group.classList.add("dim");
      }
    });
  }
}

/* -------------------- 统计与详情 -------------------- */

function renderStats() {
  const graph = state.graph || {};
  const stats = graph.citation_stats || {};
  const cards = [
    [graph.summary?.nodes ?? 0, "论文节点"],
    [graph.summary?.edges ?? 0, "语料内引用边"],
    [stats.with_contexts ?? 0, "带正文上下文"],
    [stats.perfunctory ?? 0, "应付式引用"],
    [Number(stats.avg_quality || 0).toFixed(1), "平均含金量"],
    [stats.high_quality ?? 0, "高含金量边"],
  ];
  $("graph-stats").innerHTML = cards
    .map(([value, label]) => `<div class="stat-card"><b>${escapeHtml(value)}</b><span>${escapeHtml(label)}</span></div>`)
    .join("");
}

function clearSelection() {
  state.selectedNode = null;
  state.selectedEdge = null;
  renderDetailPlaceholder();
  $("detail-title").textContent = "节点 / 边详情";
  $("detail-hint").textContent = "点击图谱中的元素";
  applyHighlighting();
  document.querySelectorAll(".rank-row").forEach((row) => row.classList.remove("active"));
}

function selectNode(id) {
  if (!state.nodes.has(id)) return;
  state.selectedNode = id;
  state.selectedEdge = null;
  const node = state.nodes.get(id);
  $("detail-title").textContent = shortLabel(node);
  $("detail-hint").textContent = "节点详情";
  document.querySelectorAll(".rank-row").forEach((row) => {
    row.classList.toggle("active", row.dataset.id === id);
  });
  const incoming = state.edges
    .filter((edge) => edge.target === id)
    .sort((a, b) => Number(b.quality_score || 0) - Number(a.quality_score || 0));
  const outgoing = state.edges
    .filter((edge) => edge.source === id)
    .sort((a, b) => Number(b.quality_score || 0) - Number(a.quality_score || 0));
  const relationRows = (rows, otherKey) => {
    if (!rows.length) return '<p class="muted-line">暂无记录</p>';
    return rows
      .map((edge) => {
        const other = state.nodes.get(edge[otherKey]);
        return `<button class="relation-row" data-edge="${edge.index}">
          ${escapeHtml(other?.title || edge[otherKey])}
          <small>${other?.year || "?"} · 含金量 ${Number(edge.quality_score || 0).toFixed(1)}${edge.perfunctory ? " · 应付式" : ""}</small>
        </button>`;
      })
      .join("");
  };
  $("detail-body").innerHTML = `
    <h3>${escapeHtml(node.title)}</h3>
    <div class="meta-line">${escapeHtml(node.id)} · ${escapeHtml(node.year || "?")} · ${escapeHtml(node.authors || "")}</div>
    <div class="metric-row">
      <span class="chip">PageRank <b>${Number(node.pagerank || node.score || 0).toFixed(4)}</b></span>
      <span class="chip">被引 <b>${node.in_degree ?? 0}</b></span>
      <span class="chip">施引 <b>${node.out_degree ?? 0}</b></span>
    </div>
    <div class="relation-title">被以下库内论文引用（${incoming.length}）</div>
    ${relationRows(incoming, "source")}
    <div class="relation-title">引用了以下库内论文（${outgoing.length}）</div>
    ${relationRows(outgoing, "target")}
  `;
  bindRelationRows();
  applyHighlighting();
}

function selectEdge(index) {
  const edge = state.edges[index];
  if (!edge) return;
  state.selectedEdge = index;
  state.selectedNode = null;
  const source = state.nodes.get(edge.source);
  const target = state.nodes.get(edge.target);
  $("detail-title").textContent = "引用边详情";
  $("detail-hint").textContent = "含金量与正文被引上下文";
  const contexts = edge.contexts || [];
  const contextHtml = contexts.length
    ? contexts
        .map(
          (context) => `<div class="context-card">
            <div class="ctx-head">${escapeHtml(context.paper || "")} · p.${context.page || 0} · ${escapeHtml(context.section || "")}</div>
            <div class="ctx-text">${escapeHtml(context.sentence || "")}</div>
          </div>`
        )
        .join("")
    : '<p class="muted-line">正文没有检索到引用上下文：这条边只在参考文献列表中出现，或引用标记使用了当前规则未覆盖的版式。</p>';
  const sourcePaper = (edge.source_papers || [])[0] || "";
  const paperLink = sourcePaper
    ? `<a class="upload-btn" href="/paper?paper=${encodeURIComponent(sourcePaper)}">打开施引论文</a>`
    : "";
  $("detail-body").innerHTML = `
    <h3>${escapeHtml(source?.title || edge.source)} → ${escapeHtml(target?.title || edge.target)}</h3>
    <div class="meta-line">
      含金量 <span class="quality-badge ${qualityClass(Number(edge.quality_score || 0))}">${Number(edge.quality_score || 0).toFixed(1)}</span>
      · ${escapeHtml(edge.quality_label || "")}
      ${edge.perfunctory ? '· <span class="quality-badge low">应付式引用</span>' : ""}
    </div>
    <div class="metric-row">
      <span class="chip">正文提及 <b>${edge.intext_mentions ?? 0}</b></span>
      <span class="chip">参考文献命中 <b>${edge.mentions ?? 0}</b></span>
      <span class="chip">章节 <b>${escapeHtml((edge.sections || []).join(" / ") || "—")}</b></span>
    </div>
    <div class="relation-title">被引上下文（${contexts.length}）</div>
    ${contextHtml}
    <div class="metric-row">${paperLink}</div>
  `;
  applyHighlighting();
}

function bindRelationRows() {
  document.querySelectorAll("#detail-body .relation-row").forEach((row) => {
    row.addEventListener("click", () => selectEdge(Number(row.dataset.edge)));
  });
}

function renderDetailPlaceholder() {
  $("detail-body").innerHTML =
    '<p class="muted-line">点击一个节点查看它的 PageRank、被引/施引论文；点击一条边查看引用含金量与正文被引上下文。</p>';
}

function renderFuture() {
  const data = state.future || {};
  const mode = data.mode === "semantic_dedup" ? "语义聚类" : data.mode || "规则抽取";
  $("future-meta").textContent =
    `共 ${data.total_clusters ?? 0} 组；当前显示 ${data.count ?? (data.items || []).length} 条；` +
    `${mode}；排除已解决 ${data.excluded_resolved ?? 0} 条；` +
    `聚类阈值 ${data.similarity_threshold ?? "—"} / 解决阈值 ${data.resolved_threshold ?? "—"}`;
  const list = $("future-list");
  const items = data.items || [];
  if (!items.length) {
    list.innerHTML = '<p class="muted-line">当前条件下没有 Future Work 候选。</p>';
    return;
  }
  list.innerHTML = items
    .map((item, index) => {
      const nearest = item.nearest_later;
      const resolved = item.resolved_by || [];
      const external = item.external_latest || [];
      const externalNote = external.length
        ? "arXiv 最新：" + external
            .slice(0, 2)
            .map((row) => `${escapeHtml(row.title)} (${row.year || "?"}, sim=${Number(row.similarity || 0).toFixed(2)})`)
            .join("；")
        : "";
      const note = resolved.length
        ? `疑似已被更晚论文解决：${resolved
            .slice(0, 2)
            .map((row) => `${escapeHtml(row.title)} (${row.year}, sim=${Number(row.similarity || 0).toFixed(3)})`)
            .join("；")}`
        : nearest
          ? `时间线：最接近的更晚论文是 ${escapeHtml(nearest.title)} (${nearest.year})，相似度 ${Number(nearest.similarity || 0).toFixed(3)}（未达排除阈值）`
          : "时间线：语料中没有更晚论文可比对";
      return `<button class="future-card" data-index="${index}" data-node="${escapeHtml(item.base_arxiv || "")}">
        <div class="f-head"><span class="f-id">${escapeHtml(item.cluster_id || "")}</span>
          <span>${escapeHtml(item.year || "?")} · ${escapeHtml(item.paper || "")}</span>
          <span>同簇 ${item.cluster_size ?? 1} 条${item.cross_paper_duplicate ? ` · 跨论文 ${item.paper_count ?? 0} 篇` : ""}</span></div>
        <div class="f-text">${escapeHtml(item.text || "")}</div>
        <div class="f-note${resolved.length ? " warn" : ""}">${note}</div>
        ${externalNote ? `<div class="f-note">${externalNote}</div>` : ""}
      </button>`;
    })
    .join("");
  list.querySelectorAll(".future-card").forEach((card) => {
    card.addEventListener("click", () => {
      const nodeId = card.dataset.node;
      if (nodeId && state.nodes.has(nodeId)) selectNode(nodeId);
    });
  });
}

/* -------------------- 事件绑定 -------------------- */

$("rank-method").addEventListener("change", (event) => {
  state.rankMethod = event.target.value;
  loadRanking();
});
$("graph-svg").addEventListener("click", () => clearSelection());
let resizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if (!state.graph) return;
    fitViewbox();
    computeLayout();
    renderGraph();
  }, 180);
});
loadGraph();
loadFuture();
$("min-quality").addEventListener("input", (event) => {
  state.filters.minQuality = Number(event.target.value);
  $("min-quality-value").textContent = String(state.filters.minQuality);
  if (state.graph) renderGraph();
});
$("hide-perfunctory").addEventListener("change", (event) => {
  state.filters.hidePerfunctory = event.target.checked;
  if (state.graph) renderGraph();
});
$("future-exclude").addEventListener("change", () => loadFuture());
