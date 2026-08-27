import os
import asyncio
import logging
import sqlite3
import threading
import time
import random
import string
import requests
from pathlib import Path
from datetime import datetime
from io import BytesIO
import qrcode
from flask import Flask, request, render_template_string

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

# Render Port Keep-Alive & Payment Redirect Server
web_app = Flask(__name__)

# Configuration Variables
BOT_TOKEN = os.getenv("BOT_TOKEN", "8995198124:AAGnYum-_GB2J55Mo5qld_IA3jSdhIm0N14")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8190985930"))
PHONEPE_NUMBER = os.getenv("PHONEPE_NUMBER", "8391067251")
UPI_ID = os.getenv("UPI_ID", "8391067251-2@ibl")
VC_GATEWAY_API_ID = os.getenv("VC_GATEWAY_API_ID", "PAYD1679D895C4FB85FFE034888")
VC_GATEWAY_URL = "https://vcapi.vcstore.site/payment_api.php"
VC_STATUS_CHECK_URL = "https://api.vcgateway.com/order/status"

# Hosted Web Domain (Render / External Service Domain)
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "https://mx-mode-shop-19.onrender.com")

@web_app.route('/')
def home():
    return "Bot Payment Gateway Server is running!"

@web_app.route('/pay')
def handle_payment_redirect():
    amount = request.args.get('amount')
    
    if not amount:
        return "Invalid payment details provided.", 400

    # Dynamic Unique Order ID Generation to prevent 'Duplicate Request Blocked' error
    random_str = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
    fresh_order_id = f"ORD{int(time.time())}{random_str}"

    # Auto-submitting HTML redirect to VC Gateway
    html_form = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Redirecting to Payment Gateway...</title>
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
    </head>
    <body onload="document.forms['gateway_form'].submit();" style="text-align:center; font-family:sans-serif; padding-top:50px;">
        <h3>Redirecting to VC Payment Gateway...</h3>
        <p>Please wait a moment.</p>
        <form name="gateway_form" action="{VC_GATEWAY_URL}" method="GET">
            <input type="hidden" name="api_key" value="{VC_GATEWAY_API_ID}">
            <input type="hidden" name="order_id" value="{fresh_order_id}">
            <input type="hidden" name="amount" value="{amount}">
        </form>
    </body>
    </html>
    """
    return render_template_string(html_form)

def run_web_server():
    port = int(os.environ.get("PORT", 8000))
    web_app.run(host="0.0.0.0", port=port)

# Logging Setup
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

USER_DEPOSIT_INPUTS = {}
USER_LOCKS = {}

def get_user_lock(user_id):
    if user_id not in USER_LOCKS:
        USER_LOCKS[user_id] = asyncio.Lock()
    return USER_LOCKS[user_id]

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "bot_database.db"

def get_db_connection():
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn

def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("PRAGMA synchronous=FULL;")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            balance REAL DEFAULT 0.0,
            referrals INTEGER DEFAULT 0,
            is_reseller INTEGER DEFAULT 0
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS panels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            duration TEXT,
            price REAL,
            details TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            panel_name TEXT,
            duration TEXT,
            price REAL,
            details TEXT,
            date TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS processed_payments (
            order_id TEXT PRIMARY KEY
        )
    """)
    conn.commit()
    conn.close()

init_db()

