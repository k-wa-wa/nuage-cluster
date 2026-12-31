---
status: proposed
---

# SPIRE の ID による PostgreSQL 15 / SeaweedFS 4.36 接続検証

## 1. 背景と検証環境

将来作成予定の `nuage-apps` において、アプリごとにパスワードや固定の鍵を配らず SPIRE の ID で PostgreSQL と SeaweedFS (S3) へ接続できるかを、本番へ一切触れずにローカルの一時プロセスだけで検証した。

検証は `nix/flake.lock`（nixpkgs rev `6d663c0533ff269008fb84e45930151e37c99db9`）のパッケージを使って行った。

| コンポーネント | 検証版 | 本番との差分 |
| :-- | :-- | :-- |
| PostgreSQL | `15.19` | 本番 (`nix/hosts/postgres-cluster/patroni.nix`) と同一 (`pkgs.postgresql_15`) |
| SeaweedFS | `4.36` (`d0b90d2`) | 本番 (`nix/hosts/swfs-cluster/swfs.nix`) と同一 (`pkgs.seaweedfs`) |
| SPIRE (`spire-server` / `spire-agent` / `oidc-discovery-provider`) | `1.15.1` | 本番 (`manifests/apps/spire/base/kustomization.yaml`) は `helm-charts-hardened` `spire` `0.31.0` (`appVersion: 1.16.0`) |
| `awscli2` | `2.34.24` | 試験クライアント |
| `openssl` | `3.6.4` | 試験用サーバ証明書・偽証明書生成・証明書確認 |
| `python3` | `3.13.15` | 比較用モック OIDC サーバー・JWT/STS 解析 |

再現スクリプトは [verify.sh](./verify.sh) である。`nix/` 配下や CI の `flake-check` (`.github/workflows/nix-check.yaml`) は変更しておらず、CI は重くならない。

```bash
bash docs/decisions/2027-01-01-spire-datastore-auth/verify.sh
```

`verify.sh` は `nix build --no-link --print-out-paths` で上記パッケージ（`python3` を含む）をストアへ実体化して `PATH` 先頭に置く。`127.0.0.1` の一時ポートと `mktemp -d` の一時ディレクトリだけを使い、終了時に全プロセスと鍵を削除する。実行時は 1 分 25 秒・終了コード 0 で全項目が通過した。

## 2. 結果サマリー

| 領域 | 確認項目 | 判定 | 要点 |
| :-- | :-- | :-- | :-- |
| Postgres | X.509-SVID mTLS 接続と CN の決まり方 | できた | `spire-server entry create -dns` の先頭の値が `Subject CN` に入る（アンダースコア可、未指定時は CN なし）。`pg_ident.conf` で役へ写像してパスワード無しで接続できた |
| Postgres | アプリ A からアプリ B / `pechka` / `postgres` の役・DB への遮断 | 条件つき | `hostssl all +spiffe_apps` だと `PUBLIC` に `CONNECT` が残る `pechka` DB 等へ接続できてしまう。`hostssl sameuser +spiffe_apps ... cert map=spiffe` と `host all +spiffe_apps ... reject` にすれば役・DB とも拒否できた |
| Postgres | 別の役を名乗れないか（なりすまし耐性） | 条件つき | 呼び出し元は Workload API から DNS/CN を指定できないが、`className: nuage` は誰でも書ける値で権限の境界ではない。`ClusterSPIFFEID`・`ClusterStaticEntry` を禁じ配布先 namespace を絞った専用 `AppProject` と、`dnsNameTemplates` に Pod が変更可能なラベル等を使わないことが前提である |
| Postgres | 短期証明書の更新後の接続（`psql`） | できた | 期限切れの証明書は拒否され、再取得した証明書で新規接続が成功した |
| Postgres | Node `pg` / Go `pgx` での証明書更新 | できた（手動実測） | `pg` `8.23.1` は `ssl` の `cert` / `key` を getter にすれば同一 `Pool` のまま更新された。`pgx` `v5.14.1` は `GetClientCertificate` と `HealthCheckPeriod` の設定で同一 `pgxpool` のまま更新された（`verify.sh` 外で手動実測） |
| Postgres | 既存 `pechka` (`md5`) との共存 | 条件つき | `hostssl sameuser +spiffe_apps ... cert map=spiffe` のように対象ロールを絞れば `sslmode=disable` / `require` 両方が維持される。`hostssl all all ... cert` にすると `pechka` の `sslmode=require` が壊れる |
| SeaweedFS | JWT-SVID の STS 交換と `sub` によるバケット制限 | 条件つき | 本番の `spire` チャート `0.31.0` にはすでに `"jwt_issuer": "https://oidc-discovery.nuage"` がある。`iam.json` の `issuer` をその値に合わせ、`jwksUri` を明示し、各ロールに `Principal.Federated` と `oidc:sub` を含む `trustPolicy` を書けば動作した |
| SeaweedFS | アプリ A からアプリ B / `pechka` の読み書き・一覧遮断 | できた | GET / PUT / LIST はすべて `AccessDenied`。`pechka/resources/hls/*` も認証済み `app-a` からは `AccessDenied`。`ListBuckets` は `app-a` のみ返した |
| SeaweedFS | 既存 `s3.json` (`admin` + `anonymous`) との共存 | できた | `admin` 操作と `anonymous` の `pechka/resources/hls/*` (HTTP 200) / `pechka/private/*` (HTTP 403) / `app-b/secret.txt` (HTTP 403) は維持された |
| SeaweedFS | 動的追加 / 再起動の要否 | できない（再起動要） | `iam.json` 書き換えや `SIGHUP` では反映されない。`-iam.readOnly=false` でも `CreateRole` / `AttachRolePolicy` は `NotImplemented`。アプリ追加ごとに `swfs-s3` の再起動が要る（`sops.templates` へ `restartUnits` 追加が必要） |
| 払い出し | PG15 `CREATEROLE` で `pechka` を守れるか | できない | PG 15.19 の `CREATEROLE` は `ALTER ROLE pechka NOLOGIN;` もパスワード変更も実行できてしまった |
| 払い出し | operator なしで足りるか（冪等スクリプト） | できた | PG 役・DB 作成と SeaweedFS バケット作成の最小冪等スクリプトを `verify.sh` で 2 回実行してエラーなしで完了した。IAM ロール追加は `iam.json` 生成＋`swfs-s3` 再起動で完結する |

