# 検討・検証の記録

採用したものだけでなく、不採用・検討中のものも記録として残す。

各項目は `YYYY-MM-DD-<slug>/README.md` に置き、先頭の YAML フロントマターに `status`（`proposed` | `accepted` | `rejected` | `superseded` | `unverified`）を書く。`status: superseded` のときは `superseded-by` も記載する。

## 一覧

| ディレクトリ | 内容 |
| :-- | :-- |
| [2024-08-28-kube-vip](./2024-08-28-kube-vip/README.md) | kube-vip |
| [2024-08-28-metallb](./2024-08-28-metallb/README.md) | MetalLB |
| [2024-11-29-airflow](./2024-11-29-airflow/README.md) | Apache Airflow |
| [2024-11-29-homebridge](./2024-11-29-homebridge/README.md) | Homebridge |
| [2024-11-29-k8s](./2024-11-29-k8s/README.md) | Kubernetes 実験マニフェスト群 (Istio / Varnish / Loki など) |
| [2024-11-29-samba](./2024-11-29-samba/README.md) | Samba on Kubernetes |
| [2024-12-01-redis](./2024-12-01-redis/README.md) | Redis Operator |
| [2024-12-12-argo-workflow](./2024-12-12-argo-workflow/README.md) | Argo Workflows |
| [2024-12-12-kubevirt](./2024-12-12-kubevirt/README.md) | KubeVirt |
| [2024-12-18-exo](./2024-12-18-exo/README.md) | exo (分散推論クラスタ) |
| [2024-12-18-exo-over-services](./2024-12-18-exo-over-services/README.md) | exo over Kubernetes Services |
| [2024-12-21-install-argocd](./2024-12-21-install-argocd/README.md) | Argo CD 初期インストールスクリプト |
| [2024-12-23-playbooks](./2024-12-23-playbooks/README.md) | Ansible Playbooks (VM / SMB 構築検証) |
| [2025-01-12-cluster-api-for-proxmox](./2025-01-12-cluster-api-for-proxmox/README.md) | Cluster API Provider Proxmox (CAPMOX) |
| [2025-01-13-pechka-old](./2025-01-13-pechka-old/README.md) | 旧 pechka マニフェスト |
| [2025-03-06-proxy](./2025-03-06-proxy/README.md) | PAC (クラスター宛のみプロキシ) |
| [2025-08-02-pve-on-pve](./2025-08-02-pve-on-pve/README.md) | proxmox-ve_9.0-1-auto-from-http.iso イメージの作成方法 |
| [2025-08-09-taurus](./2025-08-09-taurus/README.md) | Taurus 負荷試験 |
| [2025-08-21-prometheus-bff](./2025-08-21-prometheus-bff/README.md) | Prometheus NodePort (prometheus-bff) |
| [2025-08-29-proxy-all](./2025-08-29-proxy-all/README.md) | PAC (全通信プロキシ) |
| [2025-09-22-ansible-create-linux-user](./2025-09-22-ansible-create-linux-user/README.md) | Ansible Linux ユーザー作成 Playbook |
| [2025-10-11-auth-platform](./2025-10-11-auth-platform/README.md) | Authentik 認証基盤 |
| [2025-10-11-db-on-k8s](./2025-10-11-db-on-k8s/README.md) | DB / Storage on Kubernetes (Longhorn / Elasticsearch / PostgreSQL) |
| [2025-10-11-flux-system](./2025-10-11-flux-system/README.md) | Flux + Tofu Controller |
| [2025-10-11-n8n](./2025-10-11-n8n/README.md) | n8n |
| [2025-10-11-nash](./2025-10-11-nash/README.md) | nash (SSH 踏み台 / プレビュー構成) |
| [2025-10-14-ntfy](./2025-10-14-ntfy/README.md) | ntfy |
| [2025-12-12-langfuse-values](./2025-12-12-langfuse-values/README.md) | Langfuse Helm Values |
| [2026-01-04-network-manager](./2026-01-04-network-manager/README.md) | Raspberry Pi ネットワーク管理 Ansible ロール |
| [2026-02-06-talos](./2026-02-06-talos/README.md) | Talos + Cilium Terraform 検証 |
| [2026-02-15-minio-cluster](./2026-02-15-minio-cluster/README.md) | MinIO Cluster (退役アーカイブ) |
| [2026-02-15-terraform](./2026-02-15-terraform/README.md) | Terraform 検証 (Cloudflare / zone-waai) |
| [2026-03-22-ble-metrics](./2026-03-22-ble-metrics/README.md) | BLE 温湿度メトリクス収集 |
| [2026-03-22-minio-policy](./2026-03-22-minio-policy/README.md) | MinIO バケットポリシー設定 Job |
| [2026-08-23-ollama-claude](./2026-08-23-ollama-claude/README.md) | Ollama 向け Claude Code 起動スクリプト |
| [2026-08-23-ollama-proxy](./2026-08-23-ollama-proxy/README.md) | Ollama 向け system ロール変換プロキシ |
| [2026-10-26-strata](./2026-10-26-strata/README.md) | Strata による Qwen3.8-Flash-Next (125B MoE) 運用構想と検証知見 |
| [2027-01-01-spire-datastore-auth](./2027-01-01-spire-datastore-auth/README.md) | SPIRE の ID による PostgreSQL 15 / SeaweedFS 4.36 接続検証 |
