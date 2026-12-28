# nuage-device-farm の中継役 (relay) を egress-gateway 上で常駐させる。
#
# - 待ち受けは SDN 側 IP (10.20.1.30:8090) のみとし、iptables で k8s 全 6 ノードからの接続に限定する。
# - mDNS 応答 (192.168.1.0/24:5353/udp -> 192.168.5.220:32768:60999/udp) のみ明示許可し、
#   5353/udp を受信側として広く開けない。
# - policy.yaml は nuage-device-farm flake input を直接参照し、写しを作らない。
# - StartLimitIntervalSec = 60 / StartLimitBurst = 5 を明示し、RestartSec = "5s" で
#   起動失敗を繰り返したときに activating (auto-restart) のまま留まらず failed へ落とす。
#   これにより auto-upgrade-rollback.nix の事後ヘルスチェックで異常を確実に検知して巻き戻せる。
{
  lib,
  nuageDeviceFarm,
  ...
}:

let
  listenIp = "10.20.1.30";
  listenPort = 8090;
  lanIp = "192.168.5.220";
  mdnsScanCidr = "192.168.1.0/24";
  mdnsPort = 5353;
  # 実機の net.ipv4.ip_local_port_range (32768 60999) に合わせる。
  ephemeralPortRange = "32768:60999";

  # Pod -> 10.20.1.30 は Cilium native routing + masquerade によりノード IP へ SNAT される想定のため、
  # controlplane 3 台 (.11-.13) と worker 3 台 (.16-.18) の全 6 ノードを許可する。
  k8sNodeIps = [
    "10.20.1.11"
    "10.20.1.12"
    "10.20.1.13"
    "10.20.1.16"
    "10.20.1.17"
    "10.20.1.18"
  ];
in
{
  users.users.device-farm-relay = {
    isSystemUser = true;
    group = "device-farm-relay";
  };

  users.groups.device-farm-relay = { };

  systemd.services.device-farm-relay = {
    description = "nuage-device-farm relay";
    wantedBy = [ "multi-user.target" ];
    after = [
      "network-online.target"
      "home-wifi-route.service"
    ];
    wants = [
      "network-online.target"
      "home-wifi-route.service"
    ];

    unitConfig = {
      # 既定値 (10s / 5 回) では RestartSec = 5s で上限に届かず auto-restart を繰り返す。
      StartLimitIntervalSec = 60;
      StartLimitBurst = 5;
    };

    environment = {
      LISTEN_ADDR = "${listenIp}:${toString listenPort}";
      POLICY_CONFIG_PATH = "${nuageDeviceFarm}/config/policy.yaml";
      SPIFFE_JWKS_URL = "https://spire-oidc.wpcapp.net/keys";
      SPIFFE_JWT_AUDIENCE = "device-farm-relay";
      ALLOWED_SERVER_SPIFFE_IDS = "spiffe://nuage/ns/nuage-device-farm/sa/device-farm-server";
      MDNS_SCAN_CIDR = mdnsScanCidr;
      NETWORK_NAME = "lan";
    };

    serviceConfig = {
      User = "device-farm-relay";
      Group = "device-farm-relay";
      ExecStart = "${lib.getExe nuageDeviceFarm.packages.x86_64-linux.relay}";
      Restart = "on-failure";
      RestartSec = "5s";

      # 権限制限
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectControlGroups = true;
      # 非特権 LXC では未検証。226/NAMESPACE で失敗する場合は真っ先に緩和候補とする。
      ProtectProc = "invisible";
      ProcSubset = "pid";
      RestrictSUIDSGID = true;
      RestrictNamespaces = true;
      RestrictRealtime = true;
      LockPersonality = true;
      MemoryDenyWriteExecute = true;
      CapabilityBoundingSet = "";
      AmbientCapabilities = "";
      RestrictAddressFamilies = [
        "AF_INET"
        "AF_INET6"
        "AF_UNIX"
        "AF_NETLINK"
      ];
      SystemCallArchitectures = "native";
      SystemCallFilter = [
        "@system-service"
        "~@privileged"
        "~@resources"
      ];
      UMask = "0077";
    };
  };

  networking.firewall.extraCommands = ''
    ${lib.concatMapStrings (ip: ''
      iptables -A nixos-fw -p tcp -s ${ip} -d ${listenIp} --dport ${toString listenPort} -j nixos-fw-accept
    '') k8sNodeIps}
    iptables -A nixos-fw -p udp -s ${mdnsScanCidr} --sport ${toString mdnsPort} -d ${lanIp} --dport ${ephemeralPortRange} -j nixos-fw-accept
  '';
}
