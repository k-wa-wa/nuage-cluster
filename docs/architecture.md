# アーキテクチャ

## 1. 物理構成

Proxmox VE の物理ノード (nuc-1 / server-1 / server-2、および導入準備中の後継機 dm-1) で構成する。nuc-2 は 2026-09 に故障で退役し、ワークロードは server-2 へ退避中である。後継機として dm-1 を導入し、ワークロードを戻す準備を進めている ([2026-09-21-nuc-2-migration-to-server-2.md](./operations/2026-09-21-nuc-2-migration-to-server-2.md))。各ノードは役割ごとに 3 系統の NIC を持ち、それぞれ別の L2 セグメントに接続する。

- **vmbr0 — VLAN (192.168.5.0/24)**: Proxmox 管理 (GUI/SSH)。lb の VIP (192.168.5.200) など一部 VM / LXC の LAN 側の足もここに置いている。上流は「Internet → ONU/メインルーター (192.168.1.0/24) → Omada VLAN ルーター ER605 (192.168.1.201) → Omada L2 スイッチ ES220GMP」
- **vmbr10 — SDN Fabric (10.0.0.0/24)**: EVPN/VXLAN アンダーレイ専用。専用の L2 スイッチに収容し、VLAN 1/2/3 のサブインターフェースでノード間リンクを構成する。nuc-1, dm-1 は USB NIC を使用
- **vmbr11 — インターネット出口 (10.0.1.0/24)**: Proxmox ホストの default gateway (`10.0.1.1`) がある。SDN の VM / LXC は各ホストで SNAT され、このセグメントから `10.0.1.1` → ONU (192.168.1.1) を経てインターネットへ抜ける。nuc-1, dm-1 は USB NIC を使用
- server-1 のみ `vmbr1` (192.168.1.0/24 接続) を追加で持ち、Proxy 用に使用する
- server-2 は lm-server (llama.cpp) をホストする
- 各機器の型番・部品構成は [hardware-inventory.md](./hardware-inventory.md) を参照
- ルーター・スイッチのポートごとの配線と VLAN は [physical-wiring.md](./physical-wiring.md) を参照

<img src="./architecture-physical.drawio.svg" style="background-color: #121212; padding: 8px;">

## 2. SDN 構成 (アンダーレイ / EVPN)

物理構成のうち `vmbr10` (SDN Fabric) 上にアンダーレイとオーバーレイを構成する。

- **SDN Fabric**: `vmbr10` 上の VLAN サブインターフェースでノード間をリング接続し、OSPF (fabric `main`, `10.254.1.0/24`, area 1) でアンダーレイの経路交換を行う
- **EVPN Controller**: BGP EVPN コントローラーは GUI で手動作成する(Terraform 管理外)
- **オーバーレイ**: EVPN ゾーンごとに VRF を分離し、VNet (VXLAN) を払い出す。全ノードが Exit Node であり、SNAT で `vmbr11` からインターネットへ抜ける
- **ゾーン**: 個人用 Kubernetes 等は zone: private に構築。テナントや用途が増えたら、同じ仕組みで EVPN ゾーンを追加して払い出せる

<img src="./architecture-network.drawio.svg" style="background-color: #121212; padding: 8px;">

## 3. Kubernetes クラスター構成 (zone: private)

Talos Linux の 6 ノードクラスターを `prvmain` VNet (10.20.1.0/24) 上に構築している。CNI は Cilium (kube-proxy 置換) であり、Ingress も Cilium の IngressClass を使用する。

<img src="./architecture-k8s.drawio.svg" style="background-color: #121212; padding: 8px;">

ポイント:

