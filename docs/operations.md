# 運用ガイド (Operations Guide)

日常運用・変更作業・障害対応の手順をまとめる

## 1. 前提: ローカル環境のセットアップ

必要な CLI ツール: `terragrunt` (+ `tofu`), `talosctl`, `kubectl`, `kustomize`, `helm`, `sops`, `age`, `nix`

```bash
# Kubernetes / Talos への接続設定
export KUBECONFIG=terraform/vpc/zone-private-k8s/kubeconfig
export TALOSCONFIG=terraform/vpc/zone-private-k8s/talosconfig
```

SOPS の復号には管理者の Age 鍵 (`~/.config/sops/age/keys.txt`) が必要

### 接続確認

```bash
kubectl get nodes
talosctl -e 192.168.5.200:50000 -n 10.20.1.11 services
```

## 2. 日常の変更作業

### 2.1 Kubernetes アプリの追加・変更 (GitOps)

Argo CD が master ブランチを監視しているため、**master へ push するだけで自動同期される** (prune + selfHeal 有効)。

- **本リポジトリ管理のアプリ**: `manifests/apps/<アプリ名>/overlays/prod` を作成すると ApplicationSet (`appset-prod.yaml`) が自動検出し、`<アプリ名>` namespace にデプロイする
- **外部リポジトリのアプリ**: 原則として `manifests/apps/multi-repo-deploy.yaml` の `elements` にリポジトリを追加する。対象リポジトリ側には `k8s/overlays/prod` が必要（`vertfx-demo.yaml` のように Secret を持たず非 prod パスを使う構成は `manifests/apps/` 直下に単体 `Application` として配置する）
- **ApplicationSet / 単体 Application 定義自体の追加・変更**: `manifests/apps/` 直下に YAML ファイルを追加・変更する。ルートの Application (`root-app.yaml`, app of apps) が `manifests/apps` を automated sync するため、これも push だけで反映される (`apply-apps.sh` の再実行は不要)
- **root Application (`root-app.yaml`) 自体の変更**: 自己参照による selfHeal ループを避けるため `manifests/bootstrap/argocd/root-app.yaml` に置かれており GitOps 管理対象外。変更した場合は `kubectl apply -f manifests/bootstrap/argocd/root-app.yaml` (または `apply-apps.sh` の再実行) で手動反映する
- **シークレットを含むマニフェスト**: SOPS で暗号化してコミットする (argocd-vault-plugin が同期時に復号)

```bash
# 同期状態の確認
kubectl get apps -n argocd
# Argo CD UI (Ingress 経由)
open https://argocd.wpcapp.net
```

PostgreSQL の宛先 (`10.20.1.41-43`) は `manifests/apps/external-service/base/postgres.yaml` 内の Headless Service (`postgres`) および EndpointSlice (`postgres-slice`) で定義しており、Argo CD が同期する (Argo CD の `resource.exclusions` から EndpointSlice を除外対象外にすることで管理可能にしている)。

### 2.2 NixOS ホストの変更 (lb-1/2/3, egress-gateway など)

LXC ホストには `system.autoUpgrade` が設定されており、**master へ push すれば起動時 (30 秒後) および daily で自動適用される**。

即時反映したい場合:

```bash
# リモートから手動適用
nixos-rebuild switch --flake ./nix#lb-1 --target-host nixos@192.168.5.201 --use-remote-sudo

# もしくはコンテナ内で自動アップグレードをトリガー
sudo systemctl start nixos-upgrade.service
journalctl -u nixos-upgrade.service -f
```

VM ホスト (atelier, lm-server, bluray-extractor) は手動 Push 型:

```bash
# TODO: VM ホストの運用自動化
nixos-rebuild switch --flake ./nix#lm-server --target-host nixos@192.168.5.222 --use-remote-sudo
```

`nix/` 配下の変更を master に push すると、GitHub Actions (`nix-images.yaml`) が LXC ベースイメージをビルドして GitHub Release (`nix-images-lxc`) に公開する

### 2.3 インフラ (Proxmox / SDN / VM / LXC) の変更

Terragrunt を対象ゾーンのディレクトリで実行する (Push 型・手動)。

