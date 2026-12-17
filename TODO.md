# TODO / 改善アイディア集

現状の実装とドキュメントを俯瞰した上での、改善候補・実験アイディアの一覧。
本リポジトリの思想を前提とする:

- **3 層 IaC** (Terragrunt+OpenTofu → Nix Flake → Argo CD) で全構成を Git 起点に管理する
- **Ansible を排除**し、宣言的なツールに寄せる
- **シークレットは SOPS + Age で全て Git 管理**し、人間が守る鍵は管理者 Age 鍵 1 つに集約する
- 将来的には **docs/cloud.md のマルチテナント環境**(Zone 単位のテナント分離)へ発展させる

---

## 0. 過去のアーキテクチャ変更に伴う ADR

完了・クローズした検討事項と、その結論の記録。

| 検討事項 | 結論 |
| :-- | :-- |
| Ingress or Ngrok 等の検討 | **Cilium Ingress** で実装 |
| Argo CD の導入 | 導入済み (ApplicationSet + Kustomize + SOPS プラグイン) |
| kube-vip による HA Cluster 化 | 一旦実装したものの、**外部 HAProxy によるロードバランス**に変更 |
| AZ を追加して VPN で繋ぐ | 実施済み |
| Ansible のコンテナ実行・リファクタ | **Terraform + Nix により Ansible を排除**する方針とし、クローズ |
| DB の外出し (VM 化) or Operator 使用 | **NFS / SeaweedFS (S3) / PostgreSQL のみ外出し**。NixOS LXC (Patroni+etcd HA / SeaweedFS Cluster) で構築 |
| S3 互換ストレージの選定・移行 | MinIO から **SeaweedFS** (`nix/hosts/swfs-cluster`) へ移行 |
| LLM 推論基盤とルーティング | Ollama から **llama.cpp (ROCm)** (`nix/hosts/lm-server`) へ移行し、**LiteLLM** (`manifests/apps/litellm`) による `lm-server` → さくら AI Platform への自動フェイルオーバーを導入 |
| NixOS LXC の運用安全化・ログ収集 | `auto-upgrade-rollback.nix`（起動後ヘルスチェック＋自動ロールバック）および `journald-upload.nix`（VictoriaLogs 連携）を導入 |
| 外形死活監視のアーキテクチャ | k8s / Argo CD に非依存の **chaos-monitor (NixOS LXC + Prometheus + Blackbox Exporter + Grafana)** を構築 |
| 自律開発基盤の導入と拡張 | **atelier VM** (Orca サーバー + autopilot5) + クラスタ調査用 read-only ServiceAccount 配布スクリプトに加え、日次自律タスク (`tasks.nix` / `issue-hunter`) と AI 使用量メトリクス収集 (`ai-metrics.nix`) を導入 |
| PR プレビュー環境の動的管理 | 各アプリリポジトリの PR 用に **動的 ApplicationSet** (`*-preview-appset.yaml`) を導入 |
| PR プレビュー環境のネットワーク隔離 | `CiliumClusterwideNetworkPolicy` (`manifests/apps/preview-network-policy.yaml`) + `preview-isolation-test` + `nuage-honeytrap` により横展開遮断と定期検証・検知を実装 |
| Keel と Argo CD の使い分け | PR 環境等のコンテナイメージ自動更新に **Keel** を採用し、Argo CD と共存運用 |
| メインフレーム環境の導入 | MVS 3.8j on Hercules + KICKS + `nuage-usage-ledger` (`nix/hosts/mainframe`) を導入 |

---

## 1. 信頼性・データ保護 (優先度: 高)

- [ ] **Terraform state のリモートバックエンド化**
  - 現状はローカル `terraform.tfstate` のため、実行マシンの喪失 = state の喪失となる (operations.md 7 章)
  - クラスター外で稼働している **SeaweedFS (S3) を backend に使う**のが構成的に自然。ただし「SeaweedFS 自体を作る terraform」だけはローカル state に残す、という鶏卵の切り分けが必要
  - 併せて OpenTofu の **state encryption** 機能を試すのも面白い (Age/PBKDF2 でクライアントサイド暗号化できる)