## 3. 詳細と根拠

### 3.1. SPIRE 1.15.1 の X.509-SVID と JWT-SVID

#### CN の決まり方（`verify.sh` で実測）

`spire-server entry create` で `-dns` の与え方を変え、`openssl x509 -noout -subject -ext subjectAltName` で確認した。

- `-dns "app_u"`（アンダースコア含む）→ `subject=C=US, O=SPIRE, CN=app_u`
- `-dns "app-a.app-a.pg.nuage.internal"`（FQDN）→ `subject=C=US, O=SPIRE, CN=app-a.app-a.pg.nuage.internal`
- `-dns "app-b.app-b.pg.nuage.internal" -dns "second.example"`（複数）→ `subject=C=US, O=SPIRE, CN=app-b.app-b.pg.nuage.internal`（先頭のみ CN に入る）
- `-dns` 未指定 → `subject=C=US, O=SPIRE`（CN 自体が存在しない）
- `-dns "bad*name"` → entry 作成時に拒否（rc=1）:
  `Failed to create the following entry (code: InvalidArgument, msg: "failed to convert entry: invalid DNS name: wildcard must be first label")`

#### JWT-SVID の `iss` クレームと本番チャートの設定

- ローカルで `jwt_issuer` 未設定時の payload:
  `{"aud": ["seaweedfs"], "exp": 1798740416, "iat": 1798740116, "sub": "spiffe://nuage/ns/app-a/sa/app-a"}`
  （`iss` クレームが無い）
- 一方、現行の `manifests/apps/spire/base/values.yaml` のまま `kustomize build --enable-helm manifests/apps/spire/base`（`spire` チャート `0.31.0`）を描画すると、`spire-server` と `oidc-discovery-provider` の両方にすでに以下が出力される。
  ```json
  "jwt_issuer": "https://oidc-discovery.nuage"
  ```
  `oidc-discovery-provider` の `domains` にも `oidc-discovery.nuage` と `spire-oidc.wpcapp.net` がすでに含まれている。
- したがって、本番では `manifests/apps/spire/base/values.yaml` の `jwtIssuer` 変更も `spire-server` の再作成も不要である。SeaweedFS の `iam.json` 側で `issuer` を `"https://oidc-discovery.nuage"` に合わせればよい。
- `verify.sh` でも同じ `"https://oidc-discovery.nuage"` を `jwt_issuer` と `iam.json` の `issuer` に設定して検証した。
  `{"aud": ["seaweedfs"], "exp": 1798740457, "iat": 1798740157, "iss": "https://oidc-discovery.nuage", "sub": "spiffe://nuage/ns/app-a/sa/app-a"}`

