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
    python -m pytest -q         # 64 tests, no tokens needed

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
- GitHubRepo, TelegramNotifier and GroqLLM were not run against live services here; the logic around them is tested with fakes.
- The Verifier runs model code in a temp dir with a timeout and a stripped environment after static checks. That is not a real sandbox; on the server run everything in Docker.
- GitHub reports CI for the whole suite, so `tests_pass` is coarse per requirement.
- Existing files are never edited (the old /edit command is not part of this package). Gaps that need an edit are refused with an explanation.
- Verification lowers the chance of hallucinated or oversized drafts; it cannot prove the code is what you meant. Review the branch on GitHub.
