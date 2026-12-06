"""Prometheus Exposition Format 生成と VictoriaMetrics 送信"""

import urllib.error
import urllib.request

from . import rates as rates_mod
from .context import escape_prometheus_label
from .state import MODEL_LABEL_RE


def generate_prometheus_payload(collector) -> str:
    """Prometheus Exposition Format のテキストを生成"""
    lines = []
    counters = collector.state.get("counters", {})

    # 1. tokens
    token_data = counters.get("tokens", {})
    if token_data:
        lines.append("# HELP nuage_ai_agent_tokens_total Total tokens used by AI agents")
        lines.append("# TYPE nuage_ai_agent_tokens_total counter")
        for k in sorted(token_data.keys()):
            lines.append(f"nuage_ai_agent_tokens_total{{{k}}} {token_data[k]}")

    # モデル名の正規化と単価の有無の判定をコスト計算と共有する
    models = {match.group(1) for key in token_data if (match := MODEL_LABEL_RE.search(key))}
    if models:
        today = rates_mod._local_today()
        lines.append("# HELP nuage_ai_agent_model_rate_configured Whether the model has a configured price")
        lines.append("# TYPE nuage_ai_agent_model_rate_configured gauge")
        for model in sorted(models):
            configured = int(collector._resolve_model_rates(model, target_date=today) is not None)
            lines.append(
                f'nuage_ai_agent_model_rate_configured{{model="{escape_prometheus_label(model)}"}} {configured}'
            )

    # 2. cost_usd
    cost_data = counters.get("cost_usd", {})
    if cost_data:
        lines.append("# HELP nuage_ai_agent_cost_usd_total Total cost in USD used by AI agents")
        lines.append("# TYPE nuage_ai_agent_cost_usd_total counter")
        for k in sorted(cost_data.keys()):
            lines.append(f"nuage_ai_agent_cost_usd_total{{{k}}} {rates_mod.format_usd(cost_data[k])}")

    # 3. sessions
    session_data = counters.get("sessions", {})
    if session_data:
        lines.append("# HELP nuage_ai_agent_sessions_total Total sessions started by AI agents")
        lines.append("# TYPE nuage_ai_agent_sessions_total counter")
        for k in sorted(session_data.keys()):
            lines.append(f"nuage_ai_agent_sessions_total{{{k}}} {session_data[k]}")

    # 4. duration
    duration_data = counters.get("duration", {})
    if duration_data:
        lines.append("# HELP nuage_ai_agent_session_duration_seconds_total Total duration of AI agent sessions in seconds")
        lines.append("# TYPE nuage_ai_agent_session_duration_seconds_total counter")
        for k in sorted(duration_data.keys()):
            lines.append(f"nuage_ai_agent_session_duration_seconds_total{{{k}}} {duration_data[k]}")

    # 5. autopilot runs
    runs_data = counters.get("autopilot_runs", {})
    if runs_data:
        lines.append("# HELP nuage_ai_agent_autopilot_runs_total Total autopilot runs by result")
        lines.append("# TYPE nuage_ai_agent_autopilot_runs_total counter")
        for k in sorted(runs_data.keys()):
            lines.append(f"nuage_ai_agent_autopilot_runs_total{{{k}}} {runs_data[k]}")

    # 6. autopilot active
    if collector.active_autopilots:
        lines.append("# HELP nuage_ai_agent_autopilot_active Whether an autopilot task is currently running (1 for running)")
        lines.append("# TYPE nuage_ai_agent_autopilot_active gauge")
        for k in sorted(collector.active_autopilots.keys()):
            lines.append(f"nuage_ai_agent_autopilot_active{{{k}}} {collector.active_autopilots[k]}")

    if lines:
        lines.append("")
    return "\n".join(lines)


def send_to_victoriametrics(collector, payload: str) -> None:
    """VictoriaMetrics へ HTTP POST で送信"""
    if not payload.strip():
        collector.log("送信すべきメトリクスがありません")
        return

    url = f"{collector.vm_url}/api/v1/import/prometheus"
    collector.log(f"VictoriaMetrics へ送信中: {url}")

    req = urllib.request.Request(
        url,
        data=payload.encode("utf-8"),
        headers={"Content-Type": "text/plain"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            status = resp.status
            if status in (200, 204):
                collector.log(f"送信成功 (HTTP {status})")
            else:
                raise RuntimeError(f"予期しないステータスコード: HTTP {status}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP エラー ({e.code}): {body}") from e
    except Exception as e:
        raise RuntimeError(f"VictoriaMetrics への接続失敗: {e}") from e
