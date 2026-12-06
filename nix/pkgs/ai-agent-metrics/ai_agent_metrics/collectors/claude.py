"""Claude Code セッションログの差分収集"""

import glob
import os

from ..context import (
    AUTOPILOT_PHASES,
    detect_phase,
    get_git_branch_from_worktree,
    get_phase_from_run_log,
    normalize_branch_name,
    normalize_identifier,
    normalize_repo_name,
    parse_iso_timestamp_to_local_date,
    resolve_task_label,
)
from . import (
    JsonlIncrementalReader,
    get_workspace_info,
    parse_prev_offset,
    sync_branch_brief_task,
)


def collect_claude(collector) -> None:
    """Claude Code のセッションログを差分パース"""
    home = os.path.expanduser("~")
    files = glob.glob(os.path.join(home, ".claude", "projects", "*", "*.jsonl"))
    offsets = collector.state.setdefault("claude_offsets", {})

    for path in files:
        try:
            file_size = os.path.getsize(path)
            prev_offset, prev_meta, session_counted = parse_prev_offset(offsets, path, file_size)

            if file_size == prev_offset:
                continue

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
            sync_branch_brief_task(ws_path, branch, checked_ws_paths, branch_brief_tasks)

            prev_entrypoint = prev_meta.get("entrypoint", "")
            is_cli = prev_entrypoint == "cli"
            is_sdk = prev_entrypoint == "sdk-cli"
            context = "portal" if is_cli else prev_meta.get("context", "portal")
            phase = "portal" if is_cli else (prev_meta.get("phase") or ("portal" if context == "portal" else "unknown"))
            phase_locked = (phase in AUTOPILOT_PHASES and context == "autopilot") or is_cli
            saved_model = prev_meta.get("model", "unknown")
            seen_ids = {mid: True for mid in prev_meta.get("seen_message_ids", [])}

            temp_counters: dict[str, int] = {}
            temp_costs: dict[str, float] = {}
            temp_unpriced_models: set[str] = set()
            temp_sessions: dict[str, int] = {}

            reader = JsonlIncrementalReader(path, prev_offset)
            for record in reader:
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
                    ws_branch, _ = get_workspace_info(ws_path, checked_ws_paths)
                    if branch == "unknown" and ws_branch != "unknown":
                        branch = ws_branch

                sync_branch_brief_task(ws_path, branch, checked_ws_paths, branch_brief_tasks)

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
                    cost_inc = collector.calculate_cost_usd(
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

            new_offset = reader.offset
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

            collector._commit_collected_metrics(
                temp_counters, temp_costs, temp_sessions, temp_unpriced_models
            )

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
            collector.error(f"Claude ログ処理失敗 ({path}): {e}")
