#!/usr/bin/env bash
# scripts/gen-host-age-keys.sh の引数検証・鍵生成・SOPS 書き込み・ロールバックの回帰テスト。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$REPO_ROOT/scripts/gen-host-age-keys.sh"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

setup_mock_repo() {
  local dir="$TMP/$1"
  mkdir -p "$dir/.ssh" "$dir/terraform/pve/hosts-secrets" "$dir/scripts" "$dir/bin"
  cp "$SCRIPT" "$dir/scripts/gen-host-age-keys.sh"
  chmod +x "$dir/scripts/gen-host-age-keys.sh"
  cp "$REPO_ROOT/.sops.yaml" "$dir/.sops.yaml"
  cp "$REPO_ROOT/.ssh/ssh_config" "$dir/.ssh/ssh_config"

  # モック age-keygen (-pq -o <file> と -y <file> を再現)
  cat > "$dir/bin/age-keygen" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [ "${MOCK_AGE_KEYGEN_FAIL:-0}" = "1" ]; then
  echo "age-keygen: mock keygen error" >&2
  exit 2
fi
if [ "${1:-}" = "-pq" ] && [ "${2:-}" = "-o" ]; then
  out="$3"
  seq_file="$(dirname "$0")/.age-seq"
  seq=0
  if [ -f "$seq_file" ]; then
    seq=$(cat "$seq_file")
  fi
  seq=$((seq + 1))
  echo "$seq" > "$seq_file"
  if [ "${MOCK_AGE_KEYGEN_BAD_PUB:-0}" = "1" ]; then
    pub="age1nonpqmockpubkey000${seq}"
  else
    pub="age1pq1mockpubkey000${seq}"
  fi
  sec="AGE-SECRET-KEY-PQ-1MOCKSECRETKEY000${seq}"
  cat > "$out" <<KEY
# created: 2026-12-06T00:00:00Z
# public key: ${pub}
${sec}
KEY
  echo "Public key: ${pub}" >&2
elif [ "${1:-}" = "-y" ]; then
  awk '/^# public key: / { print $4; exit }' "$2"
else
  exit 1
fi
EOF
  chmod +x "$dir/bin/age-keygen"

  # モック sops (encrypt と set を再現し、引数へ秘密鍵が渡されていないことも検査する)
  cat > "$dir/bin/sops" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
for arg in "$@"; do
  if [[ "$arg" == *AGE-SECRET-KEY-PQ-* ]]; then
    echo "FAIL: secret key leaked in sops CLI args" >&2
    exit 99
  fi
done
if [ -n "${MOCK_SOPS_FAIL_ON_HOST:-}" ] && [[ "$*" == *"[\"${MOCK_SOPS_FAIL_ON_HOST}\"]"* ]]; then
  echo "MOCK SOPS FAILURE" >&2
  exit 1
fi
if [ "$1" = "set" ]; then
  # sops set --value-file <file> <key_path> <val_file>
  file="$3"
  key_path="$4"
  val_file="$5"
  val=$(jq -r . "$val_file")
  host=$(sed -E 's/^\["([^"]+)"\]$/\1/' <<< "$key_path")
  jq --arg h "$host" --arg v "$val" '.[$h] = $v' "$file" > "${file}.tmp"
  mv "${file}.tmp" "$file"
elif [ "$1" = "encrypt" ]; then
  if [ "${MOCK_SOPS_FAIL_ENCRYPT:-0}" = "1" ]; then
    echo "MOCK SOPS ENCRYPT FAILURE" >&2
    exit 1
  fi
  cat "${@: -1}"
else
  exit 1
fi
EOF
  chmod +x "$dir/bin/sops"
  echo "$dir"
}

echo "=== Test 1: --help exits with 0 ==="
d1=$(setup_mock_repo t1)
(cd "$d1" && bash scripts/gen-host-age-keys.sh --help >/dev/null 2>&1)

echo "=== Test 2: Invalid args and unsupported hosts fail without creating output ==="
if (cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-host-age-keys.sh >/dev/null 2>&1); then
  echo "FAIL: empty args should fail" >&2
  exit 1
fi
if (cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-host-age-keys.sh --unknown >/dev/null 2>&1); then
  echo "FAIL: unknown option should fail" >&2
  exit 1
fi
for bad_host in egress-gateway chaos-monitor lm-server nuc-1 unknown-host; do
  if (cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-host-age-keys.sh "$bad_host" >/dev/null 2>&1); then
    echo "FAIL: unsupported host ($bad_host) should fail" >&2
    exit 1
  fi
done
if (cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-host-age-keys.sh lb-1 lb-1 >/dev/null 2>&1); then
  echo "FAIL: duplicate host should fail" >&2
  exit 1
fi
if (cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-host-age-keys.sh --all lb-1 >/dev/null 2>&1); then
  echo "FAIL: --all with explicit host should fail" >&2
  exit 1
fi
[ ! -e "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml" ]

