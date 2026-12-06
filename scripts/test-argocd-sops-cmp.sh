#!/usr/bin/env bash
# manifests/bootstrap/argocd/sops-replace.sh の回帰テスト。
# 実 SOPS ファイルには触れず、モック sops とダミーマニフェストのみで検証する。
set -euo pipefail

# NixOS 等のデフォルト yq が Python 版の場合は nix shell nixpkgs#yq-go で再実行する
if ! yq --version 2>&1 | grep -q 'mikefarah/yq'; then
  if [ -z "${_ARGOCD_SOPS_CMP_IN_NIX_SHELL:-}" ] && command -v nix >/dev/null 2>&1; then
    exec env _ARGOCD_SOPS_CMP_IN_NIX_SHELL=1 nix shell nixpkgs#yq-go -c bash "$0" "$@"
  fi
  echo "ERROR: mikefarah/yq v4 is required to run this test (got: $(yq --version 2>&1 | head -n 1 || echo none))" >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$REPO_ROOT/manifests/bootstrap/argocd/sops-replace.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

setup_case() {
  local dir="$TMP/$1"
  mkdir -p "$dir/bin" "$dir/secrets" "$dir/tmp"

  # モック sops: SOPS_CALL_LOG に呼び出しを記録し、指定ファイルを YAML として返す
  cat > "$dir/bin/sops" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [ -n "${SOPS_CALL_LOG:-}" ]; then
  printf '%s\n' "$*" >> "$SOPS_CALL_LOG"
fi
if [ "${SOPS_SEND_TERM:-0}" = "1" ]; then
  kill -TERM "$PPID"
  sleep 1
  exit 0
fi
if [ "${SOPS_MOCK_FAIL:-0}" = "1" ]; then
  echo "mock sops decryption failure" >&2
  exit 1
fi
if [ "$1" = "-d" ] && [ "$2" = "--output-type" ] && [ "$3" = "yaml" ]; then
  cat "$4"
else
  echo "unexpected sops args: $*" >&2
  exit 1
fi
EOF
  chmod +x "$dir/bin/sops"
  echo "$dir"
}

echo "=== Test 1: Stream without <path:...> passes through byte-for-byte with 0 sops calls ==="
d1="$(setup_case t1)"
cat > "$d1/input.yaml" <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
# arbitrary comment with indentation
spec:
  replicas: 2
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: cfg
data:
  note: "plain text: # keep exact bytes"
EOF
(cd "$d1" && PATH="$d1/bin:$PATH" TMPDIR="$d1/tmp" SOPS_CALL_LOG="$d1/calls.log" bash "$SCRIPT" < "$d1/input.yaml" > "$d1/output.yaml")
cmp -s "$d1/input.yaml" "$d1/output.yaml"
[ ! -e "$d1/calls.log" ]
[ -z "$(find "$d1/tmp" -mindepth 1)" ]

echo "=== Test 2: Mixed stream preserves non-placeholder docs byte-for-byte (including comment <path:...>) and replaces quoted/unquoted/subdir paths ==="
d2="$(setup_case t2)"
cat > "$d2/secrets.yaml" <<'EOF'
API_KEY: "secret-api-token"
EOF
cat > "$d2/secrets/prod-secrets.yaml" <<'EOF'
SUB_KEY: "prod-sub-value"
EOF
cat > "$d2/doc1_deploy.yaml" <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: app
spec:
  # keep trailing spaces or exact formatting
  replicas: 3
EOF
cat > "$d2/doc2_cm_comment.yaml" <<'EOF'
---
# comment mentioning <path:nonexistent.yaml#SHOULD_NOT_DECRYPT>
apiVersion: v1
kind: ConfigMap
metadata:
  name: docs-note
data:
  info: "no placeholder here"
EOF
cat > "$d2/doc3_secret.yaml" <<'EOF'
---
apiVersion: v1
kind: Secret
metadata:
  name: app-secret
