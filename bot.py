# -*- coding: utf-8 -*-
"""«ذاكر بسهولة» — Telegram bot for Omar's study site.

Two jobs:
  1. answer a student's question through the site's own solver (/api/bot/ask, shared secret)
  2. run the practice mode: one question at a time, verdict + reason, score at the end

Modes: webhook when PUBLIC_URL is set (Render), long polling otherwise (local).
"""
import asyncio
import html
import logging
import os

import requests
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from practice_bank import CHAPTERS, QUESTIONS

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("zaker")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
SITE = os.environ.get("SITE_URL", "https://longgameplan-solver.onrender.com").rstrip("/")
BOT_KEY = os.environ.get("BOT_SECRET", "").strip()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))
HOOK_PATH = os.environ.get("HOOK_PATH", "telegram-hook")

MAX_LEN = 3900  # Telegram caps a message at 4096; leave room for tags

BTN_ASK = "اسأل مسألة"
BTN_EXAM = "امتحنّي"
BTN_SUBJECTS = "المواد"

MAIN_KB = ReplyKeyboardMarkup(
    [[KeyboardButton(BTN_ASK), KeyboardButton(BTN_EXAM)], [KeyboardButton(BTN_SUBJECTS)]],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="اكتب سؤالك أو اختار من الأزرار",
)

SUBJECTS = [
    ("البرمجة والذكاء الاصطناعي", SITE + "/programming/"),
    ("التاريخ", SITE + "/history/"),
    ("اللغة العربية", SITE + "/arabic/"),
    ("اللغة الإنجليزية", SITE + "/english/"),
]


# ----------------------------------------------------------------------------- site call
def ask_site(text: str, chat_id: int, history: list) -> dict:
    """Ask the site's solver. Returns the JSON answer or raises RuntimeError."""
    try:
        r = requests.post(
            SITE + "/api/bot/ask",
            json={"text": text, "chat": str(chat_id), "history": history[-8:]},
            headers={"x-bot-key": BOT_KEY, "content-type": "application/json"},
            timeout=95,
        )
    except requests.RequestException as e:
        raise RuntimeError("network") from e
    if r.status_code == 401:
        raise RuntimeError("auth")
    if r.status_code == 429:
        raise RuntimeError("busy")
    if r.status_code >= 500:
        raise RuntimeError("providers")
    if r.status_code != 200:
        raise RuntimeError("http-%s" % r.status_code)
    return r.json()


def shape_answer(d: dict) -> str:
    """The shape he approved: idea, numbered steps with reasons, answer, then the trap."""
    esc = html.escape
    out = []
    intro = (d.get("intro") or "").strip()
    if intro:
        out.append("<b>الفكرة</b>\n" + esc(intro))
    steps = [s for s in (d.get("steps") or []) if (s.get("title") or s.get("detail"))]
    if steps:
        block = ["<b>الخطوات</b>"]
        for i, s in enumerate(steps, 1):
            title = esc((s.get("title") or "").strip())
            detail = esc((s.get("detail") or "").strip())
            block.append("%d. <b>%s</b>\n%s" % (i, title, detail) if title else "%d. %s" % (i, detail))
        out.append("\n".join(block))
    answer = (d.get("answer") or "").strip()
    if answer:
        out.append("<b>الإجابة</b>\n" + esc(answer))
    trap = (d.get("trap") or "").strip()
    if trap:
        out.append("<b>خد بالك</b>\n" + esc(trap))
    return "\n\n".join(out)


def chunks(text: str, size: int = MAX_LEN):
    if len(text) <= size:
        return [text]
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:size])
            line = line[size:]
        if len(cur) + len(line) + 1 > size:
            parts.append(cur)
            cur = line
        else:
            cur = (cur + "\n" + line) if cur else line
    if cur:
        parts.append(cur)
    return parts


