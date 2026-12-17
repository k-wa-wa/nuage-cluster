---
name: modify-k8s-manifests
description: Reference of conventions, commands, and validation techniques for changing Kubernetes manifests managed by Argo CD (manifests/, ApplicationSet, kustomize, Talos).
---

# Kubernetes 資材の変更

障害調査は [[troubleshoot-k8s-app]]、シークレットの復号は [[sops-secrets]] を参照。

## 正のファイル

- `manifests/bootstrap/`: Cilium・namespace・Argo CD 本体（初期構築は `scripts/apply-apps.sh`）
- `manifests/bootstrap/argocd/root-app.yaml`: app of apps のルート Application（GitOps 管理対象外。spec 変更時は `kubectl apply -f manifests/bootstrap/argocd/root-app.yaml` で手動反映）
- `manifests/apps/appset-prod.yaml`: 本リポジトリ管理アプリ（`manifests/apps/<app>/overlays/prod`）を検出する ApplicationSet
- `manifests/apps/multi-repo-deploy.yaml`: 外部リポジトリのアプリ一覧（対象リポジトリ側の `k8s/overlays/prod` を参照）
- `manifests/apps/external-service/base/postgres.yaml`: PostgreSQL 向け Headless Service と EndpointSlice
- `manifests/bootstrap/argocd/kustomization.yaml`: Argo CD 固有設定（`argocd-vault-plugin-kustomize` CMP・EndpointSlice を除外対象外にした `resource.exclusions` 等）
- `manifests/apps/keel`: イメージ更新自動化
- `terraform/vpc/modules/k8s-cluster/talos.tf`: Talos / Kubernetes バージョン管理
- `manifests/bootstrap/cilium/kustomization.yaml`: Cilium バージョン管理

## 検証・確認・一時適用コマンド

```bash
export PATH=$HOME/.nix-profile/bin:$PATH
export KUBECONFIG=terraform/vpc/zone-private-k8s/kubeconfig

# レンダリング確認
kustomize build manifests/apps/<app>/overlays/prod

# 全マニフェスト検証 (nix-shell shebang を有効にするため直接実行する)
./manifests/lint.sh

# Argo CD SOPS 置換スクリプトの単体テスト
bash scripts/test-argocd-sops-cmp.sh

# Argo CD 同期状態の確認 (UI: https://argocd.wpcapp.net)
kubectl get applications -n argocd
kubectl describe application <app> -n argocd

# 一時デプロイでの検証 (selfHeal で巻き戻るため恒久対応にしない)
kubectl apply -k manifests/apps/<app>/overlays/prod

# Talos ノード確認
export TALOSCONFIG=terraform/vpc/zone-private-k8s/talosconfig
talosctl -e 192.168.5.200:50000 -n 10.20.1.11 services
talosctl -e 192.168.5.200:50000 -n 10.20.1.11 etcd status
```

## 注意点・既知の罠

- シークレットを含むマニフェストは Argo CD 同期時に CMP（`manifests/bootstrap/argocd/avp-cmp-plugin.yaml`・`manifests/bootstrap/argocd/sops-replace.sh`）が `<path:...#...>` を置換するため、手動 `kubectl apply -k` では復号されない（[[sops-secrets]]）
- `manifests/bootstrap/argocd/kustomization.yaml` の `resource.exclusions` は `external-service` 管理のため EndpointSlice を除外対象外にしてある。同種の設定変更時は影響を確認する
- Talos / Kubernetes のバージョンアップ時は CP → worker の順にローリングする
- 外部リポジトリアプリのマニフェスト変更は、このリポジトリではなく `~/ghq/github.com/k-wa-wa/<repo>` 側の `k8s/`（`k8s/overlays/prod` 等）を変更する
