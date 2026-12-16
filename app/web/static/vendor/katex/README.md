# Vendored KaTeX (offline)

- Source: `.venv/Lib/site-packages/gradio/templates/frontend/assets/`
  (installed with the project's existing Gradio dependency, KaTeX 0.16.47, MIT License).
- `katex.min.css` ← `katex-iH0AFdcp.css` (font URLs are relative to this directory).
- `katex.min.js` ← `katex-Vhh-h91d.js` (ES module with a default export; loaded lazily
  with dynamic `import()` from `paper.js`).
- All `KaTeX_*` font files are copied unchanged so formulas render without any CDN
  or network access.
- The Gradio-shipped CSS prefixes each selector with `.gradio-container-6-30-0 ` (378
  occurrences). D12 removed that prefix so the styles also apply to `/paper`; all other
  CSS declarations and font files are unchanged.

No other source changes were made to the vendored KaTeX distribution.
