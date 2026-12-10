"""サーバーを立てずに確認できること（claude 探索、設定なしでの挙動、steps.json と教材の整合）"""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as harness

ROOT = Path(harness.__file__).parent


@pytest.fixture
def no_claude_env(monkeypatch, tmp_path):
    """claude がどこにも無い PC を再現する（PATH 空、ホームも空）"""
    for k in ("CLAUDE_PATH", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def touch(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")
    return p


# ---------- 質問パネルの claude 探索（2026-12-10：claude が見つからず質問できなかった） ----------

def test_find_claude_none_does_not_crash(no_claude_env):
    assert harness.find_claude() is None


def test_find_claude_native_installer_without_path(no_claude_env):
    exe = touch(no_claude_env / ".local" / "bin" / "claude.exe")
    assert harness.find_claude() == str(exe)


def test_find_claude_npm_global(no_claude_env, monkeypatch):
    monkeypatch.setenv("APPDATA", str(no_claude_env / "AppData" / "Roaming"))
    cmd = touch(no_claude_env / "AppData" / "Roaming" / "npm" / "claude.cmd")
    assert harness.find_claude() == str(cmd)


def test_find_claude_winget(no_claude_env, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(no_claude_env / "AppData" / "Local"))
    exe = touch(no_claude_env / "AppData" / "Local" / "Microsoft" / "WinGet" / "Links" / "claude.exe")
    assert harness.find_claude() == str(exe)


def test_find_claude_env_path_wins_and_expands_vars(no_claude_env, monkeypatch):
    touch(no_claude_env / ".local" / "bin" / "claude.exe")
    custom = touch(no_claude_env / "tools" / "claude.cmd")
    monkeypatch.setenv("CI_TOOLS", str(no_claude_env / "tools"))
    monkeypatch.setenv("CLAUDE_PATH", str(Path("$CI_TOOLS") / "claude.cmd") if not harness.os.name == "nt"
                       else "%CI_TOOLS%\\claude.cmd")
    assert Path(harness.find_claude()) == custom


def test_find_claude_bad_env_path_is_none(no_claude_env, monkeypatch):
    monkeypatch.setenv("CLAUDE_PATH", str(no_claude_env / "nope" / "claude.exe"))
    assert harness.find_claude() is None


def test_ask_without_claude_returns_guidance(no_claude_env):
    c = TestClient(harness.app)
    cfg = c.get("/api/config")
    assert cfg.status_code == 200 and cfg.json()["ask_available"] is False
    r = c.post("/api/ask", json={"step_id": "0-1", "question": "テスト"})
    assert r.status_code == 400
    assert "CLAUDE_PATH" in r.json()["detail"]


def test_generate_without_key_is_400(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    r = TestClient(harness.app).post("/api/generate/0-1", json={"instruction": "x"})
    assert r.status_code == 400 and "LLM_API_KEY" in r.json()["detail"]


# ---------- steps.json と教材の整合 ----------

STEPS = json.loads((ROOT / "lessons" / "steps.json").read_text(encoding="utf-8"))
PARTS = set(re.findall(r'\["(\w+)", "', (ROOT / "lessons" / "partsmap.js").read_text(encoding="utf-8"))) | {"llm"}


def test_steps_basic_fields():
    ids = [s["id"] for s in STEPS]
    assert len(ids) == len(set(ids)), "id が重複しています"
    for s in STEPS:
        for k in ("id", "phase", "title", "task", "instruction", "focus", "parts"):
            assert s.get(k), f"{s.get('id')}: {k} が空です"
        assert harness.STEP_ID.match(s["id"]), s["id"]


@pytest.mark.parametrize("step", STEPS, ids=lambda s: s["id"])
def test_step_lesson_and_links(step):
    html = (ROOT / "lessons" / f"{step['id']}.html").read_text(encoding="utf-8")
    assert f'data-step="{step["id"]}"' in html, "教材の部品マップの data-step が id と違います"
    assert not set(step["parts"]) - PARTS, f"partsmap.js に無い部品: {set(step['parts']) - PARTS}"
    ids = [s["id"] for s in STEPS]
    if step.get("carry_from"):
        assert step["carry_from"] in ids[: ids.index(step["id"])], "carry_from は前のステップを指すこと"
    for ref in re.findall(r'(?:src|href)="([^"/:#][^":]*)"', html):
        assert (ROOT / "lessons" / ref).exists(), f"{ref} がありません"
    assert harness.lesson_text(step["id"]).strip(), "教材の本文が取り出せません（質問パネルに渡す分）"
