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

再現スクリプトは [verify.sh](./verify.sh) である。`nix/` 配下や CI の `flake-check` (`.github/workflows/nix-check.yaml`) は変更しておらず、CI は重くならない。

```bash
bash docs/decisions/2027-01-01-spire-datastore-auth/verify.sh
```

スクリプトは `127.0.0.1` の一時ポートと `mktemp -d` の一時ディレクトリだけを使い、終了時に全プロセスと鍵を削除する。実行時は 1 分 21 秒・終了コード 0 で全項目が通過した。

## 2. 結果サマリー

| 領域 | 確認項目 | 判定 | 要点 |
| :-- | :-- | :-- | :-- |
| Postgres | X.509-SVID mTLS 接続と CN の決まり方 | できた | `spire-server entry create -dns` の先頭の値が `Subject CN` に入る（未指定時は CN なし）。`pg_ident.conf` で役へ写像してパスワード無しで接続できた |
| Postgres | アプリ A からアプリ B の役・DB への遮断 | できた | 証明書認証 (`certificate authentication failed`) と `CONNECT` 権限 (`permission denied for database`) の双方で拒否された |
| Postgres | 別の役を名乗れないか（なりすまし耐性） | 条件つき | 呼び出し元は Workload API から DNS/CN を指定できないが、`ClusterSPIFFEID` の `dnsNameTemplates` に Pod が変更可能なラベル等を使わないことが前提である |
| Postgres | 短期証明書の更新後の接続・Node `pg` / Go `pgx` での扱い | できた | 期限切れの証明書は拒否され、再取得した証明書で新規接続が成功した。Node `pg` はプール再生成、Go `pgx` は `GetClientCertificate` が必要である |
| Postgres | 既存 `pechka` (`md5`) との共存 | 条件つき | `hostssl all +spiffe_apps ... cert map=spiffe` のように対象ロールを絞れば `sslmode=disable` / `require` 両方が維持される。`hostssl all all ... cert` にすると `pechka` の `sslmode=require` が壊れる |
| SeaweedFS | JWT-SVID の STS 交換と `sub` によるバケット制限 | 条件つき | 既定の SPIRE JWT-SVID には `iss` が無く、SeaweedFS 4.36 の STS は HTTP 403 で拒否する。`spire-server` に `jwt_issuer` を設定し、`trustPolicy` に `Principal.Federated` と `oidc:sub` を書けば動作した |
| SeaweedFS | アプリ A からアプリ B / `pechka` の読み書き・一覧遮断 | できた | GET / PUT / LIST はすべて `AccessDenied`。`pechka/resources/hls/*` も認証済み `app-a` からは `AccessDenied`。`ListBuckets` は `app-a` のみ返した |
| SeaweedFS | 既存 `s3.json` (`admin` + `anonymous`) との共存 | できた | `admin` 操作と `anonymous` の `pechka/resources/hls/*` (HTTP 200) / `pechka/private/*` (HTTP 403) は維持された |
| SeaweedFS | 動的追加 / 再起動の要否 | できない（再起動要） | `iam.json` 書き換えや `SIGHUP` では反映されない。`-iam.readOnly=false` でも `CreateRole` / `AttachRolePolicy` は `NotImplemented`。アプリ追加ごとに `swfs-s3` の再起動が要る（3 台を 1 台ずつローリングなら無停止） |
| 払い出し | PG15 `CREATEROLE` で `pechka` を守れるか | できない | PG 15.19 の `CREATEROLE` は `ALTER ROLE pechka NOLOGIN;` もパスワード変更も実行できてしまった |
| 払い出し | operator なしで足りるか | できた（見立て） | 基盤側の宣言（`nix/hosts/` と `manifests/apps/spire/base/`）と短い冪等スクリプト、Argo CD の組み合わせで足りる |

## 3. 詳細と根拠

### 3.1. SPIRE 1.15.1 の X.509-SVID と JWT-SVID

#### CN の決まり方（実測）

`spire-server entry create` で `-dns` の与え方を変え、`openssl x509 -noout -subject -ext subjectAltName` で確認した。

