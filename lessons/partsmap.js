// 全体部品マップ：<div class="partsmap" data-step="1-1"></div> の位置に描く。
// steps.json の parts を見て「今回足す部品」を点灯、前のステップで足した部品は実線、まだ先の部品は点線。
(async function () {
  const el = document.querySelector(".partsmap");
  if (!el) return;
  const PARTS = [
    // id, ラベル, x, y（ハーネス枠内のチップ位置）
    ["messages", "messages", 0, 0], ["loop", "ループ", 1, 0], ["stop", "終了条件・上限", 2, 0],
    ["tools", "ツール定義", 0, 1], ["exec", "ツール実行", 1, 1], ["context", "コンテキスト管理", 2, 1],
    ["approval", "承認", 0, 2], ["plan", "計画・TODO", 1, 2], ["memory", "前提ファイル・skills", 2, 2],
    ["subagent", "サブエージェント", 3, 2],
  ];
  let steps = [];
  try { steps = await (await fetch("/api/steps")).json(); } catch { return; }
  const id = el.dataset.step;
  const idx = steps.findIndex(s => s.id === id);
  if (idx < 0) return;
  const now = new Set(steps[idx].parts || []);
  const done = new Set(steps.slice(0, idx).flatMap(s => s.parts || []));
  const state = p => now.has(p) ? "now" : done.has(p) ? "done" : "todo";
  const style = {
    now: 'fill="#fff4d6" stroke="#c98a00" stroke-width="2"',
    done: 'fill="#ffffff" stroke="#8a8a84"',
    todo: 'fill="none" stroke="#c9c9c3" stroke-dasharray="4 3"',
  };
  const ink = { now: "#1f1f1c", done: "#1f1f1c", todo: "#a3a39d" };
  const cw = 102, ch = 26, gx = 8, gy = 8, ox = 150, oy = 44;
  const chips = PARTS.map(([p, label, x, y]) => {
    const s = state(p), cx = ox + x * (cw + gx), cy = oy + y * (ch + gy);
    return `<g><rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="5" ${style[s]}/>` +
      `<text x="${cx + cw / 2}" y="${cy + 17}" text-anchor="middle" font-size="11" fill="${ink[s]}"` +
      `${s === "now" ? ' font-weight="600"' : ""}>${label}</text></g>`;
  }).join("");
  const llm = state("llm");
  el.innerHTML = `
<svg viewBox="0 0 680 160" role="img" aria-label="全体部品マップ：このステップで足す部品が点灯している">
  <defs><marker id="pm-a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#8a8a84"/></marker></defs>
  <rect x="8" y="58" width="96" height="44" rx="8" fill="none" stroke="#8a8a84"/>
  <text x="56" y="85" text-anchor="middle" font-size="12" fill="#1f1f1c">人間</text>
  <path d="M104 80H134" stroke="#8a8a84" marker-end="url(#pm-a)"/>
  <rect x="138" y="8" width="458" height="144" rx="10" fill="#f6f6f3" stroke="#d6d6d0"/>
  <text x="150" y="30" font-size="12" font-weight="600" fill="#4a4a46">ハーネス（あなたのPython）</text>
  ${chips}
  <path d="M596 72H610" stroke="#8a8a84" marker-end="url(#pm-a)"/><path d="M612 88H598" stroke="#8a8a84" marker-end="url(#pm-a)"/>
  <rect x="612" y="58" width="60" height="44" rx="8" ${style[llm]}/>
  <text x="642" y="85" text-anchor="middle" font-size="12" fill="${ink[llm]}"${llm === "now" ? ' font-weight="600"' : ""}>LLM</text>
</svg>
<div class="pm-legend"><span class="pm-now">今回足す</span><span class="pm-done">これまでに足した</span><span class="pm-todo">この先</span></div>`;
})();
