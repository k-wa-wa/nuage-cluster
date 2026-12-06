#!/usr/bin/env python3
"""
AI Agent 使用量メトリクスの収集と VictoriaMetrics 連携スクリプト。

Orca および autopilot で稼働した AI Agent (Claude Code, Antigravity, Codex, OpenCode) の
使用量（トークン数、セッション時間、autopilot 実行実績）を集計し、
作業コンテキスト（branch, phase, task, pr）を付与して
Prometheus exposition format で VictoriaMetrics へ送信する。
"""

import argparse
from contextlib import closing
import datetime
import functools
import glob
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

KNOWN_REPOS = [
    "nuage-cluster",
    "nuage-autopilot5",
    "pechka",
    "nuage-monitoring-stack",
    "nuage-usage-ledger",
    "nuage-workspace",
]


@functools.lru_cache(maxsize=1)
def get_candidate_repos() -> list[str]:
    """ワークスペース実ディレクトリと KNOWN_REPOS を統合した候補一覧（名前の降順）"""
    repos = set(KNOWN_REPOS)
    base_dir = "/home/nixos/orca/workspaces"
    if os.path.exists(base_dir):
        try:
            for entry in os.listdir(base_dir):
                if entry and not entry.startswith("."):
                    repos.add(entry)
        except OSError:
            pass
    return sorted(repos, key=len, reverse=True)


def normalize_identifier(val: str, default: str = "unknown") -> str:
    """メトリクスラベル用文字列の正規化（英数字・ハイフン・アンダースコア以外を置換）"""
    if not val:
        return default
    val = val.strip().lower()
    val = re.sub(r"[^a-z0-9_\-]+", "-", val)
    val = val.strip("-")
    return val or default


def normalize_branch_name(val: str, default: str = "unknown") -> str:
    """ブランチ名用文字列の正規化（英数字・ハイフン・アンダースコア・スラッシュ・ドットを許可）"""
    if not val:
        return default
    val = val.strip()
    if val.startswith("refs/heads/"):
        val = val[len("refs/heads/") :]
    val = re.sub(r"[^a-zA-Z0-9_\-\./]+", "-", val)
    val = val.strip("-")
    if val in ("tmp", "/tmp"):
        return "tmp"
    if val == "HEAD":
        return default
    return val or default


def normalize_repo_name(raw: str) -> str:
    """ワークスペースパスやプロジェクト名からリポジトリ名を抽出して正規化"""
    if not raw:
        return "unknown"

    # URI 形式 file:///home/nixos/...
    if raw.startswith("file://"):
        raw = raw[len("file://") :]

    # パス形式: /orca/workspaces/<repo>/... または /workspaces/<repo>/...
    m = re.search(r"/(?:orca/)?workspaces/([^/\s\'\"]+)", raw)
    if m:
        candidate = m.group(1)
        if candidate not in ("repo", "workspace", "name"):
            for known in get_candidate_repos():
                if candidate.startswith(known):
                    return known
            return normalize_identifier(candidate)

    # プロジェクトディレクトリ名形式: -home-nixos-orca-workspaces-<repo>-... または -tmp
    m = re.search(r"-home-nixos-orca-workspaces-([a-zA-Z0-9_\-]+)", raw)
    if m:
        part = m.group(1)
        for known in get_candidate_repos():
            if part.startswith(known):
                return known
        return normalize_identifier(part)

    if "/projects/-tmp/" in raw or raw.endswith("-tmp") or raw == "/tmp" or raw.endswith("/tmp") or raw.startswith("/tmp/"):
        return "tmp"

    return normalize_identifier(raw)


def get_git_branch_from_worktree(path: str) -> str:
    """指定されたパス（worktree またはその配下）から git HEAD のブランチ名を取得"""
    if not path:
        return "unknown"
    if path.startswith("file://"):
        path = path[len("file://") :]
    if (
        "/projects/-tmp/" in path
        or path.endswith("-tmp")
        or path == "/tmp"
        or path == "tmp"
        or path.endswith("/tmp")
    ):
        return "tmp"

    curr = os.path.abspath(path)
    for _ in range(6):
        dot_git = os.path.join(curr, ".git")
        if os.path.exists(dot_git):
            try:
                head_path = None
                if os.path.isdir(dot_git):
                    head_path = os.path.join(dot_git, "HEAD")
                elif os.path.isfile(dot_git):
                    with open(dot_git, "r", encoding="utf-8") as f:
                        line = f.readline().strip()
                        if line.startswith("gitdir:"):
                            gitdir = line[len("gitdir:") :].strip()
                            if not os.path.isabs(gitdir):
                                gitdir = os.path.normpath(os.path.join(curr, gitdir))
                            head_path = os.path.join(gitdir, "HEAD")
                if head_path and os.path.exists(head_path):
                    with open(head_path, "r", encoding="utf-8") as f:
                        content = f.readline().strip()
                        if content.startswith("ref: refs/heads/"):
                            branch = content[len("ref: refs/heads/") :].strip()
                            return normalize_branch_name(branch)
                        elif content:
                            return normalize_branch_name(content[:8])
            except Exception:
                pass
            break
        parent = os.path.dirname(curr)
        if parent == curr:
            break
        curr = parent

    return "unknown"


def escape_prometheus_label(val: str) -> str:
    """Prometheus ラベル値として安全な文字列にエスケープ（改行・タブを空白に置換し、\\ と " をエスケープ）"""
    if not val:
        return "unknown"
    val = re.sub(r"[\r\n\t]+", " ", val).strip()
    if not val:
        return "unknown"
    return val.replace("\\", "\\\\").replace('"', '\\"')


