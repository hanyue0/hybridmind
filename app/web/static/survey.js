/* D8：自动综述页面。零依赖，读取 /api/survey 与 /api/survey/ai。 */

const $ = (id) => document.getElementById(id);
const state = {
  survey: null,
  aiAvailable: false,
  busy: false,
};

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

function formatTime(value) {
  if (!value) return "未知";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false });
}

function citationButton(sourceId, label) {
  return `<button type="button" class="cite-btn" data-source="${escapeHtml(sourceId)}">${escapeHtml(label)}</button>`;
}

function richText(text, citationMap = {}) {
  let escaped = escapeHtml(text);
  escaped = escaped.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
  return escaped.replace(/\[E(\d+)\]/g, (_, number) => {
    const aiId = `E${number}`;
    const sourceId = citationMap[aiId] || aiId;
    const label = sourceId !== aiId ? `${aiId}→${sourceId}` : aiId;
    return citationButton(sourceId, label);
  });
}

function renderBlocks(text, citationMap = {}) {
  const lines = String(text || "").split(/\r?\n/);
  const html = [];
  let paragraph = [];
  let list = [];

  const flushParagraph = () => {
    if (!paragraph.length) return;
    html.push(`<p>${paragraph.map((line) => richText(line, citationMap)).join("<br>")}</p>`);
    paragraph = [];
  };
  const flushList = () => {
    if (!list.length) return;
    html.push(`<ul>${list.map((line) => `<li>${richText(line, citationMap)}</li>`).join("")}</ul>`);
    list = [];
  };

  lines.forEach((line) => {
    const trimmed = line.trim();
    if (!trimmed) {
      flushParagraph();
      flushList();
      return;
    }
    if (trimmed.startsWith("- ")) {
      flushParagraph();
      list.push(trimmed.slice(2));
      return;
    }
    flushList();
    if (trimmed.startsWith("#")) {
      flushParagraph();
      html.push(`<p><b>${richText(trimmed.replace(/^#+\s*/, ""), citationMap)}</b></p>`);
      return;
    }
    paragraph.push(line);
  });
  flushParagraph();
  flushList();
  return html.join("");
}

function renderStats(data) {
  const stats = data.stats || {};
  const graph = stats.graph || {};
  const future = stats.future || {};
  const cards = [
    [stats.documents, "份 PDF"],
    [stats.works, "篇独立工作"],
    [stats.pages, "页"],
    [stats.chunks, "个检索片段"],
    [graph.edges, "条引用边"],
    [graph.with_contexts, "条有正文上下文"],
    [future.clusters, "组 Future Work"],
    [future.resolved, "组达到已解决阈值"],
    [graph.avg_quality, "平均引用含金量"],
    [stats.theme_count, "个主题社区"],
    [future.missing_external, "组尚无外部候选"],
    [stats.external_count, "条外部最新候选"],
  ];
  $("survey-stats").innerHTML = cards
    .map(([value, label]) => `<div class="stat-card"><b>${escapeHtml(value ?? "—")}</b><span>${escapeHtml(label)}</span></div>`)
    .join("");
}

function renderMeta(data) {
  const stats = data.stats || {};
  const future = stats.future || {};
  const lines = [
    `综述生成：${formatTime(data.generated_at)}`,
    `arXiv 缓存：${formatTime(stats.arxiv_generated_at)}`,
    `Future Work 合并/已解决阈值：${future.similarity_threshold ?? "—"} / ${future.resolved_threshold ?? "—"}`,
    `AI 模型：${state.aiAvailable ? data.ai_model || "已配置" : "未配置（使用本地结构化综述）"}`,
  ];
  $("survey-meta").textContent = lines.join("\n");
  $("ai-note").textContent = state.aiAvailable
    ? `AI 综述稿会调用 ${data.ai_model || "云端模型"}，仅基于本地图谱与缓存证据生成，并继续做 [E#] 引用校验。`
    : "当前未配置云端模型，AI 综述稿不可用；左侧结构化综述完全本地生成，可直接使用。";
}

function renderSources(evidence) {
  const container = $("survey-sources");
  if (!evidence.length) {
    container.innerHTML = '<p class="muted-line">这份综述没有来源卡片。</p>';
    return;
  }
  container.innerHTML = evidence
    .map((item) => {
      const location = [
        item.paper || "",
        item.page ? `p.${item.page}` : "",
        item.section || "",
      ]
        .filter(Boolean)
        .join(" · ");
      const link = item.href
        ? `<a class="source-link" href="${escapeHtml(item.href)}" target="_blank" rel="noopener">打开来源</a>`
        : "";
      return `<article class="source-card" id="src-${escapeHtml(item.id)}">
        <div class="source-head">
          <span class="source-id">${escapeHtml(item.id)}</span>
          <span class="source-title">${escapeHtml(item.title || "")}</span>
        </div>
        <div class="source-meta">${escapeHtml(location)}</div>
        <div class="source-text">${escapeHtml(item.text || "")}</div>
        ${link ? `<div style="margin-top:6px">${link}</div>` : ""}
      </article>`;
    })
    .join("");
  $("source-count").textContent = `${evidence.length} 条来源`;
}

