"""
K2 VPN Telegram Bot
Python 3.10+
Install: pip install -r requirements.txt
Run: export BOT_TOKEN="YOUR_BOT_TOKEN"   # Termux: export BOT_TOKEN="..."
     export ADMIN_ID="YOUR_NUMERIC_TELEGRAM_ID"
     python bot.py

IMPORTANT:
- Replace BOT_USERNAME with your bot username (without @).
- Bot must be an administrator in @k2channnel to check membership.
- Never share BOT_TOKEN or real VPN configs publicly.
"""

import os
import logging
import sqlite3
from contextlib import closing
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "PUT_BOT_TOKEN_HERE")
ADMIN_ID = int(os.getenv("ADMIN_ID", "7929186154"))  # Admin Telegram user ID
BOT_USERNAME = "PUT_YOUR_BOT_USERNAME_HERE"  # without @
CHANNEL_USERNAME = "@k2channnel"
HOW_TO_USE_URL = "https://t.me/k2VPN1"
HELP_CONTACT = "@K2OWNER1"
DB_PATH = "k2vpn.sqlite3"

# Change this to the referral reward you decide on.
REFERRAL_REWARD = 2

PLANS = {
    "6": {"days": 1, "data": "3GB"},
    "20": {"days": 5, "data": "7GB"},
    "60": {"days": 30, "data": "150GB"},
}

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("k2vpn")


def db():
    return sqlite3.connect(DB_PATH)


def init_db():
    with closing(db()) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                coins INTEGER NOT NULL DEFAULT 0,
                referred_by INTEGER,
                referral_paid INTEGER NOT NULL DEFAULT 0,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS configs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL CHECK(version IN ('old','new')),
                plan TEXT NOT NULL,
                config TEXT NOT NULL,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS purchases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                version TEXT NOT NULL,
                plan TEXT NOT NULL,
                coins_paid INTEGER NOT NULL,
                purchased_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS referral_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referrer_id INTEGER NOT NULL,
                invited_id INTEGER NOT NULL UNIQUE,
                coins INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.commit()


def get_user(user_id):
    with closing(db()) as con:
        return con.execute(
            "SELECT user_id, username, first_name, coins, referred_by, referral_paid "
            "FROM users WHERE user_id=?", (user_id,)
        ).fetchone()


def ensure_user(tg_user, start_payload=None):
    with closing(db()) as con:
        row = con.execute("SELECT user_id FROM users WHERE user_id=?", (tg_user.id,)).fetchone()
        if row is None:
            referrer = None
            if start_payload and start_payload.isdigit():
                candidate = int(start_payload)
                if candidate != tg_user.id:
                    exists = con.execute(
                        "SELECT user_id FROM users WHERE user_id=?", (candidate,)
                    ).fetchone()
                    if exists:
                        referrer = candidate
            con.execute(
                "INSERT INTO users(user_id, username, first_name, referred_by) VALUES(?,?,?,?)",
                (tg_user.id, tg_user.username, tg_user.first_name, referrer),
            )
        else:
            con.execute(
                "UPDATE users SET username=?, first_name=? WHERE user_id=?",
                (tg_user.username, tg_user.first_name, tg_user.id),
            )
        con.commit()


async def is_member(context, user_id):
    try:
        member = await context.bot.get_chat_member(CHANNEL_USERNAME, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception as exc:
        log.warning("Membership check failed for %s: %s", user_id, exc)
        return False


def main_menu(coins):
    text = (
        "🌟 K2 VPN မှ ကြိုဆိုပါတယ် 🌟\n\n"
        f"🪙 သင့် Coin လက်ကျန် - {coins}\n\n"
        "📌 အသုံးပြုနည်း\n"
        "1။ သူငယ်ချင်းကို ဖိတ်ခေါ်ခြင်းဖြင့် Coin ရယူပါ\n"
        "2။ ရရှိထားသော Coin များဖြင့် VPN ဝယ်ယူပါ\n\n"
        f"🔮 အကူအညီလိုပါက ဆက်သွယ်ရန် {HELP_CONTACT}\n\n"
        "👇 ရွေးချယ်ပါ။"
    )
    keyboard = [
        [InlineKeyboardButton("🛒 Coin ဖြင့် VPN ဝယ်ယူရန်", callback_data="buy")],
        [InlineKeyboardButton("👥 သူငယ်ချင်းဖိတ်ခေါ်ရန်", callback_data="refer")],
    ]
    return text, InlineKeyboardMarkup(keyboard)


async def show_join(update, context):
    text = "⚠️ ကျွန်ုပ်တို့၏ ဝန်ဆောင်မှုကို အသုံးပြုရန် အောက်ပါ Channel ကို Join ပေးပါ။"
    keyboard = [
        [InlineKeyboardButton("📢 Channel Join ရန်", url="https://t.me/k2channnel")],
        [InlineKeyboardButton("✅ Join ပြီးပါပြီ", callback_data="check_join")],
    ]
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payload = context.args[0] if context.args else None
    ensure_user(update.effective_user, payload)
    if not await is_member(context, update.effective_user.id):
        await show_join(update, context)
        return
    pay_referral_reward(update.effective_user.id)
    await send_main_menu(update, context)


async def send_main_menu(update, context):
    user = get_user(update.effective_user.id)
    coins = user[3] if user else 0
    text, markup = main_menu(coins)
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=markup)
    else:
        await update.message.reply_text(text, reply_markup=markup)


