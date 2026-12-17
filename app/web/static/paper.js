/* 论文精读前端：页图 / 双语对照 + 标题树 + 引用↔References + 划词翻译。
 *
 * 约束：
 * 1. 零依赖；2. 页图用服务端渲染 + bbox 高亮；3. 所有模型/工具文本都先转义。
 */

const state = {
  paper: null,
  page: 1,
  pages: 0,
  sizes: [],
  mode: "auto",
  busy: false,
  stats: { requests: 0, cloud: 0, cost: 0 },
  papers: {},
  meta: null,
  reading: null,
  readingPromise: null,
  readerMode: "page",
  railTab: "outline",
  outline: [],
  refFilter: "",
  selection: null,
  translation: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function toast(message) {
  if (window.HybridMind && window.HybridMind.toast) {
    window.HybridMind.toast(message);
  } else {
    $("conn").textContent = String(message || "页面发生错误");
  }
}

/* ---------------- 论文与页面 ---------------- */

async function loadPapers() {
  const res = await fetch("/api/papers");
  const data = await res.json();
  const select = $("paper-select");
  const previous = state.paper;
  select.innerHTML = "";
  state.papers = {};
  (data.papers || []).forEach((p) => {
    state.papers[p.name] = p;
    const opt = document.createElement("option");
    opt.value = p.name;
    const title = p.title || prettyName(p.name);
    const label = title.length > 58 ? `${title.slice(0, 55)}…` : title;
    opt.textContent = `${label}${p.pages ? ` · ${p.pages} 页` : ""}`;
    select.appendChild(opt);
  });
  if (select.options.length) {
    state.paper = previous && state.papers[previous] ? previous : select.value;
    select.value = state.paper;
    updateIndexButton();
  }
}

function prettyName(name) {
  if (name.startsWith("rag_2005")) return "RAG · 检索增强生成";
  if (name.startsWith("lora_2106")) return "LoRA · 低秩适配";
  if (name.startsWith("lost_in_middle")) return "Lost in the Middle · 长上下文";
  return name.replace(/_\d+\.\d+$/, "");
}

function updateIndexButton() {
  const p = state.papers[state.paper];
  const btn = $("index-btn");
  const needs = p && (p.zh_coverage || 0) < 0.95;
  btn.hidden = !needs;
}

let pendingUploadFile = null;
let pendingUploadConflict = null;

function closeVersionDialog(clear = true) {
  $("version-modal").hidden = true;
  if (clear) {
    pendingUploadFile = null;
    pendingUploadConflict = null;
  }
}

function cancelVersionUpload() {
  closeVersionDialog();
  $("conn").textContent = "已取消上传，论文库未改动";
}

function setVersionButtonsBusy(busy) {
  $("version-cancel").disabled = busy;
  $("version-close").disabled = busy;
  $("version-keep-both").disabled = busy;
  $("version-replace").disabled = busy || !(pendingUploadConflict && pendingUploadConflict.can_replace);
}

function renderVersionConflict(data) {
  pendingUploadConflict = data;
  const incoming = data.incoming || {};
  $("version-recommendation").innerHTML =
    `<strong>本次上传：</strong>${escapeHtml(incoming.version || "未标注")} · ${escapeHtml(incoming.filename || "")}<br>` +
    escapeHtml(data.recommendation || "检测到同一论文的其他版本，请确认处理方式。");
  const rows = (data.existing || []).map((row) => {
    const source = row.source === "uploaded" ? "上传版本" : "内置语料";
    return `<div class="version-existing-row"><span class="version-badge">${escapeHtml(row.version || "未标注")}</span>` +
      `<span class="version-title">${escapeHtml(row.title || row.name || "")}</span>` +
      `<span class="version-source">${escapeHtml(source)} · ${escapeHtml(row.name || "")}</span></div>`;
  });
  $("version-existing").innerHTML = rows.join("");
  const info = data.differences;
  if (info) {
    const diff = info.diff || {};
    const against = info.against || {};
    let html = `<div class="version-diff-headline"><strong>与库内 ${escapeHtml(against.version || "已有版本")} 的差异：</strong>${escapeHtml(info.headline || "")}</div>`;
    const abstract = diff.abstract || {};
    (abstract.added || []).slice(0, 2).forEach((sentence) => {
      html += `<div class="version-diff-line"><span class="plus">本次新增</span> ${escapeHtml(sentence)}</div>`;
    });
    (abstract.removed || []).slice(0, 2).forEach((sentence) => {
      html += `<div class="version-diff-line"><span class="minus">库内有</span> ${escapeHtml(sentence)}</div>`;
    });
    $("version-diff").innerHTML = html;
  } else {
    $("version-diff").textContent = "本次未能生成差异摘要，请按版本号人工核对。";
  }
  const replaceBtn = $("version-replace");
  replaceBtn.disabled = !data.can_replace;
  replaceBtn.title = data.can_replace
    ? "用本次上传替换同源的上传版本"
    : "当前不可替换：本次不是更新版本，或内置语料原件受保护";
  $("version-cancel").disabled = false;
  $("version-close").disabled = false;
  $("version-keep-both").disabled = false;
  $("version-modal").hidden = false;
  $("version-cancel").focus();
}

async function resolveVersionUpload(decision) {
  if (!pendingUploadFile) return;
  if (decision === "replace" && !(pendingUploadConflict && pendingUploadConflict.can_replace)) return;
  setVersionButtonsBusy(true);
  await uploadPaper(pendingUploadFile, decision);
  if (pendingUploadConflict && !$("version-modal").hidden) setVersionButtonsBusy(false);
}

async function uploadPaper(file, decision = "") {
  const form = new FormData();
  form.append("file", file);
  if (decision) form.append("decision", decision);
  $("conn").textContent = decision ? "正在按你的选择处理上传…" : "上传并解析中…";
  try {
    const res = await fetch("/api/paper/upload", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    if (data.status === "version_conflict") {
      pendingUploadFile = file;
      $("conn").textContent = "发现同一论文的其他版本，请确认处理方式";
      renderVersionConflict(data);
      return;
    }
    if (data.status === "cancelled") {
      cancelVersionUpload();
      return;
    }
    closeVersionDialog();
    await loadPapers();
    state.paper = data.name;
    $("paper-select").value = data.name;
    resetPaperView();
    await loadMeta();
    $("conn").textContent = decision === "replace"
      ? `已用本次上传替换旧版：${data.name}，${data.pages} 页 / ${data.chunks} 个片段`
      : `已上传《${data.name}》：${data.pages} 页 / ${data.chunks} 个片段`;
    updateIndexButton();
  } catch (err) {
    $("conn").textContent = `上传失败：${err.message}`;
    if (pendingUploadConflict && !$("version-modal").hidden) setVersionButtonsBusy(false);
  }
}

async function buildIndex() {
  const btn = $("index-btn");
  if (!state.paper || btn.disabled) return;
  btn.disabled = true;
  const original = btn.textContent;
  btn.textContent = "建索引中…";
  $("conn").textContent = "正在逐块生成中文译文，请勿关闭页面…";
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(state.paper)}/index`, { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    if (data.status === "done") {
      $("conn").textContent = "这篇论文已经建好索引了";
      await loadPapers();
      return;
    }
    let status = data;
    while (status.status === "running" || status.status === "started") {
      await new Promise((r) => setTimeout(r, 2000));
      const s = await fetch(`/api/paper/${encodeURIComponent(state.paper)}/index/status`);
      status = await s.json();
      if (status.total) {
        btn.textContent = `建索引 ${status.done || 0}/${status.total}`;
        $("conn").textContent = `正在生成中文索引：${status.done || 0}/${status.total} 块…`;
      }
    }
    if (status.status === "error") throw new Error(status.detail || "建索引失败");
    $("conn").textContent = `索引完成：${status.translated || status.total}/${status.total} 块，成本 ¥${status.cost_cny || 0}`;
    await loadPapers();
  } catch (err) {
    $("conn").textContent = `建索引失败：${err.message}`;
  } finally {
    btn.disabled = false;
    btn.textContent = original;
    updateIndexButton();
  }
}

function resetPaperView() {
  state.reading = null;
  state.readingPromise = null;
  state.readerMode = "page";
  state.railTab = "outline";
  state.page = 1;
  state.refFilter = "";
  state.selection = null;
  hideSelectionPopup();
  closeTranslation();
  $("ref-filter").value = "";
  $("ref-list").innerHTML = '<p class="ref-empty">切换到 References 时加载结构化条目。</p>';
  $("ref-count").textContent = "尚未加载";
  $("formula-list").innerHTML = '<p class="formula-empty">切换到公式时加载候选公式。</p>';
  $("formula-count").textContent = "尚未加载";
  $("bilingual-scroll").innerHTML = '<div class="bi-loading">正在加载双语段落…</div>';
  $("bilingual-count").textContent = "";
  setRailView("outline");
  setReaderMode("page", { quiet: true });
}

function buildOutline(meta) {
  const raw = (meta.outline || [])
    .filter((row) => row && String(row.title || "").trim())
    .map((row) => ({
      level: Number(row.level || 1),
      title: String(row.title || "").trim(),
      page: Number(row.page || 1),
      source: String(row.source || "pdf_outline"),
    }));
  if (raw.length >= 3) return raw;
  const seen = new Set();
  const rows = [];
  (meta.chunks || []).forEach((chunk) => {
    const section = String(chunk.section || "").trim();
    if (!section || seen.has(section)) return;
    seen.add(section);
    rows.push({ level: 1, title: section, page: Number(chunk.page || 1), source: "chunk_sections" });
  });
  if (!rows.length) rows.push({ level: 1, title: "全文", page: 1, source: "fallback" });
  return rows;
}

function renderOutline(rows) {
  state.outline = Array.isArray(rows) ? rows : [];
  const list = $("outline-list");
  list.innerHTML = "";
  if (!state.outline.length) {
    list.innerHTML = '<li class="rail-empty">这篇论文的解析缓存里没有标题或章节信息。</li>';
    $("rail-hint").textContent = "标题树";
    return;
  }
  state.outline.forEach((row, index) => {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = `outline-row level-${Math.min(3, Math.max(1, row.level || 1))}`;
    const level = Math.min(3, Math.max(1, row.level || 1));
    button.style.paddingLeft = `${9 + (level - 1) * 14}px`;
    button.dataset.index = String(index);
    button.innerHTML = `<span class="outline-title"></span><span class="outline-page">p.${row.page}</span>`;
    button.querySelector(".outline-title").textContent = row.title || "（无标题）";
    button.addEventListener("click", () => jumpToOutline(index));
    li.appendChild(button);
    list.appendChild(li);
  });
  $("rail-hint").textContent = `标题树 ${state.outline.length} 项`;
  syncOutlineActiveForPage(state.page);
}

function syncOutlineActiveForPage(page) {
  if (!state.outline.length) return;
  let active = 0;
  state.outline.forEach((row, index) => {
    if (Number(row.page || 1) <= page) active = index;
  });
  document.querySelectorAll(".outline-row").forEach((button, index) => {
    button.classList.toggle("active", index === active);
  });
}

function jumpToOutline(index) {
  const row = state.outline[index];
  if (!row) return;
  document.querySelectorAll(".outline-row").forEach((button, i) => {
    button.classList.toggle("active", i === index);
  });
  if (state.readerMode === "bilingual") {
    ensureReading()
      .then(() => scrollToSection(row))
      .catch(() => {});
  } else {
    renderPage(Number(row.page || 1));
  }
}

function scrollToSection(row) {
  const needle = String(row.title || "").trim().toLowerCase();
  const rows = Array.from(document.querySelectorAll(".bi-row"));
  let target = rows.find((el) => String(el.dataset.section || "").toLowerCase() === needle);
  if (!target) target = rows.find((el) => Number(el.dataset.page || 0) === Number(row.page || 1));
  if (target) focusBilingualRow(target);
}

function setRailView(tab) {
  state.railTab = tab;
  document.body.classList.toggle("formulas-open", tab === "formulas");
  document.querySelectorAll(".rail-tab").forEach((button) => {
    const active = button.dataset.rail === tab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  });
  $("rail-outline-view").hidden = tab !== "outline";
  $("rail-refs-view").hidden = tab !== "references";
  $("rail-formulas-view").hidden = tab !== "formulas";
  if (tab === "references") {
    $("rail-hint").textContent = `References${state.reading ? ` ${state.reading.references.length} 条` : ""}`;
  } else if (tab === "formulas") {
    const count = state.reading && Array.isArray(state.reading.formulas) ? state.reading.formulas.length : null;
    $("rail-hint").textContent = count === null ? "公式" : `公式 ${count} 条`;
  } else {
    $("rail-hint").textContent = `标题树 ${state.outline.length} 项`;
  }
}

async function setRailTab(tab) {
  if (tab === "references" || tab === "formulas") {
    try {
      await ensureReading();
    } catch (err) {
      const label = tab === "formulas" ? "公式" : "References";
      $("conn").textContent = `${label} 加载失败：${err.message}`;
      toast(`${label} 加载失败：${err.message}`);
      return;
    }
  }
  setRailView(tab);
  if (tab === "references" && state.reading) renderReferences();
  if (tab === "formulas" && state.reading) renderFormulas();
}

/* ---------------- 阅读与双语 ---------------- */

async function loadMeta() {
  const res = await fetch(`/api/paper/${encodeURIComponent(state.paper)}/meta`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const meta = await res.json();
  state.meta = meta;
  state.pages = meta.pages;
  state.sizes = meta.page_sizes || [];
  state.reading = null;
  state.readingPromise = null;
  renderOutline(buildOutline(meta));
  $("page-indicator").textContent = `1 / ${state.pages}`;
  renderPage(1);
  updateIndexButton();
}

function renderPage(n) {
  if (!state.paper || n < 1 || n > state.pages) return;
  state.page = n;
  const img = $("page-img");
  const url = `/api/paper/${encodeURIComponent(state.paper)}/page/${n}.png`;
  img.src = url;
  img.onload = () => {
    if (state.readerMode === "page") fitPage();
    clearHighlights();
    if (state.readerMode === "page") drawHighlights(lastAnchors.filter((a) => a.page === state.page));
  };
  img.onerror = () => toast(`第 ${n} 页渲染失败，请确认 PDF 与缓存文件存在。`);
  $("page-indicator").textContent = `${n} / ${state.pages}`;
  syncOutlineActiveForPage(n);
}

function fitPage() {
  if (state.readerMode !== "page") return;
  const img = $("page-img");
  const holder = $("page-holder");
  const viewer = $("viewer");
  if (!img.clientWidth || !img.naturalWidth || !img.naturalHeight) return;
  const maxW = viewer.clientWidth - 34;
  const maxH = viewer.clientHeight - 34;
  const ratio = img.naturalWidth / img.naturalHeight;
  const w = Math.min(maxW, maxH * ratio, img.naturalWidth);
  img.style.width = `${w}px`;
  img.style.height = "auto";
  holder.style.width = `${w}px`;
}

window.addEventListener("resize", () => {
  if (state.readerMode !== "page") return;
  fitPage();
  clearHighlights();
  drawHighlights(lastAnchors.filter((a) => a.page === state.page));
});

function ensureReading() {
  if (state.reading) return Promise.resolve(state.reading);
  if (state.readingPromise) return state.readingPromise;
  const paper = state.paper;
  state.readingPromise = fetch(`/api/paper/${encodeURIComponent(paper)}/reading`)
    .then(async (res) => {
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      return data;
    })
    .then((data) => {
      if (state.paper !== paper) return null;
      state.reading = data;
      renderReferences();
      renderBilingual();
      if (state.railTab === "formulas") renderFormulas();
      if (state.readerMode === "bilingual") scrollToPageInBilingual(state.page);
      return data;
    })
    .catch((err) => {
      $("conn").textContent = `双语/References/公式 数据加载失败：${err.message}`;
      throw err;
    })
    .finally(() => {
      if (state.paper === paper) state.readingPromise = null;
    });
  return state.readingPromise;
}

function setReaderMode(mode, options = {}) {
  if (mode !== "page" && mode !== "bilingual") return Promise.resolve();
  const apply = () => {
    state.readerMode = mode;
    document.querySelectorAll(".reader-mode").forEach((button) => {
      const active = button.dataset.reader === mode;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("viewer").hidden = mode !== "page";
    $("bilingual-view").hidden = mode !== "bilingual";
    $("pager").hidden = mode === "bilingual";
    if (mode === "page") {
      fitPage();
      clearHighlights();
      drawHighlights(lastAnchors.filter((a) => a.page === state.page));
    } else if (!state.reading) {
      $("bilingual-scroll").innerHTML = '<div class="bi-loading">正在加载双语段落…</div>';
    }
  };
  if (mode === "page") {
    apply();
    return Promise.resolve();
  }
  return ensureReading()
    .then(() => {
      apply();
      if (!options.quiet) scrollToPageInBilingual(state.page);
    })
    .catch(() => {});
}

function scrollToPageInBilingual(page) {
  const row = document.querySelector(`.bi-row[data-page="${Number(page || 1)}"]`);
  if (row) row.scrollIntoView({ block: "start", behavior: "smooth" });
}

function renderChunkWithCitations(chunk) {
  const text = String(chunk.text || "");
  const citations = (chunk.citations || []).slice().sort((a, b) => Number(a.start) - Number(b.start));
  let html = "";
  let cursor = 0;
  citations.forEach((citation) => {
    const start = Number(citation.start);
    const end = Math.min(text.length, Number(citation.end));
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < cursor || end <= start) return;
    html += escapeHtml(text.slice(cursor, start));
    const refs = (citation.reference_indices || []).join(" ");
    html += `<button type="button" class="inline-cite" data-chunk="${escapeHtml(chunk.id)}" data-refs="${escapeHtml(refs)}" data-marker="${escapeHtml(citation.marker)}" title="查看 References">${escapeHtml(citation.marker)}</button>`;
    cursor = end;
  });
  html += escapeHtml(text.slice(cursor));
  return html;
}

function renderBilingual() {
  const container = $("bilingual-scroll");
  if (!state.reading) {
    container.innerHTML = '<div class="bi-loading">尚未加载双语数据。</div>';
    return;
  }
  const { chunks = [], stats = {} } = state.reading;
  container.innerHTML = "";
  let currentPage = 0;
  let pageBlock = null;
  chunks.forEach((chunk) => {
    const chunkPage = Number(chunk.page || 0);
    if (chunkPage !== currentPage) {
      currentPage = chunkPage;
      pageBlock = document.createElement("div");
      pageBlock.className = "bi-page-block";
      const head = document.createElement("div");
      head.className = "bi-page-head";
      head.textContent = `第 ${chunkPage} 页`;
      pageBlock.appendChild(head);
      container.appendChild(pageBlock);
    }
    if (!pageBlock) return;
    const article = document.createElement("article");
    article.className = "bi-row";
    article.id = `chunk-${chunk.id}`;
    article.dataset.chunk = chunk.id;
    article.dataset.page = String(chunkPage);
    article.dataset.section = String(chunk.section || "");
    article.innerHTML = `<div class="bi-meta">第 ${chunkPage} 页 · ${escapeHtml(chunk.section || "（无章节标题）")}</div>
      <div class="bi-cols">
        <div class="bi-en">${renderChunkWithCitations(chunk)}</div>
        <div class="bi-zh${chunk.zh ? "" : " empty"}">${escapeHtml(chunk.zh || "（该块暂无中文译文）")}</div>
      </div>`;
    pageBlock.appendChild(article);
  });
  const translated = Number(stats.translated || 0);
  const total = Number(stats.chunks || chunks.length);
  const refsWith = Number(stats.references_with_citations || 0);
  const refs = Number(stats.references || 0);
  $("bilingual-count").textContent = `${translated}/${total} 段已译 · ${refsWith}/${refs} 条 References 有正文引用`;
}

function focusBilingualRow(row) {
  if (!row) return;
  document.querySelectorAll(".bi-row.active").forEach((node) => node.classList.remove("active"));
  row.classList.add("active");
  row.scrollIntoView({ block: "center", behavior: "smooth" });
}

function focusInlineCitation(chunkId, refIndex) {
  const row = document.querySelector(`.bi-row[data-chunk="${CSS.escape(String(chunkId))}"]`);
  if (!row) return;
  focusBilingualRow(row);
  const button = Array.from(row.querySelectorAll(".inline-cite")).find((node) =>
    (node.dataset.refs || "").split(/\s+/).includes(String(refIndex))
  );
  if (!button) return;
  document.querySelectorAll(".inline-cite.active").forEach((node) => node.classList.remove("active"));
  button.classList.add("active");
  button.scrollIntoView({ block: "center", behavior: "smooth" });
}

/* ---------------- References ---------------- */

function renderReferences() {
  const list = $("ref-list");
  if (!state.reading) return;
  const refs = state.reading.references || [];
  const needle = state.refFilter.trim().toLowerCase();
  const rows = needle
    ? refs.filter((row) =>
        [row.label, row.raw, row.year, row.arxiv_id].some((value) => String(value ?? "").toLowerCase().includes(needle))
      )
    : refs;
  $("ref-count").textContent = `${rows.length} / ${refs.length} 条`;
  if (!rows.length) {
    list.innerHTML = '<p class="ref-empty">没有匹配的参考文献。</p>';
    return;
  }
  list.innerHTML = rows
    .map((row) => {
      const index = row.index;
      const count = Number(row.intext_count || 0);
      const label = row.label ? `[${row.label}]` : `#${index}`;
      const year = row.year ? String(row.year) : "";
      const jump = count
        ? `<button type="button" class="ref-jump" data-ref-jump="${escapeHtml(index)}">定位</button>`
        : "";
      return `<article class="ref-card" id="ref-${escapeHtml(index)}" data-ref-index="${escapeHtml(index)}">
        <div class="ref-head">
          <span class="ref-label">${escapeHtml(label)}</span>
          <span class="ref-year">${escapeHtml(year)}</span>
          <span class="ref-citecount">${count ? `正文引用 ${count} 次` : "正文未定位"}</span>
          ${jump}
        </div>
        <div class="ref-raw">${escapeHtml(row.raw || "")}</div>
      </article>`;
    })
    .join("");
}