### 3.2. PostgreSQL 15.19

`postgresql.conf` で `ssl = on` と `ssl_ca_file`（SPIRE バンドル CA）を有効化し、`pg_hba.conf` と `pg_ident.conf` を以下のように構成した。

```text
# pg_hba.conf
local   all             postgres                                trust
hostssl sameuser        +spiffe_apps    127.0.0.1/32            cert map=spiffe
host    all             +spiffe_apps    127.0.0.1/32            reject
host    all             all             127.0.0.1/32            md5

# pg_ident.conf
spiffe      /^app-a\.app-a\.pg\.nuage\.internal$             app_a
spiffe      /^app-b\.app-b\.pg\.nuage\.internal$             app_b
spiffe      /^app-rot\.app-rot\.pg\.nuage\.internal$         app_rot
```

各アプリの DB は `REVOKE ALL ON DATABASE <db> FROM PUBLIC; GRANT CONNECT ON DATABASE <db> TO <role>;` とした。`host all +spiffe_apps 127.0.0.1/32 reject` を `md5` 行の前に置くことで、自分の DB 以外や非 TLS の接続が `md5` へフォールスルーしないようにした。

#### 確認結果（`verify.sh` の出力要点）

1. **X.509-SVID でのパスワード無し接続: できた**
   - `app_a` が `hostssl sameuser` + X.509-SVID mTLS（パスワードなし）で `app_a` DB へ接続成功。
   - 単独の短い DNS 名ではなく `<sa>.<ns>.pg.nuage.internal` 形式にして `pg_ident.conf` で写像する方が、名前空間を跨ぐ衝突を防げる。
2. **他アプリ・既存 DB の遮断: 条件つき（`sameuser` + `reject` が必須）**
   - `hostssl all +spiffe_apps` のままでは、`PUBLIC` に `CONNECT` 権限が残る `pechka` DB へ `app_a` が `app_a|pechka` として接続できてしまうことを確認した（`PUBLIC CONNECT` 剥奪済みの `app_b` DB は `permission denied for database "app_b"` で拒否）。
   - `hostssl sameuser +spiffe_apps` + `host all +spiffe_apps reject` にすると、以下がすべて期待どおり拒否された（`expect_fail` でエラー文を照合、分離試験の SVID は TTL `120s`）。
     - `app-a` の証明書で `app_b` 役へ接続 (rc=2): `FATAL: certificate authentication failed for user "app_b"`
     - `app_a` 役で `app_b` DB へ接続 (rc=2): `FATAL: pg_hba.conf rejects connection for host "127.0.0.1", user "app_a", database "app_b", SSL encryption`
     - `app_a` 役で `pechka` DB へ接続 (rc=2): `FATAL: pg_hba.conf rejects connection for host "127.0.0.1", user "app_a", database "pechka", SSL encryption`
     - `app_a` 役で `postgres` DB へ接続 (rc=2): `FATAL: pg_hba.conf rejects connection for host "127.0.0.1", user "app_a", database "postgres", SSL encryption`
     - `app-a` の証明書で `pechka` 役へ接続（パスワードなし）(rc=2): `fe_sendauth: no password supplied`
     - CN なしの X.509-SVID で `app_a` へ接続 (rc=2): `FATAL: certificate authentication failed for user "app_a"`
     - 別 CA で自己署名した偽証明書（同一 CN=`app-a.app-a.pg.nuage.internal`）(rc=2): `SSL error: tlsv1 alert unknown ca`
