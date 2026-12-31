#!/usr/bin/env bash
# SPIRE の ID で PostgreSQL と SeaweedFS につなげるかを
# ローカルの一時プロセスだけで再現・検証するスクリプトである。
# 本番のクラスタ・ホスト・SOPS には一切触れない。
# 使い終わった一時ディレクトリと鍵は終了時にすべて削除する。

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"

if [[ "${USE_SYSTEM_PATH:-0}" != "1" ]]; then
  command -v nix >/dev/null 2>&1 || { echo "nix が見つからない (既存ツールを使う場合は USE_SYSTEM_PATH=1)" >&2; exit 1; }
  # nix eval はパス文字列を返すだけなので、nix build で確実にストアへ実体化する。
  mapfile -t STORE_OUTS < <(nix build --no-link --print-out-paths --impure --expr "
    let
      f = builtins.getFlake \"path:${REPO_ROOT}/nix\";
      pkgs = f.inputs.nixpkgs.legacyPackages.x86_64-linux;
    in [
      pkgs.postgresql_15
      pkgs.seaweedfs
      pkgs.spire
      pkgs.spire-server
      pkgs.spire-agent
      pkgs.openssl
      pkgs.awscli2
      pkgs.jq
      pkgs.curl
      pkgs.python3
    ]
  ")
  NIX_PATHS=""
  for out in "${STORE_OUTS[@]}"; do
    [[ -d "$out/bin" ]] || continue
    NIX_PATHS="${NIX_PATHS:+${NIX_PATHS}:}${out}/bin"
  done
  [[ -n "$NIX_PATHS" ]] || { echo "nix build から bin パスを取得できなかった" >&2; exit 1; }
  export PATH="${NIX_PATHS}:${PATH}"
fi

for cmd in spire-server spire-agent oidc-discovery-provider initdb pg_ctl psql weed aws openssl jq curl python3; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "必要なコマンドが見つからない: $cmd" >&2; exit 1; }
done

