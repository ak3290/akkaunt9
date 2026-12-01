# Telegram yordamchi v2 (ko'p akkauntli)

Admin (siz) ruxsat bergan odamlar botda "🔌 Userbot ulash" tugmasi orqali o'z akkauntini ulaydi.
Har kimning ma'lumoti alohida, sessiyalar shifrlangan (data/secret.key).

## Yangilash (v1 dan)
```bash
pkill -f bot.py
cd ~ && cp -r tgassistant tgassistant_backup
# yangi zipni oching va fayllarni ustiga yozing, so'ng:
cd ~/tgassistant
pip install --user -r requirements.txt
echo "ADMIN_ID=SIZNING_ID" >> .env
python3 bot.py        # sinab ko'rish
nohup python3 bot.py > bot.log 2>&1 &
```
Eski akkaunt va ma'lumotlar birinchi ishga tushishda avtomatik ko'chiriladi.

## Foydalanish
- Admin: 👑 Foydalanuvchilar -> ➕ Ruxsat berish (ID yuboring). Yoki begona odam botga /start bossa, sizga "Ruxsat berish" tugmali so'rov keladi.
- Ruxsat olgan odam o'z akkauntidan botni ochib, 🔌 Userbot ulash ni bosadi.
- Kodni raqamlar orasiga bo'shliq qo'yib yozing: `1 2 3 4 5`.
- "🔌 Uzish" sessiyani Telegramdan chiqaradi va hamma ma'lumotni o'chiradi.

## Xavfsizlik
- `data/` papkasi va `.env` ni hech kimga bermang.
- Faqat ishongan odamlarga ruxsat bering.
- Bot faqat akkaunt egasining o'zidan ulashga ruxsat beradi.