echo "=== Test 3: Initial creation encrypts PQ keys and prints only public keys ==="
out_t3=$(cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-host-age-keys.sh lb-1 atelier 2>&1)
[ -s "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml" ]
grep -q "lb-1: age1pq1mockpubkey0001" <<<"$out_t3"
grep -q "atelier: age1pq1mockpubkey0002" <<<"$out_t3"
grep -q "&lb_1" <<<"$out_t3"
grep -q "&atelier" <<<"$out_t3"
if grep -q "AGE-SECRET-KEY-PQ-" <<<"$out_t3"; then
  echo "FAIL: secret key must not be printed to stdout/stderr" >&2
  exit 1
fi
jq -e '.["lb-1"] | contains("AGE-SECRET-KEY-PQ-1MOCKSECRETKEY0001")' "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml" >/dev/null
jq -e '.["atelier"] | contains("AGE-SECRET-KEY-PQ-1MOCKSECRETKEY0002")' "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml" >/dev/null

echo "=== Test 4: Updating existing file preserves untouched hosts ==="
orig_lb1=$(jq -r '.["lb-1"]' "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml")
orig_atelier=$(jq -r '.["atelier"]' "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml")
(cd "$d1" && PATH="$d1/bin:$PATH" bash scripts/gen-host-age-keys.sh atelier mainframe >/dev/null)
[ "$(jq -r '.["lb-1"]' "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml")" = "$orig_lb1" ]
[ "$(jq -r '.["atelier"]' "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml")" != "$orig_atelier" ]
jq -e '.["mainframe"] | contains("AGE-SECRET-KEY-PQ-1MOCKSECRETKEY")' "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml" >/dev/null

echo "=== Test 5: Failure mid-update rolls back sops-age-keys.yaml ==="
before_fail=$(cat "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml")
if (cd "$d1" && PATH="$d1/bin:$PATH" MOCK_SOPS_FAIL_ON_HOST=mainframe bash scripts/gen-host-age-keys.sh lb-1 mainframe >/dev/null 2>&1); then
  echo "FAIL: mocked sops failure should abort" >&2
  exit 1
fi
[ "$(cat "$d1/terraform/pve/hosts-secrets/sops-age-keys.yaml")" = "$before_fail" ]

echo "=== Test 6: --all generates keys for all 12 supported hosts ==="
d2=$(setup_mock_repo t2)
(cd "$d2" && PATH="$d2/bin:$PATH" bash scripts/gen-host-age-keys.sh --all >/dev/null)
host_count=$(jq 'keys | length' "$d2/terraform/pve/hosts-secrets/sops-age-keys.yaml")
[ "$host_count" -eq 12 ]
for h in lb-1 lb-2 lb-3 pg-cluster-1 pg-cluster-2 pg-cluster-3 swfs-cluster-1 swfs-cluster-2 swfs-cluster-3 mainframe atelier bluray-extractor; do
  jq -e --arg h "$h" '.[$h] | contains("AGE-SECRET-KEY-PQ-1")' "$d2/terraform/pve/hosts-secrets/sops-age-keys.yaml" >/dev/null
done

echo "=== Test 7: Fails with error message when age-keygen fails ==="
d3=$(setup_mock_repo t3)
if err_t7=$(cd "$d3" && PATH="$d3/bin:$PATH" MOCK_AGE_KEYGEN_FAIL=1 bash scripts/gen-host-age-keys.sh lb-1 2>&1); then
  echo "FAIL: age-keygen failure should abort" >&2
  exit 1
fi
grep -q "age-keygen: mock keygen error" <<<"$err_t7"
grep -q "PQ Age 秘密鍵生成に失敗" <<<"$err_t7"
[ ! -e "$d3/terraform/pve/hosts-secrets/sops-age-keys.yaml" ]

echo "=== Test 8: Fails when derived public key does not start with age1pq1 ==="
if err_t8=$(cd "$d3" && PATH="$d3/bin:$PATH" MOCK_AGE_KEYGEN_BAD_PUB=1 bash scripts/gen-host-age-keys.sh lb-1 2>&1); then
  echo "FAIL: non-PQ public key should fail" >&2
  exit 1
fi
grep -q "age1pq1 で始まらない" <<<"$err_t8"
[ ! -e "$d3/terraform/pve/hosts-secrets/sops-age-keys.yaml" ]

echo "=== Test 9: Initial sops encrypt failure leaves no sops-age-keys.yaml ==="
if (cd "$d3" && PATH="$d3/bin:$PATH" MOCK_SOPS_FAIL_ENCRYPT=1 bash scripts/gen-host-age-keys.sh lb-1 >/dev/null 2>&1); then
  echo "FAIL: sops encrypt failure should abort" >&2
  exit 1
fi
[ ! -e "$d3/terraform/pve/hosts-secrets/sops-age-keys.yaml" ]

echo "All gen-host-age-keys.sh tests passed!"