function openReferences(indices) {
  const ids = (indices || []).map((value) => Number(value)).filter((value) => Number.isFinite(value));
  if (!ids.length) return;
  ensureReading()
    .then(() => {
      state.refFilter = "";
      $("ref-filter").value = "";
      setRailView("references");
      renderReferences();
      document.querySelectorAll(".ref-card.active").forEach((node) => node.classList.remove("active"));
      let first = null;
      ids.forEach((id) => {
        const card = document.getElementById(`ref-${id}`);
        if (!card) return;
        card.classList.add("active");
        if (!first) first = card;
      });
      if (first) {
        first.scrollIntoView({ block: "center", behavior: "smooth" });
        $("rail-hint").textContent = `正文引用 → ${ids.map((id) => `[${id}]`).join(" ")}`;
      }
    })
    .catch((err) => toast(`References 定位失败：${err.message}`));
}

function jumpToReference(index) {
  ensureReading()
    .then(() => {
      const ref = (state.reading.references || []).find((row) => Number(row.index) === Number(index));
      const first = ref && (ref.citation_chunks || [])[0];
      if (!first) {
        toast("该 References 条目没有在正文里定位到引用标记。");
        return;
      }
      return setReaderMode("bilingual", { quiet: true }).then(() => {
        window.setTimeout(() => focusInlineCitation(first.chunk_id, index), 40);
      });
    })
    .catch((err) => toast(`引用定位失败：${err.message}`));
}