```bash
# 例: k8s ゾーンの変更
terragrunt --terragrunt-working-dir terraform/vpc/zone-private-k8s plan
terragrunt --terragrunt-working-dir terraform/vpc/zone-private-k8s apply
```

| ディレクトリ | 管理対象 |
| :-- | :-- |
| `terraform/pve/hosts` | 物理ノードのブリッジ・VLAN・SDN Fabric (OSPF) |
| `terraform/pve/vm` | 旧セグメントの VM (oc1-omada) |
| `terraform/pve/server-2` | server-2 上の lm-server (import 保存のみ) |
| `terraform/vpc/cloudflare` | Cloudflare Tunnel・Zero Trust ポリシー |
| `terraform/vpc/zone-dev` | atelier VM |
| `terraform/vpc/zone-private` | EVPN zone: private + prvmain VNet |
| `terraform/vpc/zone-private-k8s` | Talos クラスター・lb-1/2/3・egress-gateway |
| `terraform/vpc/zone-private-persistent` | PostgreSQL LXC (pg-1/2/3) |
| `terraform/vpc/zone-private-persistent-fs` | S3 互換ストレージ (SeaweedFS) LXC (swfs-cluster-1/2/3) |
| `terraform/vpc/zone-xxx` | その他 SND Zone |
| `truenas/` | TrueNAS の設定 (Terragrunt 管理外・単体の tofu 構成) |

注意点:

- state はローカル (`terraform.tfstate`) 管理。実行マシンを固定し、state ファイルの扱いに注意する
- 認証情報は `terraform/secrets.yaml` (SOPS 管理) から `root_sops.hcl` 経由で復号・読み込みされる。旧 `secrets.hcl` (`root.hcl`) は廃止済みで、参照するとエラーになる
- **BGP EVPN Controller は Terraform 管理外**であり、GUI (Datacenter > SDN > Controllers) で手動作成する

### 2.4 シークレットの変更

```bash
# 編集 (自動で復号 → エディタ → 再暗号化)
sops terraform/secrets.yaml
sops truenas/secrets.yaml
sops nix/hosts/<host>/secrets.yaml

# 新しい受信者 (Age 公開鍵) を追加した場合は .sops.yaml を編集して再暗号化
sops updatekeys <file>
```

Kubernetes 用のシークレットは、SOPS 暗号化したマニフェストをデプロイ対象リポジトリ側にコミットする (Argo CD の AVP プラグインが同期時に復号)。

鍵の管理区分・ローテーション手順は [secrets-management.md](./secrets-management.md) を参照。

## 3. クラスターのブートストラップ (再構築)

Talos クラスターをゼロから構築する手順。

```bash
# 1. SDN ゾーンが存在することを確認 (なければ先に apply)
terragrunt --terragrunt-working-dir terraform/vpc/zone-private apply

# 2. クラスター構築 (terragrunt apply → Talos bootstrap → kubeconfig 取得まで自動)
bash scripts/bootstrap-cluster.sh

# 3. CNI (Cilium)・Argo CD・シークレット・アプリの適用
#    事前に ~/.config/sops/age/argocd_key.txt (Argo CD 用 Age 鍵) が必要
bash scripts/apply-apps.sh
```

以降のアプリ管理はすべて Argo CD に委譲される。

## 4. コンポーネント別の運用

TODO: 

### 4.1 autopilot: クラスタ調査用kubeconfigの配布

`manifests/apps/autopilot/` は atelier のエージェント (autopilot5 等) がクラスタ調査に使う read-only
ServiceAccount（`autopilot-readonly` ClusterRole: 全namespace対象で `get`/`list`/`watch` のみ、
`secrets` は対象外）をArgo CD経由で発行する。SAのトークンからkubeconfigを組み立て
atelierへ配置する手順はスクリプト化されており、SOPSには載せない
（`secrets.env` と同じ、手動配置の運用）。

```bash
# manifests/apps/autopilot/ がArgo CDで同期済みであることを確認してから実行する
cd nuage-cluster
bash scripts/setup-autopilot-kubeconfig.sh            # atelier へ配置する
bash scripts/setup-autopilot-kubeconfig.sh <ホスト名>  # 別のホストへ配置する
```

