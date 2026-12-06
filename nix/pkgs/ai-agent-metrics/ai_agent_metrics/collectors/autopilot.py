"""autopilot 実行結果と稼働中ステータスの収集"""

import glob
import os

from ..context import (
    AUTOPILOT_START_LINE_RE,
    extract_autopilot_impl_and_level,
    extract_pr_number,
    extract_task_from_brief,
    get_git_branch_from_worktree,
    get_running_autopilot_pid,
    is_terminal_autopilot_status,
    normalize_autopilot_phase,
    normalize_identifier,
    normalize_repo_name,
)


def collect_autopilot_runs(collector) -> None:
    """/home/nixos/orca/workspaces/*/*/.autopilot/ の実行結果および稼働中ステータスを集計"""
    collector.active_autopilots = {}
    base_dir = "/home/nixos/orca/workspaces"
    if not os.path.exists(base_dir):
        return

    dirs = glob.glob(os.path.join(base_dir, "*", "*", ".autopilot"))
    recorded_runs = collector.state.setdefault("autopilot_runs", {})
    runs_counter = collector.state.setdefault("counters", {}).setdefault("autopilot_runs", {})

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
                    collector.active_autopilots[active_key] = 1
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
            collector.error(f"autopilot ログ処理失敗 ({d}): {e}")
