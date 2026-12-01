"""Telegram yordamchi v2: ko'p akkauntli userbot + boshqaruv boti."""
import asyncio
import html
import logging
import os
import random
import re
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import (CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, Message)
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from telethon import TelegramClient, events, utils
from telethon.errors import (FloodWaitError, PasswordHashInvalidError,
                             PhoneCodeExpiredError, PhoneCodeInvalidError,
                             PhoneNumberInvalidError,
                             SessionPasswordNeededError)
from telethon.sessions import StringSession
from telethon.tl.types import MessageMediaWebPage

load_dotenv()

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
MAX_ACCOUNTS = int(os.getenv("MAX_ACCOUNTS", "3"))
TZ = timezone(timedelta(hours=int(os.getenv("TZ_OFFSET", "5"))))
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "30"))
MAX_MEDIA_MB = int(os.getenv("MAX_MEDIA_MB", "20"))
REPLY_COOLDOWN_H = int(os.getenv("REPLY_COOLDOWN_H", "6"))

DATA = "data"
MEDIA = os.path.join(DATA, "media")
os.makedirs(MEDIA, exist_ok=True)
try:
    os.chmod(DATA, 0o700)
except OSError:
    pass

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("assistant")

# ------------------------------------------------------------ shifrlash
KEY_FILE = os.path.join(DATA, "secret.key")
if os.getenv("ENCRYPTION_KEY"):
    _key = os.environ["ENCRYPTION_KEY"].encode()
elif os.path.exists(KEY_FILE):
    _key = open(KEY_FILE, "rb").read()
else:
    _key = Fernet.generate_key()
    with open(KEY_FILE, "wb") as f:
        f.write(_key)
    os.chmod(KEY_FILE, 0o600)
fernet = Fernet(_key)


def enc(s):
    return fernet.encrypt(s.encode()).decode()


def dec(s):
    return fernet.decrypt(s.encode()).decode()


