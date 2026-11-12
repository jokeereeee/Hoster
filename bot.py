import telebot
from telebot import types
import subprocess
import os
import sys
import psutil
import json
import time
import uuid
import zipfile
import tarfile
import ast

# ----------------- CONFIGURATION & CREDENTIALS -----------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "9142046609:AAGjU73V2IIQw4VfzzR2IL_hgRBnSNpUydo")
OWNER_ID = int(os.getenv("OWNER_ID", "5471083342"))
ADMIN_USERNAME = "@radualph"
PAYOUT_CHANNEL_ID = int(os.getenv("PAYOUT_CHANNEL_ID", "-1004437555777"))

if not BOT_TOKEN:
    sys.exit("[CRITICAL ERROR] 'BOT_TOKEN' is missing!")

bot = telebot.TeleBot(BOT_TOKEN)

USERS_FILE = "allowed_users.json"
BANNED_FILE = "banned_users.json"
CONFIG_FILE = "bot_config.json"
PENDING_FILES_DIR = "pending_deployments"
HOSTED_BOTS_DIR = "hosted_bots"
MAX_CHANNELS = 10

os.makedirs(PENDING_FILES_DIR, exist_ok=True)
os.makedirs(HOSTED_BOTS_DIR, exist_ok=True)

current_dir = os.getcwd()
bg_processes = {}
waiting_for_channel_forward = set()
pending_requests = set()
pending_deployments = {}

START_TIME = time.time()

# ----------------- ESCAPE / SANITIZATION HELPERS -----------------

def escape_markdown(text):
    if not text:
        return ""
    chars = ['*', '_', '`', '[']
    for ch in chars:
        text = text.replace(ch, f"\\{ch}")
    return text

# ----------------- STORAGE HELPERS -----------------

def load_users():
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users = set(json.load(f))
                users.add(OWNER_ID)
                return users
        except Exception:
            return {OWNER_ID}
    return {OWNER_ID}

def save_users(users_set):
    users_set.add(OWNER_ID)
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(list(users_set), f, indent=4)

def load_banned():
    if os.path.exists(BANNED_FILE):
        try:
            with open(BANNED_FILE, "r", encoding="utf-8") as f:
                banned = set(json.load(f))
                banned.discard(OWNER_ID)
                return banned
        except Exception:
            return set()
    return set()

def save_banned(banned_set):
    banned_set.discard(OWNER_ID)
    with open(BANNED_FILE, "w", encoding="utf-8") as f:
        json.dump(list(banned_set), f, indent=4)

def load_config():
    default_config = {
        "required_channels": [],
        "payout_channel_id": PAYOUT_CHANNEL_ID
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if "required_channel_id" in data and data["required_channel_id"]:
                    data["required_channels"] = [{
                        "id": data["required_channel_id"],
                        "title": data.get("required_channel_title") or "Required Channel",
                        "username": data.get("required_channel_username"),
                        "invite_link": data.get("required_channel_invite_link")
                    }]
                if "required_channels" not in data:
                    data["required_channels"] = []
                if "payout_channel_id" not in data:
                    data["payout_channel_id"] = PAYOUT_CHANNEL_ID
                return data
        except Exception:
            return default_config
    return default_config

def save_config(cfg):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=4)

allowed_users = load_users()
banned_users = load_banned()
bot_config = load_config()

# ----------------- VERIFICATION & ACCESS HELPERS -----------------

def is_owner(user_id):
    return user_id == OWNER_ID

def is_banned(user_id):
    if is_owner(user_id):
        return False
    return user_id in banned_users

def is_allowed_user(user_id):
    if is_owner(user_id):
        return True
    if is_banned(user_id):
        return False
    return user_id in allowed_users

def check_channel_subscriptions(user_id):
    if is_owner(user_id):
        return True, []

    channels = bot_config.get("required_channels", [])
    if not channels:
        return True, []

    missing = []
    for ch in channels:
        ch_id = ch.get("id")
        try:
            member = bot.get_chat_member(ch_id, user_id)
            if member.status not in ['member', 'administrator', 'creator']:
                missing.append(ch)
        except Exception as e:
            print(f"[!] Error checking channel {ch_id}: {e}")
            missing.append(ch)

    return (len(missing) == 0), missing

def get_join_channels_keyboard(missing_channels):
    markup = types.InlineKeyboardMarkup(row_width=1)
    for i, ch in enumerate(missing_channels, 1):
        link = ch.get("invite_link")
        title = ch.get("title", f"Channel {i}")
        if link:
            markup.add(types.InlineKeyboardButton(f"📢 Join {title}", url=link))
    markup.add(types.InlineKeyboardButton("🔄 Verify Membership", callback_data="verify_membership"))
    return markup

def get_uptime():
    uptime_seconds = int(time.time() - START_TIME)
    days = uptime_seconds // 86400
    hours = (uptime_seconds % 86400) // 3600
    minutes = (uptime_seconds % 3600) // 60
    seconds = uptime_seconds % 60
    return f"{days}d {hours}h {minutes}m {seconds}s"

# ----------------- UI / KEYBOARDS -----------------

def get_main_menu_keyboard(user_id):
    markup = types.InlineKeyboardMarkup(row_width=2)

    btn_status = types.InlineKeyboardButton("⏳ Status", callback_data="btn_status")
    btn_vitals = types.InlineKeyboardButton("🧬 Vitals", callback_data="btn_sysinfo")
    btn_ram = types.InlineKeyboardButton("🧠 RAM", callback_data="btn_memory")
    btn_disk = types.InlineKeyboardButton("💽 Disk", callback_data="btn_disk")
    btn_ps = types.InlineKeyboardButton("⚙️ Engines (PS)", callback_data="btn_ps")
    btn_myid = types.InlineKeyboardButton("🪪 My ID", callback_data="btn_myid")
    btn_help = types.InlineKeyboardButton("📖 Help Guide", callback_data="btn_help")

    markup.add(btn_status, btn_vitals)
    markup.add(btn_ram, btn_disk)
    markup.add(btn_ps, btn_myid)

    if is_owner(user_id):
        btn_admin_panel = types.InlineKeyboardButton("👑 Admin Control Panel", callback_data="btn_admin_panel")
        markup.add(btn_admin_panel)

    markup.add(btn_help)
    return markup

def get_admin_panel_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    btn_users = types.InlineKeyboardButton("✅ Approved Users", callback_data="admin_approved_users")
    btn_banned = types.InlineKeyboardButton("🚫 Banned Users", callback_data="admin_banned_users")
    btn_pending_req = types.InlineKeyboardButton("🔑 Key Requests", callback_data="admin_key_requests")
    btn_pending_files = types.InlineKeyboardButton("📂 Pending Files", callback_data="admin_pending_files")
    btn_channels = types.InlineKeyboardButton("📢 Channel Manager", callback_data="btn_channel_info")
    btn_payout_info = types.InlineKeyboardButton("💳 Payout Log Info", callback_data="admin_payout_info")
    btn_back = types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu")

    markup.add(btn_users, btn_banned)
    markup.add(btn_pending_req, btn_pending_files)
    markup.add(btn_channels, btn_payout_info)
    markup.add(btn_back)
    return markup

def get_back_keyboard():
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu"))
    return markup

def get_admin_back_keyboard():
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="btn_admin_panel"))
    return markup

def get_help_text(user_id):
    channels = bot_config.get("required_channels", [])
    count = len(channels)
    role_badge = "👑 LIFETIME ADMIN (INFINITE ACCESS)" if is_owner(user_id) else "🔑 AUTHORIZED KEY USER"
    deploy_note = (
        "▪️ Send zip document - Pre-checks syntax, confidence & requests deployment confirmation 🚀"
        if is_owner(user_id)
        else "▪️ Send zip document - Forwards file to Admin Payout Log for code inspection & hosting 🛡"
    )
    return (
        f"⚡️ *RADUALPH HOST | NEON TERMINAL* ⚡️\n"
        f"*═════════════════════════*\n"
        f"*Access Level:* `{role_badge}`\n"
        f"Welcome to the core hosting system. 🚀\n\n"
        f"💻 *TERMINAL ACTIONS:*\n"
        f"▪️ Direct commands (`ls`, `mkdir`, `git status`)\n"
        f"▪️ `cd <dir>` - Switch active directory 📂\n"
        f"▪️ `pip install <pkg>` - Install Python package 💉\n"
        f"▪️ `python <script.py>` - Execute scripts 🔥\n\n"
        f"🗂 *FILE & HOSTING OPERATIONS:*\n"
        f"{deploy_note}\n"
        f"▪️ `/download <filename>` - Download file from server 📥\n\n"
        f"⚙️ *BACKGROUND ENGINES:*\n"
        f"▪️ `/run <cmd>` - Start background engine 🟢\n"
        f"▪️ `/stop <pid>` - Kill running engine 🛑\n"
        f"▪️ `/ps` - List all active engines 📊\n\n"
        f"🖥 *SYSTEM VITALS:*\n"
        f"▪️ `/status` - Live uptime & overview ⏳\n"
        f"▪️ `/sysinfo` - CPU & RAM utilization 🧬\n"
        f"▪️ `/disk` - Storage details 💽\n"
        f"▪️ `/memory` - RAM usage breakdown 🧠\n\n"
        f"🔑 *ACCESS & ADMIN CONTROL:*\n"
        f"▪️ `/myid` - View your Telegram User ID 🪪\n"
        f"▪️ `/menu` or `/start` - Interactive Dashboard 🎛\n"
        f"▪️ `/admin` - Open Admin Control Panel *(Admin only)* 👑\n"
        f"▪️ `/add <id>` & `/remove <id>` - Manage Key Access 🔑\n"
        f"▪️ `/ban <id>` & `/unban <id>` - Ban / Unban Users 🚫\n"
        f"▪️ `/channel` & `/channels` - Required Channels Manager 📢\n\n"
        f"🔒 *Active Channels:* `{count} / {MAX_CHANNELS}`\n"
        f"💳 *Payout Channel:* `{PAYOUT_CHANNEL_ID}`\n"
        f"*═════════════════════════*\n"
        f"*SYSTEM READY >_* Type a command or use the buttons below:"
    )

