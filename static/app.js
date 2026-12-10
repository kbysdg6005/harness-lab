// Harness Lab 画面。フレームワークなし。
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const store = {
  get: (k, d) => { try { return JSON.parse(localStorage.getItem("hl." + k)) ?? d; } catch { return d; } },
  set: (k, v) => localStorage.setItem("hl." + k, JSON.stringify(v)),
};

const S = {
  steps: [], step: null, config: {},
  code: "", carry: { id: "", code: "" }, view: "code",
  traces: [], selTrace: null, output: [],
  mode: store.get("mode", "socratic"), ask: { sid: "", items: [] }, quote: "",
  generating: false, running: false,
};

// ---------- 通信（NDJSON を1行ずつ受け取る） ----------
async function streamND(url, body, onEvent, signal) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  const reader = r.body.getReader(), dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i); buf = buf.slice(i + 1);
      if (line.trim()) onEvent(JSON.parse(line));
    }
  }
}
const api = (u, opt) => fetch(u, opt).then((r) => r.json());

function busy(btn, on, label) {
  btn.setAttribute("aria-busy", on ? "true" : "false");
  btn.disabled = on;
  if (label != null) btn.querySelector(".txt").textContent = label;
}
function ticker(fn) { const t0 = Date.now(); fn(0); const h = setInterval(() => fn((Date.now() - t0) / 1000), 200); return () => clearInterval(h); }
const nearBottom = (el) => el.scrollHeight - el.scrollTop - el.clientHeight < 40;

// ---------- 起動・ステップ切り替え ----------
async function init() {
  [S.config, S.steps] = await Promise.all([api("/api/config"), api("/api/steps")]);
  const sel = $("#stepSel");
  const groups = {};
  for (const s of S.steps) {
    groups[s.phase] ??= sel.appendChild(Object.assign(document.createElement("optgroup"), { label: s.phase }));
    groups[s.phase].append(new Option(`${s.id}  ${s.title}`, s.id));
  }
  const c = S.config, note = $("#configNote");
  if (!c.has_key) { note.textContent = ".env に LLM_API_KEY がありません（生成・実行ができません）"; note.classList.add("warn"); }
  else note.textContent = `生成 ${c.gen_model}・実行 ${c.model}${c.ask_available ? "" : "・質問パネル：claude が見つかりません（.env の CLAUDE_PATH で指定）"}`;
  setMode(S.mode);
  bind();
  const first = store.get("step", S.steps[0].id);
  await loadStep(S.steps.some((s) => s.id === first) ? first : S.steps[0].id);
}

async function loadStep(id) {
  S.step = S.steps.find((s) => s.id === id);
  store.set("step", id);
  $("#stepSel").value = id;
  const i = S.steps.indexOf(S.step);
  $("#prevStep").disabled = i <= 0;
  $("#nextStep").disabled = i >= S.steps.length - 1;
  document.title = `${id} ${S.step.title} · Harness Lab`;
  $("#lesson").src = `/lessons/${id}.html`;
  $("#instruction").value = store.get("instr." + id, S.step.instruction);
  $("#logStep").textContent = `${id} ${S.step.title}`;

  const d = await api(`/api/code/${id}`);
  S.carry = d.carry;
  $("#revertBtn").disabled = !d.has_prev;
  $("#diffTab").disabled = !S.carry.code;
  $("#diffTab").title = S.carry.code ? `${S.carry.id} のコードとの差分` : "引き継ぎ元のコードがありません";
  codeEl().placeholder = S.carry.code
    ? `「生成」を押すと、${S.carry.id} のコードを引き継いで改修したコードがここに流れてきます`
    : "「生成」を押すと、ここにコードが流れてきます";
  $("#askInput").placeholder = "質問する（教材・コード・出力・選択中のトレースを添付）";
  setCode(d.code);
  setView(S.view === "diff" && S.carry.code ? "diff" : "code");

  S.output = store.get("out." + id, []);
  renderOutput();
  setRunStatus(store.get("status." + id, null));

  S.traces = await api(`/api/traces/${id}`);
  S.selTrace = null;
  renderTraces();

  S.ask = store.get("ask." + id, { sid: "", items: [] });
  renderAsk();
}