type: Opaque
stringData:
  api-key: "<path:secrets.yaml#API_KEY>"
  sub-key: <path:secrets/prod-secrets.yaml#SUB_KEY>
EOF
cat "$d2/doc1_deploy.yaml" "$d2/doc2_cm_comment.yaml" "$d2/doc3_secret.yaml" > "$d2/input.yaml"
(cd "$d2" && PATH="$d2/bin:$PATH" TMPDIR="$d2/tmp" bash "$SCRIPT" < "$d2/input.yaml" > "$d2/output.yaml")

# Deployment と ConfigMap 部分は元のドキュメントと完全一致すること
head -n "$(wc -l < "$d2/doc1_deploy.yaml")" "$d2/output.yaml" > "$d2/out_doc1.yaml"
cmp -s "$d2/doc1_deploy.yaml" "$d2/out_doc1.yaml"
doc2_start=$(( $(wc -l < "$d2/doc1_deploy.yaml") + 1 ))
doc2_len="$(wc -l < "$d2/doc2_cm_comment.yaml")"
sed -n "${doc2_start},$((doc2_start + doc2_len - 1))p" "$d2/output.yaml" > "$d2/out_doc2.yaml"
cmp -s "$d2/doc2_cm_comment.yaml" "$d2/out_doc2.yaml"

[ "$(yq 'select(.kind == "Secret") | .stringData["api-key"]' "$d2/output.yaml")" = "secret-api-token" ]
[ "$(yq 'select(.kind == "Secret") | .stringData["sub-key"]' "$d2/output.yaml")" = "prod-sub-value" ]
[ -z "$(find "$d2/tmp" -mindepth 1)" ]

echo "=== Test 3: Same SOPS file referenced across multiple keys and docs is decrypted only once ==="
d3="$(setup_case t3)"
cat > "$d3/secrets.yaml" <<'EOF'
K1: "v1"
K2: "v2"
K3: "v3"
EOF
cat > "$d3/input.yaml" <<'EOF'
apiVersion: v1
kind: Secret
metadata:
  name: sec-1
stringData:
  k1: <path:secrets.yaml#K1>
  k2: "<path:secrets.yaml#K2>"
---
apiVersion: v1
kind: Secret
metadata:
  name: sec-2
stringData:
  k3: <path:secrets.yaml#K3>
  k1_again: <path:secrets.yaml#K1>
EOF
(cd "$d3" && PATH="$d3/bin:$PATH" TMPDIR="$d3/tmp" SOPS_CALL_LOG="$d3/calls.log" bash "$SCRIPT" < "$d3/input.yaml" > "$d3/output.yaml")
[ "$(wc -l < "$d3/calls.log")" -eq 1 ]
[ "$(yq 'select(.metadata.name == "sec-1") | .stringData.k1' "$d3/output.yaml")" = "v1" ]
[ "$(yq 'select(.metadata.name == "sec-1") | .stringData.k2' "$d3/output.yaml")" = "v2" ]
[ "$(yq 'select(.metadata.name == "sec-2") | .stringData.k3' "$d3/output.yaml")" = "v3" ]
[ "$(yq 'select(.metadata.name == "sec-2") | .stringData.k1_again' "$d3/output.yaml")" = "v1" ]
[ -z "$(find "$d3/tmp" -mindepth 1)" ]

echo "=== Test 4: Multiline PEM certificate and private key preserve newlines and indentation ==="
d4="$(setup_case t4)"
cat > "$d4/secrets.yaml" <<'EOF'
UPSTREAM_CA_CRT: |
  -----BEGIN CERTIFICATE-----
  MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A
  LINE2_CERT_CONTENT
  -----END CERTIFICATE-----
UPSTREAM_CA_KEY: |-
  -----BEGIN EC PRIVATE KEY-----
  MHQCAQEEIB1234567890
  -----END EC PRIVATE KEY-----