async def send_long(msg, text: str):
    for part in chunks(text):
        await msg.reply_text(part, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


# ----------------------------------------------------------------------------- text flow
HELP = (
    "<b>ذاكر بسهولة</b>\n"
    "ابعت سؤالك في أي مادة وأنا أجاوبك بالخطوات، أو دوس «امتحنّي» وأسألك أنا.\n\n"
    "الأزرار اللي تحت شغالة في أي وقت:\n"
    "• <b>اسأل مسألة</b> — تكتب سؤالك وأنا أحله\n"
    "• <b>امتحنّي</b> — أسئلة فصل ورا فصل، والحكم على طول\n"
    "• <b>المواد</b> — مواد الموقع وملفاتها\n\n"
    "أوامر: /practice /new /help"
)


async def post_init(app: Application):
    try:
        await app.bot.set_my_commands(
            [
                BotCommand("practice", "امتحنّي في فصل"),
                BotCommand("new", "سؤال جديد"),
                BotCommand("help", "طريقة الاستخدام"),
            ]
        )
    except Exception as e:  # never block startup on cosmetics
        log.warning("setMyCommands failed: %s", e)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.chat_data.pop("history", None)
    await update.message.reply_text(HELP, parse_mode=ParseMode.HTML, reply_markup=MAIN_KB)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP, parse_mode=ParseMode.HTML, reply_markup=MAIN_KB)


async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.chat_data.pop("history", None)
    await update.message.reply_text("تمام، ابدأ سؤال جديد.", reply_markup=MAIN_KB)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if not text:
        return

    if text == BTN_ASK:
        context.chat_data["await"] = True
        await update.message.reply_text(
            "ابعت المسألة زي ما هي — نص أو صورة، وأنا أحلها بالخطوات.",
            reply_markup=MAIN_KB,
        )
        return
    if text == BTN_EXAM:
        await practice_start(update, context, 0)
        return
    if text == BTN_SUBJECTS:
        await send_subjects(update, context)
        return

    chat_id = update.effective_chat.id
    history = context.chat_data.setdefault("history", [])
    context.chat_data.pop("await", None)
    await update.effective_chat.send_action("typing")
    try:
        data = await asyncio.to_thread(ask_site, text, chat_id, history)
    except RuntimeError as e:
        reason = str(e)
        if reason == "busy":
            await update.message.reply_text("استنى شوية وجرب تاني بعد دقيقة.", reply_markup=MAIN_KB)
        elif reason == "auth":
            log.error("site rejected the bot key")
            await update.message.reply_text("فيه مشكلة في إعداد البوت. كلّم مستر عمر.", reply_markup=MAIN_KB)
        else:
            log.warning("ask failed: %s", reason)
            await update.message.reply_text("السؤال وصل بس الإجابة اتأخرت. ابعت تاني بعد شوية.", reply_markup=MAIN_KB)
        return
    body = shape_answer(data)
    if not body:
        await update.message.reply_text("مقدرتش أطلع إجابة واضحة. جرّب تصيغ السؤال تاني.", reply_markup=MAIN_KB)
        return
    await send_long(update.message, body)
    history.append({"role": "user", "text": text})
    history.append({"role": "assistant", "text": data.get("answer", "")})
    del history[:-8]


