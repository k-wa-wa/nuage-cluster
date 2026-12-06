"""エージェント横断の結合テスト（task ラベル・並列 gate・タイムゾーン別日付単価・状態互換）"""

from contextlib import closing
import datetime
import glob
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ai_agent_metrics import CURRENT_STATE_VERSION, MetricsCollector, rates as rates_mod

CROSS_RATES = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_creation": 5.0},
    "gemini-3.8-flash": [
        {"from": None, "until": datetime.date(2026, 12, 31), "rates": {"input": 0.75, "output": 3.75, "cache_read": 0.075}},
        {"from": datetime.date(2027, 1, 1), "until": None, "rates": {"input": 1.50, "output": 7.50, "cache_read": 0.15}},
    ],
    "gemini-4-hydrogen": {"input": 1.50, "output": 7.50, "cache_read": 0.075},
    "orchestrator-argon": [
        {"from": None, "until": datetime.date(2026, 11, 30), "rates": {"input": 2.00, "output": 10.00, "cache_read": 0.10}},
        {"from": datetime.date(2026, 12, 1), "until": None, "rates": {"input": 4.00, "output": 20.00, "cache_read": 0.20}},
    ],
    "gpt-6-astra": {"input": 10.0, "output": 50.0, "cache_read": 1.0},
    "gpt-6-luna": {"input": 0.1, "output": 0.5, "cache_read": 0.01},
}


