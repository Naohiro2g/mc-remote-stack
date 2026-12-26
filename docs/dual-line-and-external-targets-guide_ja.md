# 2 系列 Web/Bridge 並設と外部 McRemote 接続先の手順（`vps-server@25`）

`vps-server@25`／`compose@27` では、1 台の公開 VPS 上で **主系統（最新版）と LTS 系統の 2 系列の Web/Bridge/WireScope** を並立させ、あわせて **有料 GAMEs 等の外部ホスト上で稼働する McRemote サーバー（TCP `25575` 等）へ公開 VPS の Bridge から中継** し、**.NET箱庭（`dotnet-sb*`）と Unity Webアプリ（`unity-app*`）の分離命名**、`/ws/sync` Origin 制限、`homepage-redirects@1` のパス転送に対応できます（`vps-server@21`〜`@24` とも後方互換です）。

通常の更新手順の全体像は [既存 Public VPS 更新手順](public-vps-bootstrap-guide_ja.md)、組ごとの接続先一覧の基本は [組別接続先の設定手順](scratch-connection-selections-guide_ja.md)、.NET箱庭・Unity Webアプリの単体・同居配備は [.NET箱庭とUnity Webアプリを配備する](unity-sandbox-deployment-guide_ja.md) を参照してください。

---

## 1. `vps-server@21`・`vps-server@22` で追加される仕組み

### 1-1. 外部接続先が DNS 切り替えだけでは動かない理由

`compose@22`（`vps-server@20`）以前は、すべての接続先が公開 VPS 内のコンテナであることを前提としていました。そのため、外部サーバーの DNS 名だけを切り替えても次の 2 点で外部へ到達できませんでした。

1. `connection-targets` に載った全ホスト名がローカル `minecraft` コンテナの `networks.app.aliases` に登録されるため、Bridge からの名前解決がローカルの別版 Minecraft コンテナに吸われる。
2. `bridge` コンテナが外部遮断された `app`（`internal: true`）ネットワークのみに所属しており、VPS 外の TCP `25575` へ発信できない。

`compose@23`（`connection-targets@5`）では、各ターゲットへ `host`・`port`・`external` を導入し、次のように解決します。

| 設定項目 | `external = false`（既定・VPS 内コンテナ） | `external = true`（GAMEs 等の外部サーバー） |
| --- | --- | --- |
| ローカル `minecraft` aliases | `.NET箱庭` 以外のローカル host 名を登録 | **登録しない**（外部 DNS を参照） |
| `bridge` / `bridge-lts` の network | `["app"]` | **`{"app": {}, "egress": {"gw_priority": 1}}`**（外向け発信許可） |
| `mcrctl doctor` | ローカルコンテナ・公開ポートを検査 | **外部 `host:port` へ `hello` を送り `auth_required` を検証** |

> [!NOTE]
> `external = false` のローカルコンテナ接続先は内部ポート `25575` に統一されます（.NET箱庭も内部 `app` 上は `--tcp-port 25575` で待ち受けます）。`external = true` では `25575` 以外の任意のポートも `v2` 系列の Bridge で指定できます。

### 1-2. Scratch v2 契約・`lts-web@1`・`unity-sandboxes@3` の役割分担

- **主系統（`public-routes@3`＋`preset`）**:
  - `2400` 系プリセット（Scratch v2 契約・ID ルーティング対応 Bridge）を使うと、Renderer は `runtime/scratch.json`（および追加組 `runtime/web-pairs/<scratch>.json`）を **`schema_version: 2`（`default_target_id`＋`host`/`port`）** で生成し、Bridge 用に `runtime/bridge-targets.json` を書き出して **`BRIDGE_TARGETS_FILE`** で渡します（旧環境変数 `BRIDGE_SANDBOX_*` は設定しません）。
