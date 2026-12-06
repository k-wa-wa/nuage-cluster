"""AI Agent メトリクス収集のオーケストレータ"""

import datetime
from pathlib import Path
import sys
import time

from . import prometheus, rates as rates_mod, state as state_mod
from .collectors import antigravity, autopilot, claude, codex, opencode, orca


class MetricsCollector:
    """各種 AI Agent の使用量メトリクスを差分収集し、VictoriaMetrics へ連携する"""

    def __init__(
        self,
        state_file: str,
        vm_url: str,
        dry_run: bool = False,
        verbose: bool = False,
        rates_file: str | None = None,
        rates: dict[str, dict[str, float] | list[dict[str, object]]] | None = None,
    ):
        self.state_file = state_file
        self.vm_url = vm_url.rstrip("/")
        self.dry_run = dry_run
        self.verbose = verbose
        self.has_errors = False
        self.active_autopilots: dict[str, int] = {}
        self._warned_unpriced_models: set[str] = set()
        if rates is not None:
            self.rates_file = rates_file or ""
            self.rates = rates
        else:
            self.rates_file = rates_file or rates_mod.default_rates_file()
            self.rates = rates_mod.load_rates(self.rates_file)
        self._rate_norm_map = rates_mod.build_rate_norm_map(self.rates)
        self.state = self._load_state()

    def log(self, msg: str) -> None:
        if self.verbose:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", file=sys.stderr)

    def warn(self, msg: str) -> None:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 警告: {msg}", file=sys.stderr)

    def error(self, msg: str) -> None:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] エラー: {msg}", file=sys.stderr)
        self.has_errors = True

    def _warn_unpriced_model(self, model: str) -> None:
        """単価未定義モデルの警告を出力（同一インスタンス内での重複出力を抑制）"""
        if model not in self._warned_unpriced_models:
            self._warned_unpriced_models.add(model)
            self.warn(f"単価未定義のモデル: {model} (コストを 0 として扱う)")

    def _resolve_model_rates(
        self,
        model: str,
        target_date: datetime.date | None = None,
    ) -> dict[str, float] | None:
        """モデル名と対象日付から対応する単価辞書を取得"""
        rate_key = rates_mod.match_model_rate_key(model, self.rates, norm_map=self._rate_norm_map)
        if rate_key is None:
            return None
        rate_entry = self.rates.get(rate_key)
        if rate_entry is None:
            return None
        return rates_mod.resolve_rate_for_date(rate_entry, target_date=target_date)

    def calculate_cost_usd(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read: int = 0,
        cache_creation: int = 0,
        unpriced_models: set[str] | None = None,
        usage_date: datetime.date | None = None,
    ) -> float:
        """トークン増分から USD コストを算出（100万トークンあたり単価）"""
        if input_tokens <= 0 and output_tokens <= 0 and cache_read <= 0 and cache_creation <= 0:
            return 0.0

        model_rates = self._resolve_model_rates(model, target_date=usage_date)
        if model_rates is None:
            if unpriced_models is not None:
                unpriced_models.add(model)
            else:
                self._warn_unpriced_model(model)
            return 0.0

        cost = (
            input_tokens * float(model_rates.get("input", 0.0))
            + output_tokens * float(model_rates.get("output", 0.0))
            + cache_read * float(model_rates.get("cache_read", 0.0))
            + cache_creation * float(model_rates.get("cache_creation", 0.0))
        ) / 1_000_000.0
        return round(cost, 10)

    def _backfill_cost_from_tokens(self, state_data: dict) -> None:
        state_mod.backfill_cost_from_tokens(self, state_data)

    def _load_state(self) -> dict:
        return state_mod.load_state(self)

    def _save_state(self) -> None:
        state_mod.save_state(self)

    def _commit_collected_metrics(
        self,
        temp_counters: dict[str, int],
        temp_costs: dict[str, float],
        temp_sessions: dict[str, int],
        temp_unpriced_models: set[str],
    ) -> None:
        state_mod.commit_collected_metrics(
            self, temp_counters, temp_costs, temp_sessions, temp_unpriced_models
        )

    def collect_claude(self) -> None:
        claude.collect_claude(self)

    def collect_antigravity(self) -> None:
        antigravity.collect_antigravity(self)

    def collect_codex(self) -> None:
        codex.collect_codex(self)

    def collect_opencode(self, db_path: Path | None = None) -> None:
        opencode.collect_opencode(self, db_path=db_path)

    def update_active_sessions(self) -> None:
        orca.update_active_sessions(self)

    def collect_orca_stats(self) -> None:
        orca.collect_orca_stats(self)

    def collect_autopilot_runs(self) -> None:
        autopilot.collect_autopilot_runs(self)

    def generate_prometheus_payload(self) -> str:
        return prometheus.generate_prometheus_payload(self)

    def send_to_victoriametrics(self, payload: str) -> None:
        prometheus.send_to_victoriametrics(self, payload)

    def run(self) -> None:
        """集計処理を実行し、結果を送信または出力"""
        start_time = time.time()
        self.log("メトリクス集計開始")

        self.update_active_sessions()
        self.collect_claude()
        self.collect_antigravity()
        self.collect_codex()
        self.collect_opencode()
        self.collect_orca_stats()
        self.collect_autopilot_runs()

        payload = self.generate_prometheus_payload()

        if self.dry_run:
            print(payload, end="")
            self.log(f"ドライラン完了 (処理時間: {time.time() - start_time:.3f}s)")
            if self.has_errors:
                sys.exit(1)
            return

        if payload.strip():
            self.send_to_victoriametrics(payload)
        else:
            self.log("メトリクスが空のため送信をスキップした")

        self._save_state()
        self.log(f"集計完了 (処理時間: {time.time() - start_time:.3f}s)")

        if self.has_errors:
            sys.exit(1)
