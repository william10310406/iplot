// 模組導覽列（D153）：頁面載入後由「頁面」模組注入（角色 page.top）。用法：(這個檔)(格子的清單)。
// 格子是 {k: "panel" | "parent" | "child", t: 字, i: 圖示的字, d: 滑鼠停著的說明}。
// 所有字都用 textContent 放，名稱裡有 < 也只是字。
(cells) => {
  if (!cells.length || !document.body || document.querySelector("iplot-nav") || document.querySelector('meta[name="iplot-nav"][content="off"]')) return;
  const bar = document.createElement("iplot-nav");
  bar.style.cssText = "all: initial; display: block; flex: none; position: sticky; top: 0; z-index: 2147483647";
  const box = window.getComputedStyle ? window.getComputedStyle(document.body).display : "";
  const fixed = /flex|grid/.test(box);
  if (fixed) bar.style.cssText += "; position: fixed; left: 0; right: 0";  // body 把內容置中（車車）：貼在視窗頂端，不跟著置中
  const root = bar.attachShadow({mode: "closed"});
  const style = document.createElement("style");
  style.textContent = `
    div { display: flex; align-items: center; gap: 2px; min-height: 32px; box-sizing: border-box; padding: 4px 6px;
          overflow-x: auto; overflow-y: hidden; white-space: nowrap; background: #f3f3f5; color: #222;
          border-bottom: 1px solid #d4d4da; color-scheme: light dark; scrollbar-width: thin;
          scrollbar-color: rgba(128, 128, 128, 0.45) transparent;
          font: 13px/1 -apple-system, "Segoe UI", system-ui, sans-serif; }
    div::-webkit-scrollbar { height: 6px; }
    div::-webkit-scrollbar-track { background: transparent; }
    div::-webkit-scrollbar-thumb { background: rgba(128, 128, 128, 0.45); border-radius: 3px; }
    button { font: inherit; color: inherit; background: none; border: 0; border-radius: 6px; padding: 5px 8px;
             cursor: pointer; flex: none; scroll-margin-inline: 12px; }
    button:hover, button:focus-visible { background: rgba(128, 128, 128, 0.22); outline: none; }
    .parent { color: #b3261e; }
    i { width: 1px; height: 16px; margin: 0 4px; background: rgba(128, 128, 128, 0.4); flex: none; }
    @media (prefers-color-scheme: dark) {
      div { background: #2a2a2f; color: #eee; border-color: #444; }
      .parent { color: #ff8a80; }
    }`;
  const row = document.createElement("div");
  cells.forEach((cell, n) => {
    if (n && cells[n - 1].k !== cell.k) row.append(document.createElement("i"));
    const button = document.createElement("button");
    button.className = cell.k;
    button.title = cell.d;
    button.textContent = (cell.i ? cell.i + " " : "") + cell.t;
    button.addEventListener("click", () => {
      try { window.pywebview.api._iplot_nav(n); } catch (e) { /* 頁面的 api 還沒好：再按一次 */ }
    });
    row.append(button);
  });
  root.append(style, row);
  document.body.prepend(bar);
  if (fixed) {  // 貼在頂端就不占位子：body 上緣讓出那一排的高度，高度隨捲軸或視窗寬度變化時一併同步
    const body = document.body, pad = window.getComputedStyle(body).paddingTop || "0px";
    const sync = () => { body.style.paddingTop = `calc(${pad} + ${bar.getBoundingClientRect().height}px)`; };
    body.style.boxSizing = "border-box";  // 頁面設了 height: 100% 或 100vh 的，讓出來的高度從裡面扣，不多出捲軸
    sync();
    if (typeof ResizeObserver === "function") new ResizeObserver(sync).observe(bar);
  }
}