配置先は対象ホストのデフォルトkubeconfigパス `~/.kube/config`（= `nixos` ユーザーの
`/home/nixos/.kube/config`）。デフォルトパスに置くため、ホスト側で `KUBECONFIG`
環境変数を設定する必要はない。ServiceAccountのトークンを再発行した場合や、kubeconfigが
壊れた場合は同スクリプトを再実行すればよい。

### 4.2 atelier: ノードへ入る SSH 鍵の配布

atelier のエージェントは `ssh <host>` で各 NixOS ホストに `agent` ユーザー (`nix/modules/agent-user.nix`、common.nix を読む全ホストにある) として入る。
権限は Mac の `nixos` と同じである。

鍵は Mac で作り、秘密鍵を SOPS のファイル `nix/hosts/atelier/secrets.yaml` (`agent_ed25519`) に入れる。
このファイルは admin・master と atelier 自身のホスト鍵で開ける (`.sops.yaml`)。atelier は sops-nix で秘密鍵を `/run/secrets/agent_ed25519` (0400・所有者 nixos) に置く。
`login-keys.yaml` とファイルを分けるのは、atelier に Mac 用の鍵を開かせないためである。
`authorized_keys` では `from="10.20.1.52,192.168.5.252"` で atelier の 2 本の足からに限り、`restrict` で転送をすべて禁じる。
転送を禁じているので lb-1 を踏み台にできない。atelier は SDN (10.20.1.0/24) にも LAN (192.168.5.0/24) にも直接届くため、
atelier の `/etc/ssh/ssh_config` (`nix/hosts/atelier/configuration.nix`) はリポジトリの `.ssh/ssh_config` を Include したうえで、
User を `agent`、鍵を `/run/secrets/agent_ed25519` にし、ProxyJump を使わないよう上書きする。

#### 鍵の作成・入れ替え

```bash
# 手元の nuage-cluster (リポジトリルート) で実行する。実行するたびに鍵を作り直す
bash scripts/gen-atelier-agent-key.sh
# nix/hosts/atelier/secrets.yaml と nix/modules/atelier-agent.pub を commit・push し、
# master に入ったら atelier、続けて残りの全ホストで nixos-upgrade を起動する
```

全ホストに新しい公開鍵が行き渡るまで、atelier からは入れない。

#### 確認 (atelier で)

```bash
ssh lb-1 id                                       # agent で、wheel に入っている
ssh lb-1 'sudo -n true && echo ok'                # ok と出る
ssh pg-cluster-1 hostname                         # ProxyJump なしで届く
```

### 4.3 atelier: 初期セットアップと更新

atelier は Orca サーバー (`orca serve`) を常駐させ、スマホや PC の Orca から同じワークスペースに入る作業場である。
nix (`nix/hosts/atelier/`) はツール・nix-ld・autopilot5・`orca-serve` の user ユニットを定義する。
Orca 本体とエージェント CLI (claude / agy / codex / opencode) は `~/setup.sh` が `~/.local` に入れる。
nixos ユーザーのシェル環境と、エージェントが読む個人の共通ルール (`rules.md`。autopilot5 の `home/AGENTS.md` の後ろに足す) は nix-config から読み込む。

VM を作った後 (nixos-bootstrap の完了後) に、次を順に行う。

```bash
ssh -F .ssh/ssh_config atelier

# 0. 一度だけ再起動する。nixos-bootstrap は起動処理の途中で本構成へ切り替えるため、
#    本構成で増えた linger (ログアウト中も orca-serve を動かす設定) がその起動では効かない
ls /var/lib/nixos-bootstrap-done && sudo systemctl reboot

# 1. bot (bot-wa-wa) の token を置く。人間の token は置かない (setup.sh が拒否する)
install -m 600 /dev/null /var/lib/atelier/secrets.env
vi /var/lib/atelier/secrets.env          # GH_TOKEN=github_pat_...

# 2. Orca 本体・エージェント CLI を入れ、git の名前を bot にし、orca-serve を起動し、
#    nuage のリポジトリ (setup.sh の REPOS) を ~/ghq にクローンして Orca に登録する
~/setup.sh

# 3. エージェントにログインする (それぞれ対話で認証する)
claude   # /login
agy
codex login --device-auth  # 画面が無いので、デバイスコード認証でログインする
# OpenCode は未ログインの公式無料枠で利用する。Orca では OpenCode V2 を選ぶ。
# agy にログインし直したら、アプリから呼ばれる agy (nix/hosts/atelier/agent-runner.nix) にも読み直させる
sudo systemctl restart agent-runner

# 4. クラスタ調査用の kubeconfig を置く (手元の nuage-cluster で実行)
bash scripts/setup-autopilot-kubeconfig.sh

# 5. ノードへ入る SSH 鍵は sops-nix が置く (4.2)。ホスト鍵は cloud-config で渡るので、作業は要らない
```

