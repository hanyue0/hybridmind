/* D9 首页：读取只读统计，失败时保留静态兜底文案。 */

(function () {
  const container = document.getElementById("home-stats");
  if (!container) return;

  function card(value, label) {
    return `<div class="home-stat"><b>${value}</b><span>${label}</span></div>`;
  }

  async function loadStats() {
    try {
      const [surveyRes, healthRes] = await Promise.all([
        fetch("/api/survey?top_k=1&max_future=1&max_external=1"),
        fetch("/api/agent/health"),
      ]);
      if (!surveyRes.ok || !healthRes.ok) return;
      const survey = await surveyRes.json();
      const health = await healthRes.json();
      const stats = survey.stats || {};
      const graph = stats.graph || {};
      const tools = (health.tools || []).length;
      container.innerHTML = [
        card(stats.documents ?? "—", "份 PDF"),
        card(stats.pages ?? "—", "页"),
        card(tools || "—", "个 Agent 工具"),
        card(graph.edges ?? "—", "条引用边"),
      ].join("");
    } catch (err) {
      // 首页静态数字是 D8 的兜底；失败时保留，不让首页白屏。
      console.warn("home stats unavailable", err);
    }
  }

  loadStats();
})();
