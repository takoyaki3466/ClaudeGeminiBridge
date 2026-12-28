# claude-gemini-bridge

English | [日本語](README.ja.md)

A small bridge that lets **Claude Code** (in charge) hand work to **Gemini** through the Antigravity CLI (`agy`): research, edit proposals, questions about images, image generation, code review, second opinions and test analysis. Claude Code talks only to `gemini_bridge.py`, never to `agy` directly.

- In Claude Code, use the skill `/gemini <request>`. Register a project with `/init_cooperation_gemini`.
- **The skills, the rules and the messages of the bridge are in Japanese.** Claude Code understands them and answers in your language; the output in a terminal is Japanese.
- Not an official product of Google or Anthropic.
- [Changelog](CHANGELOG.md) · [Security](SECURITY.md) · [Rules for Claude Code (Japanese)](docs/RULES.md)

## How it works
```mermaid
flowchart LR
    U([You]) -->|"/gemini"| C[Claude Code<br>in charge]
    C -->|request| B[gemini_bridge.py<br>the bridge]
    B -->|copy without secrets| W[(var/work)]
    B -->|restricted permissions| A[agy<br>Antigravity CLI]
    A -->|reads| W
    A <-->|own tools| T[search, checks, tests<br>registered skills]
    T -->|only inside the copy| W
    A <-->|sends| G((Google<br>Gemini))
    A -->|answer, diff, images| B
    B -->|checked result| C
```

| Path | Contents |
|---|---|
| `gemini_bridge.py`, `bridge/` | The bridge and its modules |
| `prompts/`, `config/` | Instructions for Gemini, and settings |
| `claude/` | Templates for the files placed in `~/.claude` |
| `install.py`, `INSTALL_REQUEST.md` | The installer, and the request to give to Claude Code |
| `tests/`, `tools/` | Automated tests and the release tool (not copied to the destination) |

## Installation (導入)
You need Windows 11, Python 3.12 or later (as `python`), git, Claude Code and a Google account. macOS and Linux are untested.

### Let Claude Code do it (recommended)
1. Download the ZIP from Releases, or clone this repository.
2. Tell Claude Code where it is, and ask:
   > Extract this ZIP and install it by following INSTALL_REQUEST.md inside it.

Claude asks you when it needs a decision. Only the Google sign-in is yours to do.

### Do it yourself
Run these in the extracted folder. The results are JSON.

```powershell
python install.py check
```
```powershell
python install.py test
```
```powershell
python install.py install
```