EOF
cat > "$d4/input.yaml" <<'EOF'
apiVersion: v1
kind: Secret
metadata:
  name: spire-upstream-ca
  namespace: spire
type: Opaque
stringData:
  tls.crt: "<path:secrets.yaml#UPSTREAM_CA_CRT>"
  tls.key: "<path:secrets.yaml#UPSTREAM_CA_KEY>"
EOF
(cd "$d4" && PATH="$d4/bin:$PATH" TMPDIR="$d4/tmp" bash "$SCRIPT" < "$d4/input.yaml" > "$d4/output.yaml")
[ "$(yq '.stringData["tls.crt"]' "$d4/output.yaml")" = "$(yq '.UPSTREAM_CA_CRT' "$d4/secrets.yaml")" ]
[ "$(yq '.stringData["tls.key"]' "$d4/output.yaml")" = "$(yq '.UPSTREAM_CA_KEY' "$d4/secrets.yaml")" ]
[ -z "$(find "$d4/tmp" -mindepth 1)" ]

echo "=== Test 5: Unquoted numbers, booleans, special chars (:, #, $), empty string, and inline substrings ==="
d5="$(setup_case t5)"
cat > "$d5/secrets.yaml" <<'EOF'
PORT: 123456
ZERO_PAD: "007"
ENABLED: true
SPECIAL: 'a: b # c $1 $& \ "dq" ''sq'''
EMPTY_VAL: ""
DB_USER: appuser
DB_PASS: "p@ss#1$2"
EOF
cat > "$d5/input.yaml" <<'EOF'
apiVersion: v1
kind: Secret
metadata:
  name: typed-secret
stringData:
  port: <path:secrets.yaml#PORT>
  zero_pad: <path:secrets.yaml#ZERO_PAD>
  enabled: <path:secrets.yaml#ENABLED>
  special: <path:secrets.yaml#SPECIAL>
  empty_val: <path:secrets.yaml#EMPTY_VAL>
  dsn: "postgres://<path:secrets.yaml#DB_USER>:<path:secrets.yaml#DB_PASS>@pg:5432/db"
EOF
(cd "$d5" && PATH="$d5/bin:$PATH" TMPDIR="$d5/tmp" bash "$SCRIPT" < "$d5/input.yaml" > "$d5/output.yaml")
[ "$(yq '.stringData.port | tag' "$d5/output.yaml")" = "!!str" ]
[ "$(yq '.stringData.port' "$d5/output.yaml")" = "123456" ]
[ "$(yq '.stringData.zero_pad | tag' "$d5/output.yaml")" = "!!str" ]
[ "$(yq '.stringData.zero_pad' "$d5/output.yaml")" = "007" ]
[ "$(yq '.stringData.enabled | tag' "$d5/output.yaml")" = "!!str" ]
[ "$(yq '.stringData.enabled' "$d5/output.yaml")" = "true" ]
[ "$(yq '.stringData.special' "$d5/output.yaml")" = "$(yq '.SPECIAL' "$d5/secrets.yaml")" ]
[ "$(yq '.stringData.empty_val | tag' "$d5/output.yaml")" = "!!str" ]
[ "$(yq '.stringData.empty_val' "$d5/output.yaml")" = "" ]
[ "$(yq '.stringData.dsn' "$d5/output.yaml")" = 'postgres://appuser:p@ss#1$2@pg:5432/db' ]
[ -z "$(find "$d5/tmp" -mindepth 1)" ]

echo "=== Test 6: Fail-closed error cases ==="
d6="$(setup_case t6)"
cat > "$d6/secrets.yaml" <<'EOF'
VALID_KEY: "ok"
NULL_KEY: null
EMPTY_NULL_KEY:
MAP_KEY:
  nested: "bad"
EOF