- [x] **バックアップ基盤 (PBS) の構築**
  - Proxmox Backup Server を立て、TrueNAS 上のデータストアと連携して NIC1 (管理セグメント) 経由で VM/LXC の増分バックアップを取得可能にした (`terraform/pbs`)
- [ ] **PostgreSQL (pg-1/2/3) のバックアップ・リストア手順の整備**
  - 現状 `patroni.nix` は `archive_command = "true"` であり WAL アーカイブが未配線。pgBackRest / wal-g で SeaweedFS (S3) へ WAL アーカイブ + 定期フルバックアップを設定し、リストア演習まで一度やっておく
- [x] ~~**etcd スナップショットの定期取得**~~ (実施しない)
  - 構成・思想的に、クラスター全損はリスクではない（復旧時間は必要）ため実施しない。
- [x] ~~**k8s の PV バックアップ (Velero)**~~ (実施しない)
  - クラスター内は揮発とし、永続データは外部 (NFS/SeaweedFS (S3)/PostgreSQL) に配置する方針で割り切り、実施しない。
- [ ] **障害訓練 (Chaos Day) の定例化**
  - 2025-09-15-replace-all-node.md はあるので、「ノード 1 台電源断」「lb VIP フェイルオーバー」「Argo CD 全消し → apply-apps.sh 再実行」等を年数回実施して手順の腐敗を防ぐ

## 2. CI / 自動化 (優先度: 高)

- [x] **マニフェスト・IaC・NixOS のローカル検証スクリプト整備**
  - `manifests/lint.sh` (`nuage-workspace` の共通 `run.sh` 経由で `kustomize build --enable-helm` + `yamllint` + `kubeconform` + `pluto` + Conftest Rego ポリシー検証) を整備
  - `scripts/validate-tf.sh` (`tofu validate` + `terragrunt hcl format --check` + `tflint`) を整備
  - `scripts/validate-nix.sh` (`nix flake check`) を整備
- [ ] **GitHub Actions によるマニフェスト / IaC 検証 CI の自動化**
  - k8s マニフェスト検証 (`.github/workflows/k8s-validate.yml`) および Nix チェック (`.github/workflows/nix-check.yaml`) は導入済み（`nix-images.yaml` と合わせて運用中）
  - Terraform (`scripts/validate-tf.sh` 相当) の検証 CI は未導入のため、PR 時に壊れた変更やフォーマット崩れを事前に防ぐ CI 化が残課題
- [x] **シークレット漏洩ガード (SOPS 暗号化チェック)**
  - `.github/workflows/sops-check.yml`（`scripts/check-sops.sh`）により、`.sops.yaml` 一致ファイルおよび `nix/`・`terraform/`・`manifests/` 配下の `secrets.yaml` に対して `sops:` / `mac: ENC[` の存在とルール登録漏れを CI で検証する構成を導入済み
  - 残課題: SOPS 管理外の平文シークレット誤コミット検知としての `gitleaks` および pre-commit フックの導入検討
- [x] ~~**Renovate の導入**~~ (実施しない)
  - 更新対象が多層に散っているが、agent を使用すればすぐアップデートできるため、メリットが大きくないと判断し実施しない。
- [x] **ApplicationSet 自体の GitOps 化 (App of Apps)**
  - `manifests/apps/root-app.yaml` (ルート Application) が `manifests/apps/*.yaml` を automated sync するようになり、`apply-apps.sh` はこの 1 ファイルを apply するだけで済むようになった

## 3. 監視・可観測性 (README TODO「監視・バックアップなど運用の効率化」の具体化)

- [ ] **アラート通知経路の整備**
  - Argo CD Notifications は `monitoring-pwa-backend` への Webhook 連携を設定済み (`manifests/bootstrap/argocd/notifications.yaml`)。Alertmanager からの通知経路 (ntfy / PWA 連携) を整備してスマホ等に届くようにする
