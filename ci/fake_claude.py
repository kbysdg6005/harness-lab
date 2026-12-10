"""CI 用のダミー claude コマンド（claude -p --output-format stream-json の出力をまねる）。
stdin で受けたプロンプトの「## 質問」以降をそのまま返すので、日本語が崩れずに届いたか確認できる。"""
import json
import sys

prompt = sys.stdin.buffer.read().decode("utf-8")
q = prompt.split("## 質問", 1)[-1].strip()
args = sys.argv[1:]
out = sys.stdout.buffer


def emit(obj):
    out.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    out.flush()


if "-p" not in args or "--append-system-prompt-file" not in args:
    sys.stderr.write(f"fake_claude: unexpected args {args}\n")
    sys.exit(2)
emit({"type": "system", "subtype": "init", "session_id": "ci-session"})
for part in ("ECHO:", q):
    emit({"type": "stream_event", "event": {"type": "content_block_delta",
                                            "delta": {"type": "text_delta", "text": part}}})
emit({"type": "result", "subtype": "success", "is_error": False, "session_id": "ci-session",
      "result": "ECHO:" + q})
