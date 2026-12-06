# sops-nix 利用 12 ホストへの PQ Age 秘密鍵生成・配布手順 (PR 2-B-1)

PQC（耐量子暗号）移行計画（`k-wa-wa/nuage-cluster#174`）のステップ 2-B における、全 12 台の `sops-nix` 利用ホストへ PQ Age 秘密鍵（`sops-age-key.txt`）を生成・配布・検証するための運用手順書である。

## 位置づけと前提

- 本手順は PR 2-B-1（`k-wa-wa/nuage-cluster#191`）の作業ブランチ **`feat/sops-pq-host-keys` 上でマージ前に実施**し、実機配布と検証が完了して問題が無いことを確認したうえで PR をマージする。
- **マージ前にこのブランチで実施する理由**: `sops-age-keys.yaml` が無い状態で PR 2-B-1 を `master` へマージすると、`data "sops_file"` の参照先不在により `terraform/pve/hosts-secrets`・`terraform/vpc/zone-dev`・`terraform/vpc/zone-private-k8s` の 3 スタックが一時的に `plan` / `apply` 不可になる。同一ブランチ上で鍵生成・実機反映まで完了させてからマージすることで、`master` を常に `plan` / `apply` 可能な状態に保てる。
- `sops-install-secrets` は `sops.age.keyFile` 指定先が存在しないとエラーで失敗するため、PR 2-B-1 には NixOS 側の `sops.age.keyFile` 設定を含めていない（そのため手順 4 で `bluray-extractor` を再作成し `master` から `nixos-bootstrap` しても現行の `ssh_host_ed25519_key` で問題なく起動し、同時に `sops-age-key.txt` の注入も検証できる）。全 12 ホストへの配置確認と PR #191 のマージ後に、別 PR（2-B-2）で NixOS 側の有効化を行う。
- 対象ホスト（12 台）:
  - LXC（10 台）: `lb-1`, `lb-2`, `lb-3`, `pg-cluster-1`, `pg-cluster-2`, `pg-cluster-3`, `swfs-cluster-1`, `swfs-cluster-2`, `swfs-cluster-3`, `mainframe`
  - VM（2 台）: `atelier`, `bluray-extractor`
- 対象外ホスト（3 台、`sops-nix` 未使用）:
  - `egress-gateway`, `chaos-monitor`, `lm-server`
- コマンドはすべて、Terraform state と管理者用 Age 秘密鍵（`~/.config/sops/age/keys.txt`）を持つ手元端末（Mac 等）のリポジトリルートで実行する。

```bash
export PATH=$HOME/.nix-profile/bin:$PATH
```

---

## 1. ブランチ取得・PQ Age 鍵生成・`sops-age-keys.yaml` の追加

PR #191 のブランチ（`feat/sops-pq-host-keys`）をチェックアウトし、全 12 ホストの PQ Age 鍵（ML-KEM-768 + X25519 ハイブリッド）を生成する。

```bash
git fetch origin
git checkout -B feat/sops-pq-host-keys origin/feat/sops-pq-host-keys

bash scripts/gen-host-age-keys.sh --all
```

実行時に以下の 2 点を確認する。

1. `terraform/pve/hosts-secrets/sops-age-keys.yaml` が作成されていること。
2. 標準出力に表示された **公開鍵一覧（`age1pq1...`）** と **`.sops.yaml` 更新用公開鍵スニペット** を、次のステップ 2-C 用に安全なメモへ控えること（秘密鍵 `AGE-SECRET-KEY-PQ-1...` は出力されない）。

SOPS 暗号化チェックを通したうえで、変更をコミットして `feat/sops-pq-host-keys` へプッシュする（PR #191 に追加され、CI の `sops-check` 等が走る）。

```bash
bash scripts/check-sops.sh
git add terraform/pve/hosts-secrets/sops-age-keys.yaml
git commit -m "chore(sops): 全 12 ホストの PQ Age 秘密鍵を生成"
git push origin feat/sops-pq-host-keys
```

---

## 2. `terraform/pve/hosts-secrets` の適用と LXC 10 台の確認

`terraform/pve/hosts-secrets` は `ssh-agent` 経由で Proxmox ホストの `root` へ接続するため、先に `.ssh/keys/pve-root` を登録する。

