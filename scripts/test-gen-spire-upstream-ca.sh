#!/usr/bin/env bash
# scripts/gen-spire-upstream-ca.sh の生成・検証・既存保護ロジックの回帰テスト。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$REPO_ROOT/scripts/gen-spire-upstream-ca.sh"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

setup_mock_repo() {
  local dir="$TMP/$1"
  mkdir -p "$dir/manifests/apps/spire/overlays/prod" "$dir/manifests/apps/spire/base" "$dir/nix/modules" "$dir/scripts" "$dir/bin"
  cp "$SCRIPT" "$dir/scripts/gen-spire-upstream-ca.sh"
  chmod +x "$dir/scripts/gen-spire-upstream-ca.sh"
  cp "$REPO_ROOT/.sops.yaml" "$dir/.sops.yaml"

  # モック sops (encrypt と set の書き込みを再現)
  cat > "$dir/bin/sops" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [ "$1" = "set" ]; then
  file="$3"
  key="$4"
  val_file="$5"
  printf 'SET:%s:%s\n' "$key" "$(wc -c < "$val_file")" >> "$file"
elif [ "$1" = "encrypt" ]; then
  jq '{UPSTREAM_CA_CRT_LEN: (.UPSTREAM_CA_CRT | length), UPSTREAM_CA_KEY_LEN: (.UPSTREAM_CA_KEY | length)}' "${@: -1}"
else
  exit 1
fi
EOF
  chmod +x "$dir/bin/sops"
  echo "$dir"
}

echo "=== Test 1: --help exits with 0 ==="
d1=$(setup_mock_repo t1)
(cd "$d1" && bash scripts/gen-spire-upstream-ca.sh --help >/dev/null 2>&1)

echo "=== Test 2: Generates secrets.yaml and both public cert paths ==="
(cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-spire-upstream-ca.sh >/dev/null)
[ -s "$d1/manifests/apps/spire/overlays/prod/secrets.yaml" ]
[ -s "$d1/manifests/apps/spire/base/upstream-ca.crt" ]
[ -s "$d1/nix/modules/spire-upstream-ca.crt" ]
cmp -s "$d1/manifests/apps/spire/base/upstream-ca.crt" "$d1/nix/modules/spire-upstream-ca.crt"

# OpenSSL 拡張と有効期間・自己署名検証を確認する
openssl verify -CAfile "$d1/manifests/apps/spire/base/upstream-ca.crt" "$d1/manifests/apps/spire/base/upstream-ca.crt" >/dev/null
cert_text=$(openssl x509 -in "$d1/manifests/apps/spire/base/upstream-ca.crt" -noout -text)
grep -q "CA:TRUE" <<<"$cert_text"
grep -q "Certificate Sign" <<<"$cert_text"
grep -q "CRL Sign" <<<"$cert_text"
grep -q "Nuage SPIRE Root CA" <<<"$cert_text"

echo "=== Test 3: Refuses to overwrite existing CA without --force ==="
orig_crt=$(cat "$d1/manifests/apps/spire/base/upstream-ca.crt")
if (cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-spire-upstream-ca.sh >/dev/null 2>&1); then
  echo "FAIL: should refuse overwrite without --force" >&2
  exit 1
fi
[ "$(cat "$d1/manifests/apps/spire/base/upstream-ca.crt")" = "$orig_crt" ]

echo "=== Test 4: --force rotates existing CA and updates both certs ==="
(cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-spire-upstream-ca.sh --force >/dev/null)
[ "$(cat "$d1/manifests/apps/spire/base/upstream-ca.crt")" != "$orig_crt" ]
cmp -s "$d1/manifests/apps/spire/base/upstream-ca.crt" "$d1/nix/modules/spire-upstream-ca.crt"
grep -q 'SET:\["UPSTREAM_CA_KEY"\]' "$d1/manifests/apps/spire/overlays/prod/secrets.yaml"

echo "All gen-spire-upstream-ca.sh tests passed!"