async def send_subjects(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = [[InlineKeyboardButton(name, url=url)] for name, url in SUBJECTS]
    rows.append([InlineKeyboardButton("تدريب — تطبيقات الويب", callback_data="pr|0")])
    await update.effective_chat.send_message(
        "<b>المواد</b>\nكل مادة ليها صفحتها وملفاتها الـPDF على الموقع. اختار:",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )


# ----------------------------------------------------------------------------- practice
def q_text(i: int) -> str:
    q = QUESTIONS[i]
    head = "<b>%s</b>\nسؤال %d من %d\n\n%s" % (html.escape(q["k"]), i + 1, len(QUESTIONS), html.escape(q["q"]))
    if q.get("code"):
        head += "\n\n<pre>" + html.escape(q["code"]) + "</pre>"
    return head


def q_keyboard(i: int) -> InlineKeyboardMarkup:
    q = QUESTIONS[i]
    letters = ["أ", "ب", "ج", "د"]
    rows, row = [], []
    for idx, opt in enumerate(q["o"]):
        label = "%s) %s" % (letters[idx] if idx < 4 else str(idx + 1), opt)
        if len(label) > 60:
            label = label[:57] + "…"
        row.append(InlineKeyboardButton(label, callback_data="ans|%d|%d" % (i, idx)))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(rows)


def verdict(i: int, picked: int) -> tuple:
    q = QUESTIONS[i]
    ok = picked == q["a"]
    if ok:
        return True, "<b>✅ صح</b>\n\n" + html.escape(q["why"])
    return False, "<b>❌ غلط</b>\nالإجابة الصح: <b>%s</b>\n\n%s" % (
        html.escape(q["o"][q["a"]]),
        html.escape(q["why"]),
    )


async def practice_start(update: Update, context: ContextTypes.DEFAULT_TYPE, ci: int = 0):
    context.chat_data["pr"] = {"chapter": ci, "i": 0, "ans": {}}
    ch = CHAPTERS[ci]
    intro = "<b>%s</b>\n%d سؤال. اختار الإجابة، وهقولك على طول صح ولا غلط وليه." % (
        html.escape(ch["name"]),
        len(QUESTIONS),
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(intro, parse_mode=ParseMode.HTML)
        await context.bot.send_message(
            update.effective_chat.id, q_text(0), parse_mode=ParseMode.HTML, reply_markup=q_keyboard(0)
        )
    else:
        await update.message.reply_text(intro, parse_mode=ParseMode.HTML, reply_markup=MAIN_KB)
        await update.message.reply_text(q_text(0), parse_mode=ParseMode.HTML, reply_markup=q_keyboard(0))


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    parts = (query.data or "").split("|")
    if parts[0] == "pr":
        await query.answer()
        await practice_start(update, context, int(parts[1]) if len(parts) > 1 else 0)
        return
    if parts[0] == "ans":
        await query.answer()
        i, picked = int(parts[1]), int(parts[2])
        st = context.chat_data.get("pr") or {"chapter": 0, "i": 0, "ans": {}}
        if i in st["ans"]:
            return
        ok, text = verdict(i, picked)
        st["ans"][i] = ok
        context.chat_data["pr"] = st
        nxt = i + 1
        if nxt < len(QUESTIONS):
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("السؤال اللي بعده", callback_data="go|%d" % nxt)]])
        else:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("شوف النتيجة", callback_data="end")]])
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    if parts[0] == "go":
        await query.answer()
        i = int(parts[1])
        st = context.chat_data.get("pr") or {"i": 0, "ans": {}}
        st["i"] = i
        context.chat_data["pr"] = st
        await query.edit_message_text(q_text(i), parse_mode=ParseMode.HTML, reply_markup=q_keyboard(i))
        return
    if parts[0] == "end":
        await query.answer()
        st = context.chat_data.get("pr") or {"ans": {}}
        ans = st.get("ans", {})
        total = len(QUESTIONS)
        right = sum(1 for v in ans.values() if v)
        pct = round(100 * right / total)
        wrong_tags = {}
        for i, ok in ans.items():
            if not ok:
                tag = QUESTIONS[int(i)]["tag"]
                wrong_tags[tag] = wrong_tags.get(tag, 0) + 1
        tops = sorted(wrong_tags, key=lambda t: -wrong_tags[t])[:2]
        lines = ["<b>النتيجة</b>\n%d من %d · %d٪" % (right, total, pct)]
        if tops:
            lines.append("<b>الحاجتين اللي تراجعهم</b>\n" + "\n".join("• " + html.escape(t) for t in tops))
            lines.append("المراجعة على الموقع:\n" + SITE + "/programming/review/")
        else:
            lines.append("مفيش حاجة غلط. جرّب تاني بعد يومين.")
        context.chat_data.pop("pr", None)
        await query.edit_message_text(
            "\n\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("من الأول", callback_data="pr|0")]]),
        )
        return


async def cmd_practice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await practice_start(update, context, 0)


async def cmd_subjects(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_subjects(update, context)


# ----------------------------------------------------------------------------- app
def build() -> Application:
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CommandHandler("practice", cmd_practice))
    app.add_handler(CommandHandler("subjects", cmd_subjects))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    return app


def main():
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set")
    if not BOT_KEY:
        log.warning("BOT_SECRET is not set — the site will refuse every question")
    app = build()
    if PUBLIC_URL:
        log.info("webhook mode on %s/%s", PUBLIC_URL, HOOK_PATH)
        app.run_webhook(
            listen="0.0.0.0",
            port=PORT,
            url_path=HOOK_PATH,
            webhook_url=PUBLIC_URL + "/" + HOOK_PATH,
            drop_pending_updates=True,
            allowed_updates=["message", "callback_query"],
        )
    else:
        log.info("polling mode")
        app.run_polling(drop_pending_updates=True, allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
