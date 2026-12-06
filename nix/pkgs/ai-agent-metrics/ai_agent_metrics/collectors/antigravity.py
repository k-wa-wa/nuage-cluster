"""Antigravity (agy) セッションログの差分収集"""

import glob
import os
import re

from ..context import (
    AUTOPILOT_PHASES,
    detect_phase,
    get_antigravity_conversation_meta,
    get_candidate_repos,
    get_phase_from_run_log,
    normalize_identifier,
    normalize_model_name,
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


def collect_antigravity(collector) -> None:
    """Antigravity のセッションログを差分パース"""
    home = os.path.expanduser("~")
    files = glob.glob(
        os.path.join(home, ".gemini", "antigravity-cli", "brain", "*", ".system_generated", "logs", "transcript.jsonl")
    )
    offsets = collector.state.setdefault("agy_offsets", {})

    for path in files:
        try:
            file_size = os.path.getsize(path)
            prev_offset, prev_meta, session_counted = parse_prev_offset(offsets, path, file_size)

            if file_size == 0 or (file_size == prev_offset and session_counted):
                continue

            saw_usage = False

            m_cid = re.search(r"/brain/([^/]+)/\.system_generated", path)
            cid = m_cid.group(1) if m_cid else ""
            cid_map = collector.state.get("cid_to_meta") or collector.state.get("cid_to_repo", {})
            portal_cids = collector.state.get("portal_cids", {})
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
                resolved_branch_from_meta = branch == "unknown" and meta_branch != "unknown"
                if repo == "unknown" or (ws_path and resolved_branch_from_meta and meta_repo != "unknown"):
                    repo = meta_repo
                if branch == "unknown":
                    branch = meta_branch
                if (not ws_path or resolved_branch_from_meta) and meta_ws:
                    ws_path = meta_ws

            if ws_path:
                ws_branch, _ = get_workspace_info(ws_path, checked_ws_paths)
                if repo == "unknown":
                    extracted_repo = normalize_repo_name(ws_path)
                    if extracted_repo != "unknown":
                        repo = extracted_repo
                if branch == "unknown" and ws_branch != "unknown":
                    branch = ws_branch
                sync_branch_brief_task(ws_path, branch, checked_ws_paths, branch_brief_tasks)

            context = prev_meta.get("context", "portal")
            if cid and cid in portal_cids:
                context = "portal"
            phase = (
                "portal"
                if (cid and cid in portal_cids)
                else (prev_meta.get("phase") or ("portal" if context == "portal" else "unknown"))
            )
            current_model = prev_meta.get("model", "unknown")

            temp_counters: dict[str, int] = {}
            temp_costs: dict[str, float] = {}
            temp_unpriced_models: set[str] = set()
            temp_sessions: dict[str, int] = {}

            reader = JsonlIncrementalReader(path, prev_offset)
            for record in reader:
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
                    m_ws = re.search(
                        r"((?:/[^/\s\'\"]+)*?/(?:orca/)?workspaces/([^/\s\'\"]+)(?:/([^/\s\'\"]+))?)",
                        content,
                    )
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
                            extracted_br, extracted_task = get_workspace_info(full_match_path, checked_ws_paths)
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
                    cost_inc = collector.calculate_cost_usd(
                        model=current_model,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cache_read=cache_read,
                        unpriced_models=temp_unpriced_models,
                        usage_date=usage_date,
                    )
                    cost_key = f'agent="agy",branch="{branch}",model="{current_model}",phase="{phase}",repo="{repo}",task="{effective_task}"'
                    temp_costs[cost_key] = round(temp_costs.get(cost_key, 0.0) + cost_inc, 10)

            new_offset = reader.offset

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

            collector._commit_collected_metrics(
                temp_counters, temp_costs, temp_sessions, temp_unpriced_models
            )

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
                collector.state.setdefault("cid_to_meta", {})[cid] = {
                    "repo": repo,
                    "branch": branch,
                    "worktree": ws_path,
                }

        except Exception as e:
            collector.error(f"Antigravity ログ処理失敗 ({path}): {e}")