- `-dns "app_a"`（アンダースコア含む）→ `subject=C=US, O=SPIRE, CN=app_a`、SAN: `DNS:app_a, URI:spiffe://nuage/ns/app-a/sa/app-a`
- `-dns "app-a.app-a.pg.nuage.internal"`（FQDN）→ `subject=C=US, O=SPIRE, CN=app-a.app-a.pg.nuage.internal`
- `-dns "app-b.app-b.pg.nuage.internal" -dns "second.example"`（複数）→ `subject=C=US, O=SPIRE, CN=app-b.app-b.pg.nuage.internal`（先頭のみ CN に入り、SAN には両方入る）
- `-dns` 未指定 → `subject=C=US, O=SPIRE`（CN 自体が存在しない）
- `-dns "bad*name"` → entry 作成時に拒否（rc=1）:
  `Failed to create the following entry (code: InvalidArgument, msg: "failed to convert entry: invalid DNS name: wildcard must be first label")`

#### JWT-SVID の `iss` クレーム（実測）

- `jwt_issuer` 未設定時:
  `{"aud": ["seaweedfs"], "exp": 1798739358, "iat": 1798739058, "sub": "spiffe://nuage/ns/app-a/sa/app-a"}`
  （`iss` クレームが存在しない）
- `server { jwt_issuer = "http://127.0.0.1:18682" }` 設定時:
  `{"aud": ["seaweedfs"], "exp": 1798739868, "iat": 1798739568, "iss": "http://127.0.0.1:18682", "sub": "spiffe://nuage/ns/app-a/sa/app-a"}`

### 3.2. PostgreSQL 15.19

`postgresql.conf` で `ssl = on` と `ssl_ca_file`（SPIRE バンドル CA）を有効化し、`pg_hba.conf` と `pg_ident.conf` を以下のように構成した。

```text
# pg_hba.conf
local   all             postgres                                trust
hostssl all             +spiffe_apps    127.0.0.1/32            cert map=spiffe
host    all             all             127.0.0.1/32            md5

# pg_ident.conf
spiffe      /^app-a\.app-a\.pg\.nuage\.internal$             app_a
spiffe      /^app-b\.app-b\.pg\.nuage\.internal$             app_b
```

各アプリの DB は `REVOKE ALL ON DATABASE <db> FROM PUBLIC; GRANT CONNECT ON DATABASE <db> TO <role>;` とした。

#### 確認結果（`verify.sh` の出力要点）

1. **X.509-SVID でのパスワード無し接続: できた**
   - `psql -w "host=127.0.0.1 port=15432 user=app_a dbname=app_a sslmode=verify-ca sslrootcert=... sslcert=.../svid-a/svid.pem sslkey=.../svid-a/svid.key"` → `app_a` として接続成功。
   - 単独の `app_a` のような短い DNS 名ではなく `<sa>.<ns>.pg.nuage.internal` 形式にして `pg_ident.conf` で写像する方が、名前空間を跨ぐ衝突を防げる。
2. **他アプリの役・DB への遮断: できた（拒否確認済み）**
   - `app-a` の証明書で `app_b` 役へ接続 (rc=2): `FATAL: certificate authentication failed for user "app_b"`
   - `app_a` 役で `app_b` DB へ接続 (rc=2): `FATAL: permission denied for database "app_b" DETAIL: User does not have CONNECT privilege.`
   - `app-a` の証明書で `pechka` 役へ接続（パスワードなし）(rc=2): `fe_sendauth: no password supplied`
   - CN なしの X.509-SVID で `app_a` へ接続 (rc=2): `FATAL: certificate authentication failed for user "app_a"`
   - 別 CA で自己署名した偽証明書（同一 CN=`app-a.app-a.pg.nuage.internal`）(rc=2): `SSL error: tlsv1 alert unknown ca`