3. **別役なりすましの穴: 条件つき**
   - Workload API の呼び出し元は自分で `-dns` / CN を指定できない。
   - ただし、本番の `manifests/apps/spire/base/values.yaml` の `controllerManager.className: nuage` / `watchClassless: false` は **誰でも書ける値であり、権限の境界ではない**。
   - 現状の `manifests/apps/multi-repo-deploy.yaml` はアプリの各リポジトリを `project: default` で自動同期しており、リポジトリ内の `AppProject` 宣言は `manifests/apps/preview-project.yaml` だけである（`default` を絞る宣言はリポジトリに無い）。
   - `nuage-apps` を同じ `project: default` で載せると、`nuage-apps` へマージできる人は `className: nuage` と `dnsNameTemplates: ["app-b.app-b.pg.nuage.internal"]` の `ClusterSPIFFEID` を置いて `app_b` の役を取れる。`spiffeIDTemplate` も書けるため、SeaweedFS の `oidc:sub` も同様に破られる。
   - したがって、アプリ側のリポジトリには **`ClusterSPIFFEID`・`ClusterStaticEntry` を禁じ、配布先の namespace を絞った専用 `AppProject`** を割り当てる必要がある。
   - さらに、`nuage-cluster` 側の `ClusterSPIFFEID` でも、`dnsNameTemplates` に **Pod 作成者が書き換えられるフィールド**（`.PodMeta.Labels` や `.PodMeta.Annotations` 等）を使わず、`.PodMeta.Namespace` と `.PodSpec.ServiceAccountName`、または `namespaceSelector` で閉じた固定文字列だけを使う必要がある。
   - 本番 `helm-charts-hardened` `spire` `0.31.0` の `spire-controller-manager` で `dnsNameTemplates` の配列順がそのまま entry の `dnsNames` 順になるかは、本番反映前に確認する。
4. **証明書の更新（`psql` は `verify.sh`、Node `pg` / Go `pgx` は手動実測）: できた**
   - `verify.sh` では更新確認専用の `app_rot`（`x509SVIDTTL 20`、SPIRE の `notBefore` 10 秒前倒しにより有効期間 30 秒）を 35 秒待って確認した。
     - 期限切れの古い証明書 (rc=2): `SSL error: ssl/tls alert certificate expired`
     - `spire-agent api fetch x509` で取り直した新しい証明書: `app_rot` として接続成功。
   - **Node `pg` (`8.23.1`、手動実測)**: 外部 npm 依存を `verify.sh` に持ち込まないため、一時ディレクトリ上の PostgreSQL `15.19`（`sslinfo` 拡張の `ssl_client_dn()`）で実測した。`ssl` オブジェクトの `cert` / `key` を getter にし、`idleTimeoutMillis: 100` で証明書を `one` → `two` へ差し替えた後 300ms 待ってクエリすると、**同じ `Pool` のまま** `/CN=one` → `/CN=two` となった。プール再生成は不要である。
     - ただし `connectionString` に `sslmode=...` を含めると `ssl` オブジェクトが上書きされるため、接続パラメータは個別フィールドで渡す。
   - **Go `pgx` (`v5.14.1`、`pgxpool`、手動実測)**: 同じローカル PostgreSQL `15.19` で、`tls.Config.GetClientCertificate` コールバックから毎回 `tls.LoadX509KeyPair` する構成を実測した。
     - `MaxConnIdleTime: 100 * time.Millisecond` だけ（既定 `HealthCheckPeriod` = `1m`）では、300ms 待機後も既存接続を再利用し `/CN=one` のままであった。
     - `HealthCheckPeriod: 50 * time.Millisecond` を設定して 300ms 待機すると、**同じ `pgxpool` のまま** `/CN=one` → `/CN=two` となった。実運用では `MaxConnLifetime` / `MaxConnIdleTime` に加えて `HealthCheckPeriod` も短く保つ必要がある。
5. **既存 `pechka` (`md5`) との共存: 条件つき**
   - `hostssl sameuser +spiffe_apps 127.0.0.1/32 cert map=spiffe` と `host all +spiffe_apps 127.0.0.1/32 reject` を `md5` 行の前に置くと、`pechka` の `sslmode=disable` と `sslmode=require` の両方が維持された。
   - 一方 `hostssl all all 127.0.0.1/32 cert map=spiffe` にした場合、`pechka` の `sslmode=require` が拒否された (rc=2): `FATAL: connection requires a valid client certificate`。対象ロールを `+spiffe_apps` のように限定することが必須である。
   - なお `nix/hosts/postgres-cluster/haproxy.nix` は `mode tcp` 素通しのため、mTLS 証明書はそのまま `pg-cluster-*:5432` に届く。

### 3.3. SeaweedFS 4.36 (S3)

`weed s3` に `-config=s3.json`（本番と同じ `admin` と `anonymous`）と `-iam=true -iam.config=iam.json -iam.readOnly=true` を同時に渡して検証した。以下はすべて `verify.sh` で再現できる。

#### 判明した必須条件（`iss` と `trustPolicy`）

