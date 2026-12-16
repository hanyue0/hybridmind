/* D7：arXiv 检索/推荐/下钻下载 + Future Work 最新进展。零依赖。 */

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function setConn(text) {
  $("conn").textContent = text;
}

function arxivLink(row) {
  return row.abs_url || `https://arxiv.org/abs/${row.arxiv_id}`;
}

function pdfLink(row) {
  return row.pdf_url || `https://arxiv.org/pdf/${row.arxiv_id}`;
}

function renderResultCard(row, showSimilarity) {
  const authors = row.authors_text || (Array.isArray(row.authors) ? row.authors.join(", ") : "");
  const similarity = showSimilarity && row.similarity !== undefined
    ? `<span class="sim">相似度 ${Number(row.similarity).toFixed(3)}</span> · `
    : "";
  const abstract = row.summary || "";
  return `<article class="arxiv-card">
    <h3 class="arxiv-title">${escapeHtml(row.title || "（无标题）")}</h3>
    <div class="arxiv-meta">${similarity}${escapeHtml(row.year || "?")} · ${escapeHtml(authors || "")}
      <span class="tag">${escapeHtml(row.arxiv_id || "")}</span></div>
    <p class="arxiv-summary">${escapeHtml(abstract.slice(0, 520))}${abstract.length > 520 ? "…" : ""}</p>
    <div class="card-actions">
      <a href="${escapeHtml(arxivLink(row))}" target="_blank" rel="noopener">arXiv 摘要页</a>
      <a href="${escapeHtml(pdfLink(row))}" target="_blank" rel="noopener">PDF</a>
      <button type="button" data-download="${escapeHtml(row.arxiv_id || "")}">下载并解析</button>
      <span class="state"></span>
    </div>
  </article>`;
}

function bindResultButtons(container) {
  container.querySelectorAll("[data-download]").forEach((button) => {
    button.addEventListener("click", () => downloadAndImport(button));
  });
}

function renderResultList(container, rows, { showSimilarity = false, emptyText = "没有结果" } = {}) {
  if (!rows.length) {
    container.innerHTML = `<p class="muted-line">${escapeHtml(emptyText)}</p>`;
    return;
  }
  container.innerHTML = rows.map((row) => renderResultCard(row, showSimilarity)).join("");
  bindResultButtons(container);
}