/* ---------------- 公式（D12） ---------------- */

let katexPromise = null;
let katexUnavailable = false;

function loadKatex() {
  if (window.katex && typeof window.katex.renderToString === "function") {
    return Promise.resolve(window.katex);
  }
  if (katexUnavailable) return Promise.reject(new Error("KaTeX 资源不可用"));
  if (!katexPromise) {
    katexPromise = import("/static/vendor/katex/katex.min.js")
      .then((mod) => {
        const lib = (mod && (mod.default || mod)) || null;
        if (!lib || typeof lib.renderToString !== "function") throw new Error("KaTeX 模块格式异常");
        window.katex = lib;
        return lib;
      })
      .catch((err) => {
        katexUnavailable = true;
        katexPromise = null;
        throw err;
      });
  }
  return katexPromise;
}

function formulaFallbackHtml(latex) {
  return `<code class="formula-fallback">${escapeHtml(latex || "")}</code>`;
}

function renderFormulas() {
  const list = $("formula-list");
  if (!state.reading) {
    list.innerHTML = '<p class="formula-empty">尚未加载公式候选。</p>';
    return;
  }
  const reading = state.reading;
  const formulas = Array.isArray(reading.formulas) ? reading.formulas : [];
  $("formula-count").textContent = `${formulas.length} 条候选`;
  if (state.railTab === "formulas") {
    $("rail-hint").textContent = `公式 ${formulas.length} 条`;
  }
  if (!formulas.length) {
    list.innerHTML = '<p class="formula-empty">未从本文 chunk 文本中识别到公式候选。</p>';
    return;
  }
  list.innerHTML = "";
  formulas.forEach((formula, index) => {
    const item = document.createElement("article");
    item.className = "formula-card";
    item.dataset.formulaIndex = String(index);
    const number = formula.number ? `(${formula.number})` : "";
    const kindLabel = formula.kind === "display" ? "展示公式" : "行内公式";
    const origin = [formula.page ? `p.${formula.page}` : "", formula.chunk_id || "", formula.section || ""]
      .filter(Boolean)
      .join(" · ");
    item.innerHTML = `
      <div class="formula-head">
        <span class="formula-id">${escapeHtml(formula.id || `F${index + 1}`)}</span>
        ${number ? `<span class="formula-number">${escapeHtml(number)}</span>` : ""}
        <span class="formula-kind">${escapeHtml(kindLabel)}</span>
        <button type="button" class="formula-jump" data-formula-jump="${escapeHtml(index)}" title="在双语对照中定位来源块">定位原文</button>
      </div>
      <div class="formula-origin" title="${escapeHtml(origin)}">${escapeHtml(origin)}</div>
      <div class="formula-render" data-latex="${escapeHtml(formula.latex || "")}" data-kind="${escapeHtml(formula.kind || "display")}">${formulaFallbackHtml(formula.latex)}</div>
      <details class="formula-detail">
        <summary>来源 / LaTeX</summary>
        <pre class="formula-latex">${escapeHtml(formula.latex || "")}</pre>
        <div class="formula-source-text"></div>
      </details>`;
    item.querySelector(".formula-source-text").textContent = formula.source_text || "";
    list.appendChild(item);
  });
  loadKatex()
    .then((katex) => {
      if (state.reading !== reading) return;
      list.querySelectorAll(".formula-render").forEach((el) => {
        const latex = el.dataset.latex || "";
        try {
          el.innerHTML = katex.renderToString(latex, {
            displayMode: el.dataset.kind === "display",
            throwOnError: true,
            strict: "ignore",
            trust: false,
            output: "html",
          });
          el.classList.add("katex-ready");
          el.classList.remove("katex-failed");
        } catch (err) {
          el.classList.add("katex-failed");
          el.innerHTML = formulaFallbackHtml(latex);
          el.title = `KaTeX 渲染失败，已显示 LaTeX 源码：${err.message || err}`;
        }
      });
    })
    .catch(() => {
      if (state.reading !== reading) return;
      list.querySelectorAll(".formula-render").forEach((el) => {
        el.classList.add("katex-failed");
        el.innerHTML = formulaFallbackHtml(el.dataset.latex || "");
        el.title = "KaTeX 资源不可用，已显示 LaTeX 源码";
      });
      if (state.railTab === "formulas") {
        $("rail-hint").textContent = `公式 ${formulas.length} 条 · 源码模式`;
      }
    });
}