# ----------------- ADMIN PANEL & MANAGEMENT COMMANDS -----------------

@bot.message_handler(commands=['admin'])
def open_admin_panel(message):
    if not is_owner(message.from_user.id):
        bot.reply_to(message, f"💀 *[ACCESS DENIED]* Admin only. Contact {ADMIN_USERNAME} for access.", parse_mode="Markdown")
        return
    show_admin_panel(message.chat.id, None)

def show_admin_panel(chat_id, message_id=None):
    active_approved = len([u for u in allowed_users if u != OWNER_ID])
    banned_count = len(banned_users)
    req_count = len(pending_requests)
    files_count = len(pending_deployments)

    text = (
        f"👑 *[RADUALPH HOST — ADMIN CONTROL PANEL]* 👑\n"
        f"*══════════════════════════════*\n"
        f"🛡 *Master Admin:* `{OWNER_ID}` ({ADMIN_USERNAME})\n"
        f"♾ *Admin Privilege:* `LIFETIME / INFINITE ACCESS`\n"
        f"💳 *Payout Audit Channel:* `{PAYOUT_CHANNEL_ID}`\n\n"
        f"📊 *LIVE SYSTEM METRICS:*\n"
        f"▪️ ✅ Approved Key Users: `{active_approved}`\n"
        f"▪️ 🚫 Banned Users: `{banned_count}`\n"
        f"▪️ 🔑 Pending Key Requests: `{req_count}`\n"
        f"▪️ 📂 Pending File Audits: `{files_count}`\n"
        f"▪️ ⚙️ Active Engines: `{len(bg_processes)}`\n"
        f"*══════════════════════════════*\n"
        f"Select an option below to manage users, keys, and file approvals:"
    )
    markup = get_admin_panel_keyboard()
    if message_id:
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown", reply_markup=markup)
    else:
        bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown", reply_markup=markup)

@bot.message_handler(commands=['ban'])
def ban_user_cmd(message):
    if not is_owner(message.from_user.id):
        bot.reply_to(message, "💀 *[ACCESS DENIED]* Admin only.", parse_mode="Markdown")
        return
    try:
        target_id = int(message.text.split(" ")[1])
        if target_id == OWNER_ID:
            bot.reply_to(message, "👑 *[SYSTEM ERROR]* Cannot ban the Lifetime Master Admin!", parse_mode="Markdown")
            return
        banned_users.add(target_id)
        save_banned(banned_users)
        if target_id in allowed_users:
            allowed_users.remove(target_id)
            save_users(allowed_users)
        pending_requests.discard(target_id)

        bot.reply_to(message, f"🚫 *[USER BANNED]*\nUser `{target_id}` has been permanently banned and key revoked.", parse_mode="Markdown")
        try:
            bot.send_message(target_id, f"🚫 *[ACCOUNT BANNED]*\nYou have been banned from using this bot by the Administrator ({ADMIN_USERNAME}).", parse_mode="Markdown")
        except Exception:
            pass
    except Exception:
        bot.reply_to(message, "⚠️ *Format Error:*\nUse: `/ban <userid>`", parse_mode="Markdown")

@bot.message_handler(commands=['unban'])
def unban_user_cmd(message):
    if not is_owner(message.from_user.id):
        bot.reply_to(message, "💀 *[ACCESS DENIED]* Admin only.", parse_mode="Markdown")
        return
    try:
        target_id = int(message.text.split(" ")[1])
        if target_id in banned_users:
            banned_users.remove(target_id)
            save_banned(banned_users)
            bot.reply_to(message, f"✅ *[USER UNBANNED]*\nUser `{target_id}` has been removed from the ban list.", parse_mode="Markdown")
            try:
                bot.send_message(target_id, "✅ *[UNBANNED]*\nYour ban has been lifted by the Administrator. Type /start to request access.", parse_mode="Markdown")
            except Exception:
                pass
        else:
            bot.reply_to(message, "⚠️ User ID is not in the ban list.")
    except Exception:
        bot.reply_to(message, "⚠️ *Format Error:*\nUse: `/unban <userid>`", parse_mode="Markdown")

# ----------------- OWNER CHANNEL MANAGEMENT -----------------

@bot.message_handler(commands=['channel'])
def set_channel_prompt(message):
    if not is_owner(message.from_user.id):
        bot.reply_to(message, "💀 *[ACCESS DENIED]* Privilege escalation failed. Admin only.", parse_mode="Markdown")
        return

    current_count = len(bot_config.get("required_channels", []))
    if current_count >= MAX_CHANNELS:
        bot.reply_to(
            message,
            f"⚠️ *[LIMIT REACHED]* You already have `{MAX_CHANNELS}` channels added!\n"
            f"Use `/channels` or `/channel_del <id>` to remove one first.",
            parse_mode="Markdown"
        )
        return

    waiting_for_channel_forward.add(message.from_user.id)
    text = (
        f"📢 *[CHANNEL SETUP MODE]* ({current_count}/{MAX_CHANNELS} active)\n\n"
        f"1. Make sure you add this bot as an **Administrator** in your channel with invite link permissions.\n"
        f"2. **Forward any post/message from that channel to this chat right now.**\n\n"
        f"Send `/cancel` at any time to cancel."
    )
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("❌ Cancel Setup", callback_data="cancel_channel_setup"))
    bot.reply_to(message, text, parse_mode="Markdown", reply_markup=markup)

@bot.message_handler(commands=['channels'])
def list_channels_cmd(message):
    if not is_owner(message.from_user.id):
        return
    show_channel_manager(message.chat.id, None)

@bot.message_handler(commands=['channel_del'])
def delete_channel_by_arg(message):
    if not is_owner(message.from_user.id):
        return
    args = message.text.split(" ")
    if len(args) < 2:
        bot.reply_to(message, "⚠️ *Format Error:*\nUse `/channel_del <channel_id>` or `/channels` to manage with buttons.", parse_mode="Markdown")
        return
    try:
        del_id = int(args[1])
        channels = bot_config.get("required_channels", [])
        before = len(channels)
        bot_config["required_channels"] = [c for c in channels if c.get("id") != del_id]
        if len(bot_config["required_channels"]) < before:
            save_config(bot_config)
            bot.reply_to(message, f"✅ Removed channel `{del_id}`.", parse_mode="Markdown")
        else:
            bot.reply_to(message, f"❌ Channel ID `{del_id}` not found in list.", parse_mode="Markdown")
    except ValueError:
        bot.reply_to(message, "⚠️ Channel ID must be a numeric integer.")

def show_channel_manager(chat_id, message_id=None):
    channels = bot_config.get("required_channels", [])
    markup = types.InlineKeyboardMarkup(row_width=1)

    if not channels:
        text = "📢 *[CHANNEL MANAGER]*\n\nNo required channels configured yet (0/10).\nSend `/channel` to add one!"
    else:
        text = f"📢 *[CHANNEL MANAGER]* ({len(channels)}/{MAX_CHANNELS} Active)\n\n"
        for i, ch in enumerate(channels, 1):
            clean_title = escape_markdown(ch.get('title', 'Channel'))
            text += f"{i}. *{clean_title}*\n   ID: `{ch.get('id')}`\n   Link: {ch.get('invite_link') or 'None'}\n\n"
            markup.add(types.InlineKeyboardButton(f"🗑 Remove: {ch.get('title', 'Channel')[:25]}", callback_data=f"del_ch_{ch.get('id')}"))

    if len(channels) < MAX_CHANNELS:
        markup.add(types.InlineKeyboardButton("➕ Add New Channel", callback_data="add_new_channel_btn"))
    markup.add(types.InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="btn_admin_panel"))

    if message_id:
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown", reply_markup=markup)
    else:
        bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown", reply_markup=markup)

@bot.message_handler(commands=['cancel'])
def cancel_action(message):
    if message.from_user.id in waiting_for_channel_forward:
        waiting_for_channel_forward.remove(message.from_user.id)
        bot.reply_to(message, "❌ Setup cancelled.")

