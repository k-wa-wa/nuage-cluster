# 開発用サーバーのポートを家の LAN に開ける。
#
# vertfx をワークツリーごとに別のポートで立ち上げ、iPhone・iPad から画面を確かめるために使う。
{ ... }:

let
  # 家の LAN (vmbr0)。家の中からは直接、出先からは別サーバーの Tailscale (subnet router) 経由でここに来る。
  lanAddress = "192.168.5.252";
  lanSubnet = "192.168.5.0/24";

  # vertfx の開発サーバーがワークツリーごとに割り当てるポート範囲。
  portRange = "8787:8797";
in
{
  # SDN (10.20.1.0/24) には開けない。k8s 上のワークロードから開発サーバーへ届かないようにする。
  # 出先からの接続は subnet router が送信元を自分の LAN アドレスに変換 (SNAT) するので、この規則で通る。
  # LAN 側の NIC 名は cloud-init が付けるので、インターフェース名ではなく宛先と送信元で絞る。
  networking.firewall.extraCommands = ''
    iptables -A nixos-fw -p tcp -d ${lanAddress} -s ${lanSubnet} --dport ${portRange} -j nixos-fw-accept
  '';
}