# 6a: 空入力
if (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" bash "$SCRIPT" </dev/null >/dev/null 2>&1); then
  echo "FAIL: empty input should fail" >&2
  exit 1
fi
if printf '   \n\n' | (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" bash "$SCRIPT" >/dev/null 2>&1); then
  echo "FAIL: whitespace-only input should fail" >&2
  exit 1
fi

# 6b: 未存在 SOPS ファイル
if printf 'kind: Secret\nstringData:\n  k: <path:missing.yaml#KEY>\n' | (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" bash "$SCRIPT" >/dev/null 2>&1); then
  echo "FAIL: missing SOPS file should fail" >&2
  exit 1
fi

# 6c: sops -d の失敗
if printf 'kind: Secret\nstringData:\n  k: <path:secrets.yaml#VALID_KEY>\n' | (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" SOPS_MOCK_FAIL=1 bash "$SCRIPT" >/dev/null 2>&1); then
  echo "FAIL: sops decryption failure should fail" >&2
  exit 1
fi

# 6d: 未定義キー
if printf 'kind: Secret\nstringData:\n  k: <path:secrets.yaml#MISSING_KEY>\n' | (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" bash "$SCRIPT" >/dev/null 2>&1); then
  echo "FAIL: missing key should fail" >&2
  exit 1
fi

# 6e: null 値（明示 null および値なし null）および非スカラー値
for bad_key in NULL_KEY EMPTY_NULL_KEY MAP_KEY; do
  if printf 'kind: Secret\nstringData:\n  k: <path:secrets.yaml#%s>\n' "$bad_key" | (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" bash "$SCRIPT" >/dev/null 2>&1); then
    echo "FAIL: invalid key ($bad_key) should fail" >&2
    exit 1
  fi
done

# 6f: 未解決 <path:... 残存（# 欠落、> 欠落）
for broken in '<path:secrets.yaml>' '<path:secrets.yaml#VALID_KEY'; do
  if printf 'kind: Secret\nstringData:\n  k: "%s"\n' "$broken" | (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" bash "$SCRIPT" >/dev/null 2>&1); then
    echo "FAIL: broken placeholder ($broken) should fail" >&2
    exit 1
  fi
done

# 失敗ケース終了後も TMPDIR に一時ファイルが残らないこと
[ -z "$(find "$d6/tmp" -mindepth 1)" ]

# 6g: SIGTERM 中断時に残余ドキュメントへ進まず非 0 で終了し、TMPDIR も削除されること
cat > "$d6/term_input.yaml" <<'EOF'
kind: Secret
stringData:
  k: <path:secrets.yaml#VALID_KEY>
---
kind: ConfigMap
data:
  trailing: "should-not-be-emitted-after-term"
EOF
if (cd "$d6" && PATH="$d6/bin:$PATH" TMPDIR="$d6/tmp" SOPS_SEND_TERM=1 bash "$SCRIPT" < "$d6/term_input.yaml" > "$d6/term_out.yaml" 2>/dev/null); then
  echo "FAIL: SIGTERM interruption should fail with non-zero exit" >&2
  exit 1
fi
! grep -q "should-not-be-emitted-after-term" "$d6/term_out.yaml"
[ -z "$(find "$d6/tmp" -mindepth 1)" ]

if command -v kustomize >/dev/null 2>&1; then
  echo "=== Test 7: Integration with kustomize build ==="
  d7="$(setup_case t7)"
  cat > "$d7/secrets.yaml" <<'EOF'
TOKEN: "kustomize-token"
EOF
  cat > "$d7/secret.yaml" <<'EOF'
apiVersion: v1
kind: Secret
metadata:
  name: kustomize-sec
stringData:
  token: "<path:secrets.yaml#TOKEN>"
EOF
  cat > "$d7/kustomization.yaml" <<'EOF'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - secret.yaml
EOF
  (cd "$d7" && kustomize build . | PATH="$d7/bin:$PATH" TMPDIR="$d7/tmp" bash "$SCRIPT" > "$d7/output.yaml")
  [ "$(yq '.stringData.token' "$d7/output.yaml")" = "kustomize-token" ]
fi

echo "All argocd-sops-cmp tests passed!"
