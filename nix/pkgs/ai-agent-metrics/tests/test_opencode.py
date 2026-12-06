"""OpenCode コレクタの単体テスト"""

from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_agent_metrics import MetricsCollector


class TestOpenCodeMetrics(unittest.TestCase):
    def test_v2_messages_use_zero_rates_and_survive_resume_and_fork(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worktree = root / "workspaces/nuage-cluster/foo"
            (worktree / ".git").mkdir(parents=True)
            (worktree / ".git/HEAD").write_text("ref: refs/heads/feat/foo\n")
            path = root / "opencode.db"
            state = str(root / "state.json")
            rates_path = root / "rates.yaml"
            rates_path.write_text(
                "big-pickle:\n"
                "  input: 0\n"
                "  output: 0\n"
                "  cache_read: 0\n"
                "  cache_creation: 0\n"
                "gpt-6.2-sol:\n"
                "  input: 2.00\n"
                "  output: 10.00\n"
                "  cache_read: 0.10\n",
                encoding="utf-8",
            )
            model = {"providerID": "opencode", "id": "big-pickle"}
            tokens = {"input": 10, "output": 20, "reasoning": 3, "cache": {"read": 4, "write": 5}}
            assistant = {"model": model, "tokens": tokens, "cost": 0, "time": {"completed": 100}}

            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE session_v2 (id TEXT, directory TEXT, fork_session_id TEXT, time_created INTEGER);
                    CREATE TABLE session_message (session_id TEXT, seq INTEGER, type TEXT, time_created INTEGER, data TEXT);
                """)
                db.executemany(
                    "INSERT INTO session_v2 VALUES (?, ?, ?, ?)",
                    [("parent", str(worktree), None, 10), ("fork", str(worktree), "parent", 200)],
                )
                db.executemany(
                    "INSERT INTO session_message VALUES (?, ?, ?, ?, ?)",
                    [
                        ("parent", 2, "assistant", 30, json.dumps({**assistant, "time": {}})),
                        ("parent", 3, "assistant", 50, json.dumps(assistant)),
                        ("fork", 3, "assistant", 50, json.dumps(assistant)),
                    ],
                )
                db.commit()

                collector = MetricsCollector(state, "http://localhost", rates_file=str(rates_path))
                with mock.patch.object(collector, "calculate_cost_usd", wraps=collector.calculate_cost_usd) as cost:
                    collector.collect_opencode(path)
                    cost.assert_called_once_with(
                        model="big-pickle",
                        input_tokens=10,
                        output_tokens=23,
                        cache_read=4,
                        cache_creation=5,
                        unpriced_models=set(),
                        usage_date=None,
                    )
                self.assertFalse(collector.has_errors)
                series = collector.state["counters"]
                labels = 'agent="opencode",branch="feat/foo",model="big-pickle",phase="portal",repo="nuage-cluster",task="portal"'
                self.assertEqual(series["cost_usd"], {labels: 0.0})
                self.assertEqual(
                    series["tokens"],
                    {
                        f'{labels},type="{key}"': amount
                        for key, amount in {
                            "input": 10,
                            "output": 23,
                            "cache_read": 4,
                            "cache_creation": 5,
                            "thinking": 3,
                        }.items()
                    },
                )
                self.assertEqual(list(series["sessions"].values()), [1])
                self.assertIn(
                    f"nuage_ai_agent_cost_usd_total{{{labels}}} 0.0\n",
                    collector.generate_prometheus_payload(),
                )
                collector._save_state()

                resumed = MetricsCollector(state, "http://localhost", rates_file=str(rates_path))
                resumed.collect_opencode(path)
                self.assertEqual(resumed.state["counters"], series)
                db.execute(
                    "UPDATE session_message SET data = ? WHERE session_id = 'parent' AND seq = 2",
                    (json.dumps(assistant),),
                )
                compaction = {"model": model, "status": "completed", "cost": 0, "tokens": tokens}
                db.execute(
                    "INSERT INTO session_message VALUES (?, ?, ?, ?, ?)",
                    ("parent", 4, "compaction", 200, json.dumps(compaction)),
                )
                db.commit()
                resumed.collect_opencode(path)
                self.assertFalse(resumed.has_errors)
                self.assertEqual(resumed.state["counters"]["tokens"][f'{labels},type="output"'], 69)
                self.assertEqual(list(resumed.state["counters"]["sessions"].values()), [1])
                resume_counts = resumed.state["counters"]["tokens"].copy()
                resumed.collect_opencode(path)
                self.assertEqual(resumed.state["counters"]["tokens"], resume_counts)

                for seq, model_id in [(5, "gpt-6.2-sol"), (6, "new-model-flash")]:
                    data = {**assistant, "model": {"providerID": "opencode", "id": model_id}}
                    db.execute(
                        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?)",
                        ("parent", seq, "assistant", 300, json.dumps(data)),
                    )
                db.commit()
                with mock.patch.object(resumed, "warn") as warn:
                    resumed.collect_opencode(path)
                    warn.assert_called_once_with("単価未定義のモデル: new-model-flash (コストを 0 として扱う)")
                self.assertFalse(resumed.has_errors)
                cost_usd = resumed.state["counters"]["cost_usd"]
                self.assertEqual(cost_usd[labels.replace("big-pickle", "gpt-6-2-sol")], 0.0002504)
                self.assertEqual(cost_usd[labels.replace("big-pickle", "new-model-flash")], 0.0)
                payload = resumed.generate_prometheus_payload()
                self.assertIn('nuage_ai_agent_model_rate_configured{model="big-pickle"} 1\n', payload)
                self.assertIn('nuage_ai_agent_model_rate_configured{model="gpt-6-2-sol"} 1\n', payload)
                self.assertIn('nuage_ai_agent_model_rate_configured{model="new-model-flash"} 0\n', payload)


if __name__ == "__main__":
    unittest.main()