@bot.message_handler(commands=['add'])
def add_user(message):
    if not is_owner(message.from_user.id):
        bot.reply_to(message, "💀 *[ACCESS DENIED]* Admin only.", parse_mode="Markdown")
        return
    try:
        new_id = int(message.text.split(" ")[1])
        if new_id in banned_users:
            banned_users.remove(new_id)
            save_banned(banned_users)
        allowed_users.add(new_id)
        save_users(allowed_users)
        pending_requests.discard(new_id)
        bot.reply_to(message, f"⚡️ *[KEY ACCESS GRANTED]*\nUser `{new_id}` approved and added to authorized list! 🚀", parse_mode="Markdown")
        try:
            bot.send_message(new_id, "🎉 *[KEY ACCESS APPROVED]*\nThe Admin has approved your bot access key! Type /start to begin.", parse_mode="Markdown")
        except Exception:
            pass
    except Exception:
        bot.reply_to(message, "⚠️ *Format Error:*\nUse: `/add <userid>`", parse_mode="Markdown")

@bot.message_handler(commands=['remove'])
def remove_user(message):
    if not is_owner(message.from_user.id):
        return
    try:
        del_id = int(message.text.split(" ")[1])
        if del_id == OWNER_ID:
            bot.reply_to(message, "👑 *[SYSTEM ERROR]* Cannot revoke Lifetime Admin access! 🧠", parse_mode="Markdown")
            return
        if del_id in allowed_users:
            allowed_users.remove(del_id)
            save_users(allowed_users)
            bot.reply_to(message, f"🗑 *[KEY REVOKED]*\nUser `{del_id}` removed from authorized list! 🔌", parse_mode="Markdown")
            try:
                bot.send_message(del_id, "🔒 *[KEY REVOKED]*\nYour bot access key has been revoked by the Administrator.", parse_mode="Markdown")
            except Exception:
                pass
        else:
            bot.reply_to(message, "⚠️ User ID not found in whitelist.")
    except Exception:
        bot.reply_to(message, "⚠️ *Format Error:*\nUse: `/remove <userid>`", parse_mode="Markdown")

# ----------------- CHANNEL FORWARD CAPTURE (UP TO 10) -----------------

@bot.message_handler(func=lambda msg: msg.from_user.id in waiting_for_channel_forward and msg.forward_from_chat is not None)
def handle_channel_forward(message):
    user_id = message.from_user.id
    chat = message.forward_from_chat
    waiting_for_channel_forward.discard(user_id)

    if chat.type != 'channel':
        bot.reply_to(message, "❌ The forwarded message must be from a **Channel**. Setup cancelled.", parse_mode="Markdown")
        return

    channels = bot_config.get("required_channels", [])
    if len(channels) >= MAX_CHANNELS:
        bot.reply_to(message, f"⚠️ Maximum limit of {MAX_CHANNELS} channels reached. Remove one first using `/channels`.", parse_mode="Markdown")
        return

    channel_id = chat.id
    channel_title = chat.title or "Required Channel"
    channel_username = chat.username

    if any(c.get("id") == channel_id for c in channels):
        bot.reply_to(message, f"⚠️ Channel *{escape_markdown(channel_title)}* (`{channel_id}`) is already in your required list!", parse_mode="Markdown")
        return

    invite_link = None
    try:
        chat_info = bot.get_chat(channel_id)
        if chat_info.invite_link:
            invite_link = chat_info.invite_link
        elif channel_username:
            invite_link = f"https://t.me/{channel_username}"
        else:
            link_obj = bot.create_chat_invite_link(channel_id)
            invite_link = link_obj.invite_link
    except Exception as e:
        if channel_username:
            invite_link = f"https://t.me/{channel_username}"
        print(f"[!] Could not create or fetch invite link: {e}")

    new_channel = {
        "id": channel_id,
        "title": channel_title,
        "username": channel_username,
        "invite_link": invite_link
    }
    channels.append(new_channel)
    bot_config["required_channels"] = channels
    save_config(bot_config)

    clean_title = escape_markdown(channel_title)
    success_text = (
        f"✅ *[CHANNEL #{len(channels)} ADDED SUCCESSFULLY]*\n\n"
        f"📌 *Title:* {clean_title}\n"
        f"🆔 *Channel ID:* `{channel_id}`\n"
        f"🔗 *Link:* {invite_link or 'No link generated'}\n\n"
        f"Total Active Channels: `{len(channels)}/{MAX_CHANNELS}`\n"
        f"Users must now join all active channels before accessing the bot!"
    )
    bot.reply_to(message, success_text, parse_mode="Markdown")

# ----------------- GENERAL & DASHBOARD COMMANDS -----------------

@bot.message_handler(commands=['start', 'help', 'menu', 'commands'])
def send_menu(message):
    user_id = message.from_user.id

    if is_owner(user_id):
        text = get_help_text(user_id)
        bot.reply_to(message, text, parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
        return

    if is_banned(user_id):
        bot.reply_to(
            message,
            f"🚫 *[BANNED FROM SYSTEM]*\nYou have been banned from accessing this bot.\nContact Admin {ADMIN_USERNAME} if you believe this is a mistake.",
            parse_mode="Markdown"
        )
        return

    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(
            message,
            f"⚠️ *[MEMBERSHIP REQUIRED]*\nYou must join all `{len(missing)}` pending channel(s) below to access this terminal.",
            parse_mode="Markdown",
            reply_markup=get_join_channels_keyboard(missing)
        )
        return

    if not is_allowed_user(user_id):
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("🔑 Request Access Key from Admin", callback_data="send_auth_request"))
        bot.reply_to(
            message,
            "✅ *[CHANNELS VERIFIED]*\nYou are a member of all required channels.\n\n"
            f"🔒 *[KEY APPROVAL REQUIRED]*\nThis bot requires an approved access key from the Administrator ({ADMIN_USERNAME}).\n"
            "Click below to submit your key access request to the Admin.",
            parse_mode="Markdown",
            reply_markup=markup
        )
        return

    text = get_help_text(user_id)
    bot.reply_to(message, text, parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))

@bot.message_handler(commands=['myid'])
def my_id(message):
    bot.reply_to(message, f"🪪 *YOUR TELEGRAM ID:* `{message.from_user.id}` ⚡️", parse_mode="Markdown")

# ----------------- SYSTEM INFO / VITALS -----------------

