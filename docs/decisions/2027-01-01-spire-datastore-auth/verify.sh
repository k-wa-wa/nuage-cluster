#!/usr/bin/env bash
# SPIRE (1.15.1) の ID で PostgreSQL (15.19) と SeaweedFS (4.36) へ接続できるかを
# ローカルの一時プロセスだけで再現・検証するスクリプトである。
# 本番のクラスタ・ホスト・SOPS には一切触れない。
# 使い終わった一時ディレクトリと鍵は終了時にすべて削除する。

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"

if [[ "${USE_SYSTEM_PATH:-0}" != "1" ]]; then
  if command -v nix >/dev/null 2>&1; then
    NIX_PATHS="$(nix eval --raw --impure --expr "
      let
        f = builtins.getFlake \"path:${REPO_ROOT}/nix\";
        pkgs = f.inputs.nixpkgs.legacyPackages.x86_64-linux;
      in builtins.concatStringsSep \":\" (map (p: \"\${p}/bin\") [
        pkgs.postgresql_15
        pkgs.seaweedfs
        pkgs.spire
        pkgs.spire-server
        pkgs.spire-agent
        pkgs.openssl
        pkgs.awscli2
        pkgs.jq
        pkgs.curl
      ])
    ")"
    export PATH="${NIX_PATHS}:${PATH}"
  fi
fi

for cmd in spire-server spire-agent oidc-discovery-provider initdb pg_ctl psql weed aws openssl jq curl python3; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "必要なコマンドが見つからない: $cmd" >&2; exit 1; }
done

