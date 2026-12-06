"""状態ファイル (version: 4) の永続化・マイグレーション・カウンタ反映"""

import json
import os
import re

from .context import resolve_task_label

CURRENT_STATE_VERSION = 4
MODEL_LABEL_RE = re.compile(r'(?:^|,)model="([^"]+)"')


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


def empty_state() -> dict:
    """初期状態の state 辞書を生成する"""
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


def backfill_cost_from_tokens(collector, state_data: dict) -> None:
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
        inc = collector.calculate_cost_usd(
            model=model,
            input_tokens=int(count) if token_type == "input" else 0,
            output_tokens=int(count) if token_type == "output" else 0,
            cache_read=int(count) if token_type == "cache_read" else 0,
            cache_creation=int(count) if token_type == "cache_creation" else 0,
        )
        cost_usd[cost_key] = round(cost_usd.get(cost_key, 0.0) + inc, 10)
    counters["tokens"] = normalized_tokens
    counters["cost_usd"] = cost_usd


def load_state(collector) -> dict:
    """状態ファイルの読み込みとスキーママイグレーション"""
    if os.path.exists(collector.state_file):
        try:
            with open(collector.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    if data.get("version", 1) < CURRENT_STATE_VERSION:
                        collector.log(f"状態ファイルをバージョン {CURRENT_STATE_VERSION} へマイグレーション")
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
                        backfill_cost_from_tokens(collector, data)
                    return data
                raise ValueError(f"状態ファイルの内容が辞書型ではない: {type(data)}")
        except Exception as e:
            raise RuntimeError(f"状態ファイル読み込み失敗 ({collector.state_file}): {e}") from e
    return empty_state()


def save_state(collector) -> None:
    """状態ファイルのアトミック書き込み"""
    if collector.dry_run:
        collector.log("ドライランのため状態ファイルを更新しない")
        return

    # 辞書キャッシュの肥大化防止（直近 1000 件に制限）
    for key in ("orca_sessions", "portal_cids", "cid_to_repo", "cid_to_meta", "autopilot_runs"):
        d = collector.state.get(key)
        if isinstance(d, dict) and len(d) > 1000:
            keys_to_remove = list(d.keys())[:-1000]
            for k in keys_to_remove:
                del d[k]

    os.makedirs(os.path.dirname(os.path.abspath(collector.state_file)), exist_ok=True)
    tmp_path = f"{collector.state_file}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(collector.state, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, collector.state_file)
    collector.log(f"状態ファイルを保存した: {collector.state_file}")


def commit_collected_metrics(
    collector,
    temp_counters: dict[str, int],
    temp_costs: dict[str, float],
    temp_sessions: dict[str, int],
    temp_unpriced_models: set[str],
) -> None:
    """一時集計したファイル単位のメトリクスを本番カウンタへ反映し、未定義モデル警告を出力する"""
    counters = collector.state.setdefault("counters", {}).setdefault("tokens", {})
    costs = collector.state.setdefault("counters", {}).setdefault("cost_usd", {})
    sessions = collector.state.setdefault("counters", {}).setdefault("sessions", {})

    for um in sorted(temp_unpriced_models):
        collector._warn_unpriced_model(um)
    for k, v in temp_counters.items():
        counters[k] = counters.get(k, 0) + v
    for k, v in temp_costs.items():
        costs[k] = round(costs.get(k, 0.0) + v, 10)
    for k, v in temp_sessions.items():
        sessions[k] = sessions.get(k, 0) + v
