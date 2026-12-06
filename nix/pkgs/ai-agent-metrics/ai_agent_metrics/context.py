"""作業コンテキスト・識別子正規化・日付変換ユーティリティ"""

from contextlib import closing
import datetime
import functools
import json
import math
import os
import re
import sqlite3

KNOWN_REPOS = [
    "nuage-cluster",
    "nuage-autopilot5",
    "pechka",
    "nuage-monitoring-stack",
    "nuage-usage-ledger",
    "nuage-workspace",
]

AUTOPILOT_START_LINE_RE = re.compile(r"^(?:\[[^\]]*\]\s*)?start\s+impl=(\S+)\s+level=(\S+)")
AUTOPILOT_PR_LINE_RE = re.compile(r"^\[\d{2}:\d{2}:\d{2}\] PR #(\d+)$", re.MULTILINE)
TERMINAL_AUTOPILOT_STATUSES = ("done", "failed", "needs-human", "stopped")
AUTOPILOT_PHASES = ("implement", "review", "fix", "summarize", "gate")

MIN_VALID_EPOCH_SECONDS = 1_000_000_000
MILLISECOND_EPOCH_THRESHOLD = 100_000_000_000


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


def normalize_identifier(val: str | None, default: str = "unknown") -> str:
    """メトリクスラベル用文字列の正規化（英数字・ハイフン・アンダースコア以外を置換）"""
    if not val:
        return default
    val = val.strip().lower()
    val = re.sub(r"[^a-z0-9_\-]+", "-", val)
    val = val.strip("-")
    return val or default


def normalize_branch_name(val: str | None, default: str = "unknown") -> str:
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


def normalize_repo_name(raw: str | None) -> str:
    """ワークスペースパスやプロジェクト名からリポジトリ名を抽出して正規化"""
    if not raw:
        return "unknown"

    if raw.startswith("file://"):
        raw = raw[len("file://") :]

    m = re.search(r"/(?:orca/)?workspaces/([^/\s\'\"]+)", raw)
    if m:
        candidate = m.group(1)
        if candidate not in ("repo", "workspace", "name"):
            for known in get_candidate_repos():
                if candidate.startswith(known):
                    return known
            return normalize_identifier(candidate)

    m = re.search(r"-home-nixos-orca-workspaces-([a-zA-Z0-9_\-]+)", raw)
    if m:
        part = m.group(1)
        for known in get_candidate_repos():
            if part.startswith(known):
                return known
        return normalize_identifier(part)

    if (
        "/projects/-tmp/" in raw
        or raw.endswith("-tmp")
        or raw == "/tmp"
        or raw.endswith("/tmp")
        or raw.startswith("/tmp/")
    ):
        return "tmp"

    return normalize_identifier(raw)


def normalize_model_name(raw: str | None) -> str:
    """モデル名の正規化（例: Gemini 3.8 Flash (High) -> gemini-3-8-flash-high）"""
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

    if repo_url_pattern:
        for content in sources:
            matches = repo_url_pattern.findall(content)
            if matches:
                return matches[-1]

    for content in sources:
        matches = url_pattern.findall(content)
        if matches:
            return matches[-1]

    for content in sources:
        matches = pr_pattern.findall(content)
        if matches:
            return matches[-1]

    return default


def is_terminal_autopilot_status(raw_status: str) -> bool:
    """
    .autopilot/status の先頭行が完了系 (done, failed:, needs-human:, stopped:)
    または空・無効値であるかを判定する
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
    """.autopilot/status の内容から実行フェーズ名を正規化して抽出する"""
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


@functools.lru_cache(maxsize=32)
def _read_run_log_steps(run_log_path: str, mtime: float) -> list[str]:
    """run.log の最新 start 行以降から記録されたフェーズ履歴を抽出（mtime でキャッシュ）"""
    del mtime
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
    if "あなたはリポジトリのゲート検証担当である" in content or (
        "ゲートの手順書" in content and "実際に実行して確かめる" in content
    ):
        return "gate"
    if "あなたはコードレビュアーである" in content or "コードレビュアー" in content:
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
        with closing(sqlite3.connect(db_path)) as conn:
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
                        resolved_branch_from_db = branch == "unknown" and db_branch != "unknown"
                        if (not ws_path or resolved_branch_from_db) and db_ws:
                            ws_path = db_ws
                        if repo == "unknown" or (
                            had_cached_ws and resolved_branch_from_db and ws_path == db_ws and db_repo != "unknown"
                        ):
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