function jumpToFormula(index) {
  const formula = state.reading && (state.reading.formulas || [])[Number(index)];
  if (!formula) return;
  ensureReading()
    .then(() => setReaderMode("bilingual", { quiet: true }))
    .then(() => {
      window.setTimeout(() => {
        const row = document.querySelector(`.bi-row[data-chunk="${CSS.escape(String(formula.chunk_id || ""))}"]`);
        if (row) {
          focusBilingualRow(row);
        } else if (formula.page) {
          toast(`未定位到 ${formula.chunk_id || "来源块"}，可切换页图查看第 ${formula.page} 页。`);
        }
      }, 40);
    })
    .catch((err) => toast(`公式定位失败：${err.message}`));
}

/* ---------------- 高亮 ---------------- */

let lastAnchors = [];

function pageScale() {
  const size = state.sizes[state.page - 1] || [612, 792];
  const img = $("page-img");
  return img.clientWidth > 0 ? img.clientWidth / size[0] : 1;
}

function clearHighlights() {
  $("highlights").innerHTML = "";
}

function drawHighlights(anchors) {
  clearHighlights();
  if (!anchors.length) return;
  const scale = pageScale();
  const box = $("highlights");
  anchors.forEach((a) => {
    const [x0, y0, x1, y1] = a.bbox || [0, 0, 0, 0];
    const el = document.createElement("div");
    el.className = "hl";
    el.style.left = `${x0 * scale}px`;
    el.style.top = `${y0 * scale}px`;
    el.style.width = `${Math.max(6, (x1 - x0) * scale)}px`;
    el.style.height = `${Math.max(4, (y1 - y0) * scale)}px`;
    el.dataset.chunk = a.chunk_id;
    box.appendChild(el);
  });
}

