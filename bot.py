#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
================================================================================
RADUALPH HOST & ENTERPRISE CLOUD TERMINAL (v22.0 AI Auto-Fix & Env Agent Edition)
================================================================================
Author / Brand: Radualph / Lolita Cloud Enterprise (@maxxproduction)
New Features & Architecture in v22.0:
    1. Post-Upload Interactive Deployment Flow:
       - Upload a file (.zip, .tar, .py, .js) or GitHub repo -> Bot shows 2 buttons:
         [🚀 Deploy Now]  and  [⚙️ Add Variables & Deploy]
       - Users/Admins can add multiple KEY=VALUE environment variables before
         deploying AND manage/edit/delete variables per bot anytime from `/bots`.
       - Variables are injected directly into the hosted bot's process environment
         AND written to a `.env` file inside the bot's working directory.
    2. Intelligent Deploy Bug-Detection & Auto-Fix Agents (Railway-Style):
       - Pre-Flight Code & Archive Agent:
         * Scans uploaded ZIP/scripts before launch for syntax errors, missing
           `requirements.txt` imports (auto-generates missing pip packages!),
           broken relative paths, hardcoded placeholder tokens (`YOUR_BOT_TOKEN`,
           `BOT_TOKEN_HERE`, empty `BOT_TOKEN = ""`), or missing env vars.
         * Offers interactive [🛠 Auto-Fix & Deploy] button when fixable bugs are
           detected, or prompts the user directly ("Missing BOT_TOKEN — reply with
           your BOT_TOKEN now to auto-inject & deploy!").
       - Runtime Crash & Missing-Details Recovery Agent:
         * Monitors startup & runtime logs in real time.
         * Detects missing environment variables (`KeyError: 'BOT_TOKEN'`,
           `ValueError: Token is invalid`, `Unauthorized`, `ModuleNotFoundError`,
           `SyntaxError`, `IndentationError`, port binding conflicts).
         * If a token/API key/env var is missing or invalid, the Agent asks the user
           directly in chat for the missing value, saves it to the bot's variables,
           and automatically redeploys!
         * If a module is missing (`ModuleNotFoundError`), the Agent auto-installs
           the package via `pip` and restarts the bot automatically!
    3. Enterprise Log System:
       - Timestamped structured logs, live tail viewer, downloadable `.log` file
         export, error-only filter, and clear-logs button per bot.
    4. Full Payout/Review Channel Approval System + Persistence + Quotas:
       - Payout/Review Channel (`-1004437555777`) approval workflow preserved.
       - Quotas: Global 100 bots | Admin 50 bots | User 5 bots.
       - Multi-admin support + atomic JSON persistence + boot auto-recovery.
================================================================================
"""

import telebot
from telebot import types
import subprocess
import os
import sys
import re
import ast
import signal
import psutil
import json
import time
import threading
import traceback
import logging
import shutil
import zipfile
import tarfile
from datetime import datetime

# ------------------------------------------------------------------------------
# 1. LOGGING & ENVIRONMENT CONFIGURATION
# ------------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("RadualphEnterpriseHost")

BOT_TOKEN = os.getenv("BOT_TOKEN", "8738739768:AAHXCnbQv4zQ3WF-S-xRygORMCRakyOBgDY").strip()
OWNER_ID_ENV = os.getenv("OWNER_ID", "5471083342").strip()
ADMIN_IDS_ENV = os.getenv("ADMIN_IDS", "").strip()
PAYOUT_CHANNEL_ENV = os.getenv("PAYOUT_CHANNEL_ID", "-1004437555777").strip()
MAIN_CHANNEL_USERNAME = os.getenv("MAIN_CHANNEL", "@maxxproduction").strip()

MAX_TOTAL_BOTS = int(os.getenv("MAX_TOTAL_BOTS", "100"))
MAX_BOTS_PER_USER = int(os.getenv("MAX_BOTS_PER_USER", "5"))
MAX_BOTS_PER_ADMIN = int(os.getenv("MAX_BOTS_PER_ADMIN", "50"))
MAX_CHANNELS = int(os.getenv("MAX_CHANNELS", "10"))
MAX_LOG_BYTES = int(os.getenv("MAX_LOG_BYTES", str(1024 * 1024)))  # 1 MB per bot log cap
AUTO_RESTART_CRASHED = os.getenv("AUTO_RESTART_CRASHED", "true").lower() in ("1", "true", "yes")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "AQ.Ab8RN6LAZJ5EPAEUIEmG3uKGP-fgy78fMLDIvI5nFTqRqpLTmQ").strip()

def _get_gemini_api_key() -> str:
    if GEMINI_API_KEY:
        return GEMINI_API_KEY
    try:
        with state_lock:
            cfg = load_bot_config() if callable(globals().get("load_bot_config")) else {}
        if isinstance(cfg, dict) and cfg.get("gemini_api_key"):
            return str(cfg["gemini_api_key"]).strip()
    except Exception:
        pass
    return ""

def _target_python_for_dir(work_cwd: str) -> str:
    # Prefer virtual environment python if present in /app/.venv or project/parent dirs
    candidates = [
        "/app/.venv/bin/python3",
        os.path.join(work_cwd or "", ".venv", "bin", "python3"),
        os.path.join(os.path.dirname(work_cwd or ""), ".venv", "bin", "python3"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return sys.executable

def gemini_verify_or_fix(prompt_text: str, timeout: int = 12) -> str:
    """Optional Gemini verification helper using urllib/requests; never blocks if unavailable."""
    api_key = _get_gemini_api_key()
    if not api_key or not prompt_text:
        return ""
    try:
        import urllib.request
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
        payload = json.dumps({
            "contents": [{"parts": [{"text": prompt_text[:3500]}]}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 400}
        }).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        cands = data.get("candidates") or []
        if cands:
            parts = (cands[0].get("content") or {}).get("parts") or []
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    except Exception as e:
        logger.debug(f"Gemini helper skipped/failed: {e}")
    return ""

PERSISTENT_DIR = os.path.abspath(os.getenv("PERSISTENT_DIR", "."))
os.makedirs(PERSISTENT_DIR, exist_ok=True)

if not BOT_TOKEN:
    sys.exit("[CRITICAL ERROR] 'BOT_TOKEN' environment variable is missing!")

try:
    OWNER_ID = int(OWNER_ID_ENV)
    PAYOUT_CHANNEL_ID = int(PAYOUT_CHANNEL_ENV)
except ValueError:
    sys.exit("[CRITICAL ERROR] 'OWNER_ID' and 'PAYOUT_CHANNEL_ID' must be valid integers!")

ENV_ADMIN_IDS = set()
if ADMIN_IDS_ENV:
    for part in ADMIN_IDS_ENV.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            ENV_ADMIN_IDS.add(int(part))

bot = telebot.TeleBot(BOT_TOKEN, parse_mode=None, threaded=True, num_threads=20)

# ------------------------------------------------------------------------------
# 2. STORAGE PATHS & THREAD-SAFE STATE
# ------------------------------------------------------------------------------
USERS_FILE = os.path.join(PERSISTENT_DIR, "allowed_users.json")
CONFIG_FILE = os.path.join(PERSISTENT_DIR, "bot_config.json")
ACTIVE_BOTS_FILE = os.path.join(PERSISTENT_DIR, "active_bots.json")
PENDING_DEPS_FILE = os.path.join(PERSISTENT_DIR, "pending_deployments.json")
STAGED_UPLOADS_FILE = os.path.join(PERSISTENT_DIR, "staged_uploads.json")

BASE_WORK_DIR = os.path.join(PERSISTENT_DIR, "users_data")
os.makedirs(BASE_WORK_DIR, exist_ok=True)

state_lock = threading.RLock()
active_bots = {}                    # {bot_id: {...}}
pending_deployments = {}            # {dep_id: {...}} -> awaiting Admin payout channel approval
staged_uploads = {}                 # {stage_id: {...}} -> uploaded by user, choosing Deploy vs Add Variables
user_input_states = {}              # {user_id: {'action': ..., ...}} -> interactive chat prompts
waiting_for_channel_forward = set()
START_TIME = time.time()

# ------------------------------------------------------------------------------
# 3. ATOMIC JSON PERSISTENCE & HELPERS
# ------------------------------------------------------------------------------

def atomic_json_save(filepath: str, data) -> None:
    tmp_path = f"{filepath}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
        os.replace(tmp_path, filepath)
    except Exception as e:
        logger.error(f"Error saving {filepath}: {e}")
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

def escape_markdown(text: str) -> str:
    if not text:
        return ""
    for ch in ['*', '_', '`', '[', ']']:
        text = text.replace(ch, f"\\{ch}")
    return str(text)

def load_users() -> dict:
    default_data = {str(OWNER_ID): None}
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    migrated = {str(uid): None for uid in data}
                    migrated[str(OWNER_ID)] = None
                    atomic_json_save(USERS_FILE, migrated)
                    return migrated
                elif isinstance(data, dict):
                    data[str(OWNER_ID)] = None
                    return data
        except Exception as e:
            logger.error(f"Error loading users: {e}")
    return default_data

def save_users(users_dict: dict) -> None:
    with state_lock:
        atomic_json_save(USERS_FILE, users_dict)

def get_default_main_channel_entry() -> dict:
    clean_uname = MAIN_CHANNEL_USERNAME.lstrip("@")
    return {
        "id": f"@{clean_uname}",
        "title": f"Main Channel (@{clean_uname})",
        "username": clean_uname,
        "invite_link": f"https://t.me/{clean_uname}"
    }

def load_config() -> dict:
    default_ch = get_default_main_channel_entry()
    default_config = {
        "required_channels": [default_ch],
        "payout_channel": PAYOUT_CHANNEL_ID,
        "admin_ids": sorted(list(ENV_ADMIN_IDS))
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if "required_channels" not in data or not isinstance(data["required_channels"], list):
                    data["required_channels"] = [default_ch]
                else:
                    clean_uname = MAIN_CHANNEL_USERNAME.lstrip("@").lower()
                    has_main = any(
                        str(c.get("username", "")).lower() == clean_uname or
                        str(c.get("id", "")).lstrip("@").lower() == clean_uname
                        for c in data["required_channels"]
                    )
                    if not has_main:
                        data["required_channels"].insert(0, default_ch)
                if "payout_channel" not in data:
                    data["payout_channel"] = PAYOUT_CHANNEL_ID
                saved_admins = set(int(x) for x in data.get("admin_ids", []) if str(x).lstrip("-").isdigit())
                data["admin_ids"] = sorted(list(saved_admins | ENV_ADMIN_IDS))
                atomic_json_save(CONFIG_FILE, data)
                return data
        except Exception as e:
            logger.error(f"Error loading config: {e}")
    atomic_json_save(CONFIG_FILE, default_config)
    return default_config

def save_config(cfg: dict) -> None:
    with state_lock:
        atomic_json_save(CONFIG_FILE, cfg)

def save_active_bots_state() -> None:
    with state_lock:
        serializable = {}
        for bid, b in active_bots.items():
            serializable[bid] = {
                "id": b["id"],
                "user_id": b["user_id"],
                "chat_id": b.get("chat_id", b["user_id"]),
                "name": b["name"],
                "cmd": b["cmd"],
                "dir": b["dir"],
                "log_path": b["log_path"],
                "env_vars": b.get("env_vars", {}),
                "started_at": b.get("started_at", time.time()),
                "restart_count": b.get("restart_count", 0),
                "manually_stopped": b.get("manually_stopped", False)
            }
        atomic_json_save(ACTIVE_BOTS_FILE, serializable)

def load_json_dict(filepath: str) -> dict:
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as e:
            logger.error(f"Error loading {filepath}: {e}")
    return {}

def save_pending_deployments() -> None:
    with state_lock:
        atomic_json_save(PENDING_DEPS_FILE, pending_deployments)

def save_staged_uploads() -> None:
    with state_lock:
        atomic_json_save(STAGED_UPLOADS_FILE, staged_uploads)

allowed_users = load_users()
bot_config = load_config()
pending_deployments = load_json_dict(PENDING_DEPS_FILE)
staged_uploads = load_json_dict(STAGED_UPLOADS_FILE)

# ------------------------------------------------------------------------------
# 4. ROLE, QUOTA & ENVIRONMENT VARIABLE HELPERS
# ------------------------------------------------------------------------------

def get_payout_channel() -> int:
    return int(bot_config.get("payout_channel", PAYOUT_CHANNEL_ID))

def get_all_admins() -> set:
    admins = set(int(x) for x in bot_config.get("admin_ids", []))
    admins.update(ENV_ADMIN_IDS)
    admins.add(OWNER_ID)
    return admins

def is_owner(user_id: int) -> bool:
    return user_id == OWNER_ID

def is_admin(user_id: int) -> bool:
    return user_id == OWNER_ID or user_id in get_all_admins()

def get_user_bot_limit(user_id: int) -> int:
    if is_owner(user_id):
        return MAX_TOTAL_BOTS
    if is_admin(user_id):
        return MAX_BOTS_PER_ADMIN
    return MAX_BOTS_PER_USER

def get_user_active_bot_count(user_id: int) -> int:
    with state_lock:
        return sum(1 for b in active_bots.values() if b["user_id"] == user_id)

def get_total_active_bot_count() -> int:
    with state_lock:
        return len(active_bots)

def can_user_deploy_more(user_id: int) -> tuple[bool, str]:
    total = get_total_active_bot_count()
    if total >= MAX_TOTAL_BOTS:
        return False, f"Server global capacity reached ({total}/{MAX_TOTAL_BOTS} bots)."
    user_count = get_user_active_bot_count(user_id)
    user_limit = get_user_bot_limit(user_id)
    if user_count >= user_limit:
        role_label = "Owner" if is_owner(user_id) else ("Admin" if is_admin(user_id) else "User")
        return False, f"{role_label} bot limit reached ({user_count}/{user_limit} bots). Stop an existing bot first."
    return True, "OK"

def is_allowed_user(user_id: int) -> bool:
    if is_admin(user_id):
        return True
    uid_str = str(user_id)
    if uid_str not in allowed_users:
        return False
    expiry = allowed_users[uid_str]
    if expiry is None:
        return True
    return time.time() < float(expiry)

def get_user_expiry_text(user_id: int) -> str:
    if is_owner(user_id):
        return f"Unlimited (Owner • Limit: {MAX_TOTAL_BOTS} bots)"
    if is_admin(user_id):
        return f"Unlimited (Admin • Limit: {MAX_BOTS_PER_ADMIN} bots)"
    uid_str = str(user_id)
    if uid_str not in allowed_users:
        return "Not Authorized"
    expiry = allowed_users[uid_str]
    if expiry is None:
        return f"Lifetime (Limit: {MAX_BOTS_PER_USER} bots)"
    rem = float(expiry) - time.time()
    if rem <= 0:
        return "Expired"
    days = int(rem // 86400)
    hours = int((rem % 86400) // 3600)
    mins = int((rem % 3600) // 60)
    dt_str = datetime.fromtimestamp(float(expiry)).strftime("%Y-%m-%d %H:%M")
    return f"{days}d {hours}h {mins}m left (Until {dt_str} • Limit: {MAX_BOTS_PER_USER} bots)"

def write_dotenv_file(work_cwd: str, env_vars: dict) -> None:
    """Writes user-defined variables into `.env` inside the bot's working directory."""
    if not env_vars or not os.path.isdir(work_cwd):
        return
    env_file = os.path.join(work_cwd, ".env")
    existing = {}
    if os.path.exists(env_file):
        try:
            with open(env_file, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        existing[k.strip()] = v.strip()
        except Exception:
            pass
    existing.update({str(k): str(v) for k, v in env_vars.items()})
    try:
        with open(env_file, "w", encoding="utf-8") as f:
            for k, v in existing.items():
                f.write(f"{k}={v}\n")
    except Exception as e:
        logger.warning(f"Could not write .env in {work_cwd}: {e}")

def mask_secret(val: str) -> str:
    s = str(val)
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}...{s[-4:]}"

def parse_env_pairs(raw_text: str) -> dict:
    """Parses one or multiple KEY=VALUE or KEY : VALUE lines cleanly into a dict."""
    parsed = {}
    if not raw_text:
        return parsed
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if "=" in line:
            k, v = line.split("=", 1)
            k = re.sub(r"[^A-Za-z0-9_]", "_", k.strip()).strip("_")
            v = v.strip()
            if len(v) >= 2 and ((v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'"))):
                v = v[1:-1]
            if k:
                parsed[k] = v
    return parsed

# ------------------------------------------------------------------------------
# 5. DEPLOYMENT BUG-DETECTION & AUTO-FIX AGENTS (RAILWAY-STYLE ENGINE)
# ------------------------------------------------------------------------------

IMPORT_TO_PIP_MAP = {
    "telebot": "pyTelegramBotAPI",
    "aiogram": "aiogram",
    "telegram": "python-telegram-bot",
    "pyrogram": "pyrogram",
    "telethon": "telethon",
    "flask": "Flask",
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "requests": "requests",
    "aiohttp": "aiohttp",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "PIL": "Pillow",
    "cv2": "opencv-python-headless",
    "psutil": "psutil",
    "git": "gitpython",
    "pymongo": "pymongo",
    "motor": "motor",
    "redis": "redis",
    "sqlalchemy": "SQLAlchemy",
    "libsql_client": "libsql-client",
    "yt_dlp": "yt-dlp",
    "openai": "openai",
    "google.generativeai": "google-generativeai",
    "pydantic": "pydantic",
    "colorama": "colorama",
    "schedule": "schedule",
    "apscheduler": "APScheduler"
}

IMPORT_TO_PIP_MAP.update({
    "libsql_experimental": "libsql-experimental",
    "aiohttp_socks": "aiohttp-socks",
    "socks": "PySocks",
    "Crypto": "pycryptodome",
})

STDLIB_MODULES = {
    "os", "sys", "re", "json", "time", "datetime", "math", "random", "logging",
    "threading", "subprocess", "shutil", "zipfile", "tarfile", "ast", "signal",
    "asyncio", "typing", "typing_extensions", "pathlib", "collections", "itertools",
    "functools", "urllib", "http", "socket", "ssl", "hashlib", "hmac", "base64",
    "uuid", "sqlite3", "csv", "io", "copy", "traceback", "inspect", "importlib",
    "tempfile", "glob", "platform", "getpass", "string", "textwrap", "enum",
    "__future__", "argparse", "concurrent", "contextvars", "struct", "warnings",
    "dataclasses", "abc", "queue", "pickle", "tarfile", "gzip", "zlib", "shlex",
    "ipaddress", "decimal", "fractions", "statistics", "pprint", "unittest"
}

PLACEHOLDER_TOKEN_PATTERNS = [
    r'["\']YOUR_BOT_TOKEN["\']',
    r'["\']BOT_TOKEN_HERE["\']',
    r'["\']ENTER_BOT_TOKEN["\']',
    r'["\']PUT_YOUR_TOKEN_HERE["\']',
    r'["\']123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11["\']',
    r'["\']TOKEN_HERE["\']',
]

def run_preflight_agent(work_cwd: str, env_vars: dict) -> dict:
    """
    Scans extracted project directory for:
      1. Python syntax errors
      2. Missing third-party packages not in requirements.txt
      3. Hardcoded placeholder bot tokens or missing required env vars (`os.getenv("BOT_TOKEN")`)
      4. Missing entry script
    Returns report dict with `issues`, `auto_fixed`, and `missing_var` (if user input is required).
    """
    report = {
        "issues": [],
        "auto_fixed": [],
        "missing_var": None,
        "syntax_errors": [],
        "detected_env_keys": set()
    }

    py_files = []
    for root, dirs, files in os.walk(work_cwd):
        for fn in files:
            if fn.endswith(".py"):
                py_files.append(os.path.join(root, fn))

    detected_imports = set()
    needs_bot_token = False

    for pf in py_files:
        rel_pf = os.path.relpath(pf, work_cwd)
        try:
            with open(pf, "r", encoding="utf-8", errors="replace") as f:
                src = f.read()
        except Exception:
            continue

        # 1. AST Syntax Check & Import Discovery
        try:
            tree = ast.parse(src, filename=rel_pf)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top_pkg = alias.name.split(".")[0]
                        detected_imports.add(top_pkg)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top_pkg = node.module.split(".")[0]
                    detected_imports.add(top_pkg)
        except SyntaxError as se:
            report["syntax_errors"].append(f"{rel_pf} (line {se.lineno}): {se.msg}")
            report["issues"].append(f"SyntaxError in `{rel_pf}` line {se.lineno}: {se.msg}")

        # 2. Detect os.getenv / os.environ usage
        for m in re.finditer(r'os\.(?:getenv|environ\.get)\(\s*["\']([A-Z0-9_]+)["\']\s*\)', src):
            key = m.group(1)
            report["detected_env_keys"].add(key)
            if key in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN", "API_TOKEN"):
                needs_bot_token = True

        for m in re.finditer(r'os\.environ\[\s*["\']([A-Z0-9_]+)["\']\s*\]', src):
            key = m.group(1)
            report["detected_env_keys"].add(key)
            if key in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN", "API_TOKEN"):
                needs_bot_token = True

        # 3. Check for placeholder token strings in code
        for pat in PLACEHOLDER_TOKEN_PATTERNS:
            if re.search(pat, src, re.IGNORECASE):
                needs_bot_token = True
                if "BOT_TOKEN" not in env_vars:
                    report["issues"].append(f"Placeholder token found in `{rel_pf}`.")

    # 4. Auto-generate / patch requirements.txt for missing third-party libraries
    req_path = os.path.join(work_cwd, "requirements.txt")
    existing_reqs = set()
    if os.path.exists(req_path):
        try:
            with open(req_path, "r", encoding="utf-8", errors="replace") as rf:
                for line in rf:
                    pkg = re.split(r'[<>=!~]', line.strip())[0].strip().lower()
                    if pkg:
                        existing_reqs.add(pkg)
        except Exception:
            pass

    missing_pips = []
    local_module_names = {os.path.splitext(os.path.basename(p))[0] for p in py_files}
    for imp in sorted(detected_imports):
        if imp in STDLIB_MODULES or imp in local_module_names:
            continue
        pip_name = IMPORT_TO_PIP_MAP.get(imp, imp)
        if pip_name.lower() not in existing_reqs and imp.lower() not in existing_reqs:
            missing_pips.append(pip_name)

    if missing_pips:
        try:
            with open(req_path, "a", encoding="utf-8") as rf:
                rf.write("\n" + "\n".join(missing_pips) + "\n")
            report["auto_fixed"].append(f"Auto-added missing dependencies to requirements.txt: `{', '.join(missing_pips)}`")
        except Exception as e:
            logger.warning(f"Failed updating requirements.txt: {e}")

    # 5. Check if BOT_TOKEN (or required env var) is missing when code expects it
    token_keys = ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN", "API_TOKEN")
    has_any_token = any(k in env_vars and env_vars[k].strip() for k in token_keys)
    if needs_bot_token and not has_any_token:
        # Find exact key name referenced in code
        chosen_key = "BOT_TOKEN"
        for k in token_keys:
            if k in report["detected_env_keys"]:
                chosen_key = k
                break
        report["missing_var"] = chosen_key
        report["issues"].append(f"Missing required variable `{chosen_key}` (Telegram Bot Token).")

    return report

def patch_placeholder_tokens_in_code(work_cwd: str, token_value: str) -> int:
    """Replaces placeholder token strings or empty token assignments in .py files with os.getenv('BOT_TOKEN')."""
    patched_files = 0
    for root, dirs, files in os.walk(work_cwd):
        for fn in files:
            if not fn.endswith(".py"):
                continue
            fpath = os.path.join(root, fn)
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    src = f.read()
                new_src = src
                for pat in PLACEHOLDER_TOKEN_PATTERNS:
                    new_src = re.sub(pat, f'"{token_value}"', new_src, flags=re.IGNORECASE)
                # Also patch empty BOT_TOKEN = "" or TOKEN = ""
                new_src = re.sub(
                    r'^(\s*(?:BOT_TOKEN|TELEGRAM_BOT_TOKEN|API_TOKEN|TOKEN)\s*=\s*)["\']\s*["\']',
                    rf'"{token_value}"',
                    new_src,
                    flags=re.MULTILINE
                )
                if new_src != src:
                    with open(fpath, "w", encoding="utf-8") as f:
                        f.write(new_src)
                    patched_files += 1
            except Exception:
                pass
    return patched_files

def diagnose_runtime_crash(log_text: str) -> dict:
    """
    Analyzes crash traceback from `bot_output.log` and returns structured diagnosis:
      - `type`: 'missing_token' | 'invalid_token' | 'missing_env' | 'missing_module' | 'syntax_error' | 'unknown'
      - `key`: variable or module name
      - `message`: human-readable diagnosis
    """
    if not log_text:
        return {"type": "unknown", "key": None, "message": "Process exited with no output."}

    # 1. Invalid Telegram Bot Token (401 Unauthorized / Token is invalid / ValidationError)
    if re.search(r'(?:401|Unauthorized|Token is invalid|TokenValidationError|A request to the Telegram API was unsuccessful.*401)', log_text, re.IGNORECASE):
        return {
            "type": "invalid_token",
            "key": "BOT_TOKEN",
            "message": "Telegram rejected the Bot Token (`401 Unauthorized` / Invalid Token)."
        }

    # 2. Missing KeyError on env var (e.g., KeyError: 'BOT_TOKEN')
    m_key = re.search(r"KeyError:\s*['\"]([A-Z0-9_]+)['\"]", log_text)
    if m_key:
        env_key = m_key.group(1)
        return {
            "type": "missing_env",
            "key": env_key,
            "message": f"Missing required environment variable `{env_key}`."
        }

    # 3. Missing BOT_TOKEN custom error message
    if re.search(r'(?:BOT_TOKEN.*missing|missing.*BOT_TOKEN|BOT_TOKEN.*None|NoneType.*split.*:)', log_text, re.IGNORECASE):
        return {
            "type": "missing_token",
            "key": "BOT_TOKEN",
            "message": "Missing `BOT_TOKEN` environment variable."
        }

    # 4. Missing Python module (ModuleNotFoundError: No module named 'xyz')
    m_mod = re.search(r"ModuleNotFoundError:\s*No module named\s*['\"]([^'\"]+)['\"]", log_text)
    if m_mod:
        mod_name = m_mod.group(1).split(".")[0]
        pip_pkg = IMPORT_TO_PIP_MAP.get(mod_name, mod_name)
        return {
            "type": "missing_module",
            "key": pip_pkg,
            "message": f"Missing Python dependency `{pip_pkg}` (`{mod_name}`)."
        }

    # 5. SyntaxError / IndentationError
    m_syn = re.search(r"(SyntaxError|IndentationError):\s*(.+)", log_text)
    if m_syn:
        return {
            "type": "syntax_error",
            "key": None,
            "message": f"{m_syn.group(1)}: {m_syn.group(2)}"
        }

    return {"type": "unknown", "key": None, "message": "Runtime exception detected in logs."}

# ------------------------------------------------------------------------------
# 6. PROCESS EXECUTION & ENTERPRISE LOG SYSTEM
# ------------------------------------------------------------------------------

def append_system_log(log_path: str, msg: str) -> None:
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a+", encoding="utf-8", errors="replace") as f:
            f.write(f"[{ts}] [RADUALPH-AGENT] {msg}\n")
    except Exception:
        pass

def terminate_bot_process(bot_entry: dict) -> None:
    proc = bot_entry.get("process")
    log_fh = bot_entry.get("log_fh")
    if proc is not None:
        try:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        proc.kill()
        except Exception as e:
            logger.debug(f"Process termination notice for {bot_entry.get('id')}: {e}")
    if log_fh is not None:
        try:
            log_fh.close()
        except Exception:
            pass

def spawn_bot_process(cmd: list, cwd: str, log_path: str, env_vars: dict = None):
    if os.path.exists(log_path) and os.path.getsize(log_path) > MAX_LOG_BYTES:
        try:
            with open(log_path, "rb") as rf:
                rf.seek(-MAX_LOG_BYTES // 2, os.SEEK_END)
                tail_bytes = rf.read()
            with open(log_path, "wb") as wf:
                wf.write(b"--- [AUTO LOG ROTATED] ---\n" + tail_bytes)
        except Exception:
            pass

    if env_vars:
        write_dotenv_file(cwd, env_vars)

    # Guard against a hosted child bot stealing or colliding with the hoster's own BOT_TOKEN
    host_token_val = (BOT_TOKEN or "").strip()
    safe_env_vars = dict(env_vars or {})
    for tk in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN", "API_TOKEN"):
        if tk in safe_env_vars and host_token_val and safe_env_vars[tk].strip() == host_token_val:
            logger.warning(f"Blocked child bot from using hoster {tk} in {cwd}")
            safe_env_vars.pop(tk, None)

    log_fh = open(log_path, "a+", encoding="utf-8", errors="replace")
    # Build an isolated environment for child bots so they don't inherit hoster BOT_TOKEN
    env = {}
    for base_k in ("PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "VIRTUAL_ENV"):
        if base_k in os.environ:
            env[base_k] = os.environ[base_k]
    target_py = _target_python_for_dir(cwd)
    venv_bin = os.path.dirname(target_py) if target_py else ""
    if venv_bin and os.path.isdir(venv_bin):
        env["PATH"] = f"{venv_bin}:{env.get('PATH', '')}"
        env["VIRTUAL_ENV"] = os.path.dirname(venv_bin)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for k, v in safe_env_vars.items():
        env[str(k)] = str(v)

    run_cmd = list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)]
    if run_cmd and run_cmd[0] in ("python", "python3", sys.executable):
        run_cmd[0] = _target_python_for_dir(cwd)
    proc = subprocess.Popen(
        run_cmd,
        cwd=cwd,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=env
    )
    return proc, log_fh

def stop_and_cleanup_user_bots(target_user_id: int) -> int:
    with state_lock:
        to_remove = [bid for bid, b in active_bots.items() if b["user_id"] == target_user_id]
        for bid in to_remove:
            b = active_bots.pop(bid)
            terminate_bot_process(b)
            shutil.rmtree(b["dir"], ignore_errors=True)
    if to_remove:
        save_active_bots_state()
    return len(to_remove)

def get_user_workspace(user_id: int) -> str:
    ud = os.path.join(BASE_WORK_DIR, str(user_id))
    os.makedirs(ud, exist_ok=True)
    return ud

def check_channel_subscriptions(user_id: int) -> tuple[bool, list]:
    if is_admin(user_id):
        return True, []
    channels = bot_config.get("required_channels", [])
    if not channels:
        return True, []

    missing = []
    for ch in channels:
        ch_id = ch.get("id")
        try:
            member = bot.get_chat_member(ch_id, user_id)
            if member.status not in ["member", "administrator", "creator"]:
                missing.append(ch)
        except Exception as e:
            logger.warning(f"Subscription check error for {user_id} on {ch_id}: {e}")
            missing.append(ch)
    return (len(missing) == 0), missing

def get_join_channels_keyboard(missing_channels: list) -> types.InlineKeyboardMarkup:
    markup = types.InlineKeyboardMarkup(row_width=1)
    for i, ch in enumerate(missing_channels, 1):
        link = ch.get("invite_link")
        title = ch.get("title", f"Channel {i}")
        if link:
            markup.add(types.InlineKeyboardButton(f"📢 Join {title}", url=link))
    markup.add(types.InlineKeyboardButton("🔄 Verify Membership", callback_data="verify_membership"))
    return markup

def get_uptime() -> str:
    s = int(time.time() - START_TIME)
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, sec = divmod(rem, 60)
    return f"{d}d {h}h {m}m {sec}s"

# ------------------------------------------------------------------------------
# 7. STARTUP AUTO-RECOVERY & BACKGROUND AI SUPERVISOR AGENT
# ------------------------------------------------------------------------------

def recover_persisted_bots():
    if not os.path.exists(ACTIVE_BOTS_FILE):
        return
    try:
        with open(ACTIVE_BOTS_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
    except Exception as e:
        logger.error(f"Failed to read {ACTIVE_BOTS_FILE}: {e}")
        return

    if not isinstance(saved, dict) or not saved:
        return

    recovered = 0
    for bid, meta in list(saved.items()):
        proj_dir = meta.get("dir")
        cmd = meta.get("cmd")
        uid = int(meta.get("user_id", 0))
        env_vars = meta.get("env_vars", {})
        if not proj_dir or not os.path.isdir(proj_dir) or not cmd:
            logger.warning(f"Skipping recovery for {bid}: directory missing ({proj_dir}).")
            continue
        if not is_allowed_user(uid):
            logger.info(f"Skipping recovery for {bid}: user {uid} expired.")
            shutil.rmtree(proj_dir, ignore_errors=True)
            continue

        cmd_list = cmd if isinstance(cmd, list) else cmd.split()
        log_path = meta.get("log_path") or os.path.join(proj_dir, "bot_output.log")
        try:
            append_system_log(log_path, "Server booted — Auto-Recovery Agent starting bot...")
            proc, log_fh = spawn_bot_process(cmd_list, proj_dir, log_path, env_vars)
            with state_lock:
                active_bots[bid] = {
                    "id": bid,
                    "user_id": uid,
                    "chat_id": int(meta.get("chat_id", uid)),
                    "name": meta.get("name", bid),
                    "cmd": cmd_list,
                    "process": proc,
                    "log_fh": log_fh,
                    "dir": proj_dir,
                    "log_path": log_path,
                    "env_vars": env_vars,
                    "started_at": time.time(),
                    "restart_count": int(meta.get("restart_count", 0)),
                    "manually_stopped": False,
                    "crash_notified": False
                }
            recovered += 1
            logger.info(f"♻️ Recovered & restarted bot {bid} ({meta.get('name')})")
        except Exception as e:
            logger.error(f"Failed to recover bot {bid}: {e}")

    save_active_bots_state()
    if recovered:
        try:
            bot.send_message(
                OWNER_ID,
                f"♻️ *[AUTO-RECOVERY AGENT]*\nRestored `{recovered}` hosted bot(s) automatically.",
                parse_mode="Markdown"
            )
        except Exception:
            pass

def background_supervisor_loop():
    """Monitors expirations, rotates logs, and invokes Runtime Crash Recovery Agent."""
    while True:
        try:
            now = time.time()
            # 1. Check expired users (never expire Owner or Admins)
            expired_uids = []
            with state_lock:
                for uid_str, expiry in list(allowed_users.items()):
                    uid_int = int(uid_str)
                    if is_admin(uid_int):
                        continue
                    if expiry is not None and now >= float(expiry):
                        expired_uids.append(uid_int)

            for uid in expired_uids:
                with state_lock:
                    allowed_users.pop(str(uid), None)
                save_users(allowed_users)
                removed_count = stop_and_cleanup_user_bots(uid)
                try:
                    bot.send_message(
                        uid,
                        f"⏳ *[SUBSCRIPTION EXPIRED]*\n\nYour hosting plan has ended (`{removed_count}` bot(s) stopped). Type /start to renew.",
                        parse_mode="Markdown"
                    )
                except Exception:
                    pass

            # 2. Runtime Health & Crash Diagnosis Agent
            state_dirty = False
            with state_lock:
                bot_items = list(active_bots.items())

            for bid, b in bot_items:
                log_path = b.get("log_path")
                if log_path and os.path.exists(log_path):
                    try:
                        if os.path.getsize(log_path) > MAX_LOG_BYTES:
                            with open(log_path, "rb") as rf:
                                rf.seek(-MAX_LOG_BYTES // 2, os.SEEK_END)
                                tail_bytes = rf.read()
                            with open(log_path, "wb") as wf:
                                wf.write(b"--- [AUTO LOG ROTATED] ---\n" + tail_bytes)
                    except Exception:
                        pass

                proc = b.get("process")
                if proc is not None and proc.poll() is not None and not b.get("manually_stopped", False):
                    # Read tail of log to diagnose why it stopped
                    tail_log = ""
                    if log_path and os.path.exists(log_path):
                        try:
                            with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
                                tail_log = lf.read()[-2500:]
                        except Exception:
                            pass

                    diag = diagnose_runtime_crash(tail_log)

                    # Agent Fix 1: Missing Python module -> Auto-install & restart!
                    if diag["type"] == "missing_module" and diag["key"]:
                        pkg = diag["key"]
                        append_system_log(log_path, f"Auto-Fix Agent detected missing package '{pkg}'. Installing...")
                        try:
                            subprocess.run([_target_python_for_dir(b["dir"]), "-m", "pip", "install", "--no-cache-dir", pkg], cwd=b["dir"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
                            terminate_bot_process(b)
                            new_proc, new_fh = spawn_bot_process(b["cmd"], b["dir"], log_path, b.get("env_vars"))
                            with state_lock:
                                if bid in active_bots:
                                    active_bots[bid]["process"] = new_proc
                                    active_bots[bid]["log_fh"] = new_fh
                                    active_bots[bid]["restart_count"] = b.get("restart_count", 0) + 1
                                    state_dirty = True
                            bot.send_message(
                                b["chat_id"],
                                f"🛠 *[AUTO-FIX AGENT REPAIRED BOT]*\n\n"
                                f"🤖 *Bot:* `{escape_markdown(b['name'])}`\n"
                                f"🔧 *Fix Applied:* Installed missing dependency `{escape_markdown(pkg)}` and restarted your bot!",
                                parse_mode="Markdown"
                            )
                            continue
                        except Exception as e:
                            logger.error(f"Auto-install failed for {pkg}: {e}")

                    # Agent Fix 2: Invalid / Missing Token or Env Var -> Ask user directly!
                    if diag["type"] in ("invalid_token", "missing_token", "missing_env") and not b.get("crash_notified", False):
                        with state_lock:
                            if bid in active_bots:
                                active_bots[bid]["crash_notified"] = True
                                active_bots[bid]["manually_stopped"] = True
                                state_dirty = True
                        missing_key = diag["key"] or "BOT_TOKEN"
                        markup = types.InlineKeyboardMarkup(row_width=1)
                        markup.add(
                            types.InlineKeyboardButton(f"🔑 Send New {missing_key} & Redeploy", callback_data=f"fix_env_bot_{bid}_{missing_key}"),
                            types.InlineKeyboardButton("📜 View Full Error Logs", callback_data=f"logs_bot_{bid}")
                        )
                        try:
                            bot.send_message(
                                b["chat_id"],
                                f"🚨 *[DEPLOY AGENT ALERT: ACTION REQUIRED]*\n\n"
                                f"🤖 *Bot:* `{escape_markdown(b['name'])}`\n"
                                f"❌ *Issue Detected:* {escape_markdown(diag['message'])}\n\n"
                                f"Click below to send the new `{escape_markdown(missing_key)}` value and auto-redeploy!",
                                parse_mode="Markdown",
                                reply_markup=markup
                            )
                        except Exception:
                            pass
                        continue

                    # Standard Auto-Restart for transient crashes
                    if AUTO_RESTART_CRASHED and os.path.isdir(b["dir"]):
                        restarts = b.get("restart_count", 0)
                        if restarts < 10:
                            append_system_log(log_path, f"Process exited (code {proc.returncode}). Auto-restarting attempt {restarts + 1}/10...")
                            terminate_bot_process(b)
                            try:
                                new_proc, new_fh = spawn_bot_process(b["cmd"], b["dir"], log_path, b.get("env_vars"))
                                with state_lock:
                                    if bid in active_bots:
                                        active_bots[bid]["process"] = new_proc
                                        active_bots[bid]["log_fh"] = new_fh
                                        active_bots[bid]["restart_count"] = restarts + 1
                                        active_bots[bid]["started_at"] = time.time()
                                        state_dirty = True
                            except Exception as re_err:
                                logger.error(f"Auto-restart failed for {bid}: {re_err}")

            if state_dirty:
                save_active_bots_state()

        except Exception as e:
            logger.error(f"Supervisor loop error: {e}")

        time.sleep(15)

# ------------------------------------------------------------------------------
# 8. UI MENUS
# ------------------------------------------------------------------------------

def get_main_menu_keyboard(user_id: int) -> types.InlineKeyboardMarkup:
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("🤖 My Deployed Bots", callback_data="view_my_bots_list"),
        types.InlineKeyboardButton("📤 Deploy New Project", callback_data="btn_deploy_wizard")
    )
    markup.add(
        types.InlineKeyboardButton("⏳ Server & Plan Status", callback_data="btn_status"),
        types.InlineKeyboardButton("🪪 My User ID", callback_data="btn_myid")
    )
    if is_admin(user_id):
        markup.add(
            types.InlineKeyboardButton("👑 Admin Control Panel", callback_data="btn_admin_panel"),
            types.InlineKeyboardButton("📢 Channel Manager", callback_data="btn_channel_info")
        )
    markup.add(types.InlineKeyboardButton("📖 Help & Guide", callback_data="btn_help"))
    return markup

def get_back_keyboard() -> types.InlineKeyboardMarkup:
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu"))
    return markup

def get_help_text(user_id: int) -> str:
    count = len(bot_config.get("required_channels", []))
    plan_status = get_user_expiry_text(user_id)
    user_bots = get_user_active_bot_count(user_id)
    user_limit = get_user_bot_limit(user_id)
    total_bots = get_total_active_bot_count()
    return (
        "👑 *RADUALPH HOST & CLOUD TERMINAL v22* 👑\n"
        "═════════════════════════════════════════\n"
        "AI-Powered Bot Hosting with Auto-Fix & Variables! 🚀\n\n"
        f"🎟 *Your Plan:* `{plan_status}`\n"
        f"🤖 *Your Quota:* `{user_bots} / {user_limit}` bots\n"
        f"🌐 *Server Load:* `{total_bots} / {MAX_TOTAL_BOTS}` total bots\n"
        f"📢 *Official Channel:* `{escape_markdown(MAIN_CHANNEL_USERNAME)}`\n\n"
        "🧠 *SMART DEPLOY & BUG-FIX AGENTS:*\n"
        "▪️ Upload `.zip`, `.tar`, `.py`, `.js`, or GitHub link.\n"
        "▪️ Choose **🚀 Deploy Now** or **⚙️ Add Variables & Deploy**.\n"
        "▪️ Pre-Flight & Crash Agents auto-detect missing packages, syntax bugs, or missing `BOT_TOKEN` and help fix them automatically!\n\n"
        "⚙️ *COMMANDS:*\n"
        "▪️ `/deploy` - Upload & deploy project 🚀\n"
        "▪️ `/bots` - Manage bots, variables & logs 🤖\n"
        "▪️ `/status` - Server vitals & plan expiry ⏳\n"
        "▪️ `/menu` - Main dashboard 🎛\n\n"
        f"🔒 *Required Channels:* `{count} / {MAX_CHANNELS}`\n"
        "═════════════════════════════════════════\n"
        "*SYSTEM READY >_* Choose an option below:"
    )

# ------------------------------------------------------------------------------
# 9. START & AUTH HANDLERS
# ------------------------------------------------------------------------------

@bot.message_handler(commands=['start', 'help', 'menu'])
def send_menu(message):
    user_id = message.from_user.id
    user_input_states.pop(user_id, None)
    if is_admin(user_id):
        bot.reply_to(message, get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
        return

    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(
            message,
            f"⚠️ *[MEMBERSHIP REQUIRED]*\n\n"
            f"You must join our main channel ({escape_markdown(MAIN_CHANNEL_USERNAME)}) and all required channels below to use this bot:",
            parse_mode="Markdown",
            reply_markup=get_join_channels_keyboard(missing)
        )
        return

    if not is_allowed_user(user_id):
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("📩 Request Admin Approval", callback_data="send_auth_request"))
        bot.reply_to(
            message,
            "✅ *[CHANNELS VERIFIED]*\nYou are subscribed to all required channels.\n\n"
            "🔒 *[AUTHORIZATION REQUIRED]*\nYour account is not active or your plan has expired.\n"
            "Click below to request timed access (1 Day / 7 Days / 20 Days) from the Admin:",
            parse_mode="Markdown",
            reply_markup=markup
        )
        return

    bot.reply_to(message, get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))

@bot.message_handler(commands=['cancel'])
def cancel_input_cmd(message):
    user_input_states.pop(message.from_user.id, None)
    waiting_for_channel_forward.discard(message.from_user.id)
    bot.reply_to(message, "✅ Current input action cancelled.", reply_markup=get_main_menu_keyboard(message.from_user.id))

@bot.message_handler(commands=['myid'])
def my_id_cmd(message):
    bot.reply_to(message, f"🪪 *YOUR TELEGRAM USER ID:* `{message.from_user.id}` ⚡️", parse_mode="Markdown")

# ------------------------------------------------------------------------------
# 10. OWNER & ADMIN MANAGEMENT COMMANDS
# ------------------------------------------------------------------------------

@bot.message_handler(commands=['addadmin'])
def add_admin_cmd(message):
    if not is_owner(message.from_user.id):
        bot.reply_to(message, "⛔️ Only the Owner can add Admins.")
        return
    try:
        uid = int(message.text.split()[1])
        admins = set(bot_config.get("admin_ids", []))
        admins.add(uid)
        bot_config["admin_ids"] = sorted(list(admins))
        save_config(bot_config)
        allowed_users[str(uid)] = None
        save_users(allowed_users)
        bot.reply_to(
            message,
            f"👑 User `{uid}` promoted to **Admin**!\n"
            f"▪️ Bot Hosting Limit: `{MAX_BOTS_PER_ADMIN}` bots\n"
            f"▪️ Permissions: Approve/Reject users & deployments, manage bots.",
            parse_mode="Markdown"
        )
        try:
            bot.send_message(uid, f"👑 *[PROMOTED TO ADMIN]*\nYou are now an Admin with a `{MAX_BOTS_PER_ADMIN}`-bot hosting quota! Type /start", parse_mode="Markdown")
        except Exception:
            pass
    except Exception:
        bot.reply_to(message, "⚠️ Usage: `/addadmin <userid>`", parse_mode="Markdown")

@bot.message_handler(commands=['removeadmin'])
def remove_admin_cmd(message):
    if not is_owner(message.from_user.id):
        bot.reply_to(message, "⛔️ Only the Owner can remove Admins.")
        return
    try:
        uid = int(message.text.split()[1])
        if uid == OWNER_ID:
            bot.reply_to(message, "⛔️ Cannot remove the Owner.")
            return
        admins = set(bot_config.get("admin_ids", []))
        admins.discard(uid)
        bot_config["admin_ids"] = sorted(list(admins))
        save_config(bot_config)
        bot.reply_to(message, f"✅ User `{uid}` removed from Admins (reverted to {MAX_BOTS_PER_USER}-bot user quota).", parse_mode="Markdown")
    except Exception:
        bot.reply_to(message, "⚠️ Usage: `/removeadmin <userid>`", parse_mode="Markdown")

@bot.message_handler(commands=['setpayout'])
def set_payout_cmd(message):
    if not is_owner(message.from_user.id):
        return
    try:
        cid = int(message.text.split()[1])
        bot_config["payout_channel"] = cid
        save_config(bot_config)
        bot.reply_to(message, f"✅ Payout/Review channel updated to `{cid}`!", parse_mode="Markdown")
    except Exception:
        bot.reply_to(message, f"⚠️ Current Payout Channel: `{get_payout_channel()}`\nUsage: `/setpayout -100xxxxxxxxxx`", parse_mode="Markdown")

@bot.message_handler(commands=['channel'])
def set_channel_prompt(message):
    if not is_admin(message.from_user.id):
        bot.reply_to(message, "⛔️ Admin only.")
        return
    current_count = len(bot_config.get("required_channels", []))
    if current_count >= MAX_CHANNELS:
        bot.reply_to(message, f"⚠️ Limit of {MAX_CHANNELS} channels reached.")
        return
    waiting_for_channel_forward.add(message.from_user.id)
    bot.reply_to(message, "📢 *[CHANNEL SETUP]*\nForward any post/message from your channel here now.", parse_mode="Markdown")

@bot.message_handler(commands=['channels'])
def list_channels_cmd(message):
    if not is_admin(message.from_user.id):
        return
    show_channel_manager(message.chat.id, None)

def show_channel_manager(chat_id, message_id=None):
    channels = bot_config.get("required_channels", [])
    markup = types.InlineKeyboardMarkup(row_width=1)
    if not channels:
        text = f"📢 *[CHANNEL MANAGER]*\nNo force-join channels configured (0/{MAX_CHANNELS}).\n\n💳 *Payout Channel ID:* `{get_payout_channel()}`"
    else:
        text = f"📢 *[CHANNEL MANAGER]* ({len(channels)}/{MAX_CHANNELS} Active)\n💳 *Payout Channel ID:* `{get_payout_channel()}`\n\n"
        for i, ch in enumerate(channels, 1):
            title = escape_markdown(ch.get('title', 'Channel'))
            text += f"{i}. *{title}* (`{escape_markdown(str(ch.get('id')))}`)\n"
            markup.add(types.InlineKeyboardButton(f"🗑 Remove: {ch.get('title', 'Channel')[:20]}", callback_data=f"del_ch_{ch.get('id')}"))
    if len(channels) < MAX_CHANNELS:
        markup.add(types.InlineKeyboardButton("➕ Add Force-Join Channel", callback_data="add_new_channel_btn"))
    markup.add(types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu"))

    if message_id:
        try:
            bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown", reply_markup=markup)
    else:
        bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown", reply_markup=markup)

@bot.message_handler(func=lambda msg: msg.from_user.id in waiting_for_channel_forward and msg.forward_from_chat is not None)
def handle_channel_forward(message):
    user_id = message.from_user.id
    chat = message.forward_from_chat
    waiting_for_channel_forward.discard(user_id)

    if chat.type != 'channel':
        bot.reply_to(message, "❌ Must be a forwarded message from a **Channel**.")
        return

    channels = bot_config.get("required_channels", [])
    if len(channels) >= MAX_CHANNELS:
        bot.reply_to(message, "⚠️ Max channels reached.")
        return

    channel_id = chat.id
    channel_title = chat.title or "Channel"
    channel_username = chat.username
    invite_link = f"https://t.me/{channel_username}" if channel_username else None

    if not invite_link:
        try:
            link_obj = bot.create_chat_invite_link(channel_id)
            invite_link = link_obj.invite_link
        except Exception:
            pass

    channels.append({"id": channel_id, "title": channel_title, "username": channel_username, "invite_link": invite_link})
    bot_config["required_channels"] = channels
    save_config(bot_config)
    bot.reply_to(message, f"✅ Channel *{escape_markdown(channel_title)}* added successfully!", parse_mode="Markdown")

@bot.message_handler(commands=['add'])
def add_user_cmd(message):
    if not is_admin(message.from_user.id):
        return
    try:
        parts = message.text.split()
        uid = int(parts[1])
        days = int(parts[2]) if len(parts) > 2 else 0
        if days > 0:
            expiry = time.time() + (days * 86400)
            allowed_users[str(uid)] = expiry
            dur_text = f"{days} Day(s)"
        else:
            allowed_users[str(uid)] = None
            dur_text = "Unlimited"
        save_users(allowed_users)
        bot.reply_to(message, f"✅ User `{uid}` authorized for *{dur_text}* (Limit: {get_user_bot_limit(uid)} bots)!", parse_mode="Markdown")
        try:
            bot.send_message(uid, f"🎉 *[ACCESS APPROVED]*\nYour hosting access has been approved for *{dur_text}*! Type /start", parse_mode="Markdown")
        except Exception:
            pass
    except Exception:
        bot.reply_to(message, "⚠️ Usage: `/add <userid> [days]` (e.g., `/add 123456 7` or `/add 123456` for unlimited)", parse_mode="Markdown")

@bot.message_handler(commands=['remove'])
def remove_user_cmd(message):
    if not is_admin(message.from_user.id):
        return
    try:
        uid = int(message.text.split()[1])
        if uid == OWNER_ID or (is_admin(uid) and not is_owner(message.from_user.id)):
            bot.reply_to(message, "⛔️ Cannot remove Owner/Admin.")
            return
        if str(uid) in allowed_users:
            allowed_users.pop(str(uid), None)
            save_users(allowed_users)
            count = stop_and_cleanup_user_bots(uid)
            bot.reply_to(message, f"🗑 User `{uid}` removed & `{count}` bot(s) unhosted.", parse_mode="Markdown")
    except Exception:
        bot.reply_to(message, "⚠️ Usage: `/remove <userid>`", parse_mode="Markdown")

# ------------------------------------------------------------------------------
# 11. DEPLOYMENT ENGINE WITH PRE-FLIGHT BUG AGENT & VARIABLES SYSTEM
# ------------------------------------------------------------------------------

@bot.message_handler(commands=['deploy', 'bots'])
def deploy_menu_cmd(message):
    user_id = message.from_user.id
    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(
            message,
            f"⚠️ Join {escape_markdown(MAIN_CHANNEL_USERNAME)} and all required channels first.",
            parse_mode="Markdown",
            reply_markup=get_join_channels_keyboard(missing)
        )
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ Access restricted or expired. Type /start to request access.")
        return
    show_my_bots(message.chat.id, user_id, None)

def show_my_bots(chat_id, user_id, message_id=None):
    markup = types.InlineKeyboardMarkup(row_width=2)

    with state_lock:
        if is_admin(user_id):
            target_bots = list(active_bots.values())
            title_header = f"👑 *[ADMIN VIEW: ALL HOSTED BOTS ({len(target_bots)}/{MAX_TOTAL_BOTS})]*\n\n"
        else:
            target_bots = [b for b in active_bots.values() if b["user_id"] == user_id]
            title_header = f"🤖 *[YOUR DEPLOYED BOTS ({len(target_bots)}/{get_user_bot_limit(user_id)})]*\n\n"

    text = title_header
    if not target_bots:
        text += "💤 No active bots deployed right now.\nSend any `.zip`, `.py`, `.js`, or GitHub URL to deploy!"
    else:
        for b in target_bots[:20]:
            proc = b.get("process")
            status_emoji = "🟢 RUNNING" if (proc and proc.poll() is None) else "🔴 STOPPED"
            owner_tag = f" (Owner: `{b['user_id']}`)" if is_admin(user_id) else ""
            env_count = len(b.get("env_vars", {}))
            safe_name = escape_markdown(b["name"])
            cmd_str = " ".join(b["cmd"]) if isinstance(b["cmd"], list) else str(b["cmd"])
            safe_cmd = escape_markdown(cmd_str)
            text += (
                f"▪️ *{safe_name}*{owner_tag}\n"
                f"   ID: `{b['id']}` | `{status_emoji}` | Vars: `{env_count}`\n"
                f"   Cmd: `{safe_cmd}`\n\n"
            )
            markup.add(
                types.InlineKeyboardButton(f"⚙️ Vars: {b['name'][:14]}", callback_data=f"vars_bot_{b['id']}"),
                types.InlineKeyboardButton(f"📜 Logs: {b['name'][:14]}", callback_data=f"logs_bot_{b['id']}")
            )
            markup.add(
                types.InlineKeyboardButton(f"🔄 Restart: {b['name'][:14]}", callback_data=f"restart_bot_{b['id']}"),
                types.InlineKeyboardButton(f"🛑 Delete: {b['name'][:14]}", callback_data=f"stop_bot_{b['id']}")
            )
        if len(target_bots) > 20:
            text += f"_...and {len(target_bots) - 20} more active bot(s)._\n\n"

    markup.add(types.InlineKeyboardButton("📤 Deploy New Project", callback_data="btn_deploy_wizard"))
    markup.add(types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu"))

    if message_id:
        try:
            bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown", reply_markup=markup)
    else:
        bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown", reply_markup=markup)

def _extract_and_prepare_workspace(chat_id, user_id, source_path, project_name, is_git=False, repo_url=None):
    """Extracts archive / clones repo and locates entry script."""
    user_dir = get_user_workspace(user_id)
    proj_dir = os.path.join(user_dir, f"{project_name}_{int(time.time())}")
    os.makedirs(proj_dir, exist_ok=True)

    if is_git and repo_url:
        try:
            res = subprocess.run(["git", "clone", "--depth", "1", repo_url, proj_dir], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
            if res.returncode != 0:
                err_out = escape_markdown(res.stderr.decode(errors="replace")[-500:] if res.stderr else "Git clone failed.")
                bot.send_message(chat_id, f"❌ Git clone error:\n```\n{err_out}\n```", parse_mode="Markdown")
                shutil.rmtree(proj_dir, ignore_errors=True)
                return None, None, None
        except Exception as e:
            bot.send_message(chat_id, f"❌ GitHub deployment error: {escape_markdown(str(e))}")
            shutil.rmtree(proj_dir, ignore_errors=True)
            return None, None, None
    else:
        if source_path.endswith('.zip'):
            try:
                with zipfile.ZipFile(source_path, 'r') as zf:
                    zf.extractall(proj_dir)
            except Exception as e:
                bot.send_message(chat_id, f"❌ Failed to extract ZIP: {escape_markdown(str(e))}")
                shutil.rmtree(proj_dir, ignore_errors=True)
                return None, None, None
        elif source_path.endswith(('.tar', '.tar.gz', '.tgz', '.gz')):
            try:
                with tarfile.open(source_path, 'r:*') as tf:
                    tf.extractall(proj_dir)
            except Exception as e:
                bot.send_message(chat_id, f"❌ Failed to extract tarball: {escape_markdown(str(e))}")
                shutil.rmtree(proj_dir, ignore_errors=True)
                return None, None, None
        elif source_path.endswith(('.py', '.js', '.txt')):
            shutil.copy(source_path, proj_dir)
        else:
            bot.send_message(chat_id, "❌ Unsupported file format.")
            shutil.rmtree(proj_dir, ignore_errors=True)
            return None, None, None

    entry_script = None
    work_cwd = proj_dir
    for root, dirs, filenames in os.walk(proj_dir):
        for f in filenames:
            if f in ['main.py', 'bot.py', 'app.py', 'index.js', 'server.js']:
                work_cwd = root
                entry_script = f
                break
        if entry_script:
            break

    if not entry_script:
        for root, dirs, filenames in os.walk(proj_dir):
            for f in filenames:
                if f.endswith(('.py', '.js')):
                    work_cwd = root
                    entry_script = f
                    break
            if entry_script:
                break

    if not entry_script:
        bot.send_message(chat_id, "❌ No executable script (.py or .js) found in project!")
        shutil.rmtree(proj_dir, ignore_errors=True)
        return None, None, None

    return proj_dir, work_cwd, entry_script

def _deployment_worker(chat_id, user_id, source_path, project_name, is_git=False, repo_url=None, env_vars=None, skip_preflight_prompt=False, existing_work_cwd=None, existing_entry=None):
    """Background deployment worker with Pre-Flight Bug-Detection & Auto-Fix Agents."""
    env_vars = dict(env_vars or {})
    allowed, reason = can_user_deploy_more(user_id)
    if not allowed:
        bot.send_message(chat_id, f"⛔️ *[QUOTA LIMIT REACHED]*\n{escape_markdown(reason)}", parse_mode="Markdown")
        return

    if existing_work_cwd and existing_entry and os.path.isdir(existing_work_cwd):
        proj_dir = existing_work_cwd
        work_cwd = existing_work_cwd
        entry_script = existing_entry
    else:
        proj_dir, work_cwd, entry_script = _extract_and_prepare_workspace(chat_id, user_id, source_path, project_name, is_git, repo_url)
        if not work_cwd:
            return

    # Run Pre-Flight Bug Detection Agent
    report = run_preflight_agent(work_cwd, env_vars)

    if report["auto_fixed"]:
        fixes_txt = "\n".join(f"• {x}" for x in report["auto_fixed"])
        bot.send_message(
            chat_id,
            f"🛠 *[PRE-FLIGHT AGENT AUTO-FIXES APPLIED]*\n{fixes_txt}",
            parse_mode="Markdown"
        )

    # If syntax error found, notify user immediately with exact line details
    if report["syntax_errors"]:
        syn_txt = "\n".join(f"• `{escape_markdown(x)}`" for x in report["syntax_errors"][:5])
        bot.send_message(
            chat_id,
            f"❌ *[PRE-FLIGHT AGENT: SYNTAX ERROR DETECTED]*\n\n"
            f"Your code contains Python syntax errors and cannot start:\n{syn_txt}\n\n"
            f"Fix these lines in your file and re-upload.",
            parse_mode="Markdown"
        )
        shutil.rmtree(proj_dir, ignore_errors=True)
        return

    # If missing BOT_TOKEN or critical env variable detected, ask user interactively!
    if report["missing_var"] and not skip_preflight_prompt:
        missing_key = report["missing_var"]
        resume_id = f"res_{user_id}_{int(time.time() * 1000)}"
        with state_lock:
            staged_uploads[resume_id] = {
                "stage_id": resume_id,
                "user_id": user_id,
                "chat_id": chat_id,
                "proj_name": project_name,
                "work_cwd": work_cwd,
                "entry_script": entry_script,
                "env_vars": env_vars,
                "missing_var": missing_key
            }
        save_staged_uploads()

        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(
            types.InlineKeyboardButton(f"🔑 Provide {missing_key} & Auto-Fix", callback_data=f"agent_provide_var_{resume_id}"),
            types.InlineKeyboardButton("⚡ Ignore & Force Deploy Anyway", callback_data=f"agent_force_deploy_{resume_id}")
        )
        bot.send_message(
            chat_id,
            f"🤖 *[DEPLOY BUG AGENT: MISSING DETAILS DETECTED]*\n\n"
            f"📦 *Project:* `{escape_markdown(project_name)}`\n"
            f"⚠️ *Missing Variable:* `{escape_markdown(missing_key)}`\n\n"
            f"Your code requires `{escape_markdown(missing_key)}` (Telegram Bot Token) or has a placeholder token.\n"
            f"Click **🔑 Provide {escape_markdown(missing_key)} & Auto-Fix** to send it now so I can patch & deploy automatically!",
            parse_mode="Markdown",
            reply_markup=markup
        )
        return

    if entry_script.endswith('.js'):
        run_cmd = ["node", entry_script]
    else:
        run_cmd = [sys.executable, "-u", entry_script]

    # Install Python / Node dependencies
    req_path = os.path.join(work_cwd, "requirements.txt")
    if os.path.exists(req_path):
        try:
            subprocess.run([_target_python_for_dir(work_cwd), "-m", "pip", "install", "--no-cache-dir", "-r", "requirements.txt"], cwd=work_cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        except Exception as e:
            logger.warning(f"pip install warning for {project_name}: {e}")

    pkg_path = os.path.join(work_cwd, "package.json")
    if os.path.exists(pkg_path):
        try:
            subprocess.run(["npm", "install", "--production"], cwd=work_cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        except Exception as e:
            logger.warning(f"npm install warning for {project_name}: {e}")

    allowed, reason = can_user_deploy_more(user_id)
    if not allowed:
        bot.send_message(chat_id, f"⛔️ *[QUOTA LIMIT REACHED]*\n{escape_markdown(reason)}", parse_mode="Markdown")
        shutil.rmtree(proj_dir, ignore_errors=True)
        return

    safe_proj_name = escape_markdown(project_name)
    safe_run_cmd = escape_markdown(" ".join(run_cmd))
    bot.send_message(
        chat_id,
        f"🚀 Launching *{safe_proj_name}* (`{safe_run_cmd}`)...\n"
        f"⚙️ Variables Loaded: `{len(env_vars)}` | Validating startup health...",
        parse_mode="Markdown"
    )

    log_file_path = os.path.join(work_cwd, "bot_output.log")
    append_system_log(log_file_path, f"Starting '{project_name}' with {len(env_vars)} custom variable(s)...")
    proc, log_fh = spawn_bot_process(run_cmd, work_cwd, log_file_path, env_vars)

    time.sleep(3.5)
    poll_code = proc.poll()

    if poll_code is not None:
        try:
            log_fh.seek(0)
            error_output = log_fh.read()
        except Exception:
            error_output = ""
        try:
            log_fh.close()
        except Exception:
            pass

        diag = diagnose_runtime_crash(error_output)

        # Auto-Fix Missing Module at startup and retry once!
        if diag["type"] == "missing_module" and diag["key"]:
            pkg = diag["key"]
            bot.send_message(chat_id, f"🛠 *[AUTO-FIX AGENT]* Installing missing module `{escape_markdown(pkg)}` and retrying startup...", parse_mode="Markdown")
            subprocess.run([_target_python_for_dir(work_cwd), "-m", "pip", "install", "--no-cache-dir", pkg], cwd=work_cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
            proc, log_fh = spawn_bot_process(run_cmd, work_cwd, log_file_path, env_vars)
            time.sleep(3.5)
            poll_code = proc.poll()

        # If startup failed due to missing/invalid token or missing env var, prompt user to send it!
        if poll_code is not None and diag["type"] in ("invalid_token", "missing_token", "missing_env"):
            missing_key = diag["key"] or "BOT_TOKEN"
            resume_id = f"res_{user_id}_{int(time.time() * 1000)}"
            with state_lock:
                staged_uploads[resume_id] = {
                    "stage_id": resume_id,
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "proj_name": project_name,
                    "work_cwd": work_cwd,
                    "entry_script": entry_script,
                    "env_vars": env_vars,
                    "missing_var": missing_key
                }
            save_staged_uploads()
            markup = types.InlineKeyboardMarkup(row_width=1)
            markup.add(types.InlineKeyboardButton(f"🔑 Send New {missing_key} & Redeploy", callback_data=f"agent_provide_var_{resume_id}"))
            bot.send_message(
                chat_id,
                f"🚨 *[DEPLOY BUG AGENT: MISSING / INVALID DETAILS]*\n\n"
                f"📦 *Project:* `{safe_proj_name}`\n"
                f"❌ *Diagnosis:* {escape_markdown(diag['message'])}\n\n"
                f"Click below to send the new `{escape_markdown(missing_key)}` value — I will inject it and deploy immediately!",
                parse_mode="Markdown",
                reply_markup=markup
            )
            return

        if poll_code is not None:
            err_msg = escape_markdown(error_output[-2000:] if error_output else f"Process exited immediately with code {poll_code}.")
            bot.send_message(
                chat_id,
                f"❌ *[DEPLOYMENT FAILED / CRASHED]*\n\n"
                f"Project *{safe_proj_name}* failed to start:\n"
                f"```\n{err_msg}\n```\n"
                f"Please check your code/variables and redeploy.",
                parse_mode="Markdown"
            )
            shutil.rmtree(proj_dir, ignore_errors=True)
            return

    bot_id = f"{user_id}_{int(time.time() * 1000)}"
    with state_lock:
        active_bots[bot_id] = {
            "id": bot_id,
            "user_id": user_id,
            "chat_id": chat_id,
            "name": project_name,
            "cmd": run_cmd,
            "process": proc,
            "log_fh": log_fh,
            "dir": work_cwd,
            "log_path": log_file_path,
            "env_vars": env_vars,
            "started_at": time.time(),
            "restart_count": 0,
            "manually_stopped": False,
            "crash_notified": False
        }
    save_active_bots_state()

    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("⚙️ Manage Variables", callback_data=f"vars_bot_{bot_id}"),
        types.InlineKeyboardButton("📜 View Live Logs", callback_data=f"logs_bot_{bot_id}")
    )
    bot.send_message(
        chat_id,
        f"✅ *[DEPLOYED & HOSTED SUCCESSFULLY]* 🟢\n\n"
        f"📌 *Project Name:* {safe_proj_name}\n"
        f"🆔 *Bot ID:* `{bot_id}`\n"
        f"⚙️ *Command:* `{safe_run_cmd}`\n"
        f"🔑 *Env Variables:* `{len(env_vars)}` active\n"
        f"📊 *Your Quota:* `{get_user_active_bot_count(user_id)} / {get_user_bot_limit(user_id)}`\n\n"
        f"Auto-Fix & Crash Recovery Agents are actively monitoring your bot!",
        parse_mode="Markdown",
        reply_markup=markup
    )

def execute_approved_deployment(chat_id, user_id, source_path, project_name, is_git=False, repo_url=None, env_vars=None):
    t = threading.Thread(
        target=_deployment_worker,
        args=(chat_id, user_id, source_path, project_name, is_git, repo_url, env_vars),
        daemon=True
    )
    t.start()

def send_to_payout_channel_for_review(dep_id: str):
    dep = pending_deployments.get(dep_id)
    if not dep:
        return

    payout_cid = get_payout_channel()
    uid = dep['user_id']
    uname = f"@{dep['username']}" if dep.get('username') else "None"
    fname = escape_markdown(dep.get('first_name', 'User'))
    pname = escape_markdown(dep.get('proj_name', 'Project'))
    plan_txt = get_user_expiry_text(uid)
    env_count = len(dep.get('env_vars', {}))

    caption = (
        f"📥 *[NEW BOT DEPLOYMENT SUBMISSION]*\n"
        f"══════════════════════════════════\n"
        f"👤 *User:* {fname} ({escape_markdown(uname)})\n"
        f"🆔 *User ID:* `{uid}`\n"
        f"🎟 *Plan:* `{plan_txt}`\n"
        f"📦 *Project:* `{pname}`\n"
        f"⚙️ *Variables Attached:* `{env_count}`\n"
        f"🔖 *Submission ID:* `{dep_id}`\n"
        f"══════════════════════════════════\n"
        f"Admins: Review the attached project and Approve or Reject below:"
    )

    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("✅ Approve & Deploy", callback_data=f"dep_approve_{dep_id}"),
        types.InlineKeyboardButton("❌ Reject Submission", callback_data=f"dep_reject_{dep_id}")
    )

    try:
        if dep['type'] == 'file' and dep.get('file_path') and os.path.exists(dep['file_path']):
            with open(dep['file_path'], "rb") as fdoc:
                bot.send_document(payout_cid, fdoc, caption=caption, parse_mode="Markdown", reply_markup=markup)
        else:
            repo_info = f"\n🔗 *GitHub Repo:* `{escape_markdown(dep.get('repo_url', ''))}`" if dep.get('repo_url') else ""
            bot.send_message(payout_cid, caption + repo_info, parse_mode="Markdown", reply_markup=markup)
    except Exception as e:
        logger.error(f"Failed to send submission to payout channel {payout_cid}: {e}")
        try:
            if dep['type'] == 'file' and dep.get('file_path') and os.path.exists(dep['file_path']):
                with open(dep['file_path'], "rb") as fdoc:
                    bot.send_document(OWNER_ID, fdoc, caption=caption, parse_mode="Markdown", reply_markup=markup)
            else:
                bot.send_message(OWNER_ID, caption, parse_mode="Markdown", reply_markup=markup)
        except Exception as e2:
            logger.error(f"Fallback DM to OWNER_ID failed: {e2}")

def dispatch_staged_upload(stage_id: str):
    """Routes a staged upload either to direct deploy (Admin/Owner) or Payout Channel review (Regular User)."""
    with state_lock:
        st = staged_uploads.pop(stage_id, None)
    save_staged_uploads()
    if not st:
        return

    uid = st["user_id"]
    cid = st["chat_id"]
    env_vars = st.get("env_vars", {})

    if is_admin(uid):
        role_tag = "OWNER" if is_owner(uid) else "ADMIN"
        bot.send_message(
            cid,
            f"👑 *[{role_tag} DIRECT DEPLOY]*\nLaunching *{escape_markdown(st['proj_name'])}* with `{len(env_vars)}` variable(s)...",
            parse_mode="Markdown"
        )
        execute_approved_deployment(
            cid, uid, st.get("file_path"), st["proj_name"],
            is_git=(st["type"] == "git"), repo_url=st.get("repo_url"), env_vars=env_vars
        )
        return

    dep_id = f"{uid}_{int(time.time() * 1000)}"
    with state_lock:
        pending_deployments[dep_id] = {
            "user_id": uid,
            "chat_id": cid,
            "username": st.get("username"),
            "first_name": st.get("first_name", "User"),
            "type": st["type"],
            "file_path": st.get("file_path"),
            "repo_url": st.get("repo_url"),
            "proj_name": st["proj_name"],
            "env_vars": env_vars
        }
    save_pending_deployments()
    send_to_payout_channel_for_review(dep_id)
    bot.send_message(
        cid,
        f"📨 *[SENT FOR ADMIN APPROVAL]*\n\n"
        f"📦 *Project:* `{escape_markdown(st['proj_name'])}`\n"
        f"⚙️ *Variables Configured:* `{len(env_vars)}`\n"
        f"🆔 *Request ID:* `{dep_id}`\n\n"
        f"Your project has been forwarded to the **Admin Review / Payout Channel** and will start automatically once approved!",
        parse_mode="Markdown"
    )

def send_staged_options_prompt(chat_id: int, stage_id: str, message_id: int = None):
    with state_lock:
        st = staged_uploads.get(stage_id)
    if not st:
        return

    env_vars = st.get("env_vars", {})
    env_preview = ""
    if env_vars:
        lines = [f"  • `{escape_markdown(k)}` = `{escape_markdown(mask_secret(v))}`" for k, v in env_vars.items()]
        env_preview = "\n⚙️ *Configured Variables:*\n" + "\n".join(lines) + "\n"

    text = (
        f"📦 *[PROJECT STAGED & READY]*\n"
        f"══════════════════════════════════\n"
        f"📌 *Project:* `{escape_markdown(st['proj_name'])}`\n"
        f"📂 *Source:* `{st['type'].upper()}`\n"
        f"{env_preview}\n"
        f"Choose how you want to deploy this project:"
    )
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("🚀 Deploy Now", callback_data=f"stage_deploy_{stage_id}"),
        types.InlineKeyboardButton("⚙️ Add / Edit Vars", callback_data=f"stage_addvars_{stage_id}")
    )
    st_ptype = str(env_vars.get("PROXY_TYPE", "http")).strip().lower()
    st_next_ptype = "socks5" if st_ptype != "socks5" else "http"
    markup.add(
        types.InlineKeyboardButton("🔑 Set BOT_TOKEN", callback_data=f"stage_quicktok_{stage_id}"),
        types.InlineKeyboardButton(f"🌐 Proxy ({st_ptype}→{st_next_ptype})", callback_data=f"stage_swtpxy_{stage_id}")
    )
    markup.add(
        types.InlineKeyboardButton("⚙️ Set Proxy Vars", callback_data=f"stage_quickpxy_{stage_id}")
    )
    markup.add(
        types.InlineKeyboardButton("❌ Cancel Upload", callback_data=f"stage_cancel_{stage_id}")
    )

    if message_id:
        try:
            bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown", reply_markup=markup)
            return
        except Exception:
            pass
    bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=markup)

# ------------------------------------------------------------------------------
# 12. DOCUMENT & TEXT HANDLERS (STAGING + INTERACTIVE INPUT STATES)
# ------------------------------------------------------------------------------

@bot.message_handler(content_types=['document'])
def handle_document_deploy(message):
    user_id = message.from_user.id
    user_input_states.pop(user_id, None)

    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(
            message,
            f"⚠️ Join {escape_markdown(MAIN_CHANNEL_USERNAME)} and all required channels first.",
            parse_mode="Markdown",
            reply_markup=get_join_channels_keyboard(missing)
        )
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ You are not authorized or your subscription has expired. Type /start to request access.")
        return

    allowed, reason = can_user_deploy_more(user_id)
    if not allowed:
        bot.reply_to(message, f"⛔️ *[QUOTA LIMIT REACHED]*\n{escape_markdown(reason)}", parse_mode="Markdown")
        return

    doc = message.document
    filename = doc.file_name
    valid_exts = ('.zip', '.tar', '.gz', '.tgz', '.py', '.js', '.txt')
    if not filename.endswith(valid_exts):
        bot.reply_to(message, "❌ Supported formats: `.zip`, `.tar`, `.tar.gz`, `.tgz`, `.py`, `.js`, `.txt`")
        return

    try:
        file_info = bot.get_file(doc.file_id)
        downloaded = bot.download_file(file_info.file_path)
        user_dir = get_user_workspace(user_id)
        local_path = os.path.join(user_dir, f"{int(time.time())}_{filename}")
        with open(local_path, "wb") as f:
            f.write(downloaded)

        proj_name = filename
        for ext in ['.tar.gz', '.tgz', '.zip', '.tar', '.py', '.js', '.txt']:
            if proj_name.endswith(ext):
                proj_name = proj_name[:-len(ext)]
                break
        if not proj_name:
            proj_name = "bot_project"

        stage_id = f"stg_{user_id}_{int(time.time() * 1000)}"
        with state_lock:
            staged_uploads[stage_id] = {
                "stage_id": stage_id,
                "user_id": user_id,
                "chat_id": message.chat.id,
                "username": message.from_user.username,
                "first_name": message.from_user.first_name or "User",
                "type": "file",
                "file_path": local_path,
                "proj_name": proj_name,
                "env_vars": {}
            }
        save_staged_uploads()
        send_staged_options_prompt(message.chat.id, stage_id)
    except Exception as e:
        bot.reply_to(message, f"❌ Upload error: {escape_markdown(str(e))}")

@bot.message_handler(func=lambda msg: msg.text and not msg.text.startswith('/'))
def handle_text_messages(message):
    user_id = message.from_user.id
    text = message.text.strip()

    # Check if user is replying to an interactive Variable / Bug-Fix Agent prompt
    state = user_input_states.get(user_id)
    if state:
        action = state.get("action")

        # Case A: Adding variables to a staged upload before deployment
        if action == "stage_add_vars":
            stage_id = state["stage_id"]
            pairs = parse_env_pairs(text)
            if not pairs:
                bot.reply_to(
                    message,
                    "⚠️ Invalid format. Send variables as `KEY=VALUE` (one per line), e.g.:\n`BOT_TOKEN=123456:ABC...`\n`ADMIN_ID=5471083342`\n\nOr send `/cancel` to abort.",
                    parse_mode="Markdown"
                )
                return
            with state_lock:
                st = staged_uploads.get(stage_id)
                if st:
                    st.setdefault("env_vars", {}).update(pairs)
            save_staged_uploads()
            user_input_states.pop(user_id, None)
            bot.reply_to(message, f"✅ Added `{len(pairs)}` variable(s)!", parse_mode="Markdown")
            send_staged_options_prompt(message.chat.id, stage_id)
            return

        # Case B: Agent asked for missing BOT_TOKEN / variable during pre-flight or crash
        if action == "agent_fix_staged_var":
            stage_id = state["stage_id"]
            var_key = state["var_key"]
            user_input_states.pop(user_id, None)

            # Accept either raw value (`123456:ABC...`) or `KEY=VALUE`
            if "=" in text and text.split("=", 1)[0].strip() == var_key:
                val = text.split("=", 1)[1].strip()
            else:
                val = text.strip()

            with state_lock:
                st = staged_uploads.pop(stage_id, None)
            save_staged_uploads()

            if not st:
                bot.reply_to(message, "⚠️ Deployment session expired. Please upload your file again.")
                return

            if var_key in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN", "API_TOKEN") and (BOT_TOKEN or "").strip() and val.strip() == (BOT_TOKEN or "").strip():
                bot.reply_to(message, "⚠️ That token belongs to the hoster bot itself. Send a separate token for the hosted bot.", parse_mode="Markdown")
                return
            env_vars = st.get("env_vars", {})
            env_vars[var_key] = val
            work_cwd = st["work_cwd"]
            patched = patch_placeholder_tokens_in_code(work_cwd, val)
            write_dotenv_file(work_cwd, env_vars)

            bot.reply_to(
                message,
                f"🛠 *[AUTO-FIX AGENT]* Set `{escape_markdown(var_key)}` (patched `{patched}` file(s)) — launching *{escape_markdown(st['proj_name'])}* now!",
                parse_mode="Markdown"
            )
            t = threading.Thread(
                target=_deployment_worker,
                args=(st["chat_id"], st["user_id"], None, st["proj_name"], False, None, env_vars, True, work_cwd, st["entry_script"]),
                daemon=True
            )
            t.start()
            return

        # Case C: Runtime Crash Agent asked for new token/variable on an active bot
        if action == "agent_fix_active_var":
            bot_id = state["bot_id"]
            var_key = state["var_key"]
            user_input_states.pop(user_id, None)

            if "=" in text and text.split("=", 1)[0].strip() == var_key:
                val = text.split("=", 1)[1].strip()
            else:
                val = text.strip()

            with state_lock:
                b = active_bots.get(bot_id)
            if not b:
                bot.reply_to(message, "⚠️ Bot no longer exists.")
                return

            if var_key in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN", "API_TOKEN") and (BOT_TOKEN or "").strip() and val.strip() == (BOT_TOKEN or "").strip():
                bot.reply_to(message, "⚠️ That token belongs to the hoster bot itself. Send a separate token for the hosted bot.", parse_mode="Markdown")
                return
            b.setdefault("env_vars", {})[var_key] = val
            patch_placeholder_tokens_in_code(b["dir"], val)
            write_dotenv_file(b["dir"], b["env_vars"])
            append_system_log(b["log_path"], f"Auto-Fix Agent updated {var_key} and restarted bot.")
            terminate_bot_process(b)
            new_proc, new_fh = spawn_bot_process(b["cmd"], b["dir"], b["log_path"], b["env_vars"])
            with state_lock:
                b["process"] = new_proc
                b["log_fh"] = new_fh
                b["manually_stopped"] = False
                b["crash_notified"] = False
                b["restart_count"] = 0
                b["started_at"] = time.time()
            save_active_bots_state()

            bot.reply_to(
                message,
                f"✅ *[AUTO-FIX AGENT REDEPLOYED BOT]*\n\n"
                f"🤖 *Bot:* `{escape_markdown(b['name'])}`\n"
                f"🔑 *Updated:* `{escape_markdown(var_key)}` = `{escape_markdown(mask_secret(val))}`\n"
                f"🟢 Status: `RUNNING`",
                parse_mode="Markdown"
            )
            return

        # Case D: Adding/updating variables on an already running bot from `/bots`
        if action == "bot_set_vars":
            bot_id = state["bot_id"]
            pairs = parse_env_pairs(text)
            if not pairs:
                bot.reply_to(message, "⚠️ Send variables as `KEY=VALUE` (one per line) or `/cancel`.", parse_mode="Markdown")
                return
            user_input_states.pop(user_id, None)
            with state_lock:
                b = active_bots.get(bot_id)
            if not b:
                bot.reply_to(message, "⚠️ Bot not found.")
                return

            cleaned_pairs = {
                k: v for k, v in pairs.items()
                if not (k in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN", "API_TOKEN") and (BOT_TOKEN or "").strip() and v.strip() == (BOT_TOKEN or "").strip())
            }
            if not cleaned_pairs and pairs:
                bot.reply_to(message, "⚠️ Cannot set a child bot's token to the hoster's own BOT_TOKEN. Provide that child bot's own token.", parse_mode="Markdown")
                return
            b.setdefault("env_vars", {}).update(cleaned_pairs)
            write_dotenv_file(b["dir"], b["env_vars"])
            append_system_log(b["log_path"], f"Updated {len(pairs)} variable(s) and restarted bot.")
            terminate_bot_process(b)
            new_proc, new_fh = spawn_bot_process(b["cmd"], b["dir"], b["log_path"], b["env_vars"])
            with state_lock:
                b["process"] = new_proc
                b["log_fh"] = new_fh
                b["manually_stopped"] = False
                b["crash_notified"] = False
                b["started_at"] = time.time()
            save_active_bots_state()

            bot.reply_to(
                message,
                f"✅ Saved `{len(pairs)}` variable(s) and restarted *{escape_markdown(b['name'])}*!",
                parse_mode="Markdown"
            )
            show_bot_variables_panel(message.chat.id, user_id, bot_id)
            return

    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.reply_to(
            message,
            f"⚠️ Join {escape_markdown(MAIN_CHANNEL_USERNAME)} and all required channels first.",
            parse_mode="Markdown",
            reply_markup=get_join_channels_keyboard(missing)
        )
        return
    if not is_allowed_user(user_id):
        bot.reply_to(message, "⛔️ You are not authorized or your subscription has expired. Type /start to request access.")
        return

    if "github.com" in text or text.endswith(".git"):
        allowed, reason = can_user_deploy_more(user_id)
        if not allowed:
            bot.reply_to(message, f"⛔️ *[QUOTA LIMIT REACHED]*\n{escape_markdown(reason)}", parse_mode="Markdown")
            return

        repo_url = text.split()[0]
        proj_name = repo_url.rstrip("/").split("/")[-1].replace(".git", "")
        if not proj_name:
            proj_name = "github_bot"

        stage_id = f"stg_{user_id}_{int(time.time() * 1000)}"
        with state_lock:
            staged_uploads[stage_id] = {
                "stage_id": stage_id,
                "user_id": user_id,
                "chat_id": message.chat.id,
                "username": message.from_user.username,
                "first_name": message.from_user.first_name or "User",
                "type": "git",
                "repo_url": repo_url,
                "proj_name": proj_name,
                "env_vars": {}
            }
        save_staged_uploads()
        send_staged_options_prompt(message.chat.id, stage_id)
    else:
        bot.reply_to(message, "💡 Send a `.zip` / `.tar` archive, script file, or a GitHub repository URL to deploy your bot!")

# ------------------------------------------------------------------------------
def restart_active_bot_entry(bot_id: str, reason: str = "Restarted") -> tuple[bool, str]:
    with state_lock:
        b = active_bots.get(bot_id)
        if not b:
            return False, "Bot not found."
        b_copy = dict(b)
    if b_copy.get("log_path"):
        append_system_log(b_copy["log_path"], reason)
    terminate_bot_process(b_copy)
    env_vars = dict(b_copy.get("env_vars") or {})
    new_proc, new_fh = spawn_bot_process(b_copy["cmd"], b_copy["dir"], b_copy["log_path"], env_vars)
    with state_lock:
        if bot_id not in active_bots:
            return False, "Bot was removed during restart."
        active_bots[bot_id]["process"] = new_proc
        active_bots[bot_id]["log_fh"] = new_fh
        active_bots[bot_id]["env_vars"] = env_vars
        active_bots[bot_id]["manually_stopped"] = False
        active_bots[bot_id]["crash_notified"] = False
        active_bots[bot_id]["started_at"] = time.time()
    save_active_bots_state()
    return True, "Restarted."

# 13. VARIABLES & LOGS MANAGEMENT PANELS
# ------------------------------------------------------------------------------

def show_bot_variables_panel(chat_id: int, user_id: int, bot_id: str, message_id: int = None):
    with state_lock:
        b = active_bots.get(bot_id)
    if not b:
        bot.send_message(chat_id, "⚠️ Bot not found.")
        return
    if b["user_id"] != user_id and not is_admin(user_id):
        return

    env_vars = b.get("env_vars", {})
    if not env_vars:
        vars_txt = "_No custom variables configured yet._"
    else:
        vars_txt = "\n".join(
            f"▪️ `{escape_markdown(k)}` = `{escape_markdown(mask_secret(v))}`"
            for k, v in env_vars.items()
        )

    text = (
        f"⚙️ *[ENVIRONMENT VARIABLES: {escape_markdown(b['name'])}]*\n"
        f"══════════════════════════════════\n"
        f"{vars_txt}\n\n"
        f"Adding or deleting variables automatically restarts your bot with the updated environment."
    )
    cur_ptype = str(env_vars.get("PROXY_TYPE", "http")).strip().lower()
    next_ptype = "socks5" if cur_ptype != "socks5" else "http"
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("➕ Add / Edit Vars", callback_data=f"addvar_bot_{bot_id}"),
        types.InlineKeyboardButton(f"🔀 Switch Proxy ({next_ptype})", callback_data=f"swtproxy_bot_{bot_id}")
    )
    markup.add(
        types.InlineKeyboardButton("🔄 Restart Bot", callback_data=f"restart_bot_{bot_id}"),
        types.InlineKeyboardButton("📜 View Logs", callback_data=f"logs_bot_{bot_id}")
    )
    for k in list(env_vars.keys())[:15]:
        markup.add(types.InlineKeyboardButton(f"🗑 Delete {k}", callback_data=f"delvar_bot_{bot_id}|{k}"))
    markup.add(
        types.InlineKeyboardButton("🔙 My Bots", callback_data="view_my_bots_list")
    )

    if message_id:
        try:
            bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown", reply_markup=markup)
            return
        except Exception:
            pass
    bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=markup)

def show_bot_logs_panel(chat_id: int, user_id: int, bot_id: str, message_id: int = None, errors_only: bool = False):
    with state_lock:
        b = active_bots.get(bot_id)
    if not b:
        bot.send_message(chat_id, "⚠️ Bot not active.")
        return
    if b["user_id"] != user_id and not is_admin(user_id):
        return

    log_path = b.get("log_path")
    log_text = "No logs generated yet."
    if log_path and os.path.exists(log_path):
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
                raw = lf.read()
            if errors_only:
                err_lines = [
                    ln for ln in raw.splitlines()
                    if any(w in ln.lower() for w in ("error", "exception", "traceback", "failed", "unauthorized", "warning", "critical"))
                ]
                raw = "\n".join(err_lines[-40:]) if err_lines else "No errors or warnings found in logs!"
            log_text = escape_markdown(raw[-2800:]) or "Log file is empty."
        except Exception:
            pass

    mode_label = "ERROR FILTER" if errors_only else "LIVE TAIL"
    proc = b.get("process")
    status_str = "🟢 RUNNING" if (proc and proc.poll() is None) else "🔴 STOPPED"
    text = (
        f"📜 *[LOGS ({mode_label}): {escape_markdown(b['name'])}]*\n"
        f"Status: `{status_str}` | Restarts: `{b.get('restart_count', 0)}`\n"
        f"```\n{log_text}\n```"
    )
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("🔄 Refresh Logs", callback_data=f"logs_bot_{bot_id}"),
        types.InlineKeyboardButton("⚠️ Errors Only", callback_data=f"errlogs_bot_{bot_id}")
    )
    markup.add(
        types.InlineKeyboardButton("📥 Download .log", callback_data=f"dllog_bot_{bot_id}"),
        types.InlineKeyboardButton("🧹 Clear Logs", callback_data=f"clrlog_bot_{bot_id}")
    )
    markup.add(types.InlineKeyboardButton("🔙 Back to My Bots", callback_data="view_my_bots_list"))

    if message_id:
        try:
            bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode="Markdown", reply_markup=markup)
            return
        except Exception:
            pass
    bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=markup)

# ------------------------------------------------------------------------------
# 14. CALLBACK QUERY HANDLERS
# ------------------------------------------------------------------------------

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    user_id = call.from_user.id

    if call.data == "verify_membership":
        bot.answer_callback_query(call.id, "Checking membership...")
        is_all_joined, missing = check_channel_subscriptions(user_id)
        if is_all_joined:
            if is_allowed_user(user_id):
                try:
                    bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
                except Exception:
                    bot.send_message(call.message.chat.id, get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
            else:
                markup = types.InlineKeyboardMarkup()
                markup.add(types.InlineKeyboardButton("📩 Request Admin Approval", callback_data="send_auth_request"))
                try:
                    bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text="🎉 *[CHANNELS VERIFIED]*\nClick below to request timed hosting access from the Admin.", parse_mode="Markdown", reply_markup=markup)
                except Exception:
                    bot.send_message(call.message.chat.id, "🎉 *[CHANNELS VERIFIED]*\nClick below to request timed hosting access from the Admin.", parse_mode="Markdown", reply_markup=markup)
        else:
            bot.answer_callback_query(call.id, f"❌ You still need to join {MAIN_CHANNEL_USERNAME} and {len(missing)} required channel(s)!", show_alert=True)
        return

    # USER REQUESTS ADMIN ACCESS
    if call.data == "send_auth_request":
        bot.answer_callback_query(call.id, "Sending request to admin...")
        is_all_joined, missing = check_channel_subscriptions(user_id)
        if not is_all_joined:
            bot.answer_callback_query(call.id, f"Join {MAIN_CHANNEL_USERNAME} first!", show_alert=True)
            return

        name = escape_markdown(f"{call.from_user.first_name} {call.from_user.last_name or ''}".strip())
        uname = f"@{call.from_user.username}" if call.from_user.username else "None"

        admin_markup = types.InlineKeyboardMarkup(row_width=2)
        admin_markup.add(
            types.InlineKeyboardButton("✅ Approve 1 Day", callback_data=f"auth_time_{user_id}_1"),
            types.InlineKeyboardButton("✅ Approve 7 Days", callback_data=f"auth_time_{user_id}_7")
        )
        admin_markup.add(
            types.InlineKeyboardButton("✅ Approve 20 Days", callback_data=f"auth_time_{user_id}_20"),
            types.InlineKeyboardButton("♾ Lifetime Access", callback_data=f"auth_time_{user_id}_0")
        )
        admin_markup.add(
            types.InlineKeyboardButton("❌ Reject Request", callback_data=f"auth_deny_{user_id}")
        )

        try:
            bot.send_message(
                OWNER_ID,
                f"🔔 *[NEW HOSTING ACCESS REQUEST]*\n"
                f"══════════════════════════════════\n"
                f"👤 *User:* {name} ({escape_markdown(uname)})\n"
                f"🆔 *User ID:* `{user_id}`\n"
                f"══════════════════════════════════\n"
                f"Select access duration to approve (bots auto-unhost when time expires):",
                parse_mode="Markdown",
                reply_markup=admin_markup
            )
            try:
                bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text="⏳ Access request sent to Admin.\nYou will be notified once approved with your plan duration.")
            except Exception:
                pass
        except Exception as e:
            logger.error(f"Failed to send auth request: {e}")
        return

    # ADMIN APPROVES TIMED ACCESS
    if call.data.startswith("auth_time_"):
        if not is_admin(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        bot.answer_callback_query(call.id, "Processing approval...")
        parts = call.data.split("_")
        target = int(parts[2])
        days = int(parts[3])

        if days > 0:
            expiry_ts = time.time() + (days * 86400)
            allowed_users[str(target)] = expiry_ts
            exp_dt = datetime.fromtimestamp(expiry_ts).strftime("%Y-%m-%d %H:%M")
            dur_label = f"{days} Day(s) (Expires: {exp_dt})"
        else:
            allowed_users[str(target)] = None
            dur_label = "Lifetime (Unlimited)"

        save_users(allowed_users)

        try:
            base_txt = call.message.caption if call.message.caption else (call.message.text if call.message.text else "Access Request")
            if call.message.caption:
                bot.edit_message_caption(chat_id=call.message.chat.id, message_id=call.message.message_id, caption=base_txt + f"\n\n🟢 *APPROVED:* `{dur_label}`", parse_mode="Markdown")
            else:
                bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=base_txt + f"\n\n🟢 *APPROVED:* `{dur_label}`", parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Failed to edit admin approval message: {e}")

        try:
            bot.send_message(
                target,
                f"🎉 *[ACCESS APPROVED]*\n\n"
                f"Your hosting access has been granted by the Admin!\n"
                f"⏳ *Plan Duration:* `{dur_label}`\n"
                f"🤖 *Bot Limit:* `{get_user_bot_limit(target)}` bots\n\n"
                f"Type /start to open your dashboard!",
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.error(f"Failed to notify user {target}: {e}")
        return

    if call.data.startswith("auth_deny_"):
        if not is_admin(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        bot.answer_callback_query(call.id, "Denying request...")
        target = int(call.data.replace("auth_deny_", ""))
        try:
            base_txt = call.message.caption if call.message.caption else (call.message.text if call.message.text else "Access Request")
            if call.message.caption:
                bot.edit_message_caption(chat_id=call.message.chat.id, message_id=call.message.message_id, caption=base_txt + f"\n\n🔴 *STATUS: REJECTED*", parse_mode="Markdown")
            else:
                bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=base_txt + f"\n\n🔴 *STATUS: REJECTED*", parse_mode="Markdown")
        except Exception:
            pass
        try:
            bot.send_message(target, "🚫 *[ACCESS DENIED]*\nYour hosting access request was rejected by the Admin.", parse_mode="Markdown")
        except Exception:
            pass
        return

    # PAYOUT CHANNEL DEPLOYMENT APPROVAL / REJECTION
    if call.data.startswith("dep_approve_"):
        if not is_admin(user_id):
            bot.answer_callback_query(call.id, "⛔ Only Admin can approve deployments!", show_alert=True)
            return
        bot.answer_callback_query(call.id, "Approving deployment...")
        dep_id = call.data.replace("dep_approve_", "")
        with state_lock:
            dep = pending_deployments.pop(dep_id, None)
        save_pending_deployments()
        if not dep:
            bot.answer_callback_query(call.id, "⚠️ Submission already processed or expired.", show_alert=True)
            return

        try:
            if call.message.caption:
                bot.edit_message_caption(chat_id=call.message.chat.id, message_id=call.message.message_id, caption=call.message.caption + f"\n\n🟢 *APPROVED & DEPLOYED BY ADMIN*", parse_mode="Markdown")
            else:
                bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=call.message.text + f"\n\n🟢 *APPROVED & DEPLOYED BY ADMIN*", parse_mode="Markdown")
        except Exception:
            pass

        try:
            bot.send_message(
                dep['chat_id'],
                f"✅ *[DEPLOYMENT APPROVED]*\nYour project *{escape_markdown(dep['proj_name'])}* was approved by the Admin! Starting now...",
                parse_mode="Markdown"
            )
        except Exception:
            pass

        execute_approved_deployment(
            dep['chat_id'], dep['user_id'], dep.get('file_path'), dep['proj_name'],
            is_git=(dep['type'] == 'git'), repo_url=dep.get('repo_url'), env_vars=dep.get('env_vars', {})
        )
        return

    if call.data.startswith("dep_reject_"):
        if not is_admin(user_id):
            bot.answer_callback_query(call.id, "⛔ Only Admin can reject deployments!", show_alert=True)
            return
        bot.answer_callback_query(call.id, "Rejecting submission...")
        dep_id = call.data.replace("dep_reject_", "")
        with state_lock:
            dep = pending_deployments.pop(dep_id, None)
        save_pending_deployments()
        if not dep:
            bot.answer_callback_query(call.id, "⚠️ Submission already processed.", show_alert=True)
            return

        if dep.get('file_path') and os.path.exists(dep['file_path']):
            try:
                os.remove(dep['file_path'])
            except Exception:
                pass

        try:
            if call.message.caption:
                bot.edit_message_caption(chat_id=call.message.chat.id, message_id=call.message.message_id, caption=call.message.caption + f"\n\n🔴 *REJECTED BY ADMIN*", parse_mode="Markdown")
            else:
                bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=call.message.text + f"\n\n🔴 *REJECTED BY ADMIN*", parse_mode="Markdown")
        except Exception:
            pass

        try:
            bot.send_message(
                dep['chat_id'],
                f"🚫 *[DEPLOYMENT REJECTED]*\nYour project *{escape_markdown(dep['proj_name'])}* was rejected by the Admin during review.",
                parse_mode="Markdown"
            )
        except Exception:
            pass
        return

    # STAGED UPLOAD BUTTONS (Deploy Now / Add Variables & Deploy / Cancel)
    if call.data.startswith("stage_deploy_"):
        stage_id = call.data.replace("stage_deploy_", "")
        with state_lock:
            st = staged_uploads.get(stage_id)
        if not st or (st["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⚠️ Staged upload expired or not found.", show_alert=True)
            return
        bot.answer_callback_query(call.id, "Starting deployment...")
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=f"🚀 Processing *{escape_markdown(st['proj_name'])}*...", parse_mode="Markdown")
        except Exception:
            pass
        dispatch_staged_upload(stage_id)
        return

    if call.data.startswith("stage_addvars_"):
        stage_id = call.data.replace("stage_addvars_", "")
        with state_lock:
            st = staged_uploads.get(stage_id)
        if not st or (st["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⚠️ Staged upload expired.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        user_input_states[user_id] = {"action": "stage_add_vars", "stage_id": stage_id}
        bot.send_message(
            call.message.chat.id,
            f"⚙️ *[ADD ENVIRONMENT VARIABLES]*\n\n"
            f"Send your variables for *{escape_markdown(st['proj_name'])}* in `KEY=VALUE` format (you can send multiple lines at once):\n\n"
            f"Example:\n"
            f"```\n"
            f"BOT_TOKEN=123456789:AAHxxxxxxxxxxxxxxxx\n"
            f"OWNER_ID={user_id}\n"
            f"DATABASE_URL=sqlite:///bot.db\n"
            f"```\n"
            f"Send `/cancel` to cancel.",
            parse_mode="Markdown"
        )
        return

    if call.data.startswith("stage_quicktok_"):
        stage_id = call.data.replace("stage_quicktok_", "")
        with state_lock:
            st = staged_uploads.get(stage_id)
        if not st or (st["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⚠️ Staged upload expired.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        user_input_states[user_id] = {"action": "agent_fix_staged_var", "stage_id": stage_id, "var_key": "BOT_TOKEN"}
        bot.send_message(
            call.message.chat.id,
            f"🔑 Send `BOT_TOKEN` for *{escape_markdown(st['proj_name'])}* (raw token or `BOT_TOKEN=...`), or `/cancel`:",
            parse_mode="Markdown"
        )
        return

    if call.data.startswith("stage_quickpxy_"):
        stage_id = call.data.replace("stage_quickpxy_", "")
        with state_lock:
            st = staged_uploads.get(stage_id)
        if not st or (st["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⚠️ Staged upload expired.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        user_input_states[user_id] = {"action": "stage_add_vars", "stage_id": stage_id}
        bot.send_message(
            call.message.chat.id,
            f"🌐 Send proxy variables for *{escape_markdown(st['proj_name'])}* (`PROXY_TYPE`, `PROXY_USER`, `PROXY_PASS`, `PROXY_HOST`), or `/cancel`:",
            parse_mode="Markdown"
        )
        return

    if call.data.startswith("stage_swtpxy_"):
        stage_id = call.data.replace("stage_swtpxy_", "")
        with state_lock:
            st = staged_uploads.get(stage_id)
            if st and (st["user_id"] == user_id or is_admin(user_id)):
                ev = st.setdefault("env_vars", {})
                cur_t = str(ev.get("PROXY_TYPE", "http")).strip().lower()
                new_t = "socks5" if cur_t != "socks5" else "http"
                ev["PROXY_TYPE"] = new_t
                if st.get("work_cwd"):
                    write_dotenv_file(st["work_cwd"], ev)
            else:
                st = None
        save_staged_uploads()
        if not st:
            bot.answer_callback_query(call.id, "⚠️ Staged upload expired.", show_alert=True)
            return
        bot.answer_callback_query(call.id, f"Proxy type set to {st['env_vars'].get('PROXY_TYPE')}!")
        send_staged_options_prompt(call.message.chat.id, stage_id, call.message.message_id)
        return

    if call.data.startswith("stage_cancel_"):
        stage_id = call.data.replace("stage_cancel_", "")
        with state_lock:
            st = staged_uploads.pop(stage_id, None)
        save_staged_uploads()
        if st and st.get("file_path") and os.path.exists(st["file_path"]):
            try:
                os.remove(st["file_path"])
            except Exception:
                pass
        bot.answer_callback_query(call.id, "Upload cancelled.")
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text="❌ Upload cancelled and cleaned up.", reply_markup=get_back_keyboard())
        except Exception:
            pass
        return

    # BUG-FIX AGENT BUTTONS (Provide Missing Token/Variable or Force Deploy)
    if call.data.startswith("agent_provide_var_"):
        resume_id = call.data.replace("agent_provide_var_", "")
        with state_lock:
            st = staged_uploads.get(resume_id)
        if not st or (st["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⚠️ Session expired.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        var_key = st.get("missing_var", "BOT_TOKEN")
        user_input_states[user_id] = {"action": "agent_fix_staged_var", "stage_id": resume_id, "var_key": var_key}
        bot.send_message(
            call.message.chat.id,
            f"🔑 *[DEPLOY BUG AGENT]*\n\n"
            f"Please reply with the value for `{escape_markdown(var_key)}` now (e.g., your Telegram Bot Token from @BotFather).\n"
            f"I will automatically inject it into *{escape_markdown(st['proj_name'])}* and deploy!",
            parse_mode="Markdown"
        )
        return

    if call.data.startswith("agent_force_deploy_"):
        resume_id = call.data.replace("agent_force_deploy_", "")
        with state_lock:
            st = staged_uploads.pop(resume_id, None)
        save_staged_uploads()
        if not st or (st["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⚠️ Session expired.", show_alert=True)
            return
        bot.answer_callback_query(call.id, "Force deploying...")
        t = threading.Thread(
            target=_deployment_worker,
            args=(st["chat_id"], st["user_id"], None, st["proj_name"], False, None, st.get("env_vars", {}), True, st["work_cwd"], st["entry_script"]),
            daemon=True
        )
        t.start()
        return

    if call.data.startswith("fix_env_bot_"):
        rest = call.data.replace("fix_env_bot_", "")
        # format: {bot_id}_{missing_key} -> bot_id is {uid}_{ts}
        parts = rest.split("_", 2)
        if len(parts) < 3:
            bot.answer_callback_query(call.id, "Invalid request.")
            return
        bot_id = f"{parts[0]}_{parts[1]}"
        var_key = parts[2]
        with state_lock:
            b = active_bots.get(bot_id)
        if not b or (b["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⚠️ Bot not found.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        user_input_states[user_id] = {"action": "agent_fix_active_var", "bot_id": bot_id, "var_key": var_key}
        bot.send_message(
            call.message.chat.id,
            f"🔑 *[CRASH RECOVERY AGENT]*\n\n"
            f"Send the new value for `{escape_markdown(var_key)}` to repair and restart *{escape_markdown(b['name'])}*:",
            parse_mode="Markdown"
        )
        return

    is_all_joined, missing = check_channel_subscriptions(user_id)
    if not is_all_joined:
        bot.answer_callback_query(call.id, f"⚠️ Join {MAIN_CHANNEL_USERNAME} first!", show_alert=True)
        return

    if call.data in ["btn_my_bots", "btn_deploy_wizard", "btn_deploy_menu"]:
        bot.answer_callback_query(call.id)
        text = (
            "📤 *[SMART DEPLOYMENT WIZARD]*\n\n"
            "Send one of the following directly in this chat:\n"
            "1. An archive file (`.zip`, `.tar`, `.tar.gz`, `.tgz`).\n"
            "2. A script file (`.py`, `.js`, `.txt`).\n"
            "3. A GitHub repository URL (`https://github.com/...`).\n\n"
            "✨ After uploading, you can choose **🚀 Deploy Now** or **⚙️ Add Variables & Deploy**, and our Bug-Fix Agents will validate & auto-repair missing dependencies or tokens!\n\n"
            f"📊 *Your Quota:* `{get_user_active_bot_count(user_id)} / {get_user_bot_limit(user_id)}` bots"
        )
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton("🤖 View My Bots", callback_data="view_my_bots_list"),
            types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu")
        )
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=markup)
        return

    if call.data == "view_my_bots_list":
        bot.answer_callback_query(call.id)
        show_my_bots(call.message.chat.id, user_id, call.message.message_id)
        return

    if call.data == "btn_admin_panel":
        if not is_admin(user_id):
            bot.answer_callback_query(call.id, "⛔ Admin only.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        mem = psutil.virtual_memory()
        text = (
            "👑 *[ADMIN CONTROL PANEL]*\n\n"
            f"▪️ Active Bots Running: `{get_total_active_bot_count()} / {MAX_TOTAL_BOTS}`\n"
            f"▪️ Quotas: User `{MAX_BOTS_PER_USER}` | Admin `{MAX_BOTS_PER_ADMIN}` | Global `{MAX_TOTAL_BOTS}`\n"
            f"▪️ Total Admins: `{len(get_all_admins())}`\n"
            f"▪️ Pending Reviews: `{len(pending_deployments)}`\n"
            f"▪️ Authorized Users: `{len(allowed_users)}`\n"
            f"▪️ RAM Usage: `{mem.percent}%` ({round(mem.used / (1024**2))}MB / {round(mem.total / (1024**2))}MB)\n"
            f"▪️ Payout Channel ID: `{get_payout_channel()}`\n\n"
            "Commands: `/add <id> <days>`, `/addadmin <id>`, `/removeadmin <id>`"
        )
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(
            types.InlineKeyboardButton("🤖 View All Deployed Bots", callback_data="view_my_bots_list"),
            types.InlineKeyboardButton("📢 Channel Manager", callback_data="btn_channel_info"),
            types.InlineKeyboardButton("👥 Authorized Users & Admins", callback_data="btn_list_users"),
            types.InlineKeyboardButton("🔙 Back to Main Menu", callback_data="btn_main_menu")
        )
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=markup)
        return

    # BOT VARIABLES MANAGEMENT
    if call.data.startswith("vars_bot_"):
        bot_id = call.data.replace("vars_bot_", "")
        bot.answer_callback_query(call.id)
        show_bot_variables_panel(call.message.chat.id, user_id, bot_id, call.message.message_id)
        return

    if call.data.startswith("addvar_bot_"):
        bot_id = call.data.replace("addvar_bot_", "")
        with state_lock:
            b = active_bots.get(bot_id)
        if not b or (b["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⛔ Access denied.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        user_input_states[user_id] = {"action": "bot_set_vars", "bot_id": bot_id}
        bot.send_message(
            call.message.chat.id,
            f"⚙️ Send new or updated variables for *{escape_markdown(b['name'])}* as `KEY=VALUE` (one per line):\n"
            f"Example: `BOT_TOKEN=123456:ABC...`\nSend `/cancel` to abort.",
            parse_mode="Markdown"
        )
        return

    if call.data.startswith("swtproxy_bot_"):
        bot_id = call.data.replace("swtproxy_bot_", "")
        with state_lock:
            b = active_bots.get(bot_id)
        if not b or (b["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⛔ Access denied.", show_alert=True)
            return
        with state_lock:
            ev = b.setdefault("env_vars", {})
            cur_t = str(ev.get("PROXY_TYPE", "http")).strip().lower()
            new_t = "socks5" if cur_t != "socks5" else "http"
            ev["PROXY_TYPE"] = new_t
            b_dir = b.get("dir")
        if b_dir:
            write_dotenv_file(b_dir, ev)
        save_active_bots_state()
        ok, msg = restart_active_bot_entry(bot_id, f"Switched PROXY_TYPE to {new_t} and restarted bot.")
        bot.answer_callback_query(call.id, f"Proxy switched to {new_t}!" if ok else msg, show_alert=not ok)
        show_bot_variables_panel(call.message.chat.id, user_id, bot_id, call.message.message_id)
        return

    if call.data.startswith("delvar_bot_"):
        payload = call.data.replace("delvar_bot_", "")
        if "|" not in payload:
            return
        bot_id, var_key = payload.split("|", 1)
        with state_lock:
            b = active_bots.get(bot_id)
        if not b or (b["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⛔ Access denied.", show_alert=True)
            return
        b.get("env_vars", {}).pop(var_key, None)
        write_dotenv_file(b["dir"], b.get("env_vars", {}))
        terminate_bot_process(b)
        new_proc, new_fh = spawn_bot_process(b["cmd"], b["dir"], b["log_path"], b.get("env_vars"))
        with state_lock:
            b["process"] = new_proc
            b["log_fh"] = new_fh
            b["started_at"] = time.time()
        save_active_bots_state()
        bot.answer_callback_query(call.id, f"Deleted {var_key} & restarted!")
        show_bot_variables_panel(call.message.chat.id, user_id, bot_id, call.message.message_id)
        return

    # RESTART & STOP BOT
    if call.data.startswith("restart_bot_"):
        bot_id = call.data.replace("restart_bot_", "")
        with state_lock:
            b = active_bots.get(bot_id)
        if not b or (b["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⛔ Access denied.", show_alert=True)
            return
        append_system_log(b["log_path"], "Manual restart triggered by user.")
        terminate_bot_process(b)
        new_proc, new_fh = spawn_bot_process(b["cmd"], b["dir"], b["log_path"], b.get("env_vars"))
        with state_lock:
            b["process"] = new_proc
            b["log_fh"] = new_fh
            b["manually_stopped"] = False
            b["crash_notified"] = False
            b["started_at"] = time.time()
        save_active_bots_state()
        bot.answer_callback_query(call.id, "🔄 Bot restarted successfully!")
        show_my_bots(call.message.chat.id, user_id, call.message.message_id)
        return

    if call.data.startswith("stop_bot_"):
        bot_id = call.data.replace("stop_bot_", "")
        with state_lock:
            b = active_bots.get(bot_id)
            if b:
                if b["user_id"] != user_id and not is_admin(user_id):
                    bot.answer_callback_query(call.id, "⛔ Security Alert: You can only delete your own bots!", show_alert=True)
                    return
                b["manually_stopped"] = True
                active_bots.pop(bot_id, None)
        if b:
            terminate_bot_process(b)
            shutil.rmtree(b["dir"], ignore_errors=True)
            save_active_bots_state()
            bot.answer_callback_query(call.id, "Bot stopped and deleted successfully!")
            show_my_bots(call.message.chat.id, user_id, call.message.message_id)
        else:
            bot.answer_callback_query(call.id, "Bot already stopped or not found.", show_alert=True)
            show_my_bots(call.message.chat.id, user_id, call.message.message_id)
        return

    # ENTERPRISE LOG VIEWER CALLBACKS
    if call.data.startswith("logs_bot_"):
        bot_id = call.data.replace("logs_bot_", "")
        bot.answer_callback_query(call.id)
        show_bot_logs_panel(call.message.chat.id, user_id, bot_id, call.message.message_id, errors_only=False)
        return

    if call.data.startswith("errlogs_bot_"):
        bot_id = call.data.replace("errlogs_bot_", "")
        bot.answer_callback_query(call.id)
        show_bot_logs_panel(call.message.chat.id, user_id, bot_id, call.message.message_id, errors_only=True)
        return

    if call.data.startswith("dllog_bot_"):
        bot_id = call.data.replace("dllog_bot_", "")
        with state_lock:
            b = active_bots.get(bot_id)
        if not b or (b["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⛔ Access denied.", show_alert=True)
            return
        log_path = b.get("log_path")
        if log_path and os.path.exists(log_path) and os.path.getsize(log_path) > 0:
            bot.answer_callback_query(call.id, "Sending log file...")
            with open(log_path, "rb") as lf:
                bot.send_document(call.message.chat.id, lf, caption=f"📜 Full log file for *{escape_markdown(b['name'])}*", parse_mode="Markdown")
        else:
            bot.answer_callback_query(call.id, "Log file is currently empty.", show_alert=True)
        return

    if call.data.startswith("clrlog_bot_"):
        bot_id = call.data.replace("clrlog_bot_", "")
        with state_lock:
            b = active_bots.get(bot_id)
        if not b or (b["user_id"] != user_id and not is_admin(user_id)):
            bot.answer_callback_query(call.id, "⛔ Access denied.", show_alert=True)
            return
        log_path = b.get("log_path")
        if log_path:
            try:
                with open(log_path, "w", encoding="utf-8") as lf:
                    lf.write("")
                append_system_log(log_path, "Logs cleared by user.")
            except Exception:
                pass
        bot.answer_callback_query(call.id, "🧹 Logs cleared!")
        show_bot_logs_panel(call.message.chat.id, user_id, bot_id, call.message.message_id, errors_only=False)
        return

    if call.data == "btn_channel_info":
        if not is_admin(user_id):
            return
        bot.answer_callback_query(call.id)
        show_channel_manager(call.message.chat.id, call.message.message_id)
        return

    if call.data == "add_new_channel_btn":
        if not is_admin(user_id):
            return
        waiting_for_channel_forward.add(user_id)
        bot.answer_callback_query(call.id, "Forward a message from your channel now.")
        bot.send_message(call.message.chat.id, "📢 Forward any post from your required channel now.")
        return

    if call.data.startswith("del_ch_"):
        if not is_admin(user_id):
            return
        ch_id_raw = call.data.replace("del_ch_", "")
        channels = bot_config.get("required_channels", [])
        bot_config["required_channels"] = [c for c in channels if str(c.get("id")) != ch_id_raw]
        save_config(bot_config)
        bot.answer_callback_query(call.id, "Channel removed successfully!")
        show_channel_manager(call.message.chat.id, call.message.message_id)
        return

    if not is_allowed_user(user_id):
        bot.answer_callback_query(call.id, "⛔ Access denied or expired.", show_alert=True)
        return

    if call.data == "btn_main_menu":
        bot.answer_callback_query(call.id)
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
        except Exception:
            bot.send_message(call.message.chat.id, get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
        return

    elif call.data == "btn_status":
        bot.answer_callback_query(call.id)
        uptime = get_uptime()
        user_bots_count = get_user_active_bot_count(user_id)
        user_limit = get_user_bot_limit(user_id)
        total_bots_count = get_total_active_bot_count()
        plan_status = get_user_expiry_text(user_id)
        text = (
            f"🟢 *SERVER STATUS:* `ONLINE`\n"
            f"⏳ *UPTIME:* `{uptime}`\n"
            f"🤖 *YOUR ACTIVE BOTS:* `{user_bots_count} / {user_limit}`\n"
            f"🌐 *GLOBAL HOSTED BOTS:* `{total_bots_count} / {MAX_TOTAL_BOTS}`\n"
            f"🧠 *BUG-FIX & ENV AGENTS:* `ACTIVE`\n"
            f"🎟 *YOUR ACCESS PLAN:* `{plan_status}`"
        )
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=get_back_keyboard())
        except Exception:
            bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=get_back_keyboard())
        return

    elif call.data == "btn_myid":
        bot.answer_callback_query(call.id)
        text = f"🪪 *YOUR USER ID:* `{user_id}`"
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=get_back_keyboard())
        except Exception:
            bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=get_back_keyboard())
        return

    elif call.data == "btn_help":
        bot.answer_callback_query(call.id)
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
        except Exception:
            bot.send_message(call.message.chat.id, get_help_text(user_id), parse_mode="Markdown", reply_markup=get_main_menu_keyboard(user_id))
        return

    elif call.data == "btn_list_users":
        if not is_admin(user_id):
            return
        bot.answer_callback_query(call.id)
        lines = []
        all_ids = sorted(set([int(x) for x in allowed_users.keys()] + list(get_all_admins())))
        for uid_int in all_ids[:40]:
            lines.append(f"▪️ `{uid_int}` — {get_user_expiry_text(uid_int)}")
        lst = "\n".join(lines) if lines else "No users."
        text = f"👥 *[AUTHORIZED USERS & ADMINS]*\n\n{lst}"
        try:
            bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id, text=text, parse_mode="Markdown", reply_markup=get_back_keyboard())
        except Exception:
            bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=get_back_keyboard())
        return

    try:
        bot.answer_callback_query(call.id, "Updated.")
    except Exception:
        pass

# ------------------------------------------------------------------------------
# 15. MAIN POLLING LOOP, AUTO-RECOVERY & SUPERVISOR START
# ------------------------------------------------------------------------------
if __name__ == "__main__":
    recover_persisted_bots()
    supervisor = threading.Thread(target=background_supervisor_loop, daemon=True)
    supervisor.start()
    logger.info(
        f"⚡️ Radualph Enterprise Host v22.0 online | Max Bots: {MAX_TOTAL_BOTS} | "
        f"User Limit: {MAX_BOTS_PER_USER} | Admin Limit: {MAX_BOTS_PER_ADMIN}"
    )
    while True:
        try:
            bot.infinity_polling(timeout=60, long_polling_timeout=60, skip_pending=False)
        except Exception as e:
            logger.error(f"Polling exception: {e}")
            time.sleep(3)
