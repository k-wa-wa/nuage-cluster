#!/usr/bin/env bash
# Argo CD CMP 用 SOPS プレースホルダー (<path:...#...>) 置換スクリプト。
# 標準入力からレンダリング済み YAML ストリームを受け取り、プレースホルダーを含む
# ドキュメントのみを sops + yq (v4) で復号・置換し、それ以外は 1 バイトも改変せず出力する。
set -euo pipefail
umask 077

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

INPUT_FILE="$TMP_DIR/input.yaml"
cat > "$INPUT_FILE"

# kustomize build 結果が空（または空白文字のみ）の場合は fail-closed でエラー終了する
if ! grep -q '[^[:space:]]' "$INPUT_FILE"; then
  echo "ERROR: input manifest stream is empty" >&2
  exit 1
fi

# 全体に <path: が無ければそのまま出力する（1 バイトも変更しない）
if ! grep -q '<path:' "$INPUT_FILE"; then
  cat "$INPUT_FILE"
  exit 0
fi

# 置換実行時は mikefarah/yq v4 が必須（Python 版 yq 誤使用の早期検知）
if ! yq --version 2>&1 | grep -q 'mikefarah/yq'; then
  echo "ERROR: mikefarah/yq v4 is required (got: $(yq --version 2>&1 | head -n 1))" >&2
  exit 1
fi

DOCS_DIR="$TMP_DIR/docs"
CACHE_DIR="$TMP_DIR/cache"
mkdir -p "$DOCS_DIR" "$CACHE_DIR"

# 行頭 --- で YAML ドキュメント単位に分割する（--- 行を後続ドキュメントの先頭に保持）
awk -v outdir="$DOCS_DIR" '
  BEGIN {
    idx = 1
    file = sprintf("%s/doc_%05d.yaml", outdir, idx)
  }
  /^---[[:space:]]*$/ && NR > 1 {
    close(file)
    idx++
    file = sprintf("%s/doc_%05d.yaml", outdir, idx)
  }
  { print > file }
  END { close(file) }
' "$INPUT_FILE"

LC_ALL=C
for doc in "$DOCS_DIR"/doc_*.yaml; do
  if [ ! -e "$doc" ]; then
    echo "ERROR: split document not found: $doc" >&2
    exit 1
  fi

  # プレースホルダー候補が無ければ 1 バイトも改変せず素通しする
  if ! grep -q '<path:' "$doc"; then
    cat "$doc"
    continue
  fi

  # YAML コメント行のみに含まれる <path:...> を除外するため文字列ノードのみ検査する
  str_nodes="$(yq -o json '.. | select(tag == "!!str" and contains("<path:"))' "$doc")"
  if [ -z "$str_nodes" ]; then
    cat "$doc"
    continue
  fi

  has_doc_sep=false
  if head -n 1 "$doc" | grep -qE '^---[[:space:]]*$'; then
    has_doc_sep=true
  fi

  # 文字列ノードからユニークな <path:FILE#KEY> を抽出する
  placeholders="$(printf '%s\n' "$str_nodes" | grep -oE '<path:[^#<>[:space:]\\"]+#[^>[:space:]\\"]+>' | sort -u || true)"

  if [ -n "$placeholders" ]; then
    while IFS= read -r ph; do
      [ -n "$ph" ] || continue
      inner="${ph#<path:}"
      inner="${inner%>}"
      secret_file="${inner%%#*}"
      secret_key="${inner#*#}"

      if [ -z "$secret_file" ] || [ -z "$secret_key" ]; then
        echo "ERROR: invalid placeholder format: $ph" >&2
        exit 1
      fi

      path_hash="$(printf '%s' "$secret_file" | sha256sum | awk '{print $1}')"
      cache_file="$CACHE_DIR/${path_hash}.yaml"

      if [ ! -f "$cache_file" ]; then
        if [ ! -f "$secret_file" ]; then
          echo "ERROR: referenced SOPS file not found: $secret_file (in $ph)" >&2
          exit 1
        fi
        if ! sops -d --output-type yaml "$secret_file" > "$cache_file"; then
          rm -f "$cache_file"
          echo "ERROR: failed to decrypt SOPS file: $secret_file" >&2
          exit 1
        fi
        if ! grep -q '[^[:space:]]' "$cache_file"; then
          rm -f "$cache_file"
          echo "ERROR: decrypted SOPS file is empty: $secret_file" >&2
          exit 1
        fi
      fi

      # キーが存在し、かつ null や複合型 (map/seq) でないことを検証する
      if ! KEY="$secret_key" yq -e 'has(strenv(KEY)) and .[strenv(KEY)] != null and (.[strenv(KEY)] | tag) != "!!map" and (.[strenv(KEY)] | tag) != "!!seq"' "$cache_file" >/dev/null 2>&1; then
        echo "ERROR: key '$secret_key' is missing, null, or non-scalar in '$secret_file'" >&2
        exit 1
      fi

      # split + join でリテラル文字列置換し、to_string で数値・真偽値も YAML 文字列型として維持する
      PH="$ph" CF="$cache_file" KEY="$secret_key" \
        yq -i '(.. | select(tag == "!!str" and contains(strenv(PH)))) |= (split(strenv(PH)) | join(load(strenv(CF)) | .[strenv(KEY)] | to_string))' "$doc"
    done <<< "$placeholders"
  fi

  # 置換後の文字列ノードに未解決の <path: が残っていないことを検証する
  unresolved="$(yq -o json '.. | select(tag == "!!str" and contains("<path:"))' "$doc")"
  if [ -n "$unresolved" ]; then
    echo "ERROR: unresolved <path:...> placeholder remains in manifest" >&2
    exit 1
  fi

  if [ "$has_doc_sep" = true ] && ! head -n 1 "$doc" | grep -qE '^---[[:space:]]*$'; then
    printf '%s\n' '---'
  fi
  cat "$doc"
done