- **並立 LTS 系統（任意・`operator/lts-web/lts.toml` / `lts-web@1`）**:
  - `lts-web@1` を追加すると、別の `preset`（主系統と同じ `2400` 系プリセットも、旧 `2321` 系プリセットも指定可能）・別のホスト名 3 点セット（`scratch` / `bridge` / `wirescope`）・独自の `target_ids` / `default_target` で、独立した **`scratch-lts`**・**`bridge-lts`**・**`/srv/wirescope-lts`**・`runtime/scratch-lts.json` を同じ Compose と Caddy 上に構築します。
  - `2400` 系プリセット（v2 契約）の LTS 系統では、`runtime/scratch-lts.json` を **`schema_version: 2`（`default_target_id`＋`host`/`port`）** で生成し、Bridge 用に `runtime/bridge-lts-targets.json` を書き出して **`BRIDGE_TARGETS_FILE`** で渡します。旧 `2321` 系プリセット（v1 契約）では、従来どおり `schema_version: 1` と `BRIDGE_SANDBOX_ALLOWLIST` / `BRIDGE_SANDBOX_PORT=25575` を出力します。
  - `lts.toml` に任意の **`[[notices]]`** を書くと、LTS 専用の運用者告知を `runtime/scratch-lts.json` へ出力します（省略時は `targets.toml` の `[[notices]]` を共有します）。リンク URL（`href`）は `#versions` などのページ内アンカー付き HTTPS URL を指定できます。
- **.NET箱庭と Unity Webアプリの分離（`vps-server@22` / `compose@24` / `unity-sandboxes@3`）**:
  - `unity-sandboxes@3` では、Unity Webアプリ配信用の `hostname`（`unity-app*`）と旧名別名 `aliases`（`unity-sb*`）に加えて、`redirect_aliases`（`dotnet-sb*`）を指定できます。
  - Caddy は `hostname`・`aliases` に対してコンテナ `:8080` へ `reverse_proxy`（Unity Webアプリ＋`/ws/sync`）し、`redirect_aliases` に対しては `https://<hostname>{uri}` への **HTTP `302` リダイレクト** を返します。また `hostname`・`aliases`・`redirect_aliases` のすべてがコンテナの `app.aliases` に登録され、Bridge からの内部 TCP 接続をそのまま受けます。
  - Phase 1（12 月 1 日公開）ではコンテナ名（`unity-sandbox-*`）、ポート（`25585`/`25586`）、イメージ（`mc-remote-unity-sandbox`）、入力ロール名（`unity-sandboxes`）を維持して切替リスクを抑えます。Phase 2（12 月 1 日以降、Bevy Web アプリ等のトライアル前）で内部契約・コンテナ名・`unity-sandbox-watch` を汎用名へ整理します。

---

## 2. Stack の外で事前に用意するもの（DNS・有料 GAMEs）

`mcrctl deployment update plan` / `apply` の前に、Stack 管理外の作業を完了させます。

1. **DNS レコードの用意（12 月 1 日公開の 3 層分離）**:
   - Caddy が Let's Encrypt 証明書を取得するため、新しく並立させるホスト名をすべて事前に公開 VPS へ向けておきます（前日までに先行作成・証明書取得可能）。
   - 外部 McRemote サーバーのホスト名（`sb.<domain>` または `sb-lts.<domain>`）は、有料 GAMEs 側のアドレスへ向けておきます（公開 VPS のローカル `minecraft` aliases と重複させないこと）。

   | ホスト名 | 種別 | 向き先 | 用途 |
   | --- | --- | --- | --- |
   | `scratch-lts.<domain>` / `bridge-lts.<domain>` / `wirescope-lts.<domain>` | A / CNAME | 公開 VPS | LTS 系統 Web / Bridge / WireScope |
   | `dotnet-sb.<domain>` | A / CNAME | 公開 VPS | 最新版 .NET箱庭サーバー（外 TCP `25585`） |
   | `dotnet-sb-lts.<domain>` | A / CNAME | 公開 VPS | LTS .NET箱庭サーバー（外 TCP `25586`） |
   | `unity-app.<domain>` | A / CNAME | 公開 VPS | 最新版 Unity Webアプリ（HTTPS `443`） |
   | `unity-app-lts.<domain>` | A / CNAME | 公開 VPS | LTS Unity Webアプリ（HTTPS `443`） |
   | `unity-sb.<domain>` | **CNAME** | `unity-app.<domain>` | 旧名維持（最新版・Unity Webアプリ） |
   | `unity-sb-lts.<domain>` | **CNAME** | `unity-app-lts.<domain>` | 旧名維持（LTS・Unity Webアプリ） |