WORK="$(mktemp -d /tmp/spire-datastore-poc-XXXXXX)"
PIDS=""
cleanup() {
  local rc=$?
  if [[ "$rc" -ne 0 ]]; then
    for lf in "$WORK/master.log" "$WORK/volume.log" "$WORK/filer.log" "$WORK/s3.log" "$WORK/s3-restarted.log" "$WORK/pg.log"; do
      if [[ -f "$lf" ]]; then
        echo "--- $(basename "$lf") (tail 15) ---" >&2
        tail -n 15 "$lf" >&2 || true
      fi
    done
  fi
  if [[ -f "$WORK/pgdata/postmaster.pid" ]]; then
    pg_ctl -D "$WORK/pgdata" -m immediate stop >/dev/null 2>&1 || true
  fi
  for p in $PIDS; do
    kill "$p" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

fail() {
  echo "[FAIL] $*" >&2
  exit 1
}

pass() {
  echo "[PASS] $*"
}

# 終了コードが非 0 かつ、出力に期待するエラー文 (部分一致) が含まれることを確かめる。
expect_fail() {
  local label="$1"
  local expected="$2"
  shift 2
  local out rc=0
  out="$("$@" 2>&1)" || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    echo "想定に反して成功した ($label): $out" >&2
    exit 1
  fi
  if ! grep -qF "$expected" <<< "$out"; then
    echo "想定外の理由で失敗した ($label, rc=$rc)" >&2
    echo "  期待: $expected" >&2
    echo "  実際: $(echo "$out" | tr '\n' ' ' | sed 's/  */ /g')" >&2
    exit 1
  fi
  echo "[PASS] 拒否確認: $label (rc=$rc)"
  echo "       -> $(echo "$out" | tr '\n' ' ' | sed 's/  */ /g' | cut -c1-220)"
}

MY_UID="$(id -u)"

echo "=== バージョン ==="
echo "postgres: $(postgres --version)"
echo "seaweedfs: $(weed version | tail -n 1)"
echo "spire-server: $(spire-server --version 2>&1)"
echo "spire-agent: $(spire-agent --version 2>&1)"
echo "aws: $(aws --version 2>&1)"
echo "openssl: $(openssl version)"
echo "python3: $(python3 --version 2>&1)"

# ---------------------------------------------------------------------------
# 共通ヘルパー
# ---------------------------------------------------------------------------
start_spire() {
  local tag="$1"
  local srv_port="$2"
  local oidc_port="$3"
  local jwt_issuer="$4"
  local x509_ttl="$5"
  local dir="$WORK/spire-$tag"
  mkdir -p "$dir/server/data" "$dir/server/run" "$dir/agent/data" "$dir/agent/run"

  local issuer_line=""
  if [[ -n "$jwt_issuer" ]]; then
    issuer_line="jwt_issuer = \"${jwt_issuer}\""
  fi

  cat > "$dir/server.conf" <<EOF
server {
  bind_address = "127.0.0.1"
  bind_port = "${srv_port}"
  socket_path = "${dir}/server/run/api.sock"
  trust_domain = "nuage"
  data_dir = "${dir}/server/data"
  log_level = "WARN"
  ca_ttl = "24h"
  default_x509_svid_ttl = "${x509_ttl}"
  default_jwt_svid_ttl = "5m"
  ${issuer_line}
  ca_subject {
    country = ["JP"]
    organization = ["Nuage"]
    common_name = "nuage"
  }
}
plugins {
  DataStore "sql" {
    plugin_data {
      database_type = "sqlite3"
      connection_string = "${dir}/server/data/datastore.sqlite3"
    }
  }
  NodeAttestor "join_token" {
    plugin_data {}
  }
  KeyManager "memory" {
    plugin_data {}
  }
}
EOF
  spire-server run -config "$dir/server.conf" > "$dir/server.log" 2>&1 &
  PIDS="$PIDS $!"
  local i
  for i in $(seq 1 50); do
    spire-server healthcheck -socketPath "$dir/server/run/api.sock" >/dev/null 2>&1 && break
    sleep 0.2
  done
  spire-server healthcheck -socketPath "$dir/server/run/api.sock" >/dev/null || { cat "$dir/server.log"; fail "spire-server ($tag) 起動失敗"; }

  cat > "$dir/oidc.conf" <<EOF
log_level = "WARN"
domains = ["127.0.0.1", "oidc-discovery.nuage"]
insecure_addr = "127.0.0.1:${oidc_port}"
listen_socket_path = ""
allow_insecure_scheme = true
server_api {
  address = "unix://${dir}/server/run/api.sock"
}
EOF
  oidc-discovery-provider -config "$dir/oidc.conf" > "$dir/oidc.log" 2>&1 &
  PIDS="$PIDS $!"

  spire-server bundle show -socketPath "$dir/server/run/api.sock" -format pem > "$dir/bundle.pem"
  local tok
  tok="$(spire-server token generate -socketPath "$dir/server/run/api.sock" -spiffeID "spiffe://nuage/agent/${tag}" | awk '/Token:/ {print $2}')"

  cat > "$dir/agent.conf" <<EOF
agent {
  data_dir = "${dir}/agent/data"
  log_level = "WARN"
  server_address = "127.0.0.1"
  server_port = "${srv_port}"
  socket_path = "${dir}/agent/run/api.sock"
  trust_domain = "nuage"
  trust_bundle_path = "${dir}/bundle.pem"
  trust_bundle_format = "pem"
  join_token = "${tok}"
}
plugins {
  KeyManager "memory" {
    plugin_data {}
  }
  NodeAttestor "join_token" {
    plugin_data {}
  }
  WorkloadAttestor "unix" {
    plugin_data {}
  }
}
EOF
  spire-agent run -config "$dir/agent.conf" > "$dir/agent.log" 2>&1 &
  PIDS="$PIDS $!"
  for i in $(seq 1 50); do
    spire-agent healthcheck -socketPath "$dir/agent/run/api.sock" >/dev/null 2>&1 && break
    sleep 0.2
  done
  spire-agent healthcheck -socketPath "$dir/agent/run/api.sock" >/dev/null || { cat "$dir/agent.log"; fail "spire-agent ($tag) 起動失敗"; }
}

fetch_jwt() {
  local sock="$1"
  local aud="$2"
  local sid="$3"
  spire-agent api fetch jwt -socketPath "$sock" -audience "$aud" -spiffeID "$sid" \
    | awk '/token\(/{getline; gsub(/^[ \t]+/, ""); print}'
}

wait_for_jwt() {
  local sock="$1"
  local aud="$2"
  shift 2
  local sid i ok
  for i in $(seq 1 40); do
    ok=1
    for sid in "$@"; do
      if ! spire-agent api fetch jwt -socketPath "$sock" -audience "$aud" -spiffeID "$sid" >/dev/null 2>&1; then
        ok=0
        break
      fi
    done
    [[ "$ok" -eq 1 ]] && return 0
    sleep 0.5
  done
  fail "JWT-SVID の同期待ちがタイムアウトした: $*"
}

wait_for_x509() {
  local sock="$1"
  local out_dir="$2"
  shift 2
  local i ok uri found f
  for i in $(seq 1 40); do
    rm -rf "$out_dir"
    mkdir -p "$out_dir"
    if spire-agent api fetch x509 -socketPath "$sock" -write "$out_dir" >/dev/null 2>&1; then
      ok=1
      for uri in "$@"; do
        found=0
        for f in "$out_dir"/svid.*.pem; do
          [[ -f "$f" ]] || continue
          if openssl x509 -in "$f" -noout -ext subjectAltName | grep -qF "URI:${uri}"; then
            found=1
            break
          fi
        done
        if [[ "$found" -eq 0 ]]; then
          ok=0
          break
        fi
      done
      [[ "$ok" -eq 1 ]] && return 0
    fi
    sleep 0.5
  done
  fail "X.509-SVID の同期待ちがタイムアウトした: $*"
}

jwt_payload() {
  python3 -c '
import sys, base64, json
p = sys.argv[1].strip().split(".")[1]
pad = "=" * ((4 - len(p) % 4) % 4)
print(json.dumps(json.loads(base64.urlsafe_b64decode(p + pad)), sort_keys=True))
' "$1"
}

extract_svid_for() {
  local src_dir="$1"
  local target_uri="$2"
  local out_dir="$3"
  mkdir -p "$out_dir"
  local f idx
  for f in "$src_dir"/svid.*.pem; do
    idx="$(basename "$f" | sed 's/svid\.\([0-9]*\)\.pem/\1/')"
    if openssl x509 -in "$f" -noout -ext subjectAltName | grep -qF "URI:${target_uri}"; then
      cp "$f" "$out_dir/svid.pem"
      cp "$src_dir/svid.$idx.key" "$out_dir/svid.key"
      chmod 600 "$out_dir/svid.key"
      return 0
    fi
  done
  fail "SVID が見つからない: $target_uri"
}

# ===========================================================================
# 1. SPIRE: X.509-SVID の CN / SAN と JWT-SVID の iss クレーム有無
# ===========================================================================
echo ""
echo "=== [1] SPIRE X.509-SVID CN / JWT-SVID ==="
start_spire "base" 18581 18582 "" "120s"
BS="$WORK/spire-base/server/run/api.sock"
BA="$WORK/spire-base/agent/run/api.sock"
BP="spiffe://nuage/agent/base"

spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-a/sa/app-a -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "app-a.app-a.pg.nuage.internal" -x509SVIDTTL 120 >/dev/null
spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-b/sa/app-b -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "app-b.app-b.pg.nuage.internal" -dns "second.example" -x509SVIDTTL 120 >/dev/null
spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-u/sa/app-u -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "app_u" -x509SVIDTTL 120 >/dev/null
spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-no-cn/sa/app-no-cn -parentID "$BP" -selector "unix:uid:${MY_UID}" -x509SVIDTTL 120 >/dev/null
spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-rot/sa/app-rot -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "app-rot.app-rot.pg.nuage.internal" -x509SVIDTTL 20 >/dev/null

expect_fail "無効な DNS 名 (bad*name)" \
  "invalid DNS name: wildcard must be first label" \
  spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-bad/sa/app-bad -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "bad*name"

wait_for_x509 "$BA" "$WORK/svid-all" \
  "spiffe://nuage/ns/app-a/sa/app-a" \
  "spiffe://nuage/ns/app-b/sa/app-b" \
  "spiffe://nuage/ns/app-u/sa/app-u" \
  "spiffe://nuage/ns/app-no-cn/sa/app-no-cn" \
  "spiffe://nuage/ns/app-rot/sa/app-rot"

extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-a/sa/app-a" "$WORK/svid-a"
extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-b/sa/app-b" "$WORK/svid-b"
extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-u/sa/app-u" "$WORK/svid-u"
extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-no-cn/sa/app-no-cn" "$WORK/svid-no-cn"
extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-rot/sa/app-rot" "$WORK/svid-rot"

SUBJ_A="$(openssl x509 -in "$WORK/svid-a/svid.pem" -noout -subject)"
SUBJ_B="$(openssl x509 -in "$WORK/svid-b/svid.pem" -noout -subject)"
SUBJ_U="$(openssl x509 -in "$WORK/svid-u/svid.pem" -noout -subject)"
SUBJ_NOCN="$(openssl x509 -in "$WORK/svid-no-cn/svid.pem" -noout -subject)"
echo "app-a subject: $SUBJ_A"
echo "app-b subject (dns 2 個): $SUBJ_B"
echo "app-u subject (アンダースコア): $SUBJ_U"
echo "app-no-cn subject (dns なし): $SUBJ_NOCN"
[[ "$SUBJ_A" == *"CN=app-a.app-a.pg.nuage.internal"* ]] || fail "app-a の CN に先頭 -dns が入っていない"
[[ "$SUBJ_B" == *"CN=app-b.app-b.pg.nuage.internal"* ]] || fail "app-b の CN に先頭 -dns が入っていない"
[[ "$SUBJ_U" == *"CN=app_u"* ]] || fail "app-u の CN に app_u が入っていない"
[[ "$SUBJ_NOCN" != *"CN="* ]] || fail "dns なしなのに CN が付いている"
pass "X.509-SVID の CN は entry の先頭 -dns (アンダースコア可、未指定時は CN なし)"

wait_for_jwt "$BA" "seaweedfs" "spiffe://nuage/ns/app-a/sa/app-a"
JWT_NO_ISS="$(fetch_jwt "$BA" "seaweedfs" "spiffe://nuage/ns/app-a/sa/app-a")"
PAYLOAD_NO_ISS="$(jwt_payload "$JWT_NO_ISS")"
echo "JWT payload (jwt_issuer 未設定): $PAYLOAD_NO_ISS"
echo "$PAYLOAD_NO_ISS" | jq -e 'has("iss") | not' >/dev/null || fail "jwt_issuer 未設定なのに iss がある"
pass "jwt_issuer 未設定時の JWT-SVID には iss クレームが無い"

# ===========================================================================
# 2. PostgreSQL 15.19: mTLS / 分離 / sameuser / md5 共存 / CREATEROLE / 冪等払い出し / 証明書更新
# ===========================================================================
echo ""
echo "=== [2] PostgreSQL 15.19 ==="
mkdir -p "$WORK/pgdata" "$WORK/certs"
cp "$WORK/svid-all/bundle.0.pem" "$WORK/certs/spire-ca.pem"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout "$WORK/certs/server.key" -out "$WORK/certs/server.crt" \
  -days 1 -subj "/CN=127.0.0.1" \
  -addext "subjectAltName=IP:127.0.0.1,DNS:localhost" >/dev/null 2>&1
chmod 600 "$WORK/certs/server.key"

initdb -D "$WORK/pgdata" -U postgres --encoding=UTF8 --auth-local=trust --auth-host=md5 >/dev/null
cat >> "$WORK/pgdata/postgresql.conf" <<EOF
listen_addresses = '127.0.0.1'
port = 15432
unix_socket_directories = '${WORK}/pgdata'
ssl = on
ssl_cert_file = '${WORK}/certs/server.crt'
ssl_key_file = '${WORK}/certs/server.key'
ssl_ca_file = '${WORK}/certs/spire-ca.pem'
EOF
cat > "$WORK/pgdata/pg_ident.conf" <<'EOF'
spiffe      /^app-a\.app-a\.pg\.nuage\.internal$             app_a
spiffe      /^app-b\.app-b\.pg\.nuage\.internal$             app_b
spiffe      /^app-rot\.app-rot\.pg\.nuage\.internal$         app_rot
EOF
cat > "$WORK/pgdata/pg_hba.conf" <<'EOF'
local   all             postgres                                trust
hostssl sameuser        +spiffe_apps    127.0.0.1/32            cert map=spiffe
host    all             +spiffe_apps    127.0.0.1/32            reject
host    all             all             127.0.0.1/32            md5
EOF
pg_ctl -D "$WORK/pgdata" -l "$WORK/pg.log" start >/dev/null

# 既存 pechka と spiffe_apps グループを作成 (pechka DB は既定のまま PUBLIC CONNECT 可)
psql -w -h "$WORK/pgdata" -p 15432 -U postgres -v ON_ERROR_STOP=1 >/dev/null <<'SQL'
CREATE ROLE spiffe_apps NOLOGIN;
CREATE ROLE pechka LOGIN PASSWORD 'pechka-test-pass';
CREATE DATABASE pechka OWNER pechka;
CREATE ROLE provisioner LOGIN CREATEROLE PASSWORD 'prov-test-pass';
SQL

# 冪等払い出しスクリプト (2 回連続実行して差分なし・失敗なしを確かめる)
provision_pg_app() {
  local role="$1"
  psql -w -h "$WORK/pgdata" -p 15432 -U postgres -v ON_ERROR_STOP=1 -v app_role="$role" -At >/dev/null <<'SQL'
SELECT format('CREATE ROLE %I LOGIN IN ROLE spiffe_apps', :'app_role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_role')\gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'app_role', :'app_role')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'app_role')\gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'app_role')\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'app_role', :'app_role')\gexec
SQL
}

