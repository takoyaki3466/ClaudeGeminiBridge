# Changelog

## 1.1.0 - 2026-12-28
- `ask` now gives `agy` its own tools through a local MCP server: `find_files`, `search_text`, `check_code`, and `run_tests` (only if you allow it) / `ask` で専用ツールが使えるようになりました
- Register your own tools and guides as skills in `config/skills.json` / 自分の道具と手順書をスキルとして登録できます
- `ask --role explorer|researcher|checker|fixer` / 役割の指定
- `status`, `cancel` and `apply` / 途中経過・中断・編集案の反映
- `install.py install --agent-tests on|off` (default: off) / `agy` にテストの実行を許すかの設定（初めは off）
- Files made by tools are returned in `outputs`. A top-level folder named `_out` in your project is no longer copied / 道具が作ったファイルを `outputs` で返します。最上位の `_out` フォルダは複製に入りません
- Checked with the real `agy` 1.6.4: that a local MCP server is started, that allowed tools work, and that shell commands, other MCP servers and files outside are refused. **Roles, `cancel`, `apply` and each skill were tested only with a fake `agy`.** / 実機の `agy` で確かめたのは、専用ツールの仕組みと拒否の規則だけです。役割・中断・反映・スキルごとの動作は、偽の `agy` でだけ確かめています

## 1.0.0 - 2026-12-27
- First public release / 最初の公開版
- One-line commands: `ask`, `image`, `batch`, `quota`; JSON tasks: `run`
- Claude Code skills `/gemini` and `/init_cooperation_gemini`, and the `gemini` agent
- `install.py` (`check`, `test`, `install`, `uninstall`) and install requests for Claude Code
