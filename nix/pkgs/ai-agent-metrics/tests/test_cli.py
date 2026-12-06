"""cli モジュールの単体テスト"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from ai_agent_metrics import cli


class TestCli(unittest.TestCase):
    def test_help_displays_new_rates_paths_and_env(self):
        with mock.patch.dict(os.environ, {"COLUMNS": "200"}):
            help_text = cli.build_parser().format_help()
        self.assertIn("AI_METRICS_RATES_FILE", help_text)
        self.assertIn("/etc/ai-agent-metrics/rates.yaml", help_text)
        self.assertNotIn("AUTOPILOT_RATES", help_text)
        self.assertNotIn("/etc/autopilot5/rates.yaml", help_text)

    def test_main_dry_run_exits_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            rates_path = os.path.join(tmp_dir, "rates.yaml")
            state_path = os.path.join(tmp_dir, "state.json")
            with open(rates_path, "w", encoding="utf-8") as f:
                f.write("claude-opus-5-5:\n  input: 4.0\n  output: 20.0\n")

            stdout = io.StringIO()
            with (
                mock.patch("glob.glob", return_value=[]),
                mock.patch("os.path.exists", side_effect=lambda p: p == rates_path),
                mock.patch.object(Path, "exists", return_value=False),
                redirect_stdout(stdout),
            ):
                cli.main(["--dry-run", "--rates-file", rates_path, "--state-file", state_path])

            self.assertEqual(stdout.getvalue(), "")
            self.assertFalse(os.path.exists(state_path))


if __name__ == "__main__":
    unittest.main()
