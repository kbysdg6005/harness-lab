"""CI 用のダミー LLM（OpenAI 互換 /v1/chat/completions）。標準ライブラリだけで動く。

- 生成リクエスト（app.py の GEN_SYSTEM）には、指定された ★注目点 をすべて含む
  実行可能な Python コードを ```python ブロックで返す
- 通常のチャットは、tools があり tool 結果がまだ無ければ read_file の tool_calls を返し、
  それ以外は短い本文を返す
- Authorization が期待するキーでなければ 401（プロキシがキーを差し替えているかの確認）
使い方: python ci/fake_llm.py [port]   期待キーは環境変数 FAKE_LLM_KEY（既定 ci-dummy-key）
"""
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = os.getenv("FAKE_LLM_KEY", "ci-dummy-key")

CODE_SIMPLE = '''import os
from openai import OpenAI

client = OpenAI(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"])
{marks}
messages = [{{"role": "system", "content": "簡潔に答える"}}, {{"role": "user", "content": "こんにちは"}}]
print("呼び出し中…")
r = client.chat.completions.create(model=os.environ.get("LLM_MODEL") or "fake", messages=messages)
print("== 返答 ==")
print(r.choices[0].message.content)
print("== finish_reason ==", r.choices[0].finish_reason)
print("== usage ==", r.usage.total_tokens)
print("CI-OK")
'''

CODE_TOOLS = '''import json
import os
from openai import OpenAI

client = OpenAI(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"])
{marks}
tools = [{{"type": "function", "function": {{"name": "read_file", "description": "ファイルを読む",
          "parameters": {{"type": "object", "properties": {{"path": {{"type": "string"}}}}, "required": ["path"]}}}}}}]
messages = [{{"role": "user", "content": "sample.txt を要約して"}}]
for i in range(5):
    r = client.chat.completions.create(model=os.environ.get("LLM_MODEL") or "fake", messages=messages, tools=tools)
    m = r.choices[0].message
    messages.append(m.model_dump(exclude_none=True))
    if not m.tool_calls:
        break
    for tc in m.tool_calls:
        args = json.loads(tc.function.arguments)
        print("tool:", tc.function.name, args)
        with open(args["path"], encoding="utf-8") as f:
            messages.append({{"role": "tool", "tool_call_id": tc.id, "content": f.read()}})
print("== 最終回答 ==")
print(m.content)
print("CI-OK")
'''


def gen_code(user: str) -> str:
    sec = re.search(r"# 注目点.*?\n(.*?)(?:\n\n|\Z)", user, re.S)
    focus = re.findall(r"^- (.+)$", sec.group(1), re.M) if sec else []
    marks = "\n".join(f"# ★{f}" for f in focus)
    tmpl = CODE_TOOLS if any("tool" in f or "ツール" in f or "終了" in f for f in focus) else CODE_SIMPLE
    return "```python\n" + tmpl.format(marks=marks) + "```\n"


def answer(req: dict) -> dict:
    msgs = req.get("messages") or []
    sys_msg = next((m.get("content") or "" for m in msgs if m.get("role") == "system"), "")
    if "学習用のPythonスクリプト" in sys_msg:
        user = next((m.get("content") or "" for m in msgs if m.get("role") == "user"), "")
        return {"role": "assistant", "content": gen_code(user)}, "stop"
    if req.get("tools") and not any(m.get("role") == "tool" for m in msgs):
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_ci_1", "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": "sample.txt"})}}]}, "tool_calls"
    return {"role": "assistant", "content": "ダミーLLMの返答です。"}, "stop"


USAGE = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("fake_llm: " + fmt % args + "\n")

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            return self._json(200, {"object": "list", "data": [{"id": "fake", "object": "model"}]})
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._json(401, {"error": {"message": "bad key: " + str(self.headers.get("Authorization"))}})
        if not self.path.rstrip("/").endswith("/chat/completions"):
            return self._json(404, {"error": {"message": "not found"}})
        msg, finish = answer(req)
        head = {"id": "chatcmpl-ci", "model": req.get("model") or "fake", "created": int(time.time())}
        if not req.get("stream"):
            return self._json(200, {**head, "object": "chat.completion",
                                    "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                                    "usage": USAGE})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(delta, fin=None, usage=None):
            ch = {**head, "object": "chat.completion.chunk",
                  "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}
            if usage:
                ch["usage"] = usage
            self.wfile.write(f"data: {json.dumps(ch, ensure_ascii=False)}\n\n".encode("utf-8"))
            self.wfile.flush()

        send({"role": "assistant"})
        text = msg.get("content") or ""
        for i in range(0, len(text), 40):
            send({"content": text[i:i + 40]})
        for i, tc in enumerate(msg.get("tool_calls") or []):
            send({"tool_calls": [{"index": i, **tc}]})
        send({}, finish, USAGE)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9100
    print(f"fake LLM on http://127.0.0.1:{port}/v1", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
