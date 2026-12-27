# Security

## Reporting a problem / 問題の報告
Please use **Security → Report a vulnerability** on the GitHub repository (private). If it is not available, open an issue that says only that you found a security problem, without details, secrets or personal data.

GitHub の **Security → Report a vulnerability** から非公開で知らせてください。使えない場合は、詳細・機密・個人情報を書かずに、問題を見つけたことだけを Issue で伝えてください。

Only the latest version is supported. / 対応するのは最新版だけです。

## What to know before use / 使う前に
- Everything you attach, and everything `agy` reads in the copied project, is sent to Google. / 添付した内容と、複製の中で `agy` が読んだ内容は Google に送信されます。
- Secret files are excluded and key-like values are masked, but masking is not perfect. / 機密ファイルは除き、キーの形の値は伏せますが、完全ではありません。
- `agy` runs with commands, URLs, MCP and paths outside the copy denied. Files created outside the copy during a run are not covered; if such access is found in the log, the result is `outside_access`. / コマンド・URL・MCP・複製の外は拒否します。実行中に外へ新しくできたファイルには及びません。
- Registered tests run your repository's code as is. Register only repositories you trust. / 登録したテストはコードをそのまま実行します。信頼できるものだけを登録してください。
- `install.py` writes only to its destination folder and `~/.claude` (`CLAUDE_CONFIG_DIR`), and keeps a backup before it changes an existing file. `install.py test` downloads pytest from PyPI into a temporary virtual environment. / `install.py` は導入先と `~/.claude` だけに書き、既存のファイルは控えを取ってから変えます。`test` は PyPI から pytest を一時的な仮想環境に入れます。