- **API アクセス**: `kubectl` / `talosctl` は HAProxy の外部 VIP `192.168.5.200` (6443 / 50000) 経由でアクセスする。ソース `192.168.5.0/24` のみ許可
- **DNS**: lb 上の CoreDNS が `*.cluster.wpc` / `*.nuage.cluster.wpc` を `192.168.5.200` に解決する。それ以外は `8.8.8.8` へフォワード
- **外部サービスの引き込み (Headless Service)**: クラスター外のミドルウェア（PostgreSQL, SeaweedFS）は `external-service` namespace の Headless Service (`clusterIP: None`) および EndpointSlice として k8s 内に抽象化している。DNS レベルで実ノード 3 台の A レコードを直接返すことで、通常の ClusterIP 経由で発生しうる同一死ノードへの確率的再転送を排除し、クライアント側で複数 IP を認識して決定論的に別ノードへフォールバックできるようにしている（※EndpointSlice は静的定義のため DNS から死ノードが除外されるわけではなく、クライアント側が順に試行する。libpq では待機時間を抑えるため `connect_timeout` の指定を前提とする）:
  - **PostgreSQL**: クラスター外の LXC (pg-cluster-1/2/3, `10.20.1.41-43`) で稼働する。VIP は持たない。Headless Service `postgres.external-service` の名前解決結果からクライアント (libpq / pgx) が `target_session_attrs=read-write` 指定時にマルチホストとしてプライマリを自律検出しフェイルオーバーする。
  - **SeaweedFS (swfs S3)**: クラスター外の LXC (swfs-cluster-1/2/3, `10.20.1.61-63`) で稼働する。VIP は持たない。Headless Service `minio.external-service` (port 9000 api) として公開し、名前解決時に 3 台の A レコードを直接返す。
  - **nuage-device-farm 中継役 (`device-farm-relay`)**: クラスター外の LXC (`egress-gateway`, `10.20.1.30:8090`) を Service + EndpointSlice として引き込む。予約サーバー (`nuage-device-farm`) は `http://device-farm-relay.external-service.svc.cluster.local:8090` へ接続する。なお、DB は当面アプリ側の専用 PostgreSQL (StatefulSet) を使い、将来的に既存 PostgreSQL クラスタへ移行する意向である。
- **動的ボリューム**: local-path-provisioner (`/var/local-path-provisioner` への hostPath) により PVC の動的プロビジョニングを提供する

## 4. IaC・GitOps 運用ワークフロー

管理レイヤーは 3 つあり、いずれも本リポジトリを起点とする。

<img src="./architecture-workflow.drawio.svg" style="background-color: #121212; padding: 8px;">

### 各層の役割

| 層 | ツール | 対象 | 適用方法 |
| :-- | :-- | :-- | :-- |
| ① インフラ | Terragrunt + OpenTofu/Terraform (bpg/proxmox, siderolabs/talos, cloudflare) | SDN・VM・LXC・Talos マシン設定・Cloudflare Tunnel | ローカルから `terragrunt apply` (手動 Push 型) |
| ② OS | Nix Flake + nixos-generators + sops-nix | NixOS LXC (lb-*, egress-gateway) / VM (atelier, lm-server, bluray-extractor) | LXC は `system.autoUpgrade` による自動 Pull。VM は `nixos-rebuild switch --flake` で手動 Push |
| ③ アプリ | Argo CD (ApplicationSet + Kustomize + argocd-vault-plugin/SOPS) | Kubernetes 上の全アプリ | master ブランチへの push で自動同期 |

### Argo CD の Application 検出規則

`manifests/apps/` 直下の定義ファイル (ApplicationSet や単体 Application) 自体は、ルートの Application (`root-app.yaml`, app of apps) が `manifests/apps` ディレクトリを非再帰 (`directory.recurse: false`) で automated sync (prune + selfHeal) することで管理される。`root-app.yaml` 自身は自己参照による selfHeal ループを避けるため `manifests/bootstrap/argocd/` に置かれており、GitOps 管理対象外 (クラスタ構築時に `apply-apps.sh` から一度だけ apply される)。ApplicationSet や単体 Application の追加・変更は master への push だけで反映される (`apply-apps.sh` の再実行は不要)。

- `appset-prod.yaml`: 本リポジトリの `manifests/apps/*/overlays/prod` ディレクトリを自動検出し、`<アプリ名>` namespace にデプロイする
- `multi-repo-deploy.yaml`: 外部リポジトリ (`bare-web-proxy`, `nuage-device-farm`, `nuage-honeytrap`, `nuage-monitoring-stack`, `pechka`) の `k8s/overlays/prod` を SOPS プラグイン付きでデプロイする
- `vertfx-demo.yaml`: `vertfx` の `k8s/overlays/demo` を通常の Kustomize で同期する単体 Application

### シークレット管理

SOPS + Age による暗号化で全シークレットを Git 管理する。マスターキーは管理者ローカルの Age 鍵 1 つのみ。詳細は [secrets-management.md](./secrets-management.md) を参照。

## 5. リソース一覧 (IP / VMID)