```bash
ssh-add .ssh/keys/pve-root
terragrunt --working-dir terraform/pve/hosts-secrets plan
```

`plan` 出力で以下を確認する。

- 対象 10 台（`lb-1`〜`lb-3`, `pg-cluster-1`〜`pg-cluster-3`, `swfs-cluster-1`〜`swfs-cluster-3`, `mainframe`）について、`module.<host>.terraform_data.upload_sops_age_key[0]` のみが新規作成（`will be created`）されること。
- 既存の `upload_file` リソースに置換・変更が出ないこと。
- `module.egress-gateway` および `module.chaos-monitor` に一切差分が出ないこと。

確認できたら `apply` する。

```bash
terragrunt --working-dir terraform/pve/hosts-secrets apply
```

LXC 10 台（コンテナ内）および対象外 LXC 2 台を確認する。なお、非特権 LXC（`lb-1`〜`lb-3`）は Proxmox ホスト側では `100000:100000` 所有・コンテナ内では `root:root` として見え、`/var/lib/nix-provisioning` はコンテナ内から読み取り専用（`ro`）だが、`hosts-secrets` は Proxmox ホスト側 `/var/lib/pve/<host>/` へ直接書き込むため正常に配置される。

```bash
# 対象 LXC 10 台の確認 (権限 600、所有者 root:root、行数 3、PQ 秘密鍵 1 行、公開鍵行表示)
for h in lb-1 lb-2 lb-3 pg-cluster-1 pg-cluster-2 pg-cluster-3 swfs-cluster-1 swfs-cluster-2 swfs-cluster-3 mainframe; do
  echo "=== $h ==="
  ssh -n "$h" 'sudo stat -c "%a %U:%G %n" /var/lib/nix-provisioning/sops-age-key.txt && echo "lines=$(sudo cat /var/lib/nix-provisioning/sops-age-key.txt | wc -l) pq_key=$(sudo grep -c "^AGE-SECRET-KEY-PQ-1" /var/lib/nix-provisioning/sops-age-key.txt)" && sudo awk "/^# public key: / { print \"pubkey=\" \$4 }" /var/lib/nix-provisioning/sops-age-key.txt'
done

# 対象外 LXC 2 台には配置されていないこと (SSH 失敗を absent と誤認しないよう成否と存在を分ける)
for h in egress-gateway chaos-monitor; do
  echo "=== $h ==="
  if key_state=$(ssh -n "$h" 'test -e /var/lib/nix-provisioning/sops-age-key.txt && echo exists || echo absent'); then
    if [ "$key_state" = "exists" ]; then
      echo "NG: exists"
    else
      echo "OK: absent"
    fi
  else
    echo "NG: ssh failed"
  fi
done
```

---

## 3. `terraform/vpc/zone-dev` の適用と `atelier` 実機への初回手動配置

### State と VM が壊れない理由

`terraform/vpc/zone-dev/atelier.tf` の `proxmox_virtual_environment_vm.atelier` には `lifecycle { ignore_changes = [initialization[0].user_data_file_id] }` が設定されている。そのため、cloud-config snippet（`proxmox_virtual_environment_file.atelier_cloud_config`）を更新して `user_data_file_id` が変化しても、稼働中の `atelier` VM 本体は再作成・変更されず state も維持される（`terraform import` は不要である）。

### Plan と Apply

```bash
terragrunt --working-dir terraform/vpc/zone-dev plan
```

`plan` 出力で以下を確認する。

- `proxmox_virtual_environment_file.atelier_cloud_config` のみが変更（または置換）されること。
- `proxmox_virtual_environment_vm.atelier` に変更・置換が一切出ないこと。

```bash
terragrunt --working-dir terraform/vpc/zone-dev apply
```

### 稼働中 `atelier` 実機への初回手動配置

`ignore_changes` により稼働中の `atelier` には新しい cloud-config が反映されないため、SOPS から復号した鍵をパイプ経由で直接 `/var/lib/nix-provisioning/sops-age-key.txt` へ配置する（秘密鍵をローカルファイルやシェル履歴へ残さない）。

