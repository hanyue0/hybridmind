/* D9 全局错误边界：给所有科研前端页面一个可解释的错误提示。 */

(function () {
  let toastTimer = null;

  function ensureToast() {
    let node = document.getElementById("hm-toast");
    if (!node) {
      node = document.createElement("div");
      node.id = "hm-toast";
      node.className = "hm-toast";
      node.setAttribute("role", "alert");
      node.hidden = true;
      document.body.appendChild(node);
    }
    return node;
  }

  function toast(message, ms = 6000) {
    const node = ensureToast();
    node.textContent = String(message || "页面发生错误");
    node.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      node.hidden = true;
    }, ms);
  }

  function describe(reason) {
    if (!reason) return "页面脚本异常";
    if (typeof reason === "string") return reason;
    if (reason.message) return reason.message;
    return "页面脚本异常";
  }

  window.HybridMind = { toast };

  window.addEventListener("error", (event) => {
    toast(`页面脚本异常：${describe(event.error || event.message)}`);
  });

  window.addEventListener("unhandledrejection", (event) => {
    toast(`异步请求异常：${describe(event.reason)}`);
  });
})();