// ---------- エディタ（★ハイライト付き） ----------
const codeEl = () => $("#code");

function focusMap(lines) {
  // ★行とその直後のブロック（空行・次の★・浅いインデント・8行のどれかまで）に印を付ける
  const cls = new Array(lines.length).fill(""), marks = [];
  const indent = (l) => l.match(/^\s*/)[0].length;
  lines.forEach((l, i) => {
    const m = l.match(/#\s*★\s*(.+)/);
    if (!m) return;
    marks.push({ line: i, name: m[1].trim() });
    cls[i] = "fm";
    const base = indent(l);
    for (let j = i + 1; j < lines.length; j++) {
      const t = lines[j];
      if (!t.trim() || /#\s*★/.test(t) || indent(t) < base || j - i > 8) break;
      cls[j] = "f";
    }
  });
  return { cls, marks };
}

function renderHL(flash = new Set()) {
  const lines = S.code.split("\n");
  const { cls, marks } = focusMap(lines);
  $("#hl").innerHTML = lines.map((l, i) => `<div class="${cls[i]}${flash.has(i) ? " flash" : ""}">${esc(l) || " "}</div>`).join("");
  $("#gutter").innerHTML = lines.map((_, i) => `<div class="${cls[i] ? "f" : ""}">${i + 1}</div>`).join("");
  renderFocusChips(marks);
  syncScroll();
}

function renderFocusChips(marks) {
  const norm = (s) => s.replace(/\s+/g, "");
  const box = $("#focusChips");
  box.innerHTML = "";
  if (!S.code.trim()) return;
  for (const f of S.step.focus || []) {
    const hit = marks.find((m) => norm(m.name).includes(norm(f)));
    const b = document.createElement("button");
    b.className = "chip" + (hit ? "" : " missing");
    b.textContent = "★ " + f;
    if (hit) { b.title = `${hit.line + 1}行目へ`; b.onclick = () => jumpTo(hit.line); }
    else { b.disabled = true; b.title = "生成コードにこの ★ マーカーがありません。もう一度生成するか、手で足してください"; }
    box.append(b);
  }
}

function jumpTo(line) {
  setView("code");
  const ta = codeEl(), lines = S.code.split("\n");
  const pos = lines.slice(0, line).reduce((a, l) => a + l.length + 1, 0);
  ta.focus();
  ta.setSelectionRange(pos, pos + lines[line].length);
  ta.scrollTop = Math.max(0, line * 20 - ta.clientHeight / 3);
  syncScroll();
}

function syncScroll() {
  const ta = codeEl();
  $("#hl").scrollTop = ta.scrollTop; $("#hl").scrollLeft = ta.scrollLeft;
  $("#gutter").scrollTop = ta.scrollTop;
}

function setCode(text, { flashFrom } = {}) {
  S.code = text;
  if (codeEl().value !== text) codeEl().value = text;
  let flash = new Set();
  if (flashFrom != null && flashFrom.trim()) {
    let bi = 0;
    for (const op of diffLines(flashFrom.split("\n"), text.split("\n"))) {
      if (op.t === "add") flash.add(bi);
      if (op.t !== "del") bi++;
    }
  }
  renderHL(flash);
  if (S.view === "diff") renderDiff();
}

let saveTimer;
function saveSoon() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveNow, 600);
}
function saveNow() {
  clearTimeout(saveTimer);
  return fetch(`/api/code/${S.step.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code: S.code }) });
}

// ---------- 差分（前ステップのコードと） ----------
function diffLines(a, b) {
  const n = a.length, m = b.length, L = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const out = []; let i = 0, j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { out.push({ t: "same", s: a[i] }); i++; j++; }
    else if (L[i + 1][j] >= L[i][j + 1]) out.push({ t: "del", s: a[i++] });
    else out.push({ t: "add", s: b[j++] });
  }
  while (i < n) out.push({ t: "del", s: a[i++] });
  while (j < m) out.push({ t: "add", s: b[j++] });
  return out;
}

function renderDiff() {
  if (!S.code.trim()) {
    $("#diff").innerHTML = `<div class="info">このステップのコードはまだありません。「生成」を押すと ${esc(S.carry.id)} のコードを引き継いで改修し、ここに差分が出ます。</div>`;
    return;
  }
  const ops = diffLines(S.carry.code.split("\n"), S.code.split("\n"));
  const add = ops.filter((o) => o.t === "add").length, del = ops.filter((o) => o.t === "del").length;
  $("#diff").innerHTML = `<div class="info">${esc(S.carry.id)} のコード → このステップ　<b>+${add}</b> 行 / <b>−${del}</b> 行</div>` +
    ops.map((o) => `<div class="${o.t}">${esc(o.s) || " "}</div>`).join("");
}

function setView(v) {
  S.view = v;
  document.querySelectorAll("[data-view]").forEach((b) => b.setAttribute("aria-checked", b.dataset.view === v));
  $("#editor").hidden = v !== "code";
  $("#diff").hidden = v !== "diff";
  if (v === "diff") renderDiff();
}

// ---------- 生成 ----------
async function generate(instructionOverride) {
  if (S.generating || S.running) return;
  const btn = $("#genBtn"), old = S.code;
  S.generating = true;
  busy(btn, true);
  const ta = codeEl();
  ta.readOnly = true;
  setView("code");
  let streamed = "";
  const stop = ticker((s) => (btn.querySelector(".txt").textContent = `生成中 ${s.toFixed(0)}秒`));
  try {
    await streamND(`/api/generate/${S.step.id}`, {
      instruction: instructionOverride || $("#instruction").value,
      current_code: S.code,
      last_output: $("#withOutput").checked || instructionOverride ? outputText() : "",
    }, (ev) => {
      if (ev.type === "delta") {
        streamed += ev.text;
        S.code = streamed; ta.value = streamed;
        renderHL();
        ta.scrollTop = ta.scrollHeight; syncScroll();
      } else if (ev.type === "done") {
        setCode(ev.code, { flashFrom: old });
        ta.scrollTop = 0; syncScroll();
        $("#revertBtn").disabled = !old.trim();
        const u = ev.usage || {};
        setRunStatus({ cls: "", text: `生成 ${ev.elapsed}秒${u.total_tokens ? `・${u.total_tokens} tokens` : ""}${ev.missing_focus.length ? `・★不足 ${ev.missing_focus.length}` : ""}` }, false);
      } else if (ev.type === "error") throw new Error(ev.message);
    });
  } catch (e) {
    setCode(old);
    setRunStatus({ cls: "err", text: "生成に失敗：" + e.message }, false);
  } finally {
    stop();
    ta.readOnly = false;
    S.generating = false;
    busy(btn, false, "生成");
  }
}

async function revert() {
  const r = await fetch(`/api/revert/${S.step.id}`, { method: "POST" });
  if (!r.ok) return;
  const old = S.code;
  setCode((await r.json()).code, { flashFrom: old });
}

// ---------- 実行 ----------
function outputText() { return S.output.map((o) => (o.k === "e" ? o.t : o.k === "o" ? o.t : "")).join(""); }

function renderOutput() {
  const el = $("#output");
  el.innerHTML = "";
  for (const o of S.output) appendOut(o, false);
}
function appendOut(o, scroll = true) {
  const el = $("#output"), stick = nearBottom(el);
  const last = el.lastElementChild;
  if (last && last.dataset.k === o.k) last.append(o.t);
  else {
    const sp = document.createElement("span");
    sp.dataset.k = o.k; sp.className = o.k === "e" ? "e" : o.k === "s" ? "sys" : "";
    sp.textContent = o.t; el.append(sp);
  }
  if (scroll && stick) el.scrollTop = el.scrollHeight;
}
function pushOut(k, t) { const o = { k, t }; S.output.push(o); appendOut(o); }

function setRunStatus(st, persist = true) {
  const el = $("#runStatus");
  el.textContent = st ? st.text : "";
  el.className = "run-status " + (st ? st.cls : "");
  $("#fixBtn").hidden = !(st && st.fix);
  if (persist) store.set("status." + S.step.id, st);
}

async function run() {
  if (S.running || S.generating || !S.code.trim()) return;
  const btn = $("#runBtn");
  S.running = true;
  busy(btn, true);
  $("#stopBtn").hidden = false;
  S.output = []; renderOutput();
  S.traces = []; S.selTrace = null; renderTraces();
  let exit = null, sawErr = false;
  const stop = ticker((s) => setRunStatus({ cls: "", text: `実行中 ${s.toFixed(1)}秒・API呼び出し ${S.traces.length}回` }, false));
  try {
    await saveNow();
    await streamND(`/api/run/${S.step.id}`, { code: S.code }, (ev) => {
      if (ev.type === "out") pushOut("o", ev.text);
      else if (ev.type === "err") { sawErr = true; pushOut("e", ev.text); }
      else if (ev.type === "trace") addTrace(ev.trace);
      else if (ev.type === "exit") exit = ev;
    });
  } catch (e) {
    pushOut("e", "実行できません：" + e.message + "\n");
    exit = { returncode: -1, elapsed: 0 };
  } finally {
    stop();
    S.running = false;
    busy(btn, false);
    $("#stopBtn").hidden = true;
  }
  const failed = !exit || exit.returncode !== 0 || /Traceback \(most recent call last\)/.test(outputText());
  if (exit?.reason) pushOut("s", `\n— ${exit.reason}\n`);
  setRunStatus(failed
    ? { cls: "err", text: `エラー（終了コード ${exit?.returncode ?? "?"}・${exit?.elapsed ?? 0}秒）`, fix: true }
    : { cls: "ok", text: `完了 ${exit.elapsed}秒・API呼び出し ${S.traces.length}回${sawErr ? "・stderr あり" : ""}` });
  store.set("out." + S.step.id, S.output.slice(-2000));
}

// ---------- トレース ----------
const tokTotal = (t) => (t.response?.usage?.prompt_tokens || 0) + (t.response?.usage?.completion_tokens || 0);

function renderTraces() {
  $("#trace").innerHTML = "";
  S.traces.forEach((t, i) => $("#trace").append(cardEl(t, S.traces[i - 1])));
  updateScale();
}

function addTrace(t) {
  const el = $("#trace"), stick = nearBottom(el);
  S.traces.push(t);
  el.append(cardEl(t, S.traces[S.traces.length - 2]));
  updateScale();
  if (stick) el.lastElementChild.scrollIntoView({ block: "end", behavior: "smooth" });
}

function updateScale() {
  // トークン棒は全カード同じ目盛り（いちばん大きい呼び出しを100%）
  const max = Math.max(1, ...S.traces.map(tokTotal));
  document.querySelectorAll(".card").forEach((c, i) => {
    const u = S.traces[i]?.response?.usage || {};
    c.querySelector(".tok .in").style.width = `${(100 * (u.prompt_tokens || 0)) / max}%`;
    c.querySelector(".tok .out").style.width = `${(100 * (u.completion_tokens || 0)) / max}%`;
  });
  const sum = S.traces.reduce((a, t) => { const u = t.response?.usage || {}; a.i += u.prompt_tokens || 0; a.o += u.completion_tokens || 0; return a; }, { i: 0, o: 0 });
  $("#traceSum").textContent = S.traces.length ? `${S.traces.length}回・入力 ${sum.i.toLocaleString()} / 出力 ${sum.o.toLocaleString()} tokens` : "";
}

function msgEl(m, idx, isNew) {
  const d = document.createElement("div");
  d.className = "msg" + (isNew ? " new" : "");
  let html = `<div class="role"><span class="idx">[${idx}]</span>${esc(m.role)}${m.tool_call_id ? ` <span class="idx">← ${esc(m.tool_call_id)}</span>` : ""}</div>`;
  const content = typeof m.content === "string" ? m.content : m.content == null ? "" : JSON.stringify(m.content, null, 1);
  if (content) html += `<div class="body">${esc(content)}</div>`;
  for (const c of m.tool_calls || []) html += `<div class="call">→ ${esc(c.function?.name)}(${esc(c.function?.arguments)})  <span class="idx">${esc(c.id)}</span></div>`;
  d.innerHTML = html;
  return d;
}

function cardEl(t, prev) {
  const card = document.createElement("article");
  card.className = "card";
  const req = t.request || {}, msgs = req.messages || [];
  const res = t.response?.choices?.[0] || {}, u = t.response?.usage || {};
  // 前の呼び出しと先頭から一致する分＝既存、それ以降＝今回増えた分
  const pm = prev?.request?.messages || [];
  let k = 0;
  while (k < pm.length && k < msgs.length && JSON.stringify(pm[k]) === JSON.stringify(msgs[k])) k++;
  const fin = t.error ? "err" : res.finish_reason || "?";
  card.innerHTML = `
    <div class="card-head" title="クリックで選択（質問に添付）">
      <span class="n">#${t.n}</span>
      <span class="meta">${esc(t.t || "")}・${t.elapsed ?? "?"}秒・messages ${msgs.length}件${req.tools ? `・tools ${req.tools.length}` : ""}</span>
      <span class="fin ${esc(fin)}">${t.error ? `エラー ${t.status ?? ""}` : esc(fin)}</span>
    </div>
    <div class="tok"><span class="in"></span><span class="out"></span></div>
    <div class="tok-n">入力 ${u.prompt_tokens ?? "?"}・出力 ${u.completion_tokens ?? "?"} tokens</div>`;
  const sec = (title) => { const s = document.createElement("div"); s.className = "sec"; s.innerHTML = `<div class="sec-t">${title}</div>`; card.append(s); return s; };

  const sm = sec(`送った messages（<span style="color:var(--new-line)">■</span> 前回から増えた ${msgs.length - k}件）`);
  if (k > 0) {
    const det = document.createElement("details");
    det.innerHTML = `<summary>前回と同じ ${k}件</summary>`;
    msgs.slice(0, k).forEach((m, i) => det.append(msgEl(m, i, false)));
    sm.append(det);
  }
  msgs.slice(k).forEach((m, i) => sm.append(msgEl(m, k + i, true)));
  if (req.tools) {
    const det = document.createElement("details");
    det.innerHTML = `<summary>tools 定義 ${req.tools.length}個（${esc(req.tools.map((x) => x.function?.name).join(", "))}）</summary><pre class="json">${esc(JSON.stringify(req.tools, null, 1))}</pre>`;
    sm.append(det);
  }
  const sr = sec("返ってきたもの");
  if (t.error) sr.insertAdjacentHTML("beforeend", `<div class="errtxt">${esc(t.error)}</div>`);
  else {
    const r = msgEl(res.message || {}, "返答", false);
    r.classList.add("resp");
    sr.append(r);
  }
  const det = document.createElement("details");
  det.innerHTML = `<summary>生のJSON（リクエスト／レスポンス）</summary><pre class="json">${esc(JSON.stringify({ request: req, response: t.response }, null, 1))}</pre>`;
  card.append(det);

  card.querySelector(".card-head").onclick = () => {
    const on = S.selTrace !== t;
    document.querySelectorAll(".card.sel").forEach((c) => c.classList.remove("sel"));
    S.selTrace = on ? t : null;
    card.classList.toggle("sel", on);
    $("#askInput").placeholder = on ? `質問する（トレース #${t.n} を添付）` : "質問する（教材・コード・出力・選択中のトレースを添付）";
  };
  return card;
}

