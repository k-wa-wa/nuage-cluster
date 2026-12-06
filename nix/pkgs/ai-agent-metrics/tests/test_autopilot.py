"""autopilot コレクタの単体テスト"""

import glob
import os
import shutil
import tempfile
import unittest
from unittest import mock

from ai_agent_metrics import MetricsCollector


class TestAutopilotCollector(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_autopilot_runs_collection(self):
        auto_dir_done = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-done", ".autopilot")
        os.makedirs(auto_dir_done, exist_ok=True)
        with open(os.path.join(auto_dir_done, "status"), "w", encoding="utf-8") as f:
            f.write("done\n")
        with open(os.path.join(auto_dir_done, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start impl=claude level=high reviewers=agy base=abcdef from=implement\n[10:05:00] PR #57\n")
        with open(os.path.join(auto_dir_done, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 完了したタスクのタイトル\n")
        git_done = os.path.join(os.path.dirname(auto_dir_done), ".git")
        os.makedirs(git_done, exist_ok=True)
        with open(os.path.join(git_done, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/ws-done-branch\n")

        auto_dir_failed = os.path.join(self.test_dir, "workspaces", "pechka", "ws-failed", ".autopilot")
        os.makedirs(auto_dir_failed, exist_ok=True)
        with open(os.path.join(auto_dir_failed, "status"), "w", encoding="utf-8") as f:
            f.write("failed: test execution timed out\n")
        with open(os.path.join(auto_dir_failed, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start impl=agy level=medium reviewers=claude base=123456\n")
        with open(os.path.join(auto_dir_failed, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 失敗したタスク\n")

        auto_dir_human = os.path.join(self.test_dir, "workspaces", "nuage-autopilot5", "ws-human", ".autopilot")
        os.makedirs(auto_dir_human, exist_ok=True)
        with open(os.path.join(auto_dir_human, "status"), "w", encoding="utf-8") as f:
            f.write("needs-human: merge conflicts require user intervention\n")
        with open(os.path.join(auto_dir_human, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start impl=claude level=low\n")
        with open(os.path.join(auto_dir_human, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 人間の判断が必要なタスク\n")

        auto_dir_running = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-running", ".autopilot")
        os.makedirs(auto_dir_running, exist_ok=True)
        with open(os.path.join(auto_dir_running, "status"), "w", encoding="utf-8") as f:
            f.write("fixing (round 2)\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={},
        )

        all_dirs = [auto_dir_done, auto_dir_failed, auto_dir_human, auto_dir_running]
        orig_exists = os.path.exists
        with (
            mock.patch.object(glob, "glob", side_effect=lambda p: all_dirs if "autopilot" in p else []),
            mock.patch("os.path.exists", side_effect=lambda p: True if p == "/home/nixos/orca/workspaces" else orig_exists(p)),
        ):
            collector.collect_autopilot_runs()

        runs = collector.state["counters"]["autopilot_runs"]
        expected_done = 'branch="bot-wa-wa/ws-done-branch",impl="claude",level="high",pr="57",repo="nuage-cluster",result="done",task="完了したタスクのタイトル"'
        self.assertEqual(runs.get(expected_done), 1)

        expected_failed = 'branch="unknown",impl="agy",level="medium",pr="none",repo="pechka",result="failed",task="失敗したタスク"'
        self.assertEqual(runs.get(expected_failed), 1)

        expected_human = 'branch="unknown",impl="claude",level="low",pr="none",repo="nuage-autopilot5",result="needs-human",task="人間の判断が必要なタスク"'
        self.assertEqual(runs.get(expected_human), 1)

        self.assertEqual(len(runs), 3)

    def test_autopilot_run_latest_start(self):
        auto_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-multi-start", ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        with open(os.path.join(auto_dir, "status"), "w", encoding="utf-8") as f:
            f.write("done\n")
        with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start impl=claude level=standard reviewers=agy\n")
            f.write("[10:05:00] retry\n")
            f.write("[10:10:00] start impl=agy level=high reviewers=claude\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={},
        )

        orig_exists = os.path.exists
        with (
            mock.patch.object(glob, "glob", side_effect=lambda p: [auto_dir] if "autopilot" in p else []),
            mock.patch("os.path.exists", side_effect=lambda p: True if p == "/home/nixos/orca/workspaces" else orig_exists(p)),
        ):
            collector.collect_autopilot_runs()

        runs = collector.state["counters"]["autopilot_runs"]
        expected_key = 'branch="unknown",impl="agy",level="high",pr="none",repo="nuage-cluster",result="done",task="unknown"'
        self.assertIn(expected_key, runs)
        self.assertNotIn('impl="claude"', str(runs))

    def test_autopilot_active_running_output(self):
        ws1 = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "feature-active")
        auto1 = os.path.join(ws1, ".autopilot")
        os.makedirs(auto1, exist_ok=True)
        with open(os.path.join(auto1, "run.pid"), "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()}\n")
        with open(os.path.join(auto1, "status"), "w", encoding="utf-8") as f:
            f.write("implementing (agy)\n")
        with open(os.path.join(auto1, "run.log"), "w", encoding="utf-8") as f:
            f.write(
                "[23:51:34] start impl=agy level=high reviewers=claude base=1cfde718 from=implement\n"
                "[23:51:35] == implementing (agy)\n"
                "直前 PR #63 (https://github.com/k-wa-wa/nuage-cluster/pull/63) に追従して実装する。\n"
            )
        with open(os.path.join(auto1, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 自走中ステータスの新設\n\n詳細...")
        git1 = os.path.join(ws1, ".git")
        os.makedirs(git1, exist_ok=True)
        with open(os.path.join(git1, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/feature-ai-agent-active-status\n")

        ws2 = os.path.join(self.test_dir, "workspaces", "nuage-monitoring-stack", "feature-dash")
        auto2 = os.path.join(ws2, ".autopilot")
        os.makedirs(auto2, exist_ok=True)
        with open(os.path.join(auto2, "run.pid"), "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()}\n")
        with open(os.path.join(auto2, "status"), "w", encoding="utf-8") as f:
            f.write("waiting CI (round 1)\n")
        with open(os.path.join(auto2, "run.log"), "w", encoding="utf-8") as f:
            f.write(
                "[10:00:00] start impl=claude:claude-opus-5-5@high level=standard reviewers=agy base=abcdef12\n"
                "[10:05:00] PR #64\n"
            )
        with open(os.path.join(auto2, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# ダッシュボード更新\n")
        git2 = os.path.join(ws2, ".git")
        os.makedirs(git2, exist_ok=True)
        with open(os.path.join(git2, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/feature-dash\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={},
        )

        orig_exists = os.path.exists
        with (
            mock.patch.object(glob, "glob", side_effect=lambda p: [auto1, auto2] if "autopilot" in p else []),
            mock.patch("os.path.exists", side_effect=lambda p: True if p == "/home/nixos/orca/workspaces" else orig_exists(p)),
        ):
            collector.collect_autopilot_runs()

        expected_key1 = (
            'branch="bot-wa-wa/feature-ai-agent-active-status",impl="agy",level="high",'
            'phase="implementing",pr="unknown",repo="nuage-cluster",task="自走中ステータスの新設"'
        )
        expected_key2 = (
            'branch="bot-wa-wa/feature-dash",impl="claude",level="standard",'
            'phase="waiting_ci",pr="64",repo="nuage-monitoring-stack",task="ダッシュボード更新"'
        )
        self.assertEqual(collector.active_autopilots.get(expected_key1), 1)
        self.assertEqual(collector.active_autopilots.get(expected_key2), 1)
        self.assertEqual(len(collector.active_autopilots), 2)
        self.assertEqual(len(collector.state["counters"]["autopilot_runs"]), 0)

        payload = collector.generate_prometheus_payload()
        self.assertIn(
            "# HELP nuage_ai_agent_autopilot_active Whether an autopilot task is currently running (1 for running)",
            payload,
        )
        self.assertIn("# TYPE nuage_ai_agent_autopilot_active gauge", payload)
        self.assertIn(f"nuage_ai_agent_autopilot_active{{{expected_key1}}} 1", payload)
        self.assertIn(f"nuage_ai_agent_autopilot_active{{{expected_key2}}} 1", payload)

    def test_autopilot_active_not_emitted_when_dead_or_completed(self):
        auto_dead = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-dead", ".autopilot")
        os.makedirs(auto_dead, exist_ok=True)
        with open(os.path.join(auto_dead, "run.pid"), "w", encoding="utf-8") as f:
            f.write("999999\n")
        with open(os.path.join(auto_dead, "status"), "w", encoding="utf-8") as f:
            f.write("reviewing (round 1: claude)\n")
        with open(os.path.join(auto_dead, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start impl=claude level=high\n")

        auto_nopid = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-nopid", ".autopilot")
        os.makedirs(auto_nopid, exist_ok=True)
        with open(os.path.join(auto_nopid, "status"), "w", encoding="utf-8") as f:
            f.write("fixing (round 2)\n")

        terminal_dirs = []
        for idx, st in enumerate([
            "done",
            "needs-human: 修正ループが上限に達した",
            "failed: 実装担当が異常終了した",
            "stopped: 人間が停止した",
        ]):
            d = os.path.join(self.test_dir, "workspaces", "nuage-cluster", f"ws-term-{idx}", ".autopilot")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "run.pid"), "w", encoding="utf-8") as f:
                f.write(f"{os.getpid()}\n")
            with open(os.path.join(d, "status"), "w", encoding="utf-8") as f:
                f.write(f"{st}\n")
            with open(os.path.join(d, "run.log"), "w", encoding="utf-8") as f:
                f.write("[10:00:00] start impl=agy level=high\n")
            terminal_dirs.append(d)

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={},
        )

        all_dirs = [auto_dead, auto_nopid] + terminal_dirs
        orig_exists = os.path.exists

        with (
            mock.patch.object(glob, "glob", side_effect=lambda p: all_dirs if "autopilot" in p else []),
            mock.patch("os.path.exists", side_effect=lambda p: True if p == "/home/nixos/orca/workspaces" else orig_exists(p)),
            mock.patch("ai_agent_metrics.context.is_pid_running", side_effect=lambda pid: pid == os.getpid()),
        ):
            collector.collect_autopilot_runs()

        self.assertEqual(collector.active_autopilots, {})
        payload = collector.generate_prometheus_payload()
        self.assertNotIn("nuage_ai_agent_autopilot_active", payload)

        runs = collector.state["counters"]["autopilot_runs"]
        self.assertEqual(sum(runs.values()), 3)

    def test_autopilot_active_disappears_after_task_completes(self):
        ws = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-transition")
        auto_dir = os.path.join(ws, ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        pid_file = os.path.join(auto_dir, "run.pid")
        status_file = os.path.join(auto_dir, "status")
        with open(pid_file, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()}\n")
        with open(status_file, "w", encoding="utf-8") as f:
            f.write("summarizing\n")
        with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start impl=claude level=high\n[10:10:00] PR #70\n")
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 遷移テスト用タスク\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={},
        )

        orig_exists = os.path.exists
        with (
            mock.patch.object(glob, "glob", side_effect=lambda p: [auto_dir] if "autopilot" in p else []),
            mock.patch("os.path.exists", side_effect=lambda p: True if p == "/home/nixos/orca/workspaces" else orig_exists(p)),
        ):
            collector.collect_autopilot_runs()
            payload1 = collector.generate_prometheus_payload()
            self.assertIn("nuage_ai_agent_autopilot_active{", payload1)
            self.assertIn('phase="summarizing"', payload1)
            self.assertIn('pr="70"', payload1)
            self.assertNotIn("nuage_ai_agent_autopilot_runs_total", payload1)

            os.remove(pid_file)
            with open(status_file, "w", encoding="utf-8") as f:
                f.write("done\n")

            collector.collect_autopilot_runs()
            payload2 = collector.generate_prometheus_payload()
            self.assertNotIn("nuage_ai_agent_autopilot_active", payload2)
            self.assertIn("nuage_ai_agent_autopilot_runs_total{", payload2)

    def test_autopilot_reused_workspace_pr_and_impl_compat(self):
        ws = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "feature-reused")
        auto_dir = os.path.join(ws, ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        git_dir = os.path.join(ws, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/feature-second-task\n")

        pid_file = os.path.join(auto_dir, "run.pid")
        status_file = os.path.join(auto_dir, "status")
        run_log_file = os.path.join(auto_dir, "run.log")
        result_file = os.path.join(auto_dir, "result.md")

        with open(pid_file, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()}\n")
        with open(status_file, "w", encoding="utf-8") as f:
            f.write("implementing (claude)\n")
        with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
            f.write("# 2回目のタスク\n")
        with open(run_log_file, "w", encoding="utf-8") as f:
            f.write(
                "[23:27:23] start impl=agy level=high reviewers=claude base=13e10339 from=implement\n"
                "- PR: https://github.com/k-wa-wa/nuage-cluster/pull/60\n"
                "[23:42:28] PR #60\n"
                "[00:29:32] == done\n"
                "[00:14:24] start impl=claude:claude-opus-5-5@high level=standard reviewers=agy base=1cfde718 from=implement\n"
                "[00:14:24] == implementing (claude)\n"
            )

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates={},
        )

        orig_exists = os.path.exists
        with (
            mock.patch.object(glob, "glob", side_effect=lambda p: [auto_dir] if "autopilot" in p else []),
            mock.patch("os.path.exists", side_effect=lambda p: True if p == "/home/nixos/orca/workspaces" else orig_exists(p)),
        ):
            collector.collect_autopilot_runs()
            expected_active_key = (
                'branch="bot-wa-wa/feature-second-task",impl="claude",level="standard",'
                'phase="implementing",pr="unknown",repo="nuage-cluster",task="2回目のタスク"'
            )
            self.assertEqual(collector.active_autopilots, {expected_active_key: 1})

            os.remove(pid_file)
            with open(status_file, "w", encoding="utf-8") as f:
                f.write("failed: 実装担当が異常終了した\n")
            with open(result_file, "w", encoding="utf-8") as f:
                f.write("要約は書かれなかった。結果: failed: 実装担当が異常終了した\n詳細は .autopilot/run.log を読むこと。\n")

            collector.collect_autopilot_runs()
            self.assertEqual(collector.active_autopilots, {})
            runs = collector.state["counters"]["autopilot_runs"]
            expected_run_key = (
                'branch="bot-wa-wa/feature-second-task",impl="claude-claude-opus-5-5-high",level="standard",'
                'pr="none",repo="nuage-cluster",result="failed",task="2回目のタスク"'
            )
            self.assertEqual(runs, {expected_run_key: 1})


if __name__ == "__main__":
    unittest.main()
