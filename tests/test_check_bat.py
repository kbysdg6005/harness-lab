"""ci/check_bat.py が、今日実際に起きた .bat の壊れ方を検出できること"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOOD = b"@echo off\r\nsetlocal\r\necho hello\r\n"


def run(tmp_path, content: bytes, gitattributes="*.bat text eol=crlf\n"):
    (tmp_path / "start.bat").write_bytes(content)
    (tmp_path / ".gitattributes").write_text(gitattributes, encoding="utf-8")
    return subprocess.run([sys.executable, str(ROOT / "ci" / "check_bat.py"), str(tmp_path)],
                          capture_output=True, text=True, encoding="utf-8")


def test_repo_bat_files_pass():
    r = subprocess.run([sys.executable, str(ROOT / "ci" / "check_bat.py"), str(ROOT)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout


def test_good(tmp_path):
    assert run(tmp_path, GOOD).returncode == 0


def test_japanese_is_rejected(tmp_path):
    r = run(tmp_path, "@echo off\r\necho 初回セットアップ中...\r\n".encode("utf-8"))
    assert r.returncode == 1 and "ASCII" in r.stdout


def test_lf_is_rejected(tmp_path):
    r = run(tmp_path, b"@echo off\nsetlocal\n")
    assert r.returncode == 1 and "CRLF" in r.stdout


def test_caret_continuation_is_rejected(tmp_path):
    r = run(tmp_path, b"@echo off\r\npython -m pip install ^\r\n  -r requirements.txt\r\n")
    assert r.returncode == 1 and "^" in r.stdout


def test_missing_gitattributes_rule(tmp_path):
    r = run(tmp_path, GOOD, gitattributes="")
    assert r.returncode == 1 and ".gitattributes" in r.stdout