# ------------------------------------------------------------ baza
db = sqlite3.connect(os.path.join(DATA, "multi.db"), check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS allowed(user_id INTEGER PRIMARY KEY, name TEXT, added REAL);
CREATE TABLE IF NOT EXISTS accounts(uid INTEGER PRIMARY KEY, session TEXT, name TEXT, added REAL);
CREATE TABLE IF NOT EXISTS messages(
  uid INTEGER, chat_id INTEGER, msg_id INTEGER, chat_type TEXT, sender_id INTEGER,
  sender_name TEXT, chat_name TEXT, text TEXT, media_path TEXT,
  date REAL, deleted INTEGER DEFAULT 0,
  PRIMARY KEY(uid, chat_id, msg_id));
CREATE INDEX IF NOT EXISTS idx_msg ON messages(uid, msg_id);
CREATE TABLE IF NOT EXISTS tracked(uid INTEGER, user_id INTEGER, name TEXT, PRIMARY KEY(uid,user_id));
CREATE TABLE IF NOT EXISTS whitelist(uid INTEGER, user_id INTEGER, name TEXT, PRIMARY KEY(uid,user_id));
CREATE TABLE IF NOT EXISTS status_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, user_id INTEGER, status TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS replied(uid INTEGER, user_id INTEGER, ts REAL, PRIMARY KEY(uid,user_id));
CREATE TABLE IF NOT EXISTS settings(uid INTEGER, key TEXT, value TEXT, PRIMARY KEY(uid,key));
""")
db.commit()

DEFAULTS = {
    "ar_on": "0",
    "ar_text": "Hozir band, keyinroq javob beraman.",
    "ar_mode": "wl",
    "online_notify": "0",
    "save_groups": "0",
}


def q(sql, args=()):
    return db.execute(sql, args).fetchall()


def q1(sql, args=()):
    return db.execute(sql, args).fetchone()


def ex(sql, args=()):
    db.execute(sql, args)
    db.commit()


def get(uid, key):
    r = q1("SELECT value FROM settings WHERE uid=? AND key=?", (uid, key))
    return r["value"] if r else DEFAULTS[key]


def put(uid, key, value):
    ex("INSERT OR REPLACE INTO settings(uid,key,value) VALUES(?,?,?)",
       (uid, key, value))


def esc(s):
    return html.escape(str(s or ""))


def t(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%d.%m %H:%M:%S")


def short(s, n=3000):
    s = s or ""
    return s if len(s) <= n else s[:n] + "…"


def is_admin(u):
    return u == ADMIN_ID


def is_allowed(u):
    return is_admin(u) or q1("SELECT 1 FROM allowed WHERE user_id=?", (u,)) is not None


# ------------------------------------------------------------ holat
bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
gate = Router()      # ruxsatsizlar
router = Router()    # ruxsat berilganlar
dp.include_router(gate)
dp.include_router(router)

clients = {}         # uid -> TelegramClient
login = {}           # uid -> kirish jarayoni
pending = {}         # uid -> kutilayotgan matn turi
last_status = {}     # (uid, user_id) -> holat
requested = {}       # ruxsat so'raganlar: id -> ism


async def notify(uid, text, kb=None, media=None):
    try:
        await bot.send_message(uid, text, reply_markup=kb)
        if media and os.path.exists(media):
            await bot.send_document(uid, FSInputFile(media))
    except Exception as e:
        log.warning("notify xato (%s): %s", uid, e)


def user_kb(sid):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="👁 Kuzatuvga olish", callback_data=f"track:{sid}"),
        InlineKeyboardButton(text="🤖 Whitelist", callback_data=f"wl:{sid}"),
    ]])


# ------------------------------------------------------------ userbot
def attach(uid, client):
    media_dir = os.path.join(MEDIA, str(uid))
    os.makedirs(media_dir, exist_ok=True)

    async def on_new(event):
        try:
            if not (event.is_private or
                    (event.is_group and get(uid, "save_groups") == "1")):
                return
            sender = await event.get_sender()
            if sender is None or getattr(sender, "bot", False):
                return
            chat = await event.get_chat()
            m = event.message
            media_path = None
            if m.media and not isinstance(m.media, MessageMediaWebPage):
                size = m.file.size if m.file and m.file.size else 0
                if size <= MAX_MEDIA_MB * 1024 * 1024:
                    try:
                        media_path = await m.download_media(
                            file=os.path.join(media_dir, f"{event.chat_id}_{m.id}"))
                    except Exception as e:
                        log.warning("media yuklanmadi: %s", e)
            ex("INSERT OR REPLACE INTO messages(uid,chat_id,msg_id,chat_type,"
               "sender_id,sender_name,chat_name,text,media_path,date) "
               "VALUES(?,?,?,?,?,?,?,?,?,?)",
               (uid, event.chat_id, m.id,
                "private" if event.is_private else "group", sender.id,
                utils.get_display_name(sender), utils.get_display_name(chat),
                m.message or "", media_path, m.date.timestamp()))
            if event.is_private:
                await maybe_autoreply(uid, event, sender)
        except Exception:
            log.exception("on_new")

    async def on_deleted(event):
        try:
            for mid in event.deleted_ids:
                if event.chat_id:
                    row = q1("SELECT * FROM messages WHERE uid=? AND chat_id=? "
                             "AND msg_id=?", (uid, event.chat_id, mid))
                else:
                    row = q1("SELECT * FROM messages WHERE uid=? AND msg_id=? "
                             "ORDER BY date DESC", (uid, mid))
                if not row or row["deleted"]:
                    continue
                ex("UPDATE messages SET deleted=1 WHERE uid=? AND chat_id=? "
                   "AND msg_id=?", (uid, row["chat_id"], row["msg_id"]))
                body = esc(short(row["text"])) or "<i>(matnsiz / fayl)</i>"
                text = (
                    "🗑 <b>Xabar o'chirildi</b>\n"
                    f"👤 {esc(row['sender_name'])} (<code>{row['sender_id']}</code>)\n"
                    f"💬 Chat: {esc(row['chat_name'])}\n"
                    f"🕒 Yuborilgan: {t(row['date'])}\n"
                    f"🕒 O'chirilgan: {t(time.time())}\n\n📝 {body}")
                await notify(uid, text, user_kb(row["sender_id"]), row["media_path"])
        except Exception:
            log.exception("on_deleted")

    async def on_edited(event):
        try:
            row = q1("SELECT * FROM messages WHERE uid=? AND chat_id=? AND msg_id=?",
                     (uid, event.chat_id, event.id))
            if not row:
                return
            new = event.message.message or ""
            if new == (row["text"] or ""):
                return
            ex("UPDATE messages SET text=? WHERE uid=? AND chat_id=? AND msg_id=?",
               (new, uid, row["chat_id"], row["msg_id"]))
            old = esc(short(row["text"], 1700)) or "<i>(bo'sh)</i>"
            text = (
                "✏️ <b>Xabar tahrirlandi</b>\n"
                f"👤 {esc(row['sender_name'])} (<code>{row['sender_id']}</code>)\n"
                f"💬 Chat: {esc(row['chat_name'])}\n"
                f"🕒 {t(time.time())}\n\n"
                f"<b>Eski:</b> {old}\n\n<b>Yangi:</b> {esc(short(new, 1700))}")
            await notify(uid, text, user_kb(row["sender_id"]))
        except Exception:
            log.exception("on_edited")

    async def on_status(event):
        try:
            if event.online is None:
                return
            tid = event.user_id
            tr = q1("SELECT name FROM tracked WHERE uid=? AND user_id=?", (uid, tid))
            if not tr:
                return
            status = "online" if event.online else "offline"
            if last_status.get((uid, tid)) == status:
                return
            last_status[(uid, tid)] = status
            ex("INSERT INTO status_log(uid,user_id,status,ts) VALUES(?,?,?,?)",
               (uid, tid, status, time.time()))
            if get(uid, "online_notify") == "1":
                icon = "🟢 onlayn bo'ldi" if status == "online" else "🔴 oflayn bo'ldi"
                await notify(uid, f"{esc(tr['name'])} {icon} ({t(time.time())})")
        except Exception:
            log.exception("on_status")

    client.add_event_handler(on_new, events.NewMessage(incoming=True))
    client.add_event_handler(on_deleted, events.MessageDeleted())
    client.add_event_handler(on_edited, events.MessageEdited(incoming=True))
    client.add_event_handler(on_status, events.UserUpdate())


async def maybe_autoreply(uid, event, sender):
    if get(uid, "ar_on") != "1" or sender.id in (uid, 777000):
        return
    if get(uid, "ar_mode") == "wl" and not q1(
            "SELECT 1 FROM whitelist WHERE uid=? AND user_id=?", (uid, sender.id)):
        return
    r = q1("SELECT ts FROM replied WHERE uid=? AND user_id=?", (uid, sender.id))
    if r and time.time() - r["ts"] < REPLY_COOLDOWN_H * 3600:
        return
    await asyncio.sleep(random.uniform(2, 6))
    await event.respond(get(uid, "ar_text"))
    ex("INSERT OR REPLACE INTO replied(uid,user_id,ts) VALUES(?,?,?)",
       (uid, sender.id, time.time()))


async def start_account(uid, session_str):
    c = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await c.connect()
    if not await c.is_user_authorized():
        await c.disconnect()
        return False
    clients[uid] = c
    attach(uid, c)
    return True


async def remove_account(uid, logout=True):
    c = clients.pop(uid, None)
    if c:
        try:
            if logout:
                await c.log_out()
            else:
                await c.disconnect()
        except Exception:
            pass
    for tbl in ("accounts", "messages", "tracked", "whitelist",
                "status_log", "replied", "settings"):
        db.execute(f"DELETE FROM {tbl} WHERE uid=?", (uid,))
    db.commit()
    shutil.rmtree(os.path.join(MEDIA, str(uid)), ignore_errors=True)
    for k in [k for k in last_status if k[0] == uid]:
        del last_status[k]


async def resolve(uid, arg):
    arg = arg.strip()
    key = int(arg) if arg.lstrip("-").isdigit() else arg
    return await clients[uid].get_entity(key)


def report(uid, tid, days):
    since = time.time() - days * 86400
    rows = q("SELECT status,ts FROM status_log WHERE uid=? AND user_id=? "
             "AND ts>=? ORDER BY ts", (uid, tid, since))
    if not rows:
        return "Bu davrda ma'lumot yo'q."
    lines, total, start = [], 0, None
    for r in rows:
        if r["status"] == "online":
            if start is None:
                start = r["ts"]
        else:
            if start is not None:
                d = r["ts"] - start
                total += d
                lines.append(f"🟢 {t(start)} → 🔴 {t(r['ts'])} ({int(d // 60)} daq)")
                start = None
            else:
                lines.append(f"🔴 {t(r['ts'])} (chiqdi)")
    if start is not None:
        lines.append(f"🟢 {t(start)} → hozir onlayn")
    head = (f"Jami onlayn: <b>{int(total // 3600)} soat "
            f"{int(total % 3600 // 60)} daq</b>\n\n")
    return head + "\n".join(lines[-40:])


# ------------------------------------------------------------ menyular
def btn(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def back(data="home"):
    return InlineKeyboardMarkup(inline_keyboard=[[btn("⬅️ Orqaga", data)]])


def main_kb(uid):
    rows = []
    if uid not in clients:
        rows.append([btn("🔌 Userbot ulash", "connect")])
    else:
        ar = get(uid, "ar_on") == "1"
        mode = "hamma" if get(uid, "ar_mode") == "all" else "whitelist"
        on = lambda k: "✅" if get(uid, k) == "1" else "❌"
        rows += [
            [btn("🤖 Avto-javob: " + ("YONIQ ✅" if ar else "O'CHIQ ❌"), "ar_toggle")],
            [btn("✏️ Matn", "ar_text"), btn(f"🎯 Rejim: {mode}", "ar_mode")],
            [btn("👥 Whitelist", "wl_menu"), btn("🕒 Onlayn jurnali", "on_menu")],
            [btn("🔎 Qidiruv", "search"), btn("📊 Statistika", "stats")],
            [btn(f"🔔 Onlayn xabari {on('online_notify')}", "on_notify"),
             btn(f"👥 Guruhlar {on('save_groups')}", "grp_toggle")],
            [btn("🔌 Uzish va ma'lumotni o'chirish", "disconnect")],
        ]
    if is_admin(uid):
        rows.append([btn("👑 Foydalanuvchilar", "users")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_text(uid):
    s = "🏠 <b>Boshqaruv paneli</b>"
    if uid not in clients:
        s += "\n\nUserbot hali ulanmagan."
    return s


async def show(cb, text, kb):
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except Exception:
        pass


async def menu_wl(cb, uid):
    rows = q("SELECT * FROM whitelist WHERE uid=?", (uid,))
    kb = [[btn(f"❌ {r['name']}", f"wldel:{r['user_id']}")] for r in rows]
    kb += [[btn("➕ Qo'shish", "wl_add")], [btn("⬅️ Orqaga", "home")]]
    await show(cb, "👥 <b>Whitelist</b> (avto-javob beriladiganlar)\n"
                   "Tugmani bossangiz o'chiriladi.",
               InlineKeyboardMarkup(inline_keyboard=kb))


async def menu_online(cb, uid):
    rows = q("SELECT * FROM tracked WHERE uid=?", (uid,))
    kb = [[btn(f"🕒 {r['name']}", f"rep:{r['user_id']}")] for r in rows]
    kb += [[btn("➕ Kuzatuvga qo'shish", "tr_add")], [btn("⬅️ Orqaga", "home")]]
    await show(cb, "🕒 <b>Onlayn jurnali</b>\nOdamni tanlang:",
               InlineKeyboardMarkup(inline_keyboard=kb))


async def menu_users(cb):
    rows = q("SELECT * FROM allowed")
    kb = []
    for r in rows:
        dot = "🟢" if r["user_id"] in clients else "⚪"
        kb.append([btn(f"❌ {dot} {r['name']}", f"udel:{r['user_id']}")])
    kb += [[btn("➕ Ruxsat berish", "uadd")], [btn("⬅️ Orqaga", "home")]]
    await show(cb, f"👑 <b>Foydalanuvchilar</b>\nUlangan akkauntlar: "
                   f"{len(clients)}/{MAX_ACCOUNTS}\n🟢 ulangan, ⚪ ulanmagan.\n"
                   "Tugma bosilsa, foydalanuvchi va uning ma'lumotlari o'chadi.",
               InlineKeyboardMarkup(inline_keyboard=kb))


# ------------------------------------------------------------ ruxsatsizlar
gate.message.filter(lambda m: m.chat.type == "private" and m.from_user
                    and not is_allowed(m.from_user.id))
gate.callback_query.filter(lambda c: not is_allowed(c.from_user.id))


@gate.message()
async def not_allowed(m: Message):
    u = m.from_user
    await m.answer(f"⛔ Sizga hali ruxsat berilmagan.\nID: <code>{u.id}</code>\n"
                   "Admin ruxsat bergach, /start bosing.")
    if u.id not in requested:
        requested[u.id] = u.full_name
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            btn("✅ Ruxsat berish", f"allow:{u.id}"),
            btn("🚫 Rad etish", f"deny:{u.id}")]])
        await notify(ADMIN_ID, f"🔔 Ruxsat so'rovi:\n{esc(u.full_name)} "
                               f"(@{esc(u.username)})\nID: <code>{u.id}</code>", kb)


@gate.callback_query()
async def gate_cb(cb: CallbackQuery):
    await cb.answer("Ruxsat yo'q", show_alert=True)


# ------------------------------------------------------------ ruxsat berilganlar
router.message.filter(lambda m: m.chat.type == "private" and m.from_user
                      and is_allowed(m.from_user.id))
router.callback_query.filter(lambda c: is_allowed(c.from_user.id))


async def abort_login(uid):
    st = login.pop(uid, None)
    if st:
        try:
            await st["client"].disconnect()
        except Exception:
            pass


@router.message(Command("start", "menu"))
async def cmd_start(m: Message):
    uid = m.from_user.id
    pending.pop(uid, None)
    await m.answer(main_text(uid), reply_markup=main_kb(uid))


@router.message(Command("cancel"))
async def cmd_cancel(m: Message):
    uid = m.from_user.id
    pending.pop(uid, None)
    await abort_login(uid)
    await m.answer("Bekor qilindi.", reply_markup=main_kb(uid))


async def login_step(m: Message):
    uid = m.from_user.id
    st = login[uid]
    c = st["client"]
    text = m.text.strip()
    st["t"] = time.time()
    try:
        if st["step"] == "phone":
            phone = text.replace(" ", "")
            if not phone.startswith("+"):
                phone = "+" + phone
            sent = await c.send_code_request(phone)
            st.update(phone=phone, hash=sent.phone_code_hash, step="code")
            await m.answer(
                "📩 Telegramga kod keldi.\n\nKodni raqamlar orasiga <b>bo'shliq "
                "qo'yib</b> yozing, masalan: <code>1 2 3 4 5</code>\n"
                "(Aks holda Telegram xavfsizlik uchun kodni bekor qilishi mumkin.)\n"
                "Bekor qilish: /cancel")
        elif st["step"] == "code":
            code = re.sub(r"\D", "", text)
            try:
                await m.delete()
            except Exception:
                pass
            try:
                await c.sign_in(st["phone"], code, phone_code_hash=st["hash"])
            except SessionPasswordNeededError:
                st["step"] = "password"
                await m.answer("🔐 Akkauntda 2 bosqichli parol bor. Parolni yozing "
                               "(xabar darhol o'chiriladi):")
                return
            await finish_login(m)
        elif st["step"] == "password":
            try:
                await m.delete()
            except Exception:
                pass
            await c.sign_in(password=text)
            await finish_login(m)
    except PhoneNumberInvalidError:
        await m.answer("❌ Raqam noto'g'ri. Qayta yuboring (+998901234567):")
    except PhoneCodeInvalidError:
        await m.answer("❌ Kod noto'g'ri. Qayta yozing (raqamlar orasida bo'shliq bilan):")
    except PhoneCodeExpiredError:
        await abort_login(uid)
        await m.answer("⌛ Kod eskirdi. Qaytadan boshlang:", reply_markup=main_kb(uid))
    except PasswordHashInvalidError:
        await m.answer("❌ Parol noto'g'ri. Qayta yozing:")
    except FloodWaitError as e:
        await abort_login(uid)
        await m.answer(f"⏳ Telegram {e.seconds} soniya kutishni so'radi. Keyinroq urining.")
    except Exception:
        log.exception("login")
        await abort_login(uid)
        await m.answer("❌ Xatolik yuz berdi. Qaytadan urinib ko'ring.",
                       reply_markup=main_kb(uid))


async def finish_login(m: Message):
    uid = m.from_user.id
    st = login[uid]
    c = st["client"]
    me = await c.get_me()
    if me.id != uid:
        try:
            await c.log_out()
        except Exception:
            pass
        login.pop(uid, None)
        await m.answer("❌ Bu akkaunt boshqa odamniki. Botni <b>ulamoqchi bo'lgan "
                       "akkauntingizning o'zidan</b> oching.", reply_markup=main_kb(uid))
        return
    ex("INSERT OR REPLACE INTO accounts(uid,session,name,added) VALUES(?,?,?,?)",
       (uid, enc(c.session.save()), utils.get_display_name(me), time.time()))
    clients[uid] = c
    attach(uid, c)
    login.pop(uid, None)
    await m.answer("✅ <b>Ulandi!</b> Endi o'chirilgan/tahrirlangan xabarlar shu yerga "
                   "keladi.", reply_markup=main_kb(uid))


@router.message(F.text)
async def text_in(m: Message):
    uid = m.from_user.id
    text = m.text.strip()
    if uid in login:
        await login_step(m)
        return
    mode = pending.pop(uid, None)

    if mode == "allow" and is_admin(uid):
        if not text.lstrip("-").isdigit():
            await m.answer("❌ Faqat raqamli ID yuboring.")
            return
        await grant(int(text))
        await m.answer("✅ Ruxsat berildi.", reply_markup=main_kb(uid))
        return

    if uid not in clients:
        await m.answer(main_text(uid), reply_markup=main_kb(uid))
        return

    if mode == "ar_text":
        put(uid, "ar_text", text)
        await m.answer("✅ Avto-javob matni saqlandi.", reply_markup=main_kb(uid))
    elif mode in ("track", "wl"):
        try:
            ent = await resolve(uid, text)
            name = utils.get_display_name(ent)
            table = "tracked" if mode == "track" else "whitelist"
            ex(f"INSERT OR REPLACE INTO {table}(uid,user_id,name) VALUES(?,?,?)",
               (uid, ent.id, name))
            await m.answer(f"✅ Qo'shildi: {esc(name)}", reply_markup=main_kb(uid))
        except Exception:
            await m.answer("❌ Topilmadi. @username yoki ID yuboring "
                           "(odam bilan chatingiz bo'lishi kerak).")
    else:
        rows = q("SELECT * FROM messages WHERE uid=? AND text LIKE ? "
                 "ORDER BY date DESC LIMIT 10", (uid, f"%{text}%"))
        if not rows:
            await m.answer("Hech narsa topilmadi.")
            return
        out = [f"🔎 <b>Natija:</b> {esc(text)}\n"]
        for r in rows:
            mark = "🗑 " if r["deleted"] else ""
            out.append(f"{mark}<b>{esc(r['sender_name'])}</b> · {t(r['date'])}\n"
                       f"{esc(short(r['text'], 200))}\n")
        await m.answer("\n".join(out))


async def grant(user_id):
    name = requested.pop(user_id, None)
    if not name:
        try:
            name = (await bot.get_chat(user_id)).full_name
        except Exception:
            name = str(user_id)
    ex("INSERT OR REPLACE INTO allowed(user_id,name,added) VALUES(?,?,?)",
       (user_id, name, time.time()))
    await notify(user_id, "✅ Sizga ruxsat berildi. /start bosing.")


NEED_ACC = {"ar_toggle", "ar_mode", "on_notify", "grp_toggle", "ar_text", "search",
            "stats", "wl_menu", "wl_add", "on_menu", "tr_add"}


@router.callback_query()
async def on_cb(cb: CallbackQuery):
    uid = cb.from_user.id
    d = cb.data
    await cb.answer()

    if (d in NEED_ACC or d.split(":")[0] in
            ("wldel", "wl", "rep", "rp", "trdel", "track")) and uid not in clients:
        await cb.message.answer("Avval userbotni ulang: /start")
        return

    if d == "home":
        pending.pop(uid, None)
        await show(cb, main_text(uid), main_kb(uid))

    # ---- ulash / uzish
    elif d == "connect":
        if uid in clients:
            return
        if len(clients) >= MAX_ACCOUNTS:
            await cb.message.answer("❌ Serverda joy qolmadi. Adminga murojaat qiling.")
            return
        await abort_login(uid)
        c = TelegramClient(StringSession(), API_ID, API_HASH)
        await c.connect()
        login[uid] = {"client": c, "step": "phone", "t": time.time()}
        await cb.message.answer(
            "🔌 <b>Userbot ulash</b>\n\n"
            "Ulash orqali xabarlaringiz (o'chirilgan/tahrirlanganlari) shu serverda "
            "saqlanishiga rozilik bildirasiz. Sessiya shifrlangan holda saqlanadi, "
            "istalgan vaqtda «Uzish» bilan hammasi o'chadi.\n\n"
            "Botni ulamoqchi bo'lgan akkauntingizning <b>o'zidan</b> oching.\n\n"
            "📱 Telefon raqamingizni yozing (masalan: <code>+998901234567</code>).\n"
            "Bekor qilish: /cancel")
    elif d == "disconnect":
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            btn("✅ Ha, uzish", "disconnect_ok"), btn("Yo'q", "home")]])
        await show(cb, "⚠️ Userbot uziladi, sessiya Telegramdan chiqariladi va "
                       "saqlangan hamma ma'lumot o'chadi. Davom etasizmi?", kb)
    elif d == "disconnect_ok":
        await remove_account(uid)
        await show(cb, "✅ Uzildi va ma'lumotlar o'chirildi.", main_kb(uid))

    # ---- sozlamalar
    elif d == "ar_toggle":
        put(uid, "ar_on", "0" if get(uid, "ar_on") == "1" else "1")
        await show(cb, main_text(uid), main_kb(uid))
    elif d == "ar_mode":
        put(uid, "ar_mode", "wl" if get(uid, "ar_mode") == "all" else "all")
        await show(cb, main_text(uid), main_kb(uid))
    elif d == "on_notify":
        put(uid, "online_notify", "0" if get(uid, "online_notify") == "1" else "1")
        await show(cb, main_text(uid), main_kb(uid))
    elif d == "grp_toggle":
        put(uid, "save_groups", "0" if get(uid, "save_groups") == "1" else "1")
        await show(cb, main_text(uid), main_kb(uid))
    elif d == "ar_text":
        pending[uid] = "ar_text"
        await cb.message.answer(f"Hozirgi matn:\n<i>{esc(get(uid, 'ar_text'))}</i>\n\n"
                                "Yangi avto-javob matnini yozing:")
    elif d == "search":
        pending[uid] = "search"
        await cb.message.answer("Qidirmoqchi bo'lgan so'zni yozing "
                                "(botga oddiy matn yozsangiz ham qidiradi):")
    elif d == "stats":
        n = q1("SELECT COUNT(*) c FROM messages WHERE uid=?", (uid,))["c"]
        dl = q1("SELECT COUNT(*) c FROM messages WHERE uid=? AND deleted=1", (uid,))["c"]
        tr = q1("SELECT COUNT(*) c FROM tracked WHERE uid=?", (uid,))["c"]
        wl = q1("SELECT COUNT(*) c FROM whitelist WHERE uid=?", (uid,))["c"]
        await show(cb, f"📊 <b>Statistika</b>\n\nSaqlangan xabarlar: {n}\n"
                       f"O'chirilganlar: {dl}\nKuzatuvda: {tr}\nWhitelist: {wl}",
                   back())

    # ---- whitelist
    elif d == "wl_menu":
        await menu_wl(cb, uid)
    elif d == "wl_add":
        pending[uid] = "wl"
        await cb.message.answer("@username yoki ID yuboring:")
    elif d.startswith("wldel:"):
        ex("DELETE FROM whitelist WHERE uid=? AND user_id=?", (uid, int(d[6:])))
        await menu_wl(cb, uid)
    elif d.startswith("wl:"):
        sid = int(d[3:])
        r = q1("SELECT sender_name FROM messages WHERE uid=? AND sender_id=? LIMIT 1",
               (uid, sid))
        ex("INSERT OR REPLACE INTO whitelist(uid,user_id,name) VALUES(?,?,?)",
           (uid, sid, r["sender_name"] if r else str(sid)))
        await cb.message.answer("✅ Whitelist'ga qo'shildi.")

    # ---- onlayn jurnali
    elif d == "on_menu":
        await menu_online(cb, uid)
    elif d == "tr_add":
        pending[uid] = "track"
        await cb.message.answer("@username yoki ID yuboring:")
    elif d.startswith("rep:"):
        sid = d[4:]
        r = q1("SELECT name FROM tracked WHERE uid=? AND user_id=?", (uid, sid))
        kb = [[btn("Bugun", f"rp:{sid}:1"), btn("7 kun", f"rp:{sid}:7"),
               btn("30 kun", f"rp:{sid}:30")],
              [btn("🚫 Kuzatuvdan o'chirish", f"trdel:{sid}")],
              [btn("⬅️ Orqaga", "on_menu")]]
        await show(cb, f"<b>{esc(r['name']) if r else sid}</b> — davrni tanlang:",
                   InlineKeyboardMarkup(inline_keyboard=kb))
    elif d.startswith("rp:"):
        _, sid, days = d.split(":")
        await show(cb, report(uid, int(sid), int(days)), back(f"rep:{sid}"))
    elif d.startswith("trdel:"):
        ex("DELETE FROM tracked WHERE uid=? AND user_id=?", (uid, int(d[6:])))
        await menu_online(cb, uid)
    elif d.startswith("track:"):
        sid = int(d[6:])
        r = q1("SELECT sender_name FROM messages WHERE uid=? AND sender_id=? LIMIT 1",
               (uid, sid))
        ex("INSERT OR REPLACE INTO tracked(uid,user_id,name) VALUES(?,?,?)",
           (uid, sid, r["sender_name"] if r else str(sid)))
        await cb.message.answer("✅ Kuzatuvga olindi.")

    # ---- admin
    elif d == "users" and is_admin(uid):
        await menu_users(cb)
    elif d == "uadd" and is_admin(uid):
        pending[uid] = "allow"
        await cb.message.answer("Ruxsat beriladigan odamning Telegram ID raqamini "
                                "yuboring (u botga /start bosganda ID ko'rsatiladi):")
    elif d.startswith("allow:") and is_admin(uid):
        await grant(int(d[6:]))
        await show(cb, "✅ Ruxsat berildi.", main_kb(uid))
    elif d.startswith("deny:") and is_admin(uid):
        requested.pop(int(d[5:]), None)
        await show(cb, "🚫 Rad etildi.", main_kb(uid))
    elif d.startswith("udel:") and is_admin(uid):
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            btn("✅ Ha, o'chirish", f"udelok:{d[5:]}"), btn("Yo'q", "users")]])
        await show(cb, "⚠️ Foydalanuvchi, uning sessiyasi va hamma ma'lumoti "
                       "o'chiriladi. Davom etasizmi?", kb)
    elif d.startswith("udelok:") and is_admin(uid):
        target = int(d[7:])
        if target != ADMIN_ID:
            await remove_account(target)
            ex("DELETE FROM allowed WHERE user_id=?", (target,))
            await notify(target, "Sizning userbotingiz admin tomonidan o'chirildi.")
        await menu_users(cb)


# ------------------------------------------------------------ yordamchi jarayonlar
async def cleanup_loop():
    while True:
        try:
            limit = time.time() - RETENTION_DAYS * 86400
            for r in q("SELECT media_path FROM messages WHERE date<? "
                       "AND media_path IS NOT NULL", (limit,)):
                try:
                    os.remove(r["media_path"])
                except OSError:
                    pass
            ex("DELETE FROM messages WHERE date<?", (limit,))
            ex("DELETE FROM status_log WHERE ts<?", (time.time() - 90 * 86400,))
            for uid in [u for u, s in login.items() if time.time() - s["t"] > 600]:
                await abort_login(uid)
        except Exception:
            log.exception("cleanup")
        await asyncio.sleep(600)


async def migrate_old():
    """Eski (bitta akkauntli) versiyadan ma'lumotni ko'chirish."""
    old_sess = os.path.join(DATA, "user.session")
    old_db = os.path.join(DATA, "assistant.db")
    if not os.path.exists(old_sess) or q1("SELECT 1 FROM accounts LIMIT 1"):
        return
    c = TelegramClient(os.path.join(DATA, "user"), API_ID, API_HASH)
    await c.connect()
    if not await c.is_user_authorized():
        await c.disconnect()
        return
    me = await c.get_me()
    s = StringSession.save(c.session)
    await c.disconnect()
    uid = me.id
    ex("INSERT OR REPLACE INTO accounts(uid,session,name,added) VALUES(?,?,?,?)",
       (uid, enc(s), utils.get_display_name(me), time.time()))
    ex("INSERT OR IGNORE INTO allowed(user_id,name,added) VALUES(?,?,?)",
       (uid, utils.get_display_name(me), time.time()))
    if os.path.exists(old_db):
        try:
            db.execute("ATTACH DATABASE ? AS old", (old_db,))
            for sql in (
                "INSERT OR IGNORE INTO messages(uid,chat_id,msg_id,chat_type,sender_id,"
                "sender_name,chat_name,text,media_path,date,deleted) SELECT ?,chat_id,"
                "msg_id,chat_type,sender_id,sender_name,chat_name,text,media_path,date,"
                "deleted FROM old.messages",
                "INSERT OR IGNORE INTO tracked(uid,user_id,name) SELECT ?,user_id,name FROM old.tracked",
                "INSERT OR IGNORE INTO whitelist(uid,user_id,name) SELECT ?,user_id,name FROM old.whitelist",
                "INSERT OR IGNORE INTO settings(uid,key,value) SELECT ?,key,value FROM old.settings",
            ):
                db.execute(sql, (uid,))
            db.commit()
            db.execute("DETACH DATABASE old")
        except Exception:
            log.exception("migratsiya")
    log.info("Eski akkaunt ko'chirildi: %s", uid)


async def main():
    await migrate_old()
    for r in q("SELECT * FROM accounts"):
        uid = r["uid"]
        try:
            ok = await start_account(uid, dec(r["session"]))
        except Exception:
            log.exception("akkaunt ishga tushmadi: %s", uid)
            ok = False
        if ok:
            log.info("Ulandi: %s (%s)", r["name"], uid)
        else:
            await notify(uid, "⚠️ Sessiya tugagan yoki ulanmadi. /start bosib qayta ulang.")
            await remove_account(uid, logout=False)
    await notify(ADMIN_ID, f"✅ Yordamchi ishga tushdi. Ulangan akkauntlar: {len(clients)}. /start")
    await asyncio.gather(dp.start_polling(bot), cleanup_loop())


if __name__ == "__main__":
    asyncio.run(main())