```bash
(
  set -euo pipefail
  umask 077
  sops -d --extract '["atelier"]' terraform/pve/hosts-secrets/sops-age-keys.yaml \
    | ssh atelier 'sudo install -d -m 755 -o root -g root /var/lib/nix-provisioning && sudo install -m 600 -o root -g root /dev/stdin /var/lib/nix-provisioning/sops-age-key.txt'
)
```

配置結果を確認する。

```bash
ssh atelier 'sudo stat -c "%a %U:%G %n" /var/lib/nix-provisioning/sops-age-key.txt && echo "lines=$(sudo cat /var/lib/nix-provisioning/sops-age-key.txt | wc -l) pq_key=$(sudo grep -c "^AGE-SECRET-KEY-PQ-1" /var/lib/nix-provisioning/sops-age-key.txt)" && sudo awk "/^# public key: / { print \"pubkey=\" \$4 }" /var/lib/nix-provisioning/sops-age-key.txt'
```

---

## 4. `terraform/vpc/zone-private-k8s` の適用と `bluray-extractor` 再作成検証

`bluray-extractor` は宣言的構成で永続状態を持たないため、cloud-config 更新に伴う VM 再作成で `nixos-base-vm.qcow2` + `nixos-bootstrap` によるゼロからの自動注入経路を検証する。

```bash
terragrunt --working-dir terraform/vpc/zone-private-k8s plan
```

`plan` 出力を確認し、無関係なリソース差分が混ざる場合は `-target` で `bluray-extractor` のみに絞って適用する。

- **通常（`proxmox_virtual_environment_vm.bluray_extractor` の再作成 `must be replaced` が出る場合）**:

```bash
terragrunt --working-dir terraform/vpc/zone-private-k8s apply \
  -target=proxmox_virtual_environment_file.bluray_extractor_cloud_config \
  -target=proxmox_virtual_environment_vm.bluray_extractor
```

- **万一 `bluray_extractor` VM の置換が検出されない場合**: `-replace` を明示して強制再作成する。

```bash
terragrunt --working-dir terraform/vpc/zone-private-k8s plan \
  -replace=proxmox_virtual_environment_vm.bluray_extractor \
  -target=proxmox_virtual_environment_file.bluray_extractor_cloud_config \
  -target=proxmox_virtual_environment_vm.bluray_extractor

terragrunt --working-dir terraform/vpc/zone-private-k8s apply \
  -replace=proxmox_virtual_environment_vm.bluray_extractor \
  -target=proxmox_virtual_environment_file.bluray_extractor_cloud_config \
  -target=proxmox_virtual_environment_vm.bluray_extractor
```

VM の起動と `nixos-bootstrap` の完了を待つ（6〜8 分程度かかる。`nixos-bootstrap` 完了前は `base-vm` イメージの仮ホスト鍵が使われるため通常の `ssh bluray-extractor` は `REMOTE HOST IDENTIFICATION HAS CHANGED` で弾かれるが、プロビジョニング途中の状態を確かめたい場合は `-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null` を付けて `systemctl status nixos-bootstrap` を確認する。完了後は `ssh_host_ed25519_key` に切り替わり、`.ssh/known_hosts` のまま接続できる）。

```bash
# nixos-bootstrap 完了確認 (/var/lib/nixos-bootstrap-done の存在とサービス結果)
ssh bluray-extractor 'test -f /var/lib/nixos-bootstrap-done && echo "OK: bootstrap done" && systemctl status nixos-bootstrap --no-pager -n 10'

# sops-age-key.txt の権限・所有者・行数・形式確認
ssh bluray-extractor 'sudo stat -c "%a %U:%G %n" /var/lib/nix-provisioning/sops-age-key.txt && echo "lines=$(sudo cat /var/lib/nix-provisioning/sops-age-key.txt | wc -l) pq_key=$(sudo grep -c "^AGE-SECRET-KEY-PQ-1" /var/lib/nix-provisioning/sops-age-key.txt)" && sudo awk "/^# public key: / { print \"pubkey=\" \$4 }" /var/lib/nix-provisioning/sops-age-key.txt'

# sops-nix 復号済みシークレットとタイマーの稼働確認 (/run/secrets は 0751 のため一般ユーザー権限で glob 展開しない)
ssh bluray-extractor 'sudo ls -la /run/secrets/ && systemctl is-active pechka-extract.timer && systemctl --failed --no-pager'
```

---

