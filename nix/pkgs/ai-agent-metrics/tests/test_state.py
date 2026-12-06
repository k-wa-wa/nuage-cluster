"""state モジュールの単体テスト"""

import glob
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from ai_agent_metrics import CURRENT_STATE_VERSION, MetricsCollector

DEFAULT_RATES = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_creation": 5.0},
}


class TestState(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_state_file_corruption_raises_error(self):
        with open(self.state_file, "w", encoding="utf-8") as f:
            f.write("{invalid_json: true, broken")

        with self.assertRaises(RuntimeError):
            MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=True,
                rates=DEFAULT_RATES,
            )

    def test_state_migration_to_v4(self):
        v1_data = {
            "version": 1,
            "claude_offsets": {"/old/path": 100},
            "agy_offsets": {"/old/agy": 200},
            "last_orca_stats_timestamp": 5000,
            "counters": {
                "tokens": {'agent="claude",context="autopilot",repo="nuage-cluster"': 1000},
                "sessions": {},
                "duration": {},
                "autopilot_runs": {'impl="claude",level="high",repo="nuage-cluster",result="done"': 1},
            },
        }
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(v1_data, f)

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )

        self.assertEqual(collector.state["version"], CURRENT_STATE_VERSION)
        self.assertEqual(collector.state["version"], 4)
        self.assertEqual(len(collector.state["counters"]["tokens"]), 0)
        self.assertEqual(len(collector.state["counters"]["autopilot_runs"]), 0)
        self.assertEqual(len(collector.state["claude_offsets"]), 0)

        v3_data = {
            "version": 3,
            "claude_offsets": {"/old/path": {"offset": 100, "repo": "nuage-cluster"}},
            "agy_offsets": {
                "/home/nixos/.gemini/antigravity-cli/brain/cid-v3-agy/.system_generated/logs/transcript.jsonl": {
                    "offset": 200,
                    "repo": "nuage-cluster",
                    "branch": "feature/v3-branch",
                    "ws_path": "/home/nixos/orca/workspaces/nuage-cluster/v3-ws",
                }
            },
            "last_orca_stats_timestamp": 5000,
            "counters": {
                "tokens": {'agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",type="input"': 1000},
                "cost_usd": {'agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster"': 1.5},
                "sessions": {'agent="claude",branch="main",phase="portal",repo="nuage-cluster"': 1},
                "duration": {'agent="claude",branch="main",phase="portal",repo="nuage-cluster"': 10.5},
                "autopilot_runs": {},
            },
        }
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(v3_data, f)

        collector2 = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )
        self.assertEqual(collector2.state["version"], 4)
        self.assertEqual(len(collector2.state["counters"]["tokens"]), 0)
        self.assertEqual(len(collector2.state["counters"]["cost_usd"]), 0)
        self.assertEqual(len(collector2.state["counters"]["sessions"]), 0)
        self.assertEqual(len(collector2.state["counters"]["duration"]), 0)
        self.assertEqual(len(collector2.state["claude_offsets"]), 0)
        self.assertEqual(len(collector2.state["agy_offsets"]), 0)
        self.assertEqual(
            collector2.state["cid_to_meta"].get("cid-v3-agy"),
            {
                "repo": "nuage-cluster",
                "branch": "feature/v3-branch",
                "worktree": "/home/nixos/orca/workspaces/nuage-cluster/v3-ws",
            },
        )

    def test_state_cache_pruning(self):
        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=False,
            rates=DEFAULT_RATES,
        )
        for i in range(1050):
            collector.state["orca_sessions"][f"sk-{i:04d}"] = {"agent": "claude"}
            collector.state["portal_cids"][f"cid-{i:04d}"] = True

        collector._save_state()

        collector2 = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=DEFAULT_RATES,
        )
        self.assertEqual(len(collector2.state["orca_sessions"]), 1000)
        self.assertEqual(len(collector2.state["portal_cids"]), 1000)
        self.assertNotIn("sk-0000", collector2.state["orca_sessions"])
        self.assertIn("sk-0050", collector2.state["orca_sessions"])
        self.assertIn("sk-1049", collector2.state["orca_sessions"])

    def test_backfill_cost_from_existing_state_without_cost_key(self):
        legacy_state = {
            "version": CURRENT_STATE_VERSION,
            "claude_offsets": {},
            "agy_offsets": {},
            "last_orca_stats_timestamp": 0,
            "counters": {
                "tokens": {
                    'agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",type="input"': 100_000,
                    'agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",type="output"': 20_000,
                    'agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",type="thinking"': 5_000,
                },
                "sessions": {},
                "duration": {},
                "autopilot_runs": {},
            },
        }
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(legacy_state, f)

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={
                "claude-opus-5-5": {
                    "input": 15.00,
                    "output": 75.00,
                    "cache_read": 1.50,
                    "cache_creation": 18.75,
                }
            },
        )
        cost_key = 'agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="main"'
        self.assertAlmostEqual(collector.state["counters"]["cost_usd"][cost_key], 3.00, places=8)
        self.assertEqual(collector.state["counters"]["tokens"][f'{cost_key},type="input"'], 100_000)

    def test_state_persistence_and_incremental(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-inc.jsonl")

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
                "gitBranch": "bot-wa-wa/inc-branch",
                "message": {
                    "id": "msg-inc-1",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 50, "output_tokens": 10},
                },
            }) + "\n")

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector1 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates=DEFAULT_RATES,
            )
            collector1.collect_claude()
            collector1._save_state()

            self.assertTrue(os.path.exists(self.state_file))

            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                    "gitBranch": "bot-wa-wa/inc-branch",
                    "message": {
                        "id": "msg-inc-2",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 30, "output_tokens": 5},
                    },
                }) + "\n")

            collector2 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates=DEFAULT_RATES,
            )
            collector2.collect_claude()

        tokens = collector2.state["counters"]["tokens"]
        key_input = 'agent="claude",branch="bot-wa-wa/inc-branch",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/inc-branch",type="input"'
        self.assertEqual(tokens[key_input], 80)
        sessions = collector2.state["counters"]["sessions"]
        self.assertEqual(sessions['agent="claude",branch="bot-wa-wa/inc-branch",phase="implement",repo="nuage-cluster"'], 1)

    def test_cost_incremental_consistency_and_rate_change_protection(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-inc-cost.jsonl")

        rates_v1 = {
            "claude-sonnet-5-5": {
                "input": 3.00,
                "output": 15.00,
                "cache_read": 0.30,
                "cache_creation": 3.75,
            }
        }
        rates_v2 = {
            "claude-sonnet-5-5": {
                "input": 6.00,
                "output": 30.00,
                "cache_read": 0.60,
                "cache_creation": 7.50,
            }
        }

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
                "gitBranch": "bot-wa-wa/inc-cost",
                "message": {
                    "id": "msg-inc-cost-1",
                    "model": "claude-sonnet-5-5",
                    "usage": {"input_tokens": 1_000_000, "output_tokens": 100_000},
                },
            }) + "\n")

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "claude" in p else []):
            collector1 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates=rates_v1,
            )
            collector1.collect_claude()
            collector1._save_state()

            cost_key = 'agent="claude",branch="bot-wa-wa/inc-cost",model="claude-sonnet-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/inc-cost"'
            self.assertAlmostEqual(collector1.state["counters"]["cost_usd"][cost_key], 4.50, places=8)

            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "assistant",
                    "entrypoint": "sdk-cli",
                    "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                    "gitBranch": "bot-wa-wa/inc-cost",
                    "message": {
                        "id": "msg-inc-cost-2",
                        "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 500_000, "output_tokens": 100_000},
                    },
                }) + "\n")

            collector2 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates=rates_v2,
            )
            collector2.collect_claude()
            collector2._save_state()

            self.assertAlmostEqual(collector2.state["counters"]["cost_usd"][cost_key], 10.50, places=8)
            token_in_key = f'{cost_key},type="input"'
            self.assertEqual(collector2.state["counters"]["tokens"][token_in_key], 1_500_000)


if __name__ == "__main__":
    unittest.main()
