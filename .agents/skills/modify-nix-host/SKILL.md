---
name: modify-nix-host
description: Reference of commands and techniques for changing, validating, applying, and debugging NixOS host configurations (nix/hosts, nix/modules, flake.nix).
---

# NixOS ホスト資材の変更

新規クラスタの構築フロー全体は [[deploy-lxc-middleware]]、シークレットの配線は [[sops-secrets]] を参照。

## 正のファイル

- `nix/flake.nix`: 全ホストの `nixosConfigurations` 定義（`networking.hostName` をここで指定）
- `nix/hosts/base-lxc/configuration.nix`・`nix/hosts/base-vm/configuration.nix`: LXC / VM ベースイメージ構成
- `nix/modules/common.nix`: 共通モジュール（`autoUpgrade` の設定等）
- `nix/modules/bootstrap.nix`: 初回起動時の自己切り替え・`bootstrap-second-switch`
- `nix/modules/sops.nix`: sops-nix の復号鍵設定

## 検証・適用・デバッグコマンド

```bash
# 全ホストの flake check とドライランビルド
bash scripts/validate-nix.sh

# 個別ホストの評価エラー検出 (ビルドせず確認)
nix build ./nix#nixosConfigurations.<host>.config.system.build.toplevel --dry-run

# flake input の更新 (例: nix-config)
nix flake update nix-config --flake ./nix

# 手動での即時適用 (ssh_config のホスト名が使える)
nixos-rebuild switch --flake ./nix#<host> --target-host <host> --use-remote-sudo

# デバッグ用の一時適用 (コミットせずにリモート検証する場合)
rsync -avz --exclude=".git" ./nix/ <host>:/tmp/nix/
ssh <host> "sudo nixos-rebuild switch --flake /tmp/nix#<hostname> --option eval-cache false"

# サービス・アップグレードログの確認
ssh <host> "systemctl status <service>"
ssh <host> "journalctl -u <service> -n 50 --no-pager"
ssh <host> "journalctl -u nixos-upgrade.service -n 50 --no-pager"
```

- 一時適用で検証した後は、必ずソースを確定して GitOps 経路で本適用する
- `nix/` を master に push すると `.github/workflows/nix-images.yaml` が `base-lxc` / `base-vm` をビルド・公開する

## 注意点・既知の罠

- `autoUpgrade` は GitHub tarball 取得時の rate limit 対策として `/var/lib/nix-provisioning/access-tokens-env` を読み込む（`nix/modules/common.nix`）。rate limit エラー時はこのファイルの存在を確認する
- sops-nix の復号失敗時は `/var/lib/nix-provisioning/sops-age-key.txt` と [[sops-secrets]] を確認する
- `/run/<middleware>` 等のディレクトリ不在でソケット・PID ファイル作成に失敗しクラッシュすることがある。配置先を `/tmp` 等に退避させる
- NixOS モジュールが生成する設定ファイル (YAML 等) の属性ネストがミドルウェアの期待と合わないことがある。生成物を直接開いて確認する
- `nix/hosts/loadbalancer/keepalived.nix` は `nopreempt` 設定。VIP の動きを検証する際は state 遷移 (MASTER/BACKUP) のログを確認する
- 初回起動後に新規ユニットが `inactive (dead)` のままになる場合（`nix/modules/bootstrap.nix` の `bootstrap-second-switch` 参照）は次で起動させる:
  ```bash
  ssh <host> "sudo systemctl start multi-user.target"
  ```
