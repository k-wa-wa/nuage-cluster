{ lib, ... }:

{
  # PQ Age 秘密鍵 (/var/lib/nix-provisioning/sops-age-key.txt) のみを sops-nix の復号鍵として使う。
  # SSH ホスト鍵 (ssh_host_ed25519_key) からの自動変換フォールバックは停止し、sshd / SPIRE 専用に戻す。
  sops.age.keyFile = "/var/lib/nix-provisioning/sops-age-key.txt";
  sops.age.sshKeyPaths = lib.mkForce [ ];
}
