"""Telegram front end: Communication Agent + Helper commands.

Long polling: the bot only makes outgoing connections, so it works from a
laptop or a VPS with no domain, no open ports and no webhook.
"""
import asyncio
import logging

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .chat import reply
from .config import load
from .github_repo import GitHubRepo
from .helper import propose_contract
from .monitor import Result, evaluate

log = logging.getLogger("sidekick")
ICON = {"met": "✅", "partial": "🟡", "missing": "❌", "failing": "🔴"}


# ---------- formatting ----------
def format_status(results: list[Result]) -> str:
    met = sum(r.status == "met" for r in results)
    lines = [f"{met} of {len(results)} requirements met", ""]
    lines += [f"{ICON[r.status]} {r.id} {r.title}: {r.status}" for r in results]
    return "\n".join(lines)


def format_gaps(results: list[Result]) -> str:
    gaps = [r for r in results if r.status != "met"]
    if not gaps:
        return "No gaps. Every requirement is met. ✅"
    blocks = []
    for r in gaps:
        ev = "\n".join(f"   - {e}" for e in r.evidence)
        blocks.append(f"{ICON[r.status]} {r.id} {r.title} ({r.status}), owner: {r.owner}\n{ev}")
    return "\n\n".join(blocks)


# ---------- helpers ----------
async def run_monitor(ctx: ContextTypes.DEFAULT_TYPE) -> list[Result]:
    # Blocking GitHub calls run in a thread so the bot stays responsive.
    return await asyncio.to_thread(evaluate, ctx.application.bot_data["repo"])


async def reply_with_check(update: Update, ctx: ContextTypes.DEFAULT_TYPE, formatter):
    await ctx.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)
    msg = await update.message.reply_text("Checking the repo…")
    try:
        results = await run_monitor(ctx)
    except Exception as e:  # show the reason instead of going silent
        log.exception("monitor failed")
        await msg.edit_text(f"Could not check the repo: {e}")
        return
    await msg.edit_text(formatter(results))


# ---------- commands ----------
async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    mode = ctx.application.bot_data["cfg"].mode
    text = (
        "Sidekick commands\n"
        "/status  one line per requirement\n"
        "/gaps  what is missing, with evidence\n"
    )
    if mode == "assisted":
        text += "/propose R3  Helper proposes a change contract for R3\n"
    text += f"\nMode: {mode}"
    await update.message.reply_text(text)


async def status_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await reply_with_check(update, ctx, format_status)


async def gaps_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await reply_with_check(update, ctx, format_gaps)


async def propose_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    cfg = ctx.application.bot_data["cfg"]
    if cfg.mode != "assisted":
        await update.message.reply_text("The Helper is off in warn-only mode.")
        return
    if not ctx.args:
        await update.message.reply_text("Usage: /propose R3")
        return
    rid = ctx.args[0].upper()
    msg = await update.message.reply_text(f"Looking at {rid}…")
    try:
        results = await run_monitor(ctx)
    except Exception as e:
        await msg.edit_text(f"Could not check the repo: {e}")
        return
    result = next((r for r in results if r.id == rid), None)
    if result is None:
        await msg.edit_text(f"No requirement called {rid}.")
        return
    if result.status == "met":
        await msg.edit_text(f"{rid} is already met. Nothing to do.")
        return
    contract = propose_contract(result)
    if not contract.buildable:
        await msg.edit_text(contract.to_text() + "\n\nI can't do this one safely. A person needs to.")
        return
    ctx.application.bot_data["contracts"][contract.id] = contract
    keyboard = InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("Confirm", callback_data=f"confirm:{contract.id}"),
            InlineKeyboardButton("Reject", callback_data=f"reject:{contract.id}"),
        ]]
    )
    await msg.edit_text(contract.to_text(), reply_markup=keyboard)


