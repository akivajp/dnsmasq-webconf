# Dnsmasq WebConf

[![CI](https://github.com/akivajp/dnsmasq-webconf/actions/workflows/ci.yml/badge.svg)](https://github.com/akivajp/dnsmasq-webconf/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/dnsmasq-webconf)](https://pypi.org/project/dnsmasq-webconf/)
[![Python](https://img.shields.io/pypi/pyversions/dnsmasq-webconf)](https://pypi.org/project/dnsmasq-webconf/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

dnsmasq の**固定 IP の割り当て (静的 DHCP 予約)** をブラウザから管理する、小さな Web UI です。
手書きの設定ファイルを、そのまま使い続けられます。

[English](README.md) | [Español](README.es.md)

![スクリーンショット](https://raw.githubusercontent.com/akivajp/dnsmasq-webconf/master/docs/screenshot.png)

## このツールの特徴

Pi-hole やルーター用ファームウェアなど、dnsmasq を扱うツールの多くは、独自のデータベースから
`dnsmasq.conf` を**生成**します。手書きした設定は別の場所へ移されるか、失われます。

`dnsmasq-webconf` は既存の設定ファイルを読み込み、保存時には**変更した `dhcp-host=` の行だけを
書き換えます**。`dhcp-range=` や `dhcp-option=`、コメント、行の並び順など、ほかの行は
1 バイトも変わりません。

次のような場合に向いています。

- すでに dnsmasq を使っていて、今後も設定をテキストファイルで管理したい
- ただし、機器が増えるたびに MAC アドレスを手で書き足すのは避けたい

DNS・DHCP・広告ブロックをまとめて任せたい場合は、はるかに高機能な
[Pi-hole](https://pi-hole.net/) をおすすめします。ほかの選択肢は[代替ツール](#代替ツール)にまとめています。

## 機能

- **固定割り当ての管理**: `dhcp-host=` の追加・編集・並べ替え・無効化 (コメントアウト)・削除ができます。
- **リースからの登録**: DHCP リース一覧に表示された機器の「Add Static」を押すと、固定割り当てに追加されます。
- **ブロックリスト**: 「Ignored Hosts」の表に MAC アドレスを登録すると (`ignore` 指定)、
  dnsmasq はその機器からの DHCP 要求に応答しません。
- **機器ごとのメモ**: メモは設定ファイルに `#` コメントとして保存されるので、ファイルを直接開いても読めます。
- **入力チェック**: IP アドレス・MAC アドレス・ホスト名・リース時間の書式の誤りと、
  IP アドレスの重複を編集中に表示します。
- **テキストエディタ**: 「Edit as Text」から、設定ファイル全体を直接編集できます。
  編集中にファイルが別の場所で変更されていたら、保存時に警告し、上書きするか読み直すかを選べます。
- **一覧表示**: DHCP リースと、システムの `hosts` ファイルを表示します (閲覧のみ)。
- **保存前の検証**: 保存しようとする内容を `dnsmasq --test` で検証し、エラーがあれば保存を中止します。
  元のファイルは変更されません。
- **保存後のコマンド実行**: `systemctl restart dnsmasq` など、任意のコマンドを実行できます。
- **リース一覧の自動更新**: 新しくつながった機器を、ページを読み直さずに登録できます。
- **絞り込み**: ホスト名・IP アドレス・MAC アドレス・メモの一部を入力すると、すべての表をまとめて絞り込みます。
- **未保存の警告**: 保存していない変更があるままページを離れようとすると、確認を求めます。
- **スマートフォン対応**: 幅の広い表は、枠の中で横にスクロールします。
- **少ない依存**: 必要な Python パッケージは 2 つだけです。データベースもビルド作業も必要ありません。
  CSS と JavaScript は同梱しているので、インターネットにつながらないネットワークでも動きます。

テキストエディタの画面:

![テキストエディタ](https://raw.githubusercontent.com/akivajp/dnsmasq-webconf/master/docs/screenshot-editor.png)

## インストール

### PyPI から (推奨)

```shell
pipx install dnsmasq-webconf
# または: uv tool install dnsmasq-webconf
# 仮想環境の中なら: pip install dnsmasq-webconf
```

> 最近の Debian / Ubuntu / Raspberry Pi OS では、[PEP 668](https://peps.python.org/pep-0668/) により
> `pip install --user` がエラーになります。`pipx` か `uv tool` を使ってください。

### Docker

`linux/amd64` と `linux/arm64` 向けのイメージを GHCR で公開しています。

```shell
docker run --rm -p 8080:8080 \
    --user "$(id -u):$(id -g)" \
    -e DNSMASQ_WEBCONF_AUTH='admin:secret' \
    -v /etc/dnsmasq.more.conf:/etc/dnsmasq.more.conf \
    -v /var/lib/misc/dnsmasq.leases:/var/lib/misc/dnsmasq.leases:ro \
    ghcr.io/akivajp/dnsmasq-webconf:latest
```

自分でビルドする場合:

```shell
docker build -t dnsmasq-webconf .
docker run --rm -p 8080:8080 \
    --user "$(id -u):$(id -g)" \
    -e DNSMASQ_WEBCONF_AUTH='admin:secret' \
    -v /etc/dnsmasq.more.conf:/etc/dnsmasq.more.conf \
    -v /var/lib/misc/dnsmasq.leases:/var/lib/misc/dnsmasq.leases:ro \
    dnsmasq-webconf
```

コンテナ内の `/etc/hosts` は、ホストのものではなくコンテナ自身のファイルです。
この表を隠すには、イメージ名の後に `8080 --host 0.0.0.0 --hosts ''` を付けます
(引数を書くと既定の `8080 --host 0.0.0.0` が置き換わるため、これも含めて指定します)。
ホストのファイルを表示するには、`-v /etc/hosts:/host/hosts:ro` でマウントし、
`--hosts /host/hosts` を指定します。

設定ファイルには、`--user` で指定したユーザー (上の例では自分自身) の書き込み権限が必要です。
権限が無いと、保存時に `Permission denied` になります。

上の例のようにファイルを1つだけマウントすると、ホスト側にバックアップは残りません。
また、ホスト側でファイルが置き換えられたとき (多くのエディタや `sed -i` は、保存時に置き換えます) は、
コンテナを再起動してください。再起動するまで、コンテナは古いファイルを読み書きし続け、
保存した内容がホストに反映されません。

イメージには dnsmasq も `systemctl` も入っていないため、`--test-command` と `--reload` から
ホスト側の dnsmasq は操作できません。保存した後に、ホスト側で dnsmasq を再起動してください。

### ソースから

```shell
git clone https://github.com/akivajp/dnsmasq-webconf.git
cd dnsmasq-webconf
pip install -e .
```

## 使い方

```shell
dnsmasq-webconf --config /etc/dnsmasq.more.conf
```

起動したら、ブラウザで <http://127.0.0.1:8080> を開きます。

既定では、**起動したマシン自身からしかアクセスできません**。LAN に公開するには、認証の設定も必要です。

```shell
dnsmasq-webconf --host 0.0.0.0 --auth admin:secret \
    --config /etc/dnsmasq.more.conf \
    --test-command 'dnsmasq --test -C "{path}"' \
    --reload "systemctl restart dnsmasq"
```

> **`reload` ではなく `restart` を使ってください。** dnsmasq が設定ファイルの `dhcp-host=` を読むのは
> 起動時だけです。`systemctl reload dnsmasq` は SIGHUP を送りますが、設定ファイルは再読込されないため、
> 変更が反映されません。

`--test-command` は、保存しようとする内容を dnsmasq 自身に検証させるオプションです。
`{path}` は検証するファイルのパスに置き換わります (例のように引用符で囲んでください)。
コマンドが 0 以外で終了すると保存を中止し、元の設定ファイルには手を付けません。
同じ IP アドレスを 2 回割り当てるなど、設定に誤りがあると dnsmasq は起動しなくなるので、
`--reload` を使う場合は必ず一緒に指定することをおすすめします。

リース一覧は 30 秒ごとに更新されます。`--refresh-interval 0` で自動更新を止められます。

hosts の表には `/etc/hosts` が表示されます。`--hosts` で別のファイルを指定するか、
`--hosts ''` で表を隠せます。

`--auth` に書いたパスワードは、シェルの履歴や `ps` の出力に残ります。これを避けるには、
環境変数で渡すか、ユーザー名だけを指定して、起動時にパスワードを入力してください。

```shell
DNSMASQ_WEBCONF_AUTH='admin:secret' dnsmasq-webconf --host 0.0.0.0 ...
# または:
dnsmasq-webconf --host 0.0.0.0 --auth admin --config /etc/dnsmasq.more.conf
```

既定では Python 標準の `wsgiref` (シングルスレッド) で動きます。`server` オプション付きで
インストールするとマルチスレッドのサーバーに切り替わり、保存後のコマンドに時間がかかっても
画面が待たされません。

```shell
pipx install 'dnsmasq-webconf[server]'
```

すべてのオプションは `dnsmasq-webconf --help` で確認できます。

### 推奨する dnsmasq の構成

メインの `dnsmasq.conf` を直接編集するのではなく、専用のファイルに分けて読み込ませることを
おすすめします。ほかの設定に影響が及びません。

```conf
# /etc/dnsmasq.conf
conf-file=/etc/dnsmasq.more.conf
```

```shell
sudo touch /etc/dnsmasq.more.conf
dnsmasq-webconf --config /etc/dnsmasq.more.conf
```

ディレクトリごと読み込む設定 (`conf-dir=/etc/dnsmasq.d`。一部のディストリビューションの既定) でも、
設定ファイルの隣のバックアップは問題になりません。dnsmasq は、名前が `~` で終わるファイルを読み飛ばします。
バージョン 0.6.0 までのバックアップの名前は `<config>.bak` でした。このファイルは dnsmasq が読み込み、
アドレスの重複で起動しなくなります。残っている場合は、削除するか別の場所に移してください。

ファイルを分けても、その中に誤りがあれば dnsmasq は起動せず、名前解決も止まります。
`--test-command` を指定して、保存前に誤りを見つけられるようにしてください。

### サービスとして動かす

サービスから実行できる場所にインストールします。たとえば
`sudo pipx install --global dnsmasq-webconf` (pipx 1.5 以降) を使うと、
コマンドが `/usr/local/bin` に入ります。

```ini
# /etc/systemd/system/dnsmasq-webconf.service
[Unit]
Description=Dnsmasq WebConf
After=network.target

[Service]
# 設定ファイルへの書き込み権限が必要。環境に合わせて変更する
User=root
Environment=DNSMASQ_WEBCONF_AUTH=admin:secret
ExecStart=/usr/local/bin/dnsmasq-webconf 8080 \
    --host 0.0.0.0 \
    --config /etc/dnsmasq.more.conf \
    --test-command 'dnsmasq --test -C "{path}"' \
    --reload "systemctl restart dnsmasq"
# 任意の保護設定: 設定ファイルを除き、/usr・/boot・/etc を読み取り専用にする
# この場合バックアップは作成できず、代わりに警告がログに残る
NoNewPrivileges=true
ProtectSystem=full
ReadWritePaths=/etc/dnsmasq.more.conf
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

### リバースプロキシの後ろで使う

元の `Host` ヘッダをそのまま渡してください。ブラウザに表示されているアドレスと一致しないと、
保存が拒否されます。また、サブパス (`/dnsmasq/` など) の下では動きません。
ホスト名のルートに割り当ててください。

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $http_host;
}
```

プロキシ側で認証し、このツールを `--auth` なしで動かす場合は、公開しているホスト名も
`--allowed-host dnsmasq.example.com` のように指定してください。

## セキュリティ

このツールは、ネットワークの DHCP サーバーの設定を書き換えます。操作できる人は、LAN 上のすべての機器に
任意の IP アドレス・ゲートウェイ・DNS サーバーを配布できます。アクセスできる人を慎重に限定してください。

- **初期状態では認証がなく、外部にも公開されません。** `--host` を指定しない限り、`127.0.0.1` だけで
  待ち受けます。`--auth` なしでほかのアドレスに公開しようとすると、起動を中止します。
  別の方法でポートを保護している場合に限り、`--allow-no-auth` で許可できます。
- **BASIC 認証の通信は暗号化されません。** 信頼できないネットワークでは、TLS に対応した
  リバースプロキシを前に置くか、VPN や SSH トンネルを経由してください
  (例: `ssh -L 8080:127.0.0.1:8080 your-server`)。
- **保存には CSRF 対策があります。** ブラウザは BASIC 認証の情報を自動で送るため、
  `Origin` ヘッダも検証し、ほかのサイトからの保存要求を拒否します。
- **認証なしの場合、知らないホスト名でのアクセスを拒否します。** 拒否しないと、閲覧したサイトが
  自分のドメイン名の向き先をあなたのマシンに切り替え、このツールを操作できてしまいます
  (DNS リバインディング)。IP アドレス、`localhost`、`--host` に指定した名前はそのまま使えます。
  ほかの名前は `--allowed-host NAME` で追加します (複数指定できます)。
- **`--reload-command` と `--test-command` はシェルで実行されます。** 実行されるのは起動時に
  指定した文字列だけですが、信頼できない入力から組み立てないでください。
- 閲覧だけで十分な場合は、`--read-only` を付けて起動してください。

### 脆弱性の報告

公開の Issue ではなく、
[セキュリティアドバイザリ](https://github.com/akivajp/dnsmasq-webconf/security/advisories/new)から
お知らせください。

> **v0.1.x から更新する方へ**
> 既定の待ち受けアドレスが `0.0.0.0` から `127.0.0.1` に変わりました。
> また、v0.1.x の保存機能には**認証がまったくありませんでした**。LAN に公開していた場合は、
> ポートに接続できる人なら誰でも設定を書き換えられたことになります。
> 詳しくは [CHANGELOG.md](CHANGELOG.md) をご覧ください。

## 保存の仕組み

1. ブラウザは、変更した項目だけを、元の**行番号**と**その行の元の内容**を添えて送ります。
2. サーバーは設定ファイルを読み直し、該当する行が元の内容と同じかどうかを項目ごとに調べます。
3. 同じなら、その行だけを置き換えます。手作業や別の画面からの保存で変わっていた場合は、
   **上書きせずに飛ばし、画面で知らせます**。
4. 結果は同じディレクトリの一時ファイルに書き込み、`os.replace()` で入れ替えます。
   途中で中断しても、設定ファイルは壊れません。直前の内容は `<config>~` に残ります
   (`--no-backup` で無効にできます)。

削除した項目は、行ごと消すのではなく `##dhcp-host=...` という形で残すので、後から手作業で戻せます。

テキストエディタは、ファイル全体を保存します。開いた時点の内容を SHA-256 ハッシュで記録しておき、
その後ファイルが変更されていれば、「Overwrite Anyway」を選ぶまで書き込みません。
`--test-command`・バックアップ・`--reload-command` は、表からの保存と同じように働きます。
改行がすべて CRLF のファイルは CRLF のまま保存します。CRLF と LF が混在している場合は LF に統一します。

## 対応範囲

機能を意図的に絞っており、解析・編集するのは `dhcp-host=` **だけ**です。

`dhcp-range`、`dhcp-option`、DNS レコード (`address=`、`cname=`)、IPv6 の固定割り当て、クエリログ、統計、
複数ユーザーの権限管理には対応していません。対応していない行には手を加えないので、
これまでどおり手作業で管理できます。

## 代替ツール

| プロジェクト | 向いている用途 |
|---|---|
| [Pi-hole](https://pi-hole.net/) | DNS・DHCP・広告ブロックをまとめて任せたい場合。v6 以降は `dnsmasq.conf` を自分で生成し、手書きの設定ファイルは読みません |
| [OpenWrt LuCI](https://openwrt.org/docs/guide-user/luci/luci.essentials) / pfSense / OPNsense | すでにルーター OS を使っている場合。標準で組み込まれています |
| [dnsmasq-manager](https://github.com/gringolito/dnsmasq-manager) | 固定割り当てをスクリプトから操作したい場合。REST API のみで画面はなく、JWT 認証と各ディストリビューション向けのパッケージがあります |
| [dnsmasq-leases-ui](https://github.com/fschlag/dnsmasq-leases-ui) | リース一覧をコンテナで表示するだけでよい場合 |
| [nexus-dnsmasq-mgr](https://github.com/brainchillz/nexus-dnsmasq-mgr) | DNS の上書き、PXE ブート、`dnsmasq --test` による検証など、幅広い機能が必要な場合 |

## 開発

```shell
git clone https://github.com/akivajp/dnsmasq-webconf.git
cd dnsmasq-webconf
uv venv && uv pip install -e '.[dev]'
uv run pytest
```

同梱の jQuery / Bootstrap と、そのチェックサムの一覧を更新する場合:

```shell
scripts/update-vendor.sh
```

`docs/` のスクリーンショットをデモデータから撮り直す場合 (Chrome か Chromium が必要です):

```shell
uv run python scripts/update-screenshot.py
```

リリースタグを打つと「Update screenshots」ワークフローも同じ処理を行い、画像が変わっていれば
プルリクエストを作成します。

開発への参加を歓迎します。「ユーザーが変更していない行は書き換えない」という約束を守り、
それを確認するテストを添えてください。

## ライセンス

MIT ライセンスです。詳しくは [LICENSE](LICENSE) をご覧ください。

同梱している jQuery と Bootstrap も MIT ライセンスです。バージョン・入手元・チェックサムは
[`dnsmasq_webconf/static/vendor/MANIFEST.txt`](dnsmasq_webconf/static/vendor/MANIFEST.txt) に記載しています。