for run in 1 2; do
  for r in app_a app_b app_rot; do
    provision_pg_app "$r"
  done
done
pass "PG 冪等払い出しスクリプトを 2 回実行してエラーなしで完了した"

[[ "$(PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=disable" -Atc "SELECT current_user")" == "pechka" ]] || fail "pechka md5 disable"
[[ "$(PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=require" -Atc "SELECT current_user")" == "pechka" ]] || fail "pechka md5 require"
pass "既存 pechka の md5 接続 (sslmode=disable / require) が維持される"

[[ "$(psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT current_user")" == "app_a" ]] || fail "app_a mTLS"
pass "app_a が hostssl sameuser + X.509-SVID mTLS (パスワードなし) で接続できる"

expect_fail "app-a 証明書で app_b 役へ接続" \
  "certificate authentication failed for user \"app_b\"" \
  psql -w "host=127.0.0.1 port=15432 user=app_b dbname=app_b sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "app_a 役で app_b DB へ接続 (sameuser + reject で拒否)" \
  "pg_hba.conf rejects connection" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_b sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "app_a 役で pechka DB へ接続 (sameuser + reject で拒否)" \
  "pg_hba.conf rejects connection" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=pechka sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "app_a 役で postgres DB へ接続 (sameuser + reject で拒否)" \
  "pg_hba.conf rejects connection" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=postgres sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "app-a 証明書で pechka 役へ接続 (パスワードなし)" \
  "no password supplied" \
  psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "CN なし X.509-SVID で app_a へ接続" \
  "certificate authentication failed for user \"app_a\"" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-no-cn/svid.pem sslkey=$WORK/svid-no-cn/svid.key" -Atc "SELECT 1"

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout "$WORK/certs/evil.key" -out "$WORK/certs/evil.crt" \
  -days 1 -subj "/CN=app-a.app-a.pg.nuage.internal" >/dev/null 2>&1
chmod 600 "$WORK/certs/evil.key"
expect_fail "別 CA の偽証明書 (同一 CN) で app_a へ接続" \
  "tlsv1 alert unknown ca" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/certs/evil.crt sslkey=$WORK/certs/evil.key" -Atc "SELECT 1"

# hostssl all +spiffe_apps だと pechka / postgres DB に接続できる穴を確認
cp "$WORK/pgdata/pg_hba.conf" "$WORK/pgdata/pg_hba.conf.bak"
cat > "$WORK/pgdata/pg_hba.conf" <<'EOF'
local   all             postgres                                trust
hostssl all             +spiffe_apps    127.0.0.1/32            cert map=spiffe
host    all             all             127.0.0.1/32            md5
EOF
pg_ctl -D "$WORK/pgdata" reload >/dev/null
[[ "$(psql -w "host=127.0.0.1 port=15432 user=app_a dbname=pechka sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT current_user || '|' || current_database()")" == "app_a|pechka" ]] || fail "hostssl all +spiffe_apps での pechka DB 接続確認"
expect_fail "hostssl all +spiffe_apps でも app_b DB (PUBLIC CONNECT 剥奪済み) は拒否" \
  "permission denied for database \"app_b\"" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_b sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
pass "hostssl all +spiffe_apps だと PUBLIC CONNECT 可の pechka DB へ接続できてしまうことを確認した"

# hostssl all all cert だと pechka の sslmode=require が壊れることを確認
cat > "$WORK/pgdata/pg_hba.conf" <<'EOF'
local   all             postgres                                trust
hostssl all             all             127.0.0.1/32            cert map=spiffe
host    all             all             127.0.0.1/32            md5
EOF
pg_ctl -D "$WORK/pgdata" reload >/dev/null
expect_fail "hostssl all all cert 下での pechka sslmode=require" \
  "connection requires a valid client certificate" \
  env PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=require" -Atc "SELECT 1"
mv "$WORK/pgdata/pg_hba.conf.bak" "$WORK/pgdata/pg_hba.conf"
pg_ctl -D "$WORK/pgdata" reload >/dev/null

# PG15 CREATEROLE が pechka を改変できる問題 (NOLOGIN 化 & パスワード変更)
PGPASSWORD=prov-test-pass psql -w "host=127.0.0.1 port=15432 user=provisioner dbname=postgres sslmode=disable" -v ON_ERROR_STOP=1 -c "ALTER ROLE pechka NOLOGIN;" >/dev/null
expect_fail "PG15 CREATEROLE が pechka を NOLOGIN 化した後のログイン" \
  "role \"pechka\" is not permitted to log in" \
  env PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=disable" -Atc "SELECT 1"
psql -w -h "$WORK/pgdata" -p 15432 -U postgres -c "ALTER ROLE pechka LOGIN;" >/dev/null

PGPASSWORD=prov-test-pass psql -w "host=127.0.0.1 port=15432 user=provisioner dbname=postgres sslmode=disable" -v ON_ERROR_STOP=1 -c "ALTER ROLE pechka PASSWORD 'hijacked';" >/dev/null
expect_fail "PG15 CREATEROLE が pechka のパスワードを変えた後の旧パスワードログイン" \
  "password authentication failed for user \"pechka\"" \
  env PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=disable" -Atc "SELECT 1"
psql -w -h "$WORK/pgdata" -p 15432 -U postgres -c "ALTER ROLE pechka PASSWORD 'pechka-test-pass';" >/dev/null

# 期限切れ確認と更新後接続 (app_rot: TTL 20s + backdate 10s = 30s)
[[ "$(psql -w "host=127.0.0.1 port=15432 user=app_rot dbname=app_rot sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-rot/svid.pem sslkey=$WORK/svid-rot/svid.key" -Atc "SELECT current_user")" == "app_rot" ]] || fail "app_rot 初回接続"
echo "waiting 35s for app_rot X.509-SVID expiry and rotation..."
sleep 35
expect_fail "期限切れの古い X.509-SVID で app_rot へ接続" \
  "certificate expired" \
  psql -w "host=127.0.0.1 port=15432 user=app_rot dbname=app_rot sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-rot/svid.pem sslkey=$WORK/svid-rot/svid.key" -Atc "SELECT 1"
wait_for_x509 "$BA" "$WORK/svid-all-new" "spiffe://nuage/ns/app-rot/sa/app-rot"
extract_svid_for "$WORK/svid-all-new" "spiffe://nuage/ns/app-rot/sa/app-rot" "$WORK/svid-rot-new"
[[ "$(psql -w "host=127.0.0.1 port=15432 user=app_rot dbname=app_rot sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-rot-new/svid.pem sslkey=$WORK/svid-rot-new/svid.key" -Atc "SELECT current_user")" == "app_rot" ]] || fail "更新後 SVID での接続失敗"
pass "X.509-SVID 更新後に新しい証明書で接続できる (psql)"

# ===========================================================================
# 3. SeaweedFS 4.36: iss 比較 / 本番同様 issuer / trustPolicy 検証 / 分離 / 冪等バケット / 動的反映
# ===========================================================================
echo ""
echo "=== [3] SeaweedFS 4.36 ==="
# 本番 helm-charts-hardened spire 0.31.0 の既定 jwt_issuer と同じ値で検証する
PROD_ISSUER="https://oidc-discovery.nuage"
start_spire "iss" 18681 18682 "$PROD_ISSUER" "1h"
IS="$WORK/spire-iss/server/run/api.sock"
IA="$WORK/spire-iss/agent/run/api.sock"
IP="spiffe://nuage/agent/iss"

for app in app-a app-b app-c; do
  spire-server entry create -socketPath "$IS" -spiffeID "spiffe://nuage/ns/${app}/sa/${app}" -parentID "$IP" -selector "unix:uid:${MY_UID}" >/dev/null
done
wait_for_jwt "$IA" "seaweedfs" \
  "spiffe://nuage/ns/app-a/sa/app-a" \
  "spiffe://nuage/ns/app-b/sa/app-b" \
  "spiffe://nuage/ns/app-c/sa/app-c"
wait_for_jwt "$IA" "other-service" "spiffe://nuage/ns/app-a/sa/app-a"

JWT_A="$(fetch_jwt "$IA" "seaweedfs" "spiffe://nuage/ns/app-a/sa/app-a")"
JWT_C="$(fetch_jwt "$IA" "seaweedfs" "spiffe://nuage/ns/app-c/sa/app-c")"
JWT_BAD_AUD="$(fetch_jwt "$IA" "other-service" "spiffe://nuage/ns/app-a/sa/app-a")"
echo "JWT payload (jwt_issuer=${PROD_ISSUER}): $(jwt_payload "$JWT_A")"

# 比較用モック OIDC サーバー (iss あり / なし、同じ ES256 署名)
python3 - "$WORK" > "$WORK/mock_oidc.log" 2>&1 <<'PY' &
import sys, json, time, base64, subprocess
from http.server import HTTPServer, BaseHTTPRequestHandler
work = sys.argv[1]
subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{work}/mock.key"], check=True)
out = subprocess.check_output(["openssl", "ec", "-in", f"{work}/mock.key", "-text", "-noout"]).decode()
pub_hex = "".join(line.strip() for line in out.split("pub:")[1].split("ASN1 OID:")[0].splitlines()).replace(":", "")
x = base64.urlsafe_b64encode(bytes.fromhex(pub_hex[2:66])).rstrip(b"=").decode()
y = base64.urlsafe_b64encode(bytes.fromhex(pub_hex[66:130])).rstrip(b"=").decode()
jwks = {"keys": [{"kty": "EC", "kid": "mock1", "crv": "P-256", "alg": "ES256", "x": x, "y": y}]}
def make_jwt(sub, iss):
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "ES256", "kid": "mock1", "typ": "JWT"}).encode()).rstrip(b"=")
    now = int(time.time())
    pl = {"aud": ["seaweedfs"], "exp": now + 300, "iat": now, "sub": sub}
    if iss is not None:
        pl["iss"] = iss
    pay = base64.urlsafe_b64encode(json.dumps(pl).encode()).rstrip(b"=")
    msg = hdr + b"." + pay
    der = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", f"{work}/mock.key"], input=msg)
    idx = 2
    rlen = der[idx + 1]; r = der[idx + 2:idx + 2 + rlen]; idx += 2 + rlen
    slen = der[idx + 1]; s = der[idx + 2:idx + 2 + slen]
    sig = base64.urlsafe_b64encode(r[-32:].rjust(32, b"\x00") + s[-32:].rjust(32, b"\x00")).rstrip(b"=")
    return (msg + b"." + sig).decode()
