"""Claude Code コレクタの単体テスト"""

import glob
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from ai_agent_metrics import MetricsCollector

DEFAULT_RATES = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_creation": 5.0},
}


def _repo_rates_path() -> str:
    return os.environ.get("AI_METRICS_REPO_RATES") or str(
        Path(__file__).resolve().parents[3] / "hosts" / "atelier" / "rates.yaml"
    )


class TestClaudeCollector(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_claude_collection(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-1.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "queue-operation",
                "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "gitBranch": "bot-wa-wa/test-branch",
                "message": {
                    "id": "msg-001",
                    "model": "claude-opus-5-5",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 50,
                        "cache_read_input_tokens": 200,
                        "cache_creation_input_tokens": 300,
                        "output_tokens_details": {
                            "thinking_tokens": 10,
                        },
                    },
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        counters = collector.state["counters"]
        tokens = counters["tokens"]
        sessions = counters["sessions"]

        expected_key = 'agent="claude",branch="bot-wa-wa/test-branch",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/test-branch",type="input"'
        self.assertIn(expected_key, tokens)
        self.assertEqual(tokens[expected_key], 100)
        thinking_key = 'agent="claude",branch="bot-wa-wa/test-branch",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/test-branch",type="thinking"'
        self.assertEqual(tokens[thinking_key], 10)
        session_key = 'agent="claude",branch="bot-wa-wa/test-branch",phase="implement",repo="nuage-cluster"'
        self.assertEqual(sessions[session_key], 1)

    def test_claude_phases(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)

        for idx, (prompt, expected_phase) in enumerate([
            ("あなたはコードレビュアーである。レビューする。", "review"),
            ("直すべきものを直す。レビュー結果: .autopilot/review-1-agy.md", "fix"),
            ("人間向けの要約を .autopilot/result.md に書く。", "summarize"),
            ("あなたはリポジトリのゲート検証担当である。ゲートの手順書に従って実際に実行して確かめる。", "gate"),
        ]):
            jsonl_path = os.path.join(project_dir, f"session-phase-{idx}.jsonl")
            with open(jsonl_path, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "queue-operation",
                    "content": prompt,
                }) + "\n")
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                    "gitBranch": "bot-wa-wa/phase-branch",
                    "message": {
                        "id": f"msg-phase-{idx}",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 10, "output_tokens": 5},
                    },
                }) + "\n")

            collector = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=True,
                rates=DEFAULT_RATES,
            )

            with mock.patch.object(glob, "glob", side_effect=lambda p, jp=jsonl_path: [jp] if "claude" in p else []):
                collector.collect_claude()

            tokens = collector.state["counters"]["tokens"]
            expected_key = f'agent="claude",branch="bot-wa-wa/phase-branch",model="claude-opus-5-5",phase="{expected_phase}",repo="nuage-cluster",task="bot-wa-wa/phase-branch",type="input"'
            self.assertIn(expected_key, tokens)
            self.assertEqual(tokens[expected_key], 10)

    def test_claude_sdk_unknown_phase(self):
        project_dir = os.path.join(self.test_dir, "projects", "-tmp")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-test-ok.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "sdk-cli",
                "message": {"content": "Reply with exactly: ok"},
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": "/tmp",
                "gitBranch": "tmp",
                "message": {
                    "id": "msg-ok-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 15, "output_tokens": 2},
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        tokens = collector.state["counters"]["tokens"]
        sessions = collector.state["counters"]["sessions"]

        expected_token_key = 'agent="claude",branch="tmp",model="claude-opus-5-5",phase="unknown",repo="tmp",task="tmp",type="input"'
        self.assertIn(expected_token_key, tokens)
        self.assertEqual(tokens[expected_token_key], 15)

        for k in tokens:
            self.assertNotIn('phase="implement"', k)

        expected_session_key = 'agent="claude",branch="tmp",phase="unknown",repo="tmp"'
        self.assertIn(expected_session_key, sessions)
        self.assertEqual(sessions[expected_session_key], 1)

    def test_claude_tool_result_does_not_change_phase(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-tool-result.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "sdk-cli",
                "message": {"content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。"},
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "gitBranch": "bot-wa-wa/feat-tool",
                "message": {
                    "id": "msg-tool-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 50, "output_tokens": 20},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "sdk-cli",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "content": "あなたはコードレビュアーである。レビューする。人間向けの要約を .autopilot/result.md に書く。",
                        }
                    ]
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "gitBranch": "bot-wa-wa/feat-tool",
                "message": {
                    "id": "msg-tool-2",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 60, "output_tokens": 30},
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        tokens = collector.state["counters"]["tokens"]
        impl_key_input = 'agent="claude",branch="bot-wa-wa/feat-tool",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/feat-tool",type="input"'
        impl_key_output = 'agent="claude",branch="bot-wa-wa/feat-tool",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/feat-tool",type="output"'
        self.assertIn(impl_key_input, tokens)
        self.assertEqual(tokens[impl_key_input], 110)
        self.assertIn(impl_key_output, tokens)
        self.assertEqual(tokens[impl_key_output], 50)

        for k in tokens:
            self.assertNotIn('phase="review"', k)
            self.assertNotIn('phase="summarize"', k)

    def test_claude_cli_session_portal_fixed(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-cli.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "attachment",
                "entrypoint": "cli",
            }) + "\n")
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "cli",
                "message": {"content": "あなたはコードレビュアーである。レビューする。"},
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "gitBranch": "bot-wa-wa/feat-cli",
                "message": {
                    "id": "msg-cli-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 40, "output_tokens": 10},
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        tokens = collector.state["counters"]["tokens"]
        portal_key_input = 'agent="claude",branch="bot-wa-wa/feat-cli",model="claude-opus-5-5",phase="portal",repo="nuage-cluster",task="portal",type="input"'
        self.assertIn(portal_key_input, tokens)
        self.assertEqual(tokens[portal_key_input], 40)
        meta = collector.state["claude_offsets"][jsonl_path]
        self.assertEqual(meta["context"], "portal")
        self.assertEqual(meta["phase"], "portal")
        self.assertEqual(meta["task"], "portal")

    def test_claude_cli_with_run_log_remains_portal(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "test-runlog")
        auto_dir = os.path.join(ws_dir, ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] == reviewing (round 1: claude)\n")

        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test-runlog")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-cli-runlog.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "attachment",
                "entrypoint": "cli",
            }) + "\n")
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "cli",
                "message": {"content": "進捗どう？"},
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "cwd": ws_dir,
                "gitBranch": "bot-wa-wa/feat-runlog",
                "message": {
                    "id": "msg-cli-runlog-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 30, "output_tokens": 15},
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        tokens = collector.state["counters"]["tokens"]
        portal_key_input = 'agent="claude",branch="bot-wa-wa/feat-runlog",model="claude-opus-5-5",phase="portal",repo="nuage-cluster",task="portal",type="input"'
        self.assertIn(portal_key_input, tokens)
        self.assertEqual(tokens[portal_key_input], 30)
        for k in tokens:
            self.assertNotIn('phase="review"', k)

    def test_claude_duplicate_message_id_dedup(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-dup.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user",
                "entrypoint": "sdk-cli",
                "message": {"content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。"},
            }) + "\n")
            for _ in range(3):
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                    "gitBranch": "bot-wa-wa/test-branch",
                    "message": {
                        "id": "msg-dup-123",
                        "model": "claude-opus-5-5",
                        "usage": {
                            "input_tokens": 100,
                            "output_tokens": 50,
                        },
                    },
                }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        tokens = collector.state["counters"]["tokens"]
        key_input = 'agent="claude",branch="bot-wa-wa/test-branch",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/test-branch",type="input"'
        key_output = 'agent="claude",branch="bot-wa-wa/test-branch",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/test-branch",type="output"'
        self.assertEqual(tokens[key_input], 100)
        self.assertEqual(tokens[key_output], 50)

    def test_file_error_rollback(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-err.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "message": {
                    "id": "msg-err-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 100, "output_tokens": 50},
                },
            }) + "\n")
            f.write('{"type": "assistant", "message": {"id": "msg-err-2", "usage": {"input_tokens": "INVALID_NOT_INT"}}}\n')

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        self.assertTrue(collector.has_errors)
        self.assertEqual(len(collector.state["counters"]["tokens"]), 0)
        self.assertEqual(len(collector.state["counters"]["cost_usd"]), 0)
        self.assertNotIn(jsonl_path, collector.state["claude_offsets"])

    def test_claude_seen_message_ids_order(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-order.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            for i in range(550):
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                    "gitBranch": "main",
                    "message": {
                        "id": f"msg-ord-{i:04d}",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector.collect_claude()

        offset_info = collector.state["claude_offsets"][jsonl_path]
        seen_ids = offset_info["seen_message_ids"]
        self.assertEqual(len(seen_ids), 500)
        self.assertEqual(seen_ids[0], "msg-ord-0050")
        self.assertEqual(seen_ids[-1], "msg-ord-0549")

    def test_unknown_model_cost_zero_and_warns(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-unknown-model.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "gitBranch": "main",
                "message": {
                    "id": "msg-unk-1",
                    "model": "mystery-new-model-99",
                    "usage": {
                        "input_tokens": 50_000,
                        "output_tokens": 10_000,
                    },
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            with mock.patch.object(collector, "warn", wraps=collector.warn) as mock_warn:
                collector.collect_claude()
                mock_warn.assert_called_once()
                self.assertIn("mystery-new-model-99", mock_warn.call_args[0][0])

        cost_key = 'agent="claude",branch="main",model="mystery-new-model-99",phase="portal",repo="nuage-cluster",task="portal"'
        self.assertIn(cost_key, collector.state["counters"]["cost_usd"])
        self.assertEqual(collector.state["counters"]["cost_usd"][cost_key], 0.0)

        token_key = 'agent="claude",branch="main",model="mystery-new-model-99",phase="portal",repo="nuage-cluster",task="portal",type="input"'
        self.assertEqual(collector.state["counters"]["tokens"][token_key], 50_000)

        payload = collector.generate_prometheus_payload()
        self.assertIn(f"nuage_ai_agent_cost_usd_total{{{cost_key}}} 0.0", payload)

    def test_zero_token_synthetic_model_does_not_warn(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-synthetic.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "gitBranch": "main",
                "message": {
                    "id": "msg-syn-1",
                    "model": "<synthetic>",
                    "usage": {
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                    },
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            with mock.patch.object(collector, "warn", wraps=collector.warn) as mock_warn:
                collector.collect_claude()
                mock_warn.assert_not_called()

    def test_claude_5_6_models_with_repo_rates(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)

        cases = [
            ("claude-opus-5-6", 2.94),
            ("claude-sonnet-5-6", 1.47),
        ]
        for model, expected_cost in cases:
            with self.subTest(model=model):
                state_file = os.path.join(self.test_dir, f"state-{model}.json")
                jsonl_path = os.path.join(project_dir, f"session-{model}.jsonl")
                with open(jsonl_path, "w", encoding="utf-8") as f:
                    f.write(json.dumps({
                        "type": "queue-operation",
                        "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
                    }) + "\n")
                    f.write(json.dumps({
                        "type": "assistant",
                        "entrypoint": "sdk-cli",
                        "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                        "gitBranch": "feat/claude-5-6",
                        "message": {
                            "id": f"msg-{model}-1",
                            "model": model,
                            "usage": {
                                "input_tokens": 100_000,
                                "output_tokens": 50_000,
                                "cache_read_input_tokens": 200_000,
                                "cache_creation_input_tokens": 300_000,
                            },
                        },
                    }) + "\n")

                collector = MetricsCollector(
                    state_file=state_file,
                    vm_url="http://localhost:8427",
                    dry_run=True,
                    rates_file=_repo_rates_path(),
                )

                with mock.patch.object(glob, "glob", side_effect=lambda p, jp=jsonl_path: [jp] if "claude" in p else []):
                    with mock.patch.object(collector, "warn", wraps=collector.warn) as mock_warn:
                        collector.collect_claude()
                        mock_warn.assert_not_called()

                tokens = collector.state["counters"]["tokens"]
                sessions = collector.state["counters"]["sessions"]
                cost_usd = collector.state["counters"]["cost_usd"]

                base_labels = f'agent="claude",branch="feat/claude-5-6",model="{model}",phase="implement",repo="nuage-cluster",task="feat/claude-5-6"'
                self.assertEqual(tokens[f'{base_labels},type="input"'], 100_000)
                self.assertEqual(tokens[f'{base_labels},type="output"'], 50_000)
                self.assertEqual(tokens[f'{base_labels},type="cache_read"'], 200_000)
                self.assertEqual(tokens[f'{base_labels},type="cache_creation"'], 300_000)

                session_key = 'agent="claude",branch="feat/claude-5-6",phase="implement",repo="nuage-cluster"'
                self.assertEqual(sessions[session_key], 1)

                self.assertAlmostEqual(cost_usd[base_labels], expected_cost, places=8)
                payload = collector.generate_prometheus_payload()
                metric_prefix = f"nuage_ai_agent_cost_usd_total{{{base_labels}}} "
                cost_lines = [line for line in payload.splitlines() if line.startswith(metric_prefix)]
                self.assertEqual(len(cost_lines), 1)
                self.assertAlmostEqual(float(cost_lines[0][len(metric_prefix):]), expected_cost, places=8)


if __name__ == "__main__":
    unittest.main()
