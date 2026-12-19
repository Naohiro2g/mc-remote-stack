# 公開VPSで次のセットを準備する

リリースを待つ間に、稼働中の公開ベータと別のdirectory・volumeで、次のセットの構築準備を進める手順です。
現在のセットを動かしたまま、設定生成、配布物の照合、Caddy設定の検査、Minecraftへのファイル配置まで確認できます。
ここで起動するのは検査・準備用の一時containerだけです。Minecraftのゲームサーバーと新しい公開入口の起動は、後の切替で行います。

releaseの収集は[release artifact／preset準備手順](release-preset-preparation-guide_ja.md)、同じvolumeのまま更新する場合は[既存VPS更新手順](public-vps-bootstrap-guide_ja.md)を使います。このページは新セットを別に構築する場合の、切替前の準備を扱います。

## 1. 今回の条件を残す

利用者の短い依頼と会話から、次を一組にします。host名やbetaという名称だけでは決まりません。

| 確認すること | 今回の選択と理由に残す内容 |
| --- | --- |
| 対象 | host、稼働中project、次セットのproject、使用するStack checkout |
| 構築方法 | 既存セットを更新するか、別のセットを作って切り替えるか |
| 公開範囲 | 一般公開、LAN内、private networkのどれを使い、各端末がどう接続するか |
| release | 正式配布物が揃ったrelease。公開前の準備では、代わりに使う公開済みreleaseと、その用途 |
| 保存データ | world、権限DB、plugin設定、McRemoteの認証データ、TLS関連データをどう引き継ぐか |
| plugin | 権限管理・統合版・client互換性に使うJARと、今回変更する範囲 |
| 停止 | 停止を許容する時間、切替する接続先、再開するセット |

公式運用の実値はBackstageへ、OSS利用者は自分のprivate opsリポへ記録します。公開側には共通手順を残します。
既に会話や管理情報で決まっている条件を使い、未確認の点や今回変わる点を対話で補います。

