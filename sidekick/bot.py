"""Telegram front end: Communication Agent + Helper commands.

Long polling: the bot only makes outgoing connections, so it works from a
laptop or a VPS with no domain, no open ports and no webhook.
"""
import asyncio
import argparse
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

from github import GithubException
from groq import GroqError

from .ai_agent import AIAgent
from .chat import reply
from .config import load
from .github_repo import GitHubRepo
from .helper import DraftError, Review, propose_contract, edit_contract, check_source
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
    except Exception as exc:
        await msg.edit_text(f"Could not check the repo. {safe_error(exc)}")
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
        text += "/propose R3 [behavior]  Preview new files. Confirm to publish.\n"
        text += "/edit app/example.py [change]  Review edits to existing files.\n"
        if ctx.application.bot_data.get("preview_only"):
            text += "Preview only. Publishing disabled.\n"
    text += f"\nMode: {mode}"
    await update.message.reply_text(text)


async def status_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await reply_with_check(update, ctx, format_status)


async def gaps_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await reply_with_check(update, ctx, format_gaps)


async def edit_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await propose_cmd(update, ctx, editing=True)


async def propose_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE, *, editing=False):
    data = ctx.application.bot_data
    cfg, repo = data["cfg"], data["repo"]
    user = update.effective_user
    if cfg.mode != "assisted":
        await update.message.reply_text("The Helper is off in warn-only mode.")
        return
    if not user or user.is_bot or (cfg.approver_ids and user.id not in cfg.approver_ids):
        await update.message.reply_text("You don't have approval access for this bot.")
        return
    if editing and len(ctx.args) < 2:
        await update.message.reply_text("Usage: /edit app/example.py,tests/test_example.py describe the change")
        return
    if not ctx.args:
        await update.message.reply_text("Usage: /propose R3 [describe the desired behavior]")
        return
    rid = ctx.args[0].upper()
    if len(" ".join(ctx.args[1:])) > 1000:
        await update.message.reply_text("Keep the behavior description under 1,001 characters.")
        return
    msg = await update.message.reply_text("Checking existing files…" if editing else "Checking the requirement…")
    try:
        sha = await asyncio.to_thread(repo.head)
        if editing:
            contract = edit_contract(ctx.args[0].split(","))
        else:
            result = next((r for r in await run_monitor(ctx) if r.id == rid), None)
            if result is None:
                raise DraftError("Unknown requirement. Check /status.")
            if result.status == "met":
                raise DraftError(f"{rid} is already met. Nothing to do.")
            contract = propose_contract(result)
            if not contract.buildable:
                raise DraftError("Use /edit with the existing Python paths and the intended change.")
        if data["agent"] is None:
            raise DraftError("File generation needs GROQ_API_KEY in the bot configuration.")
        instruction = " ".join(ctx.args[1:])
        check_source(instruction)
        await asyncio.to_thread(repo.plan_branch, contract)
        await msg.edit_text("Drafting files for review. No branch created yet.")
        dry = data.get("preview_only", False)
        if editing:
            originals = await asyncio.to_thread(repo.read_for_edit, contract, sha)
            files = await asyncio.to_thread(data["agent"].draft, contract, instruction, originals)
            review = Review(contract, user.id, sha, files, originals)
            diff = review.edit_preview(cfg.branch, dry)
            diff_message = await msg.edit_text(diff, parse_mode="HTML", disable_web_page_preview=True)
            if dry:
                return
            # Keep the full diff visible after the buttons are consumed.
            msg = await diff_message.reply_text("Preparing decision…", do_quote=True)
            preview = (f"Publish the linked diff to {contract.branch}?\n"
                       f"Base {cfg.branch} @ {sha[:10]}. CI may run this code.")
        else:
            files = await asyncio.to_thread(data["agent"].draft, contract, instruction)
            review = Review(contract, user.id, sha, files)
            preview = review.preview()
            if dry:
                await msg.edit_text("Preview only. No writes.\n" + preview.split("\nReview the draft.")[0],
                                    disable_web_page_preview=True)
                return
    except DraftError as exc:
        await msg.edit_text(str(exc))
        return
    except Exception as exc:
        await msg.edit_text(f"Draft failed. {safe_error(exc)} No branch created.")
        return

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("Confirm", callback_data=f"confirm:{contract.id}"),
        InlineKeyboardButton("Reject", callback_data=f"reject:{contract.id}"),
    ]])
    data["contracts"][contract.id] = review
    try:
        await msg.edit_text(preview, reply_markup=keyboard, disable_web_page_preview=True)
    except Exception:
        data["contracts"].pop(contract.id, None)
        raise


def safe_error(exc: Exception) -> str:
    """No raw exceptions in group messages or logs. SDK errors may contain credentials."""
    log.warning("Request failed (%s)", type(exc).__name__)
    if isinstance(exc, GithubException):
        return f"GitHub returned {exc.status}. Check repository access and branch permissions."
    if isinstance(exc, GroqError):
        status = getattr(exc, "status_code", None)
        if status == 401:
            return "Groq rejected the key. Check GROQ_API_KEY."
        if status == 429:
            return "Groq rate limit reached. Try again later."
        return "Groq call failed. Check GROQ_MODEL, account access and connectivity."
    return "Check service connectivity and try again."


