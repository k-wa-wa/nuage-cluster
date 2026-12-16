#!/usr/bin/env bash
# scripts/check-docs.sh の正常系・異常系の回帰テスト。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$REPO_ROOT/scripts/check-docs.sh"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

setup_valid_repo() {
  local dir="$TMP/$1"
  mkdir -p "$dir/docs/decisions/2026-01-01-sample" "$dir/docs/operations"
  cat > "$dir/docs/decisions/README.md" <<'EOF'
# 検討の記録
EOF
  cat > "$dir/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: unverified
---

# Sample
EOF
  cat > "$dir/docs/operations/README.md" <<'EOF'
# 運用記録
EOF
  cat > "$dir/docs/operations/2026-01-01-sample-op.md" <<'EOF'
# Sample Operation
EOF
  echo "$dir"
}

assert_fail_with() {
  local dir="$1"
  local expected="$2"
  local stderr_file="$TMP/stderr.txt"
  if bash "$SCRIPT" --root "$dir" >/dev/null 2>"$stderr_file"; then
    echo "FAIL: expected failure containing '$expected', but succeeded in $dir" >&2
    exit 1
  fi
  if ! grep -Fq "$expected" "$stderr_file"; then
    echo "FAIL: expected '$expected' in stderr, got:" >&2
    cat "$stderr_file" >&2
    exit 1
  fi
}

echo "=== Test 1: Valid repository passes ==="
d1=$(setup_valid_repo valid)
bash "$SCRIPT" --root "$d1" >/dev/null

echo "=== Test 2: Superseded with superseded-by passes ==="
d2=$(setup_valid_repo superseded_ok)
cat > "$d2/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: superseded
superseded-by: docs/decisions/2026-02-01-newer/README.md
---

# Sample
EOF
bash "$SCRIPT" --root "$d2" >/dev/null

echo "=== Test 3: Fails on extra file directly under docs/decisions/ ==="
d3=$(setup_valid_repo extra_file)
echo "memo" > "$d3/docs/decisions/stray.md"
assert_fail_with "$d3" "README.md 以外のファイルは置けない"

echo "=== Test 4: Fails on decision dir without YYYY-MM-DD- prefix ==="
d4=$(setup_valid_repo bad_dir_name)
mkdir -p "$d4/docs/decisions/no-date"
cat > "$d4/docs/decisions/no-date/README.md" <<'EOF'
---
status: proposed
---
EOF
assert_fail_with "$d4" "フォルダ名が YYYY-MM-DD-<slug>"

echo "=== Test 5: Fails on decision dir with invalid calendar date ==="
d5=$(setup_valid_repo bad_date)
mkdir -p "$d5/docs/decisions/2026-02-30-impossible"
cat > "$d5/docs/decisions/2026-02-30-impossible/README.md" <<'EOF'
---
status: proposed
---
EOF
assert_fail_with "$d5" "フォルダ名が YYYY-MM-DD-<slug>"

echo "=== Test 6: Fails on decision dir missing README.md ==="
d6=$(setup_valid_repo missing_readme)
mkdir -p "$d6/docs/decisions/2026-01-02-empty"
assert_fail_with "$d6" "README.md が無いため"

echo "=== Test 7: Fails on README.md missing frontmatter ==="
d7=$(setup_valid_repo missing_fm)
echo "# No frontmatter" > "$d7/docs/decisions/2026-01-01-sample/README.md"
assert_fail_with "$d7" "先頭に YAML フロントマター"

echo "=== Test 8: Fails on invalid status ==="
d8=$(setup_valid_repo bad_status)
cat > "$d8/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: draft
---
EOF
assert_fail_with "$d8" "決められた値ではない"

echo "=== Test 9: Fails on superseded without superseded-by ==="
d9=$(setup_valid_repo missing_superseded_by)
cat > "$d9/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: superseded
---
EOF
assert_fail_with "$d9" "superseded-by が無いため"

echo "=== Test 10: Fails on non-superseded with superseded-by ==="
d10=$(setup_valid_repo stray_superseded_by)
cat > "$d10/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: accepted
superseded-by: docs/decisions/2026-02-01-newer/README.md
---
EOF
assert_fail_with "$d10" "status が superseded ではないのに superseded-by"

echo "=== Test 11: Fails on docs/operations/*.md without date prefix ==="
d11=$(setup_valid_repo bad_op_name)
echo "# No date" > "$d11/docs/operations/manual-note.md"
assert_fail_with "$d11" "ファイル名が YYYY-MM-DD-*.md ではない"

echo "=== Test 12: Status with inline comment passes ==="
d12=$(setup_valid_repo inline_comment)
cat > "$d12/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: unverified   # proposed | accepted | rejected | superseded | unverified
---

# Sample
EOF
bash "$SCRIPT" --root "$d12" >/dev/null

echo "=== Test 13: Quoted status and superseded-by values pass ==="
d13=$(setup_valid_repo quoted_values)
cat > "$d13/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: "superseded" # 後継へ移行済み
superseded-by: 'docs/decisions/2026-02-01-newer/README.md'
---

# Sample
EOF
bash "$SCRIPT" --root "$d13" >/dev/null

echo "=== Test 14: Fails when status key is missing ==="
d14=$(setup_valid_repo missing_status_key)
cat > "$d14/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
title: Sample
---
EOF
assert_fail_with "$d14" "フロントマターに status が無いため"

echo "=== Test 15: Fails when frontmatter closing delimiter is missing ==="
d15=$(setup_valid_repo unclosed_fm)
cat > "$d15/docs/decisions/2026-01-01-sample/README.md" <<'EOF'
---
status: unverified
# Sample
EOF
assert_fail_with "$d15" "YAML フロントマターの終端（---）が見つからない"

echo "=== Test 16: Fails when docs/decisions/ directory is missing ==="
d16=$(setup_valid_repo missing_decisions_dir)
rm -rf "$d16/docs/decisions"
assert_fail_with "$d16" "docs/decisions/: ディレクトリが存在しない"

echo "=== Test 17: Fails when docs/operations/ directory is missing ==="
d17=$(setup_valid_repo missing_operations_dir)
rm -rf "$d17/docs/operations"
assert_fail_with "$d17" "docs/operations/: ディレクトリが存在しない"

echo "=== Test 18: Actual repository passes ==="
bash "$SCRIPT" --root "$REPO_ROOT"

echo "All check-docs.sh tests passed!"