3. **別役なりすましの穴: 条件つき**
   - Workload API の呼び出し元は自分で `-dns` / CN を指定できない。
   - 本番の `manifests/apps/spire/base/values.yaml` は `controllerManager.className: nuage` / `watchClassless: false` であり、`ClusterSPIFFEID` はクラスタ管理者（`nuage-cluster`）が管理する。
   - ただし `ClusterSPIFFEID` の `dnsNameTemplates` に **Pod 作成者が書き換えられるフィールド**（`.PodMeta.Labels` や `.PodMeta.Annotations` 等）を使うと、別 Pod がそのラベルを付けて同じ CN を取得できてしまう。テンプレートには `.PodMeta.Namespace` と `.PodSpec.ServiceAccountName`、または `namespaceSelector` で閉じた固定文字列だけを使う必要がある。
   - 本番 `helm-charts-hardened` `spire` `0.31.0` の `spire-controller-manager` で `dnsNameTemplates` の配列順がそのまま entry の `dnsNames` 順になるかは、本番反映前に `helm template` および実クラスタで確認する項目として残す。
4. **証明書の更新とクライアントライブラリの扱い: できた**
   - `x509SVIDTTL 20`（SPIRE の `notBefore` 10 秒前倒しにより有効期間 30 秒）の証明書を期限切れまで待ち、接続結果を確認した。
   - 期限切れの古い証明書 (rc=2): `SSL error: ssl/tls alert certificate expired`
   - `spire-agent api fetch x509` で取り直した新しい証明書: `app_a` として接続成功。
   - **Node `pg` (`node-postgres`) の扱い**: `pg.Pool` は初期化時に `ssl.cert` / `ssl.key`（`fs.readFileSync` の結果）を保持し続け、再読み込み機構 (`reload()`) を持たない。証明書ファイルの更新を検知して新しい `new Pool(...)` を作り、古いプールを `oldPool.end()` で排出する。また `connectionString` に `sslmode=...` を含めると `ssl` オブジェクトが上書きされるため、接続パラメータは個別フィールドで渡す。
   - **Go `pgx` (`pgxpool`) の扱い**: `config.ConnConfig.TLSConfig.GetClientCertificate` コールバックで毎回ファイルから読み込む（高頻度接続ならメモリ上にキャッシュしてファイル更新時に差し替える）。これにより新規ハンドシェイクは新証明書を使う。既存の長寿命接続を循環させるため `MaxConnLifetime` と `MaxConnIdleTime` を証明書 TTL より短く設定する。
5. **既存 `pechka` (`md5`) との共存: 条件つき**
   - `hostssl all +spiffe_apps 127.0.0.1/32 cert map=spiffe` を `md5` 行の前に置くと、`pechka` の `sslmode=disable` と `sslmode=require` の両方が維持された。
   - 一方 `hostssl all all 127.0.0.1/32 cert map=spiffe` にした場合、`pechka` の `sslmode=require` が拒否された (rc=2): `FATAL: connection requires a valid client certificate`。対象ロールを `+spiffe_apps` のように限定することが必須である。
   - なお `nix/hosts/postgres-cluster/haproxy.nix` は `mode tcp` 素通しのため、mTLS 証明書はそのまま `pg-cluster-*:5432` に届く。

### 3.3. SeaweedFS 4.36 (S3)

`weed s3` に `-config=s3.json`（本番と同じ `admin` と `anonymous`）と `-iam=true -iam.config=iam.json -iam.readOnly=true` を同時に渡して検証した。

#### 判明した必須条件（`iss` と `trustPolicy`）

1. **SPIRE 既定の JWT-SVID（`iss` なし）は拒否される**
   - `Principal.Federated: "*"` のロールへ `jwt_issuer` 未設定の JWT-SVID を渡すと HTTP 403 で拒否された:
     `failed to validate web identity token: web identity token must be a valid JWT token: missing or invalid issuer claim`
   - `Principal.Federated: "spire"` の `Role_app-a` でも HTTP 403 (`trust policy denies web identity assumption`) で拒否された。
   - `oidc-discovery-provider` のログに `/keys` 取得が記録されず、`iss` 欠落の段階で弾かれている。
   - 比較対照として同じ ES256 署名のモック OIDC サーバーで `iss` の有無だけを変えたところ、`iss` ありは HTTP 200、`iss` なしは同一エラーで HTTP 403 であった。
