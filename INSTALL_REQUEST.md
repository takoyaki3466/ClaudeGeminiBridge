# Install request (for Claude Code)

[日本語](INSTALL_REQUEST.ja.md)

**For the user**: tell Claude Code where the ZIP (or the extracted folder) is, and say "Install this by following INSTALL_REQUEST.md inside it." By asking, you allow the following:

- Put the program in `~/.claude-gemini-bridge`; put two skills and one agent in `~/.claude`, and add one section to the end of `CLAUDE.md`
- Install pytest from PyPI into a temporary virtual environment for the tests (removed afterwards)
- Send one dummy file containing a passphrase to Google, once, as the final check (uses a little of your quota)

---

The rest is a request to Claude Code. Work from top to bottom, and stop whenever a stop condition applies. `install.py` prints JSON; its messages are in Japanese, so explain them in the user's language.

## Rules
- Write only to the extraction folder, the destination, `~/.claude`, and the temporary folder of step 9. Never edit files in `~/.claude` by hand; always use `install.py`.
- Always ask the user before: installing `agy` (about 320 MB), installing Python or git, using `--replace`, letting `agy` run tests (step 5).
- The user signs in to Google. Never ask for, or type, passwords or verification codes.
- Send nothing to Google except the dummy file allowed above.

## Steps
1. **Extract**: extract a ZIP into a new, empty folder and go to the `claude-gemini-bridge` folder in it. If it is already a folder, use it as is.
2. **Review**: read `install.py` and `claude/`, and confirm that they do not write or connect to anything not described here.
3. **Check the environment**: `python install.py check`
   - `needs_action`: explain `problems` and ask before installing anything. Then run it again.
   - `conflict`: show the files in `plan.conflicts` and let the user choose: back up and replace (`--replace`), or cancel.
   - If `hints` says that `agy` is missing, you can still continue.
4. **Test**: `python install.py test` (takes a few minutes; run it in the background). Continue if `status` is `ok`.
5. **Ask about running tests**: show this explanation as it is, and let the user choose "No (recommended)" or "Yes". For an update, `plan.agent_tests` in the result of `check` is the current setting; mention it.
   > May `agy` (Gemini) run your registered tests? If you allow it, `agy` can check its own changes with the tests. But **code written by `agy` then runs on this PC with your permissions**. The rules cannot stop that code from reading or writing files outside the copy, or from using the network. Only the test commands you registered can be started, but `agy` can change the code that the tests load. You can change this later.
6. **Install**: `python install.py install --agent-tests off` (use `on` only if the user said yes; add `--replace` only if the user agreed). `bridge` in the result is the path of the bridge, written `<B>` below.
7. **Install `agy` and sign in**: if `agy` is missing, ask first, and use only the official instructions (<https://antigravity.google/docs/install>). Have the user run `agy login` in a terminal, and wait until they are done.
8. **Check the connection**: `python "<B>" doctor`. Continue if `status` is `ok`. If it is `config_required`, explain `hints` and go back to step 7.
9. **Try it for real**: in a new temporary folder, create `memo.txt` with one random passphrase, and run this once. It works if the answer contains the passphrase. Delete the temporary folder afterwards.
   ```
   python "<B>" ask "Answer only with the passphrase written in memo.txt" -p "<temporary folder>" -f memo.txt --asked --timeout 300
   ```
10. **Report**: tell the user in the chat, using the template below.

## Stop conditions
- The files you reviewed write or connect to something not described here
- A test failed (explain the main points of `output` in `files`; do not skip ahead and install)
- `install` returned `error` (use `not_restored` to tell whether everything was put back)
- The user declined something you asked
- The same failure happened twice

When you stop, say how far you got, what happened, and what can be done next. To undo a finished install, use `python install.py uninstall`.

## Report template
```
The installation is finished.
- Location: <dest> (version <version>)
- Tests: <passed> passed / <skipped> skipped
- Added to ~/.claude: <list in "write">
- Backups: <list in "backup", or "none">
- Tests run by agy: <allowed / not allowed> (to change it, set agent_tests in <dest>/config/local.json to true / false)
- Connection: signed in; real check <succeeded / failed, and why>

How to use: in a new session, "/gemini find the weak points of this design". To register a project: /init_cooperation_gemini.
What you send goes to Google. Do not use it with confidential files.
To remove: python "<dest>/install.py" uninstall
```
Report steps that were skipped or failed exactly as they happened.