class TestCrossAgent(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_task_label_with_brief_portal_and_fallback(self):
        ws_with_brief = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-brief")
        auto_dir = os.path.join(ws_with_brief, ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write('# タスク別 "コスト" 集計と \\エスケープ\\ 対応\n\n詳細仕様...\n')
        git_dir = os.path.join(ws_with_brief, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/task-label\n")

        ws_no_brief = os.path.join(self.test_dir, "workspaces", "pechka", "ws-deleted")

        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-ws-brief")
        os.makedirs(project_dir, exist_ok=True)

        claude_impl_jsonl = os.path.join(project_dir, "claude-impl.jsonl")
        with open(claude_impl_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "queue-operation",
                "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_with_brief,
                "gitBranch": "bot-wa-wa/task-label",
                "message": {
                    "id": "msg-brief-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 100_000, "output_tokens": 20_000},
                },
            }) + "\n")

        claude_portal_jsonl = os.path.join(project_dir, "claude-portal.jsonl")
        with open(claude_portal_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "cwd": ws_with_brief,
                "gitBranch": "bot-wa-wa/task-label",
                "message": {
                    "id": "msg-portal-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 50_000, "output_tokens": 10_000},
                },
            }) + "\n")

        claude_fallback_jsonl = os.path.join(project_dir, "claude-fallback.jsonl")
        with open(claude_fallback_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "queue-operation",
                "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_no_brief,
                "gitBranch": "bot-wa-wa/deleted-ws-branch",
                "message": {
                    "id": "msg-fb-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 40_000, "output_tokens": 5_000},
                },
            }) + "\n")

        brain_dir = os.path.join(self.test_dir, "brain", "conv-brief-agy", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        agy_transcript = os.path.join(brain_dir, "transcript.jsonl")
        with open(agy_transcript, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 3.8 Flash (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-15T10:00:00Z",
                "input_tokens": 200_000,
                "output_tokens": 50_000,
                "content": f"ワークスペース {ws_with_brief} の変更をレビューした。",
            }) + "\n")

        def mock_glob(p):
            if "claude" in p:
                return [claude_impl_jsonl, claude_portal_jsonl, claude_fallback_jsonl]
            if "antigravity" in p:
                return [agy_transcript]
            return []

        with mock.patch.object(glob, "glob", side_effect=mock_glob):
            collector = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates=CROSS_RATES,
            )
            collector.collect_claude()
            collector.collect_antigravity()
            collector._save_state()

            escaped_task = 'タスク別 \\"コスト\\" 集計と \\\\エスケープ\\\\ 対応'
            tokens = collector.state["counters"]["tokens"]
            costs = collector.state["counters"]["cost_usd"]

            claude_impl_cost_key = f'agent="claude",branch="bot-wa-wa/task-label",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="{escaped_task}"'
            self.assertIn(claude_impl_cost_key, costs)
            self.assertAlmostEqual(costs[claude_impl_cost_key], 0.8, places=8)
            self.assertEqual(tokens[f'{claude_impl_cost_key},type="input"'], 100_000)

            claude_portal_cost_key = 'agent="claude",branch="bot-wa-wa/task-label",model="claude-opus-5-5",phase="portal",repo="nuage-cluster",task="portal"'
            self.assertIn(claude_portal_cost_key, costs)
            self.assertAlmostEqual(costs[claude_portal_cost_key], 0.4, places=8)
            self.assertEqual(tokens[f'{claude_portal_cost_key},type="input"'], 50_000)

            claude_fb_cost_key = 'agent="claude",branch="bot-wa-wa/deleted-ws-branch",model="claude-opus-5-5",phase="implement",repo="pechka",task="bot-wa-wa/deleted-ws-branch"'
            self.assertIn(claude_fb_cost_key, costs)
            self.assertEqual(tokens[f'{claude_fb_cost_key},type="input"'], 40_000)

            agy_rev_cost_key = f'agent="agy",branch="bot-wa-wa/task-label",model="gemini-3-8-flash-high",phase="review",repo="nuage-cluster",task="{escaped_task}"'
            self.assertIn(agy_rev_cost_key, costs)
            self.assertAlmostEqual(costs[agy_rev_cost_key], 0.3375, places=8)
            self.assertEqual(tokens[f'{agy_rev_cost_key},type="input"'], 200_000)

            payload = collector.generate_prometheus_payload()
            self.assertIn(f'nuage_ai_agent_tokens_total{{{claude_impl_cost_key},type="input"}} 100000', payload)
            self.assertIn(f"nuage_ai_agent_cost_usd_total{{{claude_impl_cost_key}}} 0.8", payload)
            self.assertIn(f"nuage_ai_agent_cost_usd_total{{{claude_portal_cost_key}}} 0.4", payload)
            self.assertIn(f"nuage_ai_agent_cost_usd_total{{{agy_rev_cost_key}}} 0.3375", payload)

            shutil.rmtree(ws_with_brief)
            with open(claude_impl_jsonl, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": ws_with_brief,
                    "gitBranch": "bot-wa-wa/task-label",
                    "message": {
                        "id": "msg-brief-2",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 50_000, "output_tokens": 10_000},
                    },
                }) + "\n")

            collector2 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=True,
                rates=CROSS_RATES,
            )
            collector2.collect_claude()

        self.assertEqual(
            collector2.state["counters"]["tokens"][f'{claude_impl_cost_key},type="input"'],
            150_000,
        )
        self.assertAlmostEqual(
            collector2.state["counters"]["cost_usd"][claude_impl_cost_key],
            1.2,
            places=8,
        )

    def test_reused_workspace_branch_mismatch_does_not_use_current_brief(self):
        ws_reused = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "feature-ai-agent-ledger")
        auto_dir = os.path.join(ws_reused, ".autopilot")
        git_dir = os.path.join(ws_reused, ".git")
        os.makedirs(auto_dir, exist_ok=True)
        os.makedirs(git_dir, exist_ok=True)

        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/feature/ai-agent-ledger\n")
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 旧タスク: メインフレーム勘定系の基盤構築\n")

        project_dir = os.path.join(
            self.test_dir,
            "projects",
            "-home-nixos-orca-workspaces-nuage-cluster-feature-ai-agent-ledger",
        )
        os.makedirs(project_dir, exist_ok=True)

        old_saved_jsonl = os.path.join(project_dir, "old-saved.jsonl")
        with open(old_saved_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "queue-operation",
                "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_reused,
                "gitBranch": "feature/ai-agent-ledger",
                "message": {
                    "id": "msg-old-saved-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 100_000, "output_tokens": 20_000},
                },
            }) + "\n")

        with mock.patch.object(glob, "glob", side_effect=lambda p: [old_saved_jsonl] if "claude" in p else []):
            collector1 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates=CROSS_RATES,
            )
            collector1.collect_claude()
            collector1._save_state()

        old_saved_cost_key = 'agent="claude",branch="feature/ai-agent-ledger",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="旧タスク: メインフレーム勘定系の基盤構築"'
        self.assertIn(old_saved_cost_key, collector1.state["counters"]["cost_usd"])
        self.assertAlmostEqual(collector1.state["counters"]["cost_usd"][old_saved_cost_key], 0.8, places=8)

        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/feature-ai-agent-task-metadata\n")
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 新タスク: 日本語タスク名 (task) ラベル連携\n")

        with open(old_saved_jsonl, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_reused,
                "gitBranch": "feature/ai-agent-ledger",
                "message": {
                    "id": "msg-old-saved-2",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 50_000, "output_tokens": 10_000},
                },
            }) + "\n")

        old_rescan_jsonl = os.path.join(project_dir, "old-rescan.jsonl")
        with open(old_rescan_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "queue-operation",
                "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_reused,
                "gitBranch": "feature/ai-agent-ledger",
                "message": {
                    "id": "msg-old-rescan-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 200_000, "output_tokens": 40_000},
                },
            }) + "\n")

        current_jsonl = os.path.join(project_dir, "current.jsonl")
        with open(current_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "queue-operation",
                "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_reused,
                "gitBranch": "bot-wa-wa/feature-ai-agent-task-metadata",
                "message": {
                    "id": "msg-current-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 100_000, "output_tokens": 20_000},
                },
            }) + "\n")

        brain_dir = os.path.join(self.test_dir, "brain", "conv-old-agy", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        old_agy_transcript = os.path.join(brain_dir, "transcript.jsonl")
        with open(old_agy_transcript, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 3.8 Flash (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-15T10:00:00Z",
                "input_tokens": 100_000,
                "output_tokens": 25_000,
                "content": f"ワークスペース {ws_reused} を確認した。",
            }) + "\n")

        collector2 = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=CROSS_RATES,
        )
        collector2.state["cid_to_meta"]["conv-old-agy"] = {
            "repo": "nuage-cluster",
            "branch": "feature/ai-agent-ledger",
            "worktree": ws_reused,
        }

        def mock_glob2(p):
            if "claude" in p:
                return [old_saved_jsonl, old_rescan_jsonl, current_jsonl]
            if "antigravity" in p:
                return [old_agy_transcript]
            return []

        with mock.patch.object(glob, "glob", side_effect=mock_glob2):
            collector2.collect_claude()
            collector2.collect_antigravity()

        costs2 = collector2.state["counters"]["cost_usd"]
        tokens2 = collector2.state["counters"]["tokens"]

        self.assertAlmostEqual(costs2[old_saved_cost_key], 1.2, places=8)
        self.assertEqual(tokens2[f'{old_saved_cost_key},type="input"'], 150_000)

        old_rescan_cost_key = 'agent="claude",branch="feature/ai-agent-ledger",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="feature/ai-agent-ledger"'
        self.assertIn(old_rescan_cost_key, costs2)
        self.assertAlmostEqual(costs2[old_rescan_cost_key], 1.6, places=8)
        self.assertEqual(tokens2[f'{old_rescan_cost_key},type="input"'], 200_000)

        wrong_cost_key = 'agent="claude",branch="feature/ai-agent-ledger",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="新タスク: 日本語タスク名 (task) ラベル連携"'
        self.assertNotIn(wrong_cost_key, costs2)

        current_cost_key = 'agent="claude",branch="bot-wa-wa/feature-ai-agent-task-metadata",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="新タスク: 日本語タスク名 (task) ラベル連携"'
        self.assertIn(current_cost_key, costs2)
        self.assertAlmostEqual(costs2[current_cost_key], 0.8, places=8)

        old_agy_cost_key = 'agent="agy",branch="feature/ai-agent-ledger",model="gemini-3-8-flash-high",phase="review",repo="nuage-cluster",task="feature/ai-agent-ledger"'
        self.assertIn(old_agy_cost_key, costs2)
        self.assertAlmostEqual(costs2[old_agy_cost_key], 0.16875, places=8)

    def test_gate_phase_parallel_and_delayed_collection_across_agents(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-gate-parallel")
        auto_dir = os.path.join(ws_dir, ".autopilot")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(auto_dir, exist_ok=True)
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/gate-parallel\n")
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 並列ゲート計測テスト\n")
        with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write(
                "[10:00:00] start impl=agy level=high reviewers=claude\n"
                "[10:05:00] == gating (round 1)\n"
                "[10:10:00] == fixing (round 1)\n"
                "[10:15:00] == summarizing\n"
            )

        gate_prompt = (
            "あなたはリポジトリのゲート検証担当である。ファイルは一切変更しない。\n"
            "ゲートの手順書に従ってコマンドを実際に実行して確かめる。"
        )

        claude_dir = os.path.join(
            self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-ws-gate-parallel"
        )
        os.makedirs(claude_dir, exist_ok=True)
        claude_gate_1 = os.path.join(claude_dir, "gate-1.jsonl")
        with open(claude_gate_1, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "queue-operation", "content": gate_prompt}) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_dir,
                "gitBranch": "bot-wa-wa/gate-parallel",
                "message": {
                    "id": "msg-cl-gate-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 100_000, "output_tokens": 20_000},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "sdk-cli",
                "message": {"content": [{"type": "tool_result", "content": "あなたはコードレビュアーである。"}]},
            }) + "\n")

        claude_gate_2 = os.path.join(claude_dir, "gate-2.jsonl")
        with open(claude_gate_2, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "sdk-cli",
                "message": {"content": gate_prompt},
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_dir,
                "gitBranch": "bot-wa-wa/gate-parallel",
                "message": {
                    "id": "msg-cl-gate-2",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 50_000, "output_tokens": 10_000},
                },
            }) + "\n")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "19")
        os.makedirs(codex_dir, exist_ok=True)
        codex_gate_files = []
        for idx in range(2):
            p = os.path.join(codex_dir, f"rollout-gate-{idx}.jsonl")
            with open(p, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "session_meta",
                    "payload": {
                        "cwd": ws_dir,
                        "source": "exec",
                        "originator": "codex_exec",
                        "git": {"branch": "bot-wa-wa/gate-parallel"},
                    },
                }) + "\n")
                f.write(json.dumps({
                    "type": "event_msg",
                    "payload": {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-6-astra"}},
                }) + "\n")
                f.write(json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "# AGENTS.md instructions\nゲート結果について"}],
                    },
                }) + "\n")
                f.write(json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": gate_prompt}],
                    },
                }) + "\n")
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": f"resp-cx-gate-{idx}",
                        "usage": {"input_tokens": 100_000, "cached_input_tokens": 0, "output_tokens": 10_000},
                    },
                }) + "\n")
            codex_gate_files.append(p)

        agy_gate_files = []
        for idx in range(2):
            b_dir = os.path.join(self.test_dir, "brain", f"conv-agy-gate-{idx}", ".system_generated", "logs")
            os.makedirs(b_dir, exist_ok=True)
            tp = os.path.join(b_dir, "transcript.jsonl")
            with open(tp, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": (
                        f"<USER_REQUEST>{gate_prompt}</USER_REQUEST>"
                        "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 4 Hydrogen (High).</USER_SETTINGS_CHANGE>"
                    ),
                }) + "\n")
                f.write(json.dumps({
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 200_000,
                    "output_tokens": 40_000,
                    "content": f"ワークスペース {ws_dir} でゲート検証を実行した。",
                }) + "\n")
                f.write(json.dumps({
                    "step_index": 2,
                    "source": "USER_EXPLICIT",
                    "type": "GENERIC",
                    "content": "あなたはコードレビュアーである。人間向けの要約を .autopilot/result.md に書く。",
                }) + "\n")
            agy_gate_files.append(tp)

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=CROSS_RATES,
        )
        for idx in range(2):
            collector.state["cid_to_meta"][f"conv-agy-gate-{idx}"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/gate-parallel",
                "worktree": ws_dir,
            }

        def mock_glob(p):
            if "claude" in p:
                return [claude_gate_1, claude_gate_2]
            if "codex" in p:
                return codex_gate_files
            if "antigravity" in p:
                return agy_gate_files
            return []

        with mock.patch.object(glob, "glob", side_effect=mock_glob):
            collector.collect_claude()
            collector.collect_codex()
            collector.collect_antigravity()

        tokens = collector.state["counters"]["tokens"]
        costs = collector.state["counters"]["cost_usd"]
        sessions = collector.state["counters"]["sessions"]

        cl_base = 'agent="claude",branch="bot-wa-wa/gate-parallel",model="claude-opus-5-5",phase="gate",repo="nuage-cluster",task="並列ゲート計測テスト"'
        self.assertEqual(tokens[f'{cl_base},type="input"'], 150_000)
        self.assertEqual(tokens[f'{cl_base},type="output"'], 30_000)
        self.assertAlmostEqual(costs[cl_base], 1.20, places=8)
        self.assertEqual(
            sessions['agent="claude",branch="bot-wa-wa/gate-parallel",phase="gate",repo="nuage-cluster"'],
            2,
        )

        cx_base = 'agent="codex",branch="bot-wa-wa/gate-parallel",model="gpt-6-astra",phase="gate",repo="nuage-cluster",task="並列ゲート計測テスト"'
        self.assertEqual(tokens[f'{cx_base},type="input"'], 200_000)
        self.assertEqual(tokens[f'{cx_base},type="output"'], 20_000)
        self.assertAlmostEqual(costs[cx_base], 3.00, places=8)
        self.assertEqual(
            sessions['agent="codex",branch="bot-wa-wa/gate-parallel",phase="gate",repo="nuage-cluster"'],
            2,
        )

        agy_base = 'agent="agy",branch="bot-wa-wa/gate-parallel",model="gemini-4-hydrogen-high",phase="gate",repo="nuage-cluster",task="並列ゲート計測テスト"'
        self.assertEqual(tokens[f'{agy_base},type="input"'], 400_000)
        self.assertEqual(tokens[f'{agy_base},type="output"'], 80_000)
        self.assertAlmostEqual(costs[agy_base], 1.20, places=8)
        self.assertEqual(
            sessions['agent="agy",branch="bot-wa-wa/gate-parallel",phase="gate",repo="nuage-cluster"'],
            2,
        )

        payload = collector.generate_prometheus_payload()
        self.assertIn(f'nuage_ai_agent_tokens_total{{{cl_base},type="input"}} 150000', payload)
        self.assertIn(f'nuage_ai_agent_cost_usd_total{{{cx_base}}} 3.0', payload)
        self.assertIn('nuage_ai_agent_sessions_total{agent="agy",branch="bot-wa-wa/gate-parallel",phase="gate",repo="nuage-cluster"} 2', payload)
        self.assertNotIn('phase="summarize"', payload)
        self.assertNotIn('phase="fix"', payload)
        self.assertNotIn('phase="review"', payload)

    def test_gate_portal_isolation_and_run_log_fallback(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-gate-portal")
        auto_dir = os.path.join(ws_dir, ".autopilot")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(auto_dir, exist_ok=True)
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/gate-portal\n")
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# ポータル隔離テスト\n")
        with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start impl=agy level=high\n[10:01:00] == gating (round 1: codex)\n")

        gate_text = "あなたはリポジトリのゲート検証担当である。ゲートの手順書に従って実際に実行して確かめる。"

        claude_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-ws-gate-portal")
        os.makedirs(claude_dir, exist_ok=True)
        claude_portal = os.path.join(claude_dir, "cli-portal.jsonl")
        with open(claude_portal, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "attachment", "entrypoint": "cli"}) + "\n")
            f.write(json.dumps({"type": "user", "entrypoint": "cli", "message": {"content": gate_text}}) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "cwd": ws_dir,
                "gitBranch": "bot-wa-wa/gate-portal",
                "message": {"id": "msg-p-cl", "model": "claude-opus-5-5", "usage": {"input_tokens": 1000, "output_tokens": 100}},
            }) + "\n")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "19")
        os.makedirs(codex_dir, exist_ok=True)
        codex_portal_cases = [
            ("cli-only", {"source": "cli", "originator": "other"}),
            ("vscode-only", {"source": "vscode", "originator": "other"}),
            ("codex-tui-only", {"source": "other", "originator": "codex-tui"}),
            ("orca-desktop-only", {"source": "other", "originator": "orca_desktop"}),
        ]
        codex_portals = []
        for idx, (label, meta_fields) in enumerate(codex_portal_cases):
            p = os.path.join(codex_dir, f"rollout-portal-{label}.jsonl")
            with open(p, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "session_meta",
                    "payload": {"cwd": ws_dir, "git": {"branch": "bot-wa-wa/gate-portal"}, **meta_fields},
                }) + "\n")
                f.write(json.dumps({
                    "type": "event_msg",
                    "payload": {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-6-luna"}},
                }) + "\n")
                f.write(json.dumps({
                    "type": "response_item",
                    "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": gate_text}]},
                }) + "\n")
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {"response_id": f"resp-p-cx-{idx}", "usage": {"input_tokens": 500, "cached_input_tokens": 0, "output_tokens": 50}},
                }) + "\n")
            codex_portals.append(p)

        codex_fb = os.path.join(codex_dir, "rollout-exec-fb.jsonl")
        with open(codex_fb, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {"cwd": ws_dir, "source": "exec", "originator": "codex_exec", "git": {"branch": "bot-wa-wa/gate-portal"}},
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-6-luna"}},
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {"response_id": "resp-fb-cx", "usage": {"input_tokens": 3000, "cached_input_tokens": 0, "output_tokens": 300}},
            }) + "\n")

        agy_portal_a_dir = os.path.join(self.test_dir, "brain", "conv-portal-gate-a", ".system_generated", "logs")
        os.makedirs(agy_portal_a_dir, exist_ok=True)
        agy_portal_a = os.path.join(agy_portal_a_dir, "transcript.jsonl")
        with open(agy_portal_a, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": f"<USER_REQUEST>{gate_text}</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 4000,
                "output_tokens": 400,
                "content": "確認した。",
            }) + "\n")

        agy_portal_b_dir = os.path.join(self.test_dir, "brain", "conv-portal-gate-b", ".system_generated", "logs")
        os.makedirs(agy_portal_b_dir, exist_ok=True)
        agy_portal_b = os.path.join(agy_portal_b_dir, "transcript.jsonl")
        with open(agy_portal_b, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>この PR のゲート結果を教えて。brief の要点も確認したい。</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": gate_text,
            }) + "\n")
            f.write(json.dumps({
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 5000,
                "output_tokens": 500,
                "content": "承知した。",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=CROSS_RATES,
        )
        collector.state["portal_cids"]["conv-portal-gate-a"] = True
        for cid in ("conv-portal-gate-a", "conv-portal-gate-b"):
            collector.state["cid_to_meta"][cid] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/gate-portal",
                "worktree": ws_dir,
            }

        def mock_glob(p):
            if "claude" in p:
                return [claude_portal]
            if "codex" in p:
                return codex_portals + [codex_fb]
            if "antigravity" in p:
                return [agy_portal_a, agy_portal_b]
            return []

        with mock.patch.object(glob, "glob", side_effect=mock_glob):
            collector.collect_claude()
            collector.collect_codex()
            collector.collect_antigravity()

        tokens = collector.state["counters"]["tokens"]
        self.assertEqual(
            tokens['agent="claude",branch="bot-wa-wa/gate-portal",model="claude-opus-5-5",phase="portal",repo="nuage-cluster",task="portal",type="input"'],
            1000,
        )
        self.assertEqual(
            tokens['agent="codex",branch="bot-wa-wa/gate-portal",model="gpt-6-luna",phase="portal",repo="nuage-cluster",task="portal",type="input"'],
            2000,
        )
        self.assertEqual(
            collector.state["counters"]["sessions"]['agent="codex",branch="bot-wa-wa/gate-portal",phase="portal",repo="nuage-cluster"'],
            4,
        )
        self.assertEqual(
            tokens['agent="codex",branch="bot-wa-wa/gate-portal",model="gpt-6-luna",phase="gate",repo="nuage-cluster",task="ポータル隔離テスト",type="input"'],
            3000,
        )
        self.assertEqual(
            tokens['agent="agy",branch="bot-wa-wa/gate-portal",model="unknown",phase="portal",repo="nuage-cluster",task="portal",type="input"'],
            9000,
        )
        self.assertEqual(
            collector.state["counters"]["sessions"]['agent="agy",branch="bot-wa-wa/gate-portal",phase="portal",repo="nuage-cluster"'],
            2,
        )

    def test_claude_and_agy_session_counted_deferred_until_prompt_classification(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-defer")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/defer-no-meta\n")
        gate_prompt = "あなたはリポジトリのゲート検証担当である。ゲートの手順書に従って実際に実行して確かめる。"

        claude_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-ws-defer")
        os.makedirs(claude_dir, exist_ok=True)
        claude_gate = os.path.join(claude_dir, "sess-gate.jsonl")
        claude_cli_with_q = os.path.join(claude_dir, "sess-cli-q.jsonl")
        claude_cli = os.path.join(claude_dir, "sess-cli.jsonl")

        agy_dir = os.path.join(self.test_dir, "brain", "conv-agy-defer", ".system_generated", "logs")
        os.makedirs(agy_dir, exist_ok=True)
        agy_gate = os.path.join(agy_dir, "transcript.jsonl")

        agy_no_meta_dir = os.path.join(self.test_dir, "brain", "conv-agy-no-meta", ".system_generated", "logs")
        os.makedirs(agy_no_meta_dir, exist_ok=True)
        agy_no_meta = os.path.join(agy_no_meta_dir, "transcript.jsonl")

        with open(claude_gate, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "session-owner", "sessionId": "s-gate"}) + "\n")
            f.write(json.dumps({"parentUuid": None, "attachment": {"type": "hook_success"}}) + "\n")
        with open(claude_cli_with_q, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "session-owner", "sessionId": "s-cli-q"}) + "\n")
            f.write(json.dumps({"type": "queue-operation", "operation": "enqueue", "content": gate_prompt}) + "\n")
        with open(claude_cli, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "session-owner", "sessionId": "s-cli"}) + "\n")
        with open(agy_gate, "w", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 0, "source": "SYSTEM", "type": "GENERIC", "content": "init"}) + "\n")
        with open(agy_no_meta, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": f"<USER_REQUEST>{gate_prompt}</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 4 Hydrogen (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")

        def mock_glob(p):
            if "claude" in p:
                return [claude_gate, claude_cli_with_q, claude_cli]
            if "antigravity" in p:
                return [agy_gate, agy_no_meta]
            return []

        with mock.patch.object(glob, "glob", side_effect=mock_glob):
            c1 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates=CROSS_RATES
            )
            c1.state["cid_to_meta"]["conv-agy-defer"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/defer-test",
                "worktree": ws_dir,
            }
            c1.collect_claude()
            c1.collect_antigravity()
            c1._save_state()

            self.assertEqual(c1.state["counters"]["sessions"], {})
            self.assertEqual(c1.state["counters"]["tokens"], {})
            self.assertEqual(c1.state["counters"]["cost_usd"], {})

            with open(claude_gate, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "queue-operation", "operation": "enqueue", "content": gate_prompt}) + "\n")

            c2_q = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates=CROSS_RATES
            )
            c2_q.collect_claude()
            c2_q.collect_antigravity()
            c2_q._save_state()

            self.assertEqual(c2_q.state["counters"]["sessions"], {})
            self.assertEqual(c2_q.state["counters"]["tokens"], {})

            with open(claude_gate, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "attachment",
                    "entrypoint": "sdk-cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/defer-test",
                }) + "\n")
                f.write(json.dumps({
                    "type": "user",
                    "entrypoint": "sdk-cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/defer-test",
                    "message": {"role": "user", "content": gate_prompt},
                }) + "\n")
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/defer-test",
                    "message": {"id": "msg-defer-gate", "model": "claude-opus-5-5", "usage": {"input_tokens": 1000, "output_tokens": 200}},
                }) + "\n")

            with open(claude_cli_with_q, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "user",
                    "entrypoint": "cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/defer-cli-q",
                    "message": {"role": "user", "content": gate_prompt},
                }) + "\n")
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/defer-cli-q",
                    "message": {"id": "msg-defer-cli-q", "model": "claude-opus-5-5", "usage": {"input_tokens": 200, "output_tokens": 40}},
                }) + "\n")

            with open(claude_cli, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "user",
                    "entrypoint": "cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/defer-portal",
                    "message": {"role": "user", "content": "状態を確認して"},
                }) + "\n")
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/defer-portal",
                    "message": {"id": "msg-defer-cli", "model": "claude-opus-5-5", "usage": {"input_tokens": 300, "output_tokens": 50}},
                }) + "\n")

            with open(agy_gate, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": f"<USER_REQUEST>{gate_prompt}</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 4 Hydrogen (High).</USER_SETTINGS_CHANGE>",
                }) + "\n")
                f.write(json.dumps({
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 4000,
                    "output_tokens": 500,
                    "content": "検証完了",
                }) + "\n")

            with open(agy_no_meta, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 2500,
                    "output_tokens": 250,
                    "content": f"ワークスペース {ws_dir} で検証完了",
                }) + "\n")

            c3 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates=CROSS_RATES
            )
            c3.collect_claude()
            c3.collect_antigravity()
            c3._save_state()

            expected_sessions = {
                'agent="claude",branch="bot-wa-wa/defer-test",phase="gate",repo="nuage-cluster"': 1,
                'agent="claude",branch="bot-wa-wa/defer-cli-q",phase="portal",repo="nuage-cluster"': 1,
                'agent="claude",branch="bot-wa-wa/defer-portal",phase="portal",repo="nuage-cluster"': 1,
                'agent="agy",branch="bot-wa-wa/defer-test",phase="gate",repo="nuage-cluster"': 1,
                'agent="agy",branch="bot-wa-wa/defer-no-meta",phase="gate",repo="nuage-cluster"': 1,
            }
            self.assertEqual(c3.state["counters"]["sessions"], expected_sessions)

            batch_state = os.path.join(self.test_dir, "batch-defer.json")
            c_batch = MetricsCollector(
                state_file=batch_state, vm_url="http://localhost:8427", dry_run=True, rates=CROSS_RATES
            )
            c_batch.state["cid_to_meta"]["conv-agy-defer"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/defer-test",
                "worktree": ws_dir,
            }
            c_batch.collect_claude()
            c_batch.collect_antigravity()

            self.assertEqual(c3.state["counters"]["sessions"], c_batch.state["counters"]["sessions"])
            self.assertEqual(c3.state["counters"]["tokens"], c_batch.state["counters"]["tokens"])
            self.assertEqual(c3.state["counters"]["cost_usd"], c_batch.state["counters"]["cost_usd"])

    def test_gate_incremental_dedup_partial_and_v4_state_compat(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-gate-inc")
        os.makedirs(ws_dir, exist_ok=True)
        gate_prompt = "あなたはリポジトリのゲート検証担当である。ゲートの手順書に従って実際に実行して確かめる。"

        claude_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-ws-gate-inc")
        os.makedirs(claude_dir, exist_ok=True)
        prev_claude_path = os.path.join(claude_dir, "prev-review.jsonl")
        claude_path = os.path.join(claude_dir, "gate-inc.jsonl")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "19")
        os.makedirs(codex_dir, exist_ok=True)
        prev_codex_path = os.path.join(codex_dir, "rollout-prev-fix.jsonl")
        codex_path = os.path.join(codex_dir, "rollout-gate-inc.jsonl")

        prev_agy_dir = os.path.join(self.test_dir, "brain", "conv-prev-review", ".system_generated", "logs")
        os.makedirs(prev_agy_dir, exist_ok=True)
        prev_agy_path = os.path.join(prev_agy_dir, "transcript.jsonl")

        agy_dir = os.path.join(self.test_dir, "brain", "conv-agy-gate-inc", ".system_generated", "logs")
        os.makedirs(agy_dir, exist_ok=True)
        agy_path = os.path.join(agy_dir, "transcript.jsonl")

        with open(prev_claude_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "queue-operation", "content": "あなたはコードレビュアーである。"}) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": ws_dir,
                "gitBranch": "bot-wa-wa/prev",
                "message": {"id": "cl-prev-1", "model": "claude-opus-5-5", "usage": {"input_tokens": 12_345, "output_tokens": 500}},
            }) + "\n")
        with open(prev_codex_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {"cwd": ws_dir, "source": "exec", "originator": "codex_exec", "git": {"branch": "bot-wa-wa/prev"}},
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-6-astra"}},
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "直すべきものを直す。"}]},
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {"response_id": "cx-prev-1", "usage": {"input_tokens": 8000, "cached_input_tokens": 0, "output_tokens": 400}},
            }) + "\n")
        with open(prev_agy_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 4 Hydrogen (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 9000,
                "output_tokens": 300,
                "content": "確認済み",
            }) + "\n")

        initial_tokens = {
            'agent="claude",branch="bot-wa-wa/prev",model="claude-opus-5-5",phase="review",repo="nuage-cluster",task="bot-wa-wa/prev",type="input"': 12_345,
            'agent="claude",branch="bot-wa-wa/prev",model="claude-opus-5-5",phase="review",repo="nuage-cluster",task="bot-wa-wa/prev",type="output"': 500,
            'agent="codex",branch="bot-wa-wa/prev",model="gpt-6-astra",phase="fix",repo="nuage-cluster",task="bot-wa-wa/prev",type="input"': 8000,
            'agent="codex",branch="bot-wa-wa/prev",model="gpt-6-astra",phase="fix",repo="nuage-cluster",task="bot-wa-wa/prev",type="output"': 400,
            'agent="agy",branch="bot-wa-wa/prev",model="gemini-4-hydrogen-high",phase="review",repo="nuage-cluster",task="bot-wa-wa/prev",type="input"': 9000,
            'agent="agy",branch="bot-wa-wa/prev",model="gemini-4-hydrogen-high",phase="review",repo="nuage-cluster",task="bot-wa-wa/prev",type="output"': 300,
        }
        initial_costs = {
            'agent="claude",branch="bot-wa-wa/prev",model="claude-opus-5-5",phase="review",repo="nuage-cluster",task="bot-wa-wa/prev"': 0.222675,
            'agent="codex",branch="bot-wa-wa/prev",model="gpt-6-astra",phase="fix",repo="nuage-cluster",task="bot-wa-wa/prev"': 0.1,
            'agent="agy",branch="bot-wa-wa/prev",model="gemini-4-hydrogen-high",phase="review",repo="nuage-cluster",task="bot-wa-wa/prev"': 0.01575,
        }
        initial_sessions = {
            'agent="claude",branch="bot-wa-wa/prev",phase="review",repo="nuage-cluster"': 1,
            'agent="codex",branch="bot-wa-wa/prev",phase="fix",repo="nuage-cluster"': 1,
            'agent="agy",branch="bot-wa-wa/prev",phase="review",repo="nuage-cluster"': 1,
        }
        initial_v4_state = {
            "version": 4,
            "claude_offsets": {
                prev_claude_path: {
                    "offset": os.path.getsize(prev_claude_path),
                    "repo": "nuage-cluster",
                    "branch": "bot-wa-wa/prev",
                    "ws_path": ws_dir,
                    "phase": "review",
                    "task": "bot-wa-wa/prev",
                    "brief_task": "unknown",
                    "context": "autopilot",
                    "entrypoint": "sdk-cli",
                    "model": "claude-opus-5-5",
                    "seen_message_ids": ["cl-prev-1"],
                }
            },
            "agy_offsets": {
                prev_agy_path: {
                    "offset": os.path.getsize(prev_agy_path),
                    "repo": "nuage-cluster",
                    "branch": "bot-wa-wa/prev",
                    "ws_path": ws_dir,
                    "phase": "review",
                    "task": "bot-wa-wa/prev",
                    "brief_task": "unknown",
                    "context": "autopilot",
                    "model": "gemini-4-hydrogen-high",
                }
            },
            "codex_offsets": {
                prev_codex_path: {
                    "offset": os.path.getsize(prev_codex_path),
                    "repo": "nuage-cluster",
                    "branch": "bot-wa-wa/prev",
                    "ws_path": ws_dir,
                    "phase": "fix",
                    "task": "bot-wa-wa/prev",
                    "brief_task": "unknown",
                    "context": "autopilot",
                    "source": "exec",
                    "originator": "codex_exec",
                    "model": "gpt-6-astra",
                    "session_counted": True,
                    "seen_response_ids": ["cx-prev-1"],
                }
            },
            "last_orca_stats_timestamp": 0,
            "orca_sessions": {},
            "portal_cids": {},
            "cid_to_repo": {},
            "cid_to_meta": {
                "conv-prev-review": {"repo": "nuage-cluster", "branch": "bot-wa-wa/prev", "worktree": ws_dir},
                "conv-agy-gate-inc": {"repo": "nuage-cluster", "branch": "bot-wa-wa/gate-inc", "worktree": ws_dir},
            },
            "autopilot_runs": {},
            "counters": {
                "tokens": dict(initial_tokens),
                "cost_usd": dict(initial_costs),
                "sessions": dict(initial_sessions),
                "duration": {},
                "autopilot_runs": {},
            },
        }
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(initial_v4_state, f)

        with open(claude_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "session-owner", "sessionId": "gate-inc-sess"}) + "\n")
        with open(codex_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {"cwd": ws_dir, "source": "exec", "originator": "codex_exec", "git": {"branch": "bot-wa-wa/gate-inc"}},
            }) + "\n")
        with open(agy_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 0, "source": "SYSTEM", "type": "GENERIC", "content": "init"}) + "\n")

        include_prev_in_glob = True

        def mock_glob(p):
            if "claude" in p:
                return ([prev_claude_path] if include_prev_in_glob else []) + [claude_path]
            if "codex" in p:
                return ([prev_codex_path] if include_prev_in_glob else []) + [codex_path]
            if "antigravity" in p:
                return ([prev_agy_path] if include_prev_in_glob else []) + [agy_path]
            return []

        with mock.patch.object(glob, "glob", side_effect=mock_glob):
            c0 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates=CROSS_RATES
            )
            c0.collect_claude()
            c0.collect_codex()
            c0.collect_antigravity()
            c0._save_state()

            self.assertFalse(c0.has_errors)
            self.assertEqual(c0.state["counters"]["tokens"], initial_tokens)
            self.assertEqual(c0.state["counters"]["sessions"], initial_sessions)

            with open(prev_claude_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/prev",
                    "message": {"id": "cl-prev-1", "model": "claude-opus-5-5", "usage": {"input_tokens": 99999, "output_tokens": 99999}},
                }) + "\n")
            with open(prev_codex_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {"response_id": "cx-prev-1", "usage": {"input_tokens": 99999, "cached_input_tokens": 0, "output_tokens": 99999}},
                }) + "\n")

            with open(claude_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "queue-operation", "content": gate_prompt}) + "\n")
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/gate-inc",
                    "message": {"id": "cl-inc-1", "model": "claude-opus-5-5", "usage": {"input_tokens": 1000, "output_tokens": 100}},
                }) + "\n")
                f.write('{"type": "assistant", "entrypoint": "sdk-cli", "message": {"id": "cl-inc-2"')

            with open(codex_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "event_msg",
                    "payload": {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-6-astra"}},
                }) + "\n")
                f.write(json.dumps({
                    "type": "response_item",
                    "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": gate_prompt}]},
                }) + "\n")
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {"response_id": "cx-inc-1", "usage": {"input_tokens": 2000, "cached_input_tokens": 0, "output_tokens": 200}},
                }) + "\n")
                f.write('{"type": "token_usage_record", "payload": {"response_id": "cx-inc-2"')

            with open(agy_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": f"<USER_REQUEST>{gate_prompt}</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 4 Hydrogen (High).</USER_SETTINGS_CHANGE>",
                }) + "\n")
                f.write(json.dumps({
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 3000,
                    "output_tokens": 300,
                    "content": f"ワークスペース {ws_dir} で検証中。",
                }) + "\n")
                f.write('{"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE"')

            c1 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates=CROSS_RATES
            )
            c1.collect_claude()
            c1.collect_codex()
            c1.collect_antigravity()
            c1._save_state()

            with open(claude_path, "a", encoding="utf-8") as f:
                f.write(', "model": "claude-opus-5-5", "usage": {"input_tokens": 500, "output_tokens": 50}}}\n')
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": ws_dir,
                    "gitBranch": "bot-wa-wa/gate-inc",
                    "message": {"id": "cl-inc-1", "model": "claude-opus-5-5", "usage": {"input_tokens": 9999, "output_tokens": 9999}},
                }) + "\n")

            with open(codex_path, "a", encoding="utf-8") as f:
                f.write(', "usage": {"input_tokens": 600, "cached_input_tokens": 0, "output_tokens": 60}}}\n')
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {"response_id": "cx-inc-1", "usage": {"input_tokens": 9999, "cached_input_tokens": 0, "output_tokens": 9999}},
                }) + "\n")

            with open(agy_path, "a", encoding="utf-8") as f:
                f.write(', "input_tokens": 700, "output_tokens": 70, "content": "検証完了"}\n')

            c2 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates=CROSS_RATES
            )
            c2.collect_claude()
            c2.collect_codex()
            c2.collect_antigravity()
            c2._save_state()

            c3 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates=CROSS_RATES
            )
            c3.collect_claude()
            c3.collect_codex()
            c3.collect_antigravity()

            self.assertFalse(c1.has_errors)
            self.assertFalse(c2.has_errors)
            self.assertFalse(c3.has_errors)
            self.assertEqual(c3.state["version"], 4)

            delta_tokens = {}
            for k, v in c3.state["counters"]["tokens"].items():
                diff = v - initial_tokens.get(k, 0)
                if diff != 0 or k not in initial_tokens:
                    delta_tokens[k] = diff
            delta_costs = {}
            for k, v in c3.state["counters"]["cost_usd"].items():
                diff = round(v - initial_costs.get(k, 0.0), 10)
                if diff != 0.0 or k not in initial_costs:
                    delta_costs[k] = diff
            delta_sessions = {}
            for k, v in c3.state["counters"]["sessions"].items():
                diff = v - initial_sessions.get(k, 0)
                if diff != 0 or k not in initial_sessions:
                    delta_sessions[k] = diff

            for k, v in initial_tokens.items():
                self.assertEqual(c3.state["counters"]["tokens"][k], v)
            for k, v in initial_costs.items():
                self.assertAlmostEqual(c3.state["counters"]["cost_usd"][k], v, places=8)
            for k, v in initial_sessions.items():
                self.assertEqual(c3.state["counters"]["sessions"][k], v)

            expected_gate_tokens = {
                'agent="claude",branch="bot-wa-wa/gate-inc",model="claude-opus-5-5",phase="gate",repo="nuage-cluster",task="bot-wa-wa/gate-inc",type="input"': 1500,
                'agent="claude",branch="bot-wa-wa/gate-inc",model="claude-opus-5-5",phase="gate",repo="nuage-cluster",task="bot-wa-wa/gate-inc",type="output"': 150,
                'agent="codex",branch="bot-wa-wa/gate-inc",model="gpt-6-astra",phase="gate",repo="nuage-cluster",task="bot-wa-wa/gate-inc",type="input"': 2600,
                'agent="codex",branch="bot-wa-wa/gate-inc",model="gpt-6-astra",phase="gate",repo="nuage-cluster",task="bot-wa-wa/gate-inc",type="output"': 260,
                'agent="agy",branch="bot-wa-wa/gate-inc",model="gemini-4-hydrogen-high",phase="gate",repo="nuage-cluster",task="bot-wa-wa/gate-inc",type="input"': 3700,
                'agent="agy",branch="bot-wa-wa/gate-inc",model="gemini-4-hydrogen-high",phase="gate",repo="nuage-cluster",task="bot-wa-wa/gate-inc",type="output"': 370,
                'agent="agy",branch="bot-wa-wa/gate-inc",model="gemini-4-hydrogen-high",phase="gate",repo="nuage-cluster",task="bot-wa-wa/gate-inc",type="cache_read"': 0,
            }
            expected_gate_sessions = {
                'agent="claude",branch="bot-wa-wa/gate-inc",phase="gate",repo="nuage-cluster"': 1,
                'agent="codex",branch="bot-wa-wa/gate-inc",phase="gate",repo="nuage-cluster"': 1,
                'agent="agy",branch="bot-wa-wa/gate-inc",phase="gate",repo="nuage-cluster"': 1,
            }
            self.assertEqual(delta_tokens, expected_gate_tokens)
            self.assertEqual(delta_sessions, expected_gate_sessions)

            include_prev_in_glob = False
            batch_state = os.path.join(self.test_dir, "batch-gate-state.json")
            c_batch = MetricsCollector(
                state_file=batch_state, vm_url="http://localhost:8427", dry_run=True, rates=CROSS_RATES
            )
            c_batch.state["cid_to_meta"]["conv-agy-gate-inc"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/gate-inc",
                "worktree": ws_dir,
            }
            c_batch.collect_claude()
            c_batch.collect_codex()
            c_batch.collect_antigravity()

            self.assertEqual(delta_tokens, c_batch.state["counters"]["tokens"])
            self.assertEqual(delta_sessions, c_batch.state["counters"]["sessions"])
            self.assertEqual(set(delta_costs.keys()), set(c_batch.state["counters"]["cost_usd"].keys()))
            for k, v in c_batch.state["counters"]["cost_usd"].items():
                self.assertAlmostEqual(delta_costs[k], v, places=8)

    def test_date_range_cost_across_agents_timezones_and_gaps(self):
        custom_rates_path = os.path.join(self.test_dir, "gap-rates.yaml")
        with open(custom_rates_path, "w", encoding="utf-8") as f:
            f.write(
                "gap-model:\n"
                "  - from: 2026-11-01\n"
                "    until: 2026-11-10\n"
                "    input: 10.0\n"
                "    output: 20.0\n"
                "  - from: 2026-11-20\n"
                "    input: 30.0\n"
                "    output: 60.0\n"
            )

        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-tz")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/feat/tz-rates\n")

        agy_dir = os.path.join(self.test_dir, "brain", "conv-tz", ".system_generated", "logs")
        os.makedirs(agy_dir, exist_ok=True)
        agy_path = os.path.join(agy_dir, "transcript.jsonl")
        with open(agy_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-11-30T14:59:59Z",
                "content": "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Orchestrator (Argon).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-30T14:59:59Z",
                "input_tokens": 100_000,
                "output_tokens": 10_000,
                "content": f"ワークスペース {ws_dir} 確認1",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-30T15:00:00Z",
                "input_tokens": 100_000,
                "output_tokens": 10_000,
                "content": "確認2",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "invalid-timestamp",
                "input_tokens": 100_000,
                "output_tokens": 10_000,
                "content": "確認3",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 4,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from Orchestrator (Argon) to Gemini 3.8 Flash (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 5,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-31T23:59:59+09:00",
                "input_tokens": 100_000,
                "output_tokens": 10_000,
                "content": "確認4",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-31T15:00:00Z",
                "input_tokens": 100_000,
                "output_tokens": 10_000,
                "content": "確認5",
            }) + "\n")

        claude_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-ws-tz")
        os.makedirs(claude_dir, exist_ok=True)
        claude_path = os.path.join(claude_dir, "sess-gap.jsonl")
        with open(claude_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "timestamp": "2026-11-10T10:00:00+09:00",
                "cwd": ws_dir,
                "gitBranch": "feat/tz-rates",
                "message": {"id": "c1", "model": "gap-model", "usage": {"input_tokens": 100_000, "output_tokens": 0}},
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "timestamp": "2026-11-15T10:00:00+09:00",
                "cwd": ws_dir,
                "gitBranch": "feat/tz-rates",
                "message": {"id": "c2", "model": "gap-model", "usage": {"input_tokens": 100_000, "output_tokens": 0}},
            }) + "\n")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "20")
        os.makedirs(codex_dir, exist_ok=True)
        codex_path = os.path.join(codex_dir, "rollout-tz.jsonl")
        with open(codex_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {"session_id": "s-tz", "cwd": ws_dir, "source": "cli", "git": {"branch": "feat/tz-rates"}},
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {"type": "thread_settings_applied", "thread_settings": {"model": "gap-model", "cwd": ws_dir}},
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "timestamp": "2026-11-19T15:00:00Z",
                "payload": {"response_id": "r1", "usage": {"input_tokens": 100_000, "cached_input_tokens": 0, "output_tokens": 0}},
            }) + "\n")

        oc_db = Path(self.test_dir) / "opencode-tz.db"
        with closing(sqlite3.connect(oc_db)) as db:
            db.executescript("""
                CREATE TABLE session_v2 (id TEXT, directory TEXT, fork_session_id TEXT, time_created INTEGER);
                CREATE TABLE session_message (session_id TEXT, seq INTEGER, type TEXT, time_created INTEGER, data TEXT);
            """)
            db.execute("INSERT INTO session_v2 VALUES ('s1', ?, NULL, 1000)", (ws_dir,))
            ms_nov10 = int(datetime.datetime(2026, 11, 10, 12, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=9))).timestamp() * 1000)
            sec_nov20 = int(datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=9))).timestamp())
            tok = {"input": 100_000, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}
            for seq, ts in [(1, ms_nov10), (2, sec_nov20)]:
                db.execute(
                    "INSERT INTO session_message VALUES ('s1', ?, 'assistant', ?, ?)",
                    (seq, ts, json.dumps({"model": {"id": "gap-model"}, "tokens": tok, "time": {"completed": 1}})),
                )
            db.commit()

        orig_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Tokyo"
        if hasattr(time, "tzset"):
            time.tzset()
        try:
            collector_repo = MetricsCollector(
                state_file=os.path.join(self.test_dir, "state-repo.json"),
                vm_url="http://localhost:8427",
                dry_run=True,
                rates=CROSS_RATES,
            )
            with mock.patch.object(glob, "glob", side_effect=lambda p: [agy_path] if "antigravity" in p else []):
                with mock.patch.object(rates_mod, "_local_today", return_value=datetime.date(2026, 12, 2)):
                    collector_repo.collect_antigravity()

            self.assertFalse(collector_repo.has_errors)
            costs_repo = collector_repo.state["counters"]["cost_usd"]
            k_argon = 'agent="agy",branch="feat/tz-rates",model="orchestrator-argon",phase="review",repo="nuage-cluster",task="feat/tz-rates"'
            k_flash = 'agent="agy",branch="feat/tz-rates",model="gemini-3-8-flash-high",phase="review",repo="nuage-cluster",task="feat/tz-rates"'
            self.assertAlmostEqual(costs_repo[k_argon], 1.50, places=8)
            self.assertAlmostEqual(costs_repo[k_flash], 0.3375, places=8)

            collector_gap = MetricsCollector(
                state_file=os.path.join(self.test_dir, "state-gap.json"),
                vm_url="http://localhost:8427",
                dry_run=True,
                rates_file=custom_rates_path,
            )
            with mock.patch.object(
                glob,
                "glob",
                side_effect=lambda p: [claude_path] if "claude" in p else ([codex_path] if "codex" in p else []),
            ):
                with mock.patch.object(collector_gap, "warn", wraps=collector_gap.warn) as mock_warn:
                    collector_gap.collect_claude()
                    mock_warn.assert_called_once()
                    self.assertIn("gap-model", mock_warn.call_args[0][0])
                collector_gap.collect_codex()
                collector_gap.collect_opencode(oc_db)

            self.assertFalse(collector_gap.has_errors)
            costs_gap = collector_gap.state["counters"]["cost_usd"]
            k_claude = 'agent="claude",branch="feat/tz-rates",model="gap-model",phase="portal",repo="nuage-cluster",task="portal"'
            k_codex = 'agent="codex",branch="feat/tz-rates",model="gap-model",phase="portal",repo="nuage-cluster",task="portal"'
            k_oc = 'agent="opencode",branch="feat/tz-rates",model="gap-model",phase="portal",repo="nuage-cluster",task="portal"'
            self.assertAlmostEqual(costs_gap[k_claude], 1.00, places=8)
            self.assertAlmostEqual(costs_gap[k_codex], 3.00, places=8)
            self.assertAlmostEqual(costs_gap[k_oc], 4.00, places=8)

            with mock.patch.object(rates_mod, "_local_today", return_value=datetime.date(2026, 11, 15)):
                payload_gap = collector_gap.generate_prometheus_payload()
                self.assertIn('nuage_ai_agent_model_rate_configured{model="gap-model"} 0\n', payload_gap)

            with mock.patch.object(rates_mod, "_local_today", return_value=datetime.date(2026, 11, 20)):
                payload_ok = collector_gap.generate_prometheus_payload()
                self.assertIn('nuage_ai_agent_model_rate_configured{model="gap-model"} 1\n', payload_ok)

            backfill_state = {
                "version": CURRENT_STATE_VERSION,
                "counters": {
                    "tokens": {
                        'agent="claude",branch="main",model="gap-model",phase="portal",repo="nuage-cluster",task="portal",type="input"': 100_000,
                    },
                    "sessions": {},
                    "duration": {},
                    "autopilot_runs": {},
                },
            }
            backfill_state_path = os.path.join(self.test_dir, "backfill-state.json")
            with open(backfill_state_path, "w", encoding="utf-8") as f:
                json.dump(backfill_state, f)
            with mock.patch.object(rates_mod, "_local_today", return_value=datetime.date(2026, 11, 5)):
                c_bf = MetricsCollector(
                    state_file=backfill_state_path, vm_url="http://localhost:8427", dry_run=True, rates_file=custom_rates_path
                )
                self.assertAlmostEqual(
                    c_bf.state["counters"]["cost_usd"]['agent="claude",branch="main",model="gap-model",phase="portal",repo="nuage-cluster",task="portal"'],
                    1.00,
                    places=8,
                )
        finally:
            if orig_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = orig_tz
            if hasattr(time, "tzset"):
                time.tzset()


if __name__ == "__main__":
    unittest.main()
