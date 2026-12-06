"""context モジュールの単体テスト"""

from contextlib import closing
import os
import sqlite3
import tempfile
import unittest

from ai_agent_metrics.context import (
    _read_run_log_steps,
    detect_phase,
    escape_prometheus_label,
    extract_pr_number,
    extract_task_from_brief,
    get_antigravity_conversation_meta,
    get_git_branch_from_worktree,
    get_phase_from_run_log,
    is_terminal_autopilot_status,
    normalize_autopilot_phase,
    normalize_branch_name,
    normalize_identifier,
    normalize_model_name,
    normalize_repo_name,
    resolve_task_label,
)


class TestContext(unittest.TestCase):
    def test_normalize_identifier(self):
        self.assertEqual(normalize_identifier("Claude-Opus-5.5"), "claude-opus-5-5")
        self.assertEqual(normalize_identifier("Gemini 3.8 Flash"), "gemini-3-8-flash")
        self.assertEqual(normalize_identifier(""), "unknown")
        self.assertEqual(normalize_identifier(None), "unknown")

    def test_normalize_branch_name(self):
        self.assertEqual(normalize_branch_name("refs/heads/bot-wa-wa/bobtail"), "bot-wa-wa/bobtail")
        self.assertEqual(normalize_branch_name("feature/ai-agent-metrics"), "feature/ai-agent-metrics")
        self.assertEqual(normalize_branch_name("feature/foo-tmp"), "feature/foo-tmp")
        self.assertEqual(normalize_branch_name("tmp"), "tmp")
        self.assertEqual(normalize_branch_name("/tmp"), "tmp")
        self.assertEqual(normalize_branch_name("HEAD"), "unknown")
        self.assertEqual(normalize_branch_name("invalid@branch#name"), "invalid-branch-name")
        self.assertEqual(normalize_branch_name(""), "unknown")
        self.assertEqual(normalize_branch_name(None), "unknown")

    def test_normalize_repo_name(self):
        self.assertEqual(
            normalize_repo_name("/home/nixos/orca/workspaces/nuage-cluster/feature-x"),
            "nuage-cluster",
        )
        self.assertEqual(
            normalize_repo_name("-home-nixos-orca-workspaces-nuage-cluster-anthias"),
            "nuage-cluster",
        )
        self.assertEqual(
            normalize_repo_name("-home-nixos-orca-workspaces-pechka-ui-guardrails"),
            "pechka",
        )
        self.assertEqual(
            normalize_repo_name("/home/nixos/.claude/projects/-tmp/xxx.jsonl"),
            "tmp",
        )
        self.assertEqual(
            normalize_repo_name("/home/nixos/orca/workspaces/nuage-workspace/main"),
            "nuage-workspace",
        )
        self.assertEqual(
            normalize_repo_name("-home-nixos-orca-workspaces-nuage-workspace-feature"),
            "nuage-workspace",
        )
        self.assertEqual(
            normalize_repo_name("file:///home/nixos/orca/workspaces/pechka/lanternfish"),
            "pechka",
        )
        self.assertEqual(
            normalize_repo_name("file:///tmp"),
            "tmp",
        )
        self.assertEqual(normalize_repo_name(""), "unknown")

    def test_normalize_model_name(self):
        self.assertEqual(
            normalize_model_name("Gemini 3.8 Flash (High)"),
            "gemini-3-8-flash-high",
        )
        self.assertEqual(
            normalize_model_name("Claude Opus 5.5 (Low)"),
            "claude-opus-5-5-low",
        )
        self.assertEqual(
            normalize_model_name("claude-opus-5-5"),
            "claude-opus-5-5",
        )
        self.assertEqual(normalize_model_name(""), "unknown")

    def test_extract_task_from_brief(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            auto_dir = os.path.join(tmp_dir, ".autopilot")
            os.makedirs(auto_dir, exist_ok=True)
            brief_file = os.path.join(auto_dir, "brief.md")
            with open(brief_file, "w", encoding="utf-8") as f:
                f.write('# メトリクス抽出機能の「拡張」と"検証"\n\n本文...')

            task = extract_task_from_brief(tmp_dir)
            self.assertEqual(task, 'メトリクス抽出機能の「拡張」と\\"検証\\"')
            self.assertEqual(extract_task_from_brief("/nonexistent/path"), "unknown")

    def test_resolve_task_label_and_escaping(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            auto_dir = os.path.join(tmp_dir, ".autopilot")
            os.makedirs(auto_dir, exist_ok=True)
            brief_file = os.path.join(auto_dir, "brief.md")
            with open(brief_file, "w", encoding="utf-8") as f:
                f.write('# 日本語タスク名 "引用" と \\パス\\ 連携\n\n本文\n')
            brief_task = extract_task_from_brief(tmp_dir)

            self.assertEqual(
                resolve_task_label(phase="portal", branch="bot-wa-wa/feat", brief_task=brief_task),
                "portal",
            )
            self.assertEqual(
                resolve_task_label(phase="implement", branch="bot-wa-wa/feat", brief_task=brief_task),
                '日本語タスク名 \\"引用\\" と \\\\パス\\\\ 連携',
            )
            self.assertEqual(
                resolve_task_label(phase="implement", branch="bot-wa-wa/fallback-branch", brief_task="unknown"),
                "bot-wa-wa/fallback-branch",
            )
            self.assertEqual(
                resolve_task_label(phase="review", branch="unknown", brief_task="unknown"),
                "unknown",
            )
            self.assertEqual(
                resolve_task_label(phase="review", branch="", brief_task=""),
                "unknown",
            )
            self.assertEqual(
                escape_prometheus_label('タスク\n改行\tタブ"クォート"\\バックスラッシュ'),
                'タスク 改行 タブ\\"クォート\\"\\\\バックスラッシュ',
            )

    def test_extract_pr_number(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            auto_dir = os.path.join(tmp_dir, ".autopilot")
            os.makedirs(auto_dir, exist_ok=True)

            with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
                f.write("[10:00:00] PR #57\n[10:05:00] == done\n")
            self.assertEqual(extract_pr_number(tmp_dir), "57")

            with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
                f.write(
                    "[10:00:00] start impl=agy level=high reviewers=claude base=abcdef from=implement\n"
                    "[10:05:00] PR #64\n"
                    "[10:10:00] == fixing (round 1)\n"
                    "直前 PR #63 (https://github.com/k-wa-wa/nuage-cluster/pull/63) の仕様に合わせて修正した。\n"
                )
            self.assertEqual(extract_pr_number(tmp_dir, repo="nuage-cluster"), "64")

            os.remove(os.path.join(auto_dir, "run.log"))
            with open(os.path.join(auto_dir, "result.md"), "w", encoding="utf-8") as f:
                f.write("PR: https://github.com/k-wa-wa/nuage-cluster/pull/123\n")
            self.assertEqual(extract_pr_number(tmp_dir), "123")

            with open(os.path.join(auto_dir, "result.md"), "w", encoding="utf-8") as f:
                f.write(
                    "PR: https://github.com/k-wa-wa/nuage-cluster/pull/123\n"
                    "後作業: https://github.com/k-wa-wa/nuage-monitoring-stack/pull/999\n"
                )
            self.assertEqual(extract_pr_number(tmp_dir, repo="nuage-cluster"), "123")

            os.remove(os.path.join(auto_dir, "result.md"))
            with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
                f.write(
                    "[23:27:23] start impl=agy level=high reviewers=claude base=13e10339 from=implement\n"
                    "- PR: https://github.com/k-wa-wa/nuage-cluster/pull/60\n"
                    "[23:42:28] PR #60\n"
                    "[00:29:32] == needs-human: 修正ループが上限に達した\n"
                    "[00:14:24] start impl=agy level=high reviewers=claude base=1cfde718 from=implement\n"
                    "[00:14:24] == implementing (agy)\n"
                )
            self.assertEqual(extract_pr_number(tmp_dir, repo="nuage-cluster", default="unknown"), "unknown")
            self.assertEqual(extract_pr_number(tmp_dir, repo="nuage-cluster"), "none")

            with open(os.path.join(auto_dir, "run.log"), "a", encoding="utf-8") as f:
                f.write("[00:20:00] PR #65\n")
            self.assertEqual(extract_pr_number(tmp_dir, repo="nuage-cluster", default="unknown"), "65")

            with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
                f.write(
                    "[10:00:00] start impl=agy level=high reviewers=claude base=abcdef from=implement\n"
                    "[10:00:01] == implementing (agy)\n"
                    "直前 PR #63 (https://github.com/k-wa-wa/nuage-cluster/pull/63) を確認した。\n"
                )
            self.assertEqual(
                extract_pr_number(tmp_dir, repo="nuage-cluster", default="unknown", allow_fallback=False),
                "unknown",
            )
            self.assertEqual(
                extract_pr_number(tmp_dir, repo="nuage-cluster", default="none", allow_fallback=True),
                "63",
            )

            with tempfile.TemporaryDirectory() as empty_dir:
                self.assertEqual(extract_pr_number(empty_dir), "none")

    def test_run_log_steps_prefix_matching(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            auto_dir = os.path.join(tmp_dir, ".autopilot")
            os.makedirs(auto_dir, exist_ok=True)
            log_path = os.path.join(auto_dir, "run.log")

            with open(log_path, "w", encoding="utf-8") as f:
                f.write(
                    "[10:00:00] == implementing (claude)\n"
                    "   - コメント内で `== summarizing` に言及した行\n"
                    "   - `== reviewing` というテキストを含む説明文\n"
                    "   - 本文中の `== gating` への言及\n"
                    "[10:03:00] == gating (round 1: claude)\n"
                    "[10:05:00] == fixing (round 1)\n"
                    "[10:08:00] == gating (round 2: agy)\n"
                )
            _read_run_log_steps.cache_clear()
            steps = _read_run_log_steps(log_path, 1.0)
            self.assertEqual(steps, ["implement", "gate", "fix", "gate"])
            self.assertEqual(get_phase_from_run_log(tmp_dir), "gate")

            with open(log_path, "w", encoding="utf-8") as f:
                f.write(
                    "[10:00:00] start impl=agy level=high reviewers=claude base=aaaa1111 from=implement\n"
                    "[10:01:00] == implementing (agy)\n"
                    "[10:05:00] == gating (round 1: claude)\n"
                    "[10:10:00] == needs-human: ゲート失敗\n"
                    "[11:00:00] start impl=agy level=high reviewers=claude base=aaaa1111 from=spec\n"
                    "[11:00:01] == specifying (agy)\n"
                    "[11:05:00] == spec reviewing (round 1: claude)\n"
                )
            _read_run_log_steps.cache_clear()
            self.assertEqual(_read_run_log_steps(log_path, 2.0), [])
            self.assertEqual(get_phase_from_run_log(tmp_dir), "unknown")

            with open(log_path, "a", encoding="utf-8") as f:
                f.write("[11:10:00] == implementing (agy)\n[11:15:00] == gating (round 1: codex)\n")
            _read_run_log_steps.cache_clear()
            self.assertEqual(_read_run_log_steps(log_path, 3.0), ["implement", "gate"])
            self.assertEqual(get_phase_from_run_log(tmp_dir), "gate")

    def test_detect_phase(self):
        self.assertEqual(
            detect_phase("あなたは自律実行の担当である。.autopilot/brief.md の仕様を実装し、テストがあれば実行して通す。"),
            "implement",
        )
        self.assertEqual(
            detect_phase("あなたはコードレビュアーである。ファイルは一切変更しない。`git diff` をレビューする。"),
            "review",
        )
        self.assertEqual(
            detect_phase(
                "あなたはリポジトリのゲート検証担当である。ファイルは一切変更しない。\n"
                "以下のゲートの手順書に従ってチェックを実際に実行して確かめる。"
            ),
            "gate",
        )
        self.assertEqual(
            detect_phase("ゲートの手順書を読み、対象コマンドを実際に実行して確かめる。"),
            "gate",
        )
        self.assertEqual(
            detect_phase("次のファイルを読み、直すべきものを直す。\n- レビュー結果: .autopilot/review-1-agy.md"),
            "fix",
        )
        self.assertEqual(
            detect_phase(
                "あなたは自律実行の担当である。\n"
                "次のファイルを読み、直すべきものを直す。\n"
                "- ゲートの不合格結果: .autopilot/gate-1-claude.md\n"
                "ゲートの手順書にあるコマンドを実際に実行して確かめる必要はない。"
            ),
            "fix",
        )
        self.assertEqual(
            detect_phase(
                "あなたは自律実行の担当である。\n"
                "次のファイルを読み、直すべきものを直す。\n"
                "- 人間からの追加指示: 指摘の箇所をレビューする（最優先）\n"
                "- レビュー結果: .autopilot/review-2-claude.md\n"
                "レビューの must は原則採用する。"
            ),
            "fix",
        )
        self.assertEqual(
            detect_phase("人間向けの要約を .autopilot/result.md に書く。PR #57 の本文も同じ内容で更新する。"),
            "summarize",
        )
        self.assertEqual(
            detect_phase(
                "あなたは自律実行の担当である。\n"
                ".autopilot/brief.md・decisions.md・gate-src-*.md・review-*.md を元に、"
                "人間向けの要約を .autopilot/result.md に書く。ゲート結果について短くまとめる。"
            ),
            "summarize",
        )
        self.assertEqual(detect_phase("このコードをレビューする計画を立てて"), "unknown")
        self.assertEqual(detect_phase("ゲート結果を確認したい"), "unknown")
        self.assertEqual(detect_phase("gate の仕組みを教えて"), "unknown")
        self.assertEqual(detect_phase("ゲートの手順書だけ読む"), "unknown")
        self.assertEqual(detect_phase("実際に実行して確かめるだけ"), "unknown")
        self.assertEqual(detect_phase("何気ない会話"), "unknown")

    def test_get_git_branch_from_worktree(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_dir = os.path.join(tmp_dir, "repo")
            git_dir = os.path.join(repo_dir, ".git")
            os.makedirs(git_dir, exist_ok=True)
            with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
                f.write("ref: refs/heads/main\n")
            self.assertEqual(get_git_branch_from_worktree(repo_dir), "main")

            main_gitdir = os.path.join(tmp_dir, "main-git", "worktrees", "wt-1")
            os.makedirs(main_gitdir, exist_ok=True)
            with open(os.path.join(main_gitdir, "HEAD"), "w", encoding="utf-8") as f:
                f.write("ref: refs/heads/bot-wa-wa/feature-test\n")

            wt_dir = os.path.join(tmp_dir, "wt-dir")
            os.makedirs(wt_dir, exist_ok=True)
            with open(os.path.join(wt_dir, ".git"), "w", encoding="utf-8") as f:
                f.write(f"gitdir: {main_gitdir}\n")

            self.assertEqual(get_git_branch_from_worktree(wt_dir), "bot-wa-wa/feature-test")

            self.assertEqual(get_git_branch_from_worktree("/tmp"), "tmp")
            self.assertEqual(get_git_branch_from_worktree("/home/nixos/.claude/projects/-tmp/session.jsonl"), "tmp")

    def test_normalize_autopilot_phase_and_terminal_status(self):
        self.assertEqual(normalize_autopilot_phase("implementing (agy)"), "implementing")
        self.assertEqual(normalize_autopilot_phase("implementing (claude)\n"), "implementing")
        self.assertEqual(normalize_autopilot_phase("waiting CI (round 1)"), "waiting_ci")
        self.assertEqual(normalize_autopilot_phase("waiting CI (round 2)"), "waiting_ci")
        self.assertEqual(normalize_autopilot_phase("reviewing (round 1: claude)"), "reviewing")
        self.assertEqual(normalize_autopilot_phase("reviewing (round 2: agy, copilot)"), "reviewing")
        self.assertEqual(normalize_autopilot_phase("fixing (round 2)"), "fixing")
        self.assertEqual(normalize_autopilot_phase("gating (round 1: claude)"), "gating")
        self.assertEqual(normalize_autopilot_phase("summarizing"), "summarizing")

        for terminal in (
            "done",
            "done\n",
            "failed: 実装担当が異常終了した",
            "needs-human: 修正ループが上限（3 回）に達した",
            "stopped: 人間が停止した",
            "",
            "\n",
            "-",
        ):
            self.assertTrue(is_terminal_autopilot_status(terminal), f"should be terminal: {terminal!r}")
            self.assertEqual(normalize_autopilot_phase(terminal), "unknown")

        for active in (
            "implementing (agy)",
            "waiting CI (round 1)",
            "reviewing (round 1: claude)",
            "fixing (round 2)",
            "gating (round 1: claude)",
            "summarizing",
        ):
            self.assertFalse(is_terminal_autopilot_status(active), f"should be active: {active!r}")

    def test_antigravity_conversation_repo_from_db(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = os.path.join(tmp_dir, "conversation_summaries.db")
            wt_dir = os.path.join(tmp_dir, "workspaces", "nuage-cluster", "my-branch")
            git_dir = os.path.join(wt_dir, ".git")
            os.makedirs(git_dir, exist_ok=True)
            with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
                f.write("ref: refs/heads/my-feature-branch\n")

            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, workspace_uris TEXT)")
                conn.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?)",
                    ("cid-test-1", f'["file://{wt_dir}"]'),
                )
                conn.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?)",
                    ("cid-test-2", '["file:///tmp"]'),
                )
                conn.commit()

            orig_expanduser = os.path.expanduser
            os.path.expanduser = lambda p: db_path if "conversation_summaries.db" in p else orig_expanduser(p)
            try:
                repo1, branch1, ws1 = get_antigravity_conversation_meta("cid-test-1")
                self.assertEqual(repo1, "nuage-cluster")
                self.assertEqual(branch1, "my-feature-branch")
                self.assertEqual(ws1, wt_dir)

                repo2, branch2, _ = get_antigravity_conversation_meta("cid-test-2")
                self.assertEqual(repo2, "tmp")
                self.assertEqual(branch2, "tmp")

                repo_unknown, branch_unknown, _ = get_antigravity_conversation_meta("nonexistent")
                self.assertEqual(repo_unknown, "unknown")
                self.assertEqual(branch_unknown, "unknown")

                partial_cache = {
                    "cid-test-1": {"repo": "nuage-cluster", "branch": "unknown", "worktree": ""},
                }
                self.assertEqual(
                    get_antigravity_conversation_meta("cid-test-1", partial_cache),
                    ("nuage-cluster", "my-feature-branch", wt_dir),
                )

                partial_path_cache = {
                    "cid-test-1": {"repo": "tmp", "branch": "unknown", "worktree": "/nonexistent/partial/ws"},
                }
                self.assertEqual(
                    get_antigravity_conversation_meta("cid-test-1", partial_path_cache),
                    ("nuage-cluster", "my-feature-branch", wt_dir),
                )

                complete_cache = {
                    "cid-test-1": {"repo": "nuage-cluster", "branch": "pinned-branch", "worktree": "/pinned/ws"},
                }
                self.assertEqual(
                    get_antigravity_conversation_meta("cid-test-1", complete_cache),
                    ("nuage-cluster", "pinned-branch", "/pinned/ws"),
                )
            finally:
                os.path.expanduser = orig_expanduser


if __name__ == "__main__":
    unittest.main()
