/* Agent 工作台：POST SSE 驱动，零依赖。
 *
 * 三个原则：
 * 1. 所有模型/工具文本都用 textContent 写入，防注入；
 * 2. 思考过程与答案分离：plan / tool_call / tool_result 独立渲染；
 * 3. 协议与 /api/agent/stream 完全一致，后续换 Multi-Agent 不改前端。
 */

const state = {
  busy: false,
  plan: null,
  currentAnswer: "",
  currentBot: null,
  toolItems: new Map(),
  requests: 0,
  tools: 0,
  tokens: 0,
  cost: 0,
};

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function setAgentStatus(text) {
  $("agent-status").textContent = text;
}

function setConn(text) {
  $("conn").textContent = text;
}

function scrollThread() {
  const thread = $("thread");
  thread.scrollTop = thread.scrollHeight;
}

function scrollThinking() {
  const body = document.querySelector(".thinking-body");
  if (body) body.scrollTop = body.scrollHeight;
}

/* ---------------- 思考过程 ---------------- */

const STATUS_LABEL = { pending: "待执行", running: "执行中", done: "完成", error: "失败" };

function renderPlan(plan) {
  state.plan = plan;
  const list = $("plan-list");
  list.replaceChildren();
  const steps = (plan && plan.steps) || [];
  if (!steps.length) {
    list.appendChild(el("li", "empty-line", "规划器尚未返回步骤"));
    return;
  }
  steps.forEach((step) => {
    const li = el("li", "plan-step");
    li.dataset.step = step.step_id || "";
    li.dataset.status = step.status || "pending";
    const top = el("div", "plan-top");
    top.appendChild(el("span", "step-id", (step.step_id || "").toUpperCase()));
    top.appendChild(el("span", "step-title", step.title || step.kind || "步骤"));
    top.appendChild(el("span", "step-status", STATUS_LABEL[step.status] || step.status || "待执行"));
    li.appendChild(top);
    if (step.tool) {
      li.appendChild(el("div", "step-tool", `tool → ${step.tool}`));
    } else if (step.kind === "synthesis") {
      li.appendChild(el("div", "step-tool", "tool → 执行器合成答案"));
    }
    if (step.expected_output) {
      li.appendChild(el("div", "step-expected", step.expected_output));
    }
    list.appendChild(li);
  });
  scrollThinking();
}

function argsText(args) {
  try {
    const text = JSON.stringify(args || {});
    return text.length > 220 ? `${text.slice(0, 217)}…` : text;
  } catch {
    return "{}";
  }
}

function toolSummary(evt) {
  if (!evt.ok) return evt.error || "工具执行失败";
  const data = evt.data || {};
  const tool = evt.tool || "";
  switch (tool) {
    case "list_papers":
      return `${data.count || 0} 篇论文`;
    case "search_corpus": {
      const hits = data.hits || [];
      const pages = hits.slice(0, 2).map((h) => `p.${h.page} ${h.paper}`).join(" · ");
      return `${data.count || 0} 条片段${pages ? ` · ${pages}` : ""}`;
    }
    case "read_section":
      return `${(data.chunks || []).length} 个原文片段`;
    case "graph_neighbors": {
      const rows = data.neighbors || [];
      return `${rows.length} 个邻接节点 · ${rows.slice(0, 3).map((r) => r.title).join(" / ")}`;
    }
    case "future_work":
      return `${data.count || 0} 条未来工作候选`;
    case "survey":
      return `${(data.sections || []).length} 节 · ${(data.evidence || []).length} 条来源 · ${data.stats?.future?.clusters || 0} 组 Future Work`;
    case "read_outline":
      return `标题树 ${(data.outline || []).length} 项 · 章节 ${(data.sections || []).length} 段`;
    case "read_references":
      return `References ${data.total || 0} 条 · 当前 ${(data.references || []).length} 条`;
    case "citation_context":
      return `${data.count || 0} 条引用边 · ${(data.edges || []).slice(0, 2).map((row) => `${row.quality_score || 0}`).join(" / ")}`;
    case "graph_rank":
      return `${(data.rows || []).length} 篇核心论文 · ${data.method || "pagerank"}`;
    case "read_tables":
      return `${(data.tables || []).length} 个表格`;
    case "arxiv_search":
    case "recommend_papers":
      return `${data.count || 0} 条外部候选${data.mode ? ` · ${data.mode}` : ""}`;
    case "arxiv_status":
      return `缓存 ${data.cache_exists ? data.generated_at || "已有" : "未生成"} · ${data.paper_candidates || 0} 条推荐候选`;
    case "compare_versions": {
      const a = data.abstract || {};
      return `摘要相似度 ${a.similarity} · 新增 ${a.added_total || 0} 句 / 删减 ${a.removed_total || 0} 句`;
    }
    case "check_repo": {
      const repos = data.repos || [];
      if (!data.found && !repos.length) return data.message || "没找到 GitHub 仓库";
      return `${repos.length} 个仓库 · ${repos.map((r) => r.repo).join(" / ")}`;
    }
    case "csv_to_tikz":
    case "csv_to_mermaid":
    case "csv_to_matplotlib":
      return `${data.format} · ${data.chart_type} · ${data.rows} 行${data.caption ? " · 含图注" : ""}`;
    case "paper_framework":
      return `${(data.sections || []).length} 节 · ${data.source_count || 0} 条原文来源 · ${(data.gaps || []).length} 项待补充`;
    case "academic_translate":
      return `${data.direction || "en-zh"} · ${(data.translation || "").length} 字符`;
    default:
      return JSON.stringify(data).slice(0, 220);
  }
}