// ---------- 質問パネル ----------
function setMode(m) {
  S.mode = m; store.set("mode", m);
  document.querySelectorAll("[data-mode]").forEach((b) => b.setAttribute("aria-checked", b.dataset.mode === m));
}
function openAsk(on) {
  $("#ask").dataset.open = on; $("#askToggle").setAttribute("aria-expanded", on);
}
function md(s) {
  // 最小限：```ブロック、`コード`、**太字**
  return esc(s).replace(/```[\w-]*\n?([\s\S]*?)(```|$)/g, (_, c) => `<pre>${c}</pre>`)
    .replace(/`([^`\n]+)`/g, "<code>$1</code>").replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>");
}
function renderAsk() {
  const log = $("#askLog");
  log.innerHTML = S.ask.items.map((it) => `<div class="qa"><div class="q">${esc(it.q)}</div><div class="a">${md(it.a)}${it.err ? `<div class="err">${esc(it.err)}</div>` : ""}</div></div>`).join("");
  log.scrollTop = log.scrollHeight;
}
function setQuote(t) {
  S.quote = t.trim().slice(0, 2000);
  $("#quote").hidden = !S.quote;
  $("#quoteText").textContent = S.quote;
}

async function ask(e) {
  e?.preventDefault();
  const q = $("#askInput").value.trim(), btn = $("#askBtn");
  if (!q || btn.disabled) return;
  if (!S.config.ask_available) { alertAsk("claude コマンドが見つかりません。PowerShell で `where.exe claude` を実行し、出てきたパスを .env の CLAUDE_PATH に書いて start.bat を再起動してください"); return; }
  openAsk(true);
  const item = { q: S.quote ? `「${S.quote.slice(0, 80)}${S.quote.length > 80 ? "…" : ""}」\n${q}` : q, a: "" };
  S.ask.items.push(item);
  renderAsk();
  const aEl = $("#askLog").lastElementChild.querySelector(".a");
  aEl.classList.add("pending");
  $("#askInput").value = ""; autoGrow();
  busy(btn, true);
  try {
    await streamND("/api/ask", {
      step_id: S.step.id, question: q, mode: S.mode, session_id: S.ask.sid, quote: S.quote,
      code: S.code, output: outputText().slice(-4000), trace: S.selTrace,
    }, (ev) => {
      if (ev.type === "delta") { item.a += ev.text; aEl.innerHTML = md(item.a); }
      else if (ev.type === "done") { if (ev.is_error) item.err = ev.text || "質問に失敗しました"; else { if (ev.text) item.a += ev.text; if (ev.session_id) S.ask.sid = ev.session_id; } }
      else if (ev.type === "error") item.err = ev.message;
      const log = $("#askLog"); if (nearBottom(log)) log.scrollTop = log.scrollHeight;
    });
  } catch (err) { item.err = err.message; }
  finally {
    busy(btn, false);
    setQuote("");
    store.set("ask." + S.step.id, { sid: S.ask.sid, items: S.ask.items.slice(-40) });
    renderAsk();
  }
}
function alertAsk(msg) { openAsk(true); S.ask.items.push({ q: "（送れませんでした）", a: "", err: msg }); renderAsk(); }
function autoGrow() { const t = $("#askInput"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 120) + "px"; }

function hookSelection(doc, root) {
  root.addEventListener("mouseup", () => {
    const t = doc.getSelection().toString();
    if (t.trim().length > 1) setQuote(t);
  });
}

// ---------- 音声入力（Chrome の Web Speech API。押している間だけ） ----------
function setupMic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = $("#micBtn"), input = $("#askInput");
  if (!SR) return;  // 非対応ブラウザではボタンを出さない
  btn.hidden = false;
  let rec = null, holding = false, base = "", finalText = "";
  const show = (interim = "") => { input.value = base + finalText + interim; autoGrow(); };
  const begin = () => {
    rec = new SR();
    rec.lang = "ja-JP"; rec.continuous = true; rec.interimResults = true;
    rec.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        if (e.results[i].isFinal) finalText += e.results[i][0].transcript;
        else interim += e.results[i][0].transcript;
      }
      show(interim);
    };
    rec.onerror = (e) => { if (e.error === "not-allowed") { holding = false; alertAsk("マイクの使用が許可されていません（アドレスバー左のアイコンから許可）"); } };
    rec.onend = () => { if (holding) begin(); else { show(); btn.setAttribute("aria-pressed", "false"); } };  // 無音で切れても押している間は再開
    rec.start();
  };
  const start = (e) => {
    e.preventDefault();
    if (holding) return;
    holding = true; base = input.value ? input.value.replace(/\s*$/, " ") : ""; finalText = "";
    btn.setAttribute("aria-pressed", "true");
    begin();
  };
  const stop = () => { if (!holding) return; holding = false; rec?.stop(); input.focus(); };
  btn.addEventListener("pointerdown", start);
  btn.addEventListener("pointerup", stop);
  btn.addEventListener("pointerleave", stop);
  btn.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && !e.repeat) start(e); });
  btn.addEventListener("keyup", (e) => { if (e.key === " " || e.key === "Enter") stop(); });
}

// ---------- 学習ログ ----------
async function openLog() {
  const rows = (await api("/api/log")).filter((r) => r.step === S.step.id);
  $("#logPast").innerHTML = rows.length ? `<div class="sec-t">このステップの記録</div>` + rows.map((r) =>
    `<div class="row"><b>${esc(r.date)}</b>${r.happened} ／ ${r.why} ／ ${r.existing}</div>`).join("") : "";
  $("#logDlg").showModal();
  $("#logHappened").focus();
}
async function saveLog(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const f = ["logHappened", "logWhy", "logExisting"].map((id) => $("#" + id));
  if (f.some((x) => !x.value.trim())) { f.find((x) => !x.value.trim()).focus(); return; }
  busy($("#logSave"), true);
  await fetch("/api/log", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ step_id: S.step.id, happened: f[0].value, why: f[1].value, existing: f[2].value }) });
  busy($("#logSave"), false);
  f.forEach((x) => (x.value = ""));
  openLog();
}

// ---------- イベント ----------
function bind() {
  $("#stepSel").onchange = (e) => loadStep(e.target.value);
  $("#prevStep").onclick = () => loadStep(S.steps[S.steps.indexOf(S.step) - 1].id);
  $("#nextStep").onclick = () => loadStep(S.steps[S.steps.indexOf(S.step) + 1].id);
  $("#instruction").oninput = (e) => store.set("instr." + S.step.id, e.target.value);
  $("#genBtn").onclick = () => generate();
  $("#revertBtn").onclick = revert;
  $("#runBtn").onclick = run;
  $("#stopBtn").onclick = () => fetch("/api/stop", { method: "POST" });
  $("#fixBtn").onclick = () => generate("直前の実行結果のエラーを直して。原因に関係する所だけを変える。");
  document.querySelectorAll("[data-view]").forEach((b) => (b.onclick = () => !b.disabled && setView(b.dataset.view)));
  document.querySelectorAll("[data-mode]").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));

  const ta = codeEl();
  ta.addEventListener("input", () => { if (ta.readOnly) return; S.code = ta.value; renderHL(); saveSoon(); });
  ta.addEventListener("scroll", syncScroll);
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !e.ctrlKey) { e.preventDefault(); document.execCommand("insertText", false, "    "); }
  });

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.key === "Enter" && document.activeElement !== $("#askInput")) { e.preventDefault(); run(); }
    if (e.ctrlKey && e.key.toLowerCase() === "s") { e.preventDefault(); saveNow(); }
  });

  $("#askForm").onsubmit = ask;
  $("#askInput").addEventListener("input", autoGrow);
  $("#askInput").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) ask(e); });
  $("#askInput").addEventListener("focus", () => S.ask.items.length && openAsk(true));
  $("#askToggle").onclick = () => openAsk($("#ask").dataset.open !== "true");
  $("#askNew").onclick = () => { S.ask = { sid: "", items: [] }; store.set("ask." + S.step.id, S.ask); renderAsk(); };
  $("#quoteClear").onclick = () => setQuote("");
  $("#lesson").addEventListener("load", () => {
    const doc = $("#lesson").contentDocument;
    if (doc) hookSelection(doc, doc);
  });
  hookSelection(document, $("#trace"));
  hookSelection(document, $("#output"));

  setupMic();
  $("#logBtn").onclick = openLog;
  $("#logForm").addEventListener("submit", saveLog);
}

init();
