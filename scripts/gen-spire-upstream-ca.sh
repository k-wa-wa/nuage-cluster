#!/usr/bin/env bash
set -euo pipefail

# SPIRE Server の UpstreamAuthority "disk" で使う長寿命の自己署名ルート CA (ECDSA P-256, 10年) を作る。
# 秘密鍵と証明書を SOPS (manifests/apps/spire/overlays/prod/secrets.yaml) に入れ、
# 公開証明書を git 管理下 (manifests/apps/spire/base/upstream-ca.crt と nix/modules/spire-upstream-ca.crt) に置く。
# 平文の秘密鍵は一時ディレクトリにだけ置き、終わったら消す。
#
# 使い方:
#   cd nuage-cluster && bash scripts/gen-spire-upstream-ca.sh
#   cd nuage-cluster && bash scripts/gen-spire-upstream-ca.sh --force   # 既存 CA を作り直す場合

OUT=manifests/apps/spire/overlays/prod/secrets.yaml
K8S_CRT=manifests/apps/spire/base/upstream-ca.crt
NIX_CRT=nix/modules/spire-upstream-ca.crt
CERT_DAYS=3650

usage() {
  local exit_code="${1:-1}"
  echo "使い方: bash scripts/gen-spire-upstream-ca.sh [--force]" >&2
  exit "$exit_code"
}

FORCE=false
while [ $# -gt 0 ]; do
  case "$1" in
    --force)
      FORCE=true
      shift
      ;;
    -h|--help)
      usage 0
      ;;
    *)
      echo "Error: 不明なオプション: $1" >&2
      usage 1
      ;;
  esac
done

if [ ! -f .sops.yaml ] || [ ! -d manifests/apps/spire/overlays/prod ] || [ ! -d nix/modules ]; then
  echo "Error: リポジトリルート (nuage-cluster) で実行する" >&2
  exit 1
fi

for cmd in sops jq openssl; do
  if ! command -v "$cmd" > /dev/null; then
    echo "Error: $cmd が無い (openssl が無ければ nix shell nixpkgs#openssl 等で実行する)" >&2
    exit 1
  fi
done

if [ "$FORCE" != "true" ] && { [ -e "$OUT" ] || [ -e "$K8S_CRT" ] || [ -e "$NIX_CRT" ]; }; then
  echo "Error: 既存の CA ファイルが存在する。作り直す場合は --force を指定する" >&2
  exit 1
fi

umask 077
TMP=$(mktemp -d)
BACKUP_OUT=""
cleanup() {
  if [ -n "$BACKUP_OUT" ] && [ -f "$BACKUP_OUT" ]; then
    cp "$BACKUP_OUT" "$OUT"
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT

cat > "$TMP/ca.cnf" <<'EOF'
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no

[dn]
C = JP
O = Nuage
CN = Nuage SPIRE Root CA

[v3_ca]
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always,issuer
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
EOF

openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out "$TMP/tls.key"
openssl req -new -x509 -days "$CERT_DAYS" -key "$TMP/tls.key" -out "$TMP/tls.crt" -config "$TMP/ca.cnf"
openssl verify -CAfile "$TMP/tls.crt" "$TMP/tls.crt" > /dev/null

# 値は JSON の文字列にしてファイルで渡す (コマンドの引数に秘密を載せない)。
jq -Rs . "$TMP/tls.crt" > "$TMP/crt.json"
jq -Rs . "$TMP/tls.key" > "$TMP/key.json"

if [ -f "$OUT" ]; then
  cp "$OUT" "$TMP/secrets.orig.yaml"
  BACKUP_OUT="$TMP/secrets.orig.yaml"
  sops set --value-file "$OUT" '["UPSTREAM_CA_CRT"]' "$TMP/crt.json"
  sops set --value-file "$OUT" '["UPSTREAM_CA_KEY"]' "$TMP/key.json"
else
  jq -n \
    --slurpfile crt "$TMP/crt.json" \
    --slurpfile key "$TMP/key.json" \
    '{UPSTREAM_CA_CRT: $crt[0], UPSTREAM_CA_KEY: $key[0]}' > "$TMP/plain.json"
  sops encrypt --filename-override "$OUT" --input-type json --output-type yaml "$TMP/plain.json" > "$TMP/enc.yaml"
  mv "$TMP/enc.yaml" "$OUT"
fi
BACKUP_OUT=""

mkdir -p "$(dirname "$K8S_CRT")" "$(dirname "$NIX_CRT")"
install -m 0644 "$TMP/tls.crt" "$K8S_CRT"
install -m 0644 "$TMP/tls.crt" "$NIX_CRT"

echo "秘密鍵と証明書を $OUT に、公開証明書を $K8S_CRT と $NIX_CRT に書いた (commit して push する)"
openssl x509 -in "$K8S_CRT" -noout -subject -dates -fingerprint -sha256
