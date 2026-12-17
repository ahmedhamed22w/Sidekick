"""Run the four agents against a local git clone, chatting in this console.

No GitHub token or Telegram bot is needed. The same Sidekick (Monitor,
Communication, Helper, Verifier) runs; only the ports differ:
  repo      -> LocalRepo (reads the clone's base branch, runs pytest per test file,
               publishes drafts to a NEW local branch, never pushes)
  notifier  -> ConsoleNotifier (prints here)
  llm       -> GroqLLM, only in assisted mode (needs GROQ_API_KEY in .env)

Examples:
  python run_local.py                                  # warn-only, ../library-demo
  python run_local.py --repo C:/path/to/clone --mode assisted
  python run_local.py --say "what's missing?" --say "can you write R4?"

In the chat, type plain words ("what's missing?", "can you write R4?", "confirm"),
or /confirm <id>, /reject <id>, /status, /quit.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load_env(path):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                # The file wins: VS Code injects .env once at launch and a debug restart
                # reuses those old values, so edits to .env would otherwise be ignored.
                os.environ[k.strip()] = v.strip().strip('"').strip("'")


def build(args):
    sys.path.insert(0, HERE)
    from sidekick_agents import Sidekick
    from sidekick_agents.notifier import ConsoleNotifier
    from sidekick_agents.repo import LocalRepo
    from sidekick_agents.store import Store

    llm = None
    if args.mode == "assisted":
        key = os.environ.get("GROQ_API_KEY", "").strip()
        if not key:
            sys.exit("Assisted mode needs GROQ_API_KEY in .env (the Helper drafts with Groq).")
        from sidekick_agents.llm import GroqLLM
        llm = GroqLLM(key, os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b"))
    repo = LocalRepo(args.repo, base=args.base)
    store = Store(args.db) if args.db else Store()
    sk = Sidekick(repo, ConsoleNotifier(), llm, mode=args.mode, approvers=[args.user], store=store)
    return sk, repo


def handle(sk, line, user):
    if line.startswith("/"):
        cmd, _, rest = line.partition(" ")
        if cmd in ("/confirm", "/reject") and rest.strip():
            sk.decide(rest.strip(), cmd == "/confirm", user)
        elif cmd in ("/status", "/gaps"):
            sk.handle_text("status", user)
        else:
            print("Commands: /status, /confirm <id>, /reject <id>, /quit. Or just type in plain words.\n")
        return
    sk.handle_text(line, user)


def main(argv=None):
    load_env(os.path.join(HERE, ".env"))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=os.environ.get("LOCAL_REPO", os.path.join(HERE, "..", "library-demo")),
                    help="path to a local git clone (default: ../library-demo or LOCAL_REPO in .env)")
    ap.add_argument("--base", default=None, help="base branch (default: the clone's current branch)")
    ap.add_argument("--mode", choices=["warn_only", "assisted"], default=os.environ.get("MODE", "warn_only"))
    ap.add_argument("--user", type=int, default=1, help="your user id (the requester / approver)")
    ap.add_argument("--db", default=None, help="SQLite file for the log (default: in memory)")
    ap.add_argument("--say", action="append", default=[], help="send this line and exit (repeatable)")
    args = ap.parse_args(argv)

    sk, repo = build(args)
    print(f"Sidekick: mode={args.mode}, repo={repo.path}, base={repo.base}\n")
    sk.tick(force=True)
    if args.say:
        for line in args.say:
            print(f"you> {line}\n")
            handle(sk, line, args.user)
    else:
        while True:
            try:
                line = input("you> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if line in ("/quit", "/exit", "quit", "exit"):
                break
            if line:
                handle(sk, line, args.user)
    if sk.bus.errors:
        print("Agent errors:", *sk.bus.errors, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