async def check_join_callback(update, context):
    q = update.callback_query
    await q.answer()
    if await is_member(context, q.from_user.id):
        pay_referral_reward(q.from_user.id)
        await send_main_menu(update, context)
    else:
        await q.answer("Channel ကို Join လုပ်ပြီးမှ ဆက်သွားနိုင်ပါတယ်။", show_alert=True)


def back_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu သို့ ပြန်သွားရန်", callback_data="home")]])


async def referral_screen(q, context):
    uid = q.from_user.id
    link = f"https://t.me/{BOT_USERNAME}?start={uid}"
    with closing(db()) as con:
        invited = con.execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (uid,)).fetchone()[0]
        earned = con.execute(
            "SELECT COALESCE(SUM(coins),0) FROM referral_rewards WHERE referrer_id=?", (uid,)
        ).fetchone()[0]
    text = (
        "👥 သူငယ်ချင်းဖိတ်ခေါ်ရန်\n\n"
        "🎁 သူငယ်ချင်းများကို ဖိတ်ခေါ်ပြီး Coin များ ရယူလိုက်ပါ။\n\n"
        f"🔗 သင့်ဖိတ်ခေါ် Link:\n{link}\n\n"
        f"👤 ဖိတ်ခေါ်ထားသူ - {invited} ဦး\n"
        f"🪙 ရရှိထားသော Coin - {earned}\n"
        f"🎁 တစ်ဦးဖိတ်ခေါ်လျှင် - {REFERRAL_REWARD} Coin"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Link ပြရန် / Copy လုပ်ရန်", callback_data="show_ref_link")],
        [InlineKeyboardButton("⬅️ Main Menu သို့ ပြန်သွားရန်", callback_data="home")],
    ])
    await q.edit_message_text(text, reply_markup=markup)


async def version_screen(q):
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("🌐 Starlink Old Version", callback_data="version_old")],
        [InlineKeyboardButton("🚀 Starlink New Version", callback_data="version_new")],
        [InlineKeyboardButton("⬅️ Main Menu သို့ ပြန်သွားရန်", callback_data="home")],
    ])
    await q.edit_message_text("🛒 VPN ဝယ်ယူရန်\n\nVersion ရွေးချယ်ပါ။", reply_markup=markup)


