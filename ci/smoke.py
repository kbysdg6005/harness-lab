"""起動済みの Harness Lab に対するスモークテスト（ダミーLLM・ダミー claude を前提）。

API：画面と教材の読み込み → 生成 → 実行 → プロキシ経由のトレース → 質問パネル → 学習ログ
画面：--browser を付けると Playwright で実際に開き、JS エラーなしで 生成→実行 が通るか見る
使い方: python ci/smoke.py --base http://127.0.0.1:8000 [--browser msedge|chromium] [--wait 300]
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--base", default="http://127.0.0.1:8000")
ap.add_argument("--wait", type=int, default=300, help="サーバー起動を待つ秒数")
ap.add_argument("--browser", default="", help="msedge / chrome / chromium / 実行ファイルのパス。空なら画面テストを省く")
ap.add_argument("--no-claude", action="store_true", help="claude が無い前提で確認する")
ap.add_argument("--logs", default="start.log,start.err.log,fake_llm.err.log",
                help="起動待ちで時間切れになったとき末尾を表示するログ（カンマ区切り、無いものは飛ばす）")
A = ap.parse_args()
BASE = A.base.rstrip("/")
FAILS = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg, flush=True)
    if not cond:
        FAILS.append(msg)
    return cond


def show_logs(tail=60):
    for f in filter(None, A.logs.split(",")):
        if not os.path.exists(f):
            continue
        with open(f, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        print(f"===== {f}（末尾 {min(tail, len(lines))} 行）")
        print("\n".join(lines[-tail:]), flush=True)


def req(method, path, body=None, timeout=120):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def get_json(path):
    st, b = req("GET", path)
    assert st == 200, f"GET {path} -> {st} {b[:300]!r}"
    return json.loads(b)


def ndjson(path, body, timeout=180):
    st, b = req("POST", path, body, timeout)
    evs = [json.loads(l) for l in b.decode("utf-8").splitlines() if l.strip()] if st == 200 else []
    return st, evs, b


# ---------- 起動待ち ----------
t0 = time.time()
while True:
    try:
        req("GET", "/api/steps", timeout=5)
        break
    except Exception as e:
        if time.time() - t0 > A.wait:
            print(f"FAIL サーバーが {A.wait} 秒以内に起動しませんでした: {e!r}", flush=True)
            show_logs()
            sys.exit(1)
        time.sleep(2)
print(f"server up after {time.time() - t0:.0f}s")

# ---------- 画面と教材の静的ファイル ----------
st, html = req("GET", "/")
check(st == 200 and b"/static/app.js" in html, "GET / が index.html を返す")
for ref in re.findall(rb'(?:src|href)="(/[^"]+)"', html):
    st, _ = req("GET", ref.decode())
    check(st == 200, f"index.html が参照する {ref.decode()} が 200")

cfg = get_json("/api/config")
check(cfg["has_key"], "/api/config: LLM_API_KEY を認識")
check(cfg["ask_available"] == (not A.no_claude), f"/api/config: ask_available={cfg['ask_available']}")

steps = get_json("/api/steps")
check(len(steps) >= 1, f"/api/steps: {len(steps)} ステップ")
for s in steps:
    st, lh = req("GET", f"/lessons/{s['id']}.html")
    check(st == 200, f"教材 {s['id']}.html が 200")
    for ref in re.findall(rb'(?:src|href)="([^"/:#][^":]*)"', lh):
        st, _ = req("GET", f"/lessons/{ref.decode()}")
        check(st == 200, f"教材 {s['id']} が参照する {ref.decode()} が 200")

# ---------- 生成 → 実行 → トレース ----------
expect_calls = {"0-1": 1, "1-1": 2}
for sid in [s["id"] for s in steps if s["id"] in expect_calls]:
    step = next(s for s in steps if s["id"] == sid)
    st, evs, raw = ndjson(f"/api/generate/{sid}", {"instruction": step["instruction"]})
    done = next((e for e in evs if e["type"] == "done"), None)
    errs = [e for e in evs if e["type"] == "error"]
    if not check(st == 200 and done and not errs, f"{sid} 生成が done で終わる"):
        print("   ", raw[:800])
        continue
    check(any(e["type"] == "delta" for e in evs), f"{sid} 生成がストリームで流れる")
    check(done["missing_focus"] == [], f"{sid} ★注目点がすべて入っている（不足 {done['missing_focus']}）")
    code = get_json(f"/api/code/{sid}")
    check("CI-OK" in json.dumps(code, ensure_ascii=False), f"{sid} 生成コードが保存されている")

    st, evs, raw = ndjson(f"/api/run/{sid}", {"code": done["code"]})
    out = "".join(e.get("text", "") for e in evs if e["type"] == "out")
    err = "".join(e.get("text", "") for e in evs if e["type"] == "err")
    ex = next((e for e in evs if e["type"] == "exit"), {})
    traces = [e["trace"] for e in evs if e["type"] == "trace"]
    if not check(ex.get("returncode") == 0 and "CI-OK" in out, f"{sid} 実行が成功し stdout が流れる"):
        print("    stdout:", out[-1500:], "\n    stderr:", err[-1500:])
    check(len(traces) == expect_calls[sid], f"{sid} プロキシ経由のトレースが {len(traces)} 件（期待 {expect_calls[sid]}）")
    check(all(t.get("status") == 200 and t.get("response") for t in traces), f"{sid} トレースに応答が記録される")
    check(all(t["request"].get("messages") for t in traces), f"{sid} トレースに messages が記録される")
    saved = get_json(f"/api/traces/{sid}")
    check(len(saved) == len(traces), f"{sid} /api/traces に保存されている")
    if sid == "1-1" and len(traces) == 2:
        check(any(m.get("role") == "tool" for m in traces[1]["request"]["messages"]),
              "1-1 2回目の呼び出しに role=tool の結果が積まれている")

# ---------- プロキシ：stream=True と実行外（external） ----------
st, body = req("POST", "/v1/chat/completions",
               {"model": "fake", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
check(st == 200 and b"data:" in body and b"[DONE]" in body, "プロキシ stream=True が SSE を中継する")
ext = get_json("/api/traces/external")
check(ext and ext[-1].get("response", {}).get("_streamed"), "実行外の呼び出しが external に1件にまとまって記録される")
st, body = req("GET", "/v1/models")
check(st == 200, "プロキシ /v1/models が中継される")

# ---------- 質問パネル ----------
q = "トレースの2枚目で messages が増えたのはなぜ？（日本語テスト：漢字・かな・①）"
st, evs, raw = ndjson("/api/ask", {"step_id": steps[0]["id"], "question": q})
if A.no_claude:
    check(st == 400 and "claude" in raw.decode("utf-8", "replace"), "claude が無いとき /api/ask は 400 と案内を返す")
else:
    text = "".join(e.get("text", "") for e in evs if e["type"] in ("delta", "done"))
    errs = [e for e in evs if e["type"] == "error"]
    if not check(st == 200 and q in text and not errs, "質問パネル：claude に日本語の質問が崩れずに届き、返答が流れる"):
        print("   ", raw.decode("utf-8", "replace")[:1500])
    done = next((e for e in evs if e["type"] == "done"), {})
    check(done.get("session_id") == "ci-session", "質問パネル：session_id が返る（続けて聞ける）")

# ---------- 学習ログ ----------
st, _ = req("POST", "/api/log", {"step_id": steps[0]["id"], "happened": "CI|テスト", "why": "改行\nあり", "existing": "-"})
check(st == 200, "学習ログを追記できる")
check(any(r["happened"] == "CI／テスト" for r in get_json("/api/log")), "学習ログを読み戻せる")

# ---------- 画面（ブラウザ） ----------
if A.browser:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        # msedge / chrome は PC に入っているブラウザを使う。パスを渡せばその実行ファイル
        kw = ({} if A.browser == "chromium" else
              {"executable_path": A.browser} if "/" in A.browser or "\\" in A.browser else {"channel": A.browser})
        b = p.chromium.launch(**kw)
        page = b.new_page(viewport={"width": 1400, "height": 900})
        problems = []
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        # 教材を単独で開いたときのブラウザ自動の /favicon.ico は対象外
        ignore = lambda url: url.endswith("/favicon.ico")
        page.on("console", lambda m: m.type == "error" and not ignore(m.location.get("url", ""))
                and problems.append(f"console: {m.text} ({m.location.get('url')})"))
        page.on("response", lambda r: r.status >= 400 and not ignore(r.url) and problems.append(f"{r.status} {r.url}"))
        try:
            page.goto(BASE + "/")
            page.wait_for_function("document.querySelectorAll('#stepSel option').length > 0", timeout=15000)
            page.select_option("#stepSel", "0-1")
            lesson = page.frame_locator("#lesson")
            lesson.locator(".partsmap svg").wait_for(timeout=15000)
            check(True, "画面：教材が開き、部品マップが描かれる")
            page.click("#genBtn")
            page.wait_for_function("document.querySelector('#code').value.includes('CI-OK') && !document.querySelector('#genBtn').disabled", timeout=60000)
            check(True, "画面：生成ボタンでコードが入る")
            page.click("#runBtn")
            page.wait_for_function("document.querySelector('#output').textContent.includes('CI-OK')", timeout=60000)
            page.wait_for_function("document.querySelector('#trace').childElementCount > 0", timeout=15000)
            check(True, "画面：実行で stdout とトレースカードが出る")
            for s in steps:
                page.goto(f"{BASE}/lessons/{s['id']}.html")
                page.locator(".partsmap svg").wait_for(timeout=15000)
            check(True, "画面：全教材で部品マップが描かれる")
            page.screenshot(path="ci-screenshot.png")
        except Exception as e:
            check(False, f"画面：{str(e).splitlines()[0]}")
            page.screenshot(path="ci-screenshot.png")
        b.close()
    check(not problems, "画面：JS エラー・読み込み失敗なし" + ("".join("\n    " + x for x in problems) if problems else ""))

print()
if FAILS:
    print(f"{len(FAILS)} 件失敗")
    sys.exit(1)
print("all smoke checks passed")
