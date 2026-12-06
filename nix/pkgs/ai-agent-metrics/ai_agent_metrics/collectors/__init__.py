"""各 AI Agent コレクタ共通の差分読み込み・ワークスペースメタデータ補助"""

import json

from ..context import extract_task_from_brief, get_git_branch_from_worktree


def parse_prev_offset(offsets: dict, path: str, file_size: int) -> tuple[int, dict, bool]:
    """offsets マップから前回オフセット・メタデータ・セッション計上済みフラグを復元する"""
    prev_data = offsets.get(path, {})
    if isinstance(prev_data, int):
        prev_offset = prev_data
        prev_meta: dict = {}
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
    return prev_offset, prev_meta, session_counted


def get_workspace_info(
    ws_path: str,
    checked_ws_paths: dict[str, tuple[str, str]],
) -> tuple[str, str]:
    """ワークスペースの (git branch, brief task) をキャッシュ付きで取得する"""
    if ws_path not in checked_ws_paths:
        checked_ws_paths[ws_path] = (
            get_git_branch_from_worktree(ws_path),
            extract_task_from_brief(ws_path),
        )
    return checked_ws_paths[ws_path]


def sync_branch_brief_task(
    ws_path: str,
    branch: str,
    checked_ws_paths: dict[str, tuple[str, str]],
    branch_brief_tasks: dict[str, str],
) -> None:
    """ワークスペースの現在ブランチと一致する場合のみ brief.md のタスク名を紐づける"""
    if ws_path and branch != "unknown":
        ws_branch, ws_task = get_workspace_info(ws_path, checked_ws_paths)
        if ws_branch == branch and ws_task != "unknown":
            branch_brief_tasks[branch] = ws_task


class JsonlIncrementalReader:
    """JSONL ファイルを前回オフセットから改行終端済みの完全行のみ順次読み込む"""

    def __init__(self, path: str, start_offset: int):
        self.path = path
        self.offset = start_offset

    def __iter__(self):
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            while True:
                line_start = f.tell()
                raw_line = f.readline()
                if not raw_line:
                    break
                # 不完全な行は次回に回す
                if not raw_line.endswith(b"\n"):
                    f.seek(line_start)
                    break
                self.offset = f.tell()
                try:
                    line = raw_line.decode("utf-8", errors="replace")
                    yield json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
