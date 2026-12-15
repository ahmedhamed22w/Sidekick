# Sidekick

Sidekick monitors GitHub project requirements from Telegram. It can draft new files and edit existing Python files. Confirm publishes one reviewed commit on a new branch. Reject discards the draft. The base branch stays unchanged.

## Preview edits from Telegram

Configure the services below, set `MODE=assisted`, and stop any other copy of the bot. For a test that cannot publish, start the bot in PowerShell with:

```powershell
& .\.venv\Scripts\python.exe -B -m sidekick.bot --preview-only
```

Use `/edit` with one path or up to four comma-separated paths without spaces, followed by the change you want. Select files on the configured `BRANCH`. For example, on the demo repository's main branch:

```text
/edit tests/test_login.py Add a test for a wrong username with the correct password. Keep both existing tests.
```

To try the borrowing example, set `BRANCH=sidekick/r3` for this process before starting it. The borrowing files exist on that branch. Run `$env:BRANCH='sidekick/r3'` in PowerShell before the launch command, then close that PowerShell window after testing to clear the override.

```text
/edit app/borrow.py,tests/test_borrow.py Add return_book(available, book). Reject duplicate returns and test borrowing again.
```

The preview uses a unified diff. Lines starting with minus are removed. Lines starting with plus are added. In preview-only mode there are no publishing buttons for either command. To publish later, restart without the flag and request a new review. Only the requester may approve or reject. Sidekick checks the base commit again and refuses stale edits. It never force-pushes, merges or modifies the original branch.

If a push triggers GitHub Actions, Sidekick checks that specific branch and commit for up to ten minutes and reports the result to Telegram. Keep the bot running during that time. It does not manually dispatch workflows.

## Try R3 on Windows

Run the following commands in PowerShell from the project root. Use Python 3.13 or change the first command to `py -3.12 -m venv .venv` for Python 3.12. After installation the demo and tests run offline without credentials.

The demo prints a complete R3 proposal, simulates approval and saves the sample files in a new temporary directory. Copy the path printed at the end into File Explorer. The sample implements a simple borrowing rule. Borrowing an available book succeeds once and removes it from a set. A second request or an unknown title returns false.

The model response is a fixed example. Telegram, Groq and GitHub requests are simulated. The bot's actual handlers, validation and publish code run. No model-generated program runs in the bot process.

```powershell
py -3.13 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe -B -m demo.try_r3
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

## Connect real services when the team is ready

1. Use the Sidekick folder containing this README. Copy `.env.example` to `.env` and edit only the copy. Keep the file private. Replace any previously shared tokens, including the Telegram token, before using them. [Telegram token management](https://core.telegram.org/bots/features#generating-an-authentication-token).
2. Set `REPO` to the monitored repository, for example `ahmedhamed22w/library-demo`. Set `BRANCH=main`. Enter `TELEGRAM_TOKEN` and the numeric `TELEGRAM_CHAT_ID` of the intended chat. Use a GitHub token restricted to the monitored repository. Start with read access to Contents and Actions. Set `GITHUB_TOKEN`. The monitor reads `requirements.yaml` at the root of that repository.
3. Keep `MODE=warn_only` for read-only monitoring. The monitor also works without a Groq key. For chat and proposals add `GROQ_API_KEY` privately. The default `GROQ_MODEL=openai/gpt-oss-20b` uses [Groq structured outputs](https://console.groq.com/docs/structured-outputs). Check your model access and API costs first.
4. For publishing, switch to `MODE=assisted` and allow Contents write for that demo repository. In a group, set `TELEGRAM_APPROVER_IDS` to a comma-separated list of trusted numeric Telegram user IDs. If blank, any human in the configured chat can request a draft and approve their own request. Only the original requester can confirm or reject a draft.
5. Stop other copies of the bot. In PowerShell run `& .\.venv\Scripts\python.exe -B -m sidekick.bot`. This connects to Telegram, refreshes the command list and begins polling. Stop it with Ctrl+C. Restart after configuration changes.

## What to type in the configured Telegram chat

- `/status` shows statuses for the configured base branch.
- `/gaps` lists missing checks and owners.
- `/propose R3 Implement borrow(available, book) for a set of book titles. Remove an available book and return True, otherwise return False. Test both outcomes.` generates a preview in assisted mode.
- **Reject** discards the draft. **Confirm** sends the exact reviewed files to a new GitHub branch and returns a commit link. Inspect the diff and CI on GitHub. An existing branch such as `sidekick/r3` is preserved and a fresh suffix is used. Changes on the new branch do not count as complete on main until merged.
- A normal mention or reply uses the separate chat feature. It cannot publish files.

## Boundaries

`/propose` creates new `app/*.py`, `tests/test_*.py` and `docs/*.md` files one directory deep. It sends requirement metadata and your instructions to Groq. `/edit` sends the **full contents** of the selected Python files under `app/` and `tests/` to Groq and shows the diff in the configured chat. Use only code you can share with both. Chat sends recent conversation context. Do not include secrets.

Edits support regular UTF-8 Python files up to 12 KB in total. Each selected file must change. The 60-line edit budget counts additions plus deletions. A preview must fit a single Telegram message. For larger requests, ask for one focused change at a time.

The bot checks the paths, syntax, line count and basic test structure. Review all code before approving because GitHub Actions may run the new files. Syntax checks do not prove correctness or safety. No automatic merge, pull request or execution of model output occurs here. The monitor still uses a whole-suite CI result. Pending previews live in memory and expire on restart.

If a base branch changes or a file appears, request a new preview. If a publish cannot be confirmed, check the named branch on GitHub before retrying. A rejected Groq key or unavailable model affects chat and proposals. The offline demo remains available.