function addToolCall(evt) {
  const list = $("tool-list");
  const empty = list.querySelector(".empty-line");
  if (empty) empty.remove();
  const item = el("div", "tool-item");
  item.dataset.step = evt.step_id || "";
  const head = el("div", "tool-head");
  head.appendChild(el("span", "tool-name", evt.tool || "tool"));
  head.appendChild(el("span", "tool-state", "调用中…"));
  item.appendChild(head);
  item.appendChild(el("div", "tool-args", argsText(evt.arguments)));
  list.appendChild(item);
  state.toolItems.set(evt.step_id || `${evt.tool}-${Date.now()}`, item);
  scrollThinking();
}

function addToolResult(evt) {
  const item = state.toolItems.get(evt.step_id || "");
  if (!item) return;
  item.dataset.ok = evt.ok ? "true" : "false";
  const stateLabel = item.querySelector(".tool-state");
  if (stateLabel) stateLabel.textContent = evt.ok ? `完成 · ${Math.round(evt.elapsed_ms || 0)} ms` : "失败";
  item.appendChild(el("div", "tool-summary", toolSummary(evt)));
  state.tools += 1;
}

function renderGuard(report) {
  const box = $("guard-box");
  const input = report.input || report || {};
  const lines = [];
  let tone = "ok";
  if (input.blocked) {
    lines.push(`输入：已阻断（${(input.flags || []).join(", ")}）`);
    tone = "bad";
  } else {
    lines.push("输入：通过（未命中注入/密钥规则）");
  }
  if (report.invalid_refs && report.invalid_refs.length) {
    lines.push(`引用：无效 ${report.invalid_refs.join(", ")}`);
    tone = "bad";
  } else if (report.has_citations) {
    lines.push(`引用：通过（${(report.cited_ids || []).join(", ")}）`);
  } else if (report.missing_citations) {
    lines.push("引用：回答未标注 [E#]，需要人工复核");
    tone = tone === "bad" ? tone : "warn";
  } else if (report.citation_valid) {
    lines.push("引用：无需 [E#] 引用，或已安全拒答");
  }
  if (report.refused) lines.push("策略：证据不足/安全拒答");
  box.textContent = lines.join("\n");
  box.dataset.state = tone;
}

/* ---------------- 对话渲染 ---------------- */

function appendUser(text) {
  const wrap = el("div", "msg user");
  const bubble = el("div", "bubble", text);
  wrap.appendChild(bubble);
  $("thread").appendChild(wrap);
  scrollThread();
}

function appendBot() {
  const wrap = el("div", "msg bot");
  const bubble = el("div", "bubble");
  bubble.appendChild(el("span", "caret"));
  const meta = el("div", "meta");
  const evidence = el("div", "evidence-list");
  wrap.appendChild(bubble);
  wrap.appendChild(meta);
  wrap.appendChild(evidence);
  $("thread").appendChild(wrap);
  scrollThread();
  return { wrap, bubble, meta, evidence };
}

