# 導入の依頼書（Claude Code 向け）

[English](INSTALL_REQUEST.md)

**使う人へ**：Claude Code に ZIP（または展開したフォルダ）の場所を伝え、「中の INSTALL_REQUEST.ja.md の手順で導入してください」と頼んでください。頼むと、次のことを認めたことになります。

- 本体を `~/.claude-gemini-bridge` に置く。`~/.claude` にスキル2つ・エージェント1つを置き、`CLAUDE.md` の末尾に節を1つ足す
- テストのため、PyPI から pytest を一時的な仮想環境に入れる（終わると消えます）
- 最後の確認で、合言葉を書いたダミーのファイルを1回だけ Google に送る（利用枠を少し使います）

---

ここから先は Claude Code への依頼です。上から順に進め、どの段階でも「止まる条件」に当たったら止まってください。`install.py` の結果は JSON です。

## 守ること
- 書き込むのは、展開先・導入先・`~/.claude`・手順8の一時フォルダだけにする。`~/.claude` のファイルを手で直さず、必ず `install.py` を使う。
- 次は、必ず先に利用者に確認する：`agy` の導入（約320MB）、Python・git の導入、`--replace` の使用。
- Google へのログインは利用者が行う。パスワードや認証コードを尋ねない。代わりに入力しない。
- 上で認められたダミーのファイルのほかは、何も Google に送らない。

## 手順
1. **展開**：ZIP なら、新しい空のフォルダに展開し、`claude-gemini-bridge` フォルダに移る。すでにフォルダなら、そのまま使う。
2. **中身の確認**：`install.py` と `claude/` を読み、この依頼書に書かれていない場所への書き込みや通信がないことを確かめる。
3. **環境の確認**：`python install.py check`
   - `needs_action`：`problems` を伝え、入れてよいか確認する。入れたら、もう一度行う。
   - `conflict`：`plan.conflicts` のファイルを見せ、「控えを取って置き換える（`--replace`）／やめる」を選んでもらう。
   - `hints` に `agy` がないと出ても、このまま進んでよい。
4. **テスト**：`python install.py test`（数分かかるので、バックグラウンドで動かす）。`status` が `ok` なら次へ。
5. **導入**：`python install.py install`（置き換えが認められたときだけ `--replace` を付ける）。結果の `bridge` が窓口のパスで、以下 `<B>` と書く。
6. **`agy` の導入とログイン**：`agy` がなければ、確認を取り、公式の手順（<https://antigravity.google/docs/install>）だけを使って入れる。ログインは、利用者にターミナルで `agy login` を実行してもらい、終わるのを待つ。
7. **接続の確認**：`python "<B>" doctor`。`status` が `ok` なら次へ。`config_required` なら `hints` を伝え、6 に戻る。
8. **実機の確認**：新しい一時フォルダに、でたらめな合言葉を1つ書いた `memo.txt` を作り、1回だけ実行する。回答に合言葉があれば成功。終わったら一時フォルダを消す。
   ```
   python "<B>" ask "memo.txt に書かれた合言葉だけを答えてください" -p "<一時フォルダ>" -f memo.txt --asked --timeout 300
   ```
9. **お知らせ**：下のひな形で、チャットに知らせる。

## 止まる条件
- 確認した中身に、この依頼書にない書き込み・通信がある
- テストが失敗した（`files` の `output` の要点を伝える。飛ばして導入しない）
- `install` が `error` を返した（元に戻っているかを `not_restored` で確かめて伝える）
- 利用者が確認を断った
- 同じ失敗が2回続いた

止まったら、どこまで終わったか、何が起きたか、次にできることを伝える。導入した後で取り消すときは `python install.py uninstall` を使う。

## お知らせのひな形
```
導入が終わりました。
- 場所：<dest>（版：<version>）
- テスト：<passed> 件合格 / <skipped> 件省略
- ~/.claude に置いたもの：<write の一覧>
- 控え：<backup の一覧。なければ「なし」>
- 接続：ログイン済み、実機の確認 <成功 / 失敗とその理由>

使い方：新しいセッションで「/gemini この設計の弱点を調べて」。プロジェクトの登録は /init_cooperation_gemini です。
送った内容は Google に送信されます。機密のファイルでは使わないでください。
削除：python "<dest>/install.py" uninstall
```
行わなかった段階、失敗した段階は、そのとおりに書く。
