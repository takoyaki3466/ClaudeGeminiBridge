# Claude Code × Gemini 連携基盤

Claude Code を主担当、Antigravity CLI（`agy`）を補助担当（要約・レビュー・第3者意見・テスト分析・画像生成）として使うための共通窓口です。窓口は `gemini_bridge.py` だけです。

[English](README.md) | 日本語

- 運用のルール：[docs/RULES.md](docs/RULES.md)　変更履歴：[CHANGELOG.md](CHANGELOG.md)　安全：[SECURITY.md](SECURITY.md)
- Claude Code からは、スキル `/gemini <依頼>` で使えます。プロジェクトの登録は `/init_cooperation_gemini` です。
- Google・Anthropic の公式のものではありません。

## 構成
```mermaid
flowchart LR
    U([利用者]) -->|"/gemini"| C[Claude Code<br>主担当]
    C -->|依頼| B[gemini_bridge.py<br>窓口]
    B -->|機密を除いた複製| W[(var/work)]
    B -->|権限を絞って起動| A[agy<br>Antigravity CLI]
    A -->|読む| W
    A <-->|専用ツール| T[検索・検査・テスト<br>登録したスキル]
    T -->|複製の中だけ| W
    A <-->|送信| G((Google<br>Gemini))
    A -->|回答・差分・画像| B
    B -->|検査した結果| C
```

| 場所 | 中身 |
|---|---|
| `gemini_bridge.py`・`bridge/` | 窓口と内部モジュール |
| `prompts/`・`config/` | 指示文と設定 |
| `claude/` | `~/.claude` に置くもののひな形 |
| `install.py`・`INSTALL_REQUEST.ja.md` | 導入スクリプトと、Claude Code に渡す依頼書 |
| `tests/`・`tools/` | 自動テストと、公開版を作る道具（導入先には入りません） |

## 導入
必要なもの：Windows 11、Python 3.12 以上（`python` で動くこと）、git、Claude Code、Google アカウント。macOS・Linux は未確認です。

### Claude Code に任せる（おすすめ）
1. Releases の ZIP をダウンロードする（またはこのリポジトリを clone する）。
2. Claude Code に ZIP（またはフォルダ）の場所を伝え、次のように頼む：
   > この ZIP を展開し、中の INSTALL_REQUEST.ja.md の手順で導入してください。

確認が要る場面では Claude が尋ねます。Google へのログインだけは、自分で行ってください。

### 自分で行う
展開したフォルダで、順に実行します。結果は JSON で出ます。

```powershell
python install.py check
```
```powershell
python install.py test
```
```powershell
python install.py install
```