2. **有料 GAMEs 側の構築・移行（人間オペレーター作業）**:
   - 対象サーバーへワールド・LuckPerms DB・Paper・周辺プラグイン・対象版の McRemote プラグイン JAR を配置します。
   - 稼働開始後の周辺プラグイン定例最新化は SSOT `2026-12-19-03`（`00-hub/release-operations-responsibility-design_ja.md` §16）および LTS のサーバー側保守（`2026-11-21-03`④）に従い、公開 VPS（`sb`）側で SHA-256 固定・起動検証した同一の JAR セットを外部 LTS（`sb-lts`）へも同期して揃えます（優先度と取得先は [公開VPSの構築準備](public-vps-preparation-guide_ja.md) および [examples/peripheral-plugins/README_ja.md](../examples/peripheral-plugins/README_ja.md) を参照）。
   - **McRemote の設定（`plugins/McRemote/config.yml`）**: `session-only`（認証必須）および公開 TCP ポート（例: `25575`）が有効で、外部（少なくとも公開 VPS）から TCP 接続できることを確認します。古い認証データは引き継がず、移行先では利用者に再ペアリングしてもらいます。

---

## 3. 入力ファイルの例（11 月末の予行演習 → 12 月 1 日の本番構成）

`operator/connection-targets/targets.toml`（`connection-targets@5`）では、各接続先の `host`（後方互換の `sandbox` も可）・`port`（既定 `25575`）・`external`（既定 `false`）と、主系統側の各 Scratch オリジンの選択肢 `[[selections]]` を定義します。major 版が異なるクライアントとサーバーは `hello` で拒否されるため、**組ごとに同じ系列（`2400` 同士または `2321` 同士）だけ** を並べます。

### 3-1. `.NET箱庭` 入力例（`sandboxes.toml`、`unity-sandboxes@3`）

`operator/unity-sandboxes/sandboxes.toml`（`unity-sandboxes@3`）では、最新版と LTS の 2 コンテナへそれぞれ `unity-app*` / 旧名 `unity-sb*` / `302` リダイレクト元 `dotnet-sb*` と外向き TCP ポート（最新版 `25585`・LTS `25586`）を割り当てます。

```toml
[[sandboxes]]
id = "lts"
hostname = "unity-app-lts.mc-remote.example"
aliases = ["unity-sb-lts.mc-remote.example"]
redirect_aliases = ["dotnet-sb-lts.mc-remote.example"]
tcp_port = 25586
image = "ghcr.io/naohiro2g/mc-remote-unity-sandbox:v2400.3.0@sha256:495effd6c847b7dfa025d9a2568532d624c611e09348161d4d8fda9f38ad26f7"

[[sandboxes]]
id = "latest"
hostname = "unity-app.mc-remote.example"
aliases = ["unity-sb.mc-remote.example"]
redirect_aliases = ["dotnet-sb.mc-remote.example"]
tcp_port = 25585
image = "ghcr.io/naohiro2g/mc-remote-unity-sandbox:v2400.3.0@sha256:495effd6c847b7dfa025d9a2568532d624c611e09348161d4d8fda9f38ad26f7"
```

### 3-2. 標準 2 系列構成の例（`-beta` 停止後・仮 LTS `2400.3` 系）