function focusAnchor(chunkId) {
  const a = lastAnchors.find((x) => x.chunk_id === chunkId);
  if (!a) return;
  if (state.readerMode !== "page") setReaderMode("page");
  if (a.page !== state.page) renderPage(a.page);
  setTimeout(() => {
    if (state.readerMode !== "page") return;
    drawHighlights([a]);
    const el = document.querySelector(`.hl[data-chunk="${chunkId}"]`);
    if (el) {
      el.classList.add("pulse");
      el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, 160);
}

/* ---------------- 划词翻译 ---------------- */

function hideSelectionPopup() {
  $("selection-popup").hidden = true;
}

function showSelectionPopup(rect) {
  const popup = $("selection-popup");
  popup.hidden = false;
  const width = popup.offsetWidth || 96;
  const left = Math.min(window.innerWidth - width - 10, Math.max(10, rect.left + rect.width / 2 - width / 2));
  const top = Math.min(window.innerHeight - 48, Math.max(8, rect.bottom + 8));
  popup.style.left = `${left}px`;
  popup.style.top = `${top}px`;
}

function handleSelection() {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed) {
    hideSelectionPopup();
    return;
  }
  const text = String(selection.toString() || "").trim();
  if (text.length < 2 || text.length > 1200) {
    hideSelectionPopup();
    return;
  }
  const range = selection.getRangeAt(0);
  const ancestor = range.commonAncestorContainer;
  const bilingual = $("bilingual-view");
  if (!(ancestor === bilingual || bilingual.contains(ancestor))) {
    hideSelectionPopup();
    return;
  }
  const cjk = (text.match(/[\u3400-\u9fff]/g) || []).length;
  const latin = (text.match(/[A-Za-z]/g) || []).length;
  state.selection = {
    text,
    direction: cjk > latin * 0.5 ? "zh-en" : "en-zh",
    paper: state.paper,
  };
  showSelectionPopup(range.getBoundingClientRect());
}

async function translateSelection() {
  if (!state.selection) return;
  const { text, direction, paper } = state.selection;
  hideSelectionPopup();
  $("translation-modal").hidden = false;
  $("translation-direction").textContent = direction === "zh-en" ? "中译英" : "英译中";
  $("translation-source").textContent = text;
  $("translation-result").className = "translation-result";
  $("translation-result").textContent = "正在翻译…";
  $("translation-meta").textContent = "正在调用模型…";
  try {
    const res = await fetch("/api/translate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, direction, paper }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    state.translation = data.translation || "";
    $("translation-result").textContent = state.translation || "（模型没有返回译文）";
    const usage = data.usage || {};
    $("translation-meta").textContent =
      `${data.provider || "model"} · ${data.model || "未知模型"} · ` +
      `${data.cached ? "缓存命中" : `${usage.prompt_tokens || 0}+${usage.completion_tokens || 0} tokens`}` +
      `${Number(usage.latency_ms || 0) ? ` · ${Math.round(usage.latency_ms)} ms` : ""}`;
  } catch (err) {
    state.translation = "";
    $("translation-result").className = "translation-result error";
    $("translation-result").textContent = `翻译失败：${err.message}`;
    $("translation-meta").textContent = "请检查云端模型或本地 Ollama 是否可用后重试。";
    toast(`翻译失败：${err.message}`);
  }
}

function closeTranslation() {
  $("translation-modal").hidden = true;
  state.translation = "";
}

async function copyTranslation() {
  if (!state.translation) return;
  try {
    await navigator.clipboard.writeText(state.translation);
    $("translation-meta").textContent = "译文已复制";
  } catch (err) {
    $("translation-meta").textContent = `复制失败：${err.message}`;
  }
}

/* ---------------- 问答 ---------------- */

function modeLabel(route) {
  return route === "cloud" ? "云端 DeepSeek" : "本地 1.5B";
}

function setRoute(trace) {
  const bar = $("route-bar");
  bar.dataset.route = trace.route;
  $("route-name").textContent = modeLabel(trace.route);
  const pct = trace.score_kind === "p_local_correct"
    ? `本地答对概率 ${(trace.difficulty * 100).toFixed(0)}% / 阈值 ${(trace.threshold * 100).toFixed(0)}%`
    : `难度 ${trace.difficulty.toFixed(2)} / 阈值 ${trace.threshold.toFixed(2)}`;
  $("route-meta").textContent = `${pct} · ${Math.round(trace.latency_ms)} ms`;
}

function setFeatures(features) {
  const box = $("features");
  box.innerHTML = "";
  const rows = [
    ["检索置信", features.top1_score?.toFixed(2)],
    ["证据分散", `${features.n_pages_hit} 页`],
    ["词覆盖", `${Math.round((features.coverage || 0) * 100)}%`],
  ];
  rows.forEach(([label, value]) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.innerHTML = `${label} <b>${value}</b>`;
    box.appendChild(chip);
  });
}

function appendUser(text) {
  const wrap = document.createElement("div");
  wrap.className = "msg user";
  wrap.innerHTML = `<div class="bubble"></div>`;
  wrap.querySelector(".bubble").textContent = text;
  $("thread").appendChild(wrap);
  scrollThread();
}

function appendBot() {
  const wrap = document.createElement("div");
  wrap.className = "msg bot";
  wrap.innerHTML = `<div class="bubble"><span class="caret"></span></div><div class="meta"></div>`;
  $("thread").appendChild(wrap);
  scrollThread();
  return wrap;
}

function renderAnswer(bubble, text) {
  const html = String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/\[(S\d+(?:\s*[,，]\s*S\d+)*)\]/g, (_, ids) =>
      ids
        .split(/[,，]/)
        .map((id) => `<span class="cite" data-chunk="${id.trim()}">${id.trim()}</span>`)
        .join("")
    );
  bubble.innerHTML = html || '<span class="caret"></span>';
  bubble.querySelectorAll(".cite").forEach((el) => {
    el.addEventListener("click", () => focusAnchor(el.dataset.chunk));
  });
}