- [x] **クラスター外コンポーネント (NixOS LXC) の監視**
  - chaos-monitor (NixOS LXC) にて、lb-1/2/3, egress-gateway, pg-cluster-1/2/3 の `prometheus-node-exporter` (9100) および `haproxy-exporter` (8404) をスクレイプし、死活とメトリクスを監視中
- [x] ~~**Proxmox ホスト自体の監視 (pve-exporter)**~~ (実施しない)
  - ホストOS側には極力手動変更や追加パッケージを入れない運用方針とし、導入しない。
- [x] **Hubble の有効化**
  - `hubble.enabled` / `hubble.relay.enabled` / `hubble.ui.enabled` を有効化し、`hubble.cluster.wpc` で Hubble UI を公開 (`manifests/bootstrap/cilium`)。Pod 間フローが可視化できている
- [x] **外形監視**
  - chaos-monitor (NixOS LXC, ②層管理・k8s/Argo CD 非依存) に Prometheus blackbox exporter (icmp/http/tcp プローブ) + Grafana ダッシュボードを構築済み。`*.cluster.wpc` や Ingress URL、TCP ポートの到達性と死活を監視できている
- [ ] **Dashboard 作成 (README TODO)**
  - Homepage / Homarr 系のポータルを `manifests/apps/` に足し、Argo CD・Grafana・Proxmox・TrueNAS へのリンクとヘルス表示を集約する

## 4. リファクタ・技術的負債の返済

- [x] **`scripts/apply-datastore.sh` の削除**
  - 参照先 (`terraform/environments/dev-persistent`, `playbooks/postgres.yml`) が現存しない旧構成向け (operations.md 7 章)。削除完了
- [ ] **`playbooks/` の完全撤去**
  - NFS / SeaweedFS (S3) / Postgres は NixOS / TrueNAS へ移行完了し playbook も削除済み。残っている `omada-controller.yml` を LXC (NixOS or 公式コンテナ) へ移行し、「Ansible 排除」の思想を完遂して `playbooks/` を完全撤去する
- [ ] **nix/flake.nix の重複排除**
  - lb-1/2/3, pg-cluster-1/2/3, swfs-cluster-1/2/3 等が同一定義のコピーになっている。`map` / `genAttrs` で共通ファクトリ関数に畳む
- [x] **nixpkgs 26.05 へのアップグレード**
  - `nix/flake.nix` の `nixpkgs` (`nixos-26.05`) および `home-manager` (`release-26.05`) の更新を完了
- [ ] **sops-nix の release ブランチ追従と stateVersion 整理**
  - `nix/flake.nix` の `sops-nix` が特定コミット (`3433ea14fbd9e6671d0ff0dd45ed15ee4c156ffa`) 固定のままのため、release ブランチ追従へ切り替える
  - `nix/modules/bootstrap.nix` に残る `system.stateVersion = "24.11"` の扱い（新規イメージ作成時や既存ホストとの互換性）を整理する
- [x] **atelier のシェル環境を nix-config に寄せる**
  - nix-config の `homeModules.atelier` (core・k8s・iac) を、home-manager の NixOS モジュールとして読み込む (`nix/hosts/atelier/home.nix`)
  - 持ち込まない: git の名前・メール (atelier は bot として書く)、ai-agent の `~/.claude/CLAUDE.md` (autopilot5 が置く)、Mac 専用のもの (iterm2・vscode・launchd)
  - autopilot 以外の個人設定は今後も nix-config に寄せる。エージェント用のツール・Orca・autopilot5 は nuage-cluster 側で持つ
- [ ] **Longhorn の残骸整理 or 導入判断**
  - talos.tf に `/var/lib/longhorn` の extraMount・iscsi-tools 拡張・データ用空ディスク (scsi1) が仕込み済みだが、実際は local-path-provisioner を使用中。**Longhorn を導入する**か、**残骸を消して local-path に一本化する**かを決める