主系統の追加組（`-beta` など）を停止した標準 2 系列構成では、`routes.toml` に **`web_pairs = []`** を明示し、`targets.toml` の `[[selections]]` を主 `scratch` 単独にします。`lts.toml` では `2400.3` 系の公開済みプリセット（`public-web-paper@22`）と LTS 専用の `[[notices]]` を指定します。

`operator/public-routes/routes.toml`:

```toml
homepage = "mc-remote.example"
homepage_aliases = ["www.mc-remote.example"]
scratch = "scratch.mc-remote.example"
bridge = "bridge.mc-remote.example"
minecraft = "sb.mc-remote.example"
wirescope = "wirescope.mc-remote.example"
web_pairs = []
```

`operator/connection-targets/targets.toml`:

```toml
[[targets]]
id = "stable"
label = "マイクラ箱庭サーバー"
host = "sb.mc-remote.example"
port = 25575
external = false

[[targets]]
id = "dotnet-sb"
label = ".NET箱庭サーバー"
host = "dotnet-sb.mc-remote.example"
port = 25575
external = false

[[targets]]
id = "lts"
label = "マイクラ箱庭サーバー（LTS）"
host = "sb-lts.mc-remote.example"
port = 25575
external = true

[[targets]]
id = "dotnet-sb-lts"
label = ".NET箱庭サーバー（LTS）"
host = "dotnet-sb-lts.mc-remote.example"
port = 25575
external = false

[[notices]]
heading = "お知らせ"
body = "今回の運用者お知らせを記入してください。"

[[selections]]
scratch = "scratch.mc-remote.example"
target_ids = ["stable", "dotnet-sb"]
default_target = "stable"
```

`operator/lts-web/lts.toml`:

```toml
preset = "public-web-paper@22"
scratch = "scratch-lts.mc-remote.example"
bridge = "bridge-lts.mc-remote.example"
wirescope = "wirescope-lts.mc-remote.example"
target_ids = ["lts", "dotnet-sb-lts"]
default_target = "lts"

[[notices]]
heading = "ここは仮 LTS（2400.3）です"
body = "2026年12月27日に切り替えた仮のLTSです。2027年4月からの授業・講座には3月公開予定の正式なLTSをご利用ください。"
href = "https://mc-remote.com/lts/#versions"
label = "最新版とLTSについて"
```

### 3-3. 追加組（`[[web_pairs]]` / `-beta` 等）を停止する際の注意点

1. **入力ファイルを同時に整合させる**: `public-routes@3` では `web_pairs` キー自体が必須のため、行を削除するのではなく **`web_pairs = []`** と明示します。あわせて `connection-targets@5` の `[[selections]]` からも、停止する Scratch ホスト名のブロックを同時に削除します（配信中の主系統 Scratch origin と 1 対 1 一致が必須です）。
2. **DNS レコードを apply 確認後に削除する**: `scratch-beta` / `wirescope-beta` は Caddyfile から外れた時点で HTTPS 応答が停止しますが、`sb-beta` のように DNS 別名だけで同一 TCP ポート（`25565`/`25575`）を向いているホスト名は Stack 管理外のため生 TCP 到達が残ります。apply 完了を確認したうえで、不要になった DNS レコード（`sb-beta`・`scratch-beta`・`wirescope-beta`、設定済みなら `bridge-beta`）を DNS 管理画面から削除します。
3. **Caddy の既存証明書は手動削除不要**: `Caddyfile` から外れたホスト名の証明書は `caddy-data` ボリューム内で更新が停止し自然失効するため、ボリューム内ファイルの手動削除は不要です。

---

## 4. 切替の実施手順・時間見込み・ロールバック

12 月 1 日 0 時（JST）の切替は、デプロイからホームページ更新まで **3 時間以内** に完了させる前提です。DNS・Caddy・TLS 証明書（`unity-app*` / `dotnet-sb*`）を前日までに先行用意しておく場合、名前の切り替えに伴う 12 月 1 日当日の増分時間は **約 +5 分**（一覧差し替えは既存工程に統合、確認項目が新旧 6 ホスト分へ増加）に収まります。

