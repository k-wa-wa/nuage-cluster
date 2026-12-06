{ ... }:

{
  # PQ Age 秘密鍵 (/var/lib/nix-provisioning/sops-age-key.txt) を sops-nix の復号鍵として読み込む。
  # ステップ 2-C で全 SOPS ファイルを age1pq1... へ再暗号化するまでは sshKeyPaths の既定値
  # (ssh_host_ed25519_key) と併用し、旧暗号文の復号も維持する。
  sops.age.keyFile = "/var/lib/nix-provisioning/sops-age-key.txt";
}
