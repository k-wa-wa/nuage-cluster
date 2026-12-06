"""OpenCode V2 SQLite DB の使用量差分収集"""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from ..context import (
    get_git_branch_from_worktree,
    normalize_model_name,
    normalize_repo_name,
    parse_epoch_to_local_date,
)


def collect_opencode(collector, db_path: Path | None = None) -> None:
    """OpenCode V2 の確定したメッセージ使用量をセッション単位で差分収集する"""
    if db_path is None:
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        db_path = data_home / "opencode/opencode.db"
    if not db_path.exists():
        return
    offsets = collector.state.setdefault("opencode_offsets", {})
    next_offsets = {}
    token_counters: dict[str, int] = {}
    cost_counters: dict[str, float] = {}
    session_counters: dict[str, int] = {}
    unpriced_models: set[str] = set()
    try:
        with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            for session_id, directory, earliest in db.execute(
                """
                SELECT id, directory, CASE WHEN fork_session_id IS NOT NULL THEN time_created ELSE 0 END
                FROM session_v2
                """
            ):
                previous = offsets.get(session_id, {})
                after_seq = previous.get("seq", -1)
                repo = previous.get("repo") or normalize_repo_name(directory)
                branch = previous.get("branch") or get_git_branch_from_worktree(directory)
                counted = previous.get("counted", False)
                last_seq = after_seq
                pending = []

                # 生成途中の行は完了まで再確認する。fork 前からあるメッセージは stats と同じ条件で除く
                for seq, completed, model_id, raw_tokens, time_created in db.execute(
                    """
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
                    """,
                    {
                        "session": session_id,
                        "earliest": earliest,
                        "after": after_seq,
                        "pending": json.dumps(previous.get("pending", [])),
                    },
                ):
                    last_seq = max(last_seq, seq)
                    if not completed:
                        pending.append(seq)
                        continue
                    if raw_tokens is None:
                        continue
                    usage = json.loads(raw_tokens)
                    thinking = usage["reasoning"]
                    # 既存の総量パネルは thinking を内訳として除外する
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
                    cost_counters[labels] = cost_counters.get(labels, 0.0) + collector.calculate_cost_usd(
                        model=model,
                        input_tokens=counts["input"],
                        output_tokens=counts["output"],
                        cache_read=counts["cache_read"],
                        cache_creation=counts["cache_creation"],
                        unpriced_models=unpriced_models,
                        usage_date=usage_date,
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
        collector.error(f"OpenCode DB の収集に失敗 ({db_path}): {e}")
        return

    collector._commit_collected_metrics(token_counters, cost_counters, session_counters, unpriced_models)
    offsets.update(next_offsets)
