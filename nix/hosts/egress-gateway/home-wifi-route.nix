# 家の Wi-Fi 側 LAN (192.168.1.0/24) への静的経路を宣言する。
#
# egress-gateway (LXC 220) は eth1 (10.20.1.30/24, Gateway 10.20.1.1) と
# eth2 (192.168.5.220/24, Gateway なし) を持つ。
# 現行経路では 192.168.1.0/24 宛てが SDN 側 (eth1 / 10.20.1.1) に向かうため、
# 実機 (Pi) への疎通を確保する目的で eth2 から ER605 (192.168.5.1) 経由の静的経路を足す。
#
# 実ネットワーク設定は cloud-init ではなく PVE 自動生成の /etc/systemd/network/eth2.network である。
# 本体は書き換えず、systemd-networkd の drop-in で [Route] だけを追加する。
{
  pkgs,
  ...
}:

let
  eth2Network = "/etc/systemd/network/eth2.network";
  destinationCidr = "192.168.1.0/24";
  gateway = "192.168.5.1";
  interface = "eth2";
  probeAddress = "192.168.1.1";

  dropInRelPath = "systemd/network/eth2.network.d/10-home-wifi-route.conf";
  dropInContent = ''
    [Route]
    Destination=${destinationCidr}
    Gateway=${gateway}
  '';
in
{
  environment.etc.${dropInRelPath}.text = dropInContent;

  # PVE が生成するファイル名が変わると drop-in は networkd に黙って無視される。
  # また environment.etc の drop-in 追加は nixos-rebuild switch だけでは自動再読み込みされない。
  # systemd-networkd の再起動を避けつつ networkctl reload で反映し、
  # 対象ファイルと実経路 (via 192.168.5.1 かつ dev eth2) の存在を検証して失敗が見えるようにする。
  #
  # 注意: このユニットが failed になると、modules/auto-upgrade-rollback.nix がシステムを
  # 不健全とみなして新世代を巻き戻す。LXC 再作成等でファイル名が変わると、直すまで
  # 無関係な自動更新 (セキュリティ更新を含む) も毎回巻き戻される。
  # またロールバック時は drop-in が消えるだけではカーネルの経路が残りうるため、
  # 戻した後は networkctl reload と経路確認を行う。
  systemd.services.home-wifi-route = {
    description = "Apply and verify LAN route to ${destinationCidr} via ${gateway} dev ${interface}";
    wantedBy = [ "multi-user.target" ];
    after = [
      "systemd-networkd.service"
      "network-online.target"
    ];
    wants = [ "network-online.target" ];
    restartTriggers = [
      (pkgs.writeText "egress-gateway-home-wifi-route-drop-in" dropInContent)
    ];
    path = with pkgs; [
      coreutils
      systemd
      iproute2
      gnugrep
    ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      if [ ! -f ${eth2Network} ]; then
        echo "ERROR: ${eth2Network} が見つからない。ファイル名変更により drop-in が効かない。" >&2
        exit 1
      fi

      networkctl reload

      for _ in 1 2 3 4 5; do
        if ip -4 route show ${destinationCidr} | grep -Eq "via ${gateway}([[:space:]]|$)" \
          && ip -4 route show ${destinationCidr} | grep -Eq "dev ${interface}([[:space:]]|$)" \
          && ip -4 route get ${probeAddress} | grep -Eq "via ${gateway}([[:space:]]|$)" \
          && ip -4 route get ${probeAddress} | grep -Eq "dev ${interface}([[:space:]]|$)"; then
          echo "OK: ${destinationCidr} via ${gateway} dev ${interface} が有効である。"
          exit 0
        fi
        sleep 1
      done

      echo "ERROR: ${destinationCidr} via ${gateway} dev ${interface} がルーティングテーブルに反映されていない。" >&2
      ip -4 route show ${destinationCidr} >&2 || true
      ip -4 route get ${probeAddress} >&2 || true
      exit 1
    '';
  };
}
