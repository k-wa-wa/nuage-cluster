---
name: troubleshoot-k8s-app
description: Reference of investigation techniques for apps running on the cluster - locating the source repo, tracing the network path, reading logs across k8s / Argo CD / NixOS layers.
---

# クラスタ上のアプリの障害調査

ソース修正による本対応は [[modify-k8s-manifests]]・[[modify-nix-host]]・[[modify-terraform]] を参照。

## ソースコードの特定

- **本リポジトリ管理アプリ**: `manifests/apps/<app>/`
- **外部リポジトリアプリ**: `manifests/apps/multi-repo-deploy.yaml` で対象リポジトリを確認し、`~/ghq/github.com/k-wa-wa/<repo>` 側の `k8s/overlays/prod` を参照する
- **ミドルウェア**: `nix/hosts/<name>/`（[[modify-nix-host]]）

## k8s 層の調査コマンド

```bash
export KUBECONFIG=terraform/vpc/zone-private-k8s/kubeconfig

kubectl get pods -A | grep -v Running
kubectl get applications -n argocd
kubectl describe application <app> -n argocd
kubectl -n <ns> logs <pod> [-c <container>] [--previous]
kubectl -n <ns> describe pod <pod>
kubectl -n <ns> get events --sort-by=.lastTimestamp
kubectl -n argocd logs deploy/argocd-repo-server -c argocd-vault-plugin-kustomize   # SOPS 復号エラー
```

## 経路の切り分け (`*.wpcapp.net` / `*.cluster.wpc` が開けない)

DNS → VIP → HAProxy → NodePort → Pod の順に切り分ける（lb の実体は `nix/hosts/loadbalancer/`）:

```bash
dig @192.168.5.200 argocd.wpcapp.net       # lb の CoreDNS
ssh lb-1 "ip a | grep 192.168.5.200"       # keepalived VIP の配置先確認
curl -vk https://192.168.5.200             # HAProxy → NodePort (30443)
```

## NixOS ミドルウェア層の調査

```bash
ssh pg-cluster-1 "systemctl status patroni"
ssh <host> "journalctl -u <service> -n 50 --no-pager"
```

- PostgreSQL の k8s 側接続先は `manifests/apps/external-service/base/postgres.yaml`（Headless Service + EndpointSlice、書き込みは `target_session_attrs=read-write` でプライマリを検出）
- DB ユーザー・データベース作成の定義は `nix/hosts/postgres-cluster/patroni.nix`