@bot.message_handler(commands=['status'])
def server_status(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    uptime = get_uptime()
    bot.reply_to(
        message,
        f"🟢 *SERVER STATUS:* `ONLINE`\n⏳ *RUNTIME:* `{uptime}`\n⚙️ *ACTIVE ENGINES:* `{len(bg_processes)}`\n⚡️ *CONNECTION:* `SECURE`",
        parse_mode="Markdown",
        reply_markup=get_main_menu_keyboard(user_id)
    )

@bot.message_handler(commands=['sysinfo', 'disk', 'memory'])
def sys_info(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    if message.text == '/memory':
        mem = psutil.virtual_memory()
        bot.reply_to(message, f"🧠 *MEMORY CORE:*\n*Total:* `{mem.total / (1024**3):.2f} GB`\n*Used:* `{mem.used / (1024**3):.2f} GB` ({mem.percent}%) ⚡️", parse_mode="Markdown")
    elif message.text == '/disk':
        disk = psutil.disk_usage('/')
        bot.reply_to(message, f"💽 *STORAGE VAULT:*\n*Total:* `{disk.total / (1024**3):.2f} GB`\n*Used:* `{disk.used / (1024**3):.2f} GB` ({disk.percent}%) 📂", parse_mode="Markdown")
    else:
        bot.reply_to(message, f"🧬 *SYSTEM VITALS:*\n*CPU Usage:* `{psutil.cpu_percent()}%` 🔥\n*RAM Usage:* `{psutil.virtual_memory().percent}%` 🧠", parse_mode="Markdown")

# ----------------- BACKGROUND ENGINES (RUN, PS, STOP) -----------------

@bot.message_handler(commands=['run'])
def run_bg(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    global current_dir
    cmd = message.text.replace('/run', '', 1).strip()
    if not cmd:
        bot.reply_to(message, "⚠️ *Format Error:*\nUse: `/run <command>` (e.g. `/run python app.py`)", parse_mode="Markdown")
        return

    try:
        proc = subprocess.Popen(cmd, shell=True, cwd=current_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        bg_processes[proc.pid] = {'process': proc, 'cmd': cmd, 'owner': user_id}
        bot.reply_to(message, f"🟢 *[ENGINE STARTED]*\n*PID:* `{proc.pid}` ⚙️\n*CMD:* `{cmd}`\nRunning in background... 🥷", parse_mode="Markdown")
    except Exception as e:
        bot.reply_to(message, f"❌ *[CRASH]* Engine failed: {e}")

@bot.message_handler(commands=['ps'])
def list_ps(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    if not bg_processes:
        bot.reply_to(message, "💤 *[SYSTEM IDLE]* No background engines running.")
        return

    res = "📊 *[ACTIVE ENGINES]*\n*════════════════*\n"
    active_count = 0
    markup = types.InlineKeyboardMarkup()

    for pid, pinfo in list(bg_processes.items()):
        if pinfo['process'].poll() is None:
            active_count += 1
            res += f"⚙️ *PID:* `{pid}` | *CMD:* `{pinfo['cmd']}`\n"
            markup.add(types.InlineKeyboardButton(f"🛑 Kill PID {pid}", callback_data=f"kill_{pid}"))
        else:
            del bg_processes[pid]

    if active_count == 0:
        bot.reply_to(message, "💤 *[SYSTEM IDLE]* No background engines running.")
    else:
        bot.reply_to(message, res, parse_mode="Markdown", reply_markup=markup)

@bot.message_handler(commands=['stop'])
def stop_ps(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    try:
        pid = int(message.text.split(" ")[1])
        if pid in bg_processes:
            bg_processes[pid]['process'].terminate()
            del bg_processes[pid]
            bot.reply_to(message, f"🛑 *[ENGINE KILLED]* PID `{pid}` terminated successfully! 💀", parse_mode="Markdown")
        else:
            bot.reply_to(message, "⚠️ *[NOT FOUND]* Target PID does not exist in active processes.")
    except Exception:
        bot.reply_to(message, "⚠️ *Format Error:*\nUse: `/stop <pid>`", parse_mode="Markdown")

# ----------------- ADVANCED HOSTING, AST SYNTAX & CONFIDENCE ENGINE -----------------

@bot.message_handler(commands=['download'])
def download_file(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    global current_dir
    filename = message.text.replace('/download', '', 1).strip()
    if not filename:
        bot.reply_to(message, "⚠️ *Usage:* `/download <filename>`", parse_mode="Markdown")
        return

    filepath = os.path.join(current_dir, filename)
    if os.path.exists(filepath) and os.path.isfile(filepath):
        bot.reply_to(message, "📥 *[EXTRACTING]* Transmitting file... ⏳", parse_mode="Markdown")
        try:
            with open(filepath, 'rb') as f:
                bot.send_document(message.chat.id, f)
        except Exception as e:
            bot.reply_to(message, f"❌ Failed to send file: {e}")
    else:
        bot.reply_to(message, "❌ *[404]* File not found in current directory! 🔍")

def pre_analyze_archive(file_path, original_name):
    """
    Extracts archive to temporary folder, scans python files, runs AST syntax check,
    detects entry script, requirements.txt, and computes confidence score.
    Returns: (is_valid, analysis_msg, entry_script, confidence, py_files_list)
    """
    temp_id = uuid.uuid4().hex[:8]
    temp_folder = os.path.join(PENDING_FILES_DIR, f"temp_{temp_id}")
    os.makedirs(temp_folder, exist_ok=True)

    try:
        if zipfile.is_zipfile(file_path):
            with zipfile.ZipFile(file_path, 'r') as zf:
                zf.extractall(temp_folder)
        elif tarfile.is_tarfile(file_path):
            with tarfile.open(file_path, 'r:*') as tf:
                tf.extractall(temp_folder)
        else:
            target_py = os.path.join(temp_folder, original_name)
            with open(file_path, 'rb') as src, open(target_py, 'wb') as dst:
                dst.write(src.read())
    except Exception as e:
        return False, f"❌ *[DETECTION ERROR]* Archive extraction failed: `{e}`", None, "Low", []

    py_files = []
    has_requirements = False

    for root, dirs, files in os.walk(temp_folder):
        for f in files:
            if f.lower() == "requirements.txt":
                has_requirements = True
            elif f.endswith(".py"):
                full_p = os.path.join(root, f)
                rel_p = os.path.relpath(full_p, temp_folder)
                py_files.append((f, rel_p, root, full_p))

    if not py_files:
        return False, "❌ *[DETECTION ERROR]* **No Python (.py) script found in archive! Please include a valid bot script.**", None, "Low", []

    # AST Syntax Verification on all Python files
    for f_name, rel_p, f_dir, full_p in py_files:
        try:
            with open(full_p, "r", encoding="utf-8", errors="ignore") as pf:
                code_content = pf.read()
            ast.parse(code_content, filename=f_name)
        except SyntaxError as se:
            err_msg = (
                f"❌ *SYNTAX ERROR — BOT CANNOT START!* ❌\n"
                f"*══════════════════════════════*\n"
                f"🤖 *System:* `Radualph Host Engine`\n"
                f"📄 *File:* `{f_name}`\n"
                f"📍 *Line:* `{se.lineno}`\n"
                f"⚠️ *Error:* `{se.msg}`\n\n"
                f"```python\n{se.text or ''}\n```\n"
                f"**Please fix the syntax error in your bot code and re-upload a working ZIP archive!**"
            )
            return False, err_msg, None, "Low", py_files

    # Prioritize entry script search
    candidate_scripts = ["bot.py", "main.py", "app.py", "run.py", "bot_main.py"]
    best_candidate = py_files[0]
    for fname, rel_p, fdir, fp in py_files:
        if fname in candidate_scripts:
            best_candidate = (fname, rel_p, fdir, fp)
            break

    _, main_script, script_dir, main_fp = best_candidate

    # Compute Confidence Score
    confidence = "High ✅"
    try:
        with open(main_fp, "r", encoding="utf-8", errors="ignore") as mf:
            content = mf.read()
            if "infinity_polling" in content or "run_polling" in content or "uvicorn" in content or "Bot(" in content:
                confidence = "High ✅ (Ready to Host)"
            else:
                confidence = "Standard 🟢"
    except Exception:
        confidence = "Medium 🟡"

    analysis_summary = (
        f"📦 *Archive Name:* `{original_name}`\n"
        f"🔍 *Inspection Results:*\n"
        f"▪️ **Entry Script:** `{main_script}`\n"
        f"▪️ **Python Scripts Found:** `{len(py_files)}`\n"
        f"▪️ **Requirements.txt:** `{'Found ✅' if has_requirements else 'Not Found (Using Host Environment)'}`\n"
        f"▪️ **Code Syntax Status:** `PASSED (0 Syntax Errors) ✅`\n"
        f"▪️ **Deployment Confidence:** `{confidence}`"
    )

    return True, analysis_summary, main_script, confidence, py_files

def extract_and_deploy_bot(staged_path, original_name, bot_owner_id):
    """
    Extracts ZIP/tar archives into a dedicated isolated folder (`hosted_bots/bot_<owner>_<id>/`),
    installs requirements.txt if present, and spawns the bot process safely in the background.
    """
    ext_id = uuid.uuid4().hex[:8]
    extract_folder = os.path.abspath(os.path.join(HOSTED_BOTS_DIR, f"bot_{bot_owner_id}_{ext_id}"))
    os.makedirs(extract_folder, exist_ok=True)

    try:
        if zipfile.is_zipfile(staged_path):
            with zipfile.ZipFile(staged_path, 'r') as zf:
                zf.extractall(extract_folder)
        elif tarfile.is_tarfile(staged_path):
            with tarfile.open(staged_path, 'r:*') as tf:
                tf.extractall(extract_folder)
        else:
            target_py = os.path.join(extract_folder, original_name)
            with open(staged_path, 'rb') as src, open(target_py, 'wb') as dst:
                dst.write(src.read())
    except Exception as e:
        return False, f"Archive extraction failed: `{e}`", None

    req_path = None
    py_files = []
    for root, dirs, files in os.walk(extract_folder):
        for f in files:
            if f.lower() == "requirements.txt":
                req_path = os.path.join(root, f)
            elif f.endswith(".py"):
                full_p = os.path.join(root, f)
                rel_p = os.path.relpath(full_p, extract_folder)
                py_files.append((f, rel_p, root, full_p))

    if not py_files:
        return False, "No Python (.py) script found in archive!", None

    if req_path:
        try:
            subprocess.run([sys.executable, "-m", "pip", "install", "-r", req_path], check=False, capture_output=True, text=True, timeout=120)
        except Exception as e:
            print(f"[!] Pip install warning: {e}")

    candidate_scripts = ["bot.py", "main.py", "app.py", "run.py", "bot_main.py"]
    best_candidate = py_files[0]
    for fname, rel_p, fdir, fp in py_files:
        if fname in candidate_scripts:
            best_candidate = (fname, rel_p, fdir, fp)
            break

    _, main_script, script_dir, _ = best_candidate
    
    # Ensure BOT_TOKEN is inherited in background process environment
    env = os.environ.copy()
    
    run_cmd = [sys.executable, main_script]

    try:
        log_file_path = os.path.join(extract_folder, "bot_output.log")
        with open(log_file_path, "w") as log_f:
            proc = subprocess.Popen(
                run_cmd,
                cwd=script_dir,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                env=env
            )
        
        # Give process 1.5 seconds to initialize and verify it hasn't crashed immediately
        time.sleep(1.5)
        poll_res = proc.poll()
        if poll_res is not None:
            # Process crashed immediately, read log
            log_content = "Unknown error"
            if os.path.exists(log_file_path):
                with open(log_file_path, "r", encoding="utf-8", errors="ignore") as lf:
                    log_content = lf.read()[:1000]
            return False, f"Bot process exited immediately with code {poll_res}.\nLog output:\n`{log_content}`", None

        bg_processes[proc.pid] = {
            'process': proc,
            'cmd': f"Hosted Bot: {original_name} ({main_script})",
            'owner': bot_owner_id,
            'folder': extract_folder
        }
        return True, proc.pid, main_script
    except Exception as e:
        return False, None, str(e)


@bot.message_handler(content_types=['document'])
def handle_upload(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    file_name = message.document.file_name or "uploaded_bot.zip"

    try:
        req_id = uuid.uuid4().hex[:10]
        file_info = bot.get_file(message.document.file_id)
        downloaded_file = bot.download_file(file_info.file_path)

        staged_filename = f"{req_id}_{file_name}"
        staged_path = os.path.join(PENDING_FILES_DIR, staged_filename)
        with open(staged_path, 'wb') as f:
            f.write(downloaded_file)

        # Pre-analyze archive for syntax errors and confidence
        is_valid, analysis_msg, entry_script, confidence, py_files = pre_analyze_archive(staged_path, file_name)

        if not is_valid:
            if os.path.exists(staged_path):
                os.remove(staged_path)
            bot.reply_to(message, analysis_msg, parse_mode="Markdown")
            return

        # Store in pending deployments
        pending_deployments[req_id] = {
            "req_id": req_id,
            "user_id": user_id,
            "full_name": f"{message.from_user.first_name} {message.from_user.last_name or ''}".strip(),
            "username": message.from_user.username,
            "file_name": file_name,
            "staged_path": staged_path,
            "entry_script": entry_script,
            "confidence": confidence,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
        }

        # ADMIN: Show Pre-Deployment Confirmation with Confirm / Cancel buttons
        if is_owner(user_id):
            admin_confirm_markup = types.InlineKeyboardMarkup(row_width=2)
            admin_confirm_markup.add(
                types.InlineKeyboardButton("🚀 Confirm & Deploy", callback_data=f"admin_deploy_yes_{req_id}"),
                types.InlineKeyboardButton("❌ Cancel", callback_data=f"admin_deploy_no_{req_id}")
            )
            admin_confirm_text = (
                f"👑 *[ADMIN PRE-DEPLOYMENT CONFIRMATION]* 👑\n"
                f"*══════════════════════════════*\n"
                f"{analysis_msg}\n\n"
                f"⚠️ *Ready for Live Hosting.* Do you want to deploy this bot to the server?"
            )
            bot.reply_to(message, admin_confirm_text, parse_mode="Markdown", reply_markup=admin_confirm_markup)
            return

        # REGULAR USERS: Show Pre-Deployment Confirmation before forwarding to Payout Channel
        user_confirm_markup = types.InlineKeyboardMarkup(row_width=2)
        user_confirm_markup.add(
            types.InlineKeyboardButton("🚀 Yes, Send for Deployment", callback_data=f"user_deploy_yes_{req_id}"),
            types.InlineKeyboardButton("❌ Cancel", callback_data=f"user_deploy_no_{req_id}")
        )
        user_confirm_text = (
            f"📦 *[BOT PRE-DEPLOYMENT INSPECTION]* 📦\n"
            f"*══════════════════════════════*\n"
            f"{analysis_msg}\n\n"
            f"⚠️ *Code checks passed!* Do you want to submit this bot to the Admin Payout Channel for deployment audit?"
        )
        bot.reply_to(message, user_confirm_text, parse_mode="Markdown", reply_markup=user_confirm_markup)

    except Exception as e:
        bot.reply_to(message, f"❌ *[SUBMISSION FAILED]* Error: {e}")

# ----------------- USER DEPLOYMENT CONFIRMATION CALLBACKS -----------------

@bot.callback_query_handler(func=lambda call: call.data.startswith("user_deploy_"))
def handle_user_deployment_confirmation(call):
    user_id = call.from_user.id
    if is_banned(user_id):
        bot.answer_callback_query(call.id, "🚫 Banned.", show_alert=True)
        return

    parts = call.data.split("_")
    action = parts[2] # yes or no
    req_id = parts[3]

    info = pending_deployments.get(req_id)
    if not info or info["user_id"] != user_id:
        bot.answer_callback_query(call.id, "⚠️ Request expired or invalid.", show_alert=True)
        return

    if action == "no":
        pending_deployments.pop(req_id, None)
        if os.path.exists(info["staged_path"]):
            os.remove(info["staged_path"])
        bot.answer_callback_query(call.id, "❌ Deployment cancelled.")
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text="❌ *[DEPLOYMENT CANCELLED]* File discarded.",
            parse_mode="Markdown"
        )
        return

    # action == "yes": Forward to Payout Channel now
    bot.answer_callback_query(call.id, "🚀 Submitting to Payout Channel...")

    try:
        raw_full_name = info["full_name"]
        safe_full_name = escape_markdown(raw_full_name)
        safe_username = f"@{escape_markdown(info['username'])}" if info["username"] else "None"
        safe_filename = escape_markdown(info["file_name"])
        
        file_size_bytes = os.path.getsize(info["staged_path"]) if os.path.exists(info["staged_path"]) else 0
        file_size_kb = round(file_size_bytes / 1024, 2)

        payout_markup = types.InlineKeyboardMarkup(row_width=2)
        btn_approve = types.InlineKeyboardButton("✅ Approve & Host Bot", callback_data=f"deploy_approve_{req_id}")
        btn_reject = types.InlineKeyboardButton("❌ Reject File", callback_data=f"deploy_reject_{req_id}")
        btn_ban = types.InlineKeyboardButton("🚫 Reject & Ban User", callback_data=f"deploy_ban_{req_id}")
        payout_markup.add(btn_approve, btn_reject)
        payout_markup.add(btn_ban)

        # Re-generate analysis message
        _, analysis_msg, _, _, _ = pre_analyze_archive(info["staged_path"], info["file_name"])

        payout_caption = (
            f"🛡 *[PAYOUT HOSTING & AUDIT REQUEST]* 🛡\n"
            f"*══════════════════════════════*\n"
            f"🆔 *Audit ID:* `{req_id}`\n"
            f"👤 *Deployer:* {safe_full_name} ({safe_username})\n"
            f"🪪 *User ID:* `{user_id}`\n"
            f"📄 *File Name:* `{safe_filename}`\n"
            f"📦 *File Size:* `{file_size_kb} KB`\n"
            f"{analysis_msg}\n"
            f"*══════════════════════════════*\n"
            f"🔍 *Admin Action Required:* Inspect the attached bot code/archive. Approve to extract and host live in isolated sandbox."
        )

        with open(info["staged_path"], 'rb') as doc_to_send:
            bot.send_document(
                PAYOUT_CHANNEL_ID,
                doc_to_send,
                caption=payout_caption,
                parse_mode="Markdown",
                reply_markup=payout_markup
            )

        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=(
                f"⏳ *[BOT SENT FOR HOSTING & CODE AUDIT]*\n\n"
                f"📄 *File:* `{safe_filename}`\n"
                f"🆔 *Tracking ID:* `{req_id}`\n\n"
                f"Your bot archive has been submitted and forwarded to the Admin Payout Channel for inspection.\n"
                f"Once approved by the Admin, your bot will be extracted, dependencies installed, and hosted live! 🚀"
            ),
            parse_mode="Markdown"
        )
    except Exception as e:
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=f"❌ *[SUBMISSION FAILED]* Error: {e}",
            parse_mode="Markdown"
        )

# ----------------- DIRECT TERMINAL COMMANDS -----------------

@bot.message_handler(func=lambda message: not message.text.startswith('/'))
def direct_terminal(message):
    user_id = message.from_user.id
    if is_banned(user_id):
        bot.reply_to(message, "🚫 *[BANNED]* Access permanently revoked.", parse_mode="Markdown")
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ *[KEY REQUIRED]* Access restricted. Type /start to request approval.", parse_mode="Markdown")
        return
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(message, "⚠️ *Access Denied:* Please join all channels.", reply_markup=get_join_channels_keyboard(missing), parse_mode="Markdown")
        return

    global current_dir
    cmd = message.text.strip()

    if cmd.startswith("cd "):
        new_dir = cmd[3:].strip()
        target_path = os.path.abspath(os.path.join(current_dir, new_dir))
        if os.path.exists(target_path) and os.path.isdir(target_path):
            current_dir = target_path
            bot.reply_to(message, f"📂 *[DIR CHANGED]*\nNow in:\n`{current_dir}` ⚡️", parse_mode="Markdown")
        else:
            bot.reply_to(message, "❌ *[404]* Directory does not exist!")
        return

    try:
        bot.send_chat_action(message.chat.id, 'typing')
        result = subprocess.check_output(cmd, shell=True, text=True, stderr=subprocess.STDOUT, cwd=current_dir)

        if not result.strip():
            bot.reply_to(message, "✅ *[EXECUTED]* Command succeeded with empty output. 🥷", parse_mode="Markdown")
        else:
            if len(result) > 4000:
                out_path = "output.txt"
                with open(out_path, "w", encoding="utf-8") as f:
                    f.write(result)
                with open(out_path, "rb") as f:
                    bot.send_document(message.chat.id, f, caption="⚠️ *[OUTPUT TRUNCATED]* Output exceeds limits. Transmitted as file.", parse_mode="Markdown")
            else:
                bot.reply_to(message, f"```\n{result}\n```", parse_mode="Markdown")
    except subprocess.CalledProcessError as e:
        bot.reply_to(message, f"🛑 *[COMMAND ERROR]*:\n```\n{e.output}\n```", parse_mode="Markdown")
    except Exception as e:
        bot.reply_to(message, f"❌ *[SYSTEM ERROR]*: {e}")

# ----------------- INLINE CALLBACK HANDLERS -----------------

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    user_id = call.from_user.id

    if is_banned(user_id):
        bot.answer_callback_query(call.id, "🚫 You are permanently banned from using this bot.", show_alert=True)
        return

    if call.data == "verify_membership":
        is_all_joined, missing = check_channel_subscriptions(user_id)
        if is_all_joined:
            if is_allowed_user(user_id):
                bot.answer_callback_query(call.id, "✅ Verified! Welcome back.")
                bot.edit_message_text(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    text=get_help_text(user_id),
                    parse_mode="Markdown",
                    reply_markup=get_main_menu_keyboard(user_id)
                )
            else:
                bot.answer_callback_query(call.id, "✅ All channels verified!")
                markup = types.InlineKeyboardMarkup()
                markup.add(types.InlineKeyboardButton("🔑 Request Access Key from Admin", callback_data="send_auth_request"))
                channels_count = len(bot_config.get("required_channels", []))
                text = (
                    f"🎉 *[CHANNELS VERIFICATION SUCCESS]*\n\n"
                    f"You have successfully joined all `{channels_count}` official channel(s)! 🚀\n\n"
                    f"⚠️ *Next Step:* Access requires an Admin-approved key.\n"
                    f"Click below to send a key authorization request to the Admin ({ADMIN_USERNAME})."
                )
                bot.edit_message_text(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    text=text,
                    parse_mode="Markdown",
                    reply_markup=markup
                )
        else:
            bot.answer_callback_query(call.id, f"❌ You still have {len(missing)} channel(s) left to join!", show_alert=True)
            bot.edit_message_reply_markup(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                reply_markup=get_join_channels_keyboard(missing)
            )
        return

    if call.data == "send_auth_request":
        is_all_joined, missing = check_channel_subscriptions(user_id)
        if not is_all_joined:
            bot.answer_callback_query(call.id, "❌ You must join all channels first!", show_alert=True)
            return

        if is_allowed_user(user_id):
            bot.answer_callback_query(call.id, "✅ Your key is already approved!")
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=get_help_text(user_id),
                parse_mode="Markdown",
                reply_markup=get_main_menu_keyboard(user_id)
            )
            return

        raw_full_name = f"{call.from_user.first_name} {call.from_user.last_name or ''}".strip()
        safe_full_name = escape_markdown(raw_full_name)
        safe_username = "@" + escape_markdown(call.from_user.username) if call.from_user.username else "None"

        admin_markup = types.InlineKeyboardMarkup(row_width=2)
        btn_allow = types.InlineKeyboardButton("✅ Approve Key", callback_data=f"auth_allow_{user_id}")
        btn_deny = types.InlineKeyboardButton("❌ Reject Key", callback_data=f"auth_deny_{user_id}")
        btn_ban = types.InlineKeyboardButton("🚫 Ban User", callback_data=f"auth_ban_{user_id}")
        admin_markup.add(btn_allow, btn_deny)
        admin_markup.add(btn_ban)

        channels_count = len(bot_config.get("required_channels", []))
        admin_text = (
            f"🔑 *[NEW KEY ACCESS REQUEST]*\n\n"
            f"👤 *Name:* {safe_full_name}\n"
            f"🔗 *Username:* {safe_username}\n"
            f"🆔 *User ID:* `{user_id}`\n"
            f"📢 *Channels Status:* Verified Member of all `{channels_count}` channels ✅\n\n"
            f"Approve access key for this user?"
        )

        try:
            bot.send_message(OWNER_ID, admin_text, parse_mode="Markdown", reply_markup=admin_markup)
            pending_requests.add(user_id)
            bot.answer_callback_query(call.id, "📨 Key request sent to Admin!")
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text="⏳ *[KEY REQUEST TRANSMITTED]*\n\nYour key authorization request has been sent to the System Admin.\nYou will receive a notification as soon as your key is approved! 🚀",
                parse_mode="Markdown"
            )
        except Exception as e:
            bot.answer_callback_query(call.id, f"Error reaching Admin: {e}", show_alert=True)
        return

    # ADMIN: Confirm Deployment
    if call.data.startswith("admin_deploy_yes_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        req_id = call.data.replace("admin_deploy_yes_", "")
        info = pending_deployments.pop(req_id, None)
        if not info:
            bot.answer_callback_query(call.id, "⚠️ Request expired.", show_alert=True)
            return

        success, pid, main_script = extract_and_deploy_bot(info["staged_path"], info["file_name"], user_id)
        if os.path.exists(info["staged_path"]):
            os.remove(info["staged_path"])

        if success:
            bot.answer_callback_query(call.id, "✅ Deployed Successfully!")
            success_text = (
                f"👑 *[ADMIN AUTO-HOSTED & DEPLOYED]* 🚀\n\n"
                f"Hosted successfully!\n"
                f"📁 Folder: `hosted_bots/bot_{user_id}_...`\n"
                f"🚀 Main Script: `{main_script}`\n"
                f"⚙️ Running PID: `{pid}` ⚡️"
            )
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=success_text,
                parse_mode="Markdown"
            )
        else:
            bot.answer_callback_query(call.id, "Deployment failed.", show_alert=True)
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=f"❌ *[DEPLOYMENT FAILED]* Error: {pid}",
                parse_mode="Markdown"
            )
        return

    # ADMIN: Cancel Deployment
    if call.data.startswith("admin_deploy_no_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        req_id = call.data.replace("admin_deploy_no_", "")
        info = pending_deployments.pop(req_id, None)
        if info and os.path.exists(info["staged_path"]):
            os.remove(info["staged_path"])

        bot.answer_callback_query(call.id, "❌ Deployment cancelled.")
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text="❌ *[DEPLOYMENT CANCELLED]* File discarded.",
            parse_mode="Markdown"
        )
        return

    if call.data.startswith("auth_allow_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        target_uid = int(call.data.replace("auth_allow_", ""))
        banned_users.discard(target_uid)
        save_banned(banned_users)
        allowed_users.add(target_uid)
        save_users(allowed_users)
        pending_requests.discard(target_uid)

        bot.answer_callback_query(call.id, f"Key approved for {target_uid}!")
        try:
            current_txt = call.message.text or ""
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=current_txt + f"\n\n🟢 DECISION: Key Approved by Admin on {time.strftime('%Y-%m-%d %H:%M:%S')}"
            )
        except Exception:
            pass

        try:
            user_markup = types.InlineKeyboardMarkup()
            user_markup.add(types.InlineKeyboardButton("🚀 Launch Terminal Dashboard", callback_data="btn_main_menu"))
            bot.send_message(
                target_uid,
                "🎉 *[KEY ACCESS APPROVED]*\n\nThe System Admin has approved your key! You now have access to the terminal.",
                parse_mode="Markdown",
                reply_markup=user_markup
            )
        except Exception as e:
            print(f"[!] Notification to user {target_uid} failed: {e}")
        return

    if call.data.startswith("auth_deny_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        target_uid = int(call.data.replace("auth_deny_", ""))
        pending_requests.discard(target_uid)

        bot.answer_callback_query(call.id, f"Key denied for {target_uid}.")
        try:
            current_txt = call.message.text or ""
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=current_txt + f"\n\n🔴 DECISION: Key Rejected by Admin on {time.strftime('%Y-%m-%d %H:%M:%S')}"
            )
        except Exception:
            pass

        try:
            bot.send_message(target_uid, "🚫 *[KEY REQUEST REJECTED]*\nThe System Admin has rejected your key authorization request.", parse_mode="Markdown")
        except Exception:
            pass
        return

    if call.data.startswith("auth_ban_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        target_uid = int(call.data.replace("auth_ban_", ""))
        if target_uid == OWNER_ID:
            bot.answer_callback_query(call.id, "Cannot ban Admin!", show_alert=True)
            return
        banned_users.add(target_uid)
        save_banned(banned_users)
        allowed_users.discard(target_uid)
        save_users(allowed_users)
        pending_requests.discard(target_uid)

        bot.answer_callback_query(call.id, f"User {target_uid} banned!")
        try:
            current_txt = call.message.text or ""
            bot.edit_message_text(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                text=current_txt + f"\n\n🚫 DECISION: Banned by Admin on {time.strftime('%Y-%m-%d %H:%M:%S')}"
            )
        except Exception:
            pass

        try:
            bot.send_message(target_uid, f"🚫 *[BANNED]*\nYou have been permanently banned by the Administrator ({ADMIN_USERNAME}).", parse_mode="Markdown")
        except Exception:
            pass
        return

    # Payout File Approval: APPROVE & HOST BOT
    if call.data.startswith("deploy_approve_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Only Admin can approve hosting.", show_alert=True)
            return
        req_id = call.data.replace("deploy_approve_", "")
        info = pending_deployments.pop(req_id, None)
        if not info:
            bot.answer_callback_query(call.id, "⚠️ Hosting request already processed or expired.", show_alert=True)
            return

        try:
            success, pid, main_script = extract_and_deploy_bot(info["staged_path"], info["file_name"], info["user_id"])
            if os.path.exists(info["staged_path"]):
                os.remove(info["staged_path"])

            if success:
                bot.answer_callback_query(call.id, "✅ Bot Approved & Hosted Successfully!")
                old_caption = call.message.caption or ""
                new_caption = old_caption + f"\n\n🟢 STATUS: APPROVED & HOSTED (PID {pid}, Script: {main_script}) by Admin on {time.strftime('%Y-%m-%d %H:%M:%S')}"
                try:
                    bot.edit_message_caption(
                        chat_id=call.message.chat.id,
                        message_id=call.message.message_id,
                        caption=new_caption
                    )
                except Exception:
                    pass

                try:
                    bot.send_message(
                        info["user_id"],
                        f"✅ *[BOT HOSTING APPROVED]*\n\n"
                        f"📄 *File:* `{escape_markdown(info['file_name'])}`\n"
                        f"🆔 *Audit ID:* `{req_id}`\n"
                        f"🚀 *Main Script:* `{main_script}`\n"
                        f"⚙️ *Process PID:* `{pid}`\n\n"
                        f"Your bot passed inspection and is now hosted live in an isolated directory! 🚀",
                        parse_mode="Markdown"
                    )
                except Exception:
                    pass
            else:
                bot.answer_callback_query(call.id, "Hosting failed.", show_alert=True)
        except Exception as e:
            bot.answer_callback_query(call.id, f"Hosting error: {e}", show_alert=True)
        return

    if call.data.startswith("deploy_reject_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Only Admin can reject hosting.", show_alert=True)
            return
        req_id = call.data.replace("deploy_reject_", "")
        info = pending_deployments.pop(req_id, None)
        if not info:
            bot.answer_callback_query(call.id, "⚠️ Request already processed or expired.", show_alert=True)
            return

        if os.path.exists(info["staged_path"]):
            try:
                os.remove(info["staged_path"])
            except Exception:
                pass

        bot.answer_callback_query(call.id, "❌ File Rejected & Deleted.")
        old_caption = call.message.caption or ""
        new_caption = old_caption + f"\n\n🔴 STATUS: REJECTED by Admin on {time.strftime('%Y-%m-%d %H:%M:%S')}"
        try:
            bot.edit_message_caption(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                caption=new_caption
            )
        except Exception:
            pass

        try:
            bot.send_message(
                info["user_id"],
                f"❌ *[BOT HOSTING REJECTED]*\n\n"
                f"📄 *File:* `{escape_markdown(info['file_name'])}`\n"
                f"🆔 *Audit ID:* `{req_id}`\n\n"
                f"Your uploaded bot archive did not pass Admin inspection and was rejected.",
                parse_mode="Markdown"
            )
        except Exception:
            pass
        return

    if call.data.startswith("deploy_ban_"):
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        req_id = call.data.replace("deploy_ban_", "")
        info = pending_deployments.pop(req_id, None)
        if not info:
            bot.answer_callback_query(call.id, "⚠️ Request already processed or expired.", show_alert=True)
            return

        if os.path.exists(info["staged_path"]):
            try:
                os.remove(info["staged_path"])
            except Exception:
                pass

        target_uid = info["user_id"]
        if target_uid != OWNER_ID:
            banned_users.add(target_uid)
            save_banned(banned_users)
            allowed_users.discard(target_uid)
            save_users(allowed_users)

        bot.answer_callback_query(call.id, f"🚫 Rejected & Banned User {target_uid}!")
        old_caption = call.message.caption or ""
        new_caption = old_caption + f"\n\n🚫 STATUS: REJECTED & USER BANNED by Admin on {time.strftime('%Y-%m-%d %H:%M:%S')}"
        try:
            bot.edit_message_caption(
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                caption=new_caption
            )
        except Exception:
            pass

        try:
            bot.send_message(
                target_uid,
                f"🚫 *[HOSTING REJECTED & ACCOUNT BANNED]*\n\n"
                f"Your file `{escape_markdown(info['file_name'])}` was flagged during Admin inspection and your account has been permanently banned.",
                parse_mode="Markdown"
            )
        except Exception:
            pass
        return

    # ADMIN CONTROL PANEL CALLBACKS
    if call.data == "btn_admin_panel":
        if not is_owner(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        show_admin_panel(call.message.chat.id, call.message.message_id)
        bot.answer_callback_query(call.id)
        return

    if call.data == "admin_approved_users":
        if not is_owner(user_id):
            return
        other_users = [uid for uid in allowed_users if uid != OWNER_ID]
        markup = types.InlineKeyboardMarkup(row_width=1)
        if not other_users:
            text = f"✅ *[APPROVED KEY USERS]*\n\nNo standard users approved yet.\n👑 Lifetime Admin: `{OWNER_ID}`"
        else:
            text = f"✅ *[APPROVED KEY USERS]* ({len(other_users)})\n\n👑 Lifetime Admin: `{OWNER_ID}`\n\n"
            for uid in other_users:
                text += f"▪️ User ID: `{uid}`\n"
                markup.add(
                    types.InlineKeyboardButton(f"🗑 Revoke Key: {uid}", callback_data=f"panel_revoke_{uid}"),
                    types.InlineKeyboardButton(f"🚫 Ban User: {uid}", callback_data=f"panel_ban_{uid}")
                )
        markup.add(types.InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="btn_admin_panel"))
        bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        bot.answer_callback_query(call.id)
        return

    if call.data.startswith("panel_revoke_"):
        if not is_owner(user_id):
            return
        target_uid = int(call.data.replace("panel_revoke_", ""))
        if target_uid != OWNER_ID and target_uid in allowed_users:
            allowed_users.remove(target_uid)
            save_users(allowed_users)
            bot.answer_callback_query(call.id, f"Key revoked for {target_uid}")
            try:
                bot.send_message(target_uid, "🔒 *[KEY REVOKED]*\nYour bot access key has been revoked by the Admin.", parse_mode="Markdown")
            except Exception:
                pass
        show_admin_panel(call.message.chat.id, call.message.message_id)
        return

    if call.data.startswith("panel_ban_"):
        if not is_owner(user_id):
            return
        target_uid = int(call.data.replace("panel_ban_", ""))
        if target_uid != OWNER_ID:
            banned_users.add(target_uid)
            save_banned(banned_users)
            allowed_users.discard(target_uid)
            save_users(allowed_users)
            pending_requests.discard(target_uid)
            bot.answer_callback_query(call.id, f"User {target_uid} banned!")
            try:
                bot.send_message(target_uid, "🚫 *[BANNED]*\nYou have been banned by the Admin.", parse_mode="Markdown")
            except Exception:
                pass
        show_admin_panel(call.message.chat.id, call.message.message_id)
        return

    if call.data == "admin_banned_users":
        if not is_owner(user_id):
            return
        markup = types.InlineKeyboardMarkup(row_width=1)
        if not banned_users:
            text = "🚫 *[BANNED USERS LIST]*\n\nNo banned users currently."
        else:
            text = f"🚫 *[BANNED USERS LIST]* ({len(banned_users)})\n\n"
            for uid in banned_users:
                text += f"▪️ Banned ID: `{uid}`\n"
                markup.add(types.InlineKeyboardButton(f"✅ Unban User: {uid}", callback_data=f"panel_unban_{uid}"))
        markup.add(types.InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="btn_admin_panel"))
        bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        bot.answer_callback_query(call.id)
        return

    if call.data.startswith("panel_unban_"):
        if not is_owner(user_id):
            return
        target_uid = int(call.data.replace("panel_unban_", ""))
        if target_uid in banned_users:
            banned_users.remove(target_uid)
            save_banned(banned_users)
            bot.answer_callback_query(call.id, f"User {target_uid} unbanned!")
            try:
                bot.send_message(target_uid, "✅ *[UNBANNED]*\nYour ban has been lifted by the Admin. Type /start to continue.", parse_mode="Markdown")
            except Exception:
                pass
        show_admin_panel(call.message.chat.id, call.message.message_id)
        return

    if call.data == "admin_key_requests":
        if not is_owner(user_id):
            return
        markup = types.InlineKeyboardMarkup(row_width=2)
        if not pending_requests:
            text = "🔑 *[PENDING KEY REQUESTS]*\n\nNo pending key access requests."
        else:
            text = f"🔑 *[PENDING KEY REQUESTS]* ({len(pending_requests)})\n\n"
            for uid in list(pending_requests):
                text += f"▪️ User ID: `{uid}`\n"
                markup.add(
                    types.InlineKeyboardButton(f"✅ Approve {uid}", callback_data=f"auth_allow_{uid}"),
                    types.InlineKeyboardButton(f"🚫 Ban {uid}", callback_data=f"auth_ban_{uid}")
                )
        markup.add(types.InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="btn_admin_panel"))
        bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        bot.answer_callback_query(call.id)
        return

    if call.data == "admin_pending_files":
        if not is_owner(user_id):
            return
        markup = types.InlineKeyboardMarkup(row_width=1)
        if not pending_deployments:
            text = "📂 *[PENDING HOSTING AUDITS]*\n\nNo pending bot archives awaiting hosting approval."
        else:
            text = f"📂 *[PENDING HOSTING AUDITS]* ({len(pending_deployments)})\n\n"
            for req_id, info in list(pending_deployments.items()):
                text += (
                    f"🆔 `{req_id}` | 📄 `{escape_markdown(info['file_name'])}`\n"
                    f"   👤 User: `{info['user_id']}` | 🕒 {info['timestamp']}\n\n"
                )
                markup.add(
                    types.InlineKeyboardButton(f"✅ Approve & Host {info['file_name'][:15]}", callback_data=f"deploy_approve_{req_id}"),
                    types.InlineKeyboardButton(f"❌ Reject {info['file_name'][:15]}", callback_data=f"deploy_reject_{req_id}")
                )
        markup.add(types.InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="btn_admin_panel"))
        bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        bot.answer_callback_query(call.id)
        return

    if call.data == "admin_payout_info":
        if not is_owner(user_id):
            return
        text = (
            f"💳 *[PAYOUT AUDIT & HOSTING CHANNEL CONFIGURATION]*\n\n"
            f"📢 *Private Payout Channel ID:* `{PAYOUT_CHANNEL_ID}`\n"
            f"👑 *Admin ID:* `{OWNER_ID}` ({ADMIN_USERNAME})\n"
            f"🛡 *Workflow:* Every bot zip uploaded by a key-approved user is automatically forwarded to the Payout Channel with Approve / Reject / Ban buttons so you can inspect and host it live."
        )
        bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=get_admin_back_keyboard())
        bot.answer_callback_query(call.id)
        return

    if call.data == "btn_channel_info":
        if not is_owner(user_id):
            return
        show_channel_manager(call.message.chat.id, call.message.message_id)
        bot.answer_callback_query(call.id)
        return

    if call.data == "add_new_channel_btn":
        if not is_owner(user_id):
            return
        current_count = len(bot_config.get("required_channels", []))
        if current_count >= MAX_CHANNELS:
            bot.answer_callback_query(call.id, f"Limit reached ({MAX_CHANNELS} channels maximum).", show_alert=True)
            return
        waiting_for_channel_forward.add(user_id)
        text = (
            f"📢 *[ADD CHANNEL]* ({current_count}/{MAX_CHANNELS})\n\n"
            f"Make sure bot is admin in the channel.\n"
            f"Now **forward any message from that channel** here.\n\n"
            f"Send `/cancel` to cancel."
        )
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("❌ Cancel", callback_data="cancel_channel_setup"))
        bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        bot.answer_callback_query(call.id)
        return

    if call.data.startswith("del_ch_"):
        if not is_owner(user_id):
            return
        target_ch_id = int(call.data.replace("del_ch_", ""))
        channels = bot_config.get("required_channels", [])
        bot_config["required_channels"] = [c for c in channels if c.get("id") != target_ch_id]
        save_config(bot_config)
        bot.answer_callback_query(call.id, "Channel removed!")
        show_channel_manager(call.message.chat.id, call.message.message_id)
        return

    if not is_allowed_user(user_id):
        bot.answer_callback_query(call.id, "⛔ Access denied. Key approval required.", show_alert=True)
        return

    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.answer_callback_query(call.id, "⚠️ Channel membership required!", show_alert=True)
        return

    if call.data.startswith("kill_"):
        pid = int(call.data.replace("kill_", ""))
        if pid in bg_processes:
            try:
                bg_processes[pid]['process'].terminate()
                del bg_processes[pid]
                bot.answer_callback_query(call.id, f"Engine {pid} killed!")
                bot.send_message(call.message.chat.id, f"🛑 *[ENGINE KILLED]* PID `{pid}` successfully terminated.", parse_mode="Markdown")
            except Exception as e:
                bot.answer_callback_query(call.id, f"Error: {e}", show_alert=True)
        else:
            bot.answer_callback_query(call.id, "PID already stopped or not found.")
        return

    if call.data == "btn_main_menu":
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=get_help_text(user_id),
            parse_mode="Markdown",
            reply_markup=get_main_menu_keyboard(user_id)
        )
        bot.answer_callback_query(call.id)

    elif call.data == "btn_status":
        uptime = get_uptime()
        text = (
            f"🟢 *SERVER STATUS:* `ONLINE`\n"
            f"⏳ *RUNTIME:* `{uptime}`\n"
            f"⚙️ *ACTIVE ENGINES:* `{len(bg_processes)}`\n"
            f"⚡️ *CONNECTION:* `SECURE`"
        )
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode="Markdown",
            reply_markup=get_back_keyboard()
        )
        bot.answer_callback_query(call.id)

    elif call.data == "btn_sysinfo":
        cpu = psutil.cpu_percent()
        ram = psutil.virtual_memory().percent
        text = f"🧬 *SYSTEM VITALS:*\n*CPU Usage:* `{cpu}%` 🔥\n*RAM Usage:* `{ram}%` 🧠"
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode="Markdown",
            reply_markup=get_back_keyboard()
        )
        bot.answer_callback_query(call.id)

    elif call.data == "btn_memory":
        mem = psutil.virtual_memory()
        text = (
            f"🧠 *MEMORY CORE:*\n"
            f"*Total:* `{mem.total / (1024**3):.2f} GB`\n"
            f"*Used:* `{mem.used / (1024**3):.2f} GB` ({mem.percent}%) ⚡️\n"
            f"*Available:* `{mem.available / (1024**3):.2f} GB`"
        )
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode="Markdown",
            reply_markup=get_back_keyboard()
        )
        bot.answer_callback_query(call.id)

    elif call.data == "btn_disk":
        disk = psutil.disk_usage('/')
        text = (
            f"💽 *STORAGE VAULT:*\n"
            f"*Total:* `{disk.total / (1024**3):.2f} GB`\n"
            f"*Used:* `{disk.used / (1024**3):.2f} GB` ({disk.percent}%) 📂\n"
            f"*Free:* `{disk.free / (1024**3):.2f} GB`"
        )
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode="Markdown",
            reply_markup=get_back_keyboard()
        )
        bot.answer_callback_query(call.id)

    elif call.data == "btn_ps":
        if not bg_processes:
            text = "💤 *[SYSTEM IDLE]* No background engines currently active."
            markup = get_back_keyboard()
        else:
            text = "📊 *[ACTIVE ENGINES]*\n*════════════════*\n"
            markup = types.InlineKeyboardMarkup()
            for pid, pinfo in list(bg_processes.items()):
                if pinfo['process'].poll() is None:
                    text += f"⚙️ *PID:* `{pid}` | *CMD:* `{pinfo['cmd']}`\n"
                    markup.add(types.InlineKeyboardButton(f"🛑 Kill PID {pid}", callback_data=f"kill_{pid}"))
                else:
                    del bg_processes[pid]
            markup.add(types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu"))
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode="Markdown",
            reply_markup=markup
        )
        bot.answer_callback_query(call.id)

    elif call.data == "btn_myid":
        role = "👑 Lifetime Admin" if is_owner(user_id) else "🔑 Approved Key User"
        text = f"🪪 *YOUR TELEGRAM ID:* `{call.from_user.id}` ⚡️\n🛡 *ACCESS STATUS:* `{role}`"
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            parse_mode="Markdown",
            reply_markup=get_back_keyboard()
        )
        bot.answer_callback_query(call.id)

    elif call.data == "btn_help":
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=get_help_text(user_id),
            parse_mode="Markdown",
            reply_markup=get_main_menu_keyboard(user_id)
        )
        bot.answer_callback_query(call.id)

    elif call.data == "cancel_channel_setup":
        waiting_for_channel_forward.discard(user_id)
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text="❌ Channel setup was cancelled."
        )
        bot.answer_callback_query(call.id)

print(f"⚡️ RADUALPH HOST is online | Lifetime Admin: {OWNER_ID} ({ADMIN_USERNAME}) | Payout Channel: {PAYOUT_CHANNEL_ID}")
bot.infinity_polling()