1. **`iss` の無い JWT-SVID は拒否される**
   - `Principal.Federated: "*"` のロールへ `jwt_issuer` 未設定の SPIRE JWT-SVID を渡すと HTTP 403 で拒否された:
     `failed to validate web identity token: web identity token must be a valid JWT token: missing or invalid issuer claim`
   - 比較対照として同じ ES256 署名のモック OIDC サーバーで `iss` の有無だけを変えたところ、`iss` ありは HTTP 200、`iss` なしは同一エラーで HTTP 403 であった。
   - 本番の `spire` チャート `0.31.0` はすでに `"jwt_issuer": "https://oidc-discovery.nuage"` を設定しているため、SPIRE 側の変更は要らない。
2. **`iam.json` の設定要件と `trustPolicy`**
   - `providers[0].config` に `issuer: "https://oidc-discovery.nuage"`、`clientId`、`jwksUri`（本番では `"https://spire-oidc.wpcapp.net/keys"`）を指定する。`jwksUri` の明示により `/keys` のみで完結し、`/.well-known/openid-configuration` は不要であった（本番 `manifests/apps/spire/base/ingress-oidc.yaml` は `/keys` を Exact 公開済み）。
   - `roleMapping` だけでは `trust policy validation failed: role has no trust policy` (HTTP 403) となり動作しない。各ロールに以下の `trustPolicy` が必要である。
     - `Principal.Federated`: `providers[].name`（例: `"spire"`。issuer URL 指定は `trust policy denies web identity assumption` で拒否された）
     - `Condition.StringEquals`: `{"oidc:sub": "spiffe://nuage/ns/<ns>/sa/<sa>"}`（素の `"sub"` 指定は `trust policy denies web identity assumption` で拒否された）
   - `RoleSessionName` は 2〜64 文字が必要である（1 文字だと `RoleSessionName must be between 2 and 64 characters`）。
   - 発行された STS 一時クレデンシャルの寿命は、`sts.tokenDuration` (`15m`) ではなく元 JWT-SVID の `exp`（`5m`）に合わせて自動短縮された（`STS expiration <= JWT exp`）。

#### 確認結果（`verify.sh` の出力要点）

1. **STS 交換: 条件つきでできた**
   - `Role_app-a` + `app-a` JWT (`iss=https://oidc-discovery.nuage`): HTTP 200（`AccessKeyId` / `SecretAccessKey` / `SessionToken` 取得）
   - `Role_app-a` + 誤った `aud` (`other-service`): HTTP 400 (`invalid token audience: token audience matches none of the configured client IDs`)
   - `Role_app-b` + `app-a` JWT: HTTP 403 (`trust policy validation failed: trust policy denies web identity assumption`)
2. **バケット分離: できた（拒否確認済み）**
   - `app-a` 一時鍵で `s3://app-a` の PUT / GET / LIST / DELETE はすべて成功。
   - `app-a` 一時鍵の `list-buckets` は `app-a` のみを返した。
   - `app-a -> app-b` GET / PUT / LIST (すべて rc=254): `AccessDenied`
   - `app-a -> pechka/private/secret.txt` GET (rc=254): `AccessDenied`
   - `app-a -> pechka/resources/hls/test.txt` GET（認証済み）(rc=254): `AccessDenied`（ロールポリシーが優先され、`anonymous` の許可は引き継がれない）
   - `app-a -> pechka` PUT / LIST (すべて rc=254): `AccessDenied`
3. **既存 `s3.json` 共存: できた**
   - `admin` によるバケット作成・オブジェクト操作は従来通り動作した。
   - 無認証リクエストは `pechka/resources/hls/test.txt` が HTTP 200、`pechka/private/secret.txt` が HTTP 403、`app-b/secret.txt` が HTTP 403 であった。
4. **動的反映 / 再起動の要否: ファイルのみ・再起動必須**
   - `iam.json` に `Role_app-c` を追記して再起動なし → HTTP 403 (`role not found: Role_app-c`)
   - `weed s3` へ `SIGHUP` 送信後 → HTTP 403 (`role not found: Role_app-c`)
   - `weed s3` 再起動後 → HTTP 200
   - `-iam.readOnly=false` で起動した場合も、`aws iam create-policy` は成功した一方、`aws iam create-role` と `aws iam attach-role-policy` は `NotImplemented` (rc=254) であった。
   - したがって SeaweedFS 4.36 では、アプリごとに `iam.json` へロールを追加して `swfs-s3` を再起動する必要がある。

