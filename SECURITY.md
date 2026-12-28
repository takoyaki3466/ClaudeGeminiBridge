# Security

## Reporting a problem / 問題の報告
Please use **Security → Report a vulnerability** on the GitHub repository (private). If it is not available, open an issue that says only that you found a security problem, without details, secrets or personal data.

GitHub の **Security → Report a vulnerability** から非公開で知らせてください。使えない場合は、詳細・機密・個人情報を書かずに、問題を見つけたことだけを Issue で伝えてください。

Only the latest version is supported. / 対応するのは最新版だけです。

## What to know before use / 使う前に
- Everything you attach, and everything `agy` reads in the copied project, is sent to Google. / 添付した内容と、複製の中で `agy` が読んだ内容は Google に送信されます。
- Secret files are excluded and key-like values are masked, but masking is not perfect. / 機密ファイルは除き、キーの形の値は伏せますが、完全ではありません。
- `agy` runs with commands, URLs, other MCP servers and paths outside the copy denied. Files created outside the copy during a run are not covered; if such access is found in the log, the result is `outside_access`. / コマンド・URL・ほかの MCP サーバー・複製の外は拒否します。実行中に外へ新しくできたファイルには及びません。
- `ask` starts a local MCP server for `agy`. It offers only the built-in tools and the skills you registered, checks every argument, accepts only paths inside the copy, and records every call in `var/jobs/<ID>/`. / `ask` は `agy` 用の MCP サーバーを手元で起動します。出すのは組み込みの道具と登録したスキルだけで、引数を検査し、複製の中のパスだけを受け付け、呼び出しをすべて記録します。
- **If you allow `agent_tests`, code written by `agy` runs with your permissions.** Tests run in a copy, but the rules cannot stop that code from touching files outside the copy or using the network. It is off by default. / **`agent_tests` を許すと、`agy` が書いたコードがあなたの権限で動きます。** 実行は複製の中ですが、複製の外の読み書きや通信は規則では防げません。初めは off です。
- A registered skill runs the program you wrote in `config/skills.json`. Register only programs that are safe with untrusted input. / 登録したスキルは、書いたプログラムをそのまま動かします。信頼できない入力を渡しても安全なものだけを登録してください。
- Registered tests run your repository's code as is. Register only repositories you trust. / 登録したテストはコードをそのまま実行します。信頼できるものだけを登録してください。
- `install.py` writes only to its destination folder and `~/.claude` (`CLAUDE_CONFIG_DIR`), and keeps a backup before it changes an existing file. `install.py test` downloads pytest from PyPI into a temporary virtual environment. / `install.py` は導入先と `~/.claude` だけに書き、既存のファイルは控えを取ってから変えます。`test` は PyPI から pytest を一時的な仮想環境に入れます。
