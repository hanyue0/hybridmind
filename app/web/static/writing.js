/* D10 科研写作与图表工作台：论文框架 / 学术翻译 / CSV→Matplotlib + Caption */

(function () {
  const $ = (id) => document.getElementById(id);

  const TAB_META = {
    outline: { form: "论文框架", result: "论文框架" },
    translate: { form: "学术翻译", result: "学术译文" },
    chart: { form: "CSV → 图表并写图注", result: "图表与图注" },
  };

  const state = {
    tab: "outline",
    outlineMarkdown: "",
    chartCode: "",
    chartCaption: "",
  };

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[ch]));
  }

  function setStatus(node, text, tone) {
    if (!node) return;
    node.textContent = text || "";
    if (tone) node.dataset.state = tone;
    else delete node.dataset.state;
  }

  function setBusy(button, busy, busyText) {
    if (!button) return;
    if (busy) {
      button.dataset.label = button.dataset.label || button.textContent;
      button.textContent = busyText || "处理中…";
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
    } else {
      button.textContent = button.dataset.label || button.textContent;
      delete button.dataset.label;
      button.disabled = false;
      button.removeAttribute("aria-busy");
    }
  }

  async function api(url, body) {
    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch (error) {
      throw new Error("网络请求失败，请确认服务仍在运行");
    }
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok) {
      const detail = data && data.detail;
      if (typeof detail === "string") throw new Error(detail);
      if (Array.isArray(detail)) {
        throw new Error(detail.map((row) => row.msg || JSON.stringify(row)).join("；"));
      }
      throw new Error(`请求失败（HTTP ${response.status}）`);
    }
    return data;
  }

  function renderError(container, message) {
    container.innerHTML = `<div class="error-box">${esc(message)}</div>`;
  }

  function renderLoading(container, message) {
    container.innerHTML = `<div class="loading-line">${esc(message)}</div>`;
  }

  function activateTab(name) {
    state.tab = TAB_META[name] ? name : "outline";
    document.querySelectorAll(".writing-tab").forEach((tab) => {
      const active = tab.dataset.tab === state.tab;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".writing-panel").forEach((panel) => {
      panel.hidden = panel.dataset.panel !== state.tab;
    });
    document.querySelectorAll(".result-panel").forEach((panel) => {
      panel.hidden = panel.dataset.result !== state.tab;
    });
    const meta = TAB_META[state.tab];
    $("form-title").textContent = meta.form;
    $("result-title").textContent = meta.result;
    setStatus($("form-status"), "等待输入", "");
    setStatus($("result-status"), "等待生成", "");
  }

  function chip(text, className) {
    return `<span class="chip${className ? ` ${className}` : ""}">${esc(text)}</span>`;
  }

  function copyText(text, button) {
    if (!text) return;
    const done = () => {
      const old = button.textContent;
      button.textContent = "已复制";
      setTimeout(() => { button.textContent = old; }, 1400);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(() => {
        window.HybridMind && window.HybridMind.toast("复制失败，请手动选择文本");
      });
      return;
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
      done();
    } catch (error) {
      window.HybridMind && window.HybridMind.toast("复制失败，请手动选择文本");
    }
    document.body.removeChild(area);
  }

  /* ---------------- 论文框架 ---------------- */

  function sourceHtml(row) {
    return `<div class="source-item">
      <span class="source-id">[${esc(row.id)}]</span>
      <b>${esc(row.title || row.paper)}</b>
      <span class="source-meta">${esc(row.paper)} · p.${esc(row.page)} · ${esc(row.section || "未标注章节")} · ${esc(row.chunk_id)}</span>
      ${esc(row.text || "")}
    </div>`;
  }

  function renderOutline(data) {
    const container = $("result-outline");
    const notes = (data.notes || []).map((note) => `<li>${esc(note)}</li>`).join("");
    const titles = (data.title_suggestions || [])
      .map((title) => `<li>${esc(title)}</li>`)
      .join("");
    const sourceCount = Number(data.source_count || 0);
    const gapCount = (data.gaps || []).length;
    const sections = (data.sections || []).map((section) => {
      const points = (section.points || []).map((point) => `<li>${esc(point)}</li>`).join("");
      const evidence = (section.evidence || []).map(sourceHtml).join("");
      const gaps = (section.gaps || []).map((gap) => `<p class="result-note warn">${esc(gap)}</p>`).join("");
      return `<article class="result-card${section.evidence && section.evidence.length ? "" : " gap"}">
        <h3>${esc(section.title)}</h3>
        <div class="section-label">写作要点</div>
        <ul class="result-list">${points}</ul>
        ${evidence ? `<div class="section-label">可用原文证据 ${chip(`${section.evidence.length} 条`, "accent")}</div>${evidence}` : ""}
        ${gaps}
      </article>`;
    }).join("");
    const references = (data.reference_candidates || []).map((row) => {
      const year = row.year ? `（${row.year}）` : "";
      return `<li>${esc(row.title)}${esc(year)}<span class="source-meta">${esc(row.name)}${row.arxiv_id ? ` · arXiv:${esc(row.arxiv_id)}` : ""}</span></li>`;
    }).join("");
    const filteredNote = data.filtered_sources
      ? `<p class="result-note">二次相关性过滤移除了 ${esc(data.filtered_sources)} 条检索结果，避免把无关片段当作证据。</p>`
      : "";
    container.innerHTML = `
      <h2 class="result-title">${esc(data.title || "论文框架草稿")}</h2>
      <div class="result-meta">
        ${chip(`主题：${data.topic || ""}`, "accent")}
        ${chip(`来源 ${sourceCount} 条`)}
        ${chip(`待补充 ${gapCount} 项`, gapCount ? "warn" : "")}
        ${data.paper ? chip(`聚焦：${data.paper.title || data.paper.name}`) : ""}
      </div>
      ${notes ? `<ul class="result-list">${notes}</ul>` : ""}
      ${filteredNote}
      ${sourceCount ? "" : `<div class="result-note warn">当前语料没有检索到足够相关的来源；所有章节保留为“待补充”，不补造内容。</div>`}
      <div class="result-card">
        <h3>题目候选（需人工确认）</h3>
        <ul class="result-list">${titles}</ul>
      </div>
      ${sections}
      ${references ? `<article class="result-card"><h3>参考文献候选（仅本地语料）</h3><ul class="result-list">${references}</ul></article>` : ""}
      <details class="result-details">
        <summary>查看 Markdown（可复制到提纲/笔记）</summary>
        <pre class="code-box">${esc(data.markdown || "")}</pre>
      </details>
    `;
    state.outlineMarkdown = data.markdown || "";
    $("outline-copy").disabled = !state.outlineMarkdown;
    container.scrollTop = 0;
  }

  $("panel-outline").addEventListener("submit", async (event) => {
    event.preventDefault();
    const container = $("result-outline");
    const button = $("outline-run");
    const topic = $("outline-topic").value.trim();
    if (!topic) {
      setStatus($("form-status"), "请先输入论文主题", "error");
      return;
    }
    setBusy(button, true, "检索并整理中…");
    setStatus($("form-status"), "检索本地 20 篇语料并映射章节…", "busy");
    setStatus($("result-status"), "生成中", "busy");
    renderLoading(container, "正在检索证据、按章节组织写作要点并生成框架…");
    try {
      const data = await api("/api/writing/outline", {
        topic,
        language: $("outline-language").value,
        paper: $("outline-paper").value.trim(),
        max_sources: Number($("outline-max-sources").value || 8),
      });
      renderOutline(data);
      setStatus($("form-status"), "已完成", "ok");
      setStatus($("result-status"), `来源 ${data.source_count || 0} 条 · 待补充 ${(data.gaps || []).length} 项`, "ok");
    } catch (error) {
      renderError(container, error.message || String(error));
      setStatus($("form-status"), "失败", "error");
      setStatus($("result-status"), "生成失败", "error");
    } finally {
      setBusy(button, false);
    }
  });

  $("outline-example").addEventListener("click", () => {
    $("outline-topic").value = "RAG 检索增强生成";
    $("outline-language").value = "zh";
    $("outline-max-sources").value = "8";
    $("outline-paper").value = "rag_2005.11401";
    activateTab("outline");
    $("outline-topic").focus();
  });

  $("outline-copy").addEventListener("click", () => copyText(state.outlineMarkdown, $("outline-copy")));

  /* ---------------- 学术翻译 ---------------- */

  const translateText = $("translate-text");
  translateText.addEventListener("input", () => {
    $("translate-count").textContent = String(translateText.value.length);
  });

  function renderTranslation(data) {
    const meta = [
      chip(data.direction === "zh-en" ? "中译英" : "英译中", "accent"),
      chip(data.provider === "cloud" ? "云端模型" : "本地模型"),
      data.cached ? chip("缓存命中") : "",
      data.model ? chip(data.model) : "",
    ].join("");
    $("result-translate").innerHTML = `
      <h2 class="result-title">学术译文</h2>
      <div class="result-meta">${meta}</div>
      <p class="result-note">译文仅作写作辅助；公式、数字与引用标记请对照原文复核。</p>
      <pre class="translation-box">${esc(data.translation || "")}</pre>
      <div class="result-actions">
        <button class="btn ghost" id="translate-copy-inline" type="button">复制译文</button>
      </div>
    `;
    $("translate-copy").disabled = false;
    $("result-translate").scrollTop = 0;
    const inline = $("translate-copy-inline");
    if (inline) {
      inline.addEventListener("click", () => copyText(data.translation || "", inline));
    }
  }

  $("panel-translate").addEventListener("submit", async (event) => {
    event.preventDefault();
    const container = $("result-translate");
    const button = $("translate-run");
    const text = translateText.value.trim();
    if (!text) {
      setStatus($("form-status"), "请先粘贴待翻译文本", "error");
      return;
    }
    setBusy(button, true, "翻译中…");
    setStatus($("form-status"), "调用翻译模型…", "busy");
    setStatus($("result-status"), "翻译中", "busy");
    renderLoading(container, "正在翻译，保留段落、公式与引用标记…");
    try {
      const data = await api("/api/writing/translate", {
        text,
        direction: $("translate-direction").value,
        paper: $("translate-paper").value.trim(),
      });
      renderTranslation(data);
      setStatus($("form-status"), "已完成", "ok");
      setStatus($("result-status"), `${data.provider === "cloud" ? "云端" : "本地"} · ${data.translation ? data.translation.length : 0} 字符`, "ok");
    } catch (error) {
      renderError(container, error.message || String(error));
      setStatus($("form-status"), "失败", "error");
      setStatus($("result-status"), "翻译失败", "error");
    } finally {
      setBusy(button, false);
    }
  });

  $("translate-example").addEventListener("click", () => {
    translateText.value = "Retrieval-augmented generation (RAG) combines a parametric language model with an external retrieval index. The retriever selects evidence, and the generator conditions on both the question and the retrieved passages. This design can improve factuality, but it also introduces new failure modes when the retrieved evidence is irrelevant or contradictory.";
    $("translate-direction").value = "en-zh";
    $("translate-count").textContent = String(translateText.value.length);
    $("translate-paper").value = "";
    activateTab("translate");
    translateText.focus();
  });

  $("translate-copy").addEventListener("click", () => {
    const node = document.querySelector("#result-translate .translation-box");
    copyText(node ? node.textContent : "", $("translate-copy"));
  });

  /* ---------------- CSV → 图表 ---------------- */

  function renderChart(data) {
    const container = $("result-chart");
    const code = data.code || "";
    const caption = data.caption || "";
    const image = data.image_data_url || "";
    const label = data.chart_type === "line" ? "折线图" : "柱状图";
    container.innerHTML = `
      <h2 class="result-title">${esc(label)} · 图 ${esc(data.figure_number || 1)}</h2>
      <div class="result-meta">
        ${chip(data.chart_type === "line" ? "line" : "bar", "accent")}
        ${chip(`标签列 ${data.label_column || ""}`)}
        ${chip(`数值列 ${data.value_column || ""}`)}
        ${chip(`${data.rows || 0} 行`)}
        ${chip(data.caption_language === "en" ? "English caption" : "中文图注")}
      </div>
      ${image ? `<div class="chart-stage"><img src="${esc(image)}" alt="CSV 生成的 ${esc(label)}" /></div>` : `<div class="result-note warn">服务端未返回图片预览，仍可复制下方代码在本地重跑。</div>`}
      <div class="section-label">Figure Caption</div>
      <div class="caption-box">${esc(caption)}</div>
      <div class="result-actions">
        ${image ? `<a class="btn" href="${esc(image)}" download="figure.png">下载 PNG</a>` : ""}
        <button class="btn ghost" id="chart-copy-inline" type="button">复制图注</button>
      </div>
      <details class="result-details" open>
        <summary>Matplotlib 代码（数值来自 CSV）</summary>
        <pre class="code-box">${esc(code)}</pre>
      </details>
    `;
    state.chartCode = code;
    state.chartCaption = caption;
    $("chart-copy").disabled = !code;
    container.scrollTop = 0;
    const inline = $("chart-copy-inline");
    if (inline) {
      inline.addEventListener("click", () => copyText(caption, inline));
    }
  }

  $("panel-chart").addEventListener("submit", async (event) => {
    event.preventDefault();
    const container = $("result-chart");
    const button = $("chart-run");
    const csv = $("chart-csv").value.trim();
    if (!csv) {
      setStatus($("form-status"), "请先粘贴 CSV 数据", "error");
      return;
    }
    setBusy(button, true, "渲染中…");
    setStatus($("form-status"), "解析 CSV 并渲染 PNG…", "busy");
    setStatus($("result-status"), "渲染中", "busy");
    renderLoading(container, "正在解析真实数值、生成代码与图注，并渲染 PNG…");
    try {
      const data = await api("/api/visualize/csv", {
        csv_text: csv,
        label_column: $("chart-label-column").value.trim(),
        value_column: $("chart-value-column").value.trim(),
        chart_type: $("chart-type").value,
        title: $("chart-title").value.trim(),
        caption_hint: $("chart-caption-hint").value.trim(),
        figure_number: Number($("chart-figure-number").value || 1),
        caption_language: $("chart-caption-language").value,
      });
      renderChart(data);
      setStatus($("form-status"), "已完成", "ok");
      setStatus($("result-status"), `${data.chart_type === "line" ? "折线图" : "柱状图"} · 图注已生成`, "ok");
    } catch (error) {
      renderError(container, error.message || String(error));
      setStatus($("form-status"), "失败", "error");
      setStatus($("result-status"), "渲染失败", "error");
    } finally {
      setBusy(button, false);
    }
  });

  $("chart-example").addEventListener("click", () => {
    $("chart-csv").value = [
      "model,accuracy",
      "BERT,0.71",
      "RoBERTa,0.78",
      "DeBERTa,0.80",
      "GPT-4,0.86",
    ].join("\n");
    $("chart-type").value = "bar";
    $("chart-title").value = "Model accuracy comparison";
    $("chart-caption-hint").value = "不同模型在准确率上的对比";
    $("chart-label-column").value = "";
    $("chart-value-column").value = "";
    $("chart-caption-language").value = "zh";
    $("chart-figure-number").value = "1";
    activateTab("chart");
    $("chart-csv").focus();
  });

  $("chart-copy").addEventListener("click", () => copyText(state.chartCode, $("chart-copy")));

  /* ---------------- 页签、示例与快捷键 ---------------- */

  document.querySelectorAll(".writing-tab").forEach((tab) => {
    tab.addEventListener("click", () => activateTab(tab.dataset.tab));
  });

  document.querySelectorAll(".writing-panel").forEach((form) => {
    form.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        if (form.requestSubmit) form.requestSubmit();
        else form.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    });
  });

  fetch("/api/papers")
    .then((response) => response.ok ? response.json() : null)
    .then((data) => {
      if (!data || !Array.isArray(data.papers)) return;
      $("paper-options").innerHTML = data.papers
        .map((paper) => `<option value="${esc(paper.name)}">${esc(paper.title || paper.name)}</option>`)
        .join("");
    })
    .catch(() => {});

  activateTab("outline");
})();