- [ ] **ドキュメントと実装の乖離修正**
  - `docs/secrets-management.md` は Secret 名を `argocd-sops-key`（実態は `apply-apps.sh` や AVP プラグインが使う `sops-age-key`）と書き、存在しない `manifests/bootstrap/secrets/secrets.yaml` の記載や 1 鍵前提の記述も残っているため実態に合わせて修正する
  - `docs/network_design.md` の IPAM 設計 (10.101.x 系 / SDN Overlay 10.0.1.0/24) と実装 (prvmain 10.20.1.0/24 / vmbr10 10.0.0.0/24) の差異について、ドキュメント冒頭に現状とのマッピングを追記する
  - `docs/operations.md` 7 章の旧記載（削除済みの `scripts/apply-datastore.sh` 残存前提、構築済みの PBS が未構築扱いとなっている表記、旧 `terraform/root_sops.hcl` / `terraform/vpc/cloudflare` 表記など）を現状に合わせて更新する
  - `README.md` のディレクトリ表（`truenas/` や `playbooks/` の説明など）を現状に合わせて見直す
- [ ] **EVPN Controller の手動設定の扱い**
  - Terraform 管理外 (GUI 手動) が唯一の「Git に無い構成」。bpg/proxmox provider が対応するまでの間、最低限 `pvesh` コマンド or 設定値スナップショットを setup.md に残して再現可能にする
- [ ] **setup.md の「TODO: 手順再作成」の解消**
  - ゼロからの再構築手順が途切れている。1 章から通しで再構築演習をやり、そのログで埋める

## 5. セキュリティ強化

- [ ] **Age マスターキーの冗長化**
  - `.sops.yaml` には既に `*admin_key` に加えて第 2 受信者 (`*master_key`) が登録済みである
  - 残課題: `docs/secrets-management.md` 上の「人間が守る鍵は 1 つ」前提の説明との整合を取り、バックアップ鍵のオフライン保管運用を整理する
- [ ] **NetworkPolicy の導入**
  - プレビュー環境向けには `manifests/apps/preview-network-policy.yaml` (`CiliumClusterwideNetworkPolicy`: `preview-isolation-guardrail`) および定期検証 CronJob (`manifests/apps/preview-isolation-test`) を導入済みである
  - 残課題: 本番・システム Namespace に対しても Hubble (3 章) でフローを観測し、CiliumNetworkPolicy でアプリ間通信を絞る
- [ ] **Argo CD の RBAC / SSO**
  - 現状の認証構成を確認し、Cloudflare Zero Trust 側と役割を整理する。admin パスワード運用なら Dex + GitHub OAuth 等へ
- [ ] **Talos の KubeSpan / Pod Security 標準の適用検討**
  - namespace への PSS ラベル付与を bootstrap/namespaces.yaml に足すだけでベースラインが上がる
- [ ] **Proxmox ホストファイアウォールの Default Drop**
  - docs/cloud.md 5.1 の要件だが、実装状況が Git から読み取れない。terraform/pve/hosts で管理下に置く

## 6. マルチテナント構想 (docs/cloud.md) の前進

- [ ] **Shared Services Zone の実体化**
  - 現状 PG/NFS/SeaweedFS (S3) は zone: private 内や旧セグメントに同居。spec 通り `zone-shared` を切って移設すると、テナント追加時に共有サービスへの経路設計が綺麗になる
- [ ] **BGP EVPN Route Leaking (フェーズ 2) の検証**
  - Hub & Spoke を飛ばして VRF Leaking を先に PoC する価値がある。現状は `terraform/vpc/` 配下に `zone-dev` と `zone-private*` 群が存在するため、これらと共有サービスゾーン (`zone-shared`) 等の間で試せる
- [ ] **内部 DNS 基盤 (Technitium 等) の導入**
  - 現状 lb 上の CoreDNS がゾーン 1 つ分をハードコード。テナントごとの `*.<tenant>.lab.internal` を払い出すなら、API で管理できる Technitium / PowerDNS への置き換えが効く