function renderSurvey(data) {
  state.survey = data;
  state.aiAvailable = Boolean(data.ai_available);
  $("ai-btn").disabled = !state.aiAvailable;
  $("ai-btn").title = state.aiAvailable ? "调用云端模型生成 AI 综述稿" : "未配置云端模型";
  renderStats(data);
  renderMeta(data);

  const sections = (data.sections || [])
    .map(
      (section) => `<section class="survey-section" id="sec-${escapeHtml(section.id)}">
        <h3>${escapeHtml(section.title)}</h3>
        <div class="section-body">${renderBlocks(section.body)}</div>
      </section>`
    )
    .join("");
  $("survey-content").innerHTML = `
    <div class="survey-hero">
      <h2>${escapeHtml(data.title)}</h2>
      <p class="survey-summary">${renderBlocks(data.summary)}</p>
      <div class="survey-generated">自动汇总：引用图谱 + Future Work 语义聚类 + arXiv 追踪缓存；外部候选需人工核验。</div>
    </div>
    <div id="ai-slot"></div>
    ${sections}`;
  renderSources(data.evidence || []);
  $("ai-slot").innerHTML = "";
  $("survey-status").textContent = `${data.stats?.graph?.nodes || 0} 节点 / ${data.stats?.graph?.edges || 0} 边`;
  $("main-status").textContent = `${(data.sections || []).length} 节 · ${(data.evidence || []).length} 条来源`;
}

function focusSource(sourceId) {
  const target = document.getElementById(`src-${sourceId}`);
  if (!target) return;
  document.querySelectorAll(".source-card.active").forEach((node) => node.classList.remove("active"));
  target.classList.add("active");
  target.scrollIntoView({ behavior: "smooth", block: "center" });
}

function readOptions() {
  return {
    top_k: Number($("top-k").value || 5),
    max_future: Number($("max-future").value || 5),
    max_external: Number($("max-external").value || 5),
  };
}

function paramsFrom(options) {
  return new URLSearchParams({
    top_k: String(options.top_k),
    max_future: String(options.max_future),
    max_external: String(options.max_external),
  });
}

async function loadSurvey() {
  if (state.busy) return;
  state.busy = true;
  $("generate-btn").disabled = true;
  $("survey-status").textContent = "生成中…";
  $("main-status").textContent = "正在汇总引用图谱与缓存…";
  setConn("正在生成自动综述…");
  try {
    const options = readOptions();
    const res = await fetch(`/api/survey?${paramsFrom(options).toString()}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    renderSurvey(data);
    setConn("自动综述已生成");
  } catch (err) {
    $("survey-status").textContent = "生成失败";
    $("main-status").textContent = "失败";
    $("survey-content").innerHTML = `<div class="survey-empty">综述生成失败：${escapeHtml(err.message)}</div>`;
    setConn(`综述生成失败：${err.message}`);
  } finally {
    state.busy = false;
    $("generate-btn").disabled = false;
  }
}

async function generateAI() {
  if (!state.aiAvailable || state.busy) return;
  state.busy = true;
  const button = $("ai-btn");
  button.disabled = true;
  button.textContent = "生成中…";
  setConn("正在生成 AI 综述稿…");
  try {
    const options = readOptions();
    const res = await fetch("/api/survey/ai", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(options),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    const guards = data.guardrails || {};
    const citationMap = data.citation_map || {};
    const hasCitationMap = Object.keys(citationMap).length > 0;
    const invalid = (guards.invalid_refs || []).join("、");
    const guardText = guards.citation_valid === false
      ? `引用校验未通过${invalid ? `：${invalid}` : ""}`
      : "引用校验通过";
    const citationRows = (data.citations || [])
      .map((item) => {
        const mapped = citationMap[item.eid] || "未映射";
        return `<li>${escapeHtml(item.eid)} → ${escapeHtml(mapped)} · ${escapeHtml(item.title || item.paper || "")}</li>`;
      })
      .join("");
    $("ai-slot").innerHTML = `<article class="ai-panel">
      <h3>AI 综述稿</h3>
      <div class="ai-meta">模型：${escapeHtml(data.model || "未知")} · ${escapeHtml(guardText)}${hasCitationMap ? " · 已把 AI 引用映射回综述来源" : ""}</div>
      <div class="ai-answer">${renderBlocks(data.answer, citationMap)}</div>
      ${citationRows ? `<div class="ai-citations"><h4>AI 引用来源</h4><ul>${citationRows}</ul></div>` : ""}
    </article>`;
    setConn("AI 综述稿已生成；请结合右侧来源核验");
  } catch (err) {
    $("ai-slot").innerHTML = `<article class="ai-panel"><h3>AI 综述稿生成失败</h3><div class="ai-answer">${escapeHtml(err.message)}</div></article>`;
    setConn(`AI 综述失败：${err.message}`);
  } finally {
    state.busy = false;
    button.disabled = !state.aiAvailable;
    button.textContent = "AI 综述稿";
  }
}

async function copyMarkdown() {
  if (!state.survey) return;
  const button = $("copy-btn");
  const text = state.survey.markdown || "";
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    button.textContent = "已复制";
    setTimeout(() => { button.textContent = "复制 Markdown"; }, 1400);
    setConn("Markdown 已复制");
  } catch (err) {
    setConn(`复制失败：${err.message}`);
  }
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-source]");
  if (!button) return;
  focusSource(button.dataset.source);
});

$("generate-btn").addEventListener("click", loadSurvey);
$("ai-btn").addEventListener("click", generateAI);
$("copy-btn").addEventListener("click", copyMarkdown);
loadSurvey();