def extract_task_from_brief(ws_path: str) -> str:
    """ワークスペースの .autopilot/brief.md からタスク名（1行目見出し）を抽出"""
    if not ws_path:
        return "unknown"
    if ws_path.startswith("file://"):
        ws_path = ws_path[len("file://") :]

    auto_dir = ws_path if os.path.basename(ws_path) == ".autopilot" else os.path.join(ws_path, ".autopilot")
    brief_path = os.path.join(auto_dir, "brief.md")
    if not os.path.exists(brief_path):
        brief_path = os.path.join(ws_path, "brief.md")
        if not os.path.exists(brief_path):
            return "unknown"

    try:
        with open(brief_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("# "):
                    return escape_prometheus_label(line[2:])
    except Exception:
        pass
    return "unknown"


def resolve_task_label(
    phase: str,
    branch: str,
    brief_task: str = "unknown",
) -> str:
    """セッションの phase, 確定済みの brief_task, branch から task ラベル値を決定"""
    if phase == "portal":
        return "portal"

    if brief_task and brief_task != "unknown":
        return brief_task

    if branch and branch != "unknown":
        return escape_prometheus_label(branch)

    return "unknown"


AUTOPILOT_START_LINE_RE = re.compile(r"^(?:\[[^\]]*\]\s*)?start\s+impl=(\S+)\s+level=(\S+)")
AUTOPILOT_PR_LINE_RE = re.compile(r"^\[\d{2}:\d{2}:\d{2}\] PR #(\d+)$", re.MULTILINE)


def _extract_latest_run_log_content(content: str) -> str:
    """run.log の内容から最後の 'start impl=' 行より後のテキストのみを抽出する"""
    lines = content.splitlines(keepends=True)
    last_start_idx = None
    for idx, line in enumerate(lines):
        if AUTOPILOT_START_LINE_RE.match(line):
            last_start_idx = idx
    if last_start_idx is not None:
        return "".join(lines[last_start_idx + 1 :])
    return content


def extract_pr_number(
    ws_path: str,
    repo: str | None = None,
    default: str = "none",
    allow_fallback: bool = True,
) -> str:
    """ワークスペースの .autopilot/run.log または result.md から PR 番号を抽出"""
    if not ws_path:
        return default
    if ws_path.startswith("file://"):
        ws_path = ws_path[len("file://") :]

    auto_dir = ws_path if os.path.basename(ws_path) == ".autopilot" else os.path.join(ws_path, ".autopilot")
    if not os.path.exists(auto_dir):
        return default

    result_path = os.path.join(auto_dir, "result.md")
    run_log_path = os.path.join(auto_dir, "run.log")

    result_content: str | None = None
    latest_run_log: str | None = None
    if allow_fallback and os.path.exists(result_path):
        try:
            with open(result_path, "r", encoding="utf-8", errors="replace") as f:
                result_content = f.read()
        except Exception:
            pass
    if os.path.exists(run_log_path):
        try:
            with open(run_log_path, "r", encoding="utf-8", errors="replace") as f:
                latest_run_log = _extract_latest_run_log_content(f.read())
        except Exception:
            pass

    # 1. autopilot 自身が最新 run 区間に記録した "[HH:MM:SS] PR #N" 行を最優先
    if latest_run_log:
        matches = AUTOPILOT_PR_LINE_RE.findall(latest_run_log)
        if matches:
            return matches[-1]

    if not allow_fallback:
        return default

    sources: list[str] = []
    if result_content is not None:
        sources.append(result_content)
    if latest_run_log is not None:
        sources.append(latest_run_log)

    if not sources:
        return default

    repo_url_pattern = None
    if repo and repo != "unknown":
        repo_url_pattern = re.compile(rf"https://github\.com/[^/\s]+/{re.escape(repo)}/pull/(\d+)")
    url_pattern = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/pull/(\d+)")
    pr_pattern = re.compile(r"(?:PR\s*#|pull/|pulls/)(\d+)")

    # 2. 該当リポジトリの URL があれば優先
    if repo_url_pattern:
        for content in sources:
            matches = repo_url_pattern.findall(content)
            if matches:
                return matches[-1]

    # 3. 一般的な gh pr create の出力 URL (https://github.com/.../pull/N) を優先
    for content in sources:
        matches = url_pattern.findall(content)
        if matches:
            return matches[-1]

    # 4. URL がない場合、PR #N などの表記を抽出
    for content in sources:
        matches = pr_pattern.findall(content)
        if matches:
            return matches[-1]

    return default


TERMINAL_AUTOPILOT_STATUSES = ("done", "failed", "needs-human", "stopped")


def is_terminal_autopilot_status(raw_status: str) -> bool:
    """
    .autopilot/status の先頭行が完了系 (done, failed:, needs-human:, stopped:)
    または空・無効値であるかを判定する。
    """
    if not raw_status:
        return True
    lines = raw_status.splitlines()
    if not lines:
        return True
    first_line = lines[0].strip()
    if not first_line or first_line == "-":
        return True
    prefix = first_line.split(":", 1)[0].strip().lower()
    return prefix in TERMINAL_AUTOPILOT_STATUSES


def normalize_autopilot_phase(raw_status: str) -> str:
    """
    .autopilot/status の内容から実行フェーズ名を正規化して抽出する。
    例:
      "implementing (agy)" -> "implementing"
      "waiting CI (round 1)" -> "waiting_ci"
      "reviewing (round 1: claude)" -> "reviewing"
      "fixing (round 2)" -> "fixing"
      "summarizing" -> "summarizing"
    """
    if not raw_status or is_terminal_autopilot_status(raw_status):
        return "unknown"
    first_line = raw_status.splitlines()[0].strip()
    base = first_line.split("(", 1)[0].strip().lower()
    phase = re.sub(r"[^a-z0-9]+", "_", base).strip("_")
    return phase or "unknown"


def is_pid_running(pid: int) -> bool:
    """指定された PID のプロセスが実在・稼働中であるか確認する"""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def get_running_autopilot_pid(auto_dir: str) -> int | None:
    """ワークスペースの .autopilot/run.pid を読み取り、プロセスが生存していれば PID を返す"""
    if not auto_dir:
        return None
    pid_file = os.path.join(auto_dir, "run.pid")
    if not os.path.exists(pid_file):
        return None
    try:
        with open(pid_file, "r", encoding="utf-8", errors="replace") as f:
            content = f.read().strip()
        if not content:
            return None
        pid = int(content)
        if is_pid_running(pid):
            return pid
    except (ValueError, OSError):
        pass
    return None


def extract_autopilot_impl_and_level(auto_dir: str, raw_status: str = "") -> tuple[str, str]:
    """ワークスペースの .autopilot/run.log または status から稼働中タスクの (impl, level) を抽出"""
    impl = "unknown"
    level = "unknown"
    run_log_file = os.path.join(auto_dir, "run.log")
    if os.path.exists(run_log_file):
        try:
            with open(run_log_file, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    m_start = AUTOPILOT_START_LINE_RE.match(line)
                    if m_start:
                        raw_impl = m_start.group(1).split(":", 1)[0]
                        impl = normalize_identifier(raw_impl)
                        level = normalize_identifier(m_start.group(2))
        except Exception:
            pass

    if impl == "unknown" and raw_status:
        lines = raw_status.splitlines()
        first_line = lines[0].strip() if lines else ""
        m_impl = re.match(r"^implementing\s*\(\s*([^):\s]+)", first_line, re.IGNORECASE)
        if m_impl:
            impl = normalize_identifier(m_impl.group(1))

    return impl, level


AUTOPILOT_PHASES = ("implement", "review", "fix", "summarize", "gate")


@functools.lru_cache(maxsize=32)
def _read_run_log_steps(run_log_path: str, mtime: float) -> list[str]:
    """run.log の最新 start 行以降から記録されたフェーズ履歴を抽出（mtime でキャッシュ）"""
    steps = []
    step_map = {
        "implementing": "implement",
        "reviewing": "review",
        "fixing": "fix",
        "summarizing": "summarize",
        "gating": "gate",
    }
    try:
        with open(run_log_path, "r", encoding="utf-8", errors="replace") as f:
            latest_content = _extract_latest_run_log_content(f.read())
        for line in latest_content.splitlines():
            m = re.search(
                r"^\[[^\]]*\]\s*==\s*(implementing|reviewing|fixing|summarizing|gating)",
                line,
            )
            if m:
                steps.append(step_map.get(m.group(1), "unknown"))
    except Exception:
        pass
    return steps


def get_phase_from_run_log(ws_path: str) -> str:
    """ワークスペースの .autopilot/run.log から最新ステップを取得"""
    if not ws_path:
        return "unknown"
    if ws_path.startswith("file://"):
        ws_path = ws_path[len("file://") :]

    auto_dir = ws_path if os.path.basename(ws_path) == ".autopilot" else os.path.join(ws_path, ".autopilot")
    run_log = os.path.join(auto_dir, "run.log")
    if not os.path.exists(run_log):
        return "unknown"

    try:
        mtime = os.path.getmtime(run_log)
        steps = _read_run_log_steps(run_log, mtime)
        if steps:
            return steps[-1]
    except Exception:
        pass
    return "unknown"


def detect_phase(content: str) -> str:
    """プロンプト内容から作業フェーズ (implement/review/fix/summarize/gate) を判定"""
    if not content:
        content = ""

    # プロンプト文字列の特徴から判定（fix を最優先で判定し、失敗ログや追加指示による誤判定を防止）
    if (
        "直すべきものを直す" in content
        or "レビュー結果:" in content
        or "レビューの must" in content
        or "直すものが無ければ" in content
    ):
        return "fix"
    if (
        "あなたはリポジトリのゲート検証担当である" in content
        or ("ゲートの手順書" in content and "実際に実行して確かめる" in content)
    ):
        return "gate"
    if (
        "あなたはコードレビュアーである" in content
        or "コードレビュアー" in content
    ):
        return "review"
    if (
        "人間向けの要約" in content
        or ".autopilot/result.md に書く" in content
        or "要約を .autopilot/result.md" in content
        or "PR の本文も同じ内容で" in content
    ):
        return "summarize"
    if (
        ".autopilot/brief.md の仕様を実装" in content
        or "仕様を実装し、テストがあれば" in content
        or "自律実行の担当" in content
        or "brief の要点" in content
        or "あなたは自律実行の担当である" in content
    ):
        return "implement"

    return "unknown"


def get_antigravity_conversation_meta(cid: str, cached_map: dict | None = None) -> tuple[str, str, str]:
    """conversation_summaries.db およびキャッシュから (repo, branch, worktree) を取得"""
    if not cid:
        return "unknown", "unknown", ""

    repo = "unknown"
    branch = "unknown"
    ws_path = ""
    had_cached_ws = False

    if cached_map and cid in cached_map:
        cached = cached_map[cid]
        if isinstance(cached, dict):
            repo = cached.get("repo", "unknown") or "unknown"
            branch = cached.get("branch", "unknown") or "unknown"
            ws_path = cached.get("worktree", "") or ""
            had_cached_ws = bool(ws_path)
        elif isinstance(cached, str):
            repo = cached or "unknown"

        if ws_path:
            if repo == "unknown":
                repo = normalize_repo_name(ws_path)
            if branch == "unknown":
                branch = get_git_branch_from_worktree(ws_path)

        if repo != "unknown" and branch != "unknown" and ws_path:
            return repo, branch, ws_path

    db_path = os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")
    if not os.path.exists(db_path):
        return repo, branch, ws_path
    try:
        with sqlite3.connect(db_path) as conn:
            row = conn.execute(
                "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ?",
                (cid,),
            ).fetchone()
            if row and row[0]:
                try:
                    uris = json.loads(row[0])
                    if isinstance(uris, list) and uris:
                        uri = uris[0]
                        db_ws = uri[len("file://") :] if uri.startswith("file://") else uri
                        db_repo = normalize_repo_name(uri)
                        db_branch = get_git_branch_from_worktree(db_ws)
                        resolved_branch_from_db = (branch == "unknown" and db_branch != "unknown")
                        if (not ws_path or resolved_branch_from_db) and db_ws:
                            ws_path = db_ws
                        if repo == "unknown" or (had_cached_ws and resolved_branch_from_db and ws_path == db_ws and db_repo != "unknown"):
                            repo = db_repo
                        if branch == "unknown":
                            branch = db_branch
                        return repo, branch, ws_path
                except json.JSONDecodeError:
                    pass
    except Exception:
        pass
    return repo, branch, ws_path


def get_antigravity_conversation_repo(cid: str, cached_map: dict | None = None) -> str:
    """conversation_summaries.db およびキャッシュから conversation_id に紐づくワークスペースの repo 名を取得"""
    repo, _, _ = get_antigravity_conversation_meta(cid, cached_map)
    return repo


def normalize_model_name(raw: str) -> str:
    """モデル名の正規化（例: Gemini 3.8 Flash (High) -> gemini-3.8-flash-high）"""
    if not raw:
        return "unknown"
    raw = raw.strip()
    m = re.match(r"^([^(]+?)(?:\s*\(([^)]+)\))?$", raw)
    if m:
        base = m.group(1).strip()
        level = m.group(2).strip() if m.group(2) else ""
        combined = f"{base}-{level}" if level else base
        return normalize_identifier(combined)
    return normalize_identifier(raw)


EFFORT_AND_VARIANT_SUFFIX_RE = re.compile(
    r"-(?:high|medium|low|minimal|standard|light|max|xhigh|thinking|latest|\d{8})$"
)

VALID_RATE_KEYS = {"input", "output", "cache_read", "cache_creation"}
DATE_STR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIN_VALID_EPOCH_SECONDS = 1_000_000_000
MILLISECOND_EPOCH_THRESHOLD = 100_000_000_000
MODEL_LABEL_RE = re.compile(r'(?:^|,)model="([^"]+)"')


def _local_today() -> datetime.date:
    """ホストのローカルタイムゾーンにおける現在日付を返す"""
    return datetime.datetime.now().astimezone().date()


def parse_iso_timestamp_to_local_date(raw_ts: object) -> datetime.date | None:
    """ISO8601 タイムスタンプ文字列をローカルタイムゾーンの日付に変換する。無効値は None を返す"""
    if not isinstance(raw_ts, str):
        return None
    s = raw_ts.strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone().date()
    return dt.date()


def parse_epoch_to_local_date(raw_epoch: object) -> datetime.date | None:
    """Unix epoch（秒またはミリ秒）をローカルタイムゾーンの日付に変換する。ダミー小整数や無効値は None を返す"""
    if isinstance(raw_epoch, bool):
        return None
    if isinstance(raw_epoch, (int, float)):
        val = float(raw_epoch)
    elif isinstance(raw_epoch, str):
        s = raw_epoch.strip()
        if not s:
            return None
        try:
            val = float(s)
        except ValueError:
            return None
    else:
        return None

    if not math.isfinite(val) or val < MIN_VALID_EPOCH_SECONDS:
        return None

    sec = val / 1000.0 if val >= MILLISECOND_EPOCH_THRESHOLD else val
    try:
        return datetime.datetime.fromtimestamp(sec, tz=datetime.timezone.utc).astimezone().date()
    except (OverflowError, OSError, ValueError):
        return None


def _parse_rate_date(raw_date: str, line_no: int, field_name: str) -> datetime.date:
    """単価期間の日付文字列 (YYYY-MM-DD) をパースして検証する"""
    if not DATE_STR_RE.match(raw_date):
        raise ValueError(f"行 {line_no}: {field_name} の日付形式が YYYY-MM-DD ではない ({raw_date})")
    try:
        return datetime.date.fromisoformat(raw_date)
    except ValueError as e:
        raise ValueError(f"行 {line_no}: {field_name} に存在しない日付が指定されている ({raw_date})") from e


def _parse_rate_kv(kv_text: str, line_no: int, raw_line: str) -> tuple[str, str]:
    """'key: value' 形式の文字列を分解し、クォートと前後空白を除去する"""
    if ":" not in kv_text:
        raise ValueError(f"行 {line_no}: キーと値の区切り ':' が存在しない: {raw_line}")
    k, v = kv_text.split(":", 1)
    key = k.strip().strip("'\"")
    val_str = v.strip().strip("'\"")
    if not key or not val_str:
        raise ValueError(f"行 {line_no}: 単価のキーまたは値が空である: {raw_line}")
    return key, val_str


def _parse_rate_float(val_str: str, line_no: int) -> float:
    """単価文字列を非負の有限浮動小数点数としてパースする"""
    try:
        val = float(val_str)
    except ValueError as e:
        raise ValueError(f"行 {line_no}: 単価が数値ではない ({val_str})") from e
    if not math.isfinite(val) or val < 0:
        raise ValueError(f"行 {line_no}: 単価に負数または非有限値は指定できない ({val})")
    return val


def _finalize_period_item(model_key: str, item: dict[str, object], start_line: int) -> dict[str, object]:
    """期間エントリの必須フィールド・日付整合性・単価項目有無を検証する"""
    from_date = item["from"]
    until_date = item["until"]
    item_rates = item["rates"]
    if from_date is None and until_date is None:
        raise ValueError(f"行 {start_line}: モデル '{model_key}' の期間エントリに from と until の両方が省略されている")
    if isinstance(from_date, datetime.date) and isinstance(until_date, datetime.date) and from_date > until_date:
        raise ValueError(
            f"行 {start_line}: モデル '{model_key}' の適用期間で from ({from_date}) が until ({until_date}) より後になっている"
        )
    if not item_rates:
        raise ValueError(f"行 {start_line}: モデル '{model_key}' の期間エントリに単価項目が定義されていない")
    return item


def _validate_period_overlaps(model_key: str, periods: list[dict[str, object]]) -> None:
    """同一モデル内の期間エントリに重複（オーバーラップ）が無いことを検証する"""
    sorted_items = sorted(
        periods,
        key=lambda item: (
            item["from"] if isinstance(item["from"], datetime.date) else datetime.date.min,
            item["until"] if isinstance(item["until"], datetime.date) else datetime.date.max,
        ),
    )
    for prev, curr in zip(sorted_items, sorted_items[1:]):
        prev_until = prev["until"]
        curr_from = curr["from"]
        if not isinstance(prev_until, datetime.date) or not isinstance(curr_from, datetime.date) or curr_from <= prev_until:
            raise ValueError(f"モデル '{model_key}' の適用期間が重複している")


def parse_rates_yaml(content: str) -> dict[str, dict[str, float] | list[dict[str, object]]]:
    """
    外部ライブラリ (PyYAML) に依存せず、モデル単価定義 YAML をパースする。
    フラット形式（全期間共通）とリスト形式（from/until による日付範囲指定）をサポートする。
    """
    rates: dict[str, dict[str, float] | list[dict[str, object]]] = {}
    normalized_models: dict[str, str] = {}
    current_model: str | None = None
    model_mode: str | None = None
    flat_indent: int | None = None
    list_indent: int | None = None
    current_item: dict[str, object] | None = None
    current_item_indent: int | None = None
    current_item_start_line: int = 0
    current_item_seen_keys: set[str] = set()

    def _flush_current_item() -> None:
        nonlocal current_item, current_item_indent, current_item_seen_keys
        if current_model is not None and current_item is not None:
            finalized = _finalize_period_item(current_model, current_item, current_item_start_line)
            model_list = rates[current_model]
            assert isinstance(model_list, list)
            model_list.append(finalized)
            current_item = None
            current_item_indent = None
            current_item_seen_keys = set()

    def _apply_period_kv(key: str, val_str: str, line_no: int) -> None:
        assert current_item is not None and current_model is not None
        if key in current_item_seen_keys:
            raise ValueError(f"行 {line_no}: 期間エントリ内でキーが重複している ({current_model}.{key})")
        current_item_seen_keys.add(key)
        if key in ("from", "until"):
            current_item[key] = _parse_rate_date(val_str, line_no, key)
        elif key in VALID_RATE_KEYS:
            item_rates = current_item["rates"]
            assert isinstance(item_rates, dict)
            item_rates[key] = _parse_rate_float(val_str, line_no)
        else:
            raise ValueError(f"行 {line_no}: 未知の単価項目キーである ({key})")

    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        # コメント除去
        line_without_comment = raw_line.split("#", 1)[0].rstrip()
        if not line_without_comment.strip():
            continue

        indent = len(line_without_comment) - len(line_without_comment.lstrip(" "))
        stripped = line_without_comment.strip()

        if "\t" in line_without_comment[:indent]:
            raise ValueError(f"行 {line_no}: インデントにタブ文字は使用できない")

        if indent == 0:
            _flush_current_item()
            if not stripped.endswith(":") or ":" in stripped[:-1]:
                raise ValueError(f"行 {line_no}: トップレベルのモデル定義が不正: {raw_line}")
            model_key = stripped[:-1].strip().strip("'\"")
            if not model_key:
                raise ValueError(f"行 {line_no}: モデル名が空である")
            if model_key in rates:
                raise ValueError(f"行 {line_no}: モデル定義が重複している ({model_key})")
            norm_model_key = normalize_identifier(model_key)
            if norm_model_key in normalized_models:
                raise ValueError(
                    f"行 {line_no}: 正規化後のモデル名が '{normalized_models[norm_model_key]}' と重複している ({model_key})"
                )
            normalized_models[norm_model_key] = model_key
            current_model = model_key
            model_mode = None
            flat_indent = None
            list_indent = None
            rates[current_model] = {}
        else:
            if current_model is None:
                raise ValueError(f"行 {line_no}: モデル定義より前に単価項目が記述されている: {raw_line}")

            is_dash = stripped == "-" or stripped.startswith("- ")
            if model_mode is None:
                if is_dash:
                    model_mode = "list"
                    list_indent = indent
                    rates[current_model] = []
                else:
                    model_mode = "flat"
                    flat_indent = indent

            if model_mode == "flat":
                if is_dash:
                    raise ValueError(f"行 {line_no}: フラット形式とリスト形式を混在させることはできない: {raw_line}")
                if indent != flat_indent:
                    raise ValueError(f"行 {line_no}: インデント幅が揃っていない: {raw_line}")
                key, val_str = _parse_rate_kv(stripped, line_no, raw_line)
                if key not in VALID_RATE_KEYS:
                    raise ValueError(f"行 {line_no}: 未知の単価項目キーである ({key})")
                model_dict = rates[current_model]
                assert isinstance(model_dict, dict)
                if key in model_dict:
                    raise ValueError(f"行 {line_no}: 単価項目キーが重複している ({current_model}.{key})")
                model_dict[key] = _parse_rate_float(val_str, line_no)
            else:
                if is_dash:
                    if indent != list_indent:
                        raise ValueError(f"行 {line_no}: リスト要素のインデント幅が揃っていない: {raw_line}")
                    _flush_current_item()
                    current_item = {"from": None, "until": None, "rates": {}}
                    current_item_start_line = line_no
                    current_item_seen_keys = set()
                    after_dash = stripped[1:]
                    if after_dash.strip():
                        ws_len = len(after_dash) - len(after_dash.lstrip(" \t"))
                        if "\t" in after_dash[:ws_len]:
                            raise ValueError(f"行 {line_no}: インデントにタブ文字は使用できない")
                        current_item_indent = indent + 1 + ws_len
                        key, val_str = _parse_rate_kv(after_dash.strip(), line_no, raw_line)
                        _apply_period_kv(key, val_str, line_no)
                    else:
                        current_item_indent = None
                else:
                    assert list_indent is not None
                    if indent == list_indent:
                        raise ValueError(f"行 {line_no}: フラット形式とリスト形式を混在させることはできない: {raw_line}")
                    if indent < list_indent:
                        raise ValueError(f"行 {line_no}: インデント幅が揃っていない: {raw_line}")
                    if current_item is None:
                        raise ValueError(f"行 {line_no}: リスト要素の開始前に項目が記述されている: {raw_line}")
                    if current_item_indent is None:
                        current_item_indent = indent
                    elif indent != current_item_indent:
                        raise ValueError(f"行 {line_no}: インデント幅が揃っていない: {raw_line}")
                    key, val_str = _parse_rate_kv(stripped, line_no, raw_line)
                    _apply_period_kv(key, val_str, line_no)

    _flush_current_item()

    for model_key, model_rates in rates.items():
        if not model_rates:
            raise ValueError(f"モデル '{model_key}' に単価項目が定義されていない")
        if isinstance(model_rates, list):
            _validate_period_overlaps(model_key, model_rates)

    return rates


def resolve_rate_for_date(
    rate_entry: dict[str, float] | list[dict[str, object]],
    target_date: datetime.date | None = None,
) -> dict[str, float] | None:
    """単価定義エントリ（フラット辞書または日付範囲リスト）から指定日に適用される単価辞書を返す"""
    if isinstance(rate_entry, dict):
        return rate_entry
    if not isinstance(rate_entry, list):
        return None
    if target_date is None:
        target_date = _local_today()
    for period in rate_entry:
        if not isinstance(period, dict):
            continue
        from_date = period.get("from")
        until_date = period.get("until")
        if isinstance(from_date, str):
            from_date = datetime.date.fromisoformat(from_date)
        if isinstance(until_date, str):
            until_date = datetime.date.fromisoformat(until_date)
        if from_date is not None and target_date < from_date:
            continue
        if until_date is not None and target_date > until_date:
            continue
        period_rates = period.get("rates")
        if isinstance(period_rates, dict):
            return period_rates
    return None


def load_rates(path: str) -> dict[str, dict[str, float] | list[dict[str, object]]]:
    """指定されたパスから rates.yaml を読み込んでパースする"""
    if not path or not os.path.exists(path):
        raise RuntimeError(f"単価定義ファイルが存在しない: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        return parse_rates_yaml(content)
    except Exception as e:
        raise RuntimeError(f"単価定義ファイル読み込み失敗 ({path}): {e}") from e


def build_rate_norm_map(rates: dict[str, object]) -> dict[str, str]:
    """rates キーの正規化マップを構築（例: gemini-3.8-flash -> gemini-3-8-flash）"""
    norm_map: dict[str, str] = {}
    for k in rates:
        norm_map[k.lower()] = k
        norm_map[normalize_identifier(k)] = k
    return norm_map


def match_model_rate_key(
    model: str,
    rates: dict[str, object],
    norm_map: dict[str, str] | None = None,
) -> str | None:
    """
    モデル名（例: gemini-3-8-flash-high, claude-opus-5-5-low, Gemini 3.8 Flash (High)）を正規化し、
    rates 辞書内の対応するモデルキー（例: gemini-3.8-flash, claude-opus-5-5）を返す。
    未定義の場合は None を返す。
    """
    if not model or not rates:
        return None

    raw = model.strip()
    if not raw or raw == "unknown":
        return None

    if raw in rates:
        return raw

    if norm_map is None:
        norm_map = build_rate_norm_map(rates)

    base_raw = raw.split("@", 1)[0].strip()
    candidate = normalize_model_name(base_raw)
    if candidate in norm_map:
        return norm_map[candidate]

    # 末尾の effort サフィックス (-high, -medium, -low 等) や日付サフィックス (-YYYYMMDD) を段階的に除去して照合
    curr = candidate
    while True:
        next_curr = EFFORT_AND_VARIANT_SUFFIX_RE.sub("", curr)
        if next_curr == curr or not next_curr:
            break
        curr = next_curr
        if curr in norm_map:
            return norm_map[curr]

    return None


def format_usd(val: float) -> str:
    """USD コスト値を Prometheus 出力用の浮動小数点文字列に整形"""
    rounded = round(float(val), 10)
    if rounded == 0.0:
        return "0.0"
    s = f"{rounded:.10f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    return s


_LOGGED_DEV_RATES_FALLBACK = False


def default_rates_file() -> str:
    """利用可能な既定の単価定義ファイルパスを判定 ($AUTOPILOT_RATES -> /etc/autopilot5/rates.yaml -> リポジトリ内の nix/hosts/atelier/rates.yaml)"""
    global _LOGGED_DEV_RATES_FALLBACK
    env_path = os.environ.get("AUTOPILOT_RATES")
    if env_path:
        return env_path
    etc_path = "/etc/autopilot5/rates.yaml"
    if os.path.exists(etc_path):
        return etc_path
    repo_path = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nix", "hosts", "atelier", "rates.yaml")
    )
    if os.path.exists(repo_path):
        if not _LOGGED_DEV_RATES_FALLBACK:
            _LOGGED_DEV_RATES_FALLBACK = True
            print(
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 情報: {etc_path} が存在しないため、開発用の単価定義を使用する: {repo_path}",
                file=sys.stderr,
            )
        return repo_path
    return etc_path


CURRENT_STATE_VERSION = 4


class MetricsCollector:
    def __init__(
        self,
        state_file: str,
        vm_url: str,
        dry_run: bool = False,
        verbose: bool = False,
        rates_file: str | None = None,
        rates: dict[str, dict[str, float] | list[dict[str, object]]] | None = None,
    ):
        self.state_file = state_file
        self.vm_url = vm_url.rstrip("/")
        self.dry_run = dry_run
        self.verbose = verbose
        self.has_errors = False
        self.active_autopilots: dict[str, int] = {}
        self._warned_unpriced_models: set[str] = set()
        if rates is not None:
            self.rates_file = rates_file or ""
            self.rates = rates
        else:
            self.rates_file = rates_file or default_rates_file()
            self.rates = load_rates(self.rates_file)
        self._rate_norm_map = build_rate_norm_map(self.rates)
        self.state = self._load_state()

    def log(self, msg: str):
        if self.verbose:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", file=sys.stderr)

    def warn(self, msg: str):
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 警告: {msg}", file=sys.stderr)

    def error(self, msg: str):
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] エラー: {msg}", file=sys.stderr)
        self.has_errors = True

    def _warn_unpriced_model(self, model: str):
        """単価未定義モデルの警告を出力（同一インスタンス内での重複出力を抑制）"""
        if model not in self._warned_unpriced_models:
            self._warned_unpriced_models.add(model)
            self.warn(f"単価未定義のモデル: {model} (コストを 0 として扱う)")

    def _resolve_model_rates(
        self,
        model: str,
        target_date: datetime.date | None = None,
    ) -> dict[str, float] | None:
        """モデル名と対象日付から対応する単価辞書を取得"""
        rate_key = match_model_rate_key(model, self.rates, norm_map=self._rate_norm_map)
        if rate_key is None:
            return None
        rate_entry = self.rates.get(rate_key)
        if rate_entry is None:
            return None
        return resolve_rate_for_date(rate_entry, target_date=target_date)

    def calculate_cost_usd(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read: int = 0,
        cache_creation: int = 0,
        unpriced_models: set[str] | None = None,
        usage_date: datetime.date | None = None,
    ) -> float:
        """トークン増分から USD コストを算出（100万トークンあたり単価）"""
        if input_tokens <= 0 and output_tokens <= 0 and cache_read <= 0 and cache_creation <= 0:
            return 0.0

        model_rates = self._resolve_model_rates(model, target_date=usage_date)
        if model_rates is None:
            if unpriced_models is not None:
                unpriced_models.add(model)
            else:
                self._warn_unpriced_model(model)
            return 0.0

        cost = (
            input_tokens * float(model_rates.get("input", 0.0))
            + output_tokens * float(model_rates.get("output", 0.0))
            + cache_read * float(model_rates.get("cache_read", 0.0))
            + cache_creation * float(model_rates.get("cache_creation", 0.0))
        ) / 1_000_000.0
        return round(cost, 10)

    def _backfill_cost_from_tokens(self, state_data: dict):
        """cost_usd 未導入の状態ファイルから初回読み込み時に既存の tokens 実績から初期コストを算出"""
        counters = state_data.setdefault("counters", {})
        tokens = counters.get("tokens", {})
        normalized_tokens: dict[str, int] = {}
        cost_usd: dict[str, float] = {}
        for token_key, count in tokens.items():
            m_type = re.search(r',type="([^"]+)"$', token_key)
            m_model = MODEL_LABEL_RE.search(token_key)
            if not m_type or not m_model:
                normalized_tokens[token_key] = int(count)
                continue
            token_type = m_type.group(1)
            model = m_model.group(1)
            cost_key = token_key[: m_type.start()]
            # v4 以降の状態ファイルで万一 cost_usd や task ラベルが欠けていた場合の補完ガード
            # （トークンキー単体からは brief_task を復元できないため branch へフォールバックする）
            if ',task="' not in cost_key:
                m_phase = re.search(r'(?:^|,)phase="([^"]+)"', cost_key)
                m_branch = re.search(r'(?:^|,)branch="([^"]+)"', cost_key)
                phase = m_phase.group(1) if m_phase else "unknown"
                branch = m_branch.group(1) if m_branch else "unknown"
                task = resolve_task_label(phase=phase, branch=branch, brief_task="unknown")
                cost_key = f'{cost_key},task="{task}"'
            norm_token_key = f'{cost_key},type="{token_type}"'
            normalized_tokens[norm_token_key] = normalized_tokens.get(norm_token_key, 0) + int(count)
            if token_type == "thinking" or int(count) <= 0:
                continue
            inc = self.calculate_cost_usd(
                model=model,
                input_tokens=int(count) if token_type == "input" else 0,
                output_tokens=int(count) if token_type == "output" else 0,
                cache_read=int(count) if token_type == "cache_read" else 0,
                cache_creation=int(count) if token_type == "cache_creation" else 0,
            )
            cost_usd[cost_key] = round(cost_usd.get(cost_key, 0.0) + inc, 10)
        counters["tokens"] = normalized_tokens
        counters["cost_usd"] = cost_usd

    def _load_state(self) -> dict:
        """状態ファイルの読み込みとスキーママイグレーション"""
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        if data.get("version", 1) < CURRENT_STATE_VERSION:
                            self.log(f"状態ファイルをバージョン {CURRENT_STATE_VERSION} へマイグレーション")
                            # Antigravity セッションの当時確定した (repo, branch, worktree) を cid_to_meta に引き継ぐ
                            cid_to_meta = data.setdefault("cid_to_meta", {})
                            if not isinstance(cid_to_meta, dict):
                                cid_to_meta = {}
                                data["cid_to_meta"] = cid_to_meta
                            for agy_path, agy_meta in data.get("agy_offsets", {}).items():
                                if isinstance(agy_meta, dict):
                                    m_cid = re.search(r"/brain/([^/]+)/\.system_generated", str(agy_path))
                                    if m_cid:
                                        cid = m_cid.group(1)
                                        saved_repo = agy_meta.get("repo", "unknown")
                                        saved_branch = agy_meta.get("branch", "unknown")
                                        saved_ws = agy_meta.get("ws_path", "")
                                        if saved_repo != "unknown" or saved_branch != "unknown" or saved_ws:
                                            existing = cid_to_meta.get(cid, {})
                                            if not isinstance(existing, dict):
                                                existing = {}
                                            cid_to_meta[cid] = {
                                                "repo": saved_repo if saved_repo != "unknown" else existing.get("repo", "unknown"),
                                                "branch": saved_branch if saved_branch != "unknown" else existing.get("branch", "unknown"),
                                                "worktree": saved_ws or existing.get("worktree", ""),
                                            }
                            data["version"] = CURRENT_STATE_VERSION
                            data["claude_offsets"] = {}
                            data["agy_offsets"] = {}
                            data["codex_offsets"] = {}
                            data["last_orca_stats_timestamp"] = 0
                            data["autopilot_runs"] = {}
                            data["counters"] = {
                                "tokens": {},
                                "cost_usd": {},
                                "sessions": {},
                                "duration": {},
                                "autopilot_runs": {},
                            }
                        elif "cost_usd" not in data.get("counters", {}):
                            self._backfill_cost_from_tokens(data)
                        return data
                    raise ValueError(f"状態ファイルの内容が辞書型ではない: {type(data)}")
            except Exception as e:
                raise RuntimeError(f"状態ファイル読み込み失敗 ({self.state_file}): {e}") from e
        return {
            "version": CURRENT_STATE_VERSION,
            "claude_offsets": {},
            "agy_offsets": {},
            "codex_offsets": {},
            "last_orca_stats_timestamp": 0,
            "orca_sessions": {},
            "portal_cids": {},
            "cid_to_repo": {},
            "cid_to_meta": {},
            "autopilot_runs": {},
            "counters": {
                "tokens": {},
                "cost_usd": {},
                "sessions": {},
                "duration": {},
                "autopilot_runs": {},
            },
        }

    def _save_state(self):
        """状態ファイルのアトミック書き込み"""
        if self.dry_run:
            self.log("ドライランのため状態ファイルを更新しない")
            return

        # 辞書キャッシュの肥大化防止（直近 1000 件に制限）
        for key in ("orca_sessions", "portal_cids", "cid_to_repo", "cid_to_meta", "autopilot_runs"):
            d = self.state.get(key)
            if isinstance(d, dict) and len(d) > 1000:
                keys_to_remove = list(d.keys())[:-1000]
                for k in keys_to_remove:
                    del d[k]

        os.makedirs(os.path.dirname(os.path.abspath(self.state_file)), exist_ok=True)
        tmp_path = f"{self.state_file}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.state_file)
        self.log(f"状態ファイルを保存した: {self.state_file}")

    def collect_claude(self):
        """Claude Code のセッションログを差分パース"""
        home = os.path.expanduser("~")
        files = glob.glob(os.path.join(home, ".claude", "projects", "*", "*.jsonl"))
        offsets = self.state.setdefault("claude_offsets", {})
        counters = self.state.setdefault("counters", {}).setdefault("tokens", {})
        costs = self.state.setdefault("counters", {}).setdefault("cost_usd", {})
        sessions = self.state.setdefault("counters", {}).setdefault("sessions", {})

        for path in files:
            try:
                file_size = os.path.getsize(path)
                prev_data = offsets.get(path, {})
                if isinstance(prev_data, int):
                    prev_offset = prev_data
                    prev_meta = {}
                elif isinstance(prev_data, dict):
                    prev_offset = prev_data.get("offset", 0)
                    prev_meta = prev_data
                else:
                    prev_offset = 0
                    prev_meta = {}

                if prev_offset > file_size:
                    prev_offset = 0
                    prev_meta = {}

                if file_size == prev_offset:
                    continue

                new_offset = prev_offset
                session_counted = (
                    bool(prev_meta["session_counted"])
                    if "session_counted" in prev_meta
                    else (prev_offset > 0)
                )
                saw_usage = False

                # 前回のパース状態からメタデータを復元
                repo = prev_meta.get("repo") or normalize_repo_name(path)
                branch = prev_meta.get("branch") or get_git_branch_from_worktree(path)
                ws_path = prev_meta.get("ws_path", "")
                prev_branch = prev_meta.get("branch", "unknown")
                prev_brief_task = prev_meta.get("brief_task", "unknown")
                branch_brief_tasks: dict[str, str] = {}
                if prev_branch != "unknown" and prev_brief_task != "unknown":
                    branch_brief_tasks[prev_branch] = prev_brief_task
                checked_ws_paths: dict[str, tuple[str, str]] = {}
                if ws_path and branch != "unknown":
                    checked_ws_paths[ws_path] = (
                        get_git_branch_from_worktree(ws_path),
                        extract_task_from_brief(ws_path),
                    )
                    ws_branch, ws_task = checked_ws_paths[ws_path]
                    if ws_branch == branch and ws_task != "unknown":
                        branch_brief_tasks[branch] = ws_task
                prev_entrypoint = prev_meta.get("entrypoint", "")
                is_cli = (prev_entrypoint == "cli")
                is_sdk = (prev_entrypoint == "sdk-cli")
                context = "portal" if is_cli else prev_meta.get("context", "portal")
                phase = "portal" if is_cli else (prev_meta.get("phase") or ("portal" if context == "portal" else "unknown"))
                phase_locked = (phase in AUTOPILOT_PHASES and context == "autopilot") or is_cli
                saved_model = prev_meta.get("model", "unknown")
                seen_ids = {mid: True for mid in prev_meta.get("seen_message_ids", [])}

                temp_counters = {}
                temp_costs = {}
                temp_unpriced_models: set[str] = set()
                temp_sessions = {}

                with open(path, "rb") as f:
                    f.seek(prev_offset)
                    while True:
                        line_start = f.tell()
                        raw_line = f.readline()
                        if not raw_line:
                            break
                        # 不完全な行は次回に回す
                        if not raw_line.endswith(b"\n"):
                            f.seek(line_start)
                            break
                        new_offset = f.tell()

                        try:
                            line = raw_line.decode("utf-8", errors="replace")
                            record = json.loads(line)
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            continue

                        # context 判定: Claude Code では autopilot 実行時は entrypoint が sdk-cli になる
                        entrypoint = record.get("entrypoint")
                        if entrypoint == "cli":
                            is_cli = True
                            context = "portal"
                            phase = "portal"
                            phase_locked = True
                        elif entrypoint == "sdk-cli":
                            is_sdk = True
                            context = "autopilot"
                            if phase == "portal":
                                phase = "unknown"
                                phase_locked = False

                        # record 自体の gitBranch を利用（HEAD や無効値以外）
                        rec_branch = record.get("gitBranch", "")
                        if rec_branch and rec_branch != "HEAD":
                            norm_br = normalize_branch_name(rec_branch)
                            if norm_br != "unknown":
                                branch = norm_br

                        cwd = record.get("cwd", "")
                        if cwd:
                            ws_path = cwd
                            extracted_repo = normalize_repo_name(cwd)
                            if extracted_repo != "unknown":
                                repo = extracted_repo
                            if ws_path not in checked_ws_paths:
                                checked_ws_paths[ws_path] = (
                                    get_git_branch_from_worktree(ws_path),
                                    extract_task_from_brief(ws_path),
                                )
                            if branch == "unknown":
                                extracted_branch = checked_ws_paths[ws_path][0]
                                if extracted_branch != "unknown":
                                    branch = extracted_branch

                        # ワークスペースの現在のブランチと記録の branch が一致するときのみ brief.md のタスク名を採用する
                        if ws_path and branch != "unknown":
                            if ws_path not in checked_ws_paths:
                                checked_ws_paths[ws_path] = (
                                    get_git_branch_from_worktree(ws_path),
                                    extract_task_from_brief(ws_path),
                                )
                            ws_branch, ws_task = checked_ws_paths[ws_path]
                            if ws_branch == branch and ws_task != "unknown":
                                branch_brief_tasks[branch] = ws_task

                        # ユーザープロンプトからフェーズを判定（autopilot の初回指示のみ）
                        # 窓口セッション (cli) は portal に固定し、上書きさせない
                        if not is_cli and not phase_locked:
                            prompt_content = ""
                            if record.get("type") == "user":
                                msg = record.get("message")
                                if isinstance(msg, dict):
                                    content_val = msg.get("content")
                                    # ツールの結果 (list) は無視し、文字列の指示のみを対象とする
                                    if isinstance(content_val, str):
                                        prompt_content = content_val
                                elif isinstance(msg, str):
                                    prompt_content = msg
                            elif record.get("type") == "queue-operation":
                                content_val = record.get("content")
                                if isinstance(content_val, str):
                                    prompt_content = content_val

                            if prompt_content:
                                detected = detect_phase(prompt_content)
                                if detected in AUTOPILOT_PHASES:
                                    context = "autopilot"
                                    phase = detected
                                    phase_locked = True
                                elif is_sdk:
                                    fb_phase = get_phase_from_run_log(cwd or path)
                                    if fb_phase in AUTOPILOT_PHASES:
                                        phase = fb_phase
                                        context = "autopilot"
                                        phase_locked = True

                        effective_phase = "portal" if (is_cli or context == "portal") else phase
                        effective_context = "portal" if (is_cli or context == "portal") else ("autopilot" if is_sdk else context)

                        # トークン使用量のパース
                        msg = record.get("message") or {}
                        usage = msg.get("usage") or record.get("usage") or {}
                        if not usage or not isinstance(usage, dict):
                            continue

                        # 重複カウント防止: 1 つの応答の複数行に同じ message.id / requestId と usage が付与される
                        mid = msg.get("id") or record.get("requestId")
                        if mid:
                            if mid in seen_ids:
                                continue
                            seen_ids[mid] = True
                        saw_usage = True

                        model = (
                            msg.get("model")
                            or record.get("requestedModel")
                            or record.get("advisorModel")
                            or saved_model
                        )
                        model = normalize_identifier(model)
                        saved_model = model

                        input_tokens = int(usage.get("input_tokens", 0) or 0)
                        output_tokens = int(usage.get("output_tokens", 0) or 0)
                        cache_read = int(usage.get("cache_read_input_tokens", 0) or 0)
                        cache_creation = int(usage.get("cache_creation_input_tokens", 0) or 0)

                        output_details = usage.get("output_tokens_details") or {}
                        thinking = int(output_details.get("thinking_tokens", 0) or 0)

                        brief_task = branch_brief_tasks.get(branch, "unknown")
                        effective_task = resolve_task_label(
                            phase=effective_phase,
                            branch=branch,
                            brief_task=brief_task,
                        )

                        for token_type, count in [
                            ("input", input_tokens),
                            ("output", output_tokens),
                            ("cache_read", cache_read),
                            ("cache_creation", cache_creation),
                            ("thinking", thinking),
                        ]:
                            if count > 0 or token_type in ("input", "output"):
                                key = f'agent="claude",branch="{branch}",model="{model}",phase="{effective_phase}",repo="{repo}",task="{effective_task}",type="{token_type}"'
                                temp_counters[key] = temp_counters.get(key, 0) + count

                        if input_tokens > 0 or output_tokens > 0 or cache_read > 0 or cache_creation > 0:
                            usage_date = parse_iso_timestamp_to_local_date(record.get("timestamp"))
                            cost_inc = self.calculate_cost_usd(
                                model=model,
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                cache_read=cache_read,
                                cache_creation=cache_creation,
                                unpriced_models=temp_unpriced_models,
                                usage_date=usage_date,
                            )
                            cost_key = f'agent="claude",branch="{branch}",model="{model}",phase="{effective_phase}",repo="{repo}",task="{effective_task}"'
                            temp_costs[cost_key] = round(temp_costs.get(cost_key, 0.0) + cost_inc, 10)

                effective_phase = "portal" if (is_cli or context == "portal") else phase
                effective_context = "portal" if (is_cli or context == "portal") else ("autopilot" if is_sdk else context)
                brief_task = branch_brief_tasks.get(branch, "unknown")
                effective_task = resolve_task_label(
                    phase=effective_phase,
                    branch=branch,
                    brief_task=brief_task,
                )

                # 起動元・分類・ラベル情報、またはトークン観測までセッション計上を保留し、queue-operation 等のみの先行収集での誤計上を防ぐ
                ready_to_count = saw_usage or (
                    (is_cli or is_sdk)
                    and (is_cli or phase in AUTOPILOT_PHASES)
                    and branch != "unknown"
                    and bool(ws_path)
                )
                if not session_counted and ready_to_count and new_offset > 0:
                    s_key = f'agent="claude",branch="{branch}",phase="{effective_phase}",repo="{repo}"'
                    temp_sessions[s_key] = temp_sessions.get(s_key, 0) + 1
                    session_counted = True

                for um in sorted(temp_unpriced_models):
                    self._warn_unpriced_model(um)
                for k, v in temp_counters.items():
                    counters[k] = counters.get(k, 0) + v
                for k, v in temp_costs.items():
                    costs[k] = round(costs.get(k, 0.0) + v, 10)
                for k, v in temp_sessions.items():
                    sessions[k] = sessions.get(k, 0) + v

                # seen_message_ids は直近 500 件に制限して肥大化を防止する（順序を保持）
                recent_ids = list(seen_ids.keys())[-500:]
                offsets[path] = {
                    "offset": new_offset,
                    "repo": repo,
                    "branch": branch,
                    "ws_path": ws_path,
                    "phase": effective_phase,
                    "task": effective_task,
                    "brief_task": brief_task,
                    "context": effective_context,
                    "entrypoint": "cli" if is_cli else ("sdk-cli" if is_sdk else prev_entrypoint),
                    "model": saved_model,
                    "session_counted": session_counted,
                    "seen_message_ids": recent_ids,
                }

            except Exception as e:
                self.error(f"Claude ログ処理失敗 ({path}): {e}")

    def collect_antigravity(self):
        """Antigravity のセッションログを差分パース"""
        home = os.path.expanduser("~")
        files = glob.glob(
            os.path.join(home, ".gemini", "antigravity-cli", "brain", "*", ".system_generated", "logs", "transcript.jsonl")
        )
        offsets = self.state.setdefault("agy_offsets", {})
        counters = self.state.setdefault("counters", {}).setdefault("tokens", {})
        costs = self.state.setdefault("counters", {}).setdefault("cost_usd", {})
        sessions = self.state.setdefault("counters", {}).setdefault("sessions", {})

        for path in files:
            try:
                file_size = os.path.getsize(path)
                prev_data = offsets.get(path, {})
                if isinstance(prev_data, int):
                    prev_offset = prev_data
                    prev_meta = {}
                elif isinstance(prev_data, dict):
                    prev_offset = prev_data.get("offset", 0)
                    prev_meta = prev_data
                else:
                    prev_offset = 0
                    prev_meta = {}

                if prev_offset > file_size:
                    prev_offset = 0
                    prev_meta = {}

                session_counted = (
                    bool(prev_meta["session_counted"])
                    if "session_counted" in prev_meta
                    else (prev_offset > 0)
                )
                if file_size == 0 or (file_size == prev_offset and session_counted):
                    continue

                new_offset = prev_offset
                saw_usage = False

                m_cid = re.search(r"/brain/([^/]+)/\.system_generated", path)
                cid = m_cid.group(1) if m_cid else ""
                cid_map = self.state.get("cid_to_meta") or self.state.get("cid_to_repo", {})
                portal_cids = self.state.get("portal_cids", {})
                saw_user_input = bool(prev_meta.get("saw_user_input", False))

                # メタデータの復元
                repo = prev_meta.get("repo", "unknown")
                branch = prev_meta.get("branch", "unknown")
                ws_path = prev_meta.get("ws_path", "")
                prev_branch = branch
                prev_brief_task = prev_meta.get("brief_task", "unknown")
                branch_brief_tasks: dict[str, str] = {}
                if prev_branch != "unknown" and prev_brief_task != "unknown":
                    branch_brief_tasks[prev_branch] = prev_brief_task
                checked_ws_paths: dict[str, tuple[str, str]] = {}
                if (repo == "unknown" or branch == "unknown" or not ws_path) and cid:
                    meta_repo, meta_branch, meta_ws = get_antigravity_conversation_meta(cid, cid_map)
                    resolved_branch_from_meta = (branch == "unknown" and meta_branch != "unknown")
                    if repo == "unknown" or (ws_path and resolved_branch_from_meta and meta_repo != "unknown"):
                        repo = meta_repo
                    if branch == "unknown":
                        branch = meta_branch
                    if (not ws_path or resolved_branch_from_meta) and meta_ws:
                        ws_path = meta_ws

                if ws_path:
                    checked_ws_paths[ws_path] = (
                        get_git_branch_from_worktree(ws_path),
                        extract_task_from_brief(ws_path),
                    )
                    ws_branch, ws_task = checked_ws_paths[ws_path]
                    if repo == "unknown":
                        extracted_repo = normalize_repo_name(ws_path)
                        if extracted_repo != "unknown":
                            repo = extracted_repo
                    if branch == "unknown" and ws_branch != "unknown":
                        branch = ws_branch
                    # Note: cid_to_meta や prev_meta に当時の branch が残っておらず conversation_summaries.db や
                    # 本文中のパスから新規に取得した場合、branch 自体がワークスペースの現在の HEAD になるため
                    # ws_branch == branch は常に真となる（branch ラベル自体の限界と同じであり task もそれと揃う）。
                    if branch != "unknown" and ws_branch == branch and ws_task != "unknown":
                        branch_brief_tasks[branch] = ws_task

                context = prev_meta.get("context", "portal")
                if cid and cid in portal_cids:
                    context = "portal"
                phase = "portal" if (cid and cid in portal_cids) else (
                    prev_meta.get("phase") or ("portal" if context == "portal" else "unknown")
                )
                current_model = prev_meta.get("model", "unknown")

                temp_counters = {}
                temp_costs = {}
                temp_unpriced_models: set[str] = set()
                temp_sessions = {}

                with open(path, "rb") as f:
                    f.seek(prev_offset)
                    while True:
                        line_start = f.tell()
                        raw_line = f.readline()
                        if not raw_line:
                            break
                        # 不完全な行は次回に回す
                        if not raw_line.endswith(b"\n"):
                            f.seek(line_start)
                            break
                        new_offset = f.tell()

                        try:
                            line = raw_line.decode("utf-8", errors="replace")
                            record = json.loads(line)
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            continue

                        content = str(record.get("content", ""))

                        # モデル名の更新検出（USER_INPUT の <USER_SETTINGS_CHANGE> 内のみを対象とし、未設定時のみ record["model"] で補完する）
                        m_model = None
                        if record.get("type") == "USER_INPUT":
                            for settings_block in re.findall(
                                r"<USER_SETTINGS_CHANGE>(.*?)</USER_SETTINGS_CHANGE>",
                                content,
                                re.DOTALL,
                            ):
                                matched = re.search(
                                    r"The user changed setting `Model Selection` from .*? to ([^\n<]+?)\.(?:\s|<|$)",
                                    settings_block,
                                )
                                if matched:
                                    m_model = matched
                        if m_model:
                            current_model = normalize_model_name(m_model.group(1))
                        elif current_model == "unknown":
                            raw_rec_model = record.get("model")
                            if isinstance(raw_rec_model, str) and raw_rec_model.strip():
                                rec_model = normalize_model_name(raw_rec_model)
                                if rec_model != "unknown":
                                    current_model = rec_model

                        if record.get("type") == "USER_INPUT":
                            saw_user_input = True

                        # context および phase 検出
                        # last-status.json の portal に載っている conversation は常に portal を維持
                        if cid and cid in portal_cids:
                            context = "portal"
                            phase = "portal"
                        else:
                            # context 検出: 初回ターン (step_index == 0) の USER_INPUT に autopilot 固有の定型文がある場合のみ autopilot とする
                            if record.get("step_index") == 0 and record.get("type") == "USER_INPUT":
                                if (
                                    "あなたは自律実行の担当である" in content
                                    or "あなたはコードレビュアーである" in content
                                    or "あなたはリポジトリのゲート検証担当である" in content
                                ):
                                    context = "autopilot"
                                    detected = detect_phase(content)
                                    if detected in AUTOPILOT_PHASES:
                                        phase = detected
                                    else:
                                        fb = get_phase_from_run_log(ws_path)
                                        phase = fb if fb in AUTOPILOT_PHASES else "unknown"

                        # repo および branch 検出: 未特定の場合のみ content 中のワークスペースパスから抽出
                        if repo == "unknown" or branch == "unknown":
                            m_ws = re.search(r"((?:/[^/\s\'\"]+)*?/(?:orca/)?workspaces/([^/\s\'\"]+)(?:/([^/\s\'\"]+))?)", content)
                            if m_ws:
                                full_match_path = m_ws.group(1)
                                candidate = m_ws.group(2)
                                if candidate not in ("repo", "workspace", "name") and "*" not in full_match_path:
                                    if repo == "unknown":
                                        for known in get_candidate_repos():
                                            if candidate.startswith(known):
                                                repo = known
                                                break
                                        else:
                                            repo = normalize_identifier(candidate)
                                    if full_match_path not in checked_ws_paths:
                                        checked_ws_paths[full_match_path] = (
                                            get_git_branch_from_worktree(full_match_path),
                                            extract_task_from_brief(full_match_path),
                                        )
                                    extracted_br, extracted_task = checked_ws_paths[full_match_path]
                                    if branch == "unknown" and extracted_br != "unknown":
                                        branch = extracted_br
                                    if not ws_path:
                                        ws_path = full_match_path
                                        if branch != "unknown" and extracted_br == branch and extracted_task != "unknown":
                                            branch_brief_tasks[branch] = extracted_task

                        # トークン取得
                        input_tokens = int(record.get("input_tokens", 0) or 0)
                        output_tokens = int(record.get("output_tokens", 0) or 0)
                        cache_read = int(record.get("cache_read_tokens", 0) or 0)

                        if input_tokens > 0 or output_tokens > 0 or cache_read > 0:
                            saw_usage = True
                            brief_task = branch_brief_tasks.get(branch, "unknown")
                            effective_task = resolve_task_label(
                                phase=phase,
                                branch=branch,
                                brief_task=brief_task,
                            )
                            for token_type, count in [
                                ("input", input_tokens),
                                ("output", output_tokens),
                                ("cache_read", cache_read),
                            ]:
                                key = f'agent="agy",branch="{branch}",model="{current_model}",phase="{phase}",repo="{repo}",task="{effective_task}",type="{token_type}"'
                                temp_counters[key] = temp_counters.get(key, 0) + count

                            usage_date = parse_iso_timestamp_to_local_date(record.get("created_at"))
                            cost_inc = self.calculate_cost_usd(
                                model=current_model,
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                cache_read=cache_read,
                                unpriced_models=temp_unpriced_models,
                                usage_date=usage_date,
                            )
                            cost_key = f'agent="agy",branch="{branch}",model="{current_model}",phase="{phase}",repo="{repo}",task="{effective_task}"'
                            temp_costs[cost_key] = round(temp_costs.get(cost_key, 0.0) + cost_inc, 10)

                # 分類と主要ラベルの確定、または活動観測までセッション計上を保留する
                ready_to_count = saw_usage or (
                    ((bool(cid) and cid in portal_cids) or saw_user_input or (phase in AUTOPILOT_PHASES))
                    and repo != "unknown"
                    and branch != "unknown"
                )
                if not session_counted and ready_to_count and new_offset > 0:
                    s_key = f'agent="agy",branch="{branch}",phase="{phase}",repo="{repo}"'
                    temp_sessions[s_key] = temp_sessions.get(s_key, 0) + 1
                    session_counted = True

                for um in sorted(temp_unpriced_models):
                    self._warn_unpriced_model(um)
                for k, v in temp_counters.items():
                    counters[k] = counters.get(k, 0) + v
                for k, v in temp_costs.items():
                    costs[k] = round(costs.get(k, 0.0) + v, 10)
                for k, v in temp_sessions.items():
                    sessions[k] = sessions.get(k, 0) + v

                brief_task = branch_brief_tasks.get(branch, "unknown")
                effective_task = resolve_task_label(
                    phase=phase,
                    branch=branch,
                    brief_task=brief_task,
                )
                offsets[path] = {
                    "offset": new_offset,
                    "repo": repo,
                    "branch": branch,
                    "ws_path": ws_path,
                    "phase": phase,
                    "task": effective_task,
                    "brief_task": brief_task,
                    "context": context,
                    "model": current_model,
                    "saw_user_input": saw_user_input,
                    "session_counted": session_counted,
                }
                if cid and (repo != "unknown" or branch != "unknown" or ws_path):
                    self.state.setdefault("cid_to_meta", {})[cid] = {
                        "repo": repo,
                        "branch": branch,
                        "worktree": ws_path,
                    }

            except Exception as e:
                self.error(f"Antigravity ログ処理失敗 ({path}): {e}")

    @staticmethod
    def _extract_codex_user_prompt(rec_type: str, payload: dict) -> str:
        """Codex のレコードからユーザー指示テキストを抽出する（AGENTS.md 等の定型ラッパーは除外）"""
        prompt_content = ""
        if rec_type == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
            content_val = payload.get("content")
            if isinstance(content_val, str):
                prompt_content = content_val
            elif isinstance(content_val, list):
                parts = [
                    item["text"]
                    for item in content_val
                    if isinstance(item, dict)
                    and item.get("type") in ("input_text", "text")
                    and isinstance(item.get("text"), str)
                ]
                prompt_content = "\n".join(parts)
        elif rec_type == "event_msg" and payload.get("type") == "user_message":
            msg_val = payload.get("message")
            if isinstance(msg_val, str):
                prompt_content = msg_val

        stripped = prompt_content.lstrip()
        if not stripped or stripped.startswith(("# AGENTS.md", "<environment_context>")):
            return ""
        return prompt_content

    def _commit_collected_metrics(
        self,
        temp_counters: dict[str, int],
        temp_costs: dict[str, float],
        temp_sessions: dict[str, int],
        temp_unpriced_models: set[str],
    ):
        """一時集計したファイル単位のメトリクスを本番カウンタへ反映し、未定義モデル警告を出力する"""
        counters = self.state.setdefault("counters", {}).setdefault("tokens", {})
        costs = self.state.setdefault("counters", {}).setdefault("cost_usd", {})
        sessions = self.state.setdefault("counters", {}).setdefault("sessions", {})

        for um in sorted(temp_unpriced_models):
            self._warn_unpriced_model(um)
        for k, v in temp_counters.items():
            counters[k] = counters.get(k, 0) + v
        for k, v in temp_costs.items():
            costs[k] = round(costs.get(k, 0.0) + v, 10)
        for k, v in temp_sessions.items():
            sessions[k] = sessions.get(k, 0) + v

    def collect_codex(self):
        """Codex のセッションログを差分パース"""
        home = os.path.expanduser("~")
        files = glob.glob(os.path.join(home, ".codex", "sessions", "*", "*", "*", "*.jsonl"))
        offsets = self.state.setdefault("codex_offsets", {})

        for path in files:
            try:
                file_size = os.path.getsize(path)
                prev_data = offsets.get(path, {})
                if isinstance(prev_data, int):
                    prev_offset = prev_data
                    prev_meta = {}
                elif isinstance(prev_data, dict):
                    prev_offset = prev_data.get("offset", 0)
                    prev_meta = prev_data
                else:
                    prev_offset = 0
                    prev_meta = {}

                if prev_offset > file_size:
                    prev_offset = 0
                    prev_meta = {}

                if file_size == prev_offset:
                    continue

                new_offset = prev_offset
                session_counted = (
                    bool(prev_meta["session_counted"])
                    if "session_counted" in prev_meta
                    else (prev_offset > 0)
                )
                saw_activity = False
                detected_session_phases: list[str] = []

                # 前回のパース状態からメタデータを復元
                repo = prev_meta.get("repo", "unknown")
                branch = prev_meta.get("branch", "unknown")
                ws_path = prev_meta.get("ws_path", "")
                prev_branch = prev_meta.get("branch", "unknown")
                prev_brief_task = prev_meta.get("brief_task", "unknown")
                branch_brief_tasks: dict[str, str] = {}
                if prev_branch != "unknown" and prev_brief_task != "unknown":
                    branch_brief_tasks[prev_branch] = prev_brief_task
                checked_ws_paths: dict[str, tuple[str, str]] = {}
                if ws_path and branch != "unknown":
                    checked_ws_paths[ws_path] = (
                        get_git_branch_from_worktree(ws_path),
                        extract_task_from_brief(ws_path),
                    )
                    ws_branch, ws_task = checked_ws_paths[ws_path]
                    if ws_branch == branch and ws_task != "unknown":
                        branch_brief_tasks[branch] = ws_task

                prev_source = str(prev_meta.get("source", "")).strip().lower()
                prev_originator = str(prev_meta.get("originator", "")).strip().lower()
                is_portal = prev_source in ("cli", "vscode") or prev_originator in ("codex-tui", "orca_desktop")
                is_exec = prev_source == "exec" or prev_originator == "codex_exec"
                context = "portal" if is_portal else prev_meta.get("context", "portal")
                phase = "portal" if is_portal else (prev_meta.get("phase") or ("portal" if context == "portal" else "unknown"))
                current_model = prev_meta.get("model", "unknown")
                seen_ids = {rid: True for rid in prev_meta.get("seen_response_ids", [])}

                temp_counters: dict[str, int] = {}
                temp_costs: dict[str, float] = {}
                temp_unpriced_models: set[str] = set()
                temp_sessions: dict[str, int] = {}

                with open(path, "rb") as f:
                    f.seek(prev_offset)
                    while True:
                        line_start = f.tell()
                        raw_line = f.readline()
                        if not raw_line:
                            break
                        # 不完全な行は次回に回す
                        if not raw_line.endswith(b"\n"):
                            f.seek(line_start)
                            break
                        new_offset = f.tell()

                        try:
                            line = raw_line.decode("utf-8", errors="replace")
                            record = json.loads(line)
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            continue

                        if not isinstance(record, dict):
                            continue
                        rec_type = record.get("type", "")
                        payload = record.get("payload")
                        if not isinstance(payload, dict):
                            payload = {}

                        # session_meta から起動元・cwd・git.branch を抽出
                        if rec_type == "session_meta":
                            src_val = str(payload.get("source") or "").strip().lower()
                            orig_val = str(payload.get("originator") or "").strip().lower()
                            if src_val:
                                prev_source = src_val
                            if orig_val:
                                prev_originator = orig_val
                            if src_val in ("cli", "vscode") or orig_val in ("codex-tui", "orca_desktop"):
                                is_portal = True
                                is_exec = False
                                context = "portal"
                                phase = "portal"
                            elif src_val == "exec" or orig_val == "codex_exec":
                                is_exec = True
                                is_portal = False
                                context = "autopilot"
                                if phase == "portal":
                                    phase = "unknown"

                            git_info = payload.get("git")
                            if isinstance(git_info, dict):
                                rec_branch = git_info.get("branch", "")
                                if rec_branch and rec_branch != "HEAD":
                                    norm_br = normalize_branch_name(rec_branch)
                                    if norm_br != "unknown":
                                        branch = norm_br

                            cwd = payload.get("cwd", "")
                            if cwd:
                                ws_path = cwd
                                extracted_repo = normalize_repo_name(cwd)
                                if extracted_repo != "unknown":
                                    repo = extracted_repo
                                if ws_path not in checked_ws_paths:
                                    checked_ws_paths[ws_path] = (
                                        get_git_branch_from_worktree(ws_path),
                                        extract_task_from_brief(ws_path),
                                    )
                                if branch == "unknown":
                                    extracted_branch = checked_ws_paths[ws_path][0]
                                    if extracted_branch != "unknown":
                                        branch = extracted_branch

                        elif rec_type == "event_msg" and payload.get("type") == "thread_settings_applied":
                            thread_settings = payload.get("thread_settings")
                            if isinstance(thread_settings, dict):
                                raw_model = thread_settings.get("model")
                                if raw_model:
                                    current_model = normalize_model_name(str(raw_model))
                                ts_cwd = thread_settings.get("cwd", "")
                                if ts_cwd and not ws_path:
                                    ws_path = ts_cwd
                                    extracted_repo = normalize_repo_name(ts_cwd)
                                    if extracted_repo != "unknown":
                                        repo = extracted_repo

                        elif rec_type == "turn_context":
                            raw_model = payload.get("model")
                            if raw_model and current_model == "unknown":
                                current_model = normalize_model_name(str(raw_model))
                            tc_cwd = payload.get("cwd", "")
                            if tc_cwd and not ws_path:
                                ws_path = tc_cwd
                                extracted_repo = normalize_repo_name(tc_cwd)
                                if extracted_repo != "unknown":
                                    repo = extracted_repo

                        # ワークスペースの現在のブランチと記録の branch が一致するときのみ brief.md のタスク名を採用する
                        if ws_path and branch != "unknown":
                            if ws_path not in checked_ws_paths:
                                checked_ws_paths[ws_path] = (
                                    get_git_branch_from_worktree(ws_path),
                                    extract_task_from_brief(ws_path),
                                )
                            ws_branch, ws_task = checked_ws_paths[ws_path]
                            if ws_branch == branch and ws_task != "unknown":
                                branch_brief_tasks[branch] = ws_task

                        # ユーザープロンプトからフェーズを判定（portal セッションは portal 固定）
                        if not is_portal:
                            prompt_content = self._extract_codex_user_prompt(rec_type, payload)
                            if prompt_content:
                                saw_activity = True
                                detected = detect_phase(prompt_content)
                                if detected in AUTOPILOT_PHASES:
                                    context = "autopilot"
                                    phase = detected
                                    detected_session_phases.append(detected)
                                elif is_exec and phase == "unknown":
                                    fb_phase = get_phase_from_run_log(ws_path or path)
                                    if fb_phase in AUTOPILOT_PHASES:
                                        phase = fb_phase
                                        context = "autopilot"

                        if rec_type != "token_usage_record":
                            continue

                        usage = payload.get("usage")
                        if not isinstance(usage, dict) or not usage:
                            continue

                        rid = payload.get("response_id")
                        if rid:
                            if rid in seen_ids:
                                continue
                            seen_ids[rid] = True

                        saw_activity = True

                        if not is_portal and is_exec and phase == "unknown":
                            fb_phase = get_phase_from_run_log(ws_path or path)
                            if fb_phase in AUTOPILOT_PHASES:
                                phase = fb_phase
                                context = "autopilot"

                        effective_phase = "portal" if (is_portal or context == "portal") else phase
                        brief_task = branch_brief_tasks.get(branch, "unknown")
                        effective_task = resolve_task_label(
                            phase=effective_phase,
                            branch=branch,
                            brief_task=brief_task,
                        )

                        raw_input_tokens = int(usage.get("input_tokens", 0) or 0)
                        cache_read = int(usage.get("cached_input_tokens", 0) or 0)
                        cache_creation = int(usage.get("cache_write_input_tokens", 0) or 0)
                        output_tokens = int(usage.get("output_tokens", 0) or 0)
                        thinking = int(usage.get("reasoning_output_tokens", 0) or 0)
                        # OpenAI/Codex は cached_input_tokens が input_tokens の内数のため差し引いて非キャッシュ入力を求める
                        non_cached_input = max(0, raw_input_tokens - cache_read)

                        for token_type, count in [
                            ("input", non_cached_input),
                            ("output", output_tokens),
                            ("cache_read", cache_read),
                            ("cache_creation", cache_creation),
                            ("thinking", thinking),
                        ]:
                            if count > 0 or token_type in ("input", "output"):
                                key = f'agent="codex",branch="{branch}",model="{current_model}",phase="{effective_phase}",repo="{repo}",task="{effective_task}",type="{token_type}"'
                                temp_counters[key] = temp_counters.get(key, 0) + count

                        if non_cached_input > 0 or output_tokens > 0 or cache_read > 0 or cache_creation > 0:
                            usage_date = parse_iso_timestamp_to_local_date(record.get("timestamp"))
                            cost_inc = self.calculate_cost_usd(
                                model=current_model,
                                input_tokens=non_cached_input,
                                output_tokens=output_tokens,
                                cache_read=cache_read,
                                cache_creation=cache_creation,
                                unpriced_models=temp_unpriced_models,
                                usage_date=usage_date,
                            )
                            cost_key = f'agent="codex",branch="{branch}",model="{current_model}",phase="{effective_phase}",repo="{repo}",task="{effective_task}"'
                            temp_costs[cost_key] = round(temp_costs.get(cost_key, 0.0) + cost_inc, 10)

                effective_phase = "portal" if (is_portal or context == "portal") else phase
                effective_context = "portal" if (is_portal or context == "portal") else ("autopilot" if is_exec else context)
                brief_task = branch_brief_tasks.get(branch, "unknown")
                effective_task = resolve_task_label(
                    phase=effective_phase,
                    branch=branch,
                    brief_task=brief_task,
                )

                # ファイル単位で正常に読み切れた場合のみ本番カウンタとオフセットに反映する
                # exec セッションは同一ファイルへの codex exec resume でフェーズが遷移するため、
                # 定型プロンプト出現ごとに該当フェーズで 1 セッション計上し、収集タイミングによる食い違いを防ぐ
                if is_portal:
                    if not session_counted and new_offset > 0:
                        s_key = f'agent="codex",branch="{branch}",phase="portal",repo="{repo}"'
                        temp_sessions[s_key] = temp_sessions.get(s_key, 0) + 1
                        session_counted = True
                else:
                    for sess_phase in detected_session_phases:
                        s_key = f'agent="codex",branch="{branch}",phase="{sess_phase}",repo="{repo}"'
                        temp_sessions[s_key] = temp_sessions.get(s_key, 0) + 1
                        session_counted = True
                    if not session_counted and saw_activity and new_offset > 0:
                        s_key = f'agent="codex",branch="{branch}",phase="{effective_phase}",repo="{repo}"'
                        temp_sessions[s_key] = temp_sessions.get(s_key, 0) + 1
                        session_counted = True

                self._commit_collected_metrics(
                    temp_counters, temp_costs, temp_sessions, temp_unpriced_models
                )

                recent_ids = list(seen_ids.keys())[-500:]
                offsets[path] = {
                    "offset": new_offset,
                    "repo": repo,
                    "branch": branch,
                    "ws_path": ws_path,
                    "phase": effective_phase,
                    "task": effective_task,
                    "brief_task": brief_task,
                    "context": effective_context,
                    "source": prev_source,
                    "originator": prev_originator,
                    "model": current_model,
                    "session_counted": session_counted,
                    "seen_response_ids": recent_ids,
                }

            except Exception as e:
                self.error(f"Codex ログ処理失敗 ({path}): {e}")

    def collect_opencode(self, db_path: Path | None = None):
        """OpenCode V2 の確定したメッセージ使用量をセッション単位で差分収集する。"""
        if db_path is None:
            data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
            db_path = data_home / "opencode/opencode.db"
        if not db_path.exists():
            return
        offsets = self.state.setdefault("opencode_offsets", {})
        next_offsets = {}
        token_counters = {}
        cost_counters = {}
        session_counters = {}
        unpriced_models = set()
        try:
            with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                for session_id, directory, earliest in db.execute("""
                    SELECT id, directory, CASE WHEN fork_session_id IS NOT NULL THEN time_created ELSE 0 END
                    FROM session_v2
                """):
                    previous = offsets.get(session_id, {})
                    after_seq = previous.get("seq", -1)
                    repo = previous.get("repo") or normalize_repo_name(directory)
                    branch = previous.get("branch") or get_git_branch_from_worktree(directory)
                    counted = previous.get("counted", False)
                    last_seq = after_seq
                    pending = []

                    # 生成途中の行は完了まで再確認する。fork 前からあるメッセージは stats と同じ条件で除く。
                    for seq, completed, model_id, raw_tokens, time_created in db.execute("""
                        WITH messages AS (
                            SELECT seq, type, time_created, data FROM session_message
                            WHERE session_id = :session AND seq > :after
                            UNION ALL
                            SELECT seq, type, time_created, data FROM session_message
                            WHERE session_id = :session AND seq IN (SELECT value FROM json_each(:pending))
                        )
                        SELECT
                            seq,
                            CASE WHEN type = 'assistant' THEN json_extract(data, '$.time.completed') IS NOT NULL
                                 ELSE json_extract(data, '$.status') IN ('completed', 'failed') END,
                            json_extract(data, '$.model.id'),
                            json_extract(data, '$.tokens'),
                            time_created
                        FROM messages
                        WHERE time_created >= :earliest AND type IN ('assistant', 'compaction')
                    """, {
                        "session": session_id,
                        "earliest": earliest,
                        "after": after_seq,
                        "pending": json.dumps(previous.get("pending", [])),
                    }):
                        last_seq = max(last_seq, seq)
                        if not completed:
                            pending.append(seq)
                            continue
                        if raw_tokens is None:
                            continue
                        usage = json.loads(raw_tokens)
                        thinking = usage["reasoning"]
                        # 既存の総量パネルは thinking を内訳として除外する。
                        counts = {
                            "input": usage["input"],
                            "output": usage["output"] + thinking,
                            "cache_read": usage["cache"]["read"],
                            "cache_creation": usage["cache"]["write"],
                            "thinking": thinking,
                        }
                        model = normalize_model_name(model_id)
                        labels = f'agent="opencode",branch="{branch}",model="{model}",phase="portal",repo="{repo}",task="portal"'
                        for token_type, count in counts.items():
                            if count > 0 or token_type in ("input", "output"):
                                key = f'{labels},type="{token_type}"'
                                token_counters[key] = token_counters.get(key, 0) + count
                        usage_date = parse_epoch_to_local_date(time_created)
                        cost_kwargs = {"usage_date": usage_date} if usage_date is not None else {}
                        cost_counters[labels] = cost_counters.get(labels, 0.0) + self.calculate_cost_usd(
                            model=model,
                            input_tokens=counts["input"],
                            output_tokens=counts["output"],
                            cache_read=counts["cache_read"],
                            cache_creation=counts["cache_creation"],
                            unpriced_models=unpriced_models,
                            **cost_kwargs,
                        )
                        if not counted:
                            key = f'agent="opencode",branch="{branch}",phase="portal",repo="{repo}"'
                            session_counters[key] = session_counters.get(key, 0) + 1
                            counted = True
                    next_offsets[session_id] = {
                        "seq": last_seq,
                        "pending": pending,
                        "repo": repo,
                        "branch": branch,
                        "counted": counted,
                    }
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as e:
            self.error(f"OpenCode DB の収集に失敗 ({db_path}): {e}")
            return

        self._commit_collected_metrics(token_counters, cost_counters, session_counters, unpriced_models)
        offsets.update(next_offsets)

    def update_active_sessions(self):
        """last-status.json から稼働中ペインの情報を更新蓄積"""
        home = os.path.expanduser("~")
        last_status_path = os.path.join(home, ".config", "orca", "agent-hooks", "last-status.json")
        if not os.path.exists(last_status_path):
            return

        orca_sessions = self.state.setdefault("orca_sessions", {})
        portal_cids = self.state.setdefault("portal_cids", {})
        cid_to_repo = self.state.setdefault("cid_to_repo", {})
        cid_to_meta = self.state.setdefault("cid_to_meta", {})

        try:
            with open(last_status_path, "r", encoding="utf-8") as f:
                status_data = json.load(f)
                entries = status_data.get("entries", {})
                for pane_key, entry in entries.items():
                    raw_agent = (
                        entry.get("source")
                        or entry.get("agentPresence", {}).get("agent")
                        or entry.get("payload", {}).get("agentType")
                    )
                    agent_name = "unknown"
                    if raw_agent:
                        agent_name = "agy" if "antigravity" in raw_agent.lower() else normalize_identifier(raw_agent)
                        if agent_name == "opencode2":
                            agent_name = "opencode"

                    wt = entry.get("worktreeId", "")
                    wt_path = wt.split("::")[-1] if "::" in wt else wt
                    repo = normalize_repo_name(wt_path) if wt_path else "unknown"
                    branch = get_git_branch_from_worktree(wt_path) if wt_path else "unknown"

                    s_entry = orca_sessions.setdefault(pane_key, {})
                    if agent_name != "unknown":
                        s_entry["agent"] = agent_name
                    if repo != "unknown":
                        s_entry["repo"] = repo
                    if branch != "unknown":
                        s_entry["branch"] = branch
                    # Orca UI 上のペインは人間との対話窓口（portal）である
                    s_entry["context"] = "portal"
                    s_entry["phase"] = "portal"

                    # Antigravity の conversation_id との対応、および portal CID の記録
                    provider_session = entry.get("providerSession", {})
                    if provider_session.get("key") == "conversation_id":
                        cid = provider_session.get("id")
                        if cid:
                            portal_cids[cid] = True
                            if repo != "unknown":
                                cid_to_repo[cid] = repo
                            existing_meta = cid_to_meta.get(cid, {})
                            if not isinstance(existing_meta, dict):
                                existing_meta = {}
                            cid_to_meta[cid] = {
                                "repo": repo if repo != "unknown" else existing_meta.get("repo", "unknown"),
                                "branch": branch if branch != "unknown" else existing_meta.get("branch", "unknown"),
                                "worktree": wt_path or existing_meta.get("worktree", ""),
                            }
        except Exception as e:
            self.warn(f"last-status.json 読み取り警告: {e}")

    def collect_orca_stats(self):
        """~/.config/orca/orca-stats.json をパースしてセッション時間等を集計"""
        self.update_active_sessions()

        home = os.path.expanduser("~")
        stats_path = os.path.join(home, ".config", "orca", "orca-stats.json")
        if not os.path.exists(stats_path):
            return

        last_ts = self.state.get("last_orca_stats_timestamp", 0)
        duration_counters = self.state.setdefault("counters", {}).setdefault("duration", {})
        orca_sessions = self.state.setdefault("orca_sessions", {})

        try:
            with open(stats_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            events = data.get("events", [])
            max_ts = last_ts
            temp_duration = {}

            for ev in events:
                ev_type = ev.get("type")
                ev_at = ev.get("at", 0)

                # start イベントで sessionKey と worktree を記録
                if ev_type == "agent_start":
                    meta = ev.get("meta", {})
                    sk = meta.get("sessionKey", "")
                    wt = ev.get("worktreeId", "")
                    wt_path = wt.split("::")[-1] if "::" in wt else wt
                    if sk:
                        s_entry = orca_sessions.setdefault(sk, {})
                        if wt_path:
                            repo = normalize_repo_name(wt_path)
                            branch = get_git_branch_from_worktree(wt_path)
                            if repo != "unknown":
                                s_entry["repo"] = repo
                            if branch != "unknown":
                                s_entry["branch"] = branch
                        s_entry["context"] = "portal"
                        s_entry["phase"] = "portal"

                if ev_at <= last_ts:
                    continue

                if ev_at > max_ts:
                    max_ts = ev_at

                if ev_type == "agent_stop":
                    meta = ev.get("meta", {})
                    sk = meta.get("sessionKey", "")
                    duration_ms = meta.get("durationMs", 0)
                    if duration_ms <= 0:
                        continue

                    duration_sec = round(duration_ms / 1000.0, 3)
                    session_info = orca_sessions.get(sk, {})
                    agent = session_info.get("agent", "unknown")
                    repo = session_info.get("repo", "unknown")
                    branch = session_info.get("branch", "unknown")
                    phase = "portal"

                    key = f'agent="{agent}",branch="{branch}",phase="{phase}",repo="{repo}"'
                    temp_duration[key] = round(temp_duration.get(key, 0.0) + duration_sec, 3)

            for k, v in temp_duration.items():
                duration_counters[k] = round(duration_counters.get(k, 0.0) + v, 3)

            self.state["last_orca_stats_timestamp"] = max_ts

        except Exception as e:
            self.error(f"orca-stats.json 処理失敗: {e}")

    def collect_autopilot_runs(self):
        """/home/nixos/orca/workspaces/*/*/.autopilot/ の実行結果および稼働中ステータスを集計"""
        self.active_autopilots = {}
        base_dir = "/home/nixos/orca/workspaces"
        if not os.path.exists(base_dir):
            return

        dirs = glob.glob(os.path.join(base_dir, "*", "*", ".autopilot"))
        recorded_runs = self.state.setdefault("autopilot_runs", {})
        runs_counter = self.state.setdefault("counters", {}).setdefault("autopilot_runs", {})

        for d in dirs:
            try:
                status_file = os.path.join(d, "status")

                if not os.path.exists(status_file):
                    continue

                with open(status_file, "r", encoding="utf-8", errors="replace") as f:
                    raw_status = f.read().strip()

                if not raw_status:
                    continue

                first_line = raw_status.splitlines()[0].strip()
                # status ファイルは "done", "failed: <理由>", "needs-human: <理由>", "stopped: <理由>" または実行中フェーズが書かれる
                result_type = first_line.split(":", 1)[0].strip()

                # 未完了ステータスの場合、run.pid の生存を確認して稼働中メトリクス (nuage_ai_agent_autopilot_active) を記録
                if not is_terminal_autopilot_status(first_line):
                    if get_running_autopilot_pid(d) is not None:
                        impl, level = extract_autopilot_impl_and_level(d, first_line)
                        ws_dir = os.path.dirname(d)
                        repo = normalize_repo_name(d)
                        branch = get_git_branch_from_worktree(ws_dir)
                        task = extract_task_from_brief(ws_dir)
                        pr = extract_pr_number(
                            ws_dir, repo=repo, default="unknown", allow_fallback=False
                        )
                        phase = normalize_autopilot_phase(first_line)

                        active_key = (
                            f'branch="{branch}",impl="{impl}",level="{level}",'
                            f'phase="{phase}",pr="{pr}",repo="{repo}",task="{task}"'
                        )
                        self.active_autopilots[active_key] = 1
                    continue

                # 完了ステータスのみ集計対象とする
                if result_type not in ("done", "failed", "needs-human"):
                    continue

                status_mtime = os.path.getmtime(status_file)
                prev_record = recorded_runs.get(d)

                if prev_record and prev_record.get("status") == raw_status and prev_record.get("mtime") == status_mtime:
                    continue

                # run.log から impl, level を抽出（最新の start 行を採用、既存仕様の値を維持）
                impl = "unknown"
                level = "unknown"
                run_log_file = os.path.join(d, "run.log")
                if os.path.exists(run_log_file):
                    with open(run_log_file, "r", encoding="utf-8", errors="replace") as f:
                        for line in f:
                            m_start = AUTOPILOT_START_LINE_RE.match(line)
                            if m_start:
                                impl = normalize_identifier(m_start.group(1))
                                level = normalize_identifier(m_start.group(2))

                # パスから repo を判定
                ws_dir = os.path.dirname(d)
                repo = normalize_repo_name(d)
                branch = get_git_branch_from_worktree(ws_dir)
                task = extract_task_from_brief(ws_dir)
                pr = extract_pr_number(ws_dir, repo=repo)

                key = f'branch="{branch}",impl="{impl}",level="{level}",pr="{pr}",repo="{repo}",result="{result_type}",task="{task}"'
                runs_counter[key] = runs_counter.get(key, 0) + 1

                recorded_runs[d] = {
                    "status": raw_status,
                    "result_type": result_type,
                    "mtime": status_mtime,
                }

            except Exception as e:
                self.error(f"autopilot ログ処理失敗 ({d}): {e}")

    def generate_prometheus_payload(self) -> str:
        """Prometheus Exposition Format のテキストを生成"""
        lines = []
        counters = self.state.get("counters", {})

        # 1. tokens
        token_data = counters.get("tokens", {})
        if token_data:
            lines.append("# HELP nuage_ai_agent_tokens_total Total tokens used by AI agents")
            lines.append("# TYPE nuage_ai_agent_tokens_total counter")
            for k in sorted(token_data.keys()):
                lines.append(f"nuage_ai_agent_tokens_total{{{k}}} {token_data[k]}")

        # モデル名の正規化と単価の有無の判定をコスト計算と共有する。
        models = {match.group(1) for key in token_data if (match := MODEL_LABEL_RE.search(key))}
        if models:
            today = _local_today()
            lines.append("# HELP nuage_ai_agent_model_rate_configured Whether the model has a configured price")
            lines.append("# TYPE nuage_ai_agent_model_rate_configured gauge")
            for model in sorted(models):
                configured = int(self._resolve_model_rates(model, target_date=today) is not None)
                lines.append(f'nuage_ai_agent_model_rate_configured{{model="{escape_prometheus_label(model)}"}} {configured}')

        # 2. cost_usd
        cost_data = counters.get("cost_usd", {})
        if cost_data:
            lines.append("# HELP nuage_ai_agent_cost_usd_total Total cost in USD used by AI agents")
            lines.append("# TYPE nuage_ai_agent_cost_usd_total counter")
            for k in sorted(cost_data.keys()):
                lines.append(f"nuage_ai_agent_cost_usd_total{{{k}}} {format_usd(cost_data[k])}")

        # 3. sessions
        session_data = counters.get("sessions", {})
        if session_data:
            lines.append("# HELP nuage_ai_agent_sessions_total Total sessions started by AI agents")
            lines.append("# TYPE nuage_ai_agent_sessions_total counter")
            for k in sorted(session_data.keys()):
                lines.append(f"nuage_ai_agent_sessions_total{{{k}}} {session_data[k]}")

        # 4. duration
        duration_data = counters.get("duration", {})
        if duration_data:
            lines.append("# HELP nuage_ai_agent_session_duration_seconds_total Total duration of AI agent sessions in seconds")
            lines.append("# TYPE nuage_ai_agent_session_duration_seconds_total counter")
            for k in sorted(duration_data.keys()):
                lines.append(f"nuage_ai_agent_session_duration_seconds_total{{{k}}} {duration_data[k]}")

        # 5. autopilot runs
        runs_data = counters.get("autopilot_runs", {})
        if runs_data:
            lines.append("# HELP nuage_ai_agent_autopilot_runs_total Total autopilot runs by result")
            lines.append("# TYPE nuage_ai_agent_autopilot_runs_total counter")
            for k in sorted(runs_data.keys()):
                lines.append(f"nuage_ai_agent_autopilot_runs_total{{{k}}} {runs_data[k]}")

        # 6. autopilot active
        if self.active_autopilots:
            lines.append("# HELP nuage_ai_agent_autopilot_active Whether an autopilot task is currently running (1 for running)")
            lines.append("# TYPE nuage_ai_agent_autopilot_active gauge")
            for k in sorted(self.active_autopilots.keys()):
                lines.append(f"nuage_ai_agent_autopilot_active{{{k}}} {self.active_autopilots[k]}")

        if lines:
            lines.append("")
        return "\n".join(lines)

    def send_to_victoriametrics(self, payload: str):
        """VictoriaMetrics へ HTTP POST で送信"""
        if not payload.strip():
            self.log("送信すべきメトリクスがありません")
            return

        url = f"{self.vm_url}/api/v1/import/prometheus"
        self.log(f"VictoriaMetrics へ送信中: {url}")

        req = urllib.request.Request(
            url,
            data=payload.encode("utf-8"),
            headers={"Content-Type": "text/plain"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
                if status in (200, 204):
                    self.log(f"送信成功 (HTTP {status})")
                else:
                    raise RuntimeError(f"予期しないステータスコード: HTTP {status}")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP エラー ({e.code}): {body}") from e
        except Exception as e:
            raise RuntimeError(f"VictoriaMetrics への接続失敗: {e}") from e

    def run(self):
        """集計処理を実行し、結果を送信または出力"""
        start_time = time.time()
        self.log("メトリクス集計開始")

        self.update_active_sessions()
        self.collect_claude()
        self.collect_antigravity()
        self.collect_codex()
        self.collect_opencode()
        self.collect_orca_stats()
        self.collect_autopilot_runs()

        payload = self.generate_prometheus_payload()

        if self.dry_run:
            print(payload, end="")
            self.log(f"ドライラン完了 (処理時間: {time.time() - start_time:.3f}s)")
            if self.has_errors:
                sys.exit(1)
            return

        if payload.strip():
            self.send_to_victoriametrics(payload)
        else:
            self.log("メトリクスが空のため送信をスキップした")

        self._save_state()
        self.log(f"集計完了 (処理時間: {time.time() - start_time:.3f}s)")

        if self.has_errors:
            sys.exit(1)


def default_state_file() -> str:
    """利用可能な既定の状態ファイルパスを判定"""
    env_path = os.environ.get("AI_METRICS_STATE_FILE")
    if env_path:
        return env_path
    primary = "/var/lib/atelier/ai-agent-metrics-state.json"
    primary_dir = os.path.dirname(primary)
    if os.path.exists(primary_dir) and os.access(primary_dir, os.W_OK):
        return primary
    return os.path.expanduser("~/.config/orca/ai-metrics-state.json")


def main():
    parser = argparse.ArgumentParser(description="AI Agent 使用量メトリクスの収集と VictoriaMetrics 連携")
    parser.add_argument(
        "--vm-url",
        default=os.environ.get("VICTORIAMETRICS_URL", "http://10.20.1.20:8427"),
        help="VictoriaMetrics のベースURL (既定: http://10.20.1.20:8427)",
    )
    parser.add_argument(
        "--state-file",
        default=default_state_file(),
        help="状態ファイルの保存パス",
    )
    parser.add_argument(
        "--rates-file",
        default=None,
        help="モデル単価定義ファイルのパス (既定: $AUTOPILOT_RATES -> /etc/autopilot5/rates.yaml -> リポジトリ内の nix/hosts/atelier/rates.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="VictoriaMetrics への送信を行わず、生成メトリクスを標準出力に表示する",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="詳細ログを出力する",
    )

    args = parser.parse_args()

    collector = MetricsCollector(
        state_file=args.state_file,
        vm_url=args.vm_url,
        dry_run=args.dry_run,
        verbose=args.verbose,
        rates_file=args.rates_file,
    )
    collector.run()


if __name__ == "__main__":
    main()
