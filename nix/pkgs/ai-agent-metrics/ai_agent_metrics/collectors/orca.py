"""Orca のアクティブセッション・統計 (orca-stats.json) 収集"""

import json
import os

from ..context import (
    get_git_branch_from_worktree,
    normalize_identifier,
    normalize_repo_name,
)


def update_active_sessions(collector) -> None:
    """last-status.json から稼働中ペインの情報を更新蓄積"""
    home = os.path.expanduser("~")
    last_status_path = os.path.join(home, ".config", "orca", "agent-hooks", "last-status.json")
    if not os.path.exists(last_status_path):
        return

    orca_sessions = collector.state.setdefault("orca_sessions", {})
    portal_cids = collector.state.setdefault("portal_cids", {})
    cid_to_repo = collector.state.setdefault("cid_to_repo", {})
    cid_to_meta = collector.state.setdefault("cid_to_meta", {})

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
        collector.warn(f"last-status.json 読み取り警告: {e}")


def collect_orca_stats(collector) -> None:
    """~/.config/orca/orca-stats.json をパースしてセッション時間等を集計"""
    collector.update_active_sessions()

    home = os.path.expanduser("~")
    stats_path = os.path.join(home, ".config", "orca", "orca-stats.json")
    if not os.path.exists(stats_path):
        return

    last_ts = collector.state.get("last_orca_stats_timestamp", 0)
    duration_counters = collector.state.setdefault("counters", {}).setdefault("duration", {})
    orca_sessions = collector.state.setdefault("orca_sessions", {})

    try:
        with open(stats_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        events = data.get("events", [])
        max_ts = last_ts
        temp_duration: dict[str, float] = {}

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

        collector.state["last_orca_stats_timestamp"] = max_ts

    except Exception as e:
        collector.error(f"orca-stats.json 処理失敗: {e}")