2. **`spire-server` の `jwt_issuer` と `trustPolicy` の組み合わせで動作する**
   - `spire-server` に `jwt_issuer` を設定し、`iam.json` の `providers[0].config` に `issuer` / `clientId` / `jwksUri` を書く。`jwksUri` を明示指定したため、リクエストは `/keys` のみで完結し、`/.well-known/openid-configuration` は不要であった（本番 `manifests/apps/spire/base/ingress-oidc.yaml` は `/keys` を Exact 公開済み）。
   - `roleMapping` だけでは `trust policy validation failed: role has no trust policy` (HTTP 403) となり動作しない。各ロールに以下の `trustPolicy` が必要である。
     - `Principal.Federated`: `providers[].name`（例: `"spire"`。issuer URL 指定や素の `"sub"`、`"<issuer>:sub"` は拒否された）
     - `Condition.StringEquals`: `{"oidc:sub": "spiffe://nuage/ns/<ns>/sa/<sa>"}`
   - `RoleSessionName` は 2〜64 文字が必要である（1 文字だと `RoleSessionName must be between 2 and 64 characters`）。
   - 発行された STS 一時クレデンシャルの寿命は、`sts.tokenDuration` (`15m`) ではなく元 JWT-SVID の `exp`（`5m`）に合わせて自動短縮された。

#### 確認結果（`verify.sh` の出力要点）

1. **STS 交換: 条件つきでできた**
   - `Role_app-a` + `app-a` JWT (`jwt_issuer` あり): HTTP 200（`AccessKeyId` / `SecretAccessKey` / `SessionToken` 取得）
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

- **PG 15.19 の `CREATEROLE` は危険である（実測）**
  - `provisioner`（`LOGIN CREATEROLE`、非スーパーユーザー）が `ALTER ROLE pechka NOLOGIN;` を実行でき、`pechka` のログインが拒否された (rc=2): `FATAL: role "pechka" is not permitted to log in`。
  - 別確認で `ALTER ROLE pechka PASSWORD ...;` も成功し、`pechka` の既存パスワード認証が失敗した (`password authentication failed for user "pechka"`)。
  - PG 15 では `CREATEROLE` 付きの払い出し役をアプリや共有 namespace に置いてはいけない。
- **operator なしで足りるかの見立て**
  - 足りる。`nuage-apps` にフォルダを 1 つ足す構成であれば、宣言と反映は次の 3 点の短いスクリプト・既存 GitOps 経路で完結する。
    1. **SPIRE**: `manifests/apps/spire/base/` に `ClusterSPIFFEID`（`dnsNameTemplates` に `<sa>.<ns>.pg.nuage.internal`、`jwtTtl: "5m"`）を追加し、Argo CD が同期する。
    2. **PostgreSQL**: `nix/hosts/postgres-cluster/` の宣言リスト（アプリ名）から `pg_ident.conf` を生成し、同じリストを回して不足している役 (`IN ROLE spiffe_apps`)・DB・`REVOKE ALL ... FROM PUBLIC` を冪等に実行する oneshot systemd サービス（ローカル unix socket 経由）を置く。強い権限を k8s 側に一切置かずに済む。別案として PostgreSQL 16 以降へ上げて `CREATEROLE` の制限（`ADMIN OPTION` ベース）を利用する手もあるが、まず PG 15 のままローカル実行する方が変更が小さい。
    3. **SeaweedFS**: `nix/hosts/swfs-cluster/` の宣言リストから `iam.json` を生成して `swfs-s3` を 1 台ずつローリング再起動する（`autoUpgrade` の時刻が 10 分ずつずれているため quorum と S3 窓口を保てる）。バケット作成は同じリストを読む基盤側の冪等スクリプト（`s3api head-bucket` で無ければ `create-bucket`）を SOPS 権限のあるホストまたは専用基盤 Job で実行し、アプリ namespace には admin 鍵を置かない。

## 4. 結論と本番導入時の変更対象

SPIRE の ID による PostgreSQL 15・SeaweedFS 4.36 の分離接続は、**条件つきで成り立つ**。必要な前提は次の 3 点である。

