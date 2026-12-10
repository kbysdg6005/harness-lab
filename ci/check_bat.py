""".bat / .cmd の検査（2026-12-10 に実際に起きた不具合の回帰テスト）
- ASCII 以外の文字が無い（UTF-8 の日本語で cmd の行解釈が崩れた）
- 改行がすべて CRLF（LF だと cmd がラベルや括弧の行を読み違える）
- 行末の ^（行継続）が無い（行継続が効かず次の行が別コマンドとして走った）
- .gitattributes で *.bat が eol=crlf に固定されている
使い方: python ci/check_bat.py [リポジトリのルート]
"""
import sys
from pathlib import Path

root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent)
errors = []
files = sorted(p for p in root.rglob("*") if p.suffix.lower() in (".bat", ".cmd")
               and not any(part in (".git", ".venv", "node_modules") for part in p.parts))
for p in files:
    rel = p.relative_to(root)
    data = p.read_bytes()
    for i, line in enumerate(data.split(b"\n"), 1):
        bad = [b for b in line if b > 0x7F]
        if bad:
            errors.append(f"{rel}:{i}: ASCII 以外の文字があります（日本語は cmd で崩れます）")
        if line.rstrip(b"\r").rstrip().endswith(b"^"):
            errors.append(f"{rel}:{i}: 行末の ^（行継続）は使わないでください。1行に書くか変数に分けます")
    lf_only = data.count(b"\n") - data.count(b"\r\n")
    if lf_only:
        errors.append(f"{rel}: LF だけの改行が {lf_only} 行あります（CRLF にしてください）")
    if data and not data.endswith(b"\r\n"):
        errors.append(f"{rel}: 最終行が CRLF で終わっていません")

ga = (root / ".gitattributes").read_text(encoding="utf-8") if (root / ".gitattributes").exists() else ""
if not any(l.split()[:1] == ["*.bat"] and "eol=crlf" in l for l in ga.splitlines()):
    errors.append(".gitattributes に `*.bat text eol=crlf` がありません")

print(f"checked {len(files)} file(s): " + ", ".join(str(p.relative_to(root)) for p in files))
if errors:
    print("\n".join("NG " + e for e in errors))
    sys.exit(1)
print("OK")
