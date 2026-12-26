# 家の Wi-Fi 側 LAN (192.168.1.0/24) への静的経路を宣言する。
#
# 観測した事実:
# - atelier (eth0: 10.20.1.52) から 192.168.1.0/24 へ SDN 経由で出すと、
#   宛先側には送信元 10.20.1.52 のまま届き、返信がルーター側で失われた。
# - 届かないのは server-1 に載ったホストだけで、nuc-1 / server-2 のホストからは届く。
#
# 推定 (server-1 の設定は未確認):
# - server-1 だけが vmbr1 で 192.168.1.0/24 に直結しており、
#   SNAT の効く vmbr11 を通らないためとみられる。
#
# そのため 192.168.1.0/24 宛てだけは LAN 側 (eth1) と ER605 (192.168.5.1) を通す。
#
# cloud-init が生成する /etc/systemd/network/10-cloud-init-eth1.network 本体は書き換えず、
# systemd-networkd の drop-in で [Route] だけを追加する。これにより default route・
# 10.20.1.0/24・192.168.5.0/24・名前解決を変えず、再起動や systemd-networkd の再起動後も
# networkd が経路を維持する。
{
  pkgs,
  ...
}:

let
  cloudInitEth1Network = "/etc/systemd/network/10-cloud-init-eth1.network";
  destinationCidr = "192.168.1.0/24";
  gateway = "192.168.5.1";
  probeAddress = "192.168.1.1";

  dropInRelPath = "systemd/network/10-cloud-init-eth1.network.d/10-home-wifi-route.conf";
  dropInContent = ''
    [Route]
    Destination=${destinationCidr}
    Gateway=${gateway}
  '';
in
{
  environment.etc.${dropInRelPath}.text = dropInContent;

  # cloud-init が書くファイル名が変わると drop-in は networkd に黙って無視される。
  # また environment.etc の drop-in 追加は nixos-rebuild switch だけでは自動再読み込みされない。
  # systemd-networkd の再起動を避けつつ networkctl reload で反映し、
  # 対象ファイルと実経路の存在を検証して失敗が見えるようにする。
  #
  # 注意: このユニットが failed になると、modules/auto-upgrade-rollback.nix がシステムを
  # 不健全とみなして新世代を巻き戻す。VM 作り直し等でファイル名が変わると、直すまで
  # 無関係な自動更新 (セキュリティ更新を含む) も毎回巻き戻される。
  # 直すときは、上の cloudInitEth1Network と dropInRelPath のファイル名を新しい名前に合わせる。
  systemd.services.home-wifi-route = {
    description = "Apply and verify LAN route to ${destinationCidr} via ${gateway}";
    wantedBy = [ "multi-user.target" ];
    after = [
      "systemd-networkd.service"
      "network-online.target"
    ];
    wants = [ "network-online.target" ];
    restartTriggers = [
      (pkgs.writeText "home-wifi-route-drop-in" dropInContent)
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
      if [ ! -f ${cloudInitEth1Network} ]; then
        echo "ERROR: ${cloudInitEth1Network} が見つからない。cloud-init のファイル名変更により drop-in が効かない。" >&2
        exit 1
      fi

      networkctl reload

      for _ in 1 2 3 4 5; do
        if ip -4 route show ${destinationCidr} | grep -Eq "via ${gateway}([[:space:]]|$)" \
          && ip -4 route get ${probeAddress} | grep -Eq "via ${gateway}([[:space:]]|$)"; then
          echo "OK: ${destinationCidr} via ${gateway} が有効である。"
          exit 0
        fi
        sleep 1
      done

      echo "ERROR: ${destinationCidr} via ${gateway} がルーティングテーブルに反映されていない。" >&2
      ip -4 route show ${destinationCidr} >&2 || true
      ip -4 route get ${probeAddress} >&2 || true
      exit 1
    '';
  };
}