function appendInline(target, text) {
  if (!text) return;
  const token = /(\[E\d+\]|\*\*[\s\S]+?\*\*|`[^`]+`)/g;
  let last = 0;
  let match;
  while ((match = token.exec(text))) {
    if (match.index > last) {
      target.appendChild(document.createTextNode(text.slice(last, match.index)));
    }
    const piece = match[0];
    if (/^\[E\d+\]$/.test(piece)) {
      const cite = el("span", "cite", piece);
      cite.title = "对应下方证据卡片";
      cite.addEventListener("click", () => {
        const card = target.closest(".msg")?.querySelector(`.evidence-card[data-eid="${piece.slice(1, -1)}"]`);
        if (card) card.scrollIntoView({ block: "nearest", behavior: "smooth" });
      });
      target.appendChild(cite);
    } else if (piece.startsWith("**")) {
      target.appendChild(el("strong", "", piece.slice(2, -2)));
    } else {
      target.appendChild(el("code", "", piece.slice(1, -1)));
    }
    last = token.lastIndex;
  }
  if (last < text.length) target.appendChild(document.createTextNode(text.slice(last)));
}

function renderMarkdownText(target, text) {
  const lines = String(text || "").split(/\r?\n/);
  const flushParagraph = () => {
    if (!paragraph.length) return;
    const block = el("div", "md-paragraph");
    appendInline(block, paragraph.join("\n"));
    target.appendChild(block);
    paragraph = [];
  };
  const closeList = () => {
    list = null;
    listType = "";
  };
  let paragraph = [];
  let list = null;
  let listType = "";
  lines.forEach((line) => {
    const trimmed = line.trim();
    if (!trimmed) {
      flushParagraph();
      closeList();
      return;
    }
    const heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      flushParagraph();
      closeList();
      const level = Math.min(4, heading[1].length);
      const node = el(`h${Math.min(5, level + 2)}`, "md-heading");
      appendInline(node, heading[2]);
      target.appendChild(node);
      return;
    }
    const unordered = trimmed.match(/^[-*]\s+(.+)$/);
    const ordered = trimmed.match(/^\d+[.)]\s+(.+)$/);
    if (unordered || ordered) {
      flushParagraph();
      const type = unordered ? "ul" : "ol";
      if (!list || listType !== type) {
        list = el(type, "md-list");
        listType = type;
        target.appendChild(list);
      }
      const item = el("li");
      appendInline(item, (unordered || ordered)[1]);
      list.appendChild(item);
      return;
    }
    closeList();
    paragraph.push(line);
  });
  flushParagraph();
}

function renderAnswer(bubble, text) {
  bubble.replaceChildren();
  const source = String(text || "");
  const fence = /```[^\n]*\n?([\s\S]*?)```/g;
  let last = 0;
  let match;
  while ((match = fence.exec(source))) {
    if (match.index > last) renderMarkdownText(bubble, source.slice(last, match.index));
    const pre = el("pre", "code-block");
    pre.appendChild(el("code", "", match[1].replace(/\s+$/, "")));
    bubble.appendChild(pre);
    last = fence.lastIndex;
  }
  if (last < source.length) renderMarkdownText(bubble, source.slice(last));
  if (!bubble.childNodes.length) bubble.appendChild(el("span", "caret"));
}

function evidenceKind(section) {
  if (section === "generated_code") return "generated-code";
  if (section === "citation_graph") return "citation-graph";
  return "";
}

function renderEvidence(container, rows) {
  container.replaceChildren();
  (rows || []).forEach((row) => {
    const card = el("div", `evidence-card ${evidenceKind(row.section || "")}`);
    card.dataset.eid = row.id || "";
    card.appendChild(el("span", "eid", row.id || "E?"));
    const title = row.title || row.paper || "未命名证据";
    card.appendChild(el("span", "etitle", `${title} · p.${row.page || 0}`));
    card.appendChild(el("span", "epage", row.section || row.paper || ""));
    container.appendChild(card);
  });
}

function updateStats(done) {
  state.requests += 1;
  const usage = done.usage || {};
  state.tokens += Number(usage.prompt_tokens || 0) + Number(usage.completion_tokens || 0);
  state.cost += Number(usage.cost_cny || 0);
  $("stat-requests").textContent = state.requests;
  $("stat-tools").textContent = state.tools;
  $("stat-tokens").textContent = state.tokens;
  $("stat-cost").textContent = `¥${state.cost.toFixed(6)}`;
}

/* ---------------- 事件处理 ---------------- */

function handleEvent(evt, bot) {
  switch (evt.type) {
    case "plan":
      renderPlan(evt.plan || {});
      setAgentStatus("规划完成");
      break;
    case "plan_update":
      renderPlan(evt.plan || {});
      break;
    case "tool_call":
      setAgentStatus(`调用工具：${evt.tool}`);
      addToolCall(evt);
      break;
    case "tool_result":
      addToolResult(evt);
      setAgentStatus(evt.ok ? "工具结果已回填" : "工具返回错误，继续尝试");
      break;
    case "synthesis_start":
      setAgentStatus("综合证据，生成答案");
      break;
    case "guardrail":
      renderGuard(evt.report || {});
      setAgentStatus("Guardrails 已阻断请求");
      break;
    case "token":
      state.currentAnswer += evt.text || "";
      renderAnswer(bot.bubble, state.currentAnswer);
      scrollThread();
      break;
    case "error":
      bot.meta.textContent = `阶段 ${evt.stage || "agent"} 出错：${evt.detail || ""}`;
      setAgentStatus("出现错误，查看右侧提示");
      break;
    case "done": {
      const done = evt;
      state.currentAnswer = done.answer || state.currentAnswer;
      renderAnswer(bot.bubble, state.currentAnswer);
      const usage = done.usage || {};
      const guard = done.guardrails || {};
      bot.meta.textContent =
        `${done.model || "model"} · ${Math.round(done.latency_ms || 0)} ms · ` +
        `${(usage.prompt_tokens || 0) + (usage.completion_tokens || 0)} tokens · ` +
        `¥${Number(usage.cost_cny || 0).toFixed(6)}`;
      renderEvidence(bot.evidence, done.evidence || []);
      const combined = { ...guard, input: guard.input || {} };
      renderGuard(combined);
      if (done.plan) renderPlan(done.plan);
      updateStats(done);
      setAgentStatus("完成");
      setConn("就绪");
      scrollThread();
      break;
    }
    default:
      break;
  }
}

/* ---------------- 请求 ---------------- */

async function ask(question) {
  if (state.busy || !question.trim()) return;
  state.busy = true;
  $("send").disabled = true;
  $("new-session").disabled = true;
  $("input").disabled = true;
  setConn("Agent 运行中…");
  setAgentStatus("接收任务");
  $("guard-box").textContent = "等待输入与引用校验…";
  $("guard-box").dataset.state = "";
  $("tool-list").replaceChildren(el("div", "empty-line", "尚未调用工具"));
  state.toolItems.clear();
  state.currentAnswer = "";
  const empty = $("empty");
  if (empty) empty.remove();
  appendUser(question);
  state.currentBot = appendBot();
  renderAnswer(state.currentBot.bubble, "");

  try {
    const res = await fetch("/api/agent/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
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
        handleEvent(evt, state.currentBot);
      }
    }
  } catch (err) {
    state.currentBot.meta.textContent = `请求失败：${err.message}`;
    setAgentStatus("请求失败");
    setConn("请求失败");
  } finally {
    state.busy = false;
    $("send").disabled = false;
    $("new-session").disabled = false;
    $("input").disabled = false;
    $("input").focus();
  }
}

/* ---------------- 初始化 ---------------- */

async function loadHealth() {
  try {
    const res = await fetch("/api/agent/health");
    const data = await res.json();
    const planner = data.planner === "function_calling" ? "Function Calling" : "规则规划";
    $("planner-chip").textContent = `规划器：${planner} · ${(data.tools || []).length} 工具`;
    $("model-hint").textContent = `${data.synthesis_model || "—"} · ${data.papers || 0} 篇语料`;
  } catch {
    $("model-hint").textContent = "无法读取 Agent 状态";
  }
}

$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("input");
  const question = input.value.trim();
  if (!question) return;
  input.value = "";
  ask(question);
});

$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
});

$("new-session").addEventListener("click", () => {
  if (!state.busy) window.location.href = "/agent";
});

$("thread").addEventListener("click", (e) => {
  const example = e.target.closest(".example");
  if (!example || state.busy) return;
  $("input").value = example.dataset.q || "";
  $("input").focus();
});

loadHealth().then(() => {
  const params = new URLSearchParams(location.search);
  const askQuestion = params.get("ask");
  if (askQuestion) ask(askQuestion);
});