続けて `agy`（約320MB）を[公式の手順](https://antigravity.google/docs/install)で入れ、`agy login` でログインし（Antigravity アプリでログイン済みなら不要）、確かめます：

```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" doctor
```

- 本体は `~/.claude-gemini-bridge` に入ります（`--dest` で変更できます。以下のコマンドは既定の場所で書いています）。展開したフォルダは消してかまいません。
- `~/.claude` には、スキル2つ・エージェント1つを置き、`CLAUDE.md` の末尾に目印つきの節を足します。`CLAUDE_CONFIG_DIR` があれば、その場所を使います。
- 同じ名前のファイルがあると、何も変えずに `conflict` で止まります。`--replace` を付けると、導入先の `backup/` に控えを取って置き換えます。
- `install --dry-run` で、することだけを見られます。

### 更新と削除
新しい版を展開して、もう一度 `python install.py install` を実行すると更新になります（`--dest` を使ったなら、同じ `--dest` を付けます）。設定（`config/`）とログ（`var/`）は残ります。削除：

```powershell
python "$HOME/.claude-gemini-bridge/install.py" uninstall
```

控えがあれば元のファイルに戻します。自分で書き換えたファイル・登録・ログは消さず、`kept_modified`・`left_in_dest` で知らせます。

## 使い方（1行コマンド）
ターミナルでは PowerShell か Git Bash で実行します。

```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" ask "この設計の弱点を調べて" -p C:/path/to/repo --asked
```
```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" image "雨上がりの路地の赤い自転車" --photo --aspect 3:2 -o assets/ --asked
```

| コマンド | すること | 主な引数 |
|---|---|---|
| `ask` | 複製の中のファイル（画像を含む）を `agy` が自分で読み、Web 検索もして答える | `-f ファイル ...`（最初に見せる）、`--edit`（差分ファイルで返す）、`--role 役割`、`--continue ジョブID`（続き） |
| `image` | 画像を作る | `-o 保存先`（プロジェクト内。上書きしない）、`--photo`、`--aspect 16:9`、`--count 1〜4`、`--ref 画像 ...` |
| `batch` | 独立した依頼を同時に動かす（既定で3件ずつ） | 依頼の JSON ファイル |
| `quota` | 利用枠の残りを見る | `--json` |
| `status [ジョブID]` | 実行中・最近のジョブの様子（今の手順・使った道具・経過時間） | `--json` |
| `cancel ジョブID` | 実行中のジョブを、子プロセスごと止める | `--json` |
| `apply ジョブID` | `--edit` の編集案を、対象にまとめて反映する | `--check`（確認だけ）、`--json` |

- 共通：`-p フォルダ`（既定は今いるフォルダ）、`--asked`、`--json`。`ask`・`image` では `--model`・`--effort`・`--timeout 秒`・`--prompt-file ファイル`（長い依頼文）も使えます（`batch` では依頼ごとに `model`・`effort`・`timeout` を書く）。
- `ask`・`image`・`batch` は、`--asked`（ユーザーに頼まれた依頼）を付けるか、自動利用を許可したプロジェクトでだけ動きます。許可は登録の JSON に `"auto": true` を書きます（下の「テストの登録」。省くと `false` に戻ります）。
- `agy` は専用ツール（名前と本文の検索・静的チェック・許可したテスト・登録したスキル）を使えます。関係するファイルが分かっていれば `-f` で指定すると速くなります。
- `--timeout` は3600秒まで指定できます（既定は600秒）。ジョブ ID は、始めに stderr に出ます。
- `apply` は、元のファイルが複製したときのままの場合だけ書きます。1つでも変わっていれば、何も書かずに断ります（`apply_refused`）。機密を伏せた箇所のあるファイル、機密らしい名前のファイル、`.git`、エージェントの設定（`.claude/`・`.agents/`・`.mcp.json` など）も断ります。`AGENTS.md`・`CLAUDE.md` は普通の文書として書けるので、差分を読んで確かめてください。
- 続きを頼むと、複製は最新の内容になります。`agy` が編集済みのファイルだけは残し、警告を出します。続けられるのは3日以内です。
- 画像の枠を使い切ると、復帰時刻を覚え、それまでは `agy` を呼ばずに `quota` で断ります。

`batch` の依頼：
```json
[
  { "prompt": "a.py の問題点を調べて", "files": ["a.py"] },
  { "prompt": "空の入力に対応して", "edit": true },
  { "kind": "image", "prompt": "赤い花", "output": "img/", "photo": true }
]
```
ほかに `project`・`role`・`resume`（続けるジョブ ID）・`aspect`・`count`・`ref`・`model`・`effort`・`timeout` が使えます。

### 役割（`--role`）
| 役割 | 向く仕事 | 編集 | テスト・静的チェック |
|---|---|---|---|
| （省く） | 汎用 | `--edit` のとき | 使える |
| `explorer` | コードの調査 | しない | 使わない |
| `researcher` | Web と資料の調べもの | しない | 使わない |
| `checker` | 誤り・回帰の検査 | しない | 使える |
| `fixer` | 修正して、確かめる | する（`--edit` を兼ねる） | 使える |

続きの依頼で省くと、前の役割を引き継ぎます。

### `agy` にテストの実行を許す
初めは許していません。許すには、`config/local.json` に次を書きます（導入のときは `install.py install --agent-tests on`）。

```json
{ "agent_tests": true }
```

動くのは、下の「テストの登録」で登録したコマンドだけで、複製をさらに写したフォルダで動かします。ただし、**`agy` が書いたコードがあなたの権限で動くことになり、複製の外の読み書きや通信は防げません。** 許したときだけ、静的チェックに mypy とプロジェクトの ruff の設定も使います（mypy は設定でコードを動かせ、ruff は設定で外のファイルを読めるため）。許していなければ、ruff は既定の規則で調べます。

### スキルの登録
手元のプログラムを、`agy` の道具として登録できます。`config/skills.json` を作ります（見本は `config/skills.example.json`）。

```json
{
  "skills": [
    {
      "name": "ocr",
      "description": "画像の文字を読む",
      "guide": "skills/ocr.md",
      "roles": ["general", "explorer"],
      "tools": [
        {
          "name": "ocr_text",
          "description": "画像の文字を読んで返す",
          "argv": ["{python}", "C:/tools/ocr.py", "{file}", "{options}"],
          "params": {
            "file": { "type": "path", "suffixes": [".png", ".jpg"], "required": true },
            "lang": { "type": "enum", "choices": ["ja", "en"], "flag": "--lang" }
          },
          "timeout_sec": 300
        }
      ]
    }
  ]
}
```

| 項目 | 意味 |
|---|---|
| `guide` | `agy` に読ませる手順書（`config/` からの相対パス。省ける） |
| `roles` | 使える役割（`general` は役割なし）。省くとすべて |
| `argv` | 実行する引数の配列。シェルは通さない。バッチファイルは使えない |
| `params` の `type` | `path`（複製の中の既存のもの。`kind`・`suffixes`）、`enum`（`choices`）、`integer`（`min`・`max`）、`boolean`（`flag`）、`string`（`pattern` に全体が一致）、`content`（本文を一時ファイルにして渡す。`suffix`・`forbid`） |
| `flag` | 値の前に付けるオプション名 |
| `timeout_sec`・`max_output_chars`・`ok_codes` | 時間の上限（既定120）、返す文字数の上限（既定20000）、成功とみなす終了コード（既定 `[0]`） |
| `setup` | `{mirror}` を使う道具の準備（`argv` と、できるファイル `creates`）。なければ1回だけ動かす |

`argv` に書ける目印：`{python}`、`{引数の名前}`、`{options}`（`argv` に書いていない `flag` つきの引数をまとめて）、`{tree}`（複製）、`{mirror}`（複製の写し。索引などを書き込む道具用）、`{out}`（作ったものの置き場所。`var/artifacts/<ID>/out/` に写して `outputs` で返す）。

`doctor` で、登録の誤りと、ないファイルを確かめられます。

## 使い方（決まった形の依頼）
リクエストを UTF-8 の JSON ファイルに書いて渡します。PowerShell 5.1 のパイプは日本語が壊れるので、`-`（標準入力）よりファイルを勧めます。

```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" run --request request.json
```

`--dry-run` を付けると、検証と組み立てだけを行います（`agy`・git・テストは動きません）。

```json
{
  "task": "review",
  "project": "C:/path/to/repo",
  "prompt": "変更をレビューしてください",
  "inputs": { "diff_base": "HEAD", "files": ["src/a.py"], "focus": ["バグ", "セキュリティ"] },
  "options": { "timeout_sec": 180 }
}
```

### タスク
| task | 必要な入力 | 返るもの（`data`） |
|---|---|---|
| `summary` | `prompt`、`files` か `diff_base` | `key_points`・`facts`・`inferences`・`omitted`・`unverified` |
| `review` | `prompt`、`files` か `diff_base` | `findings`（重要度・ファイル・行・理由・修正案） |
| `opinion` | `prompt`（`claude_proposal`・`constraints` を勧める） | `verdict`・反例・前提の穴・リスク・代替案・確信度 |
| `test` | `inputs.test`（登録済みの名前） | `test`（終了コード・件数・失敗名）・`hypotheses`・`fix_plan` |
| `regression` | `inputs.test`、`diff_base`（既定 `HEAD`） | `regression.verdict`・`new_failures`・影響とリスク |
| `image` | `prompt`、`options.image` | `images`（保存先・形式・大きさ） |
| `delegate` | `prompt` | `answer` |

### 入力（`inputs`）
`files`、`diff_base`（基準の ref。作業ツリーとの差分と、未追跡の新しいファイルを送る）、`test`、`test_targets`、`claude_proposal`、`constraints`、`focus`、`output_format`

### オプション（`options`）
| 項目 | 意味 |
|---|---|
| `timeout_sec` | 時間の上限。既定はテキスト 180、画像 300、テスト 600 秒。テスト系ではテストの実行に使われ、`agy` の分析にはテキストの既定値が別にかかる |
| `allow_write` | `true` で修正案を差分ファイルに出す（`review`・`test`・`delegate`）。リポジトリは書き換えない |
| `analyze` | `false` でテストだけを動かし、`agy` に何も送らない（`test`・`regression`） |
| `max_output_chars` | 返答の上限。超えた分は `log_dir` の `response.json` にある |
| `model`・`effort` | `agy` のモデルと推論の強さ（一覧は `agy models`） |
| `image` | `name`・`count`（1〜4）・`aspect_ratio`（`16:9`）・`size`（`1024x1024`。目安）・`references`（参照画像）・`photo`・`save_to`（`-o` と同じ） |
| `dry_run` | `--dry-run` と同じ |

### 結果
`status` と窓口の終了コード：

| 終了コード | status | 意味 |
|---|---|---|
| 0 | `ok`・`partial` | 使える結果。`partial` は `warnings` を読む |
| 1 | `error` | 失敗。`error.code` と `error.message` を見る |
| 2 | `error` | リクエストの誤り |
| 3 | `timeout` | 時間切れ |
| 4 | `config_required`・`unsupported` | 設定が要る、または使えない。`error.hint` を見る |

**テストが失敗しても、窓口の終了コードは 0 です。** テストの合否は `exit_code` と `data.test.passed` を見てください。

### テストの登録
登録したテストだけを実行できます。登録先は `config/projects.json`（git 管理外）です。

```json
{
  "project": "C:/path/to/repo",
  "tests": {
    "unit": { "argv": ["python", "-m", "pytest", "-q"], "parser": "auto", "allow_targets": true }
  }
}
```

```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" register --request register.json
```

一覧は `register --list`、削除は `register --remove <パス>` です。

- `test` は実際のリポジトリで、`regression` は `var/work/` に作った複製（基準版と現在版）で動きます。
- 複製には、git で無視しているもの（`.venv`・`node_modules` など）が入りません。必要なら、`argv` に絶対パスの実行ファイルを書いてください。
- 複製の最上位と `src/` は `PYTHONPATH` の先頭に入るので、`pip install -e` した環境でも複製のコードが使われます。それ以外の配置（`packages/*/src` など）や、Python 以外で元のフォルダを指すリンク（`npm link` など）では、元のコードが読まれて判定を誤ることがあります。

### ログの整理
`var/jobs/<ID>/` に、送った内容・応答・テストのログが残ります。画像と修正案は `var/artifacts/<ID>/`、履歴は `var/history.jsonl` です。

```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" cleanup --dry-run
```

`--dry-run` を外すと、30日より古いログを消します。画像と修正案は `--artifacts` を付けたときだけ消します。

## 安全と限界
- **添付した内容は Google に送信されます。** 送ってよい内容だけを指定してください。学習への利用は、Antigravity の設定の Enable Telemetry で止められます。
- `.env*`・秘密鍵・認証情報のファイルは添付しません。キーやトークンの形をした値は、送信と保存の前に伏せます。ただし**マスクは完全ではありません**（独自の形式や、文章に書かれたパスワードは見つけられません）。
- `run` の7タスクと `image` では、`agy` を空のフォルダで動かし、ファイル・コマンド・URL・MCP の道具をすべて拒否します。
- `ask` では、`var/work/<ID>/` に作った複製だけを読ませます（`--edit` のときだけ書き込みも許す）。機密ファイル・`.git`・依存フォルダ・git の無視対象・`agy` の設定（`.agents`・`.claude`・`.mcp.json` など）は複製に入れません。複製の外の読み書き・コマンド・URL の直接取得・ほかの MCP サーバーは拒否し、Web 検索は許します。
- `ask` は、`agy` 用の MCP サーバーを手元で起動します（設定は `var/work/<ID>/.agents/` に置き、`agy` の全体設定は変えません）。出すのは組み込みの道具と登録したスキルだけで、呼び出しはすべて `var/jobs/<ID>/tools.jsonl` に残ります。`agy` は道具の形の控えを `~/.gemini/antigravity-cli/mcp/` に作ります。
- 拒否の規則は実行の直前に作るので、**実行中に複製の外へ新しくできたファイルには及びません**。`agy` が使ったパスを記録から調べ、外を使えていたら `outside_access` にします。
- 規則はその回だけに効き、普段の `agy` の設定は変わりません。`run` での Web 検索は、使わないよう指示するだけです。
- 実行の前後でリポジトリを照合し、変わっていれば `error`（`project_modified`）にします。実行中に人や他の道具が編集した場合も、これになります。git で無視しているファイルは照合しません。
- `agy` は会話の記録（マスク後の内容）と生成画像を `~/.gemini/antigravity-cli/` に残します。`cleanup` では消えないので、`agy conversations clean` を使ってください。
- 登録したテストは、リポジトリのコードをそのまま実行します。`agent_tests` を許すと、`agy` が書き換えたコードも動きます。信頼できるリポジトリだけを登録してください。

### 規約
公式 FAQ（2026-12-26 確認）は、改変していない `agy -p` を別のハーネスから道具・サブエージェントとして呼ぶことを認めています。モデルの中継としての転用と、アカウントの共有は禁止です。一方、フォーラムには「個人向けプランでは対象外」とする 2026-11-23 の回答があり、食い違っています。心配なら <https://antigravity.google/docs/faq> で最新の内容を確かめてください。

## 困ったとき
| 症状 | 対処 |
|---|---|
| `agy_not_found` | 導入する。別の場所に置いたなら `config/config.json` の `agy_command` に絶対パスを書く |
| `auth_required` | ターミナルで `agy login` |
| `quota` | 利用枠の超過。画像は書かれた復帰時刻まで待つ。残りは `gemini_bridge.py quota` で見る |
| `auto_not_allowed` | ユーザーに頼まれた依頼なら `--asked` を付ける。自動で使うなら `auto` を許可する |
| `outside_access` | `agy` が複製の外を読めていた。`log_dir` の記録で内容を確かめる |
| `apply_refused` | 元のファイルが変わったか、伏せた機密がある。差分を見て手で直すか、新しい依頼として頼み直す（`--continue` では、編集済みのファイルが古い版のまま残る） |
| `cancelled` | `cancel` で止めた |
| `bad_config` | `config/` のファイルの誤り。メッセージの場所を直す |
| `busy` | 同じ会話を別の依頼が使用中。終わるのを待つ |
| 続ける会話が見つからない | 3日を過ぎて整理された。新しく依頼する |
| `transient`（画像で `No capacity available`） | Google 側の混雑。時間を空けて1回だけ試す |
| `timeout` | 添付を減らすか、`timeout_sec` を延ばす |
| `not_registered`・`test_not_allowed` | テストを登録する |
| `project_modified` | `data.changed_files` を見る。テストが作るファイルなら `.gitignore` に入れる |
| `partial`（出力の形が違う） | `data.response_excerpt` と `log_dir` の `agy-response.txt` を読む |
| 「上限を超えたため…」の警告 | `agy` は約190KBを超える入力を途中で切るため、160KBに抑えている。対象を分ける |

## 開発
```powershell
python install.py test
```
一時的な仮想環境に pytest を入れ、テストをファイル別に同時に走らせます。1つだけなら `python -m pytest -q tests/test_agent.py` です。テストは偽の `agy` を使うため、Google との通信も利用枠の消費もありません。

公開版は `python tools/make_release.py` で `dist/` に作ります。個人情報が見つかると失敗します。push はしません。

## ライセンス
[MIT](LICENSE)