async def plans_screen(q, context, version):
    user = get_user(q.from_user.id)
    coins = user[3] if user else 0
    title = "🌐 Starlink Old Version" if version == "old" else "🚀 Starlink New Version"
    rows = []
    for cost, plan in PLANS.items():
        rows.append([InlineKeyboardButton(
            f"{cost} Coin ({plan['days']} Day - {plan['data']})",
            callback_data=f"purchase_{version}_{cost}",
        )])
    rows.append([InlineKeyboardButton("⬅️ Version ပြန်ရွေးရန်", callback_data="buy")])
    await q.edit_message_text(
        f"🛒 VPN ဝယ်ယူရန်\n\n{title}\n"
        f"💰 သင့် Coin လက်ကျန် - {coins} 🪙\n\n"
        "👇 အောက်ပါ Plan များကို ရွေးချယ်ပါ။",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def purchase(q, context, version, plan):
    uid = q.from_user.id
    cost = int(plan)
    if plan not in PLANS:
        await q.answer("Plan မမှန်ကန်ပါ။", show_alert=True)
        return

    # Use a single transaction so a config is reserved once and coins are deducted
    # only when stock exists and the user has enough coins.
    with closing(db()) as con:
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT coins FROM users WHERE user_id=?", (uid,)).fetchone()
            if not row:
                con.rollback()
                await q.answer("အသုံးပြုသူအချက်အလက် မတွေ့ပါ။ /start ပြန်နှိပ်ပါ။", show_alert=True)
                return
            if row[0] < cost:
                con.rollback()
                await q.answer("Coin မလုံလောက်ပါ။", show_alert=True)
                return
            stock = con.execute(
                "SELECT id, config FROM configs WHERE version=? AND plan=? ORDER BY id LIMIT 1",
                (version, plan),
            ).fetchone()
            if not stock:
                con.rollback()
                await q.answer("ဒီ Plan အတွက် Config မရှိသေးပါ။ Admin ကို ဆက်သွယ်ပါ။", show_alert=True)
                return
            con.execute("DELETE FROM configs WHERE id=?", (stock[0],))
            con.execute("UPDATE users SET coins=coins-? WHERE user_id=?", (cost, uid))
            con.execute(
                "INSERT INTO purchases(user_id,version,plan,coins_paid) VALUES(?,?,?,?)",
                (uid, version, plan, cost),
            )
            remaining = row[0] - cost
            con.commit()
        except Exception:
            con.rollback()
            log.exception("Purchase transaction failed")
            await q.answer("ဝယ်ယူမှု မအောင်မြင်ပါ။ ထပ်မံကြိုးစားပါ။", show_alert=True)
            return

    p = PLANS[plan]
    version_name = "Starlink Old Version" if version == "old" else "Starlink New Version"
    message = (
        "✅ VPN ဝယ်ယူမှု အောင်မြင်ပါသည်။\n\n"
        f"📦 Version - {version_name}\n"
        f"📅 သက်တမ်း - {p['days']} Day\n"
        f"📊 Data - {p['data']}\n"
        f"💸 အသုံးပြု Coin - {cost}\n"
        f"🪙 ကျန်ရှိ Coin - {remaining}\n\n"
        "🔐 သင့် VPN Config:\n"
        f"`{stock[1]}`\n\n"
        "📖 အသုံးပြုနည်းကို အောက်ပါခလုတ်မှ ကြည့်နိုင်ပါတယ်။"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("📖 VPN အသုံးပြုနည်း", url=HOW_TO_USE_URL)],
        [InlineKeyboardButton("🏠 Main Menu", callback_data="home")],
    ])
    await q.edit_message_text(message, reply_markup=markup, parse_mode="Markdown")


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data
    await q.answer()

    if data == "check_join":
        await check_join_callback(update, context)
        return

    if not await is_member(context, q.from_user.id):
        await show_join(update, context)
        return

    if data == "home":
        await send_main_menu(update, context)
    elif data == "refer":
        await referral_screen(q, context)
    elif data == "show_ref_link":
        link = f"https://t.me/{BOT_USERNAME}?start={q.from_user.id}"
        await q.message.reply_text(f"သင့်ဖိတ်ခေါ် Link (စာသားကို ဖိထားပြီး Copy လုပ်ပါ):\\n`{link}`",
                                   parse_mode="Markdown")
    elif data == "buy":
        await version_screen(q)
    elif data == "version_old":
        await plans_screen(q, context, "old")
    elif data == "version_new":
        await plans_screen(q, context, "new")
    elif data.startswith("purchase_"):
        parts = data.split("_")
        version, plan = parts[1], parts[2]
        await purchase(q, context, version, plan)


async def add_config(update: Update, context: ContextTypes.DEFAULT_TYPE, version: str):
    if update.effective_user.id != ADMIN_ID or ADMIN_ID == 0:
        await update.message.reply_text("⛔ Admin သာ အသုံးပြုနိုင်ပါတယ်။")
        return
    if len(context.args) < 2:
        await update.message.reply_text(f"အသုံးပြုပုံ: /{version}_added 6 vmess://...")
        return
    plan = context.args[0]
    config = " ".join(context.args[1:]).strip()
    if plan not in PLANS or not config.startswith("vmess://"):
        await update.message.reply_text("Plan ကို 6, 20, 60 ထဲမှရွေးပြီး vmess:// config ထည့်ပါ။")
        return
    with closing(db()) as con:
        con.execute("INSERT INTO configs(version,plan,config) VALUES(?,?,?)", (version, plan, config))
        con.commit()
    await update.message.reply_text(f"✅ {version.upper()} {plan} Coin Config ထည့်ပြီးပါပြီ။")