## 5. 全 12 ホスト一括検証・PR マージ・PR 2-B-2 移行条件

全 12 ホストの実機ファイルと SOPS 原本（`terraform/pve/hosts-secrets/sops-age-keys.yaml`）の内容を SHA-256 ハッシュで突合し、対象外 3 ホストに影響が無いことを一括検証する。

```bash
bash -s <<'EOF'
set -euo pipefail

TARGETS=(
  lb-1 lb-2 lb-3
  pg-cluster-1 pg-cluster-2 pg-cluster-3
  swfs-cluster-1 swfs-cluster-2 swfs-cluster-3
  mainframe atelier bluray-extractor
)
EXCLUDED=(egress-gateway chaos-monitor lm-server)

sha256_stdin() {
  if command -v sha256sum > /dev/null; then
    sha256sum | awk '{print $1}'
  else
    shasum -a 256 | awk '{print $1}'
  fi
}

for h in "${TARGETS[@]}"; do
  expected_sha=$(sops -d --extract "[\"$h\"]" terraform/pve/hosts-secrets/sops-age-keys.yaml | sha256_stdin)
  expected_pub=$(sops -d --extract "[\"$h\"]" terraform/pve/hosts-secrets/sops-age-keys.yaml | age-keygen -y)
  if ! remote_info=$(ssh -n "$h" 'sudo stat -c "%a %U:%G" /var/lib/nix-provisioning/sops-age-key.txt && sudo cat /var/lib/nix-provisioning/sops-age-key.txt | wc -l && sudo sha256sum /var/lib/nix-provisioning/sops-age-key.txt | awk "{print \$1}"' | tr '\n' ' '); then
    echo "NG: $h (SSH 失敗または /var/lib/nix-provisioning/sops-age-key.txt 不在)"
    exit 1
  fi
  read -r mode owner lines actual_sha <<< "$remote_info"
  if [ "$mode" != "600" ] || [ "$owner" != "root:root" ] || [ "$lines" != "3" ] || [ "$actual_sha" != "$expected_sha" ]; then
    echo "NG: $h (mode=$mode owner=$owner lines=$lines sha_match=$([ "$actual_sha" = "$expected_sha" ] && echo yes || echo no))"
    exit 1
  fi
  echo "OK: $h ($mode $owner lines=$lines pub=$expected_pub)"
done

for h in "${EXCLUDED[@]}"; do
  if ! key_state=$(ssh -n "$h" 'test -e /var/lib/nix-provisioning/sops-age-key.txt && echo exists || echo absent'); then
    echo "NG: $h への SSH 接続に失敗した (停止中であれば起動状態または cloud-config 定義を確認する)"
    exit 1
  fi
  if [ "$key_state" = "exists" ]; then
    echo "NG: $h に不要な sops-age-key.txt が存在する"
    exit 1
  fi
  echo "OK: $h (sops-age-key.txt $key_state)"
done
EOF
```

### PR #191 のマージと PR 2-B-2 への移行条件

以下のすべてが満たされたことを確認し、`k-wa-wa/nuage-cluster#191` の CI（`sops-check`・`test-scripts` 等）が通っている状態で PR をマージする。マージ後、`master` を最新化してから NixOS 側へ `sops.age.keyFile = "/var/lib/nix-provisioning/sops-age-key.txt";` を追加する PR 2-B-2 へ進む。

- [ ] 全 12 ホストで `/var/lib/nix-provisioning/sops-age-key.txt` が `600 root:root`・3 行で存在し、`sops-age-keys.yaml` 内の原本と SHA-256 が一致している。
- [ ] `egress-gateway`・`chaos-monitor`・`lm-server` に `sops-age-key.txt` が存在せず、既存構成に差分が無い。
- [ ] `bluray-extractor` の VM 再作成と `nixos-bootstrap` が完了し、`/run/secrets/pechka_minio_*` および `pechka-extract.timer` が正常稼働している。
- [ ] `atelier` の VM 本体が再作成されず state・ワークスペースが維持されたまま、`sops-age-key.txt` が配置されている。
- [ ] 全 12 ホストの PQ 公開鍵（`age1pq1...`）が控えられている。
- [ ] `k-wa-wa/nuage-cluster#191` の CI が通り、マージ済みである。
