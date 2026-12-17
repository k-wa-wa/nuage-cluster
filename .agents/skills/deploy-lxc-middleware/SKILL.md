---
name: deploy-lxc-middleware
description: Workflow for defining, deploying, debugging, and verifying NixOS LXC middleware on Proxmox using Terraform.
---

# NixOS LXC ミドルウェアクラスタの構築

個別の手段・コマンドは [[modify-nix-host]]・[[modify-terraform]]・[[sops-secrets]] を参照し、ここでは構築フェーズの順序と固有の作業のみ定義する。

## フェーズ 1: 設計と実装 (AI)

1. **NixOS 設定の定義**: `nix/hosts/<name>/` を作成する（`configuration.nix`・`<middleware>.nix`・平文テンプレートの `secrets.yaml`）
2. **flake への登録**: `nix/flake.nix` の `nixosConfigurations` に各ノードを追加し、`networking.hostName`、および必要に応じ `nix/modules/common.nix`・`nix/modules/sops.nix` を読み込ませる
3. **シークレットの配線**: `.sops.yaml` の `creation_rules`、および `scripts/gen-host-age-keys.sh`・`terraform/pve/hosts-secrets/main.tf` の対象ホストへ追加する（[[sops-secrets]]）
4. **Terraform 定義の作成**: `terraform/vpc/modules/nix-lxc/main.tf` を使って対象ゾーンに LXC リソースを定義し、IP 重複確認と `.ssh/ssh_config` への `Host` 追記を行う（[[modify-terraform]]）
5. **ローカルビルド検証**: [[modify-nix-host]] のコマンドで評価エラーが無いことを確認する

## フェーズ 2: ユーザーによる初期適用 (User)

ユーザーに以下をまとめて依頼する:

1. ホスト鍵・PQ Age 鍵の生成（`scripts/gen-host-keys.sh`・`scripts/gen-host-age-keys.sh`）と、`secrets.yaml` への本番値設定・SOPS 暗号化（[[sops-secrets]]）
2. git commit & push
3. `terragrunt apply` で `terraform/pve/hosts-secrets` と対象ゾーンを適用し、LXC を起動する（[[modify-terraform]]）

## フェーズ 3: 動作検証とデバッグ (AI)

コンテナ起動後、[[modify-nix-host]] の一時適用とデバッグ手段で仕様を満たすまで「ソース修正 → 一時適用 → 検証」を繰り返す。

## フェーズ 4: 最終適用と動作確認 (User / AI)

1. **確定版の commit & push (User)**
2. **本適用の確認 (AI)**: 各ノードで `nixos-upgrade.service` をトリガーし、master の最新 flake が適用されることを確認する（[[modify-nix-host]]）
3. **最終動作確認 (AI)**: サービス起動状況・エンドポイント疎通を確認する