| 順序 | 作業内容 | 主なコマンド・確認 | 時間目安 |
| --- | --- | --- | --- |
| 1 | 事前準備（Stack 外・前日まで可） | DNS 反映（`sb` / `*-lts` / `dotnet-sb*` / `unity-app*` / 旧名 CNAME）、GAMEs 側 McRemote 稼働、対象 VPS へ事前 `docker pull`・Caddy 証明書取得・新規入力ファイルの review copy 作成 | 事前完了 |
| 2 | メンテナンス開始・環境確認 | `mcrctl operator check` | 約 2 分 |
| 3 | 更新計画生成と候補確認 | `mcrctl deployment update plan --to-profile vps-server@25 --to-preset "<2400 exact preset>" --replace-input ...`（生成物 `runtime/scratch*.json`・`bridge*-targets.json`・`compose.yaml`・`Caddyfile` の `302` 転送・`/ws/sync` Origin 制限を確認） | 約 5 分 |
| 4 | 更新適用と起動後 `doctor` | `mcrctl deployment update apply --plan-id "sha256:<ID>" --yes`（image pull・切替・起動待機・`doctor` まで実行） | 約 5〜10 分 |
| 5 | `mcrctl doctor` 単体再確認＋外部疎通 | `OK doctor lts-web=current`、`OK doctor external-targets=healthy count=1`、`OK doctor unity-sandbox=healthy count=2`（`/healthz`・`GET /`・`wss://.../ws/sync`・`302` 転送・ローカル TCP `hello`）＋VPS 外からの TCP `hello`（`25585`/`25586`） | 約 7 分 |
| 6 | 実ブラウザ・権限モード確認 | 両系列（`scratch`・`scratch-lts`）と `unity-app` / `unity-app-lts` / `dotnet-sb*` 302 転送／ペアリング／WireScope／お知らせ表示、および後述の `0600`/`0700` 確認 | 約 15 分 |
| 7 | ホームページ更新・最終確認 | [ホームページ更新手順](homepage-sync-guide_ja.md)（`mcrctl homepage sync`）および公開記事／告知確認 | 約 30 分 |

### 実行コマンド例（プロジェクト外に作成した review copy を渡す）

```sh
cd "<対象deployment project>"
mcrctl operator check

REVIEW_DIR="$(mktemp -d "${TMPDIR:-/tmp}/mc-remote-dual.XXXXXX")"
# $REVIEW_DIR/routes.toml, targets.toml, lts.toml, sandboxes.toml, plugins.toml を用意して確認する

mcrctl deployment update plan \
  --to-profile vps-server@25 \
  --to-preset "<対象2400 exact preset>" \
  --replace-input "public-routes=$REVIEW_DIR/routes.toml" \
  --replace-input "connection-targets=$REVIEW_DIR/targets.toml" \
  --replace-input "lts-web=$REVIEW_DIR/lts.toml" \
  --replace-input "unity-sandboxes=$REVIEW_DIR/sandboxes.toml" \
  --replace-input "minecraft-plugins=$REVIEW_DIR/plugins.toml"
```

出力された `PLAN deployment-update id=sha256:...` を確認したら、候補ディレクトリ（`.mcrctl/updates/<id>/candidate/generated/`）内の `runtime/scratch.json`（`schema_version: 2`）、`runtime/scratch-lts.json`（`2400` 系プリセット時は `schema_version: 2`、旧 `2321` 系プリセット時は `schema_version: 1`）、`runtime/bridge-targets.json`（および `2400` 系 LTS 時は `runtime/bridge-lts-targets.json`）、`compose.yaml`（`bridge-lts` の `egress` と `minecraft` の `aliases`）、`Caddyfile`（`unity-app*`/`unity-sb*` の `reverse_proxy` と `/ws/sync` Origin 制限、`dotnet-sb*` の `302` リダイレクト）を検査してから適用します。

