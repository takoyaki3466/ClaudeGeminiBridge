---
name: gemini
description: Gemini（Antigravity CLI の agy）に、調査・編集案・画像を見せる質問・画像生成・コードレビュー・第3者意見・テスト代行・回帰テストを任せる。ユーザーが Gemini や agy を使うよう頼んだとき、聞き取りで Gemini 連携が選ばれた作業、自動利用（auto）を許可したプロジェクトで使い、/gemini <依頼> でも呼べる。それ以外では使わない（内容が Google に送信されるため）。
---

# gemini

窓口：`B = {{BRIDGE_HOME}}/gemini_bridge.py`。`agy` は直接呼ばない。
項目の詳細は `{{BRIDGE_HOME}}/README.ja.md` の「使い方」、守ることは同 `docs/RULES.md`（最初に1回読む）。

## 基本：1行コマンド
依頼が空なら、何を任せるかを聞いて止まる。`-p` を省くと、今いるフォルダが対象になる。
```
python "<B>" ask "依頼" [-p フォルダ] [-f ファイル ...] [--role 役割] [--edit] [--continue ジョブID]
python "<B>" image "内容" [-o 保存先] [--photo] [--aspect 16:9] [--count 2] [--ref 画像 ...]
python "<B>" batch 依頼.json      # 独立した依頼を同時に
python "<B>" quota                # 利用枠の残り
python "<B>" status [ジョブID]      # 途中経過（ID は実行の始めに stderr に出る）
python "<B>" cancel ジョブID        # 中断
python "<B>" apply ジョブID [--check]   # 編集案を反映（元のファイルが変わっていれば断る）
```
- `ask`：`agy` が対象の複製の中で、自分でファイルを読み、Web 検索もして答える。検索・静的チェック・登録したスキル（OCR など）・許可されていればテストも、自分で使える。関係するファイルが分かっていれば `-f` で渡すと速い。スクリーンショットなどの画像も `-f` で見せられる。
- `--role`：`explorer`（コードの調査）・`researcher`（Web と資料）・`checker`（検査）・`fixer`（修正して確かめる。`--edit` を兼ねる）。迷えば省く。続きの依頼では引き継ぐ。
- `--edit`：複製を編集させ、差分ファイルで返す。**差分を読んで確かめてから** `apply` で反映し、自分でテストを動かす。一部だけ採るなら、自分で編集する。
- スキルが作った画像・文書は「成果物」に場所が出る。
- `image`：写実的な写真は `--photo`。`-o` はプロジェクトの中だけで、上書きしない。
- `batch` の中身：`[{"prompt": "…", "files": ["a.py"]}, {"kind": "image", "prompt": "…", "output": "img/", "photo": true}]`（ほかに `project`・`role`・`edit`・`resume`・`aspect`・`count`・`ref`）。
- 共通：`--asked`・`--json`。`ask`・`image` では `--model`・`--effort`・`--timeout 秒`・`--prompt-file`（長い依頼文）も使える（`batch` では依頼ごとに `model`・`effort`・`timeout` を書く）。
- **`--asked` は、ユーザーがこの依頼か作業で Gemini を使うと言ったときだけ付ける。** 付けずに `auto_not_allowed` で断られたら、自分の判断で付け直さず、ユーザーに聞く。
- 時間がかかる（ふつう 10 秒〜2 分、既定の上限 10 分。`--timeout` で 3600 秒まで）。`run_in_background` で動かし、待つ間は別の作業を進める（前面で動かすなら、Bash より先に終わるよう `--timeout 500` を付ける）。Agent ツールの `gemini` に任せてもよい（ユーザーに頼まれた依頼なら、そう書く）。
- 送ってよいか迷う内容（個人情報・機密・教材など）は、先に AskUserQuestion で確かめる。
- 返答は**実際のファイルとテストで裏を取ってから**使い、Gemini の意見と自分で確かめたことを分けて報告する。

## 決まった形の依頼（要約・レビュー・第3者意見・テスト・回帰テスト）
結果を決まった項目の JSON で受け取りたいときと、登録済みのテストを動かすときに使う。
1. 依頼からタスクを1つ選ぶ：`summary`（要約）／`review`（コードチェック）／`opinion`（第3者意見）／`test`（テスト代行）／`regression`（回帰テスト）。
2. 送るファイルを必要な分だけに絞る。個人情報・機密・教材など、送ってよいか迷う内容があれば、AskUserQuestion で確かめる。
3. リクエストを UTF-8 の JSON で、スクラッチパッドに Write で書く（リポジトリには残さない）：
   ```json
   {
     "task": "review",
     "project": "<対象リポジトリの絶対パス>",
     "prompt": "<依頼>",
     "inputs": {"files": [], "diff_base": "HEAD", "claude_proposal": "<自分の案>", "constraints": []},
     "options": {"timeout_sec": 180}
   }
   ```
   使わない項目は省く（空文字列や未知の項目はエラーになる）。
4. 実行する：`python "<B>" run --request "<file>"`。Bash の timeout は `timeout_sec` より60秒以上長くする。`test`・`regression` はさらに180秒足し、10分を超えそうなら `run_in_background` を使う。
5. `status`・`warnings`・`data` を読み、**実際のファイルとテストで裏を取ってから**使う。報告では、Gemini の意見と、自分で確かめたことを分けて書く。

## うまくいかないとき
- 終了コード 2：`error.message` に従ってリクエストを直す。
- `apply_refused`：何も書かれていない。理由を見て、手で直すか、新しい依頼として頼み直す（`--continue` では直らない）。
- `quota`：書かれた復帰時刻まで、画像を頼まない。`outside_access`：複製の外を読まれた可能性がある。すぐユーザーに知らせる。
- 終了コード 4：`error.hint` をユーザーに伝える。`not_registered`・`test_not_allowed` なら `/init_cooperation_gemini` を案内する。
- それ以外の失敗・時間切れ：同じ依頼を繰り返さず、状況を伝えて Claude だけで続ける。
- 環境の確認：`python "<B>" doctor`
