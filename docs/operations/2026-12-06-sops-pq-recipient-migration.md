# SOPS 共通鍵・暗号文の PQ Age (`age1pq1...`) 全面移行手順と実施記録

PQC（耐量子暗号）移行計画（`k-wa-wa/nuage-cluster#174`）に基づき、Argo CD・NixOS・Terraform および公開 4 リポジトリの SOPS 暗号文を古典 X25519（`age1...`）からハイブリッド PQ Age（`age1pq1...` / ML-KEM-768 + X25519）へ無停止で切り替えた手順と記録である。

※ 対象 12 ホストへの `sops-age-key.txt` 生成・配布手順自体は [2026-12-06-sops-pq-age-keys.md](2026-12-06-sops-pq-age-keys.md) を参照。

---

## 1. 全体構成と実施順序

ファイル単位で最も弱い受信者鍵が安全性を決めるため、以下の順で周辺ツール・復号鍵を先に拡張してから受信者を切り替え、最後に古典鍵フォールバックを停止した。

| 段階 | 内容 | PR / 状態 |
| :--- | :--- | :--- |
| **1. Argo CD 対応** | `argocd-vault-plugin` v1.18.1 を `sops v3.13.3` + `mikefarah/yq v4.53.2` + `sops-replace.sh` の CMP へ置換し、6 アプリの同期を確認 | `k-wa-wa/nuage-cluster#187`（完了） |
| **2-A. `sops-nix` 更新** | `nix/flake.nix` の `sops-nix` を `d797e27` へ更新し、全 12 ホストへ適用 | `k-wa-wa/nuage-cluster#189`（完了） |
| **2-B-1. ホスト PQ 鍵配布** | `scripts/gen-host-age-keys.sh` で 12 ホスト分の `sops-age-key.txt` を生成し、LXC 10 台・VM 2 台へ配布 | `k-wa-wa/nuage-cluster#191`（完了） |
| **2-B-2. `keyFile` 有効化** | `nix/modules/sops.nix` で `sops.age.keyFile` を有効化（`sshKeyPaths` と併用）し、全 12 ホストへ適用 | `k-wa-wa/nuage-cluster#192`（完了） |
| **2-C-1. 共通鍵 PQ 準備** | `admin_key` / `master_key` / `argocd_key` の PQ 鍵生成、`keys.txt` / K8s Secret への新旧併用設定、`terragrunt` / `carlpett/sops` の PQ 対応検証 | Mac・クラスタ側で実施（完了） |
| **2-C-2a〜c. 再暗号化** | 4 リポジトリの `.sops.yaml` 更新と `sops updatekeys`、Argo CD・NixOS 全 12 ホストでの実復号確認 | `nuage-honeytrap#9`, `nuage-monitoring-stack#84`, `pechka#126`, `nuage-cluster#194`（完了） |
| **2-C-3. 古典鍵停止** | `nix/modules/sops.nix` へ `sops.age.sshKeyPaths = lib.mkForce [ ];` を追加し、Argo CD `sops-age-key` から旧鍵を除外 | `k-wa-wa/nuage-cluster#195`（完了） |
| **2-D. 値ローテーション** | 過去 Git コミット履歴の HNDL 対策として SOPS 内シークレット値を順次更新 | 未着手（次ステップ） |

---

## 2. 事前検証（`sops` / `terragrunt` / `carlpett/sops`）

1. **`sops 3.13.3` の新旧鍵併用**:
   - 1 つの `keys.txt`（`SOPS_AGE_KEY_FILE`）内に古典鍵（`AGE-SECRET-KEY-1...`）と PQ 鍵（`AGE-SECRET-KEY-PQ-1...`）を併記すると、新旧どちらの暗号文も復号できる。
2. **`terragrunt v1.0.4` / `carlpett/sops v1.4.1`**:
   - 一時ディレクトリでダミーの PQ 鍵（`age1pq1...`）を用いたテストを実行し、`sops_decrypt_file()` および `data "sops_file"` が追加設定なしで復号できることを確認した。

