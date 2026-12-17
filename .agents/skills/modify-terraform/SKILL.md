---
name: modify-terraform
description: Reference of directories, commands, and pitfalls for changing Terraform/Terragrunt resources (Proxmox VM/LXC, SDN, Talos, Cloudflare) in this repo.
---

# Terraform 資材の変更

## 正のファイル

- `terraform/root.hcl`: 共通の provider・SOPS 復号・ローカル state 設定
- `terraform/truenas/terragrunt.hcl`: TrueNAS 独自の provider・SOPS 復号設定（`terraform/truenas/secrets.yaml`）
- `terraform/cloudflare/terragrunt.hcl`: Cloudflare 独自設定（SOPS 不使用、`terraform/cloudflare/secrets.local.yaml` を使用。手順は `terraform/cloudflare/README.md`）
- `terraform/pve/hosts-secrets/main.tf`: PVE ホストへの LXC 向けファイル配置（`ssh_host_ed25519_key`, `sops-age-key.txt`, `access-tokens-env`）
- `terraform/vpc/modules/nix-lxc/main.tf`: NixOS LXC 共通モジュール

## 検証・確認コマンド

```bash
export PATH=$HOME/.nix-profile/bin:$PATH

# 差分確認
terragrunt --working-dir terraform/vpc/<zone> plan

# フォーマット・静的検証一式 (hcl format + tflint + validate をダミーシークレットで実行)
bash scripts/validate-tf.sh
terragrunt hcl format
```

## IP アドレスの決め方

- 割当済み IP は対象ゾーンの `.tf` ファイルを grep して重複がないか確認する
- 新規ホストを作ったら `.ssh/ssh_config` にも `Host` を追記する

## 注意点・既知の罠

- state はローカル管理（`terraform/root.hcl` 参照）でリモートバックエンド未導入のため、state ファイルを壊す操作は厳禁
- BGP EVPN Controller は Terraform 管理外。Proxmox GUI (Datacenter > SDN > Controllers) で手動管理する
- LXC への SSH 公開鍵は `trimspace` 済みの `public_key_openssh` を渡す（`public_key_pem` ではない）
- NixOS LXC のプロビジョニングファイル（`ssh_host_ed25519_key`・`sops-age-key.txt`・`access-tokens-env`）は `terraform/pve/hosts-secrets/main.tf` が PVE ホストに配置し、`terraform/vpc/modules/nix-lxc/main.tf` が `/var/lib/nix-provisioning` に mount する（VM は cloud-config）。鍵関連の変更は [[sops-secrets]] を参照
- `terraform/cloudflare` は `terraform/root.hcl` を使わず、`terraform/cloudflare/secrets.local.yaml`（雛形は `terraform/cloudflare/secrets.local.yaml.example`）で認証する
