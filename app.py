"""Harness Lab: 教材 / コード・出力 / トレース の3カラム学習ツール（ローカル専用）

役割は3つ。
1. 生成：課題＋指示＋前ステップのコードを LLM に1回渡し、学習用スクリプトを作らせる
2. 実行：生成コードを subprocess で動かし、stdout/stderr を1行ずつ画面に流す
3. プロキシ：生成コードの API 呼び出しを中継し、1呼び出し＝1レコードで記録してトレースに流す
（ほかに、質問パネル＝claude -p と、学習ログの追記）
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).parent
LESSONS = ROOT / "lessons"
WORKSPACE = ROOT / "workspace"
TRACES = WORKSPACE / ".traces"
ASK_DIR = WORKSPACE / ".ask"
LOG_FILE = ROOT / "learning-log.md"
for d in (WORKSPACE, TRACES, ASK_DIR):
    d.mkdir(exist_ok=True)
load_dotenv(ROOT / ".env")

PORT = int(os.getenv("PORT", "8000"))
PROXY_URL = f"http://127.0.0.1:{PORT}/v1"

app = FastAPI()
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.mount("/lessons", StaticFiles(directory=LESSONS), name="lessons")

STEP_ID = re.compile(r"^[0-9]+-[0-9]+$")

SAMPLE_TXT = """Harness Lab の sample.txt

エージェントは「LLM」と「ハーネス」でできている。
LLM は messages を受け取り、次の返答（文章か、ツールを呼びたいというJSON）を返すだけ。
ハーネスは、messages を組み立て、ツールを実際に実行し、結果を messages に積み直し、
いつ止めるかを決める。
同じモデルでも、ハーネスの作り方で賢さが大きく変わる。
"""
if not (WORKSPACE / "sample.txt").exists():
    (WORKSPACE / "sample.txt").write_text(SAMPLE_TXT, encoding="utf-8")


# ---------- ステップとコード ----------

def load_steps():
    return json.loads((LESSONS / "steps.json").read_text(encoding="utf-8"))


def step_or_404(step_id: str):
    if not STEP_ID.match(step_id):
        raise HTTPException(400, "bad step id")
    for s in load_steps():
        if s["id"] == step_id:
            return s
    raise HTTPException(404, "step not found")


def code_path(step_id: str, prev=False) -> Path:
    return WORKSPACE / f"{step_id}{'.prev' if prev else ''}.py"


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8") if p.exists() else ""


def carry_code(step) -> tuple[str, str]:
    """前ステップ（carry_from）のコード。そのステップに無ければさらに前をたどる"""
    steps = {s["id"]: s for s in load_steps()}
    sid = step.get("carry_from")
    while sid:
        code = read(code_path(sid))
        if code.strip():
            return sid, code
        sid = steps.get(sid, {}).get("carry_from")
    return "", ""


def find_claude() -> str | None:
    """claude コマンドを探す。PATH に無くても Windows のよくある置き場所を見る。.env の CLAUDE_PATH が最優先"""
    if os.getenv("CLAUDE_PATH"):
        p = Path(os.path.expandvars(os.getenv("CLAUDE_PATH"))).expanduser()
        return str(p) if p.exists() else None
    for name in ("claude", "claude.exe", "claude.cmd"):
        if hit := shutil.which(name):
            return hit
    home = Path.home()
    env = lambda k: Path(os.environ[k]) if os.getenv(k) else None
    cands = [
        home / ".local" / "bin" / "claude.exe",            # ネイティブインストーラ
        home / ".local" / "bin" / "claude",
        home / ".claude" / "local" / "claude.cmd",          # 旧ローカルインストール
        home / ".claude" / "local" / "claude",
    ]
    if appdata := env("APPDATA"):
        cands.append(appdata / "npm" / "claude.cmd")       # npm install -g
    if local := env("LOCALAPPDATA"):
        cands += [local / "Programs" / "claude" / "claude.exe", local / "Microsoft" / "WinGet" / "Links" / "claude.exe"]
    return next((str(c) for c in cands if c.is_file()), None)


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/config")
def config():
    return {
        "has_key": bool(os.getenv("LLM_API_KEY")),
        "base_url": os.getenv("LLM_BASE_URL", ""),
        "model": os.getenv("LLM_MODEL", ""),
        "gen_model": os.getenv("GEN_MODEL") or os.getenv("LLM_MODEL", ""),
        "ask_available": bool(find_claude()),
        "ask_path": find_claude() or "",
        "ask_model": os.getenv("ASK_MODEL", ""),
        "proxy_url": PROXY_URL,
    }


@app.get("/api/steps")
def steps():
    return load_steps()


@app.get("/api/code/{step_id}")
def get_code(step_id: str):
    step = step_or_404(step_id)
    cid, ccode = carry_code(step)
    return {
        "code": read(code_path(step_id)),
        "has_prev": code_path(step_id, prev=True).exists(),
        "carry": {"id": cid, "code": ccode},
    }


class CodeIn(BaseModel):
    code: str


@app.put("/api/code/{step_id}")
def put_code(step_id: str, body: CodeIn):
    step_or_404(step_id)
    code_path(step_id).write_text(body.code, encoding="utf-8")
    return {"ok": True}


@app.post("/api/revert/{step_id}")
def revert(step_id: str):
    """直前の版と今の版を入れ替える（もう一度押すと戻る）"""
    step_or_404(step_id)
    cur, prev = code_path(step_id), code_path(step_id, prev=True)
    if not prev.exists():
        raise HTTPException(404, "直前の版がありません")
    a, b = read(cur), read(prev)
    cur.write_text(b, encoding="utf-8")
    prev.write_text(a, encoding="utf-8")
    return {"code": b}


# ---------- 生成（LLM 1回、ストリーミング） ----------

GEN_SYSTEM = """あなたは学習用のPythonスクリプトを書くアシスタントです。
- 1ファイルで完結するスクリプトを書く。使ってよい外部パッケージは openai と python-dotenv だけ。フレームワークは使わない
- LLMの接続情報は環境変数 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL から os.environ で読む（OpenAI互換API）。.env は読まない
- API呼び出しは openai パッケージの client.chat.completions.create を使い、stream は使わない
- 送受信の中身は学習ツールが自動で記録・表示するので、print は「今どこを実行しているか」が分かる短い進行表示と最終結果だけにする
- コードの注目点の直前に、次の形式のコメントを1行入れる： # ★<注目点の名前>
  注目点の名前は下に指定したものをそのまま使い、指定されたものはすべて入れる。指定以外に ★ は付けない
