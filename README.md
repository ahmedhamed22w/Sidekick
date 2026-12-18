# sidekick_agents: the four-agent system

Monitor, Communication, Helper and Verifier. Each agent has its own inbox queue and they talk only through typed messages (`messages.py`). Groq is used by the Helper only (`llm.py`).

    Monitor --GapReport--> Communication --(human Confirm)--> Helper --DraftReady--> Verifier
                                                                ^------ Verdict -------'
                                          <-------- Published / Failed -------- Helper

| Agent | Does | Never does |
|---|---|---|
| Monitor | Reads the repo and CI, decides met / partial / missing / failing with plain rules | Use a model |
| Communication | Warns with templates, asks for Confirm/Reject, logs everything, spam control | Let anyone but the requester decide |
| Helper | After Confirm only: asks Groq for the files, publishes a verified draft to a new branch | Edit existing files, touch the base branch |
| Verifier | Audits the draft against the confirmed contract, then red/green tests | Publish or talk to the human |

Verifier checks: exact files of the contract, no existing file overwritten, size limit, syntax, forbidden imports/calls, invented modules or names, tests contain assertions, doc headings and false "tests passed" claims. Then it runs the tests twice: they must FAIL without the new code (red) and PASS with it (green). A failed draft goes back to the Helper with the exact problems, up to 3 attempts, then nothing is published.

Warn-only mode registers only Monitor and Communication.

## Talks like a teammate (assisted mode)
- **Plain words, no commands.** "what's missing?", "can you write R4? it should ...", "confirm". Rules pick the action
  (`intent.py`); a model only helps with odd phrasing and is limited to a fixed list of actions and known requirement IDs.
  A sentence never writes anything: a request shows the contract, and nothing happens until the requester confirms.
- **Dynamic wording, fixed facts.** `voice.py` lets Groq rewrite reports, refusals and results in a natural voice, but a checker
  rejects any rewrite that adds or drops a requirement ID, file or number, or contains a URL. Then the plain template is sent.
  When AI help is not permitted (warn-only mode) no model is called at all.
- **Answers the question that was asked.** Chat questions (including "is R5 done?", "what's the time?",
  "which AI model?") are answered by the model in its own words, from context it is given: who asked, the
  local time, its model name, the fresh project status (met and unmet) and the last few chat turns.
  A reply that states an unknown fact is retried once with the reason; markdown is stripped.
  Questions are never turned into proposals ("what should I do next?" gets advice). `/status` still
  gives the full report.
- **A link to every edit.** After publishing, the message has the compare link (the exact diff), a link to each new file and
  the change record. Links are built from repo and branch names, never written by a model.
- **Every edit is documented** in three places: the chat message, a `docs/changes/<req>-<id>.md` record committed into the new
  branch (who asked, the confirmed contract, files, Verifier checks, attempts, model used), and the `changes` table in SQLite.

In a Telegram group, bots only see plain messages if privacy mode is off: @BotFather -> /setprivacy -> your bot -> Disable,
then remove the bot from the group and add it again. `run_real.py` answers in the group only when it is mentioned or replied to.

## Run
    pip install -r requirements.txt
    python demo.py              # offline, scripted "hallucinating" model
    python demo_chat.py         # offline: plain-language chat, links, change record
    python -m pytest -q         # 86 tests, no tokens needed

## Run it in VS Code against a local clone (no GitHub or Telegram needed)
    git clone https://github.com/ahmedhamed22w/library-demo.git ../library-demo
    python run_local.py                    # warn-only: chat with Sidekick about the clone
    python run_local.py --mode assisted    # Helper drafts with Groq (GROQ_API_KEY in .env)

Open this folder in VS Code: `.vscode/` selects `.venv`, enables the Test Explorer and adds
Run and Debug entries for `run_local.py` (warn-only / assisted), `run_real.py`, both demos and the tests.
`LocalRepo` reads the clone's base branch through git (uncommitted edits are ignored), runs each
`tests_pass` file with pytest (a real per-file result), and publishes drafts to a new *local* branch
with git plumbing: no checkout, the working tree and base branch stay untouched, nothing is pushed.
The "links" it gives are the exact `git diff` / `git show` commands.

## Fixed after testing on library-demo
- A requirement listed more than once (library-demo lists R4 three times) is counted once; the
  status message adds a note asking to fix `requirements.yaml`. Malformed `sections_present` is rejected.
- A document that exists but lacks a heading is `partial`, not `missing`.
- "Do the top one" prefers a requirement Sidekick can actually draft (one with missing files).
- Asking again for the same requirement replaces your open proposal (and says so), so "confirm"
  stays unambiguous. With several open proposals, "confirm R4" / "reject <id>" picks one.
