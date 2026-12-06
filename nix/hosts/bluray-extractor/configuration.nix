{ pkgs, lib, ... }:

{
  imports = [
    ./extract.nix
  ];

  environment.systemPackages = with pkgs; [
    usbutils
    lsof
  ];

  # SSH のホスト鍵・PQ Age 秘密鍵は Terraform の cloud-config (terraform/vpc/zone-private-k8s/bluray-extractor.tf) が置く。
  # 公開鍵は .ssh/known_hosts にある。sops-nix の復号は modules/sops.nix により sops-age-key.txt のみを使う。
  services.openssh.hostKeys = [
    {
      path = "/var/lib/nix-provisioning/ssh_host_ed25519_key";
      type = "ed25519";
    }
  ];
}