1. PostgreSQL の `pg_hba.conf` で `cert` 認証の対象を `+spiffe_apps` のように限定し、`pechka` の `md5` 接続を壊さないこと。
2. `spire-server` に `jwt_issuer`（`https://spire-oidc.wpcapp.net`）を設定し、SeaweedFS の `iam.json` の各ロールに `Principal.Federated` と `oidc:sub` を含む `trustPolicy` を書くこと。
3. アプリの namespace に PG15 の `CREATEROLE` や SeaweedFS の `admin` 鍵を置かず、払い出しは基盤側（NixOS / 基盤 Job）で宣言的に行うこと。

### 本番へ入れるときに変えるファイル

| ファイル | 変更内容 |
| :-- | :-- |
| `manifests/apps/spire/base/values.yaml` | `spire-server` に `jwtIssuer`（`https://spire-oidc.wpcapp.net`）を設定する。導入時に `helm template` で実際の `jwt_issuer` 出力と既存 JWT 検証器（`iss` 追加の互換性）を確認する |
| `manifests/apps/spire/base/cluster-spiffe-id-<app>.yaml` | アプリごとに `ClusterSPIFFEID`（`dnsNameTemplates: ["{{ .PodSpec.ServiceAccountName }}.{{ .PodMeta.Namespace }}.pg.nuage.internal"]` 等、Pod が改変不能なフィールドのみ）を追加する |
| `nix/hosts/postgres-cluster/patroni.nix` | `ssl = on`、`ssl_cert_file`、`ssl_key_file`、`ssl_ca_file`（SPIRE ルート CA）、`pg_ident.conf`、`hostssl all +spiffe_apps ... cert map=spiffe` を追加する（既存クラスタのため DCS 側の `pg_hba` 反映手順が必要。`bootstrap.pg_hba` の変更だけでは既存クラスタに反映されない） |
| `nix/hosts/postgres-cluster/`（払い出しユニット） | 宣言リストから不足する役・DB だけを作るローカル冪等 oneshot サービスを追加する |
| `nix/hosts/swfs-cluster/swfs.nix` | `sops` に STS `signingKey` を追加し、`iam.json` テンプレートを生成して `weed s3` に `-iam=true -iam.config=... -iam.readOnly=true` を渡す |
| `nix/hosts/swfs-cluster/secrets.yaml` | STS `signingKey` を人間が SOPS で追加する |
| `nix/hosts/postgres-cluster/`（サーバ証明書） | PostgreSQL サーバ用 TLS 証明書と秘密鍵を配置する（`verify-ca` / `verify-full` 用） |

### `pechka` への影響と再起動の有無

| 対象 | `pechka` への影響 | 再起動の要否 |
| :-- | :-- | :-- |
| `spire-server` | `jwt_issuer` 追加により発行される JWT-SVID に `iss` クレームが増える。既存検証器の互換確認が必要 | 初回の設定反映で `spire-server` Pod が再作成される（`Recreate`、メモリ鍵のため一時的にエージェント再アテスト） |
| `pg-cluster-{1,2,3}` | `pg_hba.conf` の `cert` ルールを `+spiffe_apps` に絞れば、`pechka` の `md5` 接続（`disable` / `require`）は変わらない | `ssl = on` 等の反映で PostgreSQL の再起動が必要（`patroni` のスイッチオーバーを使い 1 台ずつ行う）。以降のアプリ追加は `pg_ident.conf` reload とロール/DB 作成だけで無停止 |
| `swfs-cluster-{1,2,3}` | `s3.json` の `admin` / `anonymous` の挙動は変わらない | 初回の `-iam.config` 有効化および**アプリ追加ごと**に `swfs-s3` の再起動が必要（3 台を 1 台ずつローリング再起動する） |

### 残っている未確認事項（本番導入前に確かめること）

- 本番 `helm-charts-hardened` `spire` `0.31.0` での `jwtIssuer` キー名・出力確認と、`spire-controller-manager` の `dnsNameTemplates` の配列順が `entry` の `dnsNames` 順と一致することの確認。
- 既存クラスタの Patroni で `ssl = on`・`pg_ident.conf`・`pg_hba.conf` を無停止寄り（スイッチオーバー併用）で反映する手順の確認。
- 既存 JWT 検証側（`monitoring-pwa`・`device-farm-relay` 等）が JWT-SVID の `iss` 追加で壊れないことの確認。
