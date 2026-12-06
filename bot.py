"""K2 VPN Telegram bot. See README.md for installation and configuration."""

import os
import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, filters,
)

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=False)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()


def parse_admin_id(value):
    value = value.strip()
    if not value:
        return None
    try:
        admin_id = int(value)
    except ValueError as exc:
        raise ValueError("ADMIN_ID must be a positive numeric Telegram user ID.") from exc
    if admin_id <= 0:
        raise ValueError("ADMIN_ID must be a positive numeric Telegram user ID.")
    return admin_id


ADMIN_ID = parse_admin_id(os.getenv("ADMIN_ID", ""))

CHANNELS = (
    ("@k2channnel", "https://t.me/k2channnel"),
    ("@ForgeLabTEAM", "https://t.me/ForgeLabTEAM"),
)
HOW_TO_USE_URL = "https://t.me/k2VPN1"
HELP_CONTACT = "@K2OWNER1"
DB_PATH = str(BASE_DIR / "k2vpn.sqlite3")
REFERRAL_REWARD = 2
BOT_USERNAME_CACHE = None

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
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute("PRAGMA busy_timeout = 10000")
    return con


def validate_config():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is required. Set it in .env or the shell environment.")
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", BOT_TOKEN):
        raise RuntimeError("BOT_TOKEN has an invalid format.")
    if ADMIN_ID is None:
        raise RuntimeError("ADMIN_ID is required and must be a positive numeric Telegram user ID.")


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
        # Admin-managed coin exchange items. Existing databases are upgraded in place.
        con.execute("""
            CREATE TABLE IF NOT EXISTS exchange_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                coin_cost INTEGER NOT NULL CHECK(coin_cost > 0),
                message TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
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


def parse_referrer_id(payload, invited_id):
    if not payload or not payload.isascii() or not payload.isdigit():
        return None
    try:
        candidate = int(payload)
    except ValueError:
        return None
    if candidate <= 0 or candidate > 2**63 - 1 or candidate == invited_id:
        return None
    return candidate


def ensure_user(tg_user, start_payload=None):
    with closing(db()) as con:
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT user_id FROM users WHERE user_id=?", (tg_user.id,)
            ).fetchone()
            if row is None:
                referrer = parse_referrer_id(start_payload, tg_user.id)
                if referrer is not None and not con.execute(
                    "SELECT 1 FROM users WHERE user_id=?", (referrer,)
                ).fetchone():
                    referrer = None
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
        except sqlite3.Error:
            con.rollback()
            log.exception("Could not save user information")
            raise


def pay_referral_reward(invited_id):
    try:
        with closing(db()) as con:
            con.execute("BEGIN IMMEDIATE")
            invited = con.execute(
                "SELECT referred_by, referral_paid FROM users WHERE user_id=?",
                (invited_id,),
            ).fetchone()
            if not invited or invited[0] is None or invited[0] == invited_id or invited[1]:
                con.commit()
                return False

            referrer_id = invited[0]
            if not con.execute(
                "SELECT 1 FROM users WHERE user_id=?", (referrer_id,)
            ).fetchone():
                con.commit()
                return False

            existing_reward = con.execute(
                "SELECT referrer_id FROM referral_rewards WHERE invited_id=?",
                (invited_id,),
            ).fetchone()
            if existing_reward:
                con.execute(
                    "UPDATE users SET referral_paid=1 WHERE user_id=?", (invited_id,)
                )
                con.commit()
                return False

            con.execute(
                "INSERT INTO referral_rewards(referrer_id, invited_id, coins) VALUES(?,?,?)",
                (referrer_id, invited_id, REFERRAL_REWARD),
            )
            con.execute(
                "UPDATE users SET coins=coins+? WHERE user_id=?",
                (REFERRAL_REWARD, referrer_id),
            )
            con.execute(
                "UPDATE users SET referral_paid=1 WHERE user_id=?", (invited_id,)
            )
            con.commit()
            return True
    except sqlite3.Error:
        log.exception("Could not issue referral reward for invited user %s", invited_id)
        return False


async def channel_membership(context, user_id):
    missing = []
    could_not_check = []
    for channel, _ in CHANNELS:
        try:
            member = await context.bot.get_chat_member(channel, user_id)
            is_member = member.status in ("member", "administrator", "creator")
            if member.status == "restricted":
                is_member = bool(getattr(member, "is_member", False))
            if not is_member:
                missing.append(channel)
        except Exception as exc:
            log.warning(
                "Membership check failed for user %s in %s (%s)",
                user_id,
                channel,
                type(exc).__name__,
            )
            could_not_check.append(channel)
    return missing, could_not_check


async def is_member(context, user_id):
    missing, could_not_check = await channel_membership(context, user_id)
    return not missing and not could_not_check


async def get_bot_username(context):
    global BOT_USERNAME_CACHE
    if BOT_USERNAME_CACHE:
        return BOT_USERNAME_CACHE
    try:
        bot_user = await context.bot.get_me()
        if not bot_user.username:
            raise ValueError("Telegram bot account has no username")
        BOT_USERNAME_CACHE = bot_user.username.lstrip("@")
        return BOT_USERNAME_CACHE
    except Exception as exc:
        log.warning("Could not retrieve bot username (%s)", type(exc).__name__)
        return None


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
        [InlineKeyboardButton("🎁 Coin ဖြင့် လဲလှယ်ရန်", callback_data="exchange")],
        [InlineKeyboardButton("👥 သူငယ်ချင်းဖိတ်ခေါ်ရန်", callback_data="refer")],
    ]
    return text, InlineKeyboardMarkup(keyboard)


async def show_join(update, context, missing=None, could_not_check=None):
    if missing is None:
        missing, could_not_check = await channel_membership(
            context, update.effective_user.id
        )
    required = "\n".join(f"• {channel}" for channel in missing)
    text = (
        "⚠️ Bot ကိုအသုံးပြုရန် အောက်ပါ Channel နှစ်ခုလုံးကို Join ပေးပါ။\n"
        f"{required}"
    )
    if could_not_check:
        channels = ", ".join(could_not_check)
        text += f"\n\n{channels} ကို စစ်ဆေးမရပါ။ ခဏကြာပြီး ထပ်စစ်ပါ။"
    keyboard = [
        [InlineKeyboardButton("📢 @k2channnel Join ရန်", url=CHANNELS[0][1])],
        [InlineKeyboardButton("📢 @ForgeLabTEAM Join ရန်", url=CHANNELS[1][1])],
        [InlineKeyboardButton("✅ အဖွဲ့ဝင်မှု စစ်ဆေးရန်", callback_data="check_join")],
    ]
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payload = context.args[0] if context.args else None
    ensure_user(update.effective_user, payload)
    missing, could_not_check = await channel_membership(context, update.effective_user.id)
    if missing or could_not_check:
        await show_join(update, context, missing, could_not_check)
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
    missing, could_not_check = await channel_membership(context, q.from_user.id)
    if not missing and not could_not_check:
        await q.answer()
        pay_referral_reward(q.from_user.id)
        await send_main_menu(update, context)
    else:
        await q.answer("Channel နှစ်ခုလုံးကို Join လုပ်ပြီး စစ်ဆေးပါ။", show_alert=True)
        await show_join(update, context, missing, could_not_check)


def back_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu သို့ ပြန်သွားရန်", callback_data="home")]])


async def referral_screen(q, context):
    uid = q.from_user.id
    bot_username = await get_bot_username(context)
    with closing(db()) as con:
        invited = con.execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (uid,)).fetchone()[0]
        earned = con.execute(
            "SELECT COALESCE(SUM(coins),0) FROM referral_rewards WHERE referrer_id=?", (uid,)
        ).fetchone()[0]
    link_text = (
        f"🔗 သင့်ဖိတ်ခေါ် Link:\nhttps://t.me/{bot_username}?start={uid}\n\n"
        if bot_username
        else "🔗 ဖိတ်ခေါ် Link ကို ယခုရယူမရပါ။ ခဏကြာပြီး ထပ်ကြိုးစားပါ။\n\n"
    )
    text = (
        "👥 သူငယ်ချင်းဖိတ်ခေါ်ရန်\n\n"
        "🎁 သူငယ်ချင်းများကို ဖိတ်ခေါ်ပြီး Coin များ ရယူလိုက်ပါ။\n\n"
        f"{link_text}"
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
    if version not in ("old", "new") or plan not in PLANS:
        await q.answer("Plan မမှန်ကန်ပါ။", show_alert=True)
        return
    cost = int(plan)

    # Use a single transaction so a config is reserved once and coins are deducted
    # only when stock exists and the user has enough coins.
    try:
        with closing(db()) as con:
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
    except sqlite3.Error:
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
    await q.answer()
    await q.edit_message_text(message, reply_markup=markup, parse_mode="Markdown")


async def exchange_screen(q, context):
    user = get_user(q.from_user.id)
    coins = user[3] if user else 0
    with closing(db()) as con:
        items = con.execute(
            "SELECT id, coin_cost, message FROM exchange_items WHERE active=1 ORDER BY coin_cost, id"
        ).fetchall()

    if not items:
        await q.edit_message_text(
            f"🎁 Coin လဲလှယ်ရန် စာရင်းမရှိသေးပါ။\n\n🪙 သင့်လက်ကျန် - {coins} Coin",
            reply_markup=back_keyboard(),
        )
        return

    rows = []
    for item_id, cost, message in items:
        preview = " ".join(message.split())
        if len(preview) > 34:
            preview = preview[:31] + "..."
        rows.append([InlineKeyboardButton(
            f"🪙 {cost} Coin - {preview}",
            callback_data=f"exchange_view_{item_id}",
        )])
    rows.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="home")])
    await q.edit_message_text(
        f"🎁 Coin လဲလှယ်ရန်\n\n🪙 သင့်လက်ကျန် - {coins} Coin\n"
        "လဲလှယ်လိုသည့်အကြောင်းအရာကို ရွေးချယ်ပါ။",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def exchange_item_view(q, item_id):
    with closing(db()) as con:
        item = con.execute(
            "SELECT coin_cost, message FROM exchange_items WHERE id=? AND active=1",
            (item_id,),
        ).fetchone()
    if not item:
        await q.answer("ဒီအကြောင်းအရာကို မရရှိနိုင်တော့ပါ။", show_alert=True)
        return
    user = get_user(q.from_user.id)
    coins = user[3] if user else 0
    cost, message = item
    await q.edit_message_text(
        f"🎁 လဲလှယ်မည့်အကြောင်းအရာ\n\n{message}\n\n"
        f"💰 လိုအပ်သော Coin - {cost}\n🪙 သင့်လက်ကျန် - {coins}",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Coin ဖြင့် လဲလှယ်မည်", callback_data=f"exchange_confirm_{item_id}")],
            [InlineKeyboardButton("⬅️ နောက်သို့", callback_data="exchange")],
        ]),
    )


async def redeem_exchange_item(q, item_id):
    uid = q.from_user.id
    try:
        with closing(db()) as con:
            con.execute("BEGIN IMMEDIATE")
            item = con.execute(
                "SELECT coin_cost, message FROM exchange_items WHERE id=? AND active=1",
                (item_id,),
            ).fetchone()
            user = con.execute("SELECT coins FROM users WHERE user_id=?", (uid,)).fetchone()
            if not item or not user:
                con.rollback()
                await q.answer("လဲလှယ်ရန် အချက်အလက် မတွေ့ပါ။", show_alert=True)
                return
            cost, message = item
            if user[0] < cost:
                con.rollback()
                await q.answer("Coin မလုံလောက်ပါ။", show_alert=True)
                return
            con.execute("UPDATE users SET coins=coins-? WHERE user_id=?", (cost, uid))
            con.commit()
            remaining = user[0] - cost
    except sqlite3.Error:
        log.exception("Coin exchange failed for user %s", uid)
        await q.answer("လဲလှယ်မှု မအောင်မြင်ပါ။ ထပ်မံကြိုးစားပါ။", show_alert=True)
        return

    await q.answer("လဲလှယ်မှု အောင်မြင်ပါသည်။")
    await q.edit_message_text(
        f"✅ လဲလှယ်မှု အောင်မြင်ပါသည်။\n\n{message}\n\n"
        f"💸 အသုံးပြု Coin - {cost}\n🪙 ကျန်ရှိ Coin - {remaining}",
        reply_markup=back_keyboard(),
    )


def is_admin(user_id):
    return ADMIN_ID is not None and user_id == ADMIN_ID


def admin_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ လဲလှယ်စာ အသစ်ထည့်ရန်", callback_data="admin_add_item")],
        [InlineKeyboardButton("📦 လဲလှယ်စာများ ကြည့်ရန်", callback_data="admin_items")],
        [InlineKeyboardButton("🏠 Main Menu", callback_data="home")],
    ])


async def admin_panel(update, context):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin သာ အသုံးပြုနိုင်ပါတယ်။")
        return
    await update.message.reply_text(
        "⚙️ Admin Panel\n\n"
        "Coin လဲလှယ်ရန် စာသားများကို ဒီနေရာမှ စီမံနိုင်ပါတယ်။",
        reply_markup=admin_keyboard(),
    )


async def admin_exchange_items(q):
    if not is_admin(q.from_user.id):
        await q.answer("Admin သာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
        return
    with closing(db()) as con:
        items = con.execute(
            "SELECT id, coin_cost, message FROM exchange_items WHERE active=1 ORDER BY id DESC"
        ).fetchall()
    if not items:
        await q.edit_message_text("လဲလှယ်စာ မရှိသေးပါ။", reply_markup=admin_keyboard())
        return
    rows = []
    lines = ["📦 လဲလှယ်စာစာရင်း"]
    for item_id, cost, message in items:
        preview = " ".join(message.split())
        if len(preview) > 28:
            preview = preview[:25] + "..."
        lines.append(f"#{item_id} | {cost} Coin | {preview}")
        rows.append([InlineKeyboardButton(
            f"🗑 #{item_id} ဖျက်ရန်", callback_data=f"admin_delete_item_{item_id}"
        )])
    rows.append([InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")])
    await q.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


async def admin_text_input(update, context):
    if not context.user_data.get("awaiting_exchange_item"):
        return
    if not is_admin(update.effective_user.id):
        context.user_data.pop("awaiting_exchange_item", None)
        return
    raw = (update.message.text or "").strip()
    if "|" not in raw:
        await update.message.reply_text(
            "ပုံစံမမှန်ပါ။\nဥပမာ - `10 | Premium Account ရယူရန်`\n"
            "စာသားကို အောက်တစ်ကြောင်းမှစ၍ အများကြီးရေးနိုင်ပါတယ်။",
            parse_mode="Markdown",
        )
        return
    cost_text, message = raw.split("|", 1)
    message = message.strip()
    if not cost_text.strip().isdigit() or int(cost_text.strip()) <= 0 or not message:
        await update.message.reply_text("Coin သည် 1 နှင့်အထက် ဖြစ်ရမည်။ စာသားလည်း ထည့်ပါ။")
        return
    with closing(db()) as con:
        con.execute(
            "INSERT INTO exchange_items(coin_cost, message) VALUES(?,?)",
            (int(cost_text.strip()), message),
        )
        con.commit()
    context.user_data.pop("awaiting_exchange_item", None)
    await update.message.reply_text("✅ Coin လဲလှယ်စာ အသစ်ထည့်ပြီးပါပြီ။", reply_markup=admin_keyboard())


async def admin_delete_exchange_item(q, item_id):
    if not is_admin(q.from_user.id):
        await q.answer("Admin သာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
        return
    with closing(db()) as con:
        cur = con.execute("DELETE FROM exchange_items WHERE id=?", (item_id,))
        con.commit()
    await q.answer("ဖျက်ပြီးပါပြီ။" if cur.rowcount else "စာရင်းမတွေ့ပါ။")
    await admin_exchange_items(q)


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data

    if data == "check_join":
        await check_join_callback(update, context)
        return
    if not isinstance(data, str):
        await q.answer("တောင်းဆိုမှု မမှန်ကန်ပါ။", show_alert=True)
        return

    missing, could_not_check = await channel_membership(context, q.from_user.id)
    if missing or could_not_check:
        await q.answer()
        await show_join(update, context, missing, could_not_check)
        return

    if data == "exchange":
        await q.answer()
        await exchange_screen(q, context)
    elif data.startswith("exchange_view_"):
        await q.answer()
        await exchange_item_view(q, int(data.rsplit("_", 1)[1]))
    elif data.startswith("exchange_confirm_"):
        await redeem_exchange_item(q, int(data.rsplit("_", 1)[1]))
    elif data == "admin_home":
        if not is_admin(q.from_user.id):
            await q.answer("Admin သာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
            return
        await q.answer()
        await q.edit_message_text("⚙️ Admin Panel", reply_markup=admin_keyboard())
    elif data == "admin_add_item":
        if not is_admin(q.from_user.id):
            await q.answer("Admin သာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
            return
        context.user_data["awaiting_exchange_item"] = True
        await q.answer()
        await q.message.reply_text(
            "➕ လဲလှယ်စာအသစ် ထည့်ရန်\n\n"
            "ပုံစံ - `Coin | စာသား`\n"
            "ဥပမာ - `10 | Premium Account ရယူရန်`\n\n"
            "စာသားကို တစ်ကြောင်းထက်ပို၍ ထည့်နိုင်ပါတယ်။",
            parse_mode="Markdown",
        )
    elif data == "admin_items":
        await q.answer()
        await admin_exchange_items(q)
    elif data.startswith("admin_delete_item_"):
        await admin_delete_exchange_item(q, int(data.rsplit("_", 1)[1]))
    elif data == "home":
        await q.answer()
        await send_main_menu(update, context)
    elif data == "refer":
        await q.answer()
        await referral_screen(q, context)
    elif data == "show_ref_link":
        bot_username = await get_bot_username(context)
        if not bot_username:
            await q.answer("ဖိတ်ခေါ် Link ကို ယခုရယူမရပါ။ ခဏကြာပြီး ထပ်ကြိုးစားပါ။", show_alert=True)
            return
        link = f"https://t.me/{bot_username}?start={q.from_user.id}"
        await q.answer()
        await q.message.reply_text(
            f"သင့်ဖိတ်ခေါ် Link (စာသားကို ဖိထားပြီး Copy လုပ်ပါ):\n`{link}`",
            parse_mode="Markdown",
        )
    elif data == "buy":
        await q.answer()
        await version_screen(q)
    elif data == "version_old":
        await q.answer()
        await plans_screen(q, context, "old")
    elif data == "version_new":
        await q.answer()
        await plans_screen(q, context, "new")
    elif data.startswith("purchase_"):
        parts = data.split("_")
        if len(parts) != 3:
            await q.answer("တောင်းဆိုမှု မမှန်ကန်ပါ။", show_alert=True)
            return
        version, plan = parts[1], parts[2]
        await purchase(q, context, version, plan)
    else:
        await q.answer("ဤရွေးချယ်မှုကို မသိရှိပါ။", show_alert=True)


async def add_config(update: Update, context: ContextTypes.DEFAULT_TYPE, version: str):
    if ADMIN_ID is None or update.effective_user.id != ADMIN_ID:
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
    if ADMIN_ID is None or update.effective_user.id != ADMIN_ID:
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
    if ADMIN_ID is None or update.effective_user.id != ADMIN_ID:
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
    if ADMIN_ID is None or update.effective_user.id != ADMIN_ID:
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
    if ADMIN_ID is None or update.effective_user.id != ADMIN_ID:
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
    log.error("Unhandled bot error (%s)", type(context.error).__name__)


def main():
    validate_config()
    init_db()

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("old_added", old_added))
    app.add_handler(CommandHandler("new_added", new_added))
    app.add_handler(CommandHandler("stock", stock))
    app.add_handler(CommandHandler("stats", admin_stats))
    app.add_handler(CommandHandler("addcoin", add_coin))
    app.add_handler(CommandHandler("users", user_list))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, admin_text_input))
    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_error_handler(error_handler)
    log.info("K2 VPN bot is starting...")
    app.run_polling()


if __name__ == "__main__":
    main()