function scrollThread() {
  const t = $("thread");
  t.scrollTop = t.scrollHeight;
}

function setEvidence(anchors, report) {
  lastAnchors = anchors || [];
  const list = $("anchors");
  list.innerHTML = "";
  if (!lastAnchors.length) {
    $("evidence-hint").textContent = report && report.refused
      ? "模型判断原文未提及，未给出锚点"
      : "本轮没有可对齐的锚点";
    return;
  }
  const badChunks = new Set([...(report?.invalid_refs || [])]);
  lastAnchors.forEach((a) => {
    const li = document.createElement("li");
    const ok = !badChunks.has(a.chunk_id) && report?.number_ok !== false;
    if (!ok) li.classList.add("bad");
    li.innerHTML = `
      <span class="sid">${a.chunk_id}</span>
      <span class="quote"></span>
      <span class="pg">第 ${a.page} 页</span>`;
    li.querySelector(".quote").textContent = a.quote;
    if (a.method === "aligned") {
      const tag = document.createElement("span");
      tag.className = "warn";
      tag.textContent = "对齐";
      li.insertBefore(tag, li.querySelector(".pg"));
    }
    li.addEventListener("click", () => focusAnchor(a.chunk_id));
    list.appendChild(li);
  });

  const notes = [];
  if (report?.invalid_refs?.length) notes.push(`无效引用 ${report.invalid_refs.join(",")}`);
  if (report?.missing_numbers?.length) notes.push(`数字不可溯 ${report.missing_numbers.join(",")}`);
  if (report?.missing_terms?.length) notes.push(`术语不可溯 ${report.missing_terms.join(",")}`);
  $("evidence-hint").textContent = notes.length ? notes.join(" · ") : "全部锚点已通过一致性校验";
  drawHighlights(lastAnchors.filter((a) => a.page === state.page));
}

