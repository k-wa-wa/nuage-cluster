#!/usr/bin/env bash
set -euo pipefail

# sops-nix を利用する対象ホストごとの PQ Age 鍵 (ML-KEM-768 + X25519 ハイブリッド) を生成し、
# 秘密鍵 (age-keygen -pq 出力) を SOPS ファイル (terraform/pve/hosts-secrets/sops-age-keys.yaml) に書き込む。
# 公開鍵 (age1pq1...) は .sops.yaml 更新用 (ステップ 2-C) に標準出力へ表示する。
# 平文の秘密鍵は一時ディレクトリにだけ置き、終わったら消す。秘密鍵は標準出力・コマンド引数へ出さない。
#
# 使い方:
#   cd nuage-cluster && bash scripts/gen-host-age-keys.sh <ホスト名>...
#   cd nuage-cluster && bash scripts/gen-host-age-keys.sh --all
# 対象ホストは sops-nix を利用する 12 ホストに限る (egress-gateway / chaos-monitor / lm-server 等は対象外)。

OUT=terraform/pve/hosts-secrets/sops-age-keys.yaml

TARGET_HOSTS=(
  lb-1
  lb-2
  lb-3
  pg-cluster-1
  pg-cluster-2
  pg-cluster-3
  swfs-cluster-1
  swfs-cluster-2
  swfs-cluster-3
  mainframe
  atelier
  bluray-extractor
)

usage() {
  local exit_code="${1:-1}"
  cat >&2 <<'EOF'
使い方:
  bash scripts/gen-host-age-keys.sh <ホスト名>...
  bash scripts/gen-host-age-keys.sh --all

対象ホスト (sops-nix 利用 12 台):
  lb-1 lb-2 lb-3
  pg-cluster-1 pg-cluster-2 pg-cluster-3
  swfs-cluster-1 swfs-cluster-2 swfs-cluster-3
  mainframe atelier bluray-extractor
EOF
  exit "$exit_code"
}

USE_ALL=false
HOSTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --all)
      USE_ALL=true
      shift
      ;;
    -h|--help)
      usage 0
      ;;
    -*)
      echo "Error: 不明なオプション: $1" >&2
      usage 1
      ;;
    *)
      HOSTS+=("$1")
      shift
      ;;
  esac
done

if [ "$USE_ALL" = "true" ]; then
  if [ "${#HOSTS[@]}" -gt 0 ]; then
    echo "Error: --all と個別ホスト名は同時に指定できない" >&2
    usage 1
  fi
  HOSTS=("${TARGET_HOSTS[@]}")
fi

if [ ! -f .sops.yaml ] || [ ! -f .ssh/ssh_config ]; then
  echo "Error: リポジトリルート (nuage-cluster) で実行する" >&2
  exit 1
fi
if [ "${#HOSTS[@]}" -eq 0 ]; then
  usage 1
fi
for cmd in sops jq age-keygen ssh awk; do
  if ! command -v "$cmd" > /dev/null; then
    echo "Error: $cmd が無い" >&2
    exit 1
  fi
done

is_target_host() {
  local candidate="$1"
  local t
  for t in "${TARGET_HOSTS[@]}"; do
    if [ "$t" = "$candidate" ]; then
      return 0
    fi
  done
  return 1
}

host_ip() {
  ssh -F .ssh/ssh_config -G "$1" | awk '$1 == "hostname" { print $2 }'
}

# 途中で止まって一部だけ変わらないよう、先に全ホストの妥当性と重複を確かめる。
seen_hosts=()
for h in "${HOSTS[@]}"; do
  if ! is_target_host "$h"; then
    echo "Error: $h は sops-nix 対象ホストではない (egress-gateway / chaos-monitor / lm-server 等は対象外)" >&2
    exit 1
  fi
  for s in "${seen_hosts[@]+"${seen_hosts[@]}"}"; do
    if [ "$s" = "$h" ]; then
      echo "Error: ホスト名 $h が重複している" >&2
      exit 1
    fi
  done
  seen_hosts+=("$h")

  ip=$(host_ip "$h")
  if [ -z "$ip" ] || [ "$ip" = "$h" ]; then
    echo "Error: $h は .ssh/ssh_config に無い" >&2
    exit 1
  fi
done

umask 077
TMP=$(mktemp -d)
BACKUP_KEYS=""
cleanup() {
  if [ -n "$BACKUP_KEYS" ] && [ -f "$BACKUP_KEYS" ]; then
    cp "$BACKUP_KEYS" "$OUT"
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT

: > "$TMP/pubkeys.tsv"
for h in "${HOSTS[@]}"; do
  if ! age-keygen -pq -o "$TMP/$h" 2> "$TMP/age-keygen.err"; then
    cat "$TMP/age-keygen.err" >&2
    echo "Error: $h の PQ Age 秘密鍵生成に失敗した" >&2
    exit 1
  fi
  if ! grep -q '^AGE-SECRET-KEY-PQ-1' "$TMP/$h"; then
    echo "Error: $h の PQ Age 秘密鍵形式が不正である" >&2
    exit 1
  fi

  if ! pub=$(age-keygen -y "$TMP/$h" 2> "$TMP/age-keygen.err"); then
    cat "$TMP/age-keygen.err" >&2
    echo "Error: $h の PQ Age 公開鍵導出に失敗した" >&2
    exit 1
  fi
  if [[ "$pub" != age1pq1* ]]; then
    echo "Error: $h の PQ Age 公開鍵が age1pq1 で始まらない: $pub" >&2
    exit 1
  fi

  # 値は JSON の文字列にしてファイルで渡す (コマンド引数に秘密鍵を載せない)。
  jq -Rs . "$TMP/$h" > "$TMP/$h.json"
  printf '%s\t%s\n' "$h" "$pub" >> "$TMP/pubkeys.tsv"
done

if [ -f "$OUT" ]; then
  cp "$OUT" "$TMP/sops-age-keys.orig.yaml"
  BACKUP_KEYS="$TMP/sops-age-keys.orig.yaml"
  for h in "${HOSTS[@]}"; do
    # 既にあるファイルには sops set で 1 台ずつ更新する (他ホストの暗号文を不要に変えない)。
    sops set --value-file "$OUT" "[\"$h\"]" "$TMP/$h.json"
  done
else
  mkdir -p "$(dirname "$OUT")"
  echo '{}' > "$TMP/plain.json"
  for h in "${HOSTS[@]}"; do
    jq --arg h "$h" --slurpfile v "$TMP/$h.json" '.[$h] = $v[0]' "$TMP/plain.json" > "$TMP/next.json"
    mv "$TMP/next.json" "$TMP/plain.json"
  done
  sops encrypt --filename-override "$OUT" --input-type json --output-type yaml "$TMP/plain.json" > "$TMP/enc.yaml"
  mv "$TMP/enc.yaml" "$OUT"
fi
BACKUP_KEYS=""

echo "PQ Age 秘密鍵を $OUT に書いた (commit して push する)"
echo ""
echo "=== 生成された公開鍵一覧 ==="
while IFS=$'\t' read -r h pub; do
  echo "$h: $pub"
done < "$TMP/pubkeys.tsv"

echo ""
echo "=== .sops.yaml 更新用公開鍵 (ステップ 2-C) ==="
while IFS=$'\t' read -r h pub; do
  anchor="${h//-/_}"
  printf '  - &%-18s %s\n' "$anchor" "$pub"
done < "$TMP/pubkeys.tsv"