```sh
PLAN_ID="sha256:<planが出力したID>"
mcrctl deployment update apply --plan-id "$PLAN_ID" --yes
mcrctl doctor
```

`mcrctl doctor` では、従来の行に加えて次の行が出力されます（`vps-server@24` 以降では、各 `unity-app*` / `unity-sb*` の `/healthz`・`GET /`・`wss://.../ws/sync` ハンドシェイクと Origin 欠落/不許可 `403` 拒否、各 `dotnet-sb*` の `302` リダイレクトも自動検証します）。

- `OK doctor scratch-runtime=current web-pairs=2`（`web_pairs = []`・`lts-web@1` 導入時の 2 系列構成）
- `OK doctor unity-sandbox=healthy count=2`
- `OK doctor lts-web=current`（`lts-web@1` 導入時）
- `OK doctor external-targets=healthy count=<外部接続先数>`（外部ターゲット選択時）

加えて、`mcrctl doctor` の TCP `hello` 検査は VPS ローカル `0.0.0.0` 宛てのため、VPS 外の端末から `dotnet-sb.<domain>:25585`（および旧名 `unity-sb.<domain>:25585`）と `dotnet-sb-lts.<domain>:25586`（および旧名 `unity-sb-lts.<domain>:25586`）へ token 無しの `hello` を送り、`auth_required` と `server.version` が返ることを確認します。

### 失敗時のロールバック手順

1. **`apply` 中の失敗（`docker compose up` または起動後 `doctor` 失敗）**:
   - `mcrctl deployment update apply` が自動的に元の `compose.yaml`・生成物（`source projection`）を起動し直して復帰します。まず `mcrctl doctor` で現行系が正常に復旧していることを確認してください。
2. **適用完了後に実機試験で重大問題が見つかった場合**:
   - 一時作業ディレクトリは使わず、切替前の入力（または `lts-web` 無し・`vps-server@22` 上での直前プリセット・直前 `targets.toml`・`routes.toml`・`sandboxes.toml`）を指定して再度 `mcrctl deployment update plan` → `apply` を実行して戻します（新規設定の追加・削除を行わない場合でも、プロファイル後退は禁止されているため `vps-server@22` 上で入力ファイルを切替前の内容に戻すか、旧構成の別プロジェクトへ戻します）。
   - DNS（`sb` 等）を外部へ向け直していた場合は、DNS と合わせて戻します。

---

## 5. 公開後の McRemote credential 権限確認（`0600` / `0700`）

最新系（公開 VPS `sb`）と LTS 系（有料 GAMEs `sb-lts`）の両方で、McRemote のセッション認可ディレクトリと credential ファイルのモードが最小権限になっていることを確認します。

### 5-1. 公開 VPS（`sb`・Docker コンテナ）の確認

```sh
docker exec "$(docker compose -f "<対象deployment project>/generated/compose.yaml" ps -q minecraft)" \
  stat -c '%a %u:%g %n' /data/plugins/McRemote/session-only /data/plugins/McRemote/session-only/*
```

- ディレクトリが **`700`**、ファイルが **`600`**（かつ運用 UID/GID `1000:1000` 等）であることを確認します。

### 5-2. 有料 GAMEs（`sb-lts`・SSH シェル無し／SFTP・パネルのみ）の確認

有料 GAMEs 環境には SSH シェルが無いため、SFTP クライアントまたは管理パネルのファイルマネージャで `plugins/McRemote/session-only/` を確認します。

```sh
# 対話 SFTP で接続後（例: sftp -P <port> <user>@<games-host>）に確認するコマンド
#   ls -ln plugins/McRemote
#   ls -ln plugins/McRemote/session-only
```

- `session-only` ディレクトリが `drwx------`（`0700`）、配下の設定・credential ファイルが `-rw-------`（`0600`）であることを確認します。パネルのファイルマネージャでも同じ権限表記（`0700` / `0600`）を確認できます。