let currentAnswer = "";

async function ask(question) {
  if (state.busy || !state.paper) return;
  state.busy = true;
  $("send").disabled = true;
  $("conn").textContent = "推理中…";
  currentAnswer = "";
  const empty = $("empty");
  if (empty) empty.remove();
  appendUser(question);
  const bot = appendBot();
  const bubble = bot.querySelector(".bubble");
  const meta = bot.querySelector(".meta");

  try {
    const res = await fetch("/api/paper/ask/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        paper: state.paper,
        question,
        mode: state.mode,
        k: 5,
      }),
    });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop();
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        let evt;
        try {
          evt = JSON.parse(line.slice(5).trim());
        } catch {
          continue;
        }
        handleEvent(evt, bubble, meta);
      }
    }
  } catch (err) {
    meta.textContent = `请求失败：${err.message}`;
    toast(`论文问答失败：${err.message}`);
  } finally {
    state.busy = false;
    $("send").disabled = false;
    $("conn").textContent = "就绪";
    scrollThread();
  }
}

function handleEvent(evt, bubble, meta) {
  switch (evt.type) {
    case "retrieval":
      setFeatures(evt.features || {});
      break;
    case "trace":
      setRoute(evt);
      break;
    case "status":
      meta.textContent = evt.text;
      break;
    case "delta":
      currentAnswer += evt.text;
      renderAnswer(bubble, currentAnswer);
      scrollThread();
      break;
    case "reset":
      currentAnswer = "";
      renderAnswer(bubble, "");
      break;
    case "escalate":
      meta.textContent = evt.text;
      break;
    case "done": {
      currentAnswer = evt.answer || currentAnswer;
      renderAnswer(bubble, currentAnswer);
      setRoute(evt.trace);
      const u = evt.usage || {};
      meta.textContent =
        `${modeLabel(evt.trace.route)} · ${Math.round(evt.trace.latency_ms)} ms · ¥${(u.cost_cny || 0).toFixed(6)}` +
        ` · ${u.prompt_tokens || 0}+${u.completion_tokens || 0} tokens`;
      setEvidence(evt.anchors || [], evt.report || {});
      updateStats(evt.trace, u);
      if (window.__autoJump && (evt.anchors || []).length) {
        setTimeout(() => focusAnchor(evt.anchors[0].chunk_id), 350);
      }
      break;
    }
    case "error":
      meta.textContent = `出错：${evt.detail}`;
      toast(`论文问答失败：${evt.detail || "未知错误"}`);
      break;
    default:
      break;
  }
}

