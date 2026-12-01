"""Bir marta ishga tushiring: Telegram akkauntga kirish (telefon raqam + kod)."""
import os
from dotenv import load_dotenv
from telethon.sync import TelegramClient

load_dotenv()
os.makedirs("data", exist_ok=True)
with TelegramClient("data/user", int(os.environ["API_ID"]), os.environ["API_HASH"]) as c:
    me = c.get_me()
    print(f"✅ Kirildi: {me.first_name} (ID {me.id}). Endi `python bot.py` ni ishga tushiring.")