#### 既存の atelier に OpenCode を追加する

構成をマージした後、atelier で反映してから `nixos` ユーザーで通常のセットアップを実行する。
NixOS は無料枠のポリシーを `/etc/opencode/opencode.json` に読み取り専用で配布する。
個人設定の置き場所は `~/.config/opencode/` である。

```bash
sudo systemctl start nixos-upgrade &&
  journalctl -u nixos-upgrade -n 20 --no-pager -o cat &&
  ~/setup.sh
opencode --version
opencode models
```

Orca のワークスペースで OpenCode V2 を開き、無料モデルで一往復する。毎分の収集後、
`opencode stats --json` の使用量と Grafana の `agent="opencode"` のトークン・セッション数の増分を照合する。
推論トークンは `output` の内数である。推定コストは `nix/hosts/atelier/rates.yaml` に定義したモデルごとの単価で算定する。
無料モデルにもゼロ単価を定義する。利用するモデルが追加されたときは、公式の単価を確認して定義を追加する。
期間により単価が変わるモデルは、モデル直下に `from` / `until` (`YYYY-MM-DD` 形式の閉区間) を持つ YAML リスト形式で複数期間を定義でき、各ログのローカル日付に応じて適用単価を切り替える。

#### クライアント (Mac・iPhone) のペアリング

ペアリングコードは `--no-pairing` を外して `orca serve` を起動したときにだけ出る。
常駐ユニットは journald (VictoriaLogs へ転送される) にコードを残さないよう `--no-pairing` で動かしているので、
ペアリングするときだけ一時的に手で起動する。ペアリング済みのクライアントはその後も使える。
宛先は家の中でも出先でも `192.168.5.252` である (出先からは既存の Tailscale の subnet router 経由で届く)。

```bash
systemctl --user stop orca-serve
orca-ide serve --port 6769 --pairing-address ws://192.168.5.252:6769                   # Mac 用
orca-ide serve --port 6769 --pairing-address ws://192.168.5.252:6769 --mobile-pairing   # iPhone 用 (QR)
# 接続できたら Ctrl+C で止めて常駐に戻す
systemctl --user start orca-serve
```

#### 担当とモデルの更新

autopilot5 の担当 CLI の優先順とモデルは `nix/hosts/atelier/models.yaml` だけに書く。
通常は実装 agy・レビュー claude とし、認証切れ・利用上限・会話切れで利用不能になった場合だけ、
実装は agy → codex → claude、レビューは claude → codex → agy の順に切り替える。
`roles.impl` / `roles.review` が担当順、各エージェントの high / standard / light がモデルと effort を定義する。
実装に成功した CLI とモデルは修正でも維持し、再開に失敗したら停止する。
窓口は特別な指示がない限り `--impl` / `--reviewers` を指定せず、同じ CLI のレビューも別セッションで行う。
書き換えて push すると翌日の自動更新で反映される。急ぐときは atelier で `sudo systemctl start nixos-upgrade` を実行する。
今の並びは atelier で `autopilot-run models` で確認する。書き間違いは nix のビルドで落ちる。

#### 更新

```bash
~/setup.sh                        # すべて最新にする (orca-serve は再起動するが、セッションは残る)
                                  # リポジトリの本体も master を origin に揃える。別のブランチ・未 commit の変更・
                                  # origin に無い commit があるものは fetch だけにとどめ、一覧を出して失敗する
ORCA_IDE_VERSION=1.4.238 ~/setup.sh # Orca の版を指定する。スマホ・Mac の Orca と版を揃えるときに使う
```