async def old_added(update, context):
    await add_config(update, context, "old")


async def new_added(update, context):
    await add_config(update, context, "new")


async def stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or ADMIN_ID == 0:
        await update.message.reply_text("⛔ Admin သာ အသုံးပြုနိုင်ပါတယ်။")
        return
    lines = ["📦 K2 VPN Config Stock"]
    with closing(db()) as con:
        for version in ("old", "new"):
            lines.append(f"\n{'🌐 Old' if version == 'old' else '🚀 New'} Version")
            for plan in PLANS:
                count = con.execute(
                    "SELECT COUNT(*) FROM configs WHERE version=? AND plan=?", (version, plan)
                ).fetchone()[0]
                lines.append(f"• {plan} Coin - {count} ခု")
    await update.message.reply_text("\n".join(lines))


async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or ADMIN_ID == 0:
        await update.message.reply_text("⛔ Admin သာ အသုံးပြုနိုင်ပါတယ်။")
        return
    with closing(db()) as con:
        users = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        buyers = con.execute("SELECT COUNT(DISTINCT user_id) FROM purchases").fetchone()[0]
        spent = con.execute("SELECT COALESCE(SUM(coins_paid),0) FROM purchases").fetchone()[0]
        coins = con.execute("SELECT COALESCE(SUM(coins),0) FROM users").fetchone()[0]
    await update.message.reply_text(
        "📊 K2 VPN Admin Stats\n\n"
        f"👥 စုစုပေါင်း User - {users}\n"
        f"🛒 ဝယ်ယူဖူးသူ - {buyers}\n"
        f"💸 သုံးစွဲပြီး Coin - {spent}\n"
        f"🪙 User များလက်ကျန် Coin စုစုပေါင်း - {coins}"
    )


async def add_coin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or ADMIN_ID == 0:
        await update.message.reply_text("⛔ Admin သာ အသုံးပြုနိုင်ပါတယ်။")
        return
    if len(context.args) != 2 or not all(x.isdigit() for x in context.args):
        await update.message.reply_text("အသုံးပြုပုံ: /addcoin USER_ID AMOUNT")
        return
    target, amount = map(int, context.args)
    with closing(db()) as con:
        cur = con.execute("UPDATE users SET coins=coins+? WHERE user_id=?", (amount, target))
        con.commit()
    if cur.rowcount:
        await update.message.reply_text(f"✅ User {target} ကို {amount} Coin ထည့်ပေးပြီးပါပြီ။")
    else:
        await update.message.reply_text("ဒီ User ID ကို မတွေ့ပါ။")


async def user_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or ADMIN_ID == 0:
        await update.message.reply_text("⛔ Admin သာ အသုံးပြုနိုင်ပါတယ်။")
        return
    with closing(db()) as con:
        rows = con.execute(
            "SELECT user_id, username, coins FROM users ORDER BY joined_at DESC LIMIT 30"
        ).fetchall()
    if not rows:
        await update.message.reply_text("User မရှိသေးပါ။")
        return
    lines = ["👥 နောက်ဆုံးဝင်ထားသော User 30 ဦး:"]
    for uid, username, coins in rows:
        lines.append(f"• {uid} | @{username or 'မရှိ'} | {coins} Coin")
    await update.message.reply_text("\n".join(lines))


async def error_handler(update, context):
    log.exception("Unhandled bot error", exc_info=context.error)


def main():
    init_db()
    if BOT_TOKEN == "PUT_BOT_TOKEN_HERE" or not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN ကို environment variable ထဲတွင် ထည့်ပါ။")
    if ADMIN_ID == 0:
        log.warning("ADMIN_ID မသတ်မှတ်ရသေးပါ။ Admin commands များ အလုပ်မလုပ်ပါ။")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("old_added", old_added))
    app.add_handler(CommandHandler("new_added", new_added))
    app.add_handler(CommandHandler("stock", stock))
    app.add_handler(CommandHandler("stats", admin_stats))
    app.add_handler(CommandHandler("addcoin", add_coin))
    app.add_handler(CommandHandler("users", user_list))
    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_error_handler(error_handler)
    log.info("K2 VPN bot is starting...")
    app.run_polling()


if __name__ == "__main__":
    main()
