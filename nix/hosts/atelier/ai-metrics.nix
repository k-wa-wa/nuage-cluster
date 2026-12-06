# atelier 上で動く AI Agent の使用量メトリクスを収集し、VictoriaMetrics に送信する。
#
# Claude、Antigravity、Codex、OpenCode、Orca、autopilot の使用量を差分収集し、
# Prometheus exposition format で毎分 VictoriaMetrics (10.20.1.20:8427) へ投入する。
{ pkgs, ... }:

let
  user = "nixos";
  aiAgentMetricsPkg = pkgs.callPackage ../../pkgs/ai-agent-metrics { };
  ratesFile = "/etc/ai-agent-metrics/rates.yaml";
in
{
  # モデルごとの USD 単価定義ファイルを /etc/ai-agent-metrics/rates.yaml に配置する。
  environment.etc."ai-agent-metrics/rates.yaml".source = ./rates.yaml;

  systemd.user.timers.ai-agent-metrics-collector = {
    description = "AI Agent 使用量メトリクス定期収集タイマー";
    wantedBy = [ "timers.target" ];

    unitConfig = {
      ConditionUser = user;
    };

    timerConfig = {
      OnCalendar = "*:0/1";
      Persistent = true;
    };
  };

  systemd.user.services.ai-agent-metrics-collector = {
    description = "AI Agent 使用量メトリクス収集と VictoriaMetrics 連携";

    unitConfig = {
      ConditionUser = user;
    };

    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${aiAgentMetricsPkg}/bin/ai-agent-metrics-collector --rates-file ${ratesFile}";
    };
  };
}
