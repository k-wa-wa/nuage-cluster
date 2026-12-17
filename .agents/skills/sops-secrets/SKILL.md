---
name: sops-secrets
description: Reference of how SOPS-encrypted secrets are wired into Terraform, NixOS (sops-nix), and Kubernetes (Argo CD CMP), and how to verify decryption failures.
---

# SOPS シークレットの配線と確認手段

平文テンプレートの作成までを AI が担当し、暗号化・本番値の設定はユーザーに依頼する。新規テンプレートを作る際は、そのまま使っても問題ないランダム値をセットしておく。

## 仕組みの参照先

- **全体ルールと受信者**: `.sops.yaml`（新規 `secrets.yaml` を作る場合は `creation_rules` に `path_regex` を追加し、`admin_key` と `master_key` に加えて利用側の鍵を入れる）
- **Terraform**: `terraform/root.hcl`、`terraform/truenas/terragrunt.hcl`（注: `terraform/cloudflare/terragrunt.hcl` は SOPS ではなく `terraform/cloudflare/secrets.local.yaml` を使う）
- **NixOS (sops-nix)**: `nix/modules/sops.nix`（`/var/lib/nix-provisioning/sops-age-key.txt` のみを使用）、`scripts/gen-host-age-keys.sh` → `terraform/pve/hosts-secrets/sops-age-keys.yaml`
  - LXC への鍵配布は `terraform/pve/hosts-secrets/main.tf` と `terraform/vpc/modules/nix-lxc/main.tf`、VM への配布は `terraform/vpc/zone-private-k8s/bluray-extractor.tf`・`terraform/vpc/zone-dev/atelier.tf`
  - `egress-gateway`・`chaos-monitor`・`lm-server` には `sops-age-key.txt` が無い
- **Kubernetes (Argo CD CMP)**: `manifests/bootstrap/argocd/avp-cmp-plugin.yaml`（コンテナ名 `argocd-vault-plugin-kustomize`）、`manifests/bootstrap/argocd/sops-replace.sh`、`manifests/bootstrap/argocd/kustomization.yaml`
  - 復号鍵 Secret (`sops-age-key`) の作成手順は `scripts/apply-apps.sh`

## ユーザーに依頼するコマンド

```bash
sops <file>                                # 編集 (復号 → エディタ → 再暗号化)
sops -e -i nix/hosts/<name>/secrets.yaml   # 新規テンプレートの暗号化
sops updatekeys <file>                     # 受信者変更後の再暗号化
```

## 確認・調査コマンド

```bash
# 全 SOPS ファイルの暗号化状態と .sops.yaml ルール一致を読み取り専用で検証
bash scripts/check-sops.sh

# NixOS ホストの復号鍵配置確認
ssh <host> "sudo ls -l /var/lib/nix-provisioning/sops-age-key.txt"

# Kubernetes 復号鍵と CMP ログの確認
export KUBECONFIG=terraform/vpc/zone-private-k8s/kubeconfig
kubectl get secret sops-age-key -n argocd
kubectl -n argocd logs deploy/argocd-repo-server -c argocd-vault-plugin-kustomize
```

- **Terraform 復号失敗時**: `terraform/secrets.yaml`（または `terraform/truenas/secrets.yaml`）に対象キーが存在するか、`scripts/check-sops.sh` で `.sops.yaml` と暗号化状態に問題がないかを確認する
- **NixOS 復号失敗時**: `/var/lib/nix-provisioning/sops-age-key.txt` が無ければ PVE ホスト側の `/var/lib/pve/<host>/sops-age-key.txt` と `terraform/pve/hosts-secrets/main.tf` の適用状況（VM は cloud-config）を確認する。`.sops.yaml` の対象ホスト鍵とも照合する
- **Kubernetes 復号失敗時**: `sops-age-key` Secret が無ければ `scripts/apply-apps.sh` の手順で再登録する。プレースホルダー構文 `<path:...#...>` の仕様は `manifests/bootstrap/argocd/sops-replace.sh` を確認する
