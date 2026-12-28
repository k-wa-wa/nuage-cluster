# atelier で nuage-device-farm の CLI (dfarm) と Pi ログイン鍵を使えるようにする。
#
# - DEVICE_FARM_SERVER_URL / DEVICE_FARM_JWT_FILE は対話シェルだけでなく、
#   linger 有効の systemd --user ユニットにも DefaultEnvironment 経由で引き継ぐ。
#   orca-serve.service への明示継承は orca.nix で行う。
# - pi_debug_ssh_key は vertfx (flake = false) の SOPS ファイルを再暗号化せず参照し、
#   atelier 既存の sops-age-key.txt で /run/secrets/pi_debug_ssh_key (0400, nixos) へ配置する。
{
  config,
  nuageDeviceFarm,
  vertfx,
  ...
}:

{
  environment.systemPackages = [
    nuageDeviceFarm.packages.x86_64-linux.dfarm
  ];

  environment.variables = {
    DEVICE_FARM_SERVER_URL = "https://device-farm.wpcapp.net";
    DEVICE_FARM_JWT_FILE = "/run/device-farm-token/device-farm.jwt";
  };

  systemd.user.extraConfig = ''
    DefaultEnvironment="DEVICE_FARM_SERVER_URL=${config.environment.variables.DEVICE_FARM_SERVER_URL}" "DEVICE_FARM_JWT_FILE=${config.environment.variables.DEVICE_FARM_JWT_FILE}"
  '';

  sops.secrets.pi_debug_ssh_key = {
    sopsFile = "${vertfx}/secrets/pi-login-key.yaml";
    key = "pi_debug_ssh_key";
    owner = "nixos";
    mode = "0400";
  };
}
