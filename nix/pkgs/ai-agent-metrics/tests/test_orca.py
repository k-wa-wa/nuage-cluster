"""Orca コレクタの単体テスト"""

import builtins
import json
import os
import shutil
import tempfile
import unittest

from ai_agent_metrics import MetricsCollector


class TestOrcaCollector(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_orca_stats_portal_context(self):
        auto_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "feature-x", ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        wt_path = os.path.dirname(auto_dir)
        git_dir = os.path.join(wt_path, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/feature-x-branch\n")

        orca_stats_file = os.path.join(self.test_dir, "orca-stats.json")
        last_status_file = os.path.join(self.test_dir, "last-status.json")

        sk = "test-tab:test-pane"

        with open(last_status_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "version": 2,
                "entries": {
                    sk: {
                        "paneKey": sk,
                        "source": "claude",
                        "worktreeId": f"uuid::{wt_path}",
                    }
                },
            }))

        with open(orca_stats_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "schemaVersion": 1,
                "events": [
                    {
                        "type": "agent_start",
                        "at": 1000,
                        "worktreeId": f"uuid::{wt_path}",
                        "meta": {"sessionKey": sk},
                    },
                    {
                        "type": "agent_stop",
                        "at": 2000,
                        "meta": {"sessionKey": sk, "durationMs": 50000},
                    },
                ],
            }))

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={},
        )

        orig_exists = os.path.exists

        def mock_exists(p):
            if p.endswith("orca-stats.json") or p.endswith("last-status.json"):
                return True
            return orig_exists(p)

        orig_open = builtins.open

        def mock_open(p, *args, **kwargs):
            if str(p).endswith("orca-stats.json"):
                return orig_open(orca_stats_file, *args, **kwargs)
            if str(p).endswith("last-status.json"):
                return orig_open(last_status_file, *args, **kwargs)
            return orig_open(p, *args, **kwargs)

        os.path.exists = mock_exists
        builtins.open = mock_open
        try:
            collector.collect_orca_stats()
        finally:
            os.path.exists = orig_exists
            builtins.open = orig_open

        duration = collector.state["counters"]["duration"]
        expected_key = 'agent="claude",branch="feature-x-branch",phase="portal",repo="nuage-cluster"'
        self.assertIn(expected_key, duration)
        self.assertEqual(duration[expected_key], 50.0)


if __name__ == "__main__":
    unittest.main()