- [ ] **テナント払い出しの Terraform モジュール化**
  - `module "tenant"` 一発で EVPN Zone + VNet + Exit Node + Cloudflare Tunnel + DNS レコードまで出来る形にする。「パブリッククラウドに準ずる環境」の思想が最も体現される部分

## 7. 面白い実験・試してみたいこと

- [ ] **Cilium BGP Control Plane で lb 層を薄くする**
  - 既にアンダーレイが BGP EVPN なので、Cilium の BGP Control Plane + LB-IPAM で Service type=LoadBalancer の VIP を直接広報できる可能性がある。成功すれば HAProxy の NodePort 中継が不要になり、lb LXC は API サーバー用に縮退できる。kube-vip → 外部 HAProxy と変遷してきた歴史の次の一手として面白い
- [ ] **LMServer (lm-server) の自律電源制御 (サーバーレス LLM)**
  - `nix/hosts/lm-server/llama-cpp.nix` にて `llama.cpp` (`qwen3.8-27b` + ROCm) が構築済みであり、`manifests/apps/litellm` による `lm-server` → さくら AI Platform への自動フェイルオーバーも導入済みである。
  - 発展として、推論リクエストを Kubernetes KEDA やリバースプロキシ（LiteLLM 連携等）で検知し、自動で Proxmox API 経由で server-2 を WoL 起動、一定時間のアイドル状態で自動サスペンド/シャットダウンするオンデマンド電源制御を構築する（起動完了まではクラウド側へ逃がし、準備完了後にローカルへ戻す構成も検討する）
- [ ] **Self-hosted GitHub Actions Runner (ARC) をクラスターに置く**
  - nix-images のビルドや CI (2 章) を自宅で回せる。Terragrunt の plan だけ CI で実行 → 結果を PR コメント、まで行くと「手動 push 型」の①層が半自動化される
- [ ] **リージョン追加 + Cilium ClusterMesh**
  - Tailscale で別拠点 (実家・VPS 等) と繋ぎ、第 2 クラスター or リモートノードを ClusterMesh で接続。EVPN over Tailscale の検証も兼ねられる
- [ ] **自宅 IoT メトリクスの取り込み (docs/decisions/2026-03-22-ble-metrics/ble-metrics.yaml)**
  - BLE 温湿度計 → Prometheus → Grafana。監視スタック整備 (3 章) のついでに載せると生活に還元される
- [x] **Keel によるコンテナイメージ自動更新の運用**
  - `manifests/apps/keel` により PR プレビュー環境等のイメージ自動更新を安定稼働中。本番 GitOps (Argo CD) との住み分けを確立
- [ ] **Terragrunt / OpenTofu の GitOps 化 (①層の自動デプロイ)**
  - 現状はローカルから手動実行している `terragrunt apply` を、GitHub Actions (または Atlantis / Digger などのインフラ GitOps ツール) に移行する。PR 上での plan 結果確認からマージ時の自動 apply までを完結させ、インフラの完全宣言的運用を達成する
- [ ] **SeaweedFS (S3) を活用した自前 Nix バイナリキャッシュの構築 (②層の高速化)**
  - クラスター外の SeaweedFS (S3) を Nix のバイナリキャッシュサーバー (`nix-cache`) として構成する。ローカル環境や CI でのビルド結果を SeaweedFS (S3) にキャッシュすることで、複数ノード間での NixOS ビルド処理の重複を排除し、デプロイやイメージ生成を極限まで高速化する