### 3.4. 払い出しと PG15 `CREATEROLE`

- **PG 15.19 の `CREATEROLE` は危険である（`verify.sh` で実測）**
  - `provisioner`（`LOGIN CREATEROLE`、非スーパーユーザー）が `ALTER ROLE pechka NOLOGIN;` を実行でき、`pechka` のログインが拒否された (rc=2): `FATAL: role "pechka" is not permitted to log in`。
  - `ALTER ROLE pechka PASSWORD 'hijacked';` も成功し、`pechka` の旧パスワードログインが拒否された (rc=2): `FATAL: password authentication failed for user "pechka"`。
  - PG 15 では `CREATEROLE` 付きの払い出し役をアプリや共有 namespace に置いてはいけない。
- **冪等払い出しと operator なしで足りるかの見立て**
  - 足りる。`verify.sh` で、PG 役・DB 作成（`pg_roles` / `pg_database` の `WHERE NOT EXISTS` + `\gexec` + `REVOKE ALL ... FROM PUBLIC`）と SeaweedFS バケット作成（`s3api head-bucket` で無ければ `create-bucket`）をそれぞれ 2 回連続で実行し、エラーなしで完了することを確認した。
  - `nuage-apps` にフォルダを 1 つ足す構成であれば、宣言と反映は次の 3 点の短いスクリプト・既存 GitOps 経路で完結する。
    1. **SPIRE**: `manifests/apps/spire/base/` に `ClusterSPIFFEID`（`dnsNameTemplates` に `<sa>.<ns>.pg.nuage.internal`、`jwtTtl: "5m"`）を追加し、Argo CD が同期する。
    2. **PostgreSQL**: `nix/hosts/postgres-cluster/` の宣言リスト（アプリ名）から `pg_ident.conf` を生成し、同じリストを回して不足している役 (`IN ROLE spiffe_apps`)・DB・`REVOKE ALL ... FROM PUBLIC` を冪等に実行する oneshot systemd サービス（ローカル unix socket 経由）を置く。強い権限を k8s 側に一切置かずに済む。
    3. **SeaweedFS**: `nix/hosts/swfs-cluster/` の宣言リストから `iam.json` の sops テンプレートを生成し、`restartUnits = [ "swfs-s3.service" ];` を付ける（現行 `swfs.nix` の `sops.templates` には `restartUnits` が無いため、中身だけ変わっても `ExecStart` が同じだと `autoUpgrade` で `swfs-s3` が再起動しない）。`autoUpgrade` の時刻が 10 分ずつずれているため 1 台ずつ再起動される。バケット作成は同じリストを読む基盤側の冪等スクリプトで実行し、アプリ namespace には admin 鍵を置かない。

## 4. 結論と本番導入時の変更対象

SPIRE の ID による PostgreSQL 15・SeaweedFS 4.36 の分離接続は、**条件つきで成り立つ**。必要な前提は次の 3 点である。

1. PostgreSQL の `pg_hba.conf` で `hostssl sameuser +spiffe_apps ... cert map=spiffe` と `host all +spiffe_apps ... reject` を `md5` の前に置き、`pechka` の `md5` 接続維持と `pechka` / `postgres` DB への遮断を両立すること。
2. SeaweedFS の `iam.json` で `issuer` を本番既存の `"https://oidc-discovery.nuage"`、`jwksUri` を `"https://spire-oidc.wpcapp.net/keys"` に合わせ、各ロールに `Principal.Federated` と `oidc:sub` を含む `trustPolicy` を書くこと（`spire-server` の変更は不要）。
3. アプリの namespace に PG15 の `CREATEROLE` や SeaweedFS の `admin` 鍵を置かず、払い出しは基盤側（NixOS / 基盤 Job）で宣言的に行うこと。
4. アプリ側のリポジトリ（`nuage-apps` 等）を Argo CD へ載せる際は、`project: default` を使わず、`ClusterSPIFFEID`・`ClusterStaticEntry` の作成を禁じて配布先 namespace を絞った専用 `AppProject` を割り当てること。

### 本番へ入れるときに変えるファイル