with open(f"{work}/mock_with_iss.jwt", "w") as f:
    f.write(make_jwt("spiffe://nuage/ns/app-a/sa/app-a", "http://127.0.0.1:18683"))
with open(f"{work}/mock_no_iss.jwt", "w") as f:
    f.write(make_jwt("spiffe://nuage/ns/app-a/sa/app-a", None))
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/keys":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(jwks).encode())
        else:
            self.send_response(404)
            self.end_headers()
    def log_message(self, fmt, *args):
        pass
HTTPServer(("127.0.0.1", 18683), H).serve_forever()
PY
PIDS="$PIDS $!"
for i in $(seq 1 30); do
  [[ -f "$WORK/mock_with_iss.jwt" && -f "$WORK/mock_no_iss.jwt" ]] && break
  sleep 0.2
done
MOCK_WITH_ISS="$(cat "$WORK/mock_with_iss.jwt")"
MOCK_NO_ISS="$(cat "$WORK/mock_no_iss.jwt")"

mkdir -p "$WORK/swfs/master" "$WORK/swfs/volume" "$WORK/swfs/filer"
weed master -ip=127.0.0.1 -ip.bind=127.0.0.1 -port=19333 -mdir="$WORK/swfs/master" -defaultReplication=000 -volumeSizeLimitMB=4 > "$WORK/master.log" 2>&1 &
PIDS="$PIDS $!"
for i in $(seq 1 50); do curl -sf http://127.0.0.1:19333/cluster/status >/dev/null 2>&1 && break; sleep 0.2; done
weed volume -ip=127.0.0.1 -ip.bind=127.0.0.1 -port=18080 -dir="$WORK/swfs/volume" -mserver=127.0.0.1:19333 -max=100 -minFreeSpace=0 -minFreeSpacePercent=0 > "$WORK/volume.log" 2>&1 &
PIDS="$PIDS $!"
for i in $(seq 1 50); do curl -sf http://127.0.0.1:19333/dir/status | grep -q "127.0.0.1:18080" && break; sleep 0.2; done
weed filer -ip=127.0.0.1 -ip.bind=127.0.0.1 -port=18888 -master=127.0.0.1:19333 -defaultStoreDir="$WORK/swfs/filer" > "$WORK/filer.log" 2>&1 &
PIDS="$PIDS $!"
for i in $(seq 1 50); do curl -sf http://127.0.0.1:18888/ >/dev/null 2>&1 && break; sleep 0.2; done