async def decision_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.message.chat_id != ctx.application.bot_data["cfg"].chat_id:
        return
    action, cid = q.data.split(":", 1)
    contract = ctx.application.bot_data["contracts"].get(cid)
    if contract is None or contract.status != "proposed":
        await q.edit_message_text("This proposal is no longer active.")
        return
    if action == "reject":
        contract.status = "rejected"
        await q.edit_message_text(f"Rejected. Nothing was changed.\n\n{contract.to_text()}")
        return
    contract.status = "frozen"
    await q.edit_message_text(f"Confirmed. Creating the branch…\n\n{contract.to_text()}")
    try:
        await asyncio.to_thread(ctx.application.bot_data["repo"].create_branch, contract.branch)
    except Exception as e:
        log.exception("branch creation failed")
        await q.edit_message_text(f"Contract frozen, but creating the branch failed: {e}")
        return
    await q.edit_message_text(
        f"Contract frozen. Branch {contract.branch} created.\n"
        "Next: the Helper writes the tests, then the code (not built yet).\n\n"
        + contract.to_text()
    )


# ---------- human-like chat (plain text, no commands) ----------
async def chat_msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    me = ctx.bot.username
    text = msg.text
    mentioned = f"@{me}".lower() in text.lower()
    replied = (
        msg.reply_to_message
        and msg.reply_to_message.from_user
        and msg.reply_to_message.from_user.id == ctx.bot.id
    )
    # In groups, only answer when mentioned or replied to.
    if update.effective_chat.type != "private" and not (mentioned or replied):
        return
    text = text.replace(f"@{me}", "").strip()
    if not text:
        return
    await ctx.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)
    answer = await asyncio.to_thread(
        reply, update.effective_chat.id, msg.from_user.first_name, text
    )
    await msg.reply_text(answer)


# ---------- background watcher (spam control: only on status change) ----------
async def poll_job(ctx: ContextTypes.DEFAULT_TYPE):
    data = ctx.application.bot_data
    try:
        results = await asyncio.to_thread(evaluate, data["repo"])
    except Exception:
        log.exception("poll failed")
        return
    last = data["last"]
    changed = [r for r in results if r.id in last and last[r.id] != r.status]
    data["last"] = {r.id: r.status for r in results}
    if changed:
        body = "\n\n".join(
            f"{ICON[r.status]} {r.id} {r.title}: {last[r.id]} → {r.status}\n"
            + "\n".join(f"   - {e}" for e in r.evidence)
            for r in changed
        )
        await ctx.bot.send_message(data["cfg"].chat_id, "Status changed\n\n" + body)


async def post_init(app: Application):
    cmds = [
        BotCommand("status", "Requirement status"),
        BotCommand("gaps", "What is missing, with evidence"),
        BotCommand("help", "Show commands"),
    ]
    if app.bot_data["cfg"].mode == "assisted":
        cmds.insert(2, BotCommand("propose", "Propose a change, e.g. /propose R3"))
    await app.bot.set_my_commands(cmds)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    cfg = load()
    app = Application.builder().token(cfg.telegram_token).post_init(post_init).build()
    app.bot_data.update(
        cfg=cfg,
        repo=GitHubRepo(cfg.github_token, cfg.repo, cfg.branch),
        contracts={},
        last={},
    )

    mine = filters.Chat(cfg.chat_id)  # ignore everyone else
    app.add_handler(CommandHandler(["start", "help"], help_cmd, filters=mine))
    app.add_handler(CommandHandler("status", status_cmd, filters=mine))
    app.add_handler(CommandHandler("gaps", gaps_cmd, filters=mine))
    app.add_handler(CommandHandler("propose", propose_cmd, filters=mine))
    app.add_handler(CallbackQueryHandler(decision_cb, pattern=r"^(confirm|reject):"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & mine, chat_msg))
    app.job_queue.run_repeating(poll_job, interval=cfg.poll_seconds, first=5)
    app.run_polling()


if __name__ == "__main__":
    main()
