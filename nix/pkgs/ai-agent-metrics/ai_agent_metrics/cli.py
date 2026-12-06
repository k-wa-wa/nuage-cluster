"""AI Agent 使用量メトリクス収集 CLI エントリポイント"""

import argparse
import os
from collections.abc import Sequence

from .collector import MetricsCollector
from .state import default_state_file


def build_parser() -> argparse.ArgumentParser:
    """CLI 引数パーサーを構築する"""
    parser = argparse.ArgumentParser(
        description="AI Agent 使用量メトリクスの収集と VictoriaMetrics 連携"
    )
    parser.add_argument(
        "--vm-url",
        default=os.environ.get("VICTORIAMETRICS_URL", "http://10.20.1.20:8427"),
        help="VictoriaMetrics のベースURL (既定: http://10.20.1.20:8427)",
    )
    parser.add_argument(
        "--state-file",
        default=default_state_file(),
        help="状態ファイルの保存パス",
    )
    parser.add_argument(
        "--rates-file",
        default=None,
        help=(
            "モデル単価定義ファイルのパス "
            "(既定: $AI_METRICS_RATES_FILE -> /etc/ai-agent-metrics/rates.yaml -> リポジトリ内の nix/hosts/atelier/rates.yaml)"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="VictoriaMetrics への送信を行わず、生成メトリクスを標準出力に表示する",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="詳細ログを出力する",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """CLI のエントリポイント"""
    parser = build_parser()
    args = parser.parse_args(argv)

    collector = MetricsCollector(
        state_file=args.state_file,
        vm_url=args.vm_url,
        dry_run=args.dry_run,
        verbose=args.verbose,
        rates_file=args.rates_file,
    )
    collector.run()


if __name__ == "__main__":
    main()
