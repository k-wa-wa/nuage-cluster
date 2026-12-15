"""Codex コレクタの単体テスト"""

import glob
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from ai_agent_metrics import MetricsCollector


def _repo_rates_path() -> str:
    return os.environ.get("AI_METRICS_REPO_RATES") or str(
        Path(__file__).resolve().parents[3] / "hosts" / "atelier" / "rates.yaml"
    )


class TestCodexCollector(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_codex_collection_cost_dedup_and_phases(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-codex")
        auto_dir = os.path.join(ws_dir, ".autopilot")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(auto_dir, exist_ok=True)
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/feat/codex-metrics\n")
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# Codex メトリクス収集対応\n\n詳細\n")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "19")
        os.makedirs(codex_dir, exist_ok=True)
        jsonl_path = os.path.join(codex_dir, "rollout-exec.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {
                    "session_id": "sess-codex-1",
                    "cwd": ws_dir,
                    "source": "exec",
                    "originator": "codex_exec",
                    "git": {"branch": "feat/codex-metrics"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "# AGENTS.md instructions\n\nあなたはコードレビュアーではない"}],
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6-astra"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。"}],
                },
            }) + "\n")
            usage_rec = {
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-dup-1",
                    "usage": {
                        "input_tokens": 500_000,
                        "cached_input_tokens": 400_000,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 20_000,
                        "reasoning_output_tokens": 5_000,
                        "total_tokens": 520_000,
                    },
                },
            }
            f.write(json.dumps(usage_rec) + "\n")
            f.write(json.dumps(usage_rec) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6.1-sol"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "次のファイルを読み、直すべきものを直す。\n- レビュー結果: .autopilot/review-1-claude.md"}],
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-fix-1",
                    "usage": {
                        "input_tokens": 300_000,
                        "cached_input_tokens": 200_000,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 50_000,
                        "reasoning_output_tokens": 10_000,
                        "total_tokens": 350_000,
                    },
                },
            }) + "\n")

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "codex" in p else []):
            collector = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates_file=_repo_rates_path(),
            )
            collector.collect_codex()
            collector._save_state()

            tokens = collector.state["counters"]["tokens"]
            costs = collector.state["counters"]["cost_usd"]
            sessions = collector.state["counters"]["sessions"]

            impl_base = 'agent="codex",branch="feat/codex-metrics",model="gpt-6-astra",phase="implement",repo="nuage-cluster",task="Codex メトリクス収集対応"'
            self.assertEqual(tokens[f'{impl_base},type="input"'], 100_000)
            self.assertEqual(tokens[f'{impl_base},type="output"'], 20_000)
            self.assertEqual(tokens[f'{impl_base},type="cache_read"'], 400_000)
            self.assertEqual(tokens[f'{impl_base},type="thinking"'], 5_000)
            self.assertAlmostEqual(costs[impl_base], 2.40, places=8)

            fix_base = 'agent="codex",branch="feat/codex-metrics",model="gpt-6-1-sol",phase="fix",repo="nuage-cluster",task="Codex メトリクス収集対応"'
            self.assertEqual(tokens[f'{fix_base},type="input"'], 100_000)
            self.assertEqual(tokens[f'{fix_base},type="output"'], 50_000)
            self.assertEqual(tokens[f'{fix_base},type="cache_read"'], 200_000)
            self.assertEqual(tokens[f'{fix_base},type="thinking"'], 10_000)
            self.assertAlmostEqual(costs[fix_base], 0.72, places=8)

            self.assertEqual(
                sessions['agent="codex",branch="feat/codex-metrics",phase="implement",repo="nuage-cluster"'],
                1,
            )
            self.assertEqual(
                sessions['agent="codex",branch="feat/codex-metrics",phase="fix",repo="nuage-cluster"'],
                1,
            )

            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": "resp-fix-1",
                        "usage": {"input_tokens": 999_999, "cached_input_tokens": 0, "output_tokens": 999_999},
                    },
                }) + "\n")
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": "resp-fix-2",
                        "usage": {
                            "input_tokens": 150_000,
                            "cached_input_tokens": 100_000,
                            "cache_write_input_tokens": 0,
                            "output_tokens": 10_000,
                            "reasoning_output_tokens": 0,
                            "total_tokens": 160_000,
                        },
                    },
                }) + "\n")
                f.write('{"type": "token_usage_record", "payload": {"response_id": "resp-partial"')

            collector2 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates_file=_repo_rates_path(),
            )
            collector2.collect_codex()
            collector2._save_state()

            tokens2 = collector2.state["counters"]["tokens"]
            costs2 = collector2.state["counters"]["cost_usd"]
            self.assertEqual(tokens2[f'{fix_base},type="input"'], 150_000)
            self.assertEqual(tokens2[f'{fix_base},type="output"'], 60_000)
            self.assertEqual(tokens2[f'{fix_base},type="cache_read"'], 300_000)
            self.assertAlmostEqual(costs2[fix_base], 0.93, places=8)

            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(', "usage": {"input_tokens": 10000, "cached_input_tokens": 0, "cache_write_input_tokens": 5000, "output_tokens": 2000}}}\n')

            collector3 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=True,
                rates_file=_repo_rates_path(),
            )
            collector3.collect_codex()

            self.assertEqual(collector3.state["counters"]["tokens"][f'{fix_base},type="input"'], 160_000)
            self.assertEqual(collector3.state["counters"]["tokens"][f'{fix_base},type="cache_creation"'], 5_000)
            self.assertEqual(collector3.state["counters"]["tokens"][f'{fix_base},type="output"'], 62_000)

    def test_codex_portal_unknown_runlog_and_error_rollback(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-monitoring-stack", "ws-codex-portal")
        auto_dir = os.path.join(ws_dir, ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# ポータルと混同しないタスク\n")
        with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] == reviewing (round 1: codex)\n")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "19")
        os.makedirs(codex_dir, exist_ok=True)

        portal_jsonl = os.path.join(codex_dir, "rollout-portal.jsonl")
        with open(portal_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {
                    "cwd": ws_dir,
                    "source": "cli",
                    "originator": "codex-tui",
                    "git": {"branch": "bot-wa-wa/portal-branch"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6.1-terra"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "あなたはコードレビュアーである。レビューする。"}],
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-portal-1",
                    "usage": {
                        "input_tokens": 120_000,
                        "cached_input_tokens": 20_000,
                        "output_tokens": 10_000,
                    },
                },
            }) + "\n")

        smoke_jsonl = os.path.join(codex_dir, "rollout-smoke.jsonl")
        with open(smoke_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {
                    "cwd": "/tmp/autopilot-codex-smoke-xyz",
                    "source": "exec",
                    "originator": "codex_exec",
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6-luna"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Reply with exactly OK."}],
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-smoke-1",
                    "usage": {
                        "input_tokens": 200_000,
                        "cached_input_tokens": 100_000,
                        "output_tokens": 20_000,
                    },
                },
            }) + "\n")

        runlog_jsonl = os.path.join(codex_dir, "rollout-runlog.jsonl")
        with open(runlog_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {
                    "cwd": ws_dir,
                    "source": "exec",
                    "originator": "codex_exec",
                    "git": {"branch": "feat/runlog-fb"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6-luna"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-runlog-1",
                    "usage": {"input_tokens": 100_000, "cached_input_tokens": 0, "output_tokens": 10_000},
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [portal_jsonl, smoke_jsonl, runlog_jsonl] if "codex" in p else []):
            collector.collect_codex()

        tokens = collector.state["counters"]["tokens"]
        costs = collector.state["counters"]["cost_usd"]

        portal_base = 'agent="codex",branch="bot-wa-wa/portal-branch",model="gpt-6-1-terra",phase="portal",repo="nuage-monitoring-stack",task="portal"'
        self.assertEqual(tokens[f'{portal_base},type="input"'], 100_000)
        self.assertAlmostEqual(costs[portal_base], 0.151, places=8)

        smoke_base = 'agent="codex",branch="unknown",model="gpt-6-luna",phase="unknown",repo="tmp",task="unknown"'
        self.assertEqual(tokens[f'{smoke_base},type="input"'], 100_000)
        self.assertAlmostEqual(costs[smoke_base], 0.021, places=8)

        runlog_base = 'agent="codex",branch="feat/runlog-fb",model="gpt-6-luna",phase="review",repo="nuage-monitoring-stack",task="feat/runlog-fb"'
        self.assertEqual(tokens[f'{runlog_base},type="input"'], 100_000)

        err_jsonl = os.path.join(codex_dir, "rollout-err.jsonl")
        with open(err_jsonl, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {"cwd": ws_dir, "source": "exec"},
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-ok-before-err",
                    "usage": {"input_tokens": 500, "cached_input_tokens": 0, "output_tokens": 50},
                },
            }) + "\n")
            f.write('{"type": "token_usage_record", "payload": {"response_id": "resp-bad", "usage": {"input_tokens": "NOT_INT"}}}\n')

        collector_err = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [err_jsonl] if "codex" in p else []):
            collector_err.collect_codex()

        self.assertTrue(collector_err.has_errors)
        self.assertEqual(len(collector_err.state["counters"]["tokens"]), 0)
        self.assertEqual(len(collector_err.state["counters"]["cost_usd"]), 0)
        self.assertNotIn(err_jsonl, collector_err.state["codex_offsets"])

    def test_codex_sessions_consistent_across_incremental_and_batch(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-codex-sess")
        os.makedirs(ws_dir, exist_ok=True)
        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "19")
        os.makedirs(codex_dir, exist_ok=True)
        jsonl_path = os.path.join(codex_dir, "rollout-resume.jsonl")

        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "codex" in p else []):
            with open(jsonl_path, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "session_meta",
                    "payload": {
                        "cwd": ws_dir,
                        "source": "exec",
                        "originator": "codex_exec",
                        "git": {"branch": "feat/resume-consistency"},
                    },
                }) + "\n")
                f.write(json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "# AGENTS.md instructions\n..."}],
                    },
                }) + "\n")

            c1 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c1.collect_codex()
            c1._save_state()
            self.assertEqual(c1.state["counters"]["sessions"], {})

            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "event_msg",
                    "payload": {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-6-astra"}},
                }) + "\n")
                f.write(json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。"}],
                    },
                }) + "\n")
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": "resp-r1",
                        "usage": {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 100},
                    },
                }) + "\n")

            c2 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c2.collect_codex()
            c2._save_state()
            self.assertEqual(
                c2.state["counters"]["sessions"],
                {'agent="codex",branch="feat/resume-consistency",phase="implement",repo="nuage-cluster"': 1},
            )

            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": "resp-r2",
                        "usage": {"input_tokens": 2000, "cached_input_tokens": 1000, "output_tokens": 200},
                    },
                }) + "\n")

            c3 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c3.collect_codex()
            c3._save_state()
            self.assertEqual(
                c3.state["counters"]["sessions"],
                {'agent="codex",branch="feat/resume-consistency",phase="implement",repo="nuage-cluster"': 1},
            )

            for idx in range(2):
                with open(jsonl_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": f"次のファイルを読み、直すべきものを直す。\n- レビュー結果: .autopilot/review-{idx + 1}-claude.md"}],
                        },
                    }) + "\n")
                    f.write(json.dumps({
                        "type": "token_usage_record",
                        "payload": {
                            "response_id": f"resp-fix-{idx}",
                            "usage": {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 50},
                        },
                    }) + "\n")

            c4 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c4.collect_codex()

            expected_sessions = {
                'agent="codex",branch="feat/resume-consistency",phase="implement",repo="nuage-cluster"': 1,
                'agent="codex",branch="feat/resume-consistency",phase="fix",repo="nuage-cluster"': 2,
            }
            self.assertEqual(c4.state["counters"]["sessions"], expected_sessions)

            batch_state = os.path.join(self.test_dir, "batch-state.json")
            c_batch = MetricsCollector(
                state_file=batch_state, vm_url="http://localhost:8427", dry_run=True, rates_file=_repo_rates_path()
            )
            c_batch.collect_codex()
            self.assertEqual(c_batch.state["counters"]["sessions"], expected_sessions)

    def test_new_codex_models_collection_and_costs(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-new-codex")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/new-codex\n")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "11", "20")
        os.makedirs(codex_dir, exist_ok=True)
        jsonl_path = os.path.join(codex_dir, "rollout-new-codex.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {
                    "cwd": ws_dir,
                    "source": "exec",
                    "originator": "codex_exec",
                    "git": {"branch": "bot-wa-wa/new-codex"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6.2-astra"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。"}],
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-62-astra-1",
                    "usage": {
                        "input_tokens": 300_000,
                        "cached_input_tokens": 200_000,
                        "output_tokens": 25_000,
                    },
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6.2-sol"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-62-sol-1",
                    "usage": {
                        "input_tokens": 200_000,
                        "cached_input_tokens": 100_000,
                        "output_tokens": 20_000,
                    },
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "codex" in p else []):
            with mock.patch.object(collector, "warn", wraps=collector.warn) as mock_warn:
                collector.collect_codex()
                mock_warn.assert_not_called()

        self.assertFalse(collector.has_errors)
        costs = collector.state["counters"]["cost_usd"]
        astra_key = 'agent="codex",branch="bot-wa-wa/new-codex",model="gpt-6-2-astra",phase="implement",repo="nuage-cluster",task="bot-wa-wa/new-codex"'
        sol_key = 'agent="codex",branch="bot-wa-wa/new-codex",model="gpt-6-2-sol",phase="implement",repo="nuage-cluster",task="bot-wa-wa/new-codex"'
        self.assertAlmostEqual(costs[astra_key], 1.88, places=8)
        self.assertAlmostEqual(costs[sol_key], 0.41, places=8)

    def test_gpt_6_3_astra_collection_and_cost(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-gpt-6-3")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/feat/codex-gpt-6-3-astra\n")

        codex_dir = os.path.join(self.test_dir, "codex", "sessions", "2026", "12", "15")
        os.makedirs(codex_dir, exist_ok=True)
        jsonl_path = os.path.join(codex_dir, "rollout-gpt-6-3.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "session_meta",
                "payload": {
                    "cwd": ws_dir,
                    "source": "exec",
                    "originator": "codex_exec",
                    "git": {"branch": "feat/codex-gpt-6-3-astra"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-6.3-astra"},
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。"}],
                },
            }) + "\n")
            f.write(json.dumps({
                "type": "token_usage_record",
                "payload": {
                    "response_id": "resp-63-astra-1",
                    "usage": {
                        "input_tokens": 300_000,
                        "cached_input_tokens": 200_000,
                        "output_tokens": 25_000,
                    },
                },
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [jsonl_path] if "codex" in p else []):
            with mock.patch.object(collector, "warn", wraps=collector.warn) as mock_warn:
                collector.collect_codex()
                mock_warn.assert_not_called()

        self.assertFalse(collector.has_errors)
        tokens = collector.state["counters"]["tokens"]
        costs = collector.state["counters"]["cost_usd"]
        astra_key = 'agent="codex",branch="feat/codex-gpt-6-3-astra",model="gpt-6-3-astra",phase="implement",repo="nuage-cluster",task="feat/codex-gpt-6-3-astra"'
        self.assertEqual(tokens[f'{astra_key},type="input"'], 100_000)
        self.assertEqual(tokens[f'{astra_key},type="cache_read"'], 200_000)
        self.assertEqual(tokens[f'{astra_key},type="output"'], 25_000)
        self.assertAlmostEqual(costs[astra_key], 1.88, places=8)


if __name__ == "__main__":
    unittest.main()