今回のrelease／presetが確定したら、次projectの入力を作る前に[収集直後のrequest確認](public-vps-bootstrap-guide_ja.md#2-収集直後のrequest確認)を行います。対象releaseの製品noticeと引継ぎ元の運用者noticeを文面・リンク先とともに人間へ提示し、運用者noticeの継承／編集／追加／削除を確認します。一時ファイルでの編集と収容は[お知らせ編集手順](scratch-notice-guide_ja.md)へ進みます。

次セットのデータ領域を分けても、引き継ぐworldの名前は維持します。公開VPSのrendererは`world.identity`をMinecraftの`LEVEL`へ使うため、名前を変えると別のworldを選びます。

## 2. 対象hostを読み取り確認する

管理情報を読み、対象host上で次を確認します。

- Stack commit、checkoutの変更有無、Python／uv／Docker／Composeと管理ユーザーの操作権限
- 稼働中セットのorder／lock、container、volume、実際のmountとTCP／UDP listener
- 公開URLと認証、`mcrctl operator check`、`mcrctl doctor`の結果
- 空きメモリ、空きディスク、コピーするデータ量とbackupの状態

Javaと統合版は別の通信です。`vps-server@15`までは、JavaにTCP、Geyserに同じ番号のUDPを使います。`vps-server@16`以降は、Geyserに19132のTCPとUDPを使います。WebのHTTPS転送だけでは統合版の接続確認になりません。

資源があっても、同じIPとportには二つのセットを同時に起動できません。ここでは次セットのファイル配置まで進め、現在の公開入口とゲームportは稼働中セットが使い続けます。

## 3. 別のStack checkoutとprojectを用意する

以下のcommandは対象VPS上で実行します。`SOURCE_PROJECT`、`NEXT_PROJECT`、`STACK_REVIEW`を、今回決めたpathへ置き換えます。

```sh
SOURCE_PROJECT="$HOME/mc-remote-deployments/<稼働中セット>"
NEXT_PROJECT="$HOME/mc-remote-deployments/<次のセット>"
STACK_REVIEW="$HOME/mc-remote-stack-preparation"
STACK_COMMIT="<review済みStackコミット>"

git -C "$HOME/mc-remote-stack" fetch origin "$STACK_COMMIT"
git -C "$HOME/mc-remote-stack" worktree add --detach \
  "$STACK_REVIEW" "$STACK_COMMIT"
cd "$STACK_REVIEW"
uv sync --locked
MCRCTL="$STACK_REVIEW/.venv/bin/mcrctl"

install -d -m 700 "$NEXT_PROJECT"
cp "$SOURCE_PROJECT/mc-remote.toml" "$NEXT_PROJECT/mc-remote.toml"
cp -a "$SOURCE_PROJECT/operator" "$NEXT_PROJECT/operator"
```

次セットのorderとoperator入力を編集します。稼働中projectのlockや生成物はコピーせず、次セットの入力から生成します。

| 項目 | 次セットへの設定 |
| --- | --- |
| `deployment.name`／`environment.identity` | 次セットの名前 |
| `runtime.volumes[].identity` | 各roleに新しいvolume名 |
| `world.identity` | worldを引き継ぐ場合は元と同じ名前 |
| profile／preset | 対応する公開VPS構成と、今回照合するrelease |
| public routes／port | 切替後に利用する入口。現在と同じ入口なら停止後に使う |
| Minecraft設定／connection targets／notice | 今回の利用条件に合う内容 |
| plugin入力 | 対象環境に合う周辺pluginの最新版を照合し、採用するJARのfilename、origin、SHA-256を記録する |
| backup入力 | 次セット専用の、存在するhost directory |
| リリース候補の置き場所 | `vps-server@13`以降は、artifact storeの一つ上の`candidates`ディレクトリが要る。無ければ[リリース候補を配る](release-candidate-downloads-guide_ja.md)の手順で作る |

周辺pluginは基本的に最新版に追従し、問題がないか確認します。リリース前後で検証工数が取れない場合などは、理由を残して実績のある版に留めてよいものとします。Geyserなどbuild単位で配布されるものはbuild番号まで確認し、今回の採用版とSHA-256を固定します。

公開マイクラ箱庭（`sb`・`sb-lts`）における稼働中サーバー版向けの定例最新化は、SSOT `2026-12-19-03`（`00-hub/release-operations-responsibility-design_ja.md` §16）の3段階優先度に従います。(1) 最優先・随時単独追従：`Geyser-Spigot`／`Floodgate` は週次リリースや他変更の機会がなくても単独で追従します。(2) 準最優先・最新優先：`ViaVersion`／`ViaBackwards` は通常最新安定版を優先しつつ、Java 新版直後など接続互換のため必要な場合は snapshot 採用も判断できます（`block-versions` 制限は維持）。(3) 機会ベースの安定版最新化：`LuckPerms`／`WorldEdit`／`AdvancedPortals`／`DiscordSRV`／`ServerBackup` は保守機会ごとに最新安定版へ揃えます（明示的必要がない限り beta／SNAPSHOT は不採用）。新 Minecraft／Paper 系統への移行確認とは切り離し、適用時は `sb` で検証・SHA-256 固定した同一の JAR セットを外部 LTS（`sb-lts`）へも同期します。

`vps-server@15`以降は、public routesの`[[web_pairs]]`に、同じセットで出すScratchとWireScopeの名前の組を足せます（4組まで）。どの組も同じBridgeとMinecraftへつなぎ、Scratchは同じ組のWireScopeを開きます。足す名前は、先にDNSでこのhostへ向けます。CaddyがTLSの証明書を取るためです。組が無いときは`web_pairs = []`と書きます。

```toml
[[web_pairs]]
scratch = "scratch.mc-remote.com"
wirescope = "wirescope.mc-remote.com"
```

`vps-server@17`では、組ごとの接続先一覧と既定を`connection-targets@4`で指定します。[Scratchの組別接続先の設定手順](scratch-connection-selections-guide_ja.md)に従い、主Scratchを含む全組のselectionを用意します。

2系列のWeb/Bridge並立（最新版＋LTS）や外部ホスト上のMcRemote（GAMEs TCP `25575`等）へ接続する構成は、`vps-server@22`／`compose@24`（`unity-sandboxes@3`の`.NET箱庭`リダイレクト対応。`vps-server@21`互換）を使います。詳細は[2系列Web/Bridge並設と外部McRemote接続先の手順](dual-line-and-external-targets-guide_ja.md)を参照してください。

`vps-server@16`以降は、Geyserを19132で受けます。統合版の新しい接続方式（NetherNet）は、最初にTCPでGeyserへ問い合わせ、そのあとUDPで遊びます。JavaがTCP 25565を使うので、Geyserは別の番号にします。Geyserの設定はStackが作らず、Minecraft data volume内の`plugins/Geyser-Spigot/config.yml`にあるので、`bedrock`の次の2つを書き換えます。hostのUFW、providerのport許可、Docker用フィルタでも、19132をTCPとUDPの両方で通します。統合版の利用者は、つなぎ先のportを19132に変えます。

```yaml
bedrock:
  port: 19132
  transport: nethernet
```

公開サーバーで「大体、何でもつながる」構成を支える準必須4プラグイン（`Geyser`・`Floodgate`・`ViaVersion`・`ViaBackwards`）やその他周辺プラグインの公式ホームページ／ダウンロードページ一覧、`plugins.toml`の雛形、および`ViaVersion/config.yml`の`block-versions`設定テンプレートは[`examples/peripheral-plugins/`](../examples/peripheral-plugins/README_ja.md)にまとめています。各公式ページの注意書き（対応Minecraft版・Java版・JAR種別、Via系は通常最新安定版を優先しつつ必要時にHangarのSnapshot、LuckPermsは公式サイト）を確認した上でSHA-256を固定し、初回起動後はサーバーログに新規のエラーや警告が出ていないか確認してください。

`vps-server@18`／`compose@20`では、orderの`[minecraft]`に`heap = "3G"`を指定します。resolveしたlockにheapが固定され、Minecraft containerの`INIT_MEMORY`と`MEMORY`の両方へ出力されます。profileがこの値を要求するため、省略したorderはresolveできません。以前のprofile／renderer revisionは引き続き従来どおりです。

```toml
[minecraft]
heap = "3G"
```

noticeは[Scratchのお知らせ編集手順](scratch-notice-guide_ja.md)で一時ファイルを編集し、まだ稼働していない次セットの入力へ収容します。運用者noticeと製品noticeの表示を合わせて確認します。画面での確認は切替後です。

旧セットのデータを保持することと、新しいvolumeに引き継ぐことは別です。コピーする対象をここで記録し、権限DBや認証データが未反映なら、その状態も残します。

## 4. 設定と配布物を確認する

```sh
"$MCRCTL" operator check --project "$NEXT_PROJECT"
"$MCRCTL" resolve --project "$NEXT_PROJECT"
"$MCRCTL" validate --project "$NEXT_PROJECT"
"$MCRCTL" artifact fetch --project "$NEXT_PROJECT"
"$MCRCTL" render --project "$NEXT_PROJECT"
"$MCRCTL" plan --project "$NEXT_PROJECT"
```

lockのrelease、volume名、world名、public routes、plugin一覧を確認します。準備済み入力を変更した場合は、旧lockとの不一致をresolveで更新してからvalidateします。生成されたComposeも、次セットのproject・新volume・所定のmountになっていることを確認します。

公開前のreleaseを待つ場合は、公開済みreleaseでこの経路を確認できます。そのlockを待っているreleaseの配備結果とは扱わず、準備用に使ったreleaseを明記します。正式配布物が揃った後、新しいimmutable presetを作り、次セットのorderからlockと生成物を作り直します。

## 5. 次セットのvolumeを用意する

この段階でMinecraft data volumeを作る場合は、`mcrctl plan`の名前とlockを使います。新しいvolumeかを確認してから、三つのroleそれぞれについて作成します。

```sh
NEXT_DEPLOYMENT="<orderのdeployment.name>"
NEXT_ENVIRONMENT="<orderのenvironment.identity>"
WORLD_IDENTITY="<orderのworld.identity>"
NEXT_LOCK_ID="sha256:<resolveが返したlock ID>"
NEXT_VOLUME="<planに表示されたvolume名を一つ>"

docker volume inspect "$NEXT_VOLUME"

docker volume create --driver local \
  --label io.mc-remote.owner=mcrctl \
  --label io.mc-remote.deployment="$NEXT_DEPLOYMENT" \
  --label io.mc-remote.environment="$NEXT_ENVIRONMENT" \
  --label io.mc-remote.world="$WORLD_IDENTITY" \
  --label io.mc-remote.created-by-lock="$NEXT_LOCK_ID" \
  "$NEXT_VOLUME"
```

`inspect`で存在しないことを確認した名前を使います。既に存在する場合は、保存内容と所有者を確認して再開します。labelは後のapplyが、対象セットの保存領域であることを確認するための情報です。

## 6. 一時containerで構築を確認する

`NEXT_DEPLOYMENT`を次セットの名前にします。固定imageは事前にpullしておきます。

```sh
docker compose --project-name "$NEXT_DEPLOYMENT" \
  --project-directory "$NEXT_PROJECT/generated" \
  -f "$NEXT_PROJECT/generated/compose.yaml" pull --quiet

docker compose --project-name "$NEXT_DEPLOYMENT" \
  --project-directory "$NEXT_PROJECT/generated" \
  -f "$NEXT_PROJECT/generated/compose.yaml" config --quiet

docker compose --project-name "$NEXT_DEPLOYMENT" \
  --project-directory "$NEXT_PROJECT/generated" \
  -f "$NEXT_PROJECT/generated/compose.yaml" \
  run --rm --no-deps --entrypoint caddy caddy \
  validate --config /etc/caddy/Caddyfile

docker compose --project-name "$NEXT_DEPLOYMENT" \
  --project-directory "$NEXT_PROJECT/generated" \
  -f "$NEXT_PROJECT/generated/compose.yaml" \
  run --rm --no-deps -e SETUP_ONLY=true minecraft
```

Composeの`run`は、このcommandではserviceの公開portを割り当てません。Caddyは設定を検査し、Minecraft imageはPaper・plugin・設定を配置して、ゲームサーバーの起動前に終了します。`SETUP_ONLY`の意味は[imageの公式説明](https://docker-minecraft-server.readthedocs.io/en/latest/configuration/misc-options/)も参照できます。

Minecraft data volume内の`/data/plugins/*.jar`のSHA-256を、lockとplugin入力へ照合します。LuckPerms、Geyser、Floodgate、ViaVersion、ViaBackwardsが揃うことも確認します。これはファイル配置の確認であり、pluginの起動や権限判定の確認は初回起動後に行います。

LuckPermsを入れていない環境へ後から入れるときは、permissionの`mcr.online`／`mcr.offline`と、metaの`mcr.build.range`／`mcr.build.blocks`を一緒に設定します。一つでも無いと、認証が通っても、chatやブロックの設置が拒まれます。値は接続時に読まれるので、設定した後は接続し直します。

準備が終わったら、会話で「次セットの準備が完了し、旧セットは稼働中」と伝えます。ゲームサーバーと公開入口の切替は、次の切替手順で進めます。

最後に、一時containerが終了・削除されていることと、稼働中セットのdoctorが引き続き正常であることを確認します。

## 7. 切替へ渡す情報

正式releaseと次セットの準備が揃ったら、[別セットへの切替手順](public-vps-cutover-guide_ja.md)へ進みます。

準備結果には、Stack commit、準備に使ったrelease／lock、次セットのpath・volume、Caddy検査、JAR照合、現行セットの稼働確認を残します。

残る作業は、正式releaseの収集・反映、停止中のデータコピー、公開入口の切替、初回起動、doctorと端末からの接続確認です。コピー時はworldだけでなく、今回引き継ぐ権限DB・plugin設定・認証backend・TLS関連データも対象にします。稼働中の書き込みとコピーが混ざらないよう、停止して内容を揃える段階を設けます。

旧セットへ戻す場合は、旧設定と旧データを組にして起動する計画を残します。pluginのupgradeで設定が書き換わる場合、JARだけを戻しても元の動作に戻るとは限りません。

切替の実施結果は、この準備の結果とは別に確認します。再開時に会話履歴を必要としないよう、現在の段階、確認済みの範囲、残るデータコピー、次に使うcommandと対象をprivate opsへ渡します。