function updateStats(trace, usage) {
  state.stats.requests += 1;
  if (trace.route === "cloud") state.stats.cloud += 1;
  state.stats.cost += usage.cost_cny || 0;
  $("stat-requests").textContent = state.stats.requests;
  $("stat-cloud").textContent = `${Math.round((state.stats.cloud / state.stats.requests) * 100)}%`;
  $("stat-cost").textContent = `¥${state.stats.cost.toFixed(6)}`;
}

/* ---------------- 交互绑定 ---------------- */

$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("input");
  const q = input.value.trim();
  if (!q) return;
  input.value = "";
  ask(q);
});

$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
});

document.querySelectorAll(".mode").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".mode").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.mode = btn.dataset.mode;
  });
});

document.querySelectorAll(".rail-tab").forEach((btn) => {
  btn.addEventListener("click", () => setRailTab(btn.dataset.rail));
});

document.querySelectorAll(".reader-mode").forEach((btn) => {
  btn.addEventListener("click", () => setReaderMode(btn.dataset.reader));
});

$("ref-filter").addEventListener("input", (e) => {
  state.refFilter = e.target.value || "";
  renderReferences();
});

$("ref-list").addEventListener("click", (e) => {
  const button = e.target.closest("[data-ref-jump]");
  if (!button) return;
  jumpToReference(button.dataset.refJump);
});

$("formula-list").addEventListener("click", (e) => {
  const button = e.target.closest("[data-formula-jump]");
  if (!button) return;
  jumpToFormula(button.dataset.formulaJump);
});

$("bilingual-view").addEventListener("click", (e) => {
  const button = e.target.closest(".inline-cite");
  if (!button) return;
  openReferences((button.dataset.refs || "").split(/\s+/).filter(Boolean));
});

$("bilingual-view").addEventListener("mouseup", () => {
  window.setTimeout(handleSelection, 0);
});

$("translate-selection-btn").addEventListener("click", () => {
  if (state.selection) translateSelection();
});

document.addEventListener("mousedown", (e) => {
  if (!e.target.closest("#selection-popup")) hideSelectionPopup();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    hideSelectionPopup();
    closeTranslation();
    if (!$("version-modal").hidden) cancelVersionUpload();
  }
});

$("translation-close").addEventListener("click", closeTranslation);
$("translation-done").addEventListener("click", closeTranslation);
$("translation-modal").addEventListener("click", (e) => {
  if (e.target === $("translation-modal")) closeTranslation();
});
$("translation-copy").addEventListener("click", copyTranslation);
$("version-close").addEventListener("click", cancelVersionUpload);
$("version-cancel").addEventListener("click", cancelVersionUpload);
$("version-keep-both").addEventListener("click", () => resolveVersionUpload("keep_both"));
$("version-replace").addEventListener("click", () => resolveVersionUpload("replace"));
$("version-modal").addEventListener("click", (e) => {
  if (e.target === $("version-modal")) cancelVersionUpload();
});

$("paper-select").addEventListener("change", async (e) => {
  state.paper = e.target.value;
  lastAnchors = [];
  $("anchors").innerHTML = "";
  $("thread").innerHTML = "";
  $("evidence-hint").textContent = "回答后显示，点击可跳转到原文";
  resetPaperView();
  updateIndexButton();
  try {
    await loadMeta();
  } catch (err) {
    toast(`论文加载失败：${err.message}`);
  }
});

$("upload-input").addEventListener("change", (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = "";
  if (file) uploadPaper(file);
});

$("index-btn").addEventListener("click", () => buildIndex());
$("prev-page").addEventListener("click", () => {
  if (state.readerMode === "page") renderPage(state.page - 1);
});
$("next-page").addEventListener("click", () => {
  if (state.readerMode === "page") renderPage(state.page + 1);
});

document.addEventListener("keydown", (e) => {
  if (state.readerMode !== "page") return;
  if (e.key === "PageDown") renderPage(state.page + 1);
  if (e.key === "PageUp") renderPage(state.page - 1);
});

loadPapers()
  .then(async () => {
    const params = new URLSearchParams(location.search);
    const wantPaper = params.get("paper");
    const about = params.get("ask");
    window.__autoJump = params.get("jump") === "1";
    if (wantPaper && state.papers[wantPaper]) {
      state.paper = wantPaper;
      $("paper-select").value = wantPaper;
    }
    await loadMeta();
    if (about) ask(about);
  })
  .catch((err) => {
    $("conn").textContent = `初始化失败：${err.message}`;
    toast(`初始化失败：${err.message}`);
  });