cat > "$WORK/s3.json" <<'EOF'
{
  "identities": [
    {
      "name": "admin",
      "credentials": [
        { "accessKey": "test-admin-key", "secretKey": "test-admin-secret" }
      ],
      "actions": ["Admin", "Read", "Write", "List", "Tagging"]
    },
    {
      "name": "anonymous",
      "actions": [
        "Read:pechka/resources/hls/*",
        "Read:pechka/thumbnails/*"
      ]
    }
  ]
}
EOF

SIGN_KEY="$(openssl rand -base64 32)"
write_iam() {
  local include_c="$1"
  python3 - "$WORK/iam.json" "$SIGN_KEY" "$include_c" "$PROD_ISSUER" <<'PY'
import sys, json
path, sign_key, include_c, prod_issuer = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4]
apps = ["app-a", "app-b"] + (["app-c"] if include_c else [])
policies, roles = [], []
for app in apps:
    policies.append({
        "name": f"Policy_{app}",
        "document": {
            "Version": "2012-10-17",
            "Statement": [{
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"],
                "Resource": [f"arn:aws:s3:::{app}", f"arn:aws:s3:::{app}/*"],
            }],
        },
    })
    roles.append({
        "roleName": f"Role_{app}",
        "roleArn": f"arn:aws:iam::role/Role_{app}",
        "attachedPolicies": [f"Policy_{app}"],
        "trustPolicy": {
            "Version": "2012-10-17",
            "Statement": [{
                "Effect": "Allow",
                "Principal": {"Federated": "spire"},
                "Action": "sts:AssumeRoleWithWebIdentity",
                "Condition": {"StringEquals": {"oidc:sub": f"spiffe://nuage/ns/{app}/sa/{app}"}},
            }],
        },
    })

