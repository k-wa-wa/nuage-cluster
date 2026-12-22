"""rates モジュールの単体テスト"""

import datetime
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from ai_agent_metrics import MetricsCollector, rates as rates_mod
from ai_agent_metrics.rates import (
    DEFAULT_ETC_RATES_PATH,
    RATES_ENV_VAR,
    default_rates_file,
    load_rates,
    match_model_rate_key,
    parse_rates_yaml,
    resolve_rate_for_date,
)


def _repo_rates_path() -> str:
    return os.environ.get("AI_METRICS_REPO_RATES") or str(
        Path(__file__).resolve().parents[3] / "hosts" / "atelier" / "rates.yaml"
    )


class TestRates(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.test_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_parse_and_load_rates_yaml(self):
        rates = load_rates(_repo_rates_path())

        self.assertIn("claude-opus-5-5", rates)
        self.assertEqual(rates["claude-opus-5-5"]["input"], 4.00)
        self.assertEqual(rates["claude-opus-5-5"]["output"], 20.00)
        self.assertEqual(rates["claude-opus-5-5"]["cache_read"], 0.20)
        self.assertEqual(rates["claude-opus-5-5"]["cache_creation"], 5.00)

        self.assertIn("claude-opus-5-6", rates)
        self.assertEqual(rates["claude-opus-5-6"]["input"], 4.00)
        self.assertEqual(rates["claude-opus-5-6"]["output"], 20.00)
        self.assertEqual(rates["claude-opus-5-6"]["cache_read"], 0.20)
        self.assertEqual(rates["claude-opus-5-6"]["cache_creation"], 5.00)

        self.assertIn("claude-sonnet-5-5", rates)
        self.assertEqual(rates["claude-sonnet-5-5"]["input"], 2.00)
        self.assertEqual(rates["claude-sonnet-5-5"]["output"], 10.00)
        self.assertEqual(rates["claude-sonnet-5-5"]["cache_read"], 0.10)
        self.assertEqual(rates["claude-sonnet-5-5"]["cache_creation"], 2.50)

        self.assertIn("claude-sonnet-5-6", rates)
        self.assertEqual(rates["claude-sonnet-5-6"]["input"], 2.00)
        self.assertEqual(rates["claude-sonnet-5-6"]["output"], 10.00)
        self.assertEqual(rates["claude-sonnet-5-6"]["cache_read"], 0.10)
        self.assertEqual(rates["claude-sonnet-5-6"]["cache_creation"], 2.50)

        self.assertIn("claude-haiku-5-5", rates)
        self.assertEqual(rates["claude-haiku-5-5"]["input"], 0.10)
        self.assertEqual(rates["claude-haiku-5-5"]["output"], 0.50)
        self.assertEqual(rates["claude-haiku-5-5"]["cache_read"], 0.01)
        self.assertEqual(rates["claude-haiku-5-5"]["cache_creation"], 0.125)

        self.assertIn("gemini-3.8-flash", rates)
        flash_intro = resolve_rate_for_date(rates["gemini-3.8-flash"], datetime.date(2026, 12, 31))
        flash_std = resolve_rate_for_date(rates["gemini-3.8-flash"], datetime.date(2027, 1, 1))
        self.assertEqual(flash_intro, {"input": 0.75, "output": 3.75, "cache_read": 0.075})
        self.assertEqual(flash_std, {"input": 1.50, "output": 7.50, "cache_read": 0.15})

        self.assertIn("gemini-4-argon", rates)
        argon_intro = resolve_rate_for_date(rates["gemini-4-argon"], datetime.date(2026, 11, 30))
        argon_std = resolve_rate_for_date(rates["gemini-4-argon"], datetime.date(2026, 12, 1))
        self.assertEqual(argon_intro, {"input": 2.00, "output": 10.00, "cache_read": 0.10})
        self.assertEqual(argon_std, {"input": 4.00, "output": 20.00, "cache_read": 0.20})

        self.assertIn("gemini-4-hydrogen", rates)
        self.assertEqual(rates["gemini-4-hydrogen"]["input"], 1.50)
        self.assertEqual(rates["gemini-4-hydrogen"]["output"], 7.50)
        self.assertEqual(rates["gemini-4-hydrogen"]["cache_read"], 0.075)

        self.assertIn("gemini-helium", rates)
        self.assertEqual(rates["gemini-helium"]["input"], 1.50)
        self.assertEqual(rates["gemini-helium"]["output"], 7.50)
        self.assertEqual(rates["gemini-helium"]["cache_read"], 0.075)

        self.assertIn("gemini-4-neon", rates)
        self.assertEqual(rates["gemini-4-neon"]["input"], 3.00)
        self.assertEqual(rates["gemini-4-neon"]["output"], 15.00)
        self.assertEqual(rates["gemini-4-neon"]["cache_read"], 0.15)

        self.assertIn("gemini-4-carbon", rates)
        self.assertEqual(rates["gemini-4-carbon"]["input"], 4.00)
        self.assertEqual(rates["gemini-4-carbon"]["output"], 20.00)
        self.assertEqual(rates["gemini-4-carbon"]["cache_read"], 0.20)

        self.assertIn("gemini-carbon", rates)
        self.assertEqual(rates["gemini-carbon"]["input"], 4.00)
        self.assertEqual(rates["gemini-carbon"]["output"], 20.00)
        self.assertEqual(rates["gemini-carbon"]["cache_read"], 0.20)

        self.assertIn("orchestrator-neon", rates)
        self.assertEqual(rates["orchestrator-neon"]["input"], 3.00)
        self.assertEqual(rates["orchestrator-neon"]["output"], 15.00)
        self.assertEqual(rates["orchestrator-neon"]["cache_read"], 0.15)

        self.assertIn("gemini-pro-orchestrator-neon", rates)
        self.assertEqual(rates["gemini-pro-orchestrator-neon"]["input"], 3.00)
        self.assertEqual(rates["gemini-pro-orchestrator-neon"]["output"], 15.00)
        self.assertEqual(rates["gemini-pro-orchestrator-neon"]["cache_read"], 0.15)

        self.assertIn("orchestrator-carbon", rates)
        self.assertEqual(rates["orchestrator-carbon"]["input"], 4.00)
        self.assertEqual(rates["orchestrator-carbon"]["output"], 20.00)
        self.assertEqual(rates["orchestrator-carbon"]["cache_read"], 0.20)

        self.assertIn("gemini-pro-orchestrator", rates)
        self.assertEqual(rates["gemini-pro-orchestrator"]["input"], 4.00)
        self.assertEqual(rates["gemini-pro-orchestrator"]["output"], 20.00)
        self.assertEqual(rates["gemini-pro-orchestrator"]["cache_read"], 0.20)

        self.assertIn("orchestrator-argon", rates)
        self.assertEqual(
            resolve_rate_for_date(rates["orchestrator-argon"], datetime.date(2026, 11, 30)),
            {"input": 2.00, "output": 10.00, "cache_read": 0.10},
        )
        self.assertEqual(
            resolve_rate_for_date(rates["orchestrator-argon"], datetime.date(2026, 12, 1)),
            {"input": 4.00, "output": 20.00, "cache_read": 0.20},
        )

        self.assertIn("gemini-pro-orchestrator-g1-pro", rates)
        self.assertEqual(
            resolve_rate_for_date(rates["gemini-pro-orchestrator-g1-pro"], datetime.date(2026, 11, 30)),
            {"input": 2.00, "output": 10.00, "cache_read": 0.10},
        )
        self.assertEqual(
            resolve_rate_for_date(rates["gemini-pro-orchestrator-g1-pro"], datetime.date(2026, 12, 1)),
            {"input": 4.00, "output": 20.00, "cache_read": 0.20},
        )

        self.assertIn("gpt-oss-120b", rates)
        self.assertIn("gpt-6-astra", rates)
        self.assertEqual(rates["gpt-6-astra"]["input"], 10.00)
        self.assertEqual(rates["gpt-6-astra"]["output"], 50.00)
        self.assertEqual(rates["gpt-6-astra"]["cache_read"], 1.00)
        self.assertIn("gpt-6.2-astra", rates)
        self.assertEqual(rates["gpt-6.2-astra"]["input"], 8.00)
        self.assertEqual(rates["gpt-6.2-astra"]["output"], 40.00)
        self.assertEqual(rates["gpt-6.2-astra"]["cache_read"], 0.40)
        self.assertIn("gpt-6.3-astra", rates)
        self.assertEqual(rates["gpt-6.3-astra"]["input"], 8.00)
        self.assertEqual(rates["gpt-6.3-astra"]["output"], 40.00)
        self.assertEqual(rates["gpt-6.3-astra"]["cache_read"], 0.40)
        self.assertIn("gpt-6.1-sol", rates)
        self.assertEqual(rates["gpt-6.1-sol"]["input"], 2.00)
        self.assertEqual(rates["gpt-6.1-sol"]["output"], 10.00)
        self.assertEqual(rates["gpt-6.1-sol"]["cache_read"], 0.10)
        self.assertIn("gpt-6.2-sol", rates)
        self.assertEqual(rates["gpt-6.2-sol"]["input"], 2.00)
        self.assertEqual(rates["gpt-6.2-sol"]["output"], 10.00)
        self.assertEqual(rates["gpt-6.2-sol"]["cache_read"], 0.10)
        self.assertIn("gpt-6-luna", rates)
        self.assertEqual(rates["gpt-6-luna"]["input"], 0.10)
        self.assertEqual(rates["gpt-6-luna"]["output"], 0.50)
        self.assertEqual(rates["gpt-6-luna"]["cache_read"], 0.01)
        self.assertIn("gpt-6.1-terra", rates)
        self.assertEqual(rates["gpt-6.1-terra"]["input"], 1.00)
        self.assertEqual(rates["gpt-6.1-terra"]["output"], 5.00)
        self.assertEqual(rates["gpt-6.1-terra"]["cache_read"], 0.05)

        for invalid in (
            "invalid_top_line\n  input: 1.0\n",
            "model-a:\n  input: not_a_float\n",
            "model-a:\n  input: -5.0\n",
            "model-a:\n  cache-read: 1.5\n",
            "model-a:\n  outptu: 75.0\n",
            "model-empty:\n",
            "model-a:\n  input: 1.0\nmodel-a:\n  output: 2.0\n",
            "gemini-3.8-flash:\n  input: 0.1\ngemini-3-8-flash:\n  input: 0.2\n",
            "model-a:\n  input: 1.0\n  input: 2.0\n",
            "model-a:\n  input: 1.0\n    output: 2.0\n",
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    parse_rates_yaml(invalid)

        with self.assertRaises(RuntimeError):
            load_rates("/nonexistent/rates.yaml")

    def test_match_model_rate_key(self):
        rates = load_rates(_repo_rates_path())

        self.assertEqual(match_model_rate_key("gemini-3-8-flash-high", rates), "gemini-3.8-flash")
        self.assertEqual(match_model_rate_key("gemini-3-8-flash-medium", rates), "gemini-3.8-flash")
        self.assertEqual(match_model_rate_key("gemini-3-8-flash-low", rates), "gemini-3.8-flash")
        self.assertEqual(match_model_rate_key("Gemini 3.8 Flash (High)", rates), "gemini-3.8-flash")
        self.assertEqual(match_model_rate_key("gemini-4-argon-high", rates), "gemini-4-argon")
        self.assertEqual(match_model_rate_key("Gemini 4 Argon (High)", rates), "gemini-4-argon")
        self.assertEqual(match_model_rate_key("gemini-4-hydrogen-high", rates), "gemini-4-hydrogen")
        self.assertEqual(match_model_rate_key("gemini-4-hydrogen-xhigh", rates), "gemini-4-hydrogen")
        self.assertEqual(match_model_rate_key("gemini-4-hydrogen-medium", rates), "gemini-4-hydrogen")
        self.assertEqual(match_model_rate_key("gemini-4-hydrogen-low", rates), "gemini-4-hydrogen")
        self.assertEqual(match_model_rate_key("Gemini 4 Hydrogen (High)", rates), "gemini-4-hydrogen")
        self.assertEqual(match_model_rate_key("gemini-helium-high", rates), "gemini-helium")
        self.assertEqual(match_model_rate_key("gemini-helium-xhigh", rates), "gemini-helium")
        self.assertEqual(match_model_rate_key("gemini-helium-medium", rates), "gemini-helium")
        self.assertEqual(match_model_rate_key("gemini-helium-low", rates), "gemini-helium")
        self.assertEqual(match_model_rate_key("Gemini Helium (High)", rates), "gemini-helium")
        self.assertEqual(match_model_rate_key("gemini-4-neon-high", rates), "gemini-4-neon")
        self.assertEqual(match_model_rate_key("Gemini 4 Neon (High)", rates), "gemini-4-neon")
        self.assertEqual(match_model_rate_key("gemini-4-carbon-high", rates), "gemini-4-carbon")
        self.assertEqual(match_model_rate_key("gemini-4-carbon-medium", rates), "gemini-4-carbon")
        self.assertEqual(match_model_rate_key("gemini-4-carbon-low", rates), "gemini-4-carbon")
        self.assertEqual(match_model_rate_key("Gemini Carbon (High)", rates), "gemini-carbon")
        self.assertEqual(match_model_rate_key("Gemini Carbon (Medium)", rates), "gemini-carbon")
        self.assertEqual(match_model_rate_key("Gemini Carbon (Low)", rates), "gemini-carbon")
        self.assertEqual(match_model_rate_key("Orchestrator (Neon)", rates), "orchestrator-neon")
        self.assertEqual(match_model_rate_key("gemini-pro-orchestrator-neon", rates), "gemini-pro-orchestrator-neon")
        self.assertEqual(match_model_rate_key("Orchestrator (Carbon)", rates), "orchestrator-carbon")
        self.assertEqual(match_model_rate_key("gemini-pro-orchestrator", rates), "gemini-pro-orchestrator")
        self.assertEqual(match_model_rate_key("Orchestrator (Argon)", rates), "orchestrator-argon")
        self.assertEqual(match_model_rate_key("gemini-pro-orchestrator-g1-pro", rates), "gemini-pro-orchestrator-g1-pro")
        self.assertEqual(match_model_rate_key("claude-opus-5-5", rates), "claude-opus-5-5")
        self.assertEqual(match_model_rate_key("claude-opus-5-5@high", rates), "claude-opus-5-5")
        self.assertEqual(match_model_rate_key("claude-opus-5-5-low", rates), "claude-opus-5-5")
        self.assertEqual(match_model_rate_key("claude-opus-5-5-20251101", rates), "claude-opus-5-5")
        self.assertEqual(match_model_rate_key("claude-opus-5-6", rates), "claude-opus-5-6")
        self.assertEqual(match_model_rate_key("claude-opus-5-6@high", rates), "claude-opus-5-6")
        self.assertEqual(match_model_rate_key("claude-opus-5-6-low", rates), "claude-opus-5-6")
        # 日付サフィックス照合を確かめるための架空の例（実在するスナップショット名ではない）
        self.assertEqual(match_model_rate_key("claude-opus-5-6-20261221", rates), "claude-opus-5-6")
        self.assertEqual(match_model_rate_key("claude-sonnet-5-5-low", rates), "claude-sonnet-5-5")
        self.assertEqual(match_model_rate_key("claude-sonnet-5-6", rates), "claude-sonnet-5-6")
        self.assertEqual(match_model_rate_key("claude-sonnet-5-6@medium", rates), "claude-sonnet-5-6")
        self.assertEqual(match_model_rate_key("claude-sonnet-5-6-low", rates), "claude-sonnet-5-6")
        # 日付サフィックス照合を確かめるための架空の例（実在するスナップショット名ではない）
        self.assertEqual(match_model_rate_key("claude-sonnet-5-6-20261221", rates), "claude-sonnet-5-6")
        self.assertEqual(match_model_rate_key("claude-haiku-5-5@low", rates), "claude-haiku-5-5")
        self.assertEqual(match_model_rate_key("gpt-oss-120b-medium", rates), "gpt-oss-120b")
        self.assertEqual(match_model_rate_key("gpt-6-astra", rates), "gpt-6-astra")
        self.assertEqual(match_model_rate_key("gpt-6-astra@high", rates), "gpt-6-astra")
        self.assertEqual(match_model_rate_key("gpt-6.2-astra", rates), "gpt-6.2-astra")
        self.assertEqual(match_model_rate_key("gpt-6.2-astra@high", rates), "gpt-6.2-astra")
        self.assertEqual(match_model_rate_key("gpt-6-2-astra", rates), "gpt-6.2-astra")
        self.assertEqual(match_model_rate_key("gpt-6.3-astra", rates), "gpt-6.3-astra")
        self.assertEqual(match_model_rate_key("gpt-6.3-astra@high", rates), "gpt-6.3-astra")
        self.assertEqual(match_model_rate_key("gpt-6-3-astra", rates), "gpt-6.3-astra")
        self.assertEqual(match_model_rate_key("gpt-6.1-sol", rates), "gpt-6.1-sol")
        self.assertEqual(match_model_rate_key("gpt-6-1-sol", rates), "gpt-6.1-sol")
        self.assertEqual(match_model_rate_key("gpt-6.2-sol", rates), "gpt-6.2-sol")
        self.assertEqual(match_model_rate_key("gpt-6.2-sol@medium", rates), "gpt-6.2-sol")
        self.assertEqual(match_model_rate_key("gpt-6-2-sol", rates), "gpt-6.2-sol")
        self.assertEqual(match_model_rate_key("gpt-6-luna", rates), "gpt-6-luna")
        self.assertEqual(match_model_rate_key("gpt-6.1-terra", rates), "gpt-6.1-terra")
        self.assertEqual(match_model_rate_key("gpt-6-1-terra", rates), "gpt-6.1-terra")

        self.assertIsNone(match_model_rate_key("unknown", rates))
        self.assertIsNone(match_model_rate_key("synthetic", rates))
        self.assertIsNone(match_model_rate_key("gemini-3-8-pro-high", rates))
        self.assertIsNone(match_model_rate_key("gpt-5-turbo", rates))
        self.assertIsNone(match_model_rate_key("", rates))

    def test_date_range_rates_parser_valid_and_invalid(self):
        yaml_text = """
flat-model:
  input: 1.0
  output: 2.0

ranged-model:
  - until: 2026-11-30
    input: 2.0
    output: 10.0
    cache_read: 0.1
  - from: "2026-12-01"
    until: '2026-12-31'
    input: 3.0
    output: 15.0
  -
    from: 2027-02-01
    input: 4.0
    output: 20.0
    cache_creation: 5.0
"""
        parsed = parse_rates_yaml(yaml_text)
        self.assertEqual(parsed["flat-model"], {"input": 1.0, "output": 2.0})
        self.assertIsInstance(parsed["ranged-model"], list)

        self.assertEqual(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2026, 1, 1))["input"], 2.0)
        self.assertEqual(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2026, 11, 30))["input"], 2.0)
        self.assertEqual(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2026, 12, 1))["input"], 3.0)
        self.assertEqual(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2026, 12, 31))["input"], 3.0)
        self.assertIsNone(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2027, 1, 1)))
        self.assertIsNone(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2027, 1, 31)))
        self.assertEqual(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2027, 2, 1))["input"], 4.0)
        self.assertEqual(resolve_rate_for_date(parsed["ranged-model"], datetime.date(2030, 1, 1))["input"], 4.0)

        invalid_cases = [
            "m:\n  - input: 1.0\n",
            "m:\n  - from: 2026/12/01\n    input: 1.0\n",
            "m:\n  - from: 20261201\n    input: 1.0\n",
            "m:\n  - until: 2026-12-1\n    input: 1.0\n",
            "m:\n  - from: not-a-date\n    input: 1.0\n",
            "m:\n  - from: 2026-02-30\n    input: 1.0\n",
            "m:\n  - until: 2026-13-01\n    input: 1.0\n",
            "m:\n  - from: 2026-12-10\n    until: 2026-12-01\n    input: 1.0\n",
            "m:\n  - until: 2026-12-01\n    input: 1.0\n  - from: 2026-12-01\n    input: 2.0\n",
            "m:\n  - from: 2026-01-01\n    until: 2026-01-31\n    input: 1.0\n  - from: 2026-01-15\n    until: 2026-02-15\n    input: 2.0\n",
            "m:\n  - until: 2026-11-30\n    input: 1.0\n  - until: 2026-12-31\n    input: 2.0\n",
            "m:\n  - from: 2026-11-01\n    input: 1.0\n  - from: 2026-12-01\n    input: 2.0\n",
            "m:\n  - from: 2026-12-01\n",
            "m:\n  - from: 2026-12-01\n    input: 1.0\n    input: 2.0\n",
            "m:\n  - from: 2026-12-01\n    from: 2026-12-02\n    input: 1.0\n",
            "m:\n  - from: 2026-12-01\n    unknown_key: 1.0\n",
            "m:\n  - from: 2026-12-01\n    input: abc\n",
            "m:\n  - from: 2026-12-01\n    input: -1.0\n",
            "m:\n  - from: 2026-12-01\n    input: nan\n",
            "m:\n  input: 1.0\n  - from: 2026-12-01\n    input: 2.0\n",
            "m:\n  - until: 2026-11-30\n    input: 1.0\n  input: 2.0\n",
            "m:\n  - until: 2026-11-30\n      input: 1.0\n",
            "m:\n  -\n  - from: 2026-12-01\n    input: 1.0\n",
            "m:\n\t- from: 2026-12-01\n\t  input: 1.0\n",
        ]
        for case in invalid_cases:
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    parse_rates_yaml(case)

    def test_pyyaml_boundary_cases(self):
        # bool・datetime・null 日付・非有限値・8進数・60進数・先頭0整数・非数値文字列を拒否すること
        invalid_pyyaml_cases = [
            "m:\n  input: true\n",
            "m:\n  input: false\n",
            "m:\n  - from: 2026-12-01\n    input: true\n",
            "true:\n  input: 1.0\n",
            "yes:\n  input: 1.0\n",
            "123:\n  input: 1.0\n",
            "m:\n  - from: 2026-12-01T00:00:00\n    input: 1.0\n",
            "m:\n  - from: 2026-12-01 12:30:00\n    input: 1.0\n",
            "m:\n  - from: null\n    until: 2026-12-31\n    input: 1.0\n",
            "m:\n  input: .inf\n",
            "m:\n  input: -.inf\n",
            "m:\n  input: 010\n",
            "m:\n  input: 08\n",
            "m:\n  input: 0x10\n",
            "m:\n  input: 0o10\n",
            "m:\n  input: 0b10\n",
            "m:\n  input: 1:30\n",
            "m:\n  input: 1:30.5\n",
            "m:\n  input: \"1.5\"\n",
            "- input: 1.0\n",
            "m: []\n",
            "m: {}\n",
        ]
        for case in invalid_pyyaml_cases:
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    parse_rates_yaml(case)

        # 指数表記 (1e-6) と 0 は数値として受け付ける
        parsed = parse_rates_yaml("m:\n  input: 1e-6\n  output: 0\n")
        self.assertAlmostEqual(parsed["m"]["input"], 1e-6, places=12)
        self.assertEqual(parsed["m"]["output"], 0.0)

        # コメントのみ / 空文字列は空辞書を返す
        self.assertEqual(parse_rates_yaml("# comment only\n"), {})

    def test_ai_metrics_rates_file_env_override_and_priority(self):
        custom_rates_path = os.path.join(self.test_dir, "custom-rates.yaml")
        with open(custom_rates_path, "w", encoding="utf-8") as f:
            f.write(
                "custom-model-x:\n"
                "  input: 10.0\n"
                "  output: 20.0\n"
            )

        with mock.patch.dict(os.environ, {RATES_ENV_VAR: custom_rates_path}, clear=False):
            collector = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=True,
            )
            self.assertEqual(collector.rates_file, custom_rates_path)
            self.assertAlmostEqual(
                collector.calculate_cost_usd("custom-model-x-high", input_tokens=100_000, output_tokens=50_000),
                2.0,
                places=8,
            )

        with mock.patch.object(rates_mod, "default_rates_file", wraps=rates_mod.default_rates_file) as mock_def:
            collector_explicit = MetricsCollector(
                state_file=self.state_file,
                vm_url="http://localhost:8427",
                dry_run=True,
                rates_file=custom_rates_path,
            )
            mock_def.assert_not_called()
            self.assertEqual(collector_explicit.rates_file, custom_rates_path)

        with mock.patch.dict(os.environ, {"AUTOPILOT_RATES": "/should/not/be/used"}, clear=False):
            os.environ.pop(RATES_ENV_VAR, None)
            with mock.patch("ai_agent_metrics.rates.os.path.exists", side_effect=lambda p: p == DEFAULT_ETC_RATES_PATH):
                self.assertEqual(default_rates_file(), DEFAULT_ETC_RATES_PATH)

            fallback_repo = os.path.join(self.test_dir, "repo", "nix", "hosts", "atelier", "rates.yaml")
            with (
                mock.patch("ai_agent_metrics.rates.os.path.exists", return_value=False),
                mock.patch("ai_agent_metrics.rates._find_repo_rates_file", return_value=fallback_repo),
            ):
                self.assertEqual(default_rates_file(), fallback_repo)


if __name__ == "__main__":
    unittest.main()