### 物理ノード

| ノード | 管理 IP (vmbr0) | SDN Fabric (vmbr10) | インターネット出口 (vmbr11) | 備考 |
| :-- | :-- | :-- | :-- | :-- |
| nuc-1 | 192.168.5.21 | 10.0.0.10 (fabric: 10.254.1.21) | 10.0.1.10 | |
| nuc-2 | (192.168.5.22) | (10.0.0.11) | (10.0.1.11) | 2026-09 故障により退役 |
| dm-1 | 192.168.5.23 | 10.0.0.14 (fabric: 10.254.1.23) | 10.0.1.14 | nuc-2 後継機 (HP Desktop Mini, 導入中・移植待ち) |
| server-1 | 192.168.5.25 | 10.0.0.12 (fabric: 10.254.1.25) | 10.0.1.12 | vmbr1 (Proxy 用) / vmbr999 (Omada 用) あり |
| server-2 | 192.168.5.26 | 10.0.0.13 (fabric: 10.254.1.26) | 10.0.1.13 | lm-server (llama.cpp) をホスト。nuc-2 のワークロードを退避中 |

### VM / LXC (zone: private = prvmain 10.20.1.0/24)

| 名前 | VMID | 配置 | prvmain IP | LAN IP (vmbr0) | 役割 |
| :-- | :-- | :-- | :-- | :-- | :-- |
| controlplane-01/02/03 | 201-203 | nuc-1 / server-2 / server-1 | 10.20.1.11-13 | - | Talos CP (VIP: 10.20.1.10) |
| worker-01/02/03 | 206-208 | nuc-1 / server-2 / server-1 | 10.20.1.16-18 | - | Talos Worker |
| lb-1/2/3 | 211-213 | nuc-1 / server-2 / server-1 | 10.20.1.21-23 | 192.168.5.201-203 | HAProxy + keepalived + CoreDNS (VIP: 10.20.1.20 / 192.168.5.200) |
| pg-cluster-1/2/3 | 241-243 | nuc-1 / server-2 / server-1 | 10.20.1.41-43 | - | PostgreSQL (Patroni, VIP なし。Headless Service `postgres.external-service` 経由でマルチホスト接続) |
| swfs-cluster-1/2/3 | 261-263 | nuc-1 / server-2 / server-1 | 10.20.1.61-63 | - | SeaweedFS (VIP なし。Headless Service `minio.external-service` 経由で 3 台へ接続) |
| egress-gateway | 220 | server-1 | 10.20.1.30 | 192.168.5.220 | .5.0/24 への Gateway (llama.cpp 中継 → 192.168.5.222:8080)。`device-farm-relay` (`10.20.1.30:8090`, k8s 全 6 ノードから許可) と `192.168.1.0/24` への静的経路 (`eth2` / ER605 `192.168.5.1` 経由) も担う |
| chaos-monitor | 250 | server-2 | 10.20.1.250 | 192.168.5.250 | 外部監視 |
| atelier | 252 | server-1 | 10.20.1.52 | 192.168.5.252 | エージェントと開発する作業場。Orca サーバー + autopilot5 (8c/16GB, zone-dev で管理)。出先からは既存の Tailscale 経由で LAN 側に入り、192.168.1.0/24 へは LAN 側 (ER605: 192.168.5.1) 経由の静的経路で出す (`home-wifi-route.nix` は `nuage-device-farm` 通し確認後に別 PR で削除予定)。`dfarm`・`device-farm-token`・`pi_debug_ssh_key` を配置する |
| bluray-extractor | 240 | server-2 (停止中) | 10.20.1.80 | 192.168.5.240 | MakeMKV リッピング VM |
| mainframe | 290 | server-1 | 10.20.1.90 | - | MVS 3.8j (Hercules) のメインフレーム。TN3270 は lb の VIP `:3270` で中継 ([mainframe.md](./mainframe.md)) |

### その他 VM

| 名前 | VMID | 配置 | IP | 役割 |
| :-- | :-- | :-- | :-- | :-- |
| oc1-omada | 1163 | server-1 | 192.168.5.163 / 192.168.0.2 | Omada Controller |
| lm-server | 230 | server-2 | 192.168.5.222 | llama.cpp (ROCm) |

このほか、追加で払い出した EVPN ゾーン上にも VM を配置できる(上記一覧は zone: private と管理系のみを記載)。