# 比較・拒否確認用ロール
roles.extend([
    {
        "roleName": "Role_open_for_iss_check",
        "roleArn": "arn:aws:iam::role/Role_open_for_iss_check",
        "attachedPolicies": ["Policy_app-a"],
        "trustPolicy": {
            "Version": "2012-10-17",
            "Statement": [{
                "Effect": "Allow",
                "Principal": {"Federated": "*"},
                "Action": "sts:AssumeRoleWithWebIdentity",
            }],
        },
    },
    {
        "roleName": "Role_no_trust_policy",
        "roleArn": "arn:aws:iam::role/Role_no_trust_policy",
        "attachedPolicies": ["Policy_app-a"],
    },
    {
        "roleName": "Role_fed_issuer_url",
        "roleArn": "arn:aws:iam::role/Role_fed_issuer_url",
        "attachedPolicies": ["Policy_app-a"],
        "trustPolicy": {
            "Version": "2012-10-17",
            "Statement": [{
                "Effect": "Allow",
                "Principal": {"Federated": prod_issuer},
                "Action": "sts:AssumeRoleWithWebIdentity",
                "Condition": {"StringEquals": {"oidc:sub": "spiffe://nuage/ns/app-a/sa/app-a"}},
            }],
        },
    },
    {
        "roleName": "Role_bare_sub_cond",
        "roleArn": "arn:aws:iam::role/Role_bare_sub_cond",
        "attachedPolicies": ["Policy_app-a"],
        "trustPolicy": {
            "Version": "2012-10-17",
            "Statement": [{
                "Effect": "Allow",
                "Principal": {"Federated": "spire"},
                "Action": "sts:AssumeRoleWithWebIdentity",
                "Condition": {"StringEquals": {"sub": "spiffe://nuage/ns/app-a/sa/app-a"}},
            }],
        },
    },
])

with open(path, "w") as f:
    json.dump({
        "sts": {"tokenDuration": "15m", "maxSessionLength": "1h", "issuer": "seaweedfs-sts", "signingKey": sign_key},
        "providers": [
            {
                "name": "spire",
                "type": "oidc",
                "enabled": True,
                "config": {
                    "issuer": prod_issuer,
                    "clientId": "seaweedfs",
                    "jwksUri": "http://127.0.0.1:18682/keys",
                    "roleMapping": {
                        "rules": [{
                            "claim": "sub",
                            "value": "spiffe://nuage/ns/app-a/sa/app-a",
                            "role": "arn:aws:iam::role/Role_no_trust_policy",
                        }],
                    },
                },
            },
            {
                "name": "mock",
                "type": "oidc",
                "enabled": True,
                "config": {
                    "issuer": "http://127.0.0.1:18683",
                    "clientId": "seaweedfs",
                    "jwksUri": "http://127.0.0.1:18683/keys",
                },
            },
        ],
        "policies": policies,
        "roles": roles,
    }, f, indent=2)
PY
}

write_iam 0
weed s3 -filer=127.0.0.1:18888 -ip.bind=127.0.0.1 -port=19000 -port.iceberg=0 \
  -config="$WORK/s3.json" -iam=true -iam.config="$WORK/iam.json" -iam.readOnly=true \
  > "$WORK/s3.log" 2>&1 &
S3_PID=$!
PIDS="$PIDS $S3_PID"
for i in $(seq 1 50); do curl -s -o /dev/null http://127.0.0.1:19000/ && break; sleep 0.2; done
sleep 2

export AWS_DEFAULT_REGION=us-east-1
S3="aws --endpoint-url http://127.0.0.1:19000 --cli-read-timeout 30 --cli-connect-timeout 10"