def is_order_processed(order_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT order_id FROM processed_payments WHERE order_id = ?", (order_id,))
    row = cursor.fetchone()
    conn.close()
    return row is not None

def mark_order_processed(order_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO processed_payments (order_id) VALUES (?)", (order_id,))
    conn.commit()
    conn.close()

def get_user(user_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT balance, referrals, is_reseller FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    is_new = False
    if not row:
        cursor.execute("INSERT INTO users (user_id, balance, referrals, is_reseller) VALUES (?, 0.0, 0, 0)", (user_id,))
        conn.commit()
        row = (0.0, 0, 0)
        is_new = True
    conn.close()
    return {"balance": row[0], "referrals": row[1], "is_reseller": bool(row[2])}, is_new

def get_all_user_ids():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM users")
    rows = cursor.fetchall()
    conn.close()
    return [row[0] for row in rows]

def update_balance(user_id, amount):
    conn = get_db_connection()
    cursor = conn.cursor()
    get_user(user_id)
    cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()
    conn.close()

def purchase_panel_transaction(user_id, panel_id, is_reseller):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT name, duration, price, details FROM panels WHERE id = ?", (panel_id,))
    panel = cursor.fetchone()
    if not panel:
        conn.close()
        return False, "❌ Panel no longer available."

    name, duration, price, details = panel
    final_price = price * 0.8 if is_reseller else price

    cursor.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
    user_row = cursor.fetchone()
    current_balance = user_row[0] if user_row else 0.0

    if current_balance < final_price:
        conn.close()
        return False, "❌ Insufficient balance. Please add funds to your account."

    cursor.execute("UPDATE users SET balance = balance - ? WHERE user_id = ?", (final_price, user_id))
    current_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("INSERT INTO orders (user_id, panel_name, duration, price, details, date) VALUES (?, ?, ?, ?, ?, ?)", (user_id, name, duration, final_price, details, current_date))
    conn.commit()
    conn.close()

    delivery_message = (
        f"🎉 *PURCHASE SUCCESSFUL!*\n━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 *Product:* {name}\n⏱ *Validity:* {duration}\n💰 *Paid Amount:* ₹{final_price:.2f}\n\n"
        f"🔑 *YOUR ACCESS DETAILS:* \n`{details}`\n━━━━━━━━━━━━━━━━━━━━\nThank you for buying with us!"
    )
    return True, delivery_message

def get_user_orders(user_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT panel_name, duration, price, details, date FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 10", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return rows

def set_reseller_status(user_id, status: bool):
    conn = get_db_connection()
    cursor = conn.cursor()
    get_user(user_id)
    cursor.execute("UPDATE users SET is_reseller = ? WHERE user_id = ?", (1 if status else 0, user_id))
    conn.commit()
    conn.close()

def add_panel_to_db(name, duration, price, details):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT INTO panels (name, duration, price, details) VALUES (?, ?, ?, ?)", (name, duration, price, details))
    conn.commit()
    conn.close()

def delete_panel_from_db(panel_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM panels WHERE id = ?", (panel_id,))
    conn.commit()
    conn.close()

def get_unique_panel_names():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT name FROM panels")
    rows = cursor.fetchall()
    conn.close()
    return [r[0] for r in rows]

def get_panels_by_name(name):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, duration, price, details FROM panels WHERE name = ?", (name,))
    rows = cursor.fetchall()
    conn.close()
    return [{"id": r[0], "duration": r[1], "price": r[2], "details": r[3]} for r in rows]

def get_all_panels():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, name, duration, price, details FROM panels")
    rows = cursor.fetchall()
    conn.close()
    return [{"id": r[0], "name": r[1], "duration": r[2], "price": r[3], "details": r[4]} for r in rows]

def generate_qr_code(url: str):
    qr_img = qrcode.make(url)
    bio = BytesIO()
    bio.name = 'qr.png'
    qr_img.save(bio, 'PNG')
    bio.seek(0)
    return bio

def check_payment_status_api(order_id: str):
    try:
        response = requests.get(f"{VC_STATUS_CHECK_URL}?order_id={order_id}", timeout=10)
        if response.status_code == 200:
            data = response.json()
            status = str(data.get("status", "")).lower()
            if status in ["paid", "success", "completed"]:
                return True, "Paid"
            elif status in ["pending", "processing"]:
                return False, "Pending"
            else:
                return False, "Not Paid"
    except Exception as e:
        logging.error(f"Status API Error: {e}")
    return False, "Error"

def get_main_keyboard(user_id):
    keyboard = [
        [InlineKeyboardButton("🛒 Buy Panel", callback_data="buy_panel")],
        [InlineKeyboardButton("💼 Balance", callback_data="balance"), InlineKeyboardButton("➕ Add Balance", callback_data="add_balance")],
        [InlineKeyboardButton("📦 My Orders", callback_data="my_orders"), InlineKeyboardButton("🤝 Referral", callback_data="referral")],
        [InlineKeyboardButton("👨‍💼 Reseller Program", callback_data="reseller"), InlineKeyboardButton("🎧 24/7 Support", callback_data="support")],
    ]
    if int(user_id) == int(ADMIN_ID):
        keyboard.append([InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")])
    return InlineKeyboardMarkup(keyboard)

def get_custom_numpad_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💰 1", callback_data="num_1"),
            InlineKeyboardButton("💰 2", callback_data="num_2"),
            InlineKeyboardButton("💰 3", callback_data="num_3")
        ],
        [
            InlineKeyboardButton("💰 4", callback_data="num_4"),
            InlineKeyboardButton("💰 5", callback_data="num_5"),
            InlineKeyboardButton("💰 6", callback_data="num_6")
        ],
        [
            InlineKeyboardButton("💰 7", callback_data="num_7"),
            InlineKeyboardButton("💰 8", callback_data="num_8"),
            InlineKeyboardButton("💰 9", callback_data="num_9")
        ],
        [
            InlineKeyboardButton("❌ Delete", callback_data="num_del"),
            InlineKeyboardButton("💰 0", callback_data="num_0"),
            InlineKeyboardButton("✅ Confirm", callback_data="num_confirm")
        ],
        [
            InlineKeyboardButton("🔄 Back", callback_data="main_menu")
        ]
    ])

def build_deposit_text(amount_str):
    val = amount_str if amount_str else "0"
    return (
        f"💰 *Custom Deposit Amount*\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"💳 *Min: ₹1 | Max: ₹10,000*\n\n"
        f"👇 *Amount:* ₹{val}\n\n"
        f"✍️ *নিচের কিবোর্ড থেকে ব্যালেন্স সিলেক্ট করে Confirm এ ক্লিক করুন:*"
    )

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    user_data, is_new = get_user(user_id)

    if is_new and int(user_id) != int(ADMIN_ID):
        username_str = f"@{user.username}" if user.username else "No Username"
        admin_alert = f"🆕 *New User Started Bot!*\n\n👤 Name: {user.full_name}\n🆔 User ID: `{user_id}`\n🌐 Username: {username_str}"
        try:
            await context.bot.send_message(chat_id=ADMIN_ID, text=admin_alert, parse_mode="Markdown")
        except Exception:
            pass

    if context.args and context.args[0].isdigit():
        referrer_id = int(context.args[0])
        if referrer_id != user_id and is_new:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (referrer_id,))
            if cursor.fetchone():
                cursor.execute("UPDATE users SET referrals = referrals + 1, balance = balance + 2.0 WHERE user_id = ?", (referrer_id,))
                conn.commit()
                try:
                    await context.bot.send_message(chat_id=referrer_id, text="🎉 You referred a new user! ₹2.00 has been added to your balance.")
                except Exception:
                    pass
            conn.close()

    welcome_text = (
        f"👑 *WELCOME TO MX MODE SHOP* 👑\n━━━━━━━━━━━━━━━━━━━━━\n"
        f"Hello {user.first_name}!\n\n🎮 *Free Fire Premium Mods & Digital Panels*\n"
        f"🔥 Fastest Delivery & Anti-Ban Free Fire Files!\n\n✨ *Featured Services:*\n"
        f" └ 🛒 **Buy Panel** (Instant Access Keys)\n └ 💎 VIP Subscriptions & Top-Up\n\n"
        f"🎧 *Customer Support:*\n └ 🟢 **24 Hours Active Customer Service**\n\n"
        f"👇 *Select an option from the menu below:*"
    )
    await update.message.reply_text(welcome_text, parse_mode="Markdown", reply_markup=get_main_keyboard(user_id))

async def process_qr_generation(context: ContextTypes.DEFAULT_TYPE, user, amount: float):
    user_id = user.id
    amt_str = str(int(amount)) if amount.is_integer() else str(amount)
    
    # Base Domain URL
    base_domain = RENDER_EXTERNAL_URL.rstrip('/') if RENDER_EXTERNAL_URL else "https://mx-mode-shop-19.onrender.com"
    payment_url = f"{base_domain}/pay?amount={amt_str}"

    qr_photo = generate_qr_code(payment_url)
    
    caption_text = (
        f"💳 *VC GATEWAY PAYMENT QR CODE*\n━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 *Amount:* ₹{amount:.2f}\n\n"
        f"📌 *Instructions:*\n"
        f"1. Scan QR Code or click **Pay Online** button below.\n"
        f"2. Complete payment of ₹{amount:.2f}.\n"
        f"3. After payment, return to bot to verify."
    )

    user_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔗 Pay Online", url=payment_url)]
    ])

    await context.bot.send_photo(chat_id=user_id, photo=qr_photo, caption=caption_text, parse_mode="Markdown", reply_markup=user_keyboard)

async def addpanel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if int(user_id) != int(ADMIN_ID):
        return

    raw_text = " ".join(context.args)
    if not raw_text or "|" not in raw_text:
        await update.message.reply_text("❌ Invalid format.\nUsage: `/addpanel Name | Duration | Price | Details`", parse_mode="Markdown")
        return

    parts = [p.strip() for p in raw_text.split("|")]
    if len(parts) != 4 or not parts[2].replace(".", "", 1).isdigit():
        await update.message.reply_text("❌ Invalid format or price.\nExample: `/addpanel VIP Panel | 1 Month | 500 | KEY-12345`", parse_mode="Markdown")
        return

    name, duration, price, details = parts[0], parts[1], float(parts[2]), parts[3]
    add_panel_to_db(name, duration, price, details)
    await update.message.reply_text(f"✅ Panel *{name}* ({duration}) added for ₹{price:.2f}!", parse_mode="Markdown")

async def addbalance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if int(user_id) != int(ADMIN_ID):
        return

    if len(context.args) != 2 or not context.args[0].isdigit() or not context.args[1].replace("-", "", 1).replace(".", "", 1).isdigit():
        await update.message.reply_text("❌ Invalid format.\nUsage: `/addbalance <user_id> <amount>`\nExample: `/addbalance 123456789 500`", parse_mode="Markdown")
        return

    target_id = int(context.args[0])
    amount = float(context.args[1])
    update_balance(target_id, amount)
    await update.message.reply_text(f"✅ Successfully added ₹{amount:.2f} to User ID `{target_id}`.", parse_mode="Markdown")
    try:
        await context.bot.send_message(chat_id=target_id, text=f"💳 Admin updated your balance by ₹{amount:.2f}!")
    except Exception:
        pass

async def setreseller_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if int(user_id) != int(ADMIN_ID):
        return

    if len(context.args) != 2 or not context.args[0].isdigit() or context.args[1] not in ["0", "1"]:
        await update.message.reply_text("❌ Invalid format.\nUsage: `/setreseller <user_id> <1 or 0>`\nExample: `/setreseller 123456789 1`", parse_mode="Markdown")
        return

    target_id = int(context.args[0])
    status = bool(int(context.args[1]))
    set_reseller_status(target_id, status)
    action_text = "granted Reseller status to" if status else "removed Reseller status from"
    await update.message.reply_text(f"✅ Successfully {action_text} User ID `{target_id}`.", parse_mode="Markdown")
    try:
        notify_msg = "🎉 You are now a Reseller!" if status else "ℹ️ Your Reseller status has been removed."
        await context.bot.send_message(chat_id=target_id, text=notify_msg)
    except Exception:
        pass

async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if int(user_id) != int(ADMIN_ID):
        await update.message.reply_text("❌ You are not authorized to use this command.")
        return

    message = " ".join(context.args).strip()
    if not message:
        await update.message.reply_text("📢 *Broadcast Message*\n\nUsage:\n`/broadcast Your message here`", parse_mode="Markdown")
        return

    user_ids = get_all_user_ids()
    if not user_ids:
        await update.message.reply_text("❌ No registered users found.")
        return

    sent, failed = 0, 0
    status_message = await update.message.reply_text(f"📢 Broadcasting message to {len(user_ids)} users...")

    for target_id in user_ids:
        try:
            await context.bot.send_message(chat_id=target_id, text=message)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await status_message.edit_text(f"📊 *Broadcast Complete!*\n\n✅ Sent: {sent}\n❌ Failed: {failed}\n👥 Total: {len(user_ids)}", parse_mode="Markdown")

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = query.from_user
    user_id = user.id
    user_data, _ = get_user(user_id)
    data = query.data

    if data.startswith("num_"):
        current_val = USER_DEPOSIT_INPUTS.get(user_id, "")
        if data == "num_del":
            current_val = current_val[:-1]
        elif data == "num_confirm":
            if not current_val or float(current_val) < 1 or float(current_val) > 10000:
                await query.answer("❌ Deposit amount must be between ₹1 and ₹10,000!", show_alert=True)
                return
            amount = float(current_val)
            USER_DEPOSIT_INPUTS[user_id] = ""
            try:
                await query.message.delete()
            except Exception:
                pass
            await process_qr_generation(context, user, amount)
            return
        else:
            digit = data.split("_")[1]
            if len(current_val) < 5:
                current_val += digit

        USER_DEPOSIT_INPUTS[user_id] = current_val
        await query.edit_message_text(
            text=build_deposit_text(current_val),
            parse_mode="Markdown",
            reply_markup=get_custom_numpad_keyboard()
        )
        return

    if data == "main_menu":
        await query.edit_message_text("🏠 *Main Menu:*", parse_mode="Markdown", reply_markup=get_main_keyboard(user_id))
    elif data == "balance":
        role = "Reseller" if user_data["is_reseller"] else "Regular User"
        text = f"💳 *Account Details*\n\n🆔 User ID: `{user_id}`\n👤 Role: {role}\n💰 Balance: ₹{user_data['balance']:.2f}"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="main_menu")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "my_orders":
        orders = get_user_orders(user_id)
        if not orders:
            text = "📦 *My Orders*\n\nYou haven't purchased any panels yet!"
        else:
            text = "📦 *YOUR ORDER HISTORY (Last 10):*\n━━━━━━━━━━━━━━━━━━━━\n\n"
            for o in orders:
                name, duration, price, details, date = o
                text += f"🔹 *Product:* {name} ({duration})\n💰 *Price:* ₹{price:.2f}\n🔑 *Details:* `{details}`\n📅 *Date:* {date}\n━━━━━━━━━━━━━━━━━━━━\n"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="main_menu")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "buy_panel":
        panel_names = get_unique_panel_names()
        if not panel_names:
            text = "❌ No panel products available for sale right now."
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="main_menu")]])
        else:
            text = "🛒 *BUY PANEL STORE*\n\nSelect a product to view duration options 👇"
            buttons = []
            temp_row = []
            for name in panel_names:
                temp_row.append(InlineKeyboardButton(name, callback_data=f"select_p_{name}"))
                if len(temp_row) == 2:
                    buttons.append(temp_row)
                    temp_row = []
            if temp_row:
                buttons.append(temp_row)
            buttons.append([InlineKeyboardButton("🔙 Back to Menu", callback_data="main_menu")])
            keyboard = InlineKeyboardMarkup(buttons)
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data.startswith("select_p_"):
        panel_name = data.split("select_p_")[1]
        variants = get_panels_by_name(panel_name)
        text = f"📦 *Product Name:* {panel_name}\n\nChoose duration options below:"
        buttons = []
        for v in variants:
            price = v["price"] * 0.8 if user_data["is_reseller"] else v["price"]
            buttons.append([InlineKeyboardButton(f"⏱ {v['duration']} - ₹{price:.2f}", callback_data=f"order_{v['id']}")])
        buttons.append([InlineKeyboardButton("🔙 Back to Store", callback_data="buy_panel")])
        keyboard = InlineKeyboardMarkup(buttons)
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data.startswith("order_"):
        async with get_user_lock(user_id):
            panel_id = int(data.split("_")[1])
            success, text = purchase_panel_transaction(user_id, panel_id, user_data["is_reseller"])
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back to Menu", callback_data="main_menu")]])
            await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "add_balance":
        USER_DEPOSIT_INPUTS[user_id] = ""
        await query.edit_message_text(
            text=build_deposit_text(""),
            parse_mode="Markdown",
            reply_markup=get_custom_numpad_keyboard()
        )
    elif data == "referral":
        bot_username = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_username}?start={user_id}"
        text = f"🔗 *Referral Program*\n\nShare your link to earn ₹2.00 per referral!\n\nYour Link:\n`{ref_link}`\n\nTotal Referrals: {user_data['referrals']}"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="main_menu")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "reseller":
        if user_data["is_reseller"]:
            text = "🌟 You are an active Reseller! You enjoy a 20% discount on all panel purchases."
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="main_menu")]])
        else:
            text = "💼 *Reseller Status*\n\nUpgrade to Reseller to get a 20% discount on all panel purchases.\nUpgrade Cost: ₹500.00"
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Upgrade for ₹500", callback_data="buy_reseller")], [InlineKeyboardButton("🔙 Back", callback_data="main_menu")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "buy_reseller":
        async with get_user_lock(user_id):
            current_user, _ = get_user(user_id)
            if current_user["balance"] >= 500.0:
                update_balance(user_id, -500.0)
                set_reseller_status(user_id, True)
                text = "🎉 Congratulations! You are now a registered Reseller."
            else:
                text = "❌ Insufficient balance to purchase Reseller status."
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back to Menu", callback_data="main_menu")]])
            await query.edit_message_text(text, reply_markup=keyboard)
    elif data == "support":
        text = "🎧 *Customer Support*\n\n🟢 **24 Hours Active Customer Service**\n\nFor questions, balance top-ups, or issues, contact our support team:\n\n👤 Telegram Owner: @mxsaminmode"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="main_menu")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "admin_panel":
        if int(user_id) != int(ADMIN_ID):
            await query.edit_message_text("❌ Access Denied.")
            return
        text = "👑 *Admin Control Panel*\nSelect an action:"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Add Panel Option", callback_data="admin_add_panel")],
            [InlineKeyboardButton("🗑️ Remove Panel", callback_data="admin_remove_panel")],
            [InlineKeyboardButton("💳 Add Balance to User", callback_data="admin_balance_info")],
            [InlineKeyboardButton("👤 Add/Remove Reseller", callback_data="admin_reseller_info")],
            [InlineKeyboardButton("🔙 Back", callback_data="main_menu")],
        ])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "admin_add_panel":
        if int(user_id) != int(ADMIN_ID):
            return
        text = "To add a panel option, send command in this format:\n\n`/addpanel Name | Duration | Price | Details`"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "admin_remove_panel":
        if int(user_id) != int(ADMIN_ID):
            return
        all_panels = get_all_panels()
        if not all_panels:
            text = "❌ No active panels found to delete."
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]])
        else:
            text = "🗑️ *REMOVE PANEL*\n\nClick a panel item below to delete it permanently:"
            buttons = [[InlineKeyboardButton(f"❌ {p['name']} ({p['duration']}) - ₹{p['price']}", callback_data=f"del_p_{p['id']}")] for p in all_panels]
            buttons.append([InlineKeyboardButton("🔙 Back", callback_data="admin_panel")])
            keyboard = InlineKeyboardMarkup(buttons)
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data.startswith("del_p_"):
        if int(user_id) != int(ADMIN_ID):
            return
        panel_id = int(data.split("del_p_")[1])
        delete_panel_from_db(panel_id)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]])
        await query.edit_message_text(f"✅ Panel ID `{panel_id}` deleted successfully!", parse_mode="Markdown", reply_markup=keyboard)
    elif data == "admin_balance_info":
        if int(user_id) != int(ADMIN_ID):
            return
        text = "💳 *ADD / REMOVE BALANCE*\n\nSend command in this format:\n`/addbalance <user_id> <amount>`"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)
    elif data == "admin_reseller_info":
        if int(user_id) != int(ADMIN_ID):
            return
        text = "👤 *ADD / REMOVE RESELLER*\n\nSend command in this format:\n`/setreseller <user_id> <1 or 0>`"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]])
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=keyboard)

def main():
    threading.Thread(target=run_web_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("addpanel", addpanel_command))
    app.add_handler(CommandHandler("addbalance", addbalance_command))
    app.add_handler(CommandHandler("setreseller", setreseller_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CallbackQueryHandler(button_callback))

    print("MX MODE SHOP Bot is running with Web Gateway Redirect Handler...")
    app.run_polling()

if __name__ == "__main__":
    main()