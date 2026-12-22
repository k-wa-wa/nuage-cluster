"""Antigravity コレクタの単体テスト"""

from contextlib import closing
import glob
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from ai_agent_metrics import MetricsCollector


def _repo_rates_path() -> str:
    return os.environ.get("AI_METRICS_REPO_RATES") or str(
        Path(__file__).resolve().parents[3] / "hosts" / "atelier" / "rates.yaml"
    )


class TestAntigravityCollector(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_antigravity_collection(self):
        brain_dir = os.path.join(self.test_dir, "brain", "conv-1", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        wt_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "feat")
        git_dir = os.path.join(wt_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/feat-branch\n")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたは自律実行の担当である。</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 3.8 Flash (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 1200,
                "output_tokens": 80,
                "cache_read_tokens": 500,
                "content": f"ワークスペース {wt_dir} で作業する。",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )

        with mock.patch.object(glob, "glob", side_effect=lambda p: [transcript_path] if "antigravity" in p else []):
            collector.collect_antigravity()

        counters = collector.state["counters"]
        tokens = counters["tokens"]
        sessions = counters["sessions"]

        expected_key = 'agent="agy",branch="bot-wa-wa/feat-branch",model="gemini-3-8-flash-high",phase="implement",repo="nuage-cluster",task="bot-wa-wa/feat-branch",type="input"'
        self.assertIn(expected_key, tokens)
        self.assertEqual(tokens[expected_key], 1200)
        out_key = 'agent="agy",branch="bot-wa-wa/feat-branch",model="gemini-3-8-flash-high",phase="implement",repo="nuage-cluster",task="bot-wa-wa/feat-branch",type="output"'
        self.assertEqual(tokens[out_key], 80)
        s_key = 'agent="agy",branch="bot-wa-wa/feat-branch",phase="implement",repo="nuage-cluster"'
        self.assertEqual(sessions[s_key], 1)

    def test_antigravity_incremental_preserves_labels(self):
        brain_dir = os.path.join(self.test_dir, "brain", "conv-inc", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        wt_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "feat")
        git_dir = os.path.join(wt_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/feat-branch\n")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたは自律実行の担当である。</USER_REQUEST><USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 3.8 Flash (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 10,
                "output_tokens": 5,
                "content": f"ワークスペース {wt_dir} で作業する。",
            }) + "\n")

        with mock.patch.object(glob, "glob", side_effect=lambda p: [transcript_path] if "antigravity" in p else []):
            collector1 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates_file=_repo_rates_path(),
            )
            collector1.collect_antigravity()
            collector1._save_state()

            with open(transcript_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 20,
                    "output_tokens": 15,
                    "content": "追加の思考ログ",
                }) + "\n")

            collector2 = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=False,
                rates_file=_repo_rates_path(),
            )
            collector2.collect_antigravity()

        tokens = collector2.state["counters"]["tokens"]
        expected_key = 'agent="agy",branch="bot-wa-wa/feat-branch",model="gemini-3-8-flash-high",phase="implement",repo="nuage-cluster",task="bot-wa-wa/feat-branch",type="input"'
        self.assertIn(expected_key, tokens)
        self.assertEqual(tokens[expected_key], 30)

    def test_antigravity_portal_not_overwritten_by_skill_reading(self):
        brain_dir = os.path.join(self.test_dir, "brain", "conv-portal-1", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>アプリの状況を教えて</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 100,
                "output_tokens": 20,
                "content": "ファイルを読みます .autopilot/brief.md を確認中",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        collector.state["portal_cids"]["conv-portal-1"] = True

        with mock.patch.object(glob, "glob", side_effect=lambda p: [transcript_path] if "antigravity" in p else []):
            collector.collect_antigravity()

        tokens = collector.state["counters"]["tokens"]
        expected_key = 'agent="agy",branch="unknown",model="unknown",phase="portal",repo="unknown",task="portal",type="input"'
        self.assertIn(expected_key, tokens)
        self.assertEqual(tokens[expected_key], 100)

    def test_antigravity_repo_not_overwritten_by_content_path(self):
        brain_dir = os.path.join(self.test_dir, "brain", "conv-repo-test", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>作業開始</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 50,
                "output_tokens": 10,
                "content": "別リポジトリのファイル /home/nixos/orca/workspaces/pechka/foo を参照した",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        collector.state["cid_to_meta"]["conv-repo-test"] = {
            "repo": "nuage-cluster",
            "branch": "main",
            "worktree": "/path/to/nuage-cluster",
        }

        with mock.patch.object(glob, "glob", side_effect=lambda p: [transcript_path] if "antigravity" in p else []):
            collector.collect_antigravity()

        tokens = collector.state["counters"]["tokens"]
        expected_key = 'agent="agy",branch="main",model="unknown",phase="portal",repo="nuage-cluster",task="portal",type="input"'
        self.assertIn(expected_key, tokens)
        self.assertNotIn('repo="pechka"', str(tokens))

    def test_antigravity_portal_not_mistaken_as_autopilot(self):
        brain_dir = os.path.join(self.test_dir, "brain", "conv-portal-chat", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>この PR の brief の要点を教えて。あとでレビューする予定です。</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 120,
                "output_tokens": 40,
                "content": "承知いたしました。",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        collector.state["cid_to_meta"]["conv-portal-chat"] = {
            "repo": "nuage-cluster",
            "branch": "main",
            "worktree": "/path/to/nuage-cluster",
        }

        with mock.patch.object(glob, "glob", side_effect=lambda p: [transcript_path] if "antigravity" in p else []):
            collector.collect_antigravity()

        tokens = collector.state["counters"]["tokens"]
        expected_key = 'agent="agy",branch="main",model="unknown",phase="portal",repo="nuage-cluster",task="portal",type="input"'
        self.assertIn(expected_key, tokens)
        self.assertNotIn('phase="implement"', str(tokens))
        self.assertNotIn('phase="review"', str(tokens))

    def test_antigravity_run_log_fallback_with_ws_path(self):
        wt_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "wt-fallback")
        auto_dir = os.path.join(wt_dir, ".autopilot")
        os.makedirs(auto_dir, exist_ok=True)
        with open(os.path.join(auto_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("[10:00:00] start\n== reviewing\n")

        brain_dir = os.path.join(self.test_dir, "brain", "conv-fallback-test", ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたはコードレビュアーである。ファイルは一切変更しない。\n詳細な指示は別途与える。</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 150,
                "output_tokens": 30,
                "content": "確認しました。",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        collector.state["cid_to_meta"]["conv-fallback-test"] = {
            "repo": "nuage-cluster",
            "branch": "feature/test",
            "worktree": wt_dir,
        }

        with mock.patch.object(glob, "glob", side_effect=lambda p: [transcript_path] if "antigravity" in p else []):
            collector.collect_antigravity()

        tokens = collector.state["counters"]["tokens"]
        expected_key = 'agent="agy",branch="feature/test",model="unknown",phase="review",repo="nuage-cluster",task="feature/test",type="input"'
        self.assertIn(expected_key, tokens)

    def test_antigravity_deferred_session_without_usage_or_file_growth(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-agy-meta")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/agy-meta-branch\n")

        gate_prompt = "あなたはリポジトリのゲート検証担当である。ゲートの手順書に従って実際に実行して確かめる。"

        portal_dir = os.path.join(self.test_dir, "brain", "conv-agy-generic-ws", ".system_generated", "logs")
        os.makedirs(portal_dir, exist_ok=True)
        portal_path = os.path.join(portal_dir, "transcript.jsonl")
        with open(portal_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>状況を教えて</USER_REQUEST>",
            }) + "\n")

        gate_nometa_dir = os.path.join(self.test_dir, "brain", "conv-agy-static-gate", ".system_generated", "logs")
        os.makedirs(gate_nometa_dir, exist_ok=True)
        gate_nometa_path = os.path.join(gate_nometa_dir, "transcript.jsonl")
        with open(gate_nometa_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": f"<USER_REQUEST>{gate_prompt}</USER_REQUEST>",
            }) + "\n")

        late_portal_dir = os.path.join(self.test_dir, "brain", "conv-agy-late-portal", ".system_generated", "logs")
        os.makedirs(late_portal_dir, exist_ok=True)
        late_portal_path = os.path.join(late_portal_dir, "transcript.jsonl")
        with open(late_portal_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": f"<USER_REQUEST>{gate_prompt}</USER_REQUEST>",
            }) + "\n")

        with mock.patch.object(
            glob,
            "glob",
            side_effect=lambda p: [portal_path, gate_nometa_path, late_portal_path] if "antigravity" in p else [],
        ):
            c1 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c1.collect_antigravity()
            c1._save_state()
            self.assertEqual(c1.state["counters"]["sessions"], {})
            self.assertTrue(c1.state["agy_offsets"][portal_path]["saw_user_input"])
            self.assertFalse(c1.state["agy_offsets"][portal_path]["session_counted"])
            self.assertFalse(c1.state["agy_offsets"][gate_nometa_path]["session_counted"])

            with open(portal_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 1,
                    "source": "SYSTEM",
                    "type": "GENERIC",
                    "content": f"ワークスペース {ws_dir} を開いた。",
                }) + "\n")

            c2 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c2.state["cid_to_meta"]["conv-agy-static-gate"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/agy-meta-branch",
                "worktree": ws_dir,
            }
            c2.state["cid_to_meta"]["conv-agy-late-portal"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/agy-late-portal",
                "worktree": ws_dir,
            }
            c2.state["portal_cids"]["conv-agy-late-portal"] = True
            c2.collect_antigravity()
            c2._save_state()

            expected_sessions = {
                'agent="agy",branch="bot-wa-wa/agy-meta-branch",phase="portal",repo="nuage-cluster"': 1,
                'agent="agy",branch="bot-wa-wa/agy-meta-branch",phase="gate",repo="nuage-cluster"': 1,
                'agent="agy",branch="bot-wa-wa/agy-late-portal",phase="portal",repo="nuage-cluster"': 1,
            }
            self.assertEqual(c2.state["counters"]["sessions"], expected_sessions)
            self.assertTrue(c2.state["agy_offsets"][portal_path]["session_counted"])
            self.assertTrue(c2.state["agy_offsets"][gate_nometa_path]["session_counted"])
            self.assertTrue(c2.state["agy_offsets"][late_portal_path]["session_counted"])

            c3 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c3.collect_antigravity()
            self.assertEqual(c3.state["counters"]["sessions"], expected_sessions)

            batch_state = os.path.join(self.test_dir, "batch-agy-meta.json")
            c_batch = MetricsCollector(
                state_file=batch_state, vm_url="http://localhost:8427", dry_run=True, rates_file=_repo_rates_path()
            )
            c_batch.state["cid_to_meta"]["conv-agy-static-gate"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/agy-meta-branch",
                "worktree": ws_dir,
            }
            c_batch.state["cid_to_meta"]["conv-agy-late-portal"] = {
                "repo": "nuage-cluster",
                "branch": "bot-wa-wa/agy-late-portal",
                "worktree": ws_dir,
            }
            c_batch.state["portal_cids"]["conv-agy-late-portal"] = True
            c_batch.collect_antigravity()
            self.assertEqual(c3.state["counters"]["sessions"], c_batch.state["counters"]["sessions"])
            self.assertEqual(c3.state["counters"]["tokens"], c_batch.state["counters"]["tokens"])
            self.assertEqual(c3.state["counters"]["cost_usd"], c_batch.state["counters"]["cost_usd"])

    def test_antigravity_recovers_from_incomplete_cache_via_db_without_file_growth(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-agy-db-recover")
        partial_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-agy-partial-nogit")
        os.makedirs(ws_dir, exist_ok=True)
        os.makedirs(partial_dir, exist_ok=True)

        db_path = os.path.join(self.test_dir, "conversation_summaries.db")
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, workspace_uris TEXT)")
            conn.commit()

        gate_prompt = "あなたはリポジトリのゲート検証担当である。ゲートの手順書に従って実際に実行して確かめる。"
        agy_dir = os.path.join(self.test_dir, "brain", "conv-agy-db-recover", ".system_generated", "logs")
        os.makedirs(agy_dir, exist_ok=True)
        agy_path = os.path.join(agy_dir, "transcript.jsonl")
        with open(agy_path, "w", encoding="utf-8") as f:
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
                "source": "SYSTEM",
                "type": "GENERIC",
                "content": f"作業ディレクトリ {partial_dir} を確認中。",
            }) + "\n")

        orig_expanduser = os.path.expanduser
        with (
            mock.patch.object(glob, "glob", side_effect=lambda p: [agy_path] if "antigravity" in p else []),
            mock.patch("os.path.expanduser", side_effect=lambda p: db_path if "conversation_summaries.db" in p else orig_expanduser(p)),
        ):
            c1 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c1.collect_antigravity()
            c1._save_state()

            self.assertEqual(c1.state["counters"]["sessions"], {})
            self.assertFalse(c1.state["agy_offsets"][agy_path]["session_counted"])
            self.assertEqual(
                c1.state["cid_to_meta"]["conv-agy-db-recover"],
                {"repo": "nuage-cluster", "branch": "unknown", "worktree": partial_dir},
            )

            git_dir = os.path.join(ws_dir, ".git")
            auto_dir = os.path.join(ws_dir, ".autopilot")
            os.makedirs(git_dir, exist_ok=True)
            os.makedirs(auto_dir, exist_ok=True)
            with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
                f.write("ref: refs/heads/bot-wa-wa/db-recovered-gate\n")
            with open(os.path.join(auto_dir, "brief.md"), "w", encoding="utf-8") as f:
                f.write("# DB復旧ゲートタスク\n")
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?)",
                    ("conv-agy-db-recover", f'["file://{ws_dir}"]'),
                )
                conn.commit()

            c2 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c2.collect_antigravity()
            c2._save_state()

            expected_sessions = {
                'agent="agy",branch="bot-wa-wa/db-recovered-gate",phase="gate",repo="nuage-cluster"': 1,
            }
            self.assertEqual(c2.state["counters"]["sessions"], expected_sessions)
            self.assertTrue(c2.state["agy_offsets"][agy_path]["session_counted"])
            self.assertEqual(c2.state["agy_offsets"][agy_path]["branch"], "bot-wa-wa/db-recovered-gate")
            self.assertEqual(c2.state["agy_offsets"][agy_path]["ws_path"], ws_dir)
            self.assertEqual(c2.state["agy_offsets"][agy_path]["task"], "DB復旧ゲートタスク")
            self.assertEqual(
                c2.state["cid_to_meta"]["conv-agy-db-recover"],
                {"repo": "nuage-cluster", "branch": "bot-wa-wa/db-recovered-gate", "worktree": ws_dir},
            )

            with open(agy_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 100_000,
                    "output_tokens": 10_000,
                    "content": "ゲート検証を完了した。",
                }) + "\n")

            c3 = MetricsCollector(
                state_file=self.state_file, vm_url="http://localhost:8427", dry_run=False, rates_file=_repo_rates_path()
            )
            c3.collect_antigravity()
            c3._save_state()

            expected_tok_base = 'agent="agy",branch="bot-wa-wa/db-recovered-gate",model="gemini-4-hydrogen-high",phase="gate",repo="nuage-cluster",task="DB復旧ゲートタスク"'
            self.assertEqual(c3.state["counters"]["tokens"][f'{expected_tok_base},type="input"'], 100_000)
            self.assertEqual(c3.state["counters"]["tokens"][f'{expected_tok_base},type="output"'], 10_000)
            self.assertGreater(c3.state["counters"]["cost_usd"][expected_tok_base], 0.0)

            batch_state = os.path.join(self.test_dir, "batch-db-recover.json")
            c_batch = MetricsCollector(
                state_file=batch_state, vm_url="http://localhost:8427", dry_run=True, rates_file=_repo_rates_path()
            )
            c_batch.collect_antigravity()
            self.assertEqual(c3.state["counters"]["sessions"], c_batch.state["counters"]["sessions"])
            self.assertEqual(c3.state["counters"]["tokens"], c_batch.state["counters"]["tokens"])
            self.assertEqual(c3.state["counters"]["cost_usd"], c_batch.state["counters"]["cost_usd"])

    def test_antigravity_model_selection_and_record_model_fallback(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-agy-models")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/agy-models\n")

        b1_dir = os.path.join(self.test_dir, "brain", "conv-sel-prio", ".system_generated", "logs")
        os.makedirs(b1_dir, exist_ok=True)
        t1_path = os.path.join(b1_dir, "transcript.jsonl")
        with open(t1_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": (
                    "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST>"
                    "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Orchestrator (Neon).</USER_SETTINGS_CHANGE>"
                ),
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": "gemini-pro-orchestrator-neon",
                "input_tokens": 100_000,
                "output_tokens": 20_000,
                "cache_read_tokens": 100_000,
                "content": f"ワークスペース {ws_dir} を確認。",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 2,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from Orchestrator (Neon) to Orchestrator (Argon).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-15T10:00:00Z",
                "model": "gemini-pro-orchestrator-g1-pro",
                "input_tokens": 100_000,
                "output_tokens": 10_000,
                "cache_read_tokens": 100_000,
                "content": "追加確認。",
            }) + "\n")

        b2_dir = os.path.join(self.test_dir, "brain", "conv-rec-fb", ".system_generated", "logs")
        os.makedirs(b2_dir, exist_ok=True)
        t2_path = os.path.join(b2_dir, "transcript.jsonl")
        with open(t2_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたは自律実行の担当である。</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-high",
                "input_tokens": 150_000,
                "output_tokens": 5_000,
                "cache_read_tokens": 50_000,
                "content": f"ワークスペース {ws_dir} で実装。",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 50_000,
                "output_tokens": 5_000,
                "cache_read_tokens": 50_000,
                "content": "継続応答。",
            }) + "\n")

        b3_dir = os.path.join(self.test_dir, "brain", "conv-slug-neon", ".system_generated", "logs")
        os.makedirs(b3_dir, exist_ok=True)
        t3_path = os.path.join(b3_dir, "transcript.jsonl")
        with open(t3_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": "gemini-pro-orchestrator-neon",
                "input_tokens": 100_000,
                "output_tokens": 20_000,
                "cache_read_tokens": 100_000,
                "content": f"ワークスペース {ws_dir} をレビュー。",
            }) + "\n")

        b4_dir = os.path.join(self.test_dir, "brain", "conv-slug-argon", ".system_generated", "logs")
        os.makedirs(b4_dir, exist_ok=True)
        t4_path = os.path.join(b4_dir, "transcript.jsonl")
        with open(t4_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-15T10:00:00Z",
                "model": "gemini-pro-orchestrator-g1-pro",
                "input_tokens": 100_000,
                "output_tokens": 10_000,
                "cache_read_tokens": 100_000,
                "content": f"ワークスペース {ws_dir} をレビュー。",
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=False,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [t1_path, t2_path, t3_path, t4_path] if "antigravity" in p else []):
            with mock.patch.object(collector, "warn", wraps=collector.warn) as mock_warn:
                collector.collect_antigravity()
                collector._save_state()
                mock_warn.assert_not_called()

        self.assertFalse(collector.has_errors)
        costs = collector.state["counters"]["cost_usd"]
        tokens = collector.state["counters"]["tokens"]

        k_orch_neon = 'agent="agy",branch="bot-wa-wa/agy-models",model="orchestrator-neon",phase="review",repo="nuage-cluster",task="bot-wa-wa/agy-models"'
        k_orch_argon = 'agent="agy",branch="bot-wa-wa/agy-models",model="orchestrator-argon",phase="review",repo="nuage-cluster",task="bot-wa-wa/agy-models"'
        k_neon_high = 'agent="agy",branch="bot-wa-wa/agy-models",model="gemini-4-neon-high",phase="implement",repo="nuage-cluster",task="bot-wa-wa/agy-models"'
        k_slug_neon = 'agent="agy",branch="bot-wa-wa/agy-models",model="gemini-pro-orchestrator-neon",phase="review",repo="nuage-cluster",task="bot-wa-wa/agy-models"'
        k_slug_argon = 'agent="agy",branch="bot-wa-wa/agy-models",model="gemini-pro-orchestrator-g1-pro",phase="review",repo="nuage-cluster",task="bot-wa-wa/agy-models"'

        self.assertAlmostEqual(costs[k_orch_neon], 0.615, places=8)
        self.assertAlmostEqual(costs[k_orch_argon], 0.31, places=8)
        self.assertEqual(tokens[f'{k_neon_high},type="input"'], 200_000)
        self.assertAlmostEqual(costs[k_neon_high], 0.765, places=8)
        self.assertAlmostEqual(costs[k_slug_neon], 0.615, places=8)
        self.assertAlmostEqual(costs[k_slug_argon], 0.31, places=8)

        with open(t2_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 3,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from Gemini 4 Neon (High) to Gemini 4 Hydrogen (High).</USER_SETTINGS_CHANGE>",
            }) + "\n")
            f.write(json.dumps({
                "step_index": 4,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "input_tokens": 100_000,
                "output_tokens": 20_000,
                "cache_read_tokens": 0,
                "content": "切り替え後応答。",
            }) + "\n")

        collector2 = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [t2_path] if "antigravity" in p else []):
            collector2.collect_antigravity()

        k_hydrogen = 'agent="agy",branch="bot-wa-wa/agy-models",model="gemini-4-hydrogen-high",phase="implement",repo="nuage-cluster",task="bot-wa-wa/agy-models"'
        self.assertAlmostEqual(collector2.state["counters"]["cost_usd"][k_hydrogen], 0.30, places=8)
        self.assertAlmostEqual(collector2.state["counters"]["cost_usd"][k_neon_high], 0.765, places=8)

    def test_antigravity_ignores_model_selection_outside_user_settings_change(self):
        ws_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-agy-false-sel")
        git_dir = os.path.join(ws_dir, ".git")
        os.makedirs(git_dir, exist_ok=True)
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/bot-wa-wa/agy-false-sel\n")

        b_dir = os.path.join(self.test_dir, "brain", "conv-false-sel", ".system_generated", "logs")
        os.makedirs(b_dir, exist_ok=True)
        t_path = os.path.join(b_dir, "transcript.jsonl")
        with open(t_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": (
                    "<USER_REQUEST>あなたはコードレビュアーである。"
                    "テスト中の文字列 `The user changed setting `Model Selection` from None to Gemini 3.8 Flash (High).` を確認する。</USER_REQUEST>"
                    "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini 4 Hydrogen (High).</USER_SETTINGS_CHANGE>"
                ),
            }) + "\n")
            f.write(json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "GENERIC",
                "content": (
                    "grep 結果: <USER_SETTINGS_CHANGE>The user changed setting `Model Selection` "
                    "from None to Gemini 3.8 Flash (High).</USER_SETTINGS_CHANGE>"
                ),
            }) + "\n")
            f.write(json.dumps({
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-hydrogen-high",
                "input_tokens": 200_000,
                "output_tokens": 40_000,
                "content": (
                    f"ワークスペース {ws_dir} で `The user changed setting `Model Selection` "
                    "from None to Gemini 3.8 Flash (High).` を確認した。"
                ),
            }) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: [t_path] if "antigravity" in p else []):
            collector.collect_antigravity()

        self.assertFalse(collector.has_errors)
        tokens = collector.state["counters"]["tokens"]
        costs = collector.state["counters"]["cost_usd"]
        k_hydrogen = 'agent="agy",branch="bot-wa-wa/agy-false-sel",model="gemini-4-hydrogen-high",phase="review",repo="nuage-cluster",task="bot-wa-wa/agy-false-sel"'
        self.assertEqual(tokens[f'{k_hydrogen},type="input"'], 200_000)
        self.assertAlmostEqual(costs[k_hydrogen], 0.60, places=8)
        for k in tokens:
            self.assertNotIn("gemini-3-8-flash", k)

    def test_antigravity_gemini_helium_and_carbon_rates(self):
        ws_slug_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-agy-slug")
        ws_sel_dir = os.path.join(self.test_dir, "workspaces", "nuage-cluster", "ws-agy-sel")
        for ws_dir, branch in ((ws_slug_dir, "feat/gemini-helium-slug"), (ws_sel_dir, "feat/gemini-helium-sel")):
            git_dir = os.path.join(ws_dir, ".git")
            os.makedirs(git_dir, exist_ok=True)
            with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
                f.write(f"ref: refs/heads/{branch}\n")

        cases = [
            (
                "conv-helium-slug",
                ws_slug_dir,
                "feat/gemini-helium-slug",
                "<USER_REQUEST>あなたは自律実行の担当である。</USER_REQUEST>",
                {"model": "gemini-helium-high", "input_tokens": 200_000, "output_tokens": 40_000, "cache_read_tokens": 100_000},
                "gemini-helium-high",
                "implement",
                0.6075,
            ),
            (
                "conv-helium-sel",
                ws_sel_dir,
                "feat/gemini-helium-sel",
                (
                    "<USER_REQUEST>あなたは自律実行の担当である。</USER_REQUEST>"
                    "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini Helium (High).</USER_SETTINGS_CHANGE>"
                ),
                {"input_tokens": 200_000, "output_tokens": 40_000, "cache_read_tokens": 100_000},
                "gemini-helium-high",
                "implement",
                0.6075,
            ),
            (
                "conv-carbon-slug",
                ws_slug_dir,
                "feat/gemini-helium-slug",
                "<USER_REQUEST>あなたは自律実行の担当である。</USER_REQUEST>",
                {"model": "gemini-4-carbon-high", "input_tokens": 100_000, "output_tokens": 10_000, "cache_read_tokens": 100_000},
                "gemini-4-carbon-high",
                "implement",
                0.62,
            ),
            (
                "conv-carbon-sel",
                ws_sel_dir,
                "feat/gemini-helium-sel",
                (
                    "<USER_REQUEST>あなたは自律実行の担当である。</USER_REQUEST>"
                    "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Gemini Carbon (High).</USER_SETTINGS_CHANGE>"
                ),
                {"model": "gemini-4-carbon-high", "input_tokens": 100_000, "output_tokens": 10_000, "cache_read_tokens": 100_000},
                "gemini-carbon-high",
                "implement",
                0.62,
            ),
            (
                "conv-orch-carbon-sel",
                ws_sel_dir,
                "feat/gemini-helium-sel",
                (
                    "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST>"
                    "<USER_SETTINGS_CHANGE>The user changed setting `Model Selection` from None to Orchestrator (Carbon).</USER_SETTINGS_CHANGE>"
                ),
                {"model": "gemini-pro-orchestrator", "input_tokens": 100_000, "output_tokens": 10_000, "cache_read_tokens": 100_000},
                "orchestrator-carbon",
                "review",
                0.62,
            ),
            (
                "conv-orch-carbon-slug",
                ws_slug_dir,
                "feat/gemini-helium-slug",
                "<USER_REQUEST>あなたはコードレビュアーである。</USER_REQUEST>",
                {"model": "gemini-pro-orchestrator", "input_tokens": 100_000, "output_tokens": 10_000, "cache_read_tokens": 100_000},
                "gemini-pro-orchestrator",
                "review",
                0.62,
            ),
        ]

        transcript_paths = []
        for cid, ws_dir, _, user_content, model_fields, _, _, _ in cases:
            b_dir = os.path.join(self.test_dir, "brain", cid, ".system_generated", "logs")
            os.makedirs(b_dir, exist_ok=True)
            t_path = os.path.join(b_dir, "transcript.jsonl")
            transcript_paths.append(t_path)
            with open(t_path, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": user_content,
                }) + "\n")
                resp = {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "content": f"ワークスペース {ws_dir} で作業。",
                }
                resp.update(model_fields)
                f.write(json.dumps(resp) + "\n")

        collector = MetricsCollector(
            state_file=self.state_file,
            vm_url="http://localhost:8427",
            dry_run=True,
            rates_file=_repo_rates_path(),
        )
        with mock.patch.object(glob, "glob", side_effect=lambda p: transcript_paths if "antigravity" in p else []):
            with mock.patch.object(collector, "warn", wraps=collector.warn) as mock_warn:
                collector.collect_antigravity()
                mock_warn.assert_not_called()

        self.assertFalse(collector.has_errors)
        tokens = collector.state["counters"]["tokens"]
        costs = collector.state["counters"]["cost_usd"]
        for _, _, branch, _, model_fields, expected_model, expected_phase, expected_cost in cases:
            base = f'agent="agy",branch="{branch}",model="{expected_model}",phase="{expected_phase}",repo="nuage-cluster",task="{branch}"'
            self.assertEqual(tokens[f'{base},type="input"'], model_fields["input_tokens"])
            self.assertEqual(tokens[f'{base},type="output"'], model_fields["output_tokens"])
            self.assertEqual(tokens[f'{base},type="cache_read"'], model_fields["cache_read_tokens"])
            self.assertAlmostEqual(costs[base], expected_cost, places=8)


if __name__ == "__main__":
    unittest.main()
