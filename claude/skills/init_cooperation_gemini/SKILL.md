---
name: init_cooperation_gemini
description: 現在のプロジェクトを Gemini 連携（gemini_bridge）に登録し、実行を許可するテストを決めて、AGENTS.md に1行追記する
disable-model-invocation: true
---

# init_cooperation_gemini

ユーザーが `/init_cooperation_gemini` と入力したときだけ、以下の手順で進める。
窓口：`B = {{BRIDGE_HOME}}/gemini_bridge.py`

1. 確認：`python "<B>" doctor` と `python "<B>" register --list`。`config_required` なら `hints` を伝える（登録は続けてよい）。すでに登録があれば、内容を見せて更新かを確かめる（登録は上書きになるので、残すテストも含めて書く）。
2. テストの候補を設定ファイルから探す（読むだけ。実行しない）：`pyproject.toml`・`pytest.ini`・`package.json` の scripts・`go.mod`・`gradlew` など。
3. AskUserQuestion で、次を聞く。
   - **許可するテスト**（multiSelect。候補の `argv` をそのまま見せる。「テストは登録しない」も入れる）。登録したコマンドは、このリポジトリのコードを実行できることを書く。`doctor` の `agent_tests` が `true` なら、`agy` も自分の編集を確かめるためにこのテストを動かせること（`agy` が書いたコードが利用者の権限で動き、複製の外の読み書きや通信は防げないこと）も書く。
   - **自動利用（`auto`）を許可するか**（「許可しない（推奨）」を先頭に置く）。許可すると、ユーザーが頼まなくても Claude の判断で `ask`・`image`・`batch` を使い、このプロジェクトのファイルの内容が Google に送信されることを書く。
   - **`AGENTS.md` に1行追記するか**（追記する行を preview で見せる。`AGENTS.md` がなければ聞かない）。
4. 登録の JSON をスクラッチパッドに書き、`python "<B>" register --request "<file>"` を実行する：
   ```json
   {
     "project": "<プロジェクトの絶対パス>",
     "auto": false,
     "tests": {
       "unit": {"argv": ["python", "-m", "pytest", "-q"], "cwd": ".", "parser": "auto", "allow_targets": true, "timeout_sec": 600}
     }
   }
   ```
   - `auto` は、3 で許可されたときだけ `true` にする（省くと `false` に戻る）。中のフォルダにも効く。
   - `argv` は引数の配列（シェルの1行にしない）。`parser` は `auto`・`pytest`・`unittest`・`jest`・`go`・`none`。
   - `allow_targets` は、対象のファイルを後ろに足せるコマンドだけ `true` にする。
   - 回帰テストの複製には `.venv`・`node_modules` が入らない。仮想環境を使うなら、`argv` の先頭を `.venv` の python の絶対パスにする。
5. 追記が選ばれたときだけ、`AGENTS.md` の運用ルールの末尾に次を足す：
   `- Gemini 連携：登録済み（テスト: <名前>）。使うのは、ユーザーが頼んだときか、聞き取りで選ばれた作業だけ。手順は /gemini。`（`auto` を許可したなら、2文目を「自動利用：許可済み。」にする）
6. 確かめる：`{"task": "test", "project": "…", "inputs": {"test": "<名前>"}}` を `--dry-run` で実行し、`test_command` が正しいことを見る。登録した内容を5行以内で報告する。