Orca を再起動すると、動いているエージェントのセッションは残るが、そのセッションの状態表示 (作業中・待機中) と
完了通知は効かなくなる。効かせるにはエージェントを起動し直す。

### 4.4 nuage-device-farm (egress-gateway / atelier)

`egress-gateway` では `device-farm-relay.service` (`10.20.1.30:8090`, k8s 全 6 ノードからのみ許可) と `home-wifi-route.service` (`192.168.1.0/24` → `192.168.5.1` dev `eth2`) が稼働する。`atelier` では `dfarm`・`spiffe-helper-device-farm-token` (`/run/device-farm-token/device-farm.jwt`)・`/run/secrets/pi_debug_ssh_key` を配置する。

#### `egress-gateway` の `nixos-upgrade` 巻き戻し挙動

`egress-gateway` は `modules/auto-upgrade-rollback.nix` (`timeoutSec = 90`, `requiredUnits = [ ]`) が有効である。巻き戻しは次の 2 経路で発動する。

1. **switch 失敗による即時巻き戻し**: `switch-to-configuration-ng` が切り替え時の起動失敗 (非 0 終了で `auto-restart` 状態のものを含む) を検知すると終了コード 4 を返す。`nixos-upgrade-post-check` は `SERVICE_RESULT != success` かつ `generation_changed == true` を見て、90 秒を待たずに前世代へロールバックする。
2. **事後ヘルスチェック失敗による巻き戻し**: switch 自体が通過しても、`device-farm-relay.service` は `StartLimitIntervalSec = 60`・`StartLimitBurst = 5` (`RestartSec = "5s"`) により起動失敗を繰り返すと約 20〜25 秒で `failed` へ遷移し、`home-wifi-route.service` も失敗時は即 `failed` になる。これにより `systemctl is-system-running` が `degraded`・`failed_units` が非空となり、`timeoutSec = 90` 以内に前世代へ自動ロールバックする (`StartLimit` 未指定の既定値 `10s / 5 回` では上限に届かず `auto-restart` を繰り返すため、明示指定してこの抜け道を塞いでいる)。

その他の注意点:

- `relay` は起動時に `SPIFFE_JWKS_URL` へアクセスしない (初回検証時に遅延取得) ため、`spire-oidc.wpcapp.net` の一時断では起動失敗・巻き戻しを起こさない。
- `policy.yaml` の欠落や必須環境変数の不正、あるいは LXC 再作成等で `/etc/systemd/network/eth2.network` のファイル名が変わった場合はユニットが `failed` になり、無関係な後続の自動更新も含めて巻き戻される。
- 自動・手動いずれのロールバックでも、drop-in ファイルが消えただけでは `192.168.1.0/24` の経路がカーネルに残りうる。戻した後は `sudo networkctl reload` と `ip -4 route show 192.168.1.0/24` で経路を確認する。

#### `atelier` 更新時の注意点

- `orca-serve.service` の `environment` 変更により、更新時に `orca-serve` が再起動しうる。作業の切れ目に実行し、更新後は動作中だったエージェントを起動し直す (4.3 参照)。
- `DEVICE_FARM_*` 環境変数は既存のターミナル・セッションには引き継がれないため、新しいターミナルで確認する。

#### 確認コマンド

```bash
# egress-gateway: 中継役・経路・haproxy・JWKS 到達確認
ssh egress-gateway 'systemctl show device-farm-relay -p Result -p ExecMainStatus -p NRestarts -p ActiveState -p SubState'
ssh egress-gateway 'ip -4 route show 192.168.1.0/24 && ip -4 route get 192.168.1.1'
ssh egress-gateway 'curl -fsS http://10.20.1.30:8404/metrics | grep "^haproxy_server_status" | grep " 1$"'
ssh egress-gateway 'curl -fsS https://spire-oidc.wpcapp.net/keys' | jq .

# atelier: JWT-SVID・SSH 鍵権限・dfarm・環境変数の確認 (新しいターミナルで実行)
ssh atelier 'systemctl status spiffe-helper-device-farm-token --no-pager'
ssh atelier 'getfacl /run/device-farm-token /run/device-farm-token/device-farm.jwt'
ssh atelier 'stat -c "%a %U:%G %n" /run/secrets/pi_debug_ssh_key'
ssh atelier 'dfarm --help && env | grep ^DEVICE_FARM_'
```