- [ ] **AI-driven 自律運用 (AI Copilot Operator) の発展**
  - `atelier` VM (Orca サーバー + autopilot5) および調査用 read-only ServiceAccount 配布基盤に加え、日次自律タスク (`nix/hosts/atelier/tasks.nix` / `issue-hunter`) と AI 使用量メトリクス収集 (`nix/hosts/atelier/ai-metrics.nix`) は実装済みである。
  - 発展として、Slack や Matrix にローカル LLM (`lm-server` / LiteLLM) バックエンドのボットを常駐させ、Kubernetes API や Prometheus へのアクセス権限（ツール呼び出し）を与える。自然言語での対話に加え、Alertmanager の発報を検知した際に LLM がログやイベントを自動解析して原因分析と復旧コマンドを自動提案する半自律型自己修復基盤を PoC する
- [ ] **永続データの外部オブジェクトストレージへの自動暗号化レプリケーション**
  - クラスター内は揮発とする割り切りを補完するため、外部の永続データ (PostgreSQL WAL, SeaweedFS (S3), NFS) について、`restic` や `rclone` を用いて外部オブジェクトストレージ (Cloudflare R2 や Backblaze B2) へ自動で暗号化バックアップする。これにより、自宅の物理災害時にもデータ損失を避ける 3-2-1 バックアップルールを確立する
- [ ] **Prometheus と物理空間の双方向連携 (Ambient IoT-Ops)**
  - 自宅 BLE 温湿度計のメトリクスや各物理ノードの温度に基づき、室温上昇時や特定ノード過熱時に VM/LXC のライブマイグレーションや Pod ドレインを実行する自律熱分散を構築する。同時に、クラスターのヘルス状態（Argo CD の同期失敗やアラート発生）に応じて部屋のスマートLED (Hue/WLED) を明滅・発色させ、インフラの状態を物理空間にアンビエントに視覚化する
- [ ] **スマートメーターと在室状況に連動する完全自律エコシステム (Eco-Ops)**
  - 在室状況（スマートロックの施錠、または自宅ルーターの Wi-Fi 接続リストからの登録端末消失）を検知した際に、開発環境や不要な K8s ノードを Proxmox API でメモリ退避（サスペンド）させる。同時に、スマートメーターから電力量や電気代の情報を取得し、電力が安い時間帯に重いジョブを自動で寄せる。これらエコチューニングの成果を Grafana でゲーム感覚でスコア化する
- [ ] **新規ミニPCを LAN に挿すだけの「ゼロタッチ物理プロビジョニング (ZTP)」**
  - ルーターの DHCP / PXE (iPXE/Matchbox) を使い、LAN に新しい PC を接続して電源を入れるだけで自動的に Talos Linux / NixOS がインストールされ、BGP ピアリングと EVPN ゾーンが自動構成されて K8s クラスターに worker ノードとして自動参加する物理自動拡張基盤を構築する
- [ ] **スマートプラグ連携による「物理カオスエンジニアリング (Physical Chaos Monkey)」**
  - 単なるポッド削除などのソフトウェアカオスを超え、スマートプラグ (Tapo等) の API と連携して物理ノードの電源を突発的かつ物理的に切断する。Talos Linux の HA や PostgreSQL のレプリケーションが自動フェイルオーバーするかを実証したのち、自動で通電してノードを復旧させる全自動物理カオス試験を構築する
- [ ] **Tailscale + ClusterMesh による「ハイブリッド・クラウドバースト」の自動化**
  - 自宅物理クラスターのリソース（特に GPU やメモリ）の枯渇を検知した際、自動的にパブリッククラウド (AWS / Hetzner 等) の安価なスポットインスタンスを Terraform でデプロイし、Cilium ClusterMesh で自宅クラスターを一時拡張して負荷を逃がす。ジョブ完了後に自動でインスタンスを破棄するクラウドバーストを自動化する
- [ ] **市販ルーターを排除した「NixOS による完全宣言的自律ルーター」の構築**
  - 現在の Omada ルーター ER605 を排除し、余剰 PC に NixOS をインストールして自作のソフトウェアルーターを仕立てる。nftables によるファイアウォール、FRR による BGP/OSPF ルーティング、DNS/DHCP をすべて Nix Flake で宣言的に記述し、ネットワークコアまで完全に GitOps 管理下におく