async def decision_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = ctx.application.bot_data
    cfg = data["cfg"]
    if (data.get("preview_only") or not q.message or q.message.chat_id != cfg.chat_id
            or cfg.mode != "assisted"):
        await q.answer("Approval unavailable here.")
        return
    action, cid = q.data.split(":", 1)
    review = data["contracts"].get(cid)
    if review is None or review.contract.status != "proposed":
        await q.answer("This proposal is no longer active.")
        return
    if q.from_user.id != review.requested_by:
        await q.answer("Only the requester can decide.", show_alert=True)
        return
    if action not in ("confirm", "reject"):
        await q.answer("Unknown decision.")
        return

    # Consume before the first await so double-taps cannot publish twice.
    data["contracts"].pop(cid)
    contract = review.contract
    if action == "reject":
        contract.status = "rejected"
        await q.answer()
        await q.edit_message_text("Rejected. No repository changes.")
        return
    contract.status = "publishing"
    await q.answer()
    await q.edit_message_text(f"Publishing reviewed files to {contract.branch}…")
    try:
        sha = await asyncio.to_thread(data["repo"].publish, review)
    except DraftError as exc:
        contract.status = "failed"
        await q.edit_message_text(str(exc))
        return
    except Exception as exc:
        contract.status = "failed"
        await q.edit_message_text(
            f"Publish unconfirmed. {safe_error(exc)} Check {contract.branch} on GitHub before retrying."
        )
        return
    contract.status = "published"
    if getattr(ctx, "job_queue", None) is not None:
        ctx.job_queue.run_repeating(check_ci, interval=20, first=15,
                                    data=dict(branch=contract.branch, sha=sha, attempts=0))
    await q.edit_message_text(
        f"Created {contract.branch} with {len(review.files)} file(s).\n"
        f"https://github.com/{cfg.repo}/commit/{sha}\n"
        f"Review the diff and CI. /status still checks {cfg.branch}."
    )


async def check_ci(ctx):
    """Report push workflows on the exact approved commit. Never dispatch a workflow."""
    job = ctx.job
    data = ctx.application.bot_data
    job.data["attempts"] += 1
    branch, sha = job.data["branch"], job.data["sha"]
    try:
        result = await asyncio.to_thread(data["repo"].ci_for_commit, branch, sha)
    except Exception as exc:
        safe_error(exc)
        result = None
    if result is None and job.data["attempts"] < 30:
        return
    job.schedule_removal()
    await ctx.bot.send_message(
        data["cfg"].chat_id,
        f"CI for {branch} @ {sha[:10]}\n" + (result or "No completed push workflow after 10 minutes.")
        + f"\nhttps://github.com/{data['cfg'].repo}/commit/{sha}/checks",
        disable_web_page_preview=True,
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
    agent = ctx.application.bot_data["agent"]
    if agent is None:
        await msg.reply_text("Chat needs GROQ_API_KEY. /status and /gaps still work.")
        return
    try:
        answer = await asyncio.to_thread(
            reply, agent, ctx.chat_data.setdefault("history", []), msg.from_user.first_name, text
        )
    except Exception as exc:
        answer = safe_error(exc)
    await msg.reply_text(answer[:2000], disable_web_page_preview=True)


# ---------- background watcher (spam control: only on status change) ----------
async def poll_job(ctx: ContextTypes.DEFAULT_TYPE):
    data = ctx.application.bot_data
    try:
        results = await asyncio.to_thread(evaluate, data["repo"])
    except Exception as exc:
        safe_error(exc)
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
        cmds.insert(3, BotCommand("edit", "Preview edits to existing Python files"))
    await app.bot.set_my_commands(cmds)


def build_application(cfg, *, preview_only=False) -> Application:
    app = Application.builder().token(cfg.telegram_token).post_init(post_init).build()
    app.bot_data.update(
        cfg=cfg,
        repo=GitHubRepo(cfg.github_token, cfg.repo, cfg.branch),
        agent=AIAgent(cfg.groq_api_key, cfg.groq_model) if cfg.groq_api_key else None,
        contracts={},
        preview_only=preview_only,
        last={},
    )

    mine = filters.Chat(cfg.chat_id)  # ignore everyone else
    app.add_handler(CommandHandler(["start", "help"], help_cmd, filters=mine))
    app.add_handler(CommandHandler("status", status_cmd, filters=mine))
    app.add_handler(CommandHandler("gaps", gaps_cmd, filters=mine))
    app.add_handler(CommandHandler("propose", propose_cmd, filters=mine))
    app.add_handler(CommandHandler("edit", edit_cmd, filters=mine))
    app.add_handler(CallbackQueryHandler(decision_cb, pattern=r"^(confirm|reject):"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & mine, chat_msg))
    app.job_queue.run_repeating(poll_job, interval=cfg.poll_seconds, first=5)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview-only", action="store_true", help="Disable all GitHub writes")
    build_application(load(), preview_only=parser.parse_args().preview_only).run_polling()


if __name__ == "__main__":
    main()