Then install `agy` (about 320 MB) with the [official instructions](https://antigravity.google/docs/install), sign in with `agy login` (not needed if you are signed in to the Antigravity app), and check:

```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" doctor
```

- The program goes to `~/.claude-gemini-bridge` (change it with `--dest`; the commands below use the default). You can delete the extracted folder.
- Two skills and one agent go to `~/.claude`, and a marked section is added to the end of `CLAUDE.md`. If `CLAUDE_CONFIG_DIR` is set, that folder is used instead.
- If a file with the same name exists, nothing is changed and the result is `conflict`. With `--replace`, the file is backed up to `backup/` in the destination and then replaced.
- `install --dry-run` only shows what would happen.

### Update and remove
Extract the new version and run `python install.py install` again (with the same `--dest`, if you used one). Your settings (`config/`) and logs (`var/`) are kept. To remove:

```powershell
python "$HOME/.claude-gemini-bridge/install.py" uninstall
```

Backed-up files are restored. Files you changed, registrations and logs are not deleted; they are listed in `kept_modified` and `left_in_dest`.

## Usage
Run the commands in PowerShell or Git Bash.

```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" ask "Find the weak points of this design" -p C:/path/to/repo --asked
```
```powershell
python "$HOME/.claude-gemini-bridge/gemini_bridge.py" image "A red bicycle in an alley after rain" --photo --aspect 3:2 -o assets/ --asked
```

| Command | What it does | Main options |
|---|---|---|
| `ask` | `agy` reads files (and images) in a copy of the project, searches the web and answers | `-f FILE ...` (show first), `--edit` (returns a diff file), `--role ROLE`, `--continue JOB_ID` |
| `image` | Creates images | `-o PATH` (inside the project, never overwrites), `--photo`, `--aspect 16:9`, `--count 1-4`, `--ref IMAGE ...` |
| `batch` | Runs independent requests at the same time (3 by default) | a JSON file |
| `quota` | Shows the remaining quota | `--json` |
| `status [JOB_ID]` | Shows running and recent jobs: current step, tools used, time | `--json` |
| `cancel JOB_ID` | Stops a running job and its child processes | `--json` |
| `apply JOB_ID` | Writes the edits of `--edit` to your project, all or nothing | `--check` (only checks), `--json` |
| `run` | Runs a task with a fixed JSON result: `summary`, `review`, `opinion`, `test`, `regression`, `image`, `delegate` | `--request FILE`, `--dry-run` |
| `register` | Registers a project, its allowed tests and automatic use | `--request FILE`, `--list`, `--remove PATH` |
| `doctor` / `cleanup` | Checks the environment / deletes old logs | `cleanup --dry-run`, `--artifacts` |

- Common options: `-p FOLDER` (default: current folder), `--json`. `ask` and `image` also take `--model`, `--effort`, `--timeout SECONDS` and `--prompt-file FILE`; in a `batch` file, write `model`, `effort` and `timeout` for each request.
- `ask`, `image` and `batch` run only with `--asked` (you asked for it), or in a project where you allowed automatic use (`"auto": true` in the registration).
- `agy` gets its own tools: file and text search, static checks, the tests you allowed, and the skills you registered. Passing the relevant files with `-f` still makes it faster.
- `--timeout` can be up to 3600 seconds (default 600). The job ID is printed to stderr at the start.
- Diffs are applied only by `apply`, and only if your files are still the same as when they were copied. If even one has changed, nothing is written (`apply_refused`). Files with masked secrets, secret-looking names, `.git` and agent settings (`.claude/`, `.agents/`, `.mcp.json`) are refused too. `AGENTS.md` and `CLAUDE.md` are treated as normal documents, so read the diff first.

Roles (`--role`): `explorer` (reads code), `researcher` (web and documents), `checker` (finds mistakes; can use checks and tests), `fixer` (edits and verifies; includes `--edit`). Without a role, all tools are available. A continued request keeps the role.

**Letting `agy` run tests** is off by default. To allow it, write `{ "agent_tests": true }` in `config/local.json`, or install with `--agent-tests on`. Only registered test commands can be started, in a copy; but **code written by `agy` then runs with your permissions, and the rules cannot stop it from using files outside the copy or the network.**

**Skills** are your own programs, offered to `agy` as tools. Describe them in `config/skills.json` (example: `config/skills.example.json`): the argument list to run (no shell), and a type for each parameter (`path`, `enum`, `integer`, `boolean`, `string`, `content`). Markers in `argv`: `{python}`, `{parameter}`, `{options}`, `{tree}`, `{mirror}`, `{out}`. `doctor` checks the file. All fields are described in the [Japanese README](README.ja.md).

A `batch` file:
```json
[
  { "prompt": "Find problems in a.py", "files": ["a.py"] },
  { "prompt": "Handle empty input", "edit": true },
  { "kind": "image", "prompt": "A red flower", "output": "img/", "photo": true }
]
```

A `run` request:
```json
{
  "task": "review",
  "project": "C:/path/to/repo",
  "prompt": "Please review the changes",
  "inputs": { "diff_base": "HEAD", "files": ["src/a.py"] },
  "options": { "timeout_sec": 180 }
}
```

A registration:
```json
{
  "project": "C:/path/to/repo",
  "auto": false,
  "tests": {
    "unit": { "argv": ["python", "-m", "pytest", "-q"], "parser": "auto", "allow_targets": true }
  }
}
```

Exit codes: 0 = usable result (even if your tests failed; see `data.test.passed`), 1 = failed, 2 = bad request, 3 = timeout, 4 = setup needed or unsupported. All fields of `run` are described in the [Japanese README](README.ja.md).

## Safety and limits
- **What you attach, and what `agy` reads in the copy, is sent to Google.** You can turn off its use for training with Enable Telemetry in the Antigravity settings.
- `.env*`, private keys and credential files are never attached or copied. Values that look like keys are masked before sending and saving, but **masking is not perfect**.
- `ask` works on a copy in `var/work/`. Access outside the copy, commands, URLs and other MCP servers are denied; web search is allowed. The rules are made just before each run, so they do not cover files created outside the copy during it. If the log shows access outside, the result is `outside_access`.
- `ask` starts a local MCP server for `agy`. Its settings are in `var/work/<ID>/.agents/`; your global `agy` settings are not changed. Every call is recorded in `var/jobs/<ID>/tools.jsonl`. `agy` keeps a cache of the tool descriptions in `~/.gemini/antigravity-cli/mcp/`.
- Your repository is compared before and after each run. A change gives `project_modified`.
- `agy` keeps conversations and images in `~/.gemini/antigravity-cli/`. `cleanup` does not delete them; use `agy conversations clean`.
- Registered tests run your repository's code as is. Register only repositories you trust.
- Terms: the official FAQ (checked 2026-12-26) allows calling an unmodified `agy -p` from another harness as a tool or subagent, and forbids using it to relay model access and sharing accounts. A forum reply of 2026-11-23 says otherwise for personal plans. Check the [current FAQ](https://antigravity.google/docs/faq) if this matters to you.

## Troubleshooting
| Symptom | What to do |
|---|---|
| `agy_not_found` | Install `agy`, or write its full path to `agy_command` in `config/config.json` |
| `auth_required` | Run `agy login` in a terminal |
| `quota` | Wait until the time shown |
| `auto_not_allowed` | Add `--asked` if you asked for it, or allow `auto` for the project |
| `outside_access` | Check what was read in `log_dir` |
| `apply_refused` | Your files changed, or contain masked secrets. Apply the diff by hand, or ask again as a new request (`--continue` keeps the old version of edited files) |
| `bad_config` | Fix the file in `config/` named in the message |
| `timeout` | Attach less, or allow more time |
| `not_registered`, `test_not_allowed` | Register the test |
| `project_modified` | See `data.changed_files`; add files made by tests to `.gitignore` |

## Development
```powershell
python install.py test
```
This installs pytest into a temporary virtual environment and runs the test files in parallel. The tests use a fake `agy`: no connection to Google and no quota.

`python tools/make_release.py` builds the public folder and the ZIP in `dist/`. It fails if it finds personal information, and never pushes.

## License
[MIT](LICENSE)
