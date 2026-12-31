# AI (agy) を使い捨ての箱 (bubblewrap) の中で 1 件ずつ動かし、k8s 上のアプリから呼べるようにする。
#
# - 特定のアプリに依存しない。使うアプリの SPIFFE ID を clients に足せば同じ形で呼べる。呼び方は ../../pkgs/agent-runner/server.ts にある。
# - agy は作業場所の外のファイルも確認なしに読む。nixos ユーザーのまま動かすと、Web ページに仕込まれた指示で
#   atelier の鍵類まで読まれうるため、専用ユーザーと箱で二重に分ける。
# - agy の本体とログインは nixos ユーザーのものを使う。どちらも起動時に読み込むので、
#   ログインし直したときは `systemctl restart agent-runner` が要る。
{
  lib,
  pkgs,
  ...
}:

let
  listenIp = "10.20.1.52";
  listenPort = 8850;
  agy = "/home/nixos/.local/bin/agy";
  tokenFile = "/home/nixos/.gemini/antigravity-cli/antigravity-oauth-token";

  # Pod からの接続は、Cilium の masquerade によりノードの IP で届く (egress-gateway の device-farm-relay と同じ)。
  k8sNodeIps = [
    "10.20.1.11"
    "10.20.1.12"
    "10.20.1.13"
    "10.20.1.16"
    "10.20.1.17"
    "10.20.1.18"
  ];

  configFile = pkgs.writeText "agent-runner.json" (
    builtins.toJSON {
      listen = listenIp;
      port = listenPort;
      inherit agy;
      model = "gemini-helium-medium";
      timeoutSec = 230;
      runtimeDir = "/run/agent-runner";
      jwksUrl = "https://spire-oidc.wpcapp.net/keys";
      audience = "agent-runner";
      maxConcurrent = 3;
      # agy の利用枠は開発と共用なので、アプリごとに 1 日の件数を抑える。
      clients = {
        "spiffe://nuage/ns/tabi/sa/tabi" = {
          runsPerDay = 100;
        };
      };
    }
  );
in
{
  users.users.agent-runner = {
    isSystemUser = true;
    group = "agent-runner";
  };
  users.groups.agent-runner = { };

  systemd.services.agent-runner = {
    description = "AI (agy) を隔離して動かし、アプリからの依頼に答える";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];

    unitConfig = {
      # setup.sh と agy のログインが済むまでは起動しない。
      ConditionPathExists = [
        agy
        tokenFile
      ];
      StartLimitIntervalSec = 60;
      StartLimitBurst = 5;
    };

    serviceConfig = {
      User = "agent-runner";
      Group = "agent-runner";
      ExecStart = "${lib.getExe (pkgs.callPackage ../../pkgs/agent-runner { })} ${configFile}";
      Restart = "on-failure";
      RestartSec = "5s";
      RuntimeDirectory = "agent-runner";
      RuntimeDirectoryMode = "0700";

      LoadCredential = "agy-token:${tokenFile}";
      ProtectHome = "tmpfs";
      BindReadOnlyPaths = agy;

      # ProtectKernelTunables・ProtectProc・PrivateDevices・RestrictNamespaces は付けない。
      # 付けると、箱が自分の名前空間と /proc を作れない。
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      PrivateTmp = true;
      RestrictSUIDSGID = true;
      RestrictRealtime = true;
      LockPersonality = true;
      CapabilityBoundingSet = "";
      AmbientCapabilities = "";
      UMask = "0077";
      MemoryMax = "4G";
      TasksMax = 1024;
    };
  };

  networking.firewall.extraCommands = lib.concatMapStrings (ip: ''
    iptables -A nixos-fw -p tcp -s ${ip} -d ${listenIp} --dport ${toString listenPort} -j nixos-fw-accept
  '') k8sNodeIps;
}