async function downloadAndImport(button) {
  const arxivId = button.dataset.download;
  const card = button.closest(".arxiv-card");
  const state = card.querySelector(".state");
  button.disabled = true;
  state.className = "state";
  state.textContent = "下载并解析中…";
  setConn(`正在下载 arXiv:${arxivId}…`);
  try {
    const res = await fetch("/api/arxiv/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ arxiv_id: arxivId }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    state.className = "state ok";
    state.textContent = data.status === "already_imported"
      ? `已在库中：${data.name}`
      : `已入库：${data.pages || 0} 页 / ${data.chunks || 0} 块`;
    if (data.name) {
      const link = document.createElement("a");
      link.href = `/paper?paper=${encodeURIComponent(data.name)}`;
      link.textContent = "打开精读";
      link.target = "_blank";
      link.rel = "noopener";
      card.querySelector(".card-actions").appendChild(link);
    }
    setConn(`已下载 ${data.name || arxivId}`);
  } catch (err) {
    state.className = "state error";
    state.textContent = `失败：${err.message}`;
    setConn(`下载失败：${err.message}`);
  } finally {
    button.disabled = false;
  }
}

async function loadPapers() {
  try {
    const res = await fetch("/api/papers");
    const data = await res.json();
    const select = $("recommend-paper");
    select.innerHTML = "";
    (data.papers || []).forEach((paper) => {
      const opt = document.createElement("option");
      opt.value = paper.name;
      const title = paper.title || paper.name;
      opt.textContent = `${title.length > 64 ? `${title.slice(0, 61)}…` : title}${paper.pages ? ` · ${paper.pages} 页` : ""}`;
      select.appendChild(opt);
    });
  } catch (err) {
    setConn(`论文列表加载失败：${err.message}`);
  }
}

async function runSearch(event) {
  event.preventDefault();
  const query = $("search-query").value.trim();
  if (!query) return;
  const button = $("search-btn");
  button.disabled = true;
  $("search-status").textContent = "检索中…";
  setConn(`正在检索 arXiv：${query}`);
  const params = new URLSearchParams({
    query,
    max_results: $("search-max").value || "8",
    mode: $("search-mode").value || "or",
    year_from: $("search-year").value || "2024",
    sort_by: $("search-sort").value || "relevance",
  });
  try {
    const res = await fetch(`/api/arxiv/search?${params.toString()}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    $("search-status").textContent = `返回 ${data.count || 0} 条 / 共 ${data.total_results || 0} 条`;
    renderResultList($("search-results"), data.results || [], {
      emptyText: "没有检索结果，可尝试更短的关键词或 OR 模式。",
    });
    setConn("检索完成");
  } catch (err) {
    $("search-status").textContent = `失败：${err.message}`;
    $("search-results").innerHTML = `<p class="muted-line">检索失败：${escapeHtml(err.message)}</p>`;
    setConn(`检索失败：${err.message}`);
  } finally {
    button.disabled = false;
  }
}

async function runRecommend(event) {
  event.preventDefault();
  const paper = $("recommend-paper").value;
  if (!paper) return;
  const button = $("recommend-btn");
  button.disabled = true;
  $("recommend-status").textContent = "检索中…";
  setConn(`正在为 ${paper} 找相关论文…`);
  const params = new URLSearchParams({
    paper,
    limit: $("recommend-limit").value || "5",
    year_from: $("recommend-year").value || "2024",
    refresh: $("recommend-refresh").checked ? "true" : "false",
  });
  try {
    const res = await fetch(`/api/arxiv/recommend?${params.toString()}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    $("recommend-status").textContent =
      `${data.mode === "cache" ? "缓存" : "实时"} · 返回 ${data.count || 0} 条` +
      (data.query_terms ? ` · 检索词：${data.query_terms.join(" / ")}` : "");
    renderResultList($("recommend-results"), data.results || [], {
      showSimilarity: true,
      emptyText: "没有找到相关论文，可尝试强制实时或调整年份。",
    });
    setConn("推荐完成");
  } catch (err) {
    $("recommend-status").textContent = `失败：${err.message}`;
    $("recommend-results").innerHTML = `<p class="muted-line">推荐失败：${escapeHtml(err.message)}</p>`;
    setConn(`推荐失败：${err.message}`);
  } finally {
    button.disabled = false;
  }
}

async function loadTrackingMeta() {
  try {
    const res = await fetch("/api/arxiv/status");
    const data = await res.json();
    $("tracking-meta").textContent =
      data.cache_exists
        ? `缓存：${data.generated_at || "未知时间"}；年份 ≥ ${data.year_from || "—"}；` +
          `论文推荐 ${data.paper_recommendations || 0} 篇 / ${data.paper_candidates || 0} 条候选；` +
          `Future Work ${data.future_clusters || 0} 组 / ${data.future_candidates || 0} 条候选`
        : "尚未生成 arXiv 追踪缓存；可先运行 scripts/build_arxiv_tracking.py。";
  } catch (err) {
    $("tracking-meta").textContent = `状态读取失败：${err.message}`;
  }
}

async function loadFutureLatest() {
  try {
    const res = await fetch("/api/arxiv/future?limit=20&exclude_resolved=true");
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    const items = data.items || [];
    $("future-status").textContent = `${data.total_clusters || 0} 组`;
    if (!items.length) {
      $("future-list").innerHTML = '<p class="muted-line">暂无 Future Work 候选。</p>';
      return;
    }
    $("future-list").innerHTML = items
      .map((item) => {
        const external = (item.external_latest || []).slice(0, 3);
        const links = external.length
          ? `<div class="f-links">` +
            external
              .map(
                (row) => `<a href="${escapeHtml(arxivLink(row))}" target="_blank" rel="noopener">
                  ${escapeHtml(row.title || row.arxiv_id)} (${row.year || "?"}, sim=${Number(row.similarity || 0).toFixed(2)})
                </a>`
              )
              .join("") +
            `</div>`
          : '<div class="f-empty">暂无 2024+ arXiv 候选；缓存可能尚未生成。</div>';
        return `<article class="future-item">
          <div class="f-head">
            <span class="f-id">${escapeHtml(item.cluster_id || "")}</span>
            <span>${escapeHtml(item.year || "?")} · ${escapeHtml(item.paper || "")}</span>
            <span>同簇 ${item.cluster_size ?? 1} 条</span>
          </div>
          <div class="f-text">${escapeHtml(item.text || "")}</div>
          ${links}
        </article>`;
      })
      .join("");
  } catch (err) {
    $("future-status").textContent = "失败";
    $("future-list").innerHTML = `<p class="muted-line">Future Work 加载失败：${escapeHtml(err.message)}</p>`;
  }
}

/* D12：arXiv 关注列表 + 到期自动刷新。 */
function watchTime(value) {
  if (!value) return "未刷新";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function setWatchlistBusy(busy) {
  $("watchlist-add-btn").disabled = busy;
  $("watchlist-refresh-btn").disabled = busy;
}

function renderWatchlist(data) {
  const items = data.items || [];
  const due = Number(data.due_count ?? items.filter((item) => item.due).length);
  $("watchlist-count").textContent = String(data.count ?? items.length);
  const scheduler = data.scheduler || {};
  const scheduleText = scheduler.running
    ? `后台调度运行中 · 每 ${Math.max(1, Math.round((scheduler.interval_seconds || 300) / 60))} 分钟检查到期项`
    : "到期自动刷新可由 scripts/refresh_watchlist.py 调度";
  $("watchlist-status").textContent = `${due} 项到期 · ${scheduleText}`;
  if (!items.length) {
    $("watchlist-list").innerHTML = '<p class="watchlist-empty">还没有关注主题；输入一个主题并添加。</p>';
    return;
  }
  $("watchlist-list").innerHTML = items
    .map((item) => {
      const latest = Array.isArray(item.latest) ? item.latest : [];
      const rows = latest.slice(0, 3)
        .map(
          (row) =>
            `<a class="wl-result" href="${escapeHtml(row.url || `https://arxiv.org/abs/${row.arxiv_id || ""}`)}" target="_blank" rel="noopener">${escapeHtml(row.title || row.arxiv_id || "（无标题）")} <span>· ${escapeHtml(row.year || "?")}</span></a>`,
        )
        .join("");
      const error = item.last_error
        ? `<div class="wl-error">上次刷新失败：${escapeHtml(String(item.last_error).slice(0, 180))}</div>`
        : "";
      const latestBlock = rows
        ? `<div class="wl-results">${rows}${latest.length > 3 ? `<span class="wl-meta">另 ${latest.length - 3} 条候选</span>` : ""}</div>`
        : '<div class="wl-results"><span class="wl-meta">尚无结果，刷新后保留最新候选。</span></div>';
      return `<article class="watchlist-item${item.due ? " is-due" : ""}">
        <div class="wl-top">
          <span class="wl-label">${escapeHtml(item.label || item.topic)}</span>
          <span class="wl-topic">${escapeHtml(item.topic)}</span>
          <span class="wl-badge${item.due ? " due" : " ok"}">${item.due ? "到期" : "已排期"}</span>
          <button type="button" class="wl-del" data-watch-delete="${escapeHtml(item.id)}" title="删除关注" aria-label="删除关注 ${escapeHtml(item.label || item.topic)}">×</button>
        </div>
        <div class="wl-meta">每 ${escapeHtml(item.interval_hours)} 小时 · 上次 ${escapeHtml(watchTime(item.last_refresh_at))} · 下次 ${escapeHtml(watchTime(item.next_refresh_at))} · 候选 ${latest.length} 条</div>
        ${error}
        ${latestBlock}
      </article>`;
    })
    .join("");
  $("watchlist-list").querySelectorAll("[data-watch-delete]").forEach((button) => {
    button.addEventListener("click", () => deleteWatchlist(button.dataset.watchDelete));
  });
}

async function loadWatchlist() {
  try {
    const res = await fetch("/api/arxiv/watchlist");
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    renderWatchlist(data);
  } catch (err) {
    $("watchlist-status").textContent = `读取失败：${err.message}`;
    $("watchlist-list").innerHTML = `<p class="watchlist-empty">关注列表加载失败：${escapeHtml(err.message)}</p>`;
  }
}

async function refreshWatchlist(force = false, itemId = "") {
  setWatchlistBusy(true);
  $("watchlist-status").textContent = force ? "正在强制刷新关注主题…" : "正在刷新到期关注主题…";
  setConn("正在查询 arXiv 关注列表…");
  try {
    const body = { force: Boolean(force) };
    if (itemId) body.item_id = itemId;
    const res = await fetch("/api/arxiv/watchlist/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    const message = data.attempted
      ? `刷新完成：${data.succeeded || 0} 成功 / ${data.failed || 0} 失败`
      : "当前没有到期关注项";
    setConn(message);
    await loadWatchlist();
    $("watchlist-status").textContent = `${message} · ${(data.succeeded || 0)} 项已更新`;
  } catch (err) {
    $("watchlist-status").textContent = `刷新失败：${err.message}`;
    setConn(`关注列表刷新失败：${err.message}`);
  } finally {
    setWatchlistBusy(false);
  }
}

async function addWatchlist(event) {
  event.preventDefault();
  const topic = $("watchlist-topic").value.trim();
  if (!topic) return;
  setWatchlistBusy(true);
  setConn(`正在添加关注：${topic}`);
  try {
    const res = await fetch("/api/arxiv/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ topic, interval_hours: Number($("watchlist-interval").value) || 24 }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    $("watchlist-topic").value = "";
    $("watchlist-status").textContent = "已添加关注，正在抓取首批最新候选…";
    await loadWatchlist();
    await refreshWatchlist(false, data.item.id);
  } catch (err) {
    $("watchlist-status").textContent = `添加失败：${err.message}`;
    setConn(`添加关注失败：${err.message}`);
    setWatchlistBusy(false);
  }
}

async function deleteWatchlist(itemId) {
  if (!window.confirm("删除这个关注主题？")) return;
  try {
    const res = await fetch(`/api/arxiv/watchlist/${encodeURIComponent(itemId)}`, { method: "DELETE" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    await loadWatchlist();
    setConn("已删除关注主题");
  } catch (err) {
    setConn(`删除关注失败：${err.message}`);
  }
}

$("search-form").addEventListener("submit", runSearch);
$("recommend-form").addEventListener("submit", runRecommend);
$("watchlist-form").addEventListener("submit", addWatchlist);
$("watchlist-refresh-btn").addEventListener("click", () => refreshWatchlist(false));

loadPapers();
loadTrackingMeta();
loadFutureLatest();
loadWatchlist();