## 5. 障害対応チェックリスト

### アプリにアクセスできない (`*.wpcapp.net` / `*.cluster.wpc` が開けない)

1. DNS: `dig @192.168.5.200 argocd.wpcapp.net` → 応答がなければ lb の CoreDNS / VIP を確認
2. VIP: keepalived がどの lb にいるか確認 (上記 4.1)。全滅していれば lb LXC を Proxmox から再起動
3. HAProxy → NodePort: `curl -vk https://192.168.5.200` で 応答を確認。worker ノードの NodePort (30443) が生きているか
4. k8s 内: `kubectl get pods -A | grep -v Running`、`kubectl get applications -n argocd` で Degraded を確認

### kubectl が繋がらない

1. `KUBECONFIG` が設定されているか (`connection refused (localhost:8080)` は未設定のサイン)
2. lb の 6443 が通るか: `nc -vz 192.168.5.200 6443` (許可ソースは `192.168.5.0/24` のみ)
3. CP ノードの状態: `talosctl -e 192.168.5.200:50000 -n 10.20.1.11 etcd status`

### Argo CD が Sync しない / Secret が壊れる

1. `kubectl describe application <app> -n argocd` でエラー内容を確認
2. SOPS 復号エラーの場合、`sops-age-key` Secret (argocd namespace) が存在するか確認。消えていれば `apply-apps.sh` 内の手順で再登録
3. repo-server の AVP プラグインログ: `kubectl logs -n argocd deploy/argocd-repo-server -c avp`

### NixOS LXC が設定を反映しない

1. `journalctl -u nixos-upgrade.service` で autoUpgrade の失敗理由を確認 (flake 評価エラー・ネットワーク不通が多い)
2. sops-nix の復号失敗の場合、`/var/lib/sops-nix/key.txt` が存在するか確認 (Terraform が LXC 作成時に注入する)

### Proxmox ノード障害

- 全ロール (CP / worker / lb / pg) が 3 ノードに分散配置されているため、1 ノード停止では quorum (etcd / PVE cluster) は維持される
- 復旧後、Talos ノードは自動で再参加する。keepalived は nopreempt のため VIP は移動したまま
- ノードの入れ替え手順は [2025-09-15-replace-all-node.md](./operations/2025-09-15-replace-all-node.md) を参照

### その他の既知の問題

[troubleshooting.md](./troubleshooting.md) を参照 (GPU パススルー、multipass 等)。

## 6. 定期・随時のメンテナンスタスク

| タスク | 頻度 | 方法 |
| :-- | :-- | :-- |
| NixOS flake input の更新 | 随時 | `nix flake update nix-config --flake ./nix` → push (autoUpgrade で反映) |
| Talos / Kubernetes バージョンアップ | 随時 | `modules/k8s-cluster/talos.tf` のバージョンを更新して apply。CP → worker の順にローリング |
| Cilium 等 Helm チャート更新 | 随時 | `manifests/bootstrap/cilium/kustomization.yaml` の version を更新 |
| Terraform provider 更新 | 随時 | `terraform/root_sops.hcl` の version を更新 |
| terraform.tfstate のバックアップ | 変更時 | ローカル state のため、実行マシンのバックアップに含める |
| Age マスターキーのバックアップ確認 | 年 1 回程度 | 1Password 等に `~/.config/sops/age/keys.txt` があるか確認 |

## 7. 既知の技術的負債・注意点

- **`scripts/apply-datastore.sh` は旧構成向け**: 参照先の `terraform/environments/dev-persistent` や `playbooks/postgres.yml` は現存しない
- **`playbooks/` が古い**: 過去に構築した NFS 等は Terragrunt + NixOS 構成に未移行
- **Terraform state がローカル**: リモートバックエンド未導入のため、実行マシンの喪失 = state の喪失となる
- **EVPN Controller / zfs 等は手動設定**: [setup.md](./setup.md) 参照
- **監視・バックアップは整備途上** (README の TODO): nuage-monitoring-stack は Argo CD 管理だが、PBS 等のバックアップ基盤は未構築