---

## 3. 手順 A: 管理者鍵・Argo CD 鍵への PQ 鍵併用（無停止移行）

Git 側の暗号文を切り替える前に、Mac と Argo CD が新旧両方の暗号文を復号できる状態を作る。

### 3.1 Mac 側の鍵生成と既存ファイルへの追記

```bash
(
  set -euo pipefail
  umask 077

  AGE_DIR="$HOME/.config/sops/age"
  BACKUP_DIR="$AGE_DIR/backup-pre-pq-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$BACKUP_DIR"

  cp -p "$AGE_DIR/keys.txt" "$BACKUP_DIR/keys.txt"
  cp -p "$AGE_DIR/argocd_key.txt" "$BACKUP_DIR/argocd_key.txt"

  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT

  age-keygen -pq -o "$TMP_DIR/admin_pq.txt" 2>/dev/null
  age-keygen -pq -o "$TMP_DIR/argocd_pq.txt" 2>/dev/null
  age-keygen -pq -o "$AGE_DIR/master_key_pq.txt" 2>/dev/null

  {
    echo ""
    echo "# PQ admin_key ($(date +%Y-%m-%d))"
    cat "$TMP_DIR/admin_pq.txt"
  } >> "$AGE_DIR/keys.txt"

  {
    echo ""
    echo "# PQ argocd_key ($(date +%Y-%m-%d))"
    cat "$TMP_DIR/argocd_pq.txt"
  } >> "$AGE_DIR/argocd_key.txt"

  echo "admin_key:  $(age-keygen -y "$TMP_DIR/admin_pq.txt")"
  echo "master_key: $(age-keygen -y "$AGE_DIR/master_key_pq.txt")"
  echo "argocd_key: $(age-keygen -y "$TMP_DIR/argocd_pq.txt")"
)
```

- `master_key_pq.txt` は 1Password 等の既存バックアップ先へ退避したうえで不要なら手元の平文を削除する（ステップ 2-D 完了までは旧 `master_key`・`keys.txt` のバックアップも残す）。

### 3.2 Argo CD Secret 更新とロールアウト

```bash
export KUBECONFIG=~/ghq/github.com/k-wa-wa/nuage-cluster/terraform/vpc/zone-private-k8s/kubeconfig

kubectl create secret generic sops-age-key \
  --namespace argocd \
  --from-file=keys.txt="$HOME/.config/sops/age/argocd_key.txt" \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n argocd rollout restart deployment/argocd-repo-server
kubectl -n argocd rollout status deployment/argocd-repo-server

# コンテナ内に古典鍵・PQ 鍵の両方が入ったことを本数のみ確認
kubectl -n argocd exec deployment/argocd-repo-server -c argocd-vault-plugin-kustomize -- \
  sh -c 'echo "total=$(grep -c "^AGE-SECRET-KEY-" /home/argocd/.config/sops/age/keys.txt) pq=$(grep -c "^AGE-SECRET-KEY-PQ-1" /home/argocd/.config/sops/age/keys.txt)"'
```

---

## 4. 手順 B: 各リポジトリの `.sops.yaml` 更新と `sops updatekeys`

影響範囲の小さい順に進める。

1. **アプリ 3 リポジトリ（`nuage-honeytrap` → `nuage-monitoring-stack` → `pechka`）**
   - `.sops.yaml` の `&admin_key`, `&master_key`, `&argocd_key` をすべて新しい `age1pq1...` 公開鍵へ差し替える。
   - 対象ファイルに `sops updatekeys -y` を実行し、`recipient: age1[^p]` が残っていないこと・`admin_key` と `argocd_key` 双方で `sops -d` が通ることを確認する。
   - 対象ファイル:
     - `nuage-honeytrap`: `k8s/overlays/prod/secrets/prod-secrets.yaml`
     - `nuage-monitoring-stack`: `k8s/overlays/prod/secrets/prod-secrets.yaml`
     - `pechka`: `k8s/overlays/prod/secrets/prod-secrets.yaml`, `k8s/overlays/preview-secret/secrets/preview-seed-secrets.yaml`
   - 各 PR マージ後、Argo CD で Hard Refresh を実行し `Synced` / `Healthy` を確認する。