- Agent error notices say what went wrong (for example an unknown check in `requirements.yaml`).
- GitHub: CI still queued or running counts as "no result yet", not failing; skipped/neutral runs are fine;
  the base branch defaults to the repo's default branch; files are read from the same commit as the tree;
  a publish that fails halfway deletes its branch.
- Telegram: file paths are sent as code, because ".md" and ".py" are real web domains and Telegram
  otherwise links `docs/report.md` to an unrelated website. Link previews are off.
- CI: the newest *finished* run of each check counts. Creating a Sidekick branch re-runs CI on the base
  commit, and that re-run no longer makes R1/R3 flap to "not met". "No CI result yet" is partial, not failing.
- `.env` wins over inherited environment values, so a VS Code debug restart picks up edits to `.env`.

Tested live on 2026-12-17 from VS Code with Telegram, GitHub and Groq (`openai/gpt-oss-20b`): warn-only
status and questions, then assisted mode published R4 to `sidekick/r4-3` (all 8 library-demo tests pass there).

## Use it with your real services
    from sidekick_agents import Sidekick
    from sidekick_agents.repo import GitHubRepo
    from sidekick_agents.llm import GroqLLM
    from sidekick_agents.notifier import TelegramNotifier

    sk = Sidekick(GitHubRepo(GITHUB_TOKEN, "ahmedhamed22w/library-demo"),
                  TelegramNotifier(TELEGRAM_TOKEN, CHAT_ID),
                  GroqLLM(GROQ_API_KEY, "openai/gpt-oss-20b"),
                  mode="assisted", approvers=[YOUR_TELEGRAM_ID])
    sk.start()                          # one thread per agent
    # every 30 s:                sk.tick()
    # /propose R3 <text>:        sk.propose("R3", text, update.effective_user.id)
    # Confirm / Reject buttons:  sk.handle_callback(query.data, query.from_user.id)

In your existing bot, replace the handler bodies with those calls. Leave `approvers` empty only for solo tests.

## Honest limits
- GitHubRepo, TelegramNotifier and GroqLLM were not run against live services here (no tokens were available); the logic around them is tested with fakes.
- The Verifier runs model code in a temp dir with a timeout and a stripped environment after static checks. That is not a real sandbox; on the server run everything in Docker.
- GitHub reports CI for the whole suite, so `tests_pass` is coarse per requirement.
- Existing files are never edited (the old /edit command is not part of this package). Gaps that need an edit are refused with an explanation.
- Verification lowers the chance of hallucinated or oversized drafts; it cannot prove the code is what you meant. Review the branch on GitHub.

## Website (Vercel)

Live: https://sidekick-seven-xi.vercel.app

- **Accounts:** everyone creates an account (username, name, password) and logs in. Passwords are stored
  only as salted PBKDF2 hashes; sessions are random tokens of which the server keeps only a hash.
  If `SIDEKICK_ACCESS_CODE` is set, creating an account needs that team code; logging in does not.
- **Group chats:** "+ New group chat" takes one or more GitHub repos (up to 5, `owner/name` or links) that have a
  `requirements.yaml`. Its creator is the owner and shares an invite link (Members); anyone with an account who
  opens it joins. Members chat together under their own names and see each other's messages live. Only the
  owner changes settings, removes people or deletes the chat; only the person who asked for a draft can confirm it.
- **Guardrail:** Sidekick only answers about the chat's project; other questions get a polite refusal.
- **Projects:**
  Every project is its own chat with its own memory and **its own database**: one Postgres schema
  `sk_<id>` per project when `DATABASE_URL`/`POSTGRES_URL` is set (e.g. Neon), otherwise one SQLite file per project.
- **Chat:** the same Sidekick bot as on Telegram (same four agents, same Groq model). If a project has a
  Telegram chat id, its conversation is copied to that group too. Confirm/Reject happen on the website.
- **Agent workflow:** each reply has "show workflow", which replays the bus messages
  (You → Communication → Monitor → …) on a diagram of the four agents.
- Code: `public/` (page), `api/index.py` (one Python function), `webapp/` (per-request runner + storage).
  The agents in `sidekick_agents/` are reused unchanged: each request reloads the project's memory, pumps the bus, saves it.
- Run locally: `python serve_web.py` → http://localhost:8000
- Vercel settings: `GROQ_API_KEY`, `GITHUB_TOKEN` (optional for public repos), `TELEGRAM_TOKEN` (optional),
  `SIDEKICK_ACCESS_CODE` (recommended: only people with it can sign up and use your keys), `DATABASE_URL` (Postgres, so chats survive), `GROQ_MODEL`, `REMINDER_HOURS`.
