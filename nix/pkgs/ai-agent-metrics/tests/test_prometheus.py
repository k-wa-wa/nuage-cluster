"""prometheus モジュールの単体テスト"""

import datetime
import glob
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock
import urllib.error

from ai_agent_metrics import MetricsCollector

PROM_RATES = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_creation": 5.0},
    "gemini-3.8-flash": [
        {"from": None, "until": datetime.date(2026, 12, 31), "rates": {"input": 0.75, "output": 3.75, "cache_read": 0.075}},
        {"from": datetime.date(2027, 1, 1), "until": None, "rates": {"input": 1.50, "output": 7.50, "cache_read": 0.15}},
    ],
}


class TestPrometheus(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_generate_prometheus_payload(self):
        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=PROM_RATES,
        )
        collector.state["counters"]["tokens"] = {
            'agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="日本語タスク名",type="input"': 100,
        }
        collector.state["counters"]["sessions"] = {
            'agent="claude",branch="main",phase="implement",repo="nuage-cluster"': 1,
        }

        payload = collector.generate_prometheus_payload()
        self.assertIn("# TYPE nuage_ai_agent_tokens_total counter", payload)
        self.assertIn(
            'nuage_ai_agent_tokens_total{agent="claude",branch="main",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="日本語タスク名",type="input"} 100',
            payload,
        )
        self.assertIn("# TYPE nuage_ai_agent_sessions_total counter", payload)
        self.assertIn('nuage_ai_agent_sessions_total{agent="claude",branch="main",phase="implement",repo="nuage-cluster"} 1', payload)

    def test_send_failure_does_not_save_state(self):
        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=False,
            rates=PROM_RATES,
        )
        collector.state["counters"]["tokens"]["test_token"] = 100
        collector.send_to_victoriametrics = mock.MagicMock(side_effect=RuntimeError("connection refused"))

        with (
            mock.patch.object(glob, "glob", return_value=[]),
            mock.patch("os.path.exists", side_effect=lambda p: p == self.state_file),
            mock.patch.object(Path, "exists", return_value=False),
        ):
            with self.assertRaises(RuntimeError):
                collector.run()

        self.assertFalse(os.path.exists(self.state_file))

    def test_send_to_victoriametrics_http_error(self):
        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=False,
            rates=PROM_RATES,
        )

        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.HTTPError(
                url="http://localhost:8427/api/v1/import/prometheus",
                code=403,
                msg="Forbidden",
                hdrs={},
                fp=BytesIO(b"unauthorized route"),
            ),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                collector.send_to_victoriametrics("test_payload 1")
            self.assertIn("HTTP エラー (403)", str(ctx.exception))

        mock_resp = mock.MagicMock()
        mock_resp.status = 302
        mock_resp.__enter__.return_value = mock_resp
        with mock.patch("urllib.request.urlopen", return_value=mock_resp):
            with self.assertRaises(RuntimeError) as ctx:
                collector.send_to_victoriametrics("test_payload 1")
            self.assertIn("予期しないステータスコード: HTTP 302", str(ctx.exception))

    def test_cost_calculation_and_prometheus_output(self):
        project_dir = os.path.join(self.test_dir, "projects", "-home-nixos-orca-workspaces-nuage-cluster-test")
        os.makedirs(project_dir, exist_ok=True)
        jsonl_path = os.path.join(project_dir, "session-cost.jsonl")

        with open(jsonl_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "queue-operation",
                "content": "あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。",
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant",
                "entrypoint": "sdk-cli",
                "cwd": "/home/nixos/orca/workspaces/nuage-cluster/test",
                "gitBranch": "bot-wa-wa/cost-branch",
                "message": {
                    "id": "msg-cost-1",
                    "model": "claude-opus-5-5",
                    "usage": {
                        "input_tokens": 100_000,
                        "output_tokens": 20_000,
                        "cache_read_input_tokens": 200_000,
                        "cache_creation_input_tokens": 40_000,
                        "output_tokens_details": {
                            "thinking_tokens": 5_000,
                        },
                    },
                },
            }) + "\n")

        brain_dir = os.path.join(self.test_dir, "brain", "conv-cost", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")
        with open(transcript_path, "w", encoding="utf-8") as f:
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
                "input_tokens": 500_000,
                "output_tokens": 100_000,
                "cache_read_tokens": 400_000,
                "content": "レビュー完了",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates=PROM_RATES,
        )
        collector.state["cid_to_meta"]["conv-cost"] = {
            "repo": "nuage-cluster",
            "branch": "bot-wa-wa/cost-branch",
            "worktree": "/home/nixos/orca/workspaces/nuage-cluster/test",
        }

        def mock_glob(p):
            if "claude" in p:
                return [jsonl_path]
            if "antigravity" in p:
                return [transcript_path]
            return []

        with mock.patch.object(glob, "glob", side_effect=mock_glob):
            collector.collect_claude()
            collector.collect_antigravity()

        costs = collector.state["counters"]["cost_usd"]
        claude_cost_key = 'agent="claude",branch="bot-wa-wa/cost-branch",model="claude-opus-5-5",phase="implement",repo="nuage-cluster",task="bot-wa-wa/cost-branch"'
        agy_cost_key = 'agent="agy",branch="bot-wa-wa/cost-branch",model="gemini-3-8-flash-high",phase="review",repo="nuage-cluster",task="bot-wa-wa/cost-branch"'

        self.assertAlmostEqual(costs[claude_cost_key], 1.04, places=8)
        self.assertAlmostEqual(costs[agy_cost_key], 0.78, places=8)

        payload = collector.generate_prometheus_payload()
        self.assertIn("# HELP nuage_ai_agent_cost_usd_total Total cost in USD used by AI agents", payload)
        self.assertIn("# TYPE nuage_ai_agent_cost_usd_total counter", payload)
        self.assertIn(f"nuage_ai_agent_cost_usd_total{{{claude_cost_key}}} 1.04", payload)
        self.assertIn(f"nuage_ai_agent_cost_usd_total{{{agy_cost_key}}} 0.78", payload)


if __name__ == "__main__":
    unittest.main()
