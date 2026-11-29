# SPIRE Agent (sshpop + unix / systemd workload attestor) を常駐させる NixOS モジュール。
#
# - Server の X.509 検証には git 管理下の固定ルート CA 証明書 (trust_bundle_path) を使い、
#   insecure_bootstrap は行わない。
# - ただし同ディレクトリの spire-upstream-ca.crt がまだ git に置かれていない間 (かつ trustBundlePath 未指定時) は、
#   稼働中の Agent/spiffe-helper を止めないよう従来の insecure_bootstrap = true を維持する。
# - Server 側がメモリ中間 CA + 作り捨てデータストア前提のため、data_dir は /run/spire/agent (揮発領域) に置き、
#   再起動時は ExecStartPre で掃除して再アテストする。
# - sshpop が読むホスト秘密鍵 (/var/lib/nix-provisioning/ssh_host_ed25519_key, 0600 root:root) は
#   systemd の LoadCredential で安全なクレデンシャル領域に読み込み、spire-agent ユーザーのまま参照する。
# - ホスト証明書やルート CA 証明書がまだ git に置かれていない間もビルド・起動を落とさないよう ConditionPathExists で待つ。
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.services.nuage.spireAgent;
  dataDir = "/run/spire/agent";
  socketDir = builtins.dirOf cfg.socketPath;
  defaultTrustBundleFile = ./spire-upstream-ca.crt;
  defaultTrustBundleTarget = "/etc/spire/upstream-ca.crt";
  hasDefaultTrustBundle = builtins.pathExists defaultTrustBundleFile;
  effectiveTrustBundlePath =
    if cfg.trustBundlePath != null then
      cfg.trustBundlePath
    else if hasDefaultTrustBundle then
      defaultTrustBundleTarget
    else
      null;
  useTrustBundle = effectiveTrustBundlePath != null;

  agentConf = pkgs.writeText "spire-agent.conf" ''
    agent {
      data_dir = "${dataDir}"
      log_level = "${cfg.logLevel}"
      server_address = "${cfg.serverAddress}"
      server_port = "${toString cfg.serverPort}"
      socket_path = "${cfg.socketPath}"
      trust_domain = "${cfg.trustDomain}"
    ${lib.optionalString useTrustBundle ''
      trust_bundle_path = "${effectiveTrustBundlePath}"
      trust_bundle_format = "pem"
      rebootstrap_mode = "always"
      rebootstrap_delay = "10s"
    ''}${
      lib.optionalString (!useTrustBundle) ''
        insecure_bootstrap = true
      ''
    }}

    plugins {
      KeyManager "memory" {
        plugin_data {}
      }

      NodeAttestor "sshpop" {
        plugin_data {
          host_key_path = "$CREDENTIALS_DIRECTORY/ssh_host_ed25519_key"
          host_cert_path = "${cfg.hostCertPath}"
        }
      }

      WorkloadAttestor "unix" {
        plugin_data {}
      }

      WorkloadAttestor "systemd" {
        plugin_data {}
      }
    }
  '';
in
{
  options.services.nuage.spireAgent = {
    enable = lib.mkEnableOption "SPIRE Agent (sshpop + unix + systemd)";

    package = lib.mkPackageOption pkgs "spire-agent" { };

    trustDomain = lib.mkOption {
      type = lib.types.str;
      default = "nuage";
      description = "SPIFFE trust domain";
    };

    serverAddress = lib.mkOption {
      type = lib.types.str;
      default = "spire.wpcapp.net";
      description = "接続先 SPIRE Server のホスト名または IP";
    };

    serverPort = lib.mkOption {
      type = lib.types.port;
      default = 443;
      description = "接続先 SPIRE Server のポート";
    };

    socketPath = lib.mkOption {
      type = lib.types.path;
      default = "/run/spire/sockets/agent.sock";
      description = "Workload API ソケットのパス";
    };

    hostKeyPath = lib.mkOption {
      type = lib.types.path;
      default = "/var/lib/nix-provisioning/ssh_host_ed25519_key";
      description = "sshpop ノードアテステーションに使う SSH ホスト秘密鍵のパス";
    };

    hostCertPath = lib.mkOption {
      type = lib.types.path;
      description = "sshpop ノードアテステーションに使う署名済み SSH ホスト証明書のパス";
    };

    trustBundlePath = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "SPIRE Server の検証に使う固定ルート CA 証明書 (PEM) のパス (null の場合は spire-upstream-ca.crt の有無で切り替える)";
    };

    logLevel = lib.mkOption {
      type = lib.types.enum [
        "debug"
        "info"
        "warn"
        "error"
      ];
      default = "info";
      description = "SPIRE Agent のログレベル";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.etc = lib.mkIf (cfg.trustBundlePath == null && hasDefaultTrustBundle) {
      "spire/upstream-ca.crt".source = defaultTrustBundleFile;
    };

    users.users.spire-agent = {
      isSystemUser = true;
      group = "spire-agent";
    };
    users.groups.spire-agent = { };

    systemd.tmpfiles.rules = [
      "d /run/spire 0755 root root - -"
      "d ${dataDir} 0700 spire-agent spire-agent - -"
      "d ${socketDir} 0750 spire-agent spire-agent - -"
    ];

    systemd.services.spire-agent = {
      description = "SPIRE Agent (sshpop + unix + systemd)";
      wantedBy = [ "multi-user.target" ];
      after = [
        "dbus.socket"
        "network-online.target"
        "systemd-tmpfiles-setup.service"
      ];
      wants = [ "network-online.target" ];

      unitConfig = {
        ConditionPathExists = [
          cfg.hostKeyPath
          cfg.hostCertPath
        ]
        ++ lib.optional useTrustBundle effectiveTrustBundlePath;
      };

      restartTriggers = lib.optional (
        cfg.trustBundlePath == null && hasDefaultTrustBundle
      ) defaultTrustBundleFile;

      serviceConfig = {
        User = "spire-agent";
        Group = "spire-agent";
        LoadCredential = [ "ssh_host_ed25519_key:${cfg.hostKeyPath}" ];
        ExecStartPre = "${pkgs.writeShellScript "spire-agent-prep" ''
          rm -rf ${lib.escapeShellArg dataDir}/*
          rm -f ${lib.escapeShellArg cfg.socketPath}
        ''}";
        ExecStart = "${lib.getExe' cfg.package "spire-agent"} run -expandEnv -config ${agentConf}";
        Restart = "always";
        RestartSec = "5s";
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ReadWritePaths = [
          dataDir
          socketDir
        ];
      };
    };
  };
}