# 冪等なバケット作成ヘルパー (2 回流して差分・エラーなしを確認)
ensure_bucket() {
  local b="$1"
  if ! AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret $S3 s3api head-bucket --bucket "$b" >/dev/null 2>&1; then
    AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret $S3 s3api create-bucket --bucket "$b" >/dev/null
  fi
}
for run in 1 2; do
  for b in pechka app-a app-b app-c; do
    ensure_bucket "$b"
  done
done
pass "SeaweedFS 冪等バケット払い出しスクリプトを 2 回実行してエラーなしで完了した"

echo "hls-public" > "$WORK/hls.txt"
echo "pechka-private" > "$WORK/pechka.txt"
echo "b-secret" > "$WORK/b.txt"
echo "a-data" > "$WORK/a.txt"
for i in $(seq 1 5); do
  if AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret $S3 s3api put-object --bucket pechka --key resources/hls/test.txt --body "$WORK/hls.txt" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret $S3 s3api put-object --bucket pechka --key private/secret.txt --body "$WORK/pechka.txt" >/dev/null
AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret $S3 s3api put-object --bucket app-b --key secret.txt --body "$WORK/b.txt" >/dev/null

# anonymous 配信共存
[[ "$(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:19000/pechka/resources/hls/test.txt)" == "200" ]] || fail "anonymous hls"
[[ "$(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:19000/pechka/private/secret.txt)" == "403" ]] || fail "anonymous private"
[[ "$(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:19000/app-b/secret.txt)" == "403" ]] || fail "anonymous app-b"
pass "既存 s3.json (admin + anonymous) が動作する"

sts_call() {
  local role="$1" tok="$2" sess="${3:-poc-session}"
  curl -sS -w "\nHTTP:%{http_code}" -X POST http://127.0.0.1:19000/ \
    -d "Action=AssumeRoleWithWebIdentity" -d "Version=2011-06-15" \
    -d "RoleArn=arn:aws:iam::role/${role}" -d "RoleSessionName=${sess}" \
    -d "WebIdentityToken=${tok}"
}

# モック OIDC 比較 (iss 有無)
RESP_MOCK_NO_ISS="$(sts_call Role_open_for_iss_check "$MOCK_NO_ISS")"
echo "$RESP_MOCK_NO_ISS" | grep -q "missing or invalid issuer claim" || fail "mock iss なし拒否失敗: $RESP_MOCK_NO_ISS"
RESP_MOCK_WITH_ISS="$(sts_call Role_open_for_iss_check "$MOCK_WITH_ISS")"
echo "$RESP_MOCK_WITH_ISS" | grep -q "HTTP:200" || fail "mock iss あり成功失敗: $RESP_MOCK_WITH_ISS"
pass "同一 ES256 署名のモック OIDC で iss なし=403 / iss あり=200 を確認した"

# SPIRE iss 欠落 / trustPolicy 不備 / RoleSessionName / aud 不一致 / 別ロール
RESP_NO_ISS="$(sts_call Role_open_for_iss_check "$JWT_NO_ISS")"
echo "$RESP_NO_ISS" | grep -q "missing or invalid issuer claim" || fail "iss 欠落が想定通り拒否されなかった: $RESP_NO_ISS"
pass "拒否確認: jwt_issuer 未設定の JWT-SVID は STS で拒否される (missing or invalid issuer claim)"

RESP_NO_TP="$(sts_call Role_no_trust_policy "$JWT_A")"
echo "$RESP_NO_TP" | grep -q "role has no trust policy" || fail "roleMapping のみが想定通り拒否されなかった: $RESP_NO_TP"
pass "拒否確認: roleMapping だけで trustPolicy 無しのロールは拒否される (role has no trust policy)"

RESP_FED_URL="$(sts_call Role_fed_issuer_url "$JWT_A")"
echo "$RESP_FED_URL" | grep -q "trust policy denies web identity assumption" || fail "issuer URL Federated が拒否されなかった: $RESP_FED_URL"
pass "拒否確認: Principal.Federated に issuer URL を書いたロールは拒否される"

RESP_BARE_SUB="$(sts_call Role_bare_sub_cond "$JWT_A")"
echo "$RESP_BARE_SUB" | grep -q "trust policy denies web identity assumption" || fail "素の sub 条件が拒否されなかった: $RESP_BARE_SUB"
pass "拒否確認: Condition に素の sub を書いたロールは拒否される"

RESP_SHORT_SESS="$(sts_call Role_app-a "$JWT_A" "a")"
echo "$RESP_SHORT_SESS" | grep -q "RoleSessionName must be between 2 and 64 characters" || fail "1 文字 RoleSessionName が拒否されなかった: $RESP_SHORT_SESS"
pass "拒否確認: 1 文字の RoleSessionName は拒否される"

RESP_BAD_AUD="$(sts_call Role_app-a "$JWT_BAD_AUD")"
echo "$RESP_BAD_AUD" | grep -q "invalid token audience" || fail "aud 不一致が拒否されなかった: $RESP_BAD_AUD"
pass "拒否確認: 誤った aud の JWT-SVID は STS で拒否される"

RESP_SPOOF="$(sts_call Role_app-b "$JWT_A")"
echo "$RESP_SPOOF" | grep -q "trust policy denies web identity assumption" || fail "Role_app-b への Assume が拒否されなかった: $RESP_SPOOF"
pass "拒否確認: app-a の JWT-SVID で Role_app-b は Assume できない"