2. **`nuage-cluster`（全 15 受信者・全 16 SOPS ファイル）**
   - `.sops.yaml` の 3 共通鍵と 12 ホスト鍵（各ホストの `/var/lib/nix-provisioning/sops-age-key.txt` 記載の `# public key: age1pq1...`）をすべて `age1pq1...` へ更新する。
   - 全 16 SOPS ファイルに対して `sops updatekeys -y` を実行し、`bash scripts/check-sops.sh`・`sops -d`（`admin_key` / `argocd_key`）・`terragrunt plan` で検証する。
   - PR（`k-wa-wa/nuage-cluster#194`）マージ後、全 12 ホストへ `nixos-upgrade`（`atelier` は `nixos-rebuild switch --refresh`）を順次適用し、全ホストの `/run/secrets/` 更新と `Healthcheck passed` を確認する。
   - あわせて Argo CD の残り 3 アプリ（`cert-manager-prod`, `litellm-prod`, `spire-prod`）を Hard Refresh して確認する。

```bash
export KUBECONFIG=~/ghq/github.com/k-wa-wa/nuage-cluster/terraform/vpc/zone-private-k8s/kubeconfig
for app in cert-manager-prod spire-prod litellm-prod pechka-app nuage-monitoring-stack-app nuage-honeytrap-app; do
  kubectl -n argocd annotate application "$app" argocd.argoproj.io/refresh=hard --overwrite
done
kubectl -n argocd get application cert-manager-prod spire-prod litellm-prod pechka-app nuage-monitoring-stack-app nuage-honeytrap-app
```

---

## 5. 手順 C: 古典鍵フォールバックの停止（仕上げ）

### 5.1 NixOS 側（`k-wa-wa/nuage-cluster#195`）

`nix/modules/sops.nix` に以下を追加し、マージ後に全 12 ホストへ順次適用する（`dry-activate` / `switch --refresh` で `Imported .../ssh_host_ed25519_key` が出なくなること、全ホスト `systemctl --failed` 0 件を確認）。

```nix
sops.age.sshKeyPaths = lib.mkForce [ ];
```

### 5.2 Argo CD 側 Secret からの古典鍵除外

```bash
(
  set -euo pipefail
  umask 077
  ARGOCD_KEY="$HOME/.config/sops/age/argocd_key.txt"
  TMP_FILE="$(mktemp)"
  trap 'rm -f "$TMP_FILE"' EXIT
  grep -v '^AGE-SECRET-KEY-1' "$ARGOCD_KEY" > "$TMP_FILE"
  [ "$(grep -c '^AGE-SECRET-KEY-PQ-1' "$TMP_FILE")" = "1" ]
  mv "$TMP_FILE" "$ARGOCD_KEY"
  chmod 600 "$ARGOCD_KEY"
)

export KUBECONFIG=~/ghq/github.com/k-wa-wa/nuage-cluster/terraform/vpc/zone-private-k8s/kubeconfig
kubectl create secret generic sops-age-key \
  --namespace argocd \
  --from-file=keys.txt="$HOME/.config/sops/age/argocd_key.txt" \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n argocd rollout restart deployment/argocd-repo-server
kubectl -n argocd rollout status deployment/argocd-repo-server
```

---

## 6. 残作業（ステップ 2-D）

- 過去の Git 履歴には古典鍵暗号文が残っているため、SOPS 管理下のシークレット値（パスワード・API キー・SSH ホスト鍵・SPIRE CA 鍵等）を順次ローテーションする。
- Mac の `$HOME/.config/sops/age/keys.txt` に残している旧 `admin_key` と `backup-pre-pq-*` は、過去履歴の参照や全値ローテーション完了を確認した後に安全に整理する。