WORK="$(mktemp -d /tmp/spire-datastore-poc-XXXXXX)"
PIDS=""
cleanup() {
  local rc=$?
  if [[ "$rc" -ne 0 ]]; then
    for lf in "$WORK/master.log" "$WORK/volume.log" "$WORK/filer.log" "$WORK/s3.log"; do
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

expect_fail() {
  local label="$1"
  shift
  local out rc=0
  out="$("$@" 2>&1)" || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    echo "想定に反して成功した ($label): $out" >&2
    exit 1
  fi
  echo "[PASS] 拒否確認: $label (rc=$rc)"
  echo "       -> $(echo "$out" | tr '\n' ' ' | sed 's/  */ /g' | cut -c1-220)"
}

MY_UID="$(id -u)"

echo "=== バージョン ==="
echo "postgres: $(postgres --version)"
echo "seaweedfs: $(weed version)"
echo "spire-server: $(spire-server --version 2>&1)"
echo "spire-agent: $(spire-agent --version 2>&1)"
echo "aws: $(aws --version 2>&1)"
echo "openssl: $(openssl version)"

# ---------------------------------------------------------------------------
# 共通ヘルパー: SPIRE server / oidc / agent 起動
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
domains = ["127.0.0.1"]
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
start_spire "base" 18581 18582 "" "20s"
BS="$WORK/spire-base/server/run/api.sock"
BA="$WORK/spire-base/agent/run/api.sock"
BP="spiffe://nuage/agent/base"

spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-a/sa/app-a -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "app-a.app-a.pg.nuage.internal" -x509SVIDTTL 20 >/dev/null
spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-b/sa/app-b -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "app-b.app-b.pg.nuage.internal" -dns "second.example" -x509SVIDTTL 20 >/dev/null
spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-no-cn/sa/app-no-cn -parentID "$BP" -selector "unix:uid:${MY_UID}" -x509SVIDTTL 20 >/dev/null

expect_fail "無効な DNS 名 (bad*name)" spire-server entry create -socketPath "$BS" -spiffeID spiffe://nuage/ns/app-bad/sa/app-bad -parentID "$BP" -selector "unix:uid:${MY_UID}" -dns "bad*name"

mkdir -p "$WORK/svid-all"
for i in $(seq 1 30); do
  spire-agent api fetch x509 -socketPath "$BA" -write "$WORK/svid-all" >/dev/null 2>&1 && break
  sleep 0.5
done
extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-a/sa/app-a" "$WORK/svid-a"
extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-b/sa/app-b" "$WORK/svid-b"
extract_svid_for "$WORK/svid-all" "spiffe://nuage/ns/app-no-cn/sa/app-no-cn" "$WORK/svid-no-cn"

SUBJ_A="$(openssl x509 -in "$WORK/svid-a/svid.pem" -noout -subject)"
SUBJ_B="$(openssl x509 -in "$WORK/svid-b/svid.pem" -noout -subject)"
SUBJ_NOCN="$(openssl x509 -in "$WORK/svid-no-cn/svid.pem" -noout -subject)"
echo "app-a subject: $SUBJ_A"
echo "app-b subject (dns 2 個): $SUBJ_B"
echo "app-no-cn subject (dns なし): $SUBJ_NOCN"
[[ "$SUBJ_A" == *"CN=app-a.app-a.pg.nuage.internal"* ]] || fail "app-a の CN に先頭 -dns が入っていない"
[[ "$SUBJ_B" == *"CN=app-b.app-b.pg.nuage.internal"* ]] || fail "app-b の CN に先頭 -dns が入っていない"
[[ "$SUBJ_NOCN" != *"CN="* ]] || fail "dns なしなのに CN が付いている"
pass "X.509-SVID の CN は entry の先頭 -dns (未指定時は CN なし)"

JWT_NO_ISS="$(fetch_jwt "$BA" "seaweedfs" "spiffe://nuage/ns/app-a/sa/app-a")"
PAYLOAD_NO_ISS="$(jwt_payload "$JWT_NO_ISS")"
echo "JWT payload (jwt_issuer 未設定): $PAYLOAD_NO_ISS"
echo "$PAYLOAD_NO_ISS" | jq -e 'has("iss") | not' >/dev/null || fail "jwt_issuer 未設定なのに iss がある"
pass "jwt_issuer 未設定時の JWT-SVID には iss クレームが無い"

# ===========================================================================
# 2. PostgreSQL 15.19: mTLS / 分離 / md5 共存 / CREATEROLE / 証明書更新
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
EOF
cat > "$WORK/pgdata/pg_hba.conf" <<'EOF'
local   all             postgres                                trust
hostssl all             +spiffe_apps    127.0.0.1/32            cert map=spiffe
host    all             all             127.0.0.1/32            md5
EOF
pg_ctl -D "$WORK/pgdata" -l "$WORK/pg.log" start >/dev/null

psql -w -h "$WORK/pgdata" -p 15432 -U postgres -v ON_ERROR_STOP=1 >/dev/null <<'SQL'
CREATE ROLE spiffe_apps NOLOGIN;
CREATE ROLE pechka LOGIN PASSWORD 'pechka-test-pass';
CREATE DATABASE pechka OWNER pechka;
CREATE ROLE app_a LOGIN IN ROLE spiffe_apps;
CREATE DATABASE app_a OWNER app_a;
REVOKE ALL ON DATABASE app_a FROM PUBLIC;
GRANT CONNECT ON DATABASE app_a TO app_a;
CREATE ROLE app_b LOGIN IN ROLE spiffe_apps;
CREATE DATABASE app_b OWNER app_b;
REVOKE ALL ON DATABASE app_b FROM PUBLIC;
GRANT CONNECT ON DATABASE app_b TO app_b;
CREATE ROLE provisioner LOGIN CREATEROLE PASSWORD 'prov-test-pass';
SQL

[[ "$(PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=disable" -Atc "SELECT current_user")" == "pechka" ]] || fail "pechka md5 disable"
[[ "$(PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=require" -Atc "SELECT current_user")" == "pechka" ]] || fail "pechka md5 require"
pass "既存 pechka の md5 接続 (sslmode=disable / require) が維持される"

[[ "$(psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT current_user")" == "app_a" ]] || fail "app_a mTLS"
pass "app_a が X.509-SVID mTLS (パスワードなし) で接続できる"

expect_fail "app-a 証明書で app_b 役へ接続" \
  psql -w "host=127.0.0.1 port=15432 user=app_b dbname=app_b sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "app_a 役で app_b DB へ接続" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_b sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "app-a 証明書で pechka 役へ接続 (パスワードなし)" \
  psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
expect_fail "CN なし X.509-SVID で app_a へ接続" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-no-cn/svid.pem sslkey=$WORK/svid-no-cn/svid.key" -Atc "SELECT 1"

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout "$WORK/certs/evil.key" -out "$WORK/certs/evil.crt" \
  -days 1 -subj "/CN=app-a.app-a.pg.nuage.internal" >/dev/null 2>&1
chmod 600 "$WORK/certs/evil.key"
expect_fail "別 CA の偽証明書 (同一 CN) で app_a へ接続" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/certs/evil.crt sslkey=$WORK/certs/evil.key" -Atc "SELECT 1"

# hostssl all all cert の罠
cp "$WORK/pgdata/pg_hba.conf" "$WORK/pgdata/pg_hba.conf.bak"
cat > "$WORK/pgdata/pg_hba.conf" <<'EOF'
local   all             postgres                                trust
hostssl all             all             127.0.0.1/32            cert map=spiffe
host    all             all             127.0.0.1/32            md5
EOF
pg_ctl -D "$WORK/pgdata" reload >/dev/null
expect_fail "hostssl all all cert 下での pechka sslmode=require" \
  env PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=require" -Atc "SELECT 1"
mv "$WORK/pgdata/pg_hba.conf.bak" "$WORK/pgdata/pg_hba.conf"
pg_ctl -D "$WORK/pgdata" reload >/dev/null

# PG15 CREATEROLE が pechka を改変できる問題
PGPASSWORD=prov-test-pass psql -w "host=127.0.0.1 port=15432 user=provisioner dbname=postgres sslmode=disable" -v ON_ERROR_STOP=1 -c "ALTER ROLE pechka NOLOGIN;" >/dev/null
expect_fail "PG15 CREATEROLE が pechka を NOLOGIN 化した後のログイン" \
  env PGPASSWORD=pechka-test-pass psql -w "host=127.0.0.1 port=15432 user=pechka dbname=pechka sslmode=disable" -Atc "SELECT 1"
psql -w -h "$WORK/pgdata" -p 15432 -U postgres -c "ALTER ROLE pechka LOGIN;" >/dev/null

# 期限切れ確認と更新後接続 (TTL 20s + backdate 10s = 30s)
echo "waiting 35s for X.509-SVID expiry and rotation..."
sleep 35
expect_fail "期限切れの古い X.509-SVID で app_a へ接続" \
  psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a/svid.pem sslkey=$WORK/svid-a/svid.key" -Atc "SELECT 1"
mkdir -p "$WORK/svid-all-new"
spire-agent api fetch x509 -socketPath "$BA" -write "$WORK/svid-all-new" >/dev/null
extract_svid_for "$WORK/svid-all-new" "spiffe://nuage/ns/app-a/sa/app-a" "$WORK/svid-a-new"
[[ "$(psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=$WORK/certs/server.crt sslcert=$WORK/svid-a-new/svid.pem sslkey=$WORK/svid-a-new/svid.key" -Atc "SELECT current_user")" == "app_a" ]] || fail "更新後 SVID での接続失敗"
pass "X.509-SVID 更新後に新しい証明書で接続できる"

# ===========================================================================
# 3. SeaweedFS 4.36: iss 欠落拒否 / jwt_issuer 有効時 STS / 分離 / 動的反映
# ===========================================================================
echo ""
echo "=== [3] SeaweedFS 4.36 ==="
start_spire "iss" 18681 18682 "http://127.0.0.1:18682" "1h"
IS="$WORK/spire-iss/server/run/api.sock"
IA="$WORK/spire-iss/agent/run/api.sock"
IP="spiffe://nuage/agent/iss"

for app in app-a app-b app-c; do
  spire-server entry create -socketPath "$IS" -spiffeID "spiffe://nuage/ns/${app}/sa/${app}" -parentID "$IP" -selector "unix:uid:${MY_UID}" >/dev/null
done
for i in $(seq 1 30); do
  spire-agent api fetch jwt -socketPath "$IA" -audience "seaweedfs" -spiffeID spiffe://nuage/ns/app-a/sa/app-a >/dev/null 2>&1 && break
  sleep 0.5
done
JWT_A="$(fetch_jwt "$IA" "seaweedfs" "spiffe://nuage/ns/app-a/sa/app-a")"
JWT_C="$(fetch_jwt "$IA" "seaweedfs" "spiffe://nuage/ns/app-c/sa/app-c")"
JWT_BAD_AUD="$(fetch_jwt "$IA" "other-service" "spiffe://nuage/ns/app-a/sa/app-a")"
echo "JWT payload (jwt_issuer 設定時): $(jwt_payload "$JWT_A")"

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
  python3 - "$WORK/iam.json" "$SIGN_KEY" "$include_c" <<'PY'
import sys, json
path, sign_key, include_c = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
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
with open(path, "w") as f:
    json.dump({
        "sts": {"tokenDuration": "15m", "maxSessionLength": "1h", "issuer": "seaweedfs-sts", "signingKey": sign_key},
        "providers": [{
            "name": "spire",
            "type": "oidc",
            "enabled": True,
            "config": {"issuer": "http://127.0.0.1:18682", "clientId": "seaweedfs", "jwksUri": "http://127.0.0.1:18682/keys"},
        }],
        "policies": policies,
        "roles": roles + [{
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
        }],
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

for b in pechka app-a app-b app-c; do
  AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret $S3 s3api create-bucket --bucket "$b" >/dev/null
done
echo "hls-public" > "$WORK/hls.txt"
echo "pechka-private" > "$WORK/pechka.txt"
echo "b-secret" > "$WORK/b.txt"
echo "a-data" > "$WORK/a.txt"
# 初回 volume 作成の遅延を避けるため、pechka/resources/hls/test.txt の書き込み完了まで待つ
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
pass "既存 s3.json (admin + anonymous) が動作する"

sts_call() {
  local role="$1" tok="$2"
  curl -sS -w "\nHTTP:%{http_code}" -X POST http://127.0.0.1:19000/ \
    -d "Action=AssumeRoleWithWebIdentity" -d "Version=2011-06-15" \
    -d "RoleArn=arn:aws:iam::role/${role}" -d "RoleSessionName=poc-session" \
    -d "WebIdentityToken=${tok}"
}

RESP_NO_ISS="$(sts_call Role_open_for_iss_check "$JWT_NO_ISS")"
echo "$RESP_NO_ISS" | grep -q "missing or invalid issuer claim" || fail "iss 欠落が想定通り拒否されなかった: $RESP_NO_ISS"
pass "拒否確認: jwt_issuer 未設定の JWT-SVID は STS で拒否される (missing or invalid issuer claim)"

RESP_NO_ISS_SCOPED="$(sts_call Role_app-a "$JWT_NO_ISS")"
echo "$RESP_NO_ISS_SCOPED" | grep -q "HTTP:403" || fail "iss 欠落が Role_app-a で拒否されなかった: $RESP_NO_ISS_SCOPED"
pass "拒否確認: jwt_issuer 未設定の JWT-SVID は Role_app-a でも拒否される (HTTP 403)"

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
pass "jwt_issuer 有効時の JWT-SVID で STS 一時鍵を取得できる"

run_a() { AWS_ACCESS_KEY_ID="$AK_A" AWS_SECRET_ACCESS_KEY="$SK_A" AWS_SESSION_TOKEN="$ST_A" $S3 "$@"; }
run_a s3api put-object --bucket app-a --key hello.txt --body "$WORK/a.txt" >/dev/null
run_a s3api get-object --bucket app-a --key hello.txt "$WORK/a-dl.txt" >/dev/null
[[ "$(cat "$WORK/a-dl.txt")" == "a-data" ]] || fail "app-a GET 内容不一致"
[[ "$(run_a s3api list-objects-v2 --bucket app-a --query 'Contents[].Key' --output text)" == "hello.txt" ]] || fail "app-a LIST 不一致"
run_a s3api delete-object --bucket app-a --key hello.txt >/dev/null
[[ "$(run_a s3api list-buckets --query 'Buckets[].Name' --output text)" == "app-a" ]] || fail "list-buckets に他バケットが漏れた"
pass "app-a は自分のバケットの PUT/GET/LIST/DELETE ができ、list-buckets には app-a のみ返る"

expect_fail "app-a -> app-b GET" run_a s3api get-object --bucket app-b --key secret.txt "$WORK/leak-b.txt"
expect_fail "app-a -> app-b PUT" run_a s3api put-object --bucket app-b --key pwn.txt --body "$WORK/a.txt"
expect_fail "app-a -> app-b LIST" run_a s3api list-objects-v2 --bucket app-b
expect_fail "app-a -> pechka/private GET" run_a s3api get-object --bucket pechka --key private/secret.txt "$WORK/leak-p.txt"
expect_fail "app-a -> pechka/resources/hls GET (認証済み)" run_a s3api get-object --bucket pechka --key resources/hls/test.txt "$WORK/leak-h.txt"
expect_fail "app-a -> pechka PUT" run_a s3api put-object --bucket pechka --key pwn.txt --body "$WORK/a.txt"
expect_fail "app-a -> pechka LIST" run_a s3api list-objects-v2 --bucket pechka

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

# -iam.readOnly=false の CreateRole 非実装確認
TRUST_DOC='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Federated":"spire"},"Action":"sts:AssumeRoleWithWebIdentity","Condition":{"StringEquals":{"oidc:sub":"spiffe://nuage/ns/app-d/sa/app-d"}}}]}'
expect_fail "weed s3 (-iam.readOnly=false) の IAM CreateRole API" \
  env AWS_ACCESS_KEY_ID=test-admin-key AWS_SECRET_ACCESS_KEY=test-admin-secret \
  $S3 iam create-role --role-name Role_app-d --assume-role-policy-document "$TRUST_DOC"

echo ""
echo "=== すべての検証項目が完了した ==="