- 全体で150行以内。コメントは日本語で、要所だけに短く書く
- 実行環境は Windows。カレントディレクトリは workspace フォルダ
- 「現在のコード」があれば、それを土台に必要な所だけ変える。関係ない所は書き換えない
- 出力は ```python のコードブロック1つだけ。説明文は書かない"""


class GenerateIn(BaseModel):
    instruction: str
    current_code: str = ""
    last_output: str = ""


def extract_code(text: str) -> str:
    m = re.search(r"```(?:python|py)?[^\n]*\n(.*?)(?:```|\Z)", text, re.S)
    return (m.group(1) if m else text).rstrip() + "\n"


def missing_focus(code: str, focus: list[str]) -> list[str]:
    marks = [re.sub(r"\s+", "", m) for m in re.findall(r"#\s*★\s*(.+)", code)]
    return [f for f in focus if not any(re.sub(r"\s+", "", f) in m for m in marks)]


@app.post("/api/generate/{step_id}")
async def generate(step_id: str, body: GenerateIn):
    step = step_or_404(step_id)
    if not os.getenv("LLM_API_KEY"):
        raise HTTPException(400, ".env に LLM_API_KEY が設定されていません")
    focus = step.get("focus", [])
    base = body.current_code
    base_note = "現在のコード"
    if not base.strip():
        cid, base = carry_code(step)
        base_note = f"前ステップ {cid} のコード（これを引き継いで改修する）"
    parts = [
        f"# このステップの課題\n{step['task']}",
        "# 注目点（★マーカーを付ける）\n" + "\n".join(f"- {f}" for f in focus),
        f"# 学習者からの指示\n{body.instruction}",
    ]
    if base.strip():
        parts.append(f"# {base_note}\n```python\n{base}\n```")
    if body.last_output.strip():
        parts.append(f"# 直前の実行結果\n```\n{body.last_output[-6000:]}\n```")
    payload = {
        "model": os.getenv("GEN_MODEL") or os.getenv("LLM_MODEL"),
        "messages": [
            {"role": "system", "content": GEN_SYSTEM},
            {"role": "user", "content": "\n\n".join(parts)},
        ],
        "stream": True,
    }

    async def stream():
        t0 = time.time()
        text, usage = "", {}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15)) as c:
                async with c.stream("POST", upstream("chat/completions"), json=payload,
                                    headers=auth_headers()) as r:
                    if r.status_code >= 400:
                        err = (await r.aread()).decode("utf-8", "replace")
                        yield nd({"type": "error", "message": f"LLM API {r.status_code}: {err[:500]}"})
                        return
                    async for chunk in sse_chunks(r):
                        usage = chunk.get("usage") or usage
                        for ch in chunk.get("choices") or []:
                            d = (ch.get("delta") or {}).get("content")
                            if d:
                                text += d
                                yield nd({"type": "delta", "text": d})
        except httpx.HTTPError as e:
            yield nd({"type": "error", "message": f"LLM API に接続できません: {e!r}"})
            return
        code = extract_code(text)
        cur = code_path(step_id)
        if cur.exists() and read(cur).strip():
            shutil.copyfile(cur, code_path(step_id, prev=True))
        cur.write_text(code, encoding="utf-8")
        yield nd({"type": "done", "code": code, "usage": usage,
                  "elapsed": round(time.time() - t0, 1),
                  "missing_focus": missing_focus(code, focus)})

    return StreamingResponse(stream(), media_type="application/x-ndjson")


# ---------- プロキシ（トレース記録） ----------

def upstream(path: str) -> str:
    base = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    return f"{base}/{path}"


def auth_headers():
    return {"Authorization": f"Bearer {os.getenv('LLM_API_KEY', '')}"}


def nd(obj) -> str:
    return json.dumps(obj, ensure_ascii=False) + "\n"


async def sse_chunks(r: httpx.Response):
    async for line in r.aiter_lines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data and data != "[DONE]":
                try:
                    yield json.loads(data)
                except json.JSONDecodeError:
                    pass


class RunState:
    """実行中の1回分。プロキシはここにトレースを積み、画面へのキューに流す"""
    def __init__(self, step_id, loop):
        self.step_id = step_id
        self.loop = loop
        self.queue: asyncio.Queue = asyncio.Queue()
        self.traces: list = []
        self.proc: subprocess.Popen | None = None
        self.stopped = False


ACTIVE: RunState | None = None


def record_trace(rec):
    """1呼び出し分を記録。実行中ならそのステップに、そうでなければ external に積む"""
    if ACTIVE:
        rec["n"] = len(ACTIVE.traces) + 1
        ACTIVE.traces.append(rec)
        ACTIVE.queue.put_nowait({"type": "trace", "trace": rec})
    else:
        p = TRACES / "external.json"
        data = json.loads(read(p) or "[]")[-49:]
        rec["n"] = len(data) + 1
        data.append(rec)
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def merge_stream(chunks):
    """stream=True の応答チャンクを、非ストリームの応答と同じ形に組み立てる"""
    msg = {"role": "assistant", "content": ""}
    calls, finish, usage, head = {}, None, None, {}
    for ch in chunks:
        head = head or {k: ch.get(k) for k in ("id", "model", "created")}
        usage = ch.get("usage") or usage
        for c in ch.get("choices") or []:
            d = c.get("delta") or {}
            msg["content"] += d.get("content") or ""
            for tc in d.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"id": "", "type": "function",
                                                              "function": {"name": "", "arguments": ""}})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                slot["function"]["arguments"] += fn.get("arguments") or ""
            finish = c.get("finish_reason") or finish
    if calls:
        msg["tool_calls"] = [calls[i] for i in sorted(calls)]
    return {**head, "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": usage, "_streamed": True}


@app.post("/v1/chat/completions")
async def proxy_chat(request: Request):
    raw = await request.body()
    try:
        req = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(400, "JSON ではありません")
    t0 = time.time()
    rec = {"t": time.strftime("%H:%M:%S"), "request": req}

    if not req.get("stream"):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15)) as c:
                r = await c.post(upstream("chat/completions"), content=raw,
                                 headers={**auth_headers(), "Content-Type": "application/json"})
        except httpx.HTTPError as e:
            rec.update(elapsed=round(time.time() - t0, 2), status=502, error=repr(e))
            record_trace(rec)
            return JSONResponse({"error": {"message": f"proxy: {e!r}"}}, status_code=502)
        rec.update(elapsed=round(time.time() - t0, 2), status=r.status_code)
        try:
            rec["response"] = r.json()
        except ValueError:
            rec["error"] = r.text[:2000]
        if r.status_code >= 400:
            rec["error"] = r.text[:2000]
        record_trace(rec)
        return Response(r.content, status_code=r.status_code, media_type="application/json")

    # stream=True はそのまま流しつつ、チャンクを集めて1レコードにする
    client = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15))
    up = await client.send(client.build_request(
        "POST", upstream("chat/completions"), content=raw,
        headers={**auth_headers(), "Content-Type": "application/json"}), stream=True)

    async def relay():
        chunks, buf = [], b""
        try:
            async for b in up.aiter_bytes():
                yield b
                buf += b
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    s = line.decode("utf-8", "replace").strip()
                    if s.startswith("data:") and s[5:].strip() not in ("", "[DONE]"):
                        try:
                            chunks.append(json.loads(s[5:]))
                        except json.JSONDecodeError:
                            pass
        finally:
            await up.aclose()
            await client.aclose()
            rec.update(elapsed=round(time.time() - t0, 2), status=up.status_code)
            if up.status_code >= 400:
                rec["error"] = buf.decode("utf-8", "replace")[:2000]
            else:
                rec["response"] = merge_stream(chunks)
            record_trace(rec)

    return StreamingResponse(relay(), status_code=up.status_code,
                             media_type=up.headers.get("content-type", "text/event-stream"))


@app.api_route("/v1/{path:path}", methods=["GET", "POST"])
async def proxy_other(path: str, request: Request):
    """models 一覧など。記録はしない"""
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.request(request.method, upstream(path), content=await request.body(),
                            headers={**auth_headers(), "Content-Type": "application/json"})
    return Response(r.content, status_code=r.status_code,
                    media_type=r.headers.get("content-type", "application/json"))


@app.get("/api/traces/{step_id}")
def get_traces(step_id: str):
    if step_id != "external":
        step_or_404(step_id)
    return json.loads(read(TRACES / f"{step_id}.json") or "[]")


# ---------- 実行（1行ずつ流す） ----------

class RunIn(BaseModel):
    code: str


@app.post("/api/run/{step_id}")
async def run(step_id: str, body: RunIn):
    global ACTIVE
    step_or_404(step_id)
    if ACTIVE:
        raise HTTPException(409, f"{ACTIVE.step_id} を実行中です")
    p = code_path(step_id)
    p.write_text(body.code, encoding="utf-8")
    state = ACTIVE = RunState(step_id, asyncio.get_running_loop())
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
           # 生成コードはプロキシに向ける。本物のキーは渡さない
           "LLM_BASE_URL": PROXY_URL, "LLM_API_KEY": "via-harness-lab-proxy",
           "LLM_MODEL": os.getenv("LLM_MODEL", "")}
    env.pop("OPENAI_API_KEY", None)
    timeout = int(os.getenv("RUN_TIMEOUT", "180"))

    def put(ev):
        state.loop.call_soon_threadsafe(state.queue.put_nowait, ev)

    def pump(stream, kind):
        for line in iter(stream.readline, b""):
            put({"type": kind, "text": line.decode("utf-8", "replace")})
        stream.close()

    def worker():
        t0 = time.time()
        try:
            proc = state.proc = subprocess.Popen(
                [sys.executable, "-u", p.name], cwd=WORKSPACE, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        except OSError as e:
            put({"type": "err", "text": f"起動できません: {e}\n"})
            put({"type": "exit", "returncode": -1, "elapsed": 0})
            return
        ts = [threading.Thread(target=pump, args=(proc.stdout, "out"), daemon=True),
              threading.Thread(target=pump, args=(proc.stderr, "err"), daemon=True)]
        for t in ts:
            t.start()
        reason = None
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            reason = f"{timeout}秒でタイムアウトしたので止めました（RUN_TIMEOUT で変更可）"
        for t in ts:
            t.join(timeout=5)
        if state.stopped:
            reason = "停止しました"
        put({"type": "exit", "returncode": proc.returncode, "reason": reason,
             "elapsed": round(time.time() - t0, 1)})

    threading.Thread(target=worker, daemon=True).start()

    async def stream():
        global ACTIVE
        try:
            yield nd({"type": "start"})
            while True:
                ev = await state.queue.get()
                yield nd(ev)
                if ev["type"] == "exit":
                    break
        finally:
            if state.proc and state.proc.poll() is None:
                state.proc.kill()
            (TRACES / f"{step_id}.json").write_text(
                json.dumps(state.traces, ensure_ascii=False), encoding="utf-8")
            ACTIVE = None

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.post("/api/stop")
def stop():
    if ACTIVE and ACTIVE.proc and ACTIVE.proc.poll() is None:
        ACTIVE.stopped = True
        ACTIVE.proc.kill()
    return {"ok": True}


# ---------- 質問パネル（claude -p） ----------

class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "svg"):
            self.skip += 1
        if tag in ("p", "li", "h1", "h2", "tr", "div", "figcaption"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "svg"):
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def lesson_text(step_id: str) -> str:
    p = _Text()
    p.feed(read(LESSONS / f"{step_id}.html"))
    return re.sub(r"\n\s*\n+", "\n", "".join(p.out)).strip()


ASK_SYSTEM = """あなたは学習ツール Harness Lab の質問パネルです。学習者はエージェント/ハーネスの仕組みを、自分でLLMに生成させたコードを動かしながら学んでいます。
- 学習者はデータサイエンス/コンサル出身で、概念は理解できる。基礎の説明は省き、日本語で簡潔に答える
- 添付された教材・コード・実行結果・トレースを根拠に答え、どこを見ればよいか（行や messages の何番目か）を示す
- コードを丸ごと書き直さない。直し方は要点だけ示す
- 既存のハーネス（Claude Code、Cline、mini-swe-agent など）ならどうしているかに触れられるときは一言添える"""

ASK_MODES = {
    "socratic": "まだ答えを言わない。学習者が自分で予想できるよう、考える手がかりになる問いを1つだけ返す。"
                "学習者がすでに予想を書いている、または「答えを教えて」と言ったときだけ解説する。",
    "direct": "結論から直接、短く答える。",
}


class AskIn(BaseModel):
    step_id: str
    question: str
    mode: str = "socratic"
    session_id: str = ""
    quote: str = ""
    code: str = ""
    output: str = ""
    trace: dict | None = None


def clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n // 2] + "\n…（中略）…\n" + s[-n // 2:]


@app.post("/api/ask")
async def ask(body: AskIn):
    step = step_or_404(body.step_id)
    exe = find_claude()
    if not exe:
        raise HTTPException(400, "claude コマンドが見つかりません。Claude Code を入れてログインするか、.env の CLAUDE_PATH に claude.exe / claude.cmd の場所を書いてください")
    ctx = []
    if not body.session_id:
        ctx.append(f"## 教材（{step['id']} {step['title']}）\n{clip(lesson_text(step['id']), 6000)}")
    if body.code.strip():
        ctx.append(f"## 今のコード\n```python\n{clip(body.code, 8000)}\n```")
    if body.output.strip():
        ctx.append(f"## 直近の実行結果\n```\n{clip(body.output, 4000)}\n```")
    if body.trace:
        ctx.append(f"## 選択中のトレース（API呼び出し #{body.trace.get('n')}）\n```json\n"
                   f"{clip(json.dumps(body.trace, ensure_ascii=False, indent=1), 8000)}\n```")
    if body.quote.strip():
        ctx.append(f"## 学習者が選択して引用した部分\n> {clip(body.quote, 2000)}")
    prompt = "\n\n".join(ctx + [f"## 質問\n{body.question}"])
    # Windows の claude.cmd 経由でも改行や日本語が崩れないよう、システムプロンプトはファイルで渡す
    mode = body.mode if body.mode in ASK_MODES else "socratic"
    sysfile = ASK_DIR / f"system-{mode}.md"
    sysfile.write_text(ASK_SYSTEM + "\n- " + ASK_MODES[mode], encoding="utf-8")
    cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--tools", "", "--append-system-prompt-file", str(sysfile)]
    if os.getenv("ASK_MODEL"):
        cmd += ["--model", os.getenv("ASK_MODEL")]
    if body.session_id:
        cmd += ["--resume", body.session_id]

    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()

    def worker():
        try:
            proc = subprocess.Popen(cmd, cwd=ASK_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError as e:
            loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": str(e)})
            loop.call_soon_threadsafe(q.put_nowait, None)
            return
        proc.stdin.write(prompt.encode("utf-8"))
        proc.stdin.close()
        got_text = False
        for line in iter(proc.stdout.readline, b""):
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            out = None
            if ev.get("type") == "stream_event":
                e = ev.get("event", {})
                d = e.get("delta", {})
                if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                    got_text = True
                    out = {"type": "delta", "text": d.get("text", "")}
            elif ev.get("type") == "result":
                out = {"type": "done", "session_id": ev.get("session_id", ""),
                       "text": "" if got_text else ev.get("result", ""),
                       "is_error": ev.get("is_error", False)}
            if out:
                loop.call_soon_threadsafe(q.put_nowait, out)
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0 and err.strip():
            loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": err[-1500:]})
        loop.call_soon_threadsafe(q.put_nowait, None)

    threading.Thread(target=worker, daemon=True).start()

    async def stream():
        while (ev := await q.get()) is not None:
            yield nd(ev)

    return StreamingResponse(stream(), media_type="application/x-ndjson")


# ---------- 学習ログ ----------

LOG_HEAD = ("# 学習ログ\n\n| 日付 | ステップ | 起きたこと | なぜそうなったか | 既存ハーネスならどうしているか |\n"
            "| --- | --- | --- | --- | --- |\n")


class LogIn(BaseModel):
    step_id: str
    happened: str
    why: str
    existing: str


def cell(s: str) -> str:
    return s.strip().replace("|", "／").replace("\r", "").replace("\n", "<br>")


@app.get("/api/log")
def get_log():
    rows = []
    for line in read(LOG_FILE).splitlines():
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cols) == 5 and STEP_ID.match(cols[1]):
            rows.append(dict(zip(["date", "step", "happened", "why", "existing"], cols)))
    return rows


@app.post("/api/log")
def add_log(body: LogIn):
    step = step_or_404(body.step_id)
    if not LOG_FILE.exists():
        LOG_FILE.write_text(LOG_HEAD, encoding="utf-8")
    row = f"| {date.today().isoformat()} | {step['id']} | {cell(body.happened)} | {cell(body.why)} | {cell(body.existing)} |\n"
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(row)
    return {"ok": True}


if __name__ == "__main__":
    import webbrowser
    import uvicorn
    if os.getenv("OPEN_BROWSER", "1") == "1":
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT)