| ファイル | 変更内容 |
| :-- | :-- |
| `manifests/apps/multi-repo-deploy.yaml`・専用 `AppProject` | アプリリポジトリを `project: default` から切り離し、`ClusterSPIFFEID`・`ClusterStaticEntry` を禁じて配布先 namespace を絞った専用 `AppProject` を割り当てる |
| `manifests/apps/spire/base/cluster-spiffe-id-<app>.yaml` | アプリごとに `ClusterSPIFFEID`（`dnsNameTemplates: ["{{ .PodSpec.ServiceAccountName }}.{{ .PodMeta.Namespace }}.pg.nuage.internal"]` 等、Pod が改変不能なフィールドのみ）を追加する（`manifests/apps/spire/base/values.yaml` の変更は不要） |
| `nix/hosts/postgres-cluster/patroni.nix` | `ssl = on`、`ssl_cert_file`、`ssl_key_file`、`ssl_ca_file`（SPIRE ルート CA）、`pg_ident.conf`、`hostssl sameuser +spiffe_apps ... cert map=spiffe`、`host all +spiffe_apps ... reject` を追加する（既存クラスタのため DCS 側の `pg_hba` 反映手順が必要。`bootstrap.pg_hba` の変更だけでは既存クラスタに反映されない） |
| `nix/hosts/postgres-cluster/`（払い出しユニット） | 宣言リストから不足する役・DB だけを作るローカル冪等 oneshot サービスを追加する |
| `nix/hosts/postgres-cluster/`（サーバ証明書） | PostgreSQL サーバ用 TLS 証明書と秘密鍵を配置する（`verify-ca` / `verify-full` 用） |
| `nix/hosts/swfs-cluster/swfs.nix` | `sops` に STS `signingKey` を追加し、`iam.json` の sops テンプレート（`restartUnits = [ "swfs-s3.service" ];` 付き）を生成して `weed s3` に `-iam=true -iam.config=... -iam.readOnly=true` を渡す |
| `nix/hosts/swfs-cluster/secrets.yaml` | STS `signingKey` を人間が SOPS で追加する |

### `pechka` への影響と再起動の有無

| 対象 | `pechka` への影響 | 再起動の要否 |
| :-- | :-- | :-- |
| `spire-server` | 変更なし（既存の `jwt_issuer: https://oidc-discovery.nuage` をそのまま使う） | 不要 |
| `pg-cluster-{1,2,3}` | `pg_hba.conf` を `hostssl sameuser +spiffe_apps ... cert map=spiffe` + `host all +spiffe_apps ... reject` にすれば、`pechka` の `md5` 接続（`disable` / `require`）は変わらず、`app_*` から `pechka` DB へも入れない | PG 15.19 の `ssl`・`ssl_cert_file`・`ssl_key_file`・`ssl_ca_file` は `context = sighup` のため、PostgreSQL 自体は `reload` で反映され再起動不要である（ローカル実測で `pg_postmaster_start_time()` 不変のまま `sslmode=require` 到達を確認）。ただし、`nix/hosts/postgres-cluster/patroni.nix` の `settings`（`postgresql.pg_ident` 等）を変更すると、`patroni.service` の起動スクリプト（`unit-script-patroni-start`）のストアパスが変わって `patroni.service` が再起動し、Patroni 終了時に PostgreSQL も止まる。アプリ追加ごとの再起動を避けるには、DCS の動的設定か、`patroni.settings` 外の別ファイル（`ident_file` 等）＋ `reload` に分ける必要がある。`settings` に書くなら、初回もアプリ追加ごとも再起動（`pechka` 接続断）が起きる |
| `swfs-cluster-{1,2,3}` | `s3.json` の `admin` / `anonymous` の挙動は変わらない | 初回の `-iam.config` 有効化および**アプリ追加ごと**に `swfs-s3` の再起動が必要（`sops.templates` の `restartUnits` で 1 台ずつ再起動させる） |

### 残っている未確認事項（本番導入前に確かめること）

- 稼働中の Argo CD における `default` `AppProject` の実際の許可範囲（リポジトリに制限宣言は無いが、クラスタ側の実設定は未確認）。
- 本番 `helm-charts-hardened` `spire` `0.31.0` の `spire-controller-manager` で `dnsNameTemplates` の配列順が `entry` の `dnsNames` 順と一致することの確認。
- 既存クラスタの Patroni で `ssl = on`・`pg_ident.conf`・`pg_hba.conf` をスイッチオーバー併用で反映する手順の確認。
- 本番の `swfs-cluster`（3 台構成）から `https://spire-oidc.wpcapp.net/keys` への到達性と、ローリング再起動時の実際の挙動確認。