RESP_A="$(sts_call Role_app-a "$JWT_A")"
echo "$RESP_A" | grep -q "HTTP:200" || fail "Role_app-a への Assume 失敗: $RESP_A"
AK_A="$(echo "$RESP_A" | sed -n 's/.*<AccessKeyId>\([^<]*\)<\/AccessKeyId>.*/\1/p')"
SK_A="$(echo "$RESP_A" | sed -n 's/.*<SecretAccessKey>\([^<]*\)<\/SecretAccessKey>.*/\1/p')"
ST_A="$(echo "$RESP_A" | sed -n 's/.*<SessionToken>\([^<]*\)<\/SessionToken>.*/\1/p')"
STS_EXP="$(echo "$RESP_A" | sed -n 's/.*<Expiration>\([^<]*\)<\/Expiration>.*/\1/p')"
python3 - "$JWT_A" "$STS_EXP" <<'PY'
import sys, base64, json
from datetime import datetime
p = sys.argv[1].strip().split(".")[1]
pad = "=" * ((4 - len(p) % 4) % 4)
jwt_exp = json.loads(base64.urlsafe_b64decode(p + pad))["exp"]
sts_exp = int(datetime.fromisoformat(sys.argv[2].replace("Z", "+00:00")).timestamp())
assert sts_exp <= jwt_exp, f"STS exp ({sts_exp}) > JWT exp ({jwt_exp})"
print(f"STS expiration ({sts_exp}) <= JWT exp ({jwt_exp}) (sts.tokenDuration=15m より短縮)")
PY
pass "本番同等 jwt_issuer (${PROD_ISSUER}) の JWT-SVID で STS 一時鍵を取得でき、寿命は JWT exp 以下に短縮された"

run_a() { AWS_ACCESS_KEY_ID="$AK_A" AWS_SECRET_ACCESS_KEY="$SK_A" AWS_SESSION_TOKEN="$ST_A" $S3 "$@"; }
run_a s3api put-object --bucket app-a --key hello.txt --body "$WORK/a.txt" >/dev/null
run_a s3api get-object --bucket app-a --key hello.txt "$WORK/a-dl.txt" >/dev/null
[[ "$(cat "$WORK/a-dl.txt")" == "a-data" ]] || fail "app-a GET 内容不一致"
[[ "$(run_a s3api list-objects-v2 --bucket app-a --query 'Contents[].Key' --output text)" == "hello.txt" ]] || fail "app-a LIST 不一致"
run_a s3api delete-object --bucket app-a --key hello.txt >/dev/null
[[ "$(run_a s3api list-buckets --query 'Buckets[].Name' --output text)" == "app-a" ]] || fail "list-buckets に他バケットが漏れた"
pass "app-a は自分のバケットの PUT/GET/LIST/DELETE ができ、list-buckets には app-a のみ返る"

expect_fail "app-a -> app-b GET" "AccessDenied" run_a s3api get-object --bucket app-b --key secret.txt "$WORK/leak-b.txt"
expect_fail "app-a -> app-b PUT" "AccessDenied" run_a s3api put-object --bucket app-b --key pwn.txt --body "$WORK/a.txt"
expect_fail "app-a -> app-b LIST" "AccessDenied" run_a s3api list-objects-v2 --bucket app-b
expect_fail "app-a -> pechka/private GET" "AccessDenied" run_a s3api get-object --bucket pechka --key private/secret.txt "$WORK/leak-p.txt"
expect_fail "app-a -> pechka/resources/hls GET (認証済み)" "AccessDenied" run_a s3api get-object --bucket pechka --key resources/hls/test.txt "$WORK/leak-h.txt"
expect_fail "app-a -> pechka PUT" "AccessDenied" run_a s3api put-object --bucket pechka --key pwn.txt --body "$WORK/a.txt"
expect_fail "app-a -> pechka LIST" "AccessDenied" run_a s3api list-objects-v2 --bucket pechka

# iam.json 変更 -> 再起動なし / SIGHUP / 再起動
write_iam 1
sleep 1
RESP_C1="$(sts_call Role_app-c "$JWT_C")"
echo "$RESP_C1" | grep -q "role not found: Role_app-c" || fail "再起動なしで認識された: $RESP_C1"
pass "iam.json 変更は再起動なしでは反映されない (role not found)"

kill -HUP "$S3_PID"
sleep 1
RESP_C2="$(sts_call Role_app-c "$JWT_C")"
echo "$RESP_C2" | grep -q "role not found: Role_app-c" || fail "SIGHUP で認識された: $RESP_C2"
pass "iam.json 変更は SIGHUP でも反映されない (role not found)"

kill "$S3_PID" 2>/dev/null || true
wait "$S3_PID" 2>/dev/null || true
weed s3 -filer=127.0.0.1:18888 -ip.bind=127.0.0.1 -port=19000 -port.iceberg=0 \
  -config="$WORK/s3.json" -iam=true -iam.config="$WORK/iam.json" -iam.readOnly=false \
  > "$WORK/s3-restarted.log" 2>&1 &
S3_PID=$!
PIDS="$PIDS $S3_PID"
for i in $(seq 1 50); do curl -s -o /dev/null http://127.0.0.1:19000/ && break; sleep 0.2; done
sleep 1

RESP_C3="$(sts_call Role_app-c "$JWT_C")"
echo "$RESP_C3" | grep -q "HTTP:200" || fail "再起動後も Role_app-c 失敗: $RESP_C3"
pass "weed s3 再起動後に Role_app-c が有効になる"

# -iam.readOnly=false の IAM API 実装状況 (CreatePolicy=OK / CreateRole・AttachRolePolicy=NotImplemented)
POLICY_DOC='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["s3:GetObject"],"Resource":["arn:aws:s3:::app-d/*"]}]}'
TRUST_DOC='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Federated":"spire"},"Action":"sts:AssumeRoleWithWebIdentity","Condition":{"StringEquals":{"oidc:sub":"spiffe://nuage/ns/app-d/sa/app-d"}}}]}'

AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret \
  $S3 iam create-policy --policy-name Policy_app-d --policy-document "$POLICY_DOC" >/dev/null
pass "weed s3 (-iam.readOnly=false) の IAM CreatePolicy API は成功する"

expect_fail "weed s3 (-iam.readOnly=false) の IAM CreateRole API" \
  "NotImplemented" \
  env AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret \
  $S3 iam create-role --role-name Role_app-d --assume-role-policy-document "$TRUST_DOC"

expect_fail "weed s3 (-iam.readOnly=false) の IAM AttachRolePolicy API" \
  "NotImplemented" \
  env AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret \
  $S3 iam attach-role-policy --role-name Role_app-c --policy-arn arn:aws:iam::policy/Policy_app-d

echo ""
echo "=== すべての検証項目が完了した ==="
