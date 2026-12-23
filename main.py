"""
OLX.uz -> Telegram kanal (ijaraga kvartiralar). Bitta doimiy jarayon:
  1) har CHECK_MINUTES daqiqada OLX'ni tekshirib, yangi e'lonlarni kanalga joylaydi;
  2) /start va /status buyruqlariga javob beradi.

    python main.py         # ishga tushirish
    python main.py test    # OLX'ga bitta so'rov, Telegramga hech narsa yubormaydi
"""

import asyncio
import logging
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Railway volume ulangan bo'lsa, bu o'zgaruvchini o'zi beradi.
DATA_DIR = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or os.environ.get("DATA_DIR") or BASE_DIR
os.makedirs(DATA_DIR, exist_ok=True)
os.environ.setdefault("DB_FILE", os.path.join(DATA_DIR, "bot.db"))
os.environ.setdefault("COUNTER_FILE", os.path.join(DATA_DIR, "counter.txt"))

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                           LinkPreviewOptions, Message)

import database as db
import olx

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ijarabot")

BOT_TOKEN = olx.env("BOT_TOKEN")
CHANNEL_ID = olx.env("CHANNEL_ID")
ADMIN_ID = int(olx.env("ADMIN_ID", "0"))
CHECK_MINUTES = max(5, int(olx.env("CHECK_MINUTES", "15")))
MAX_SEND = int(olx.env("MAX_SEND", "5"))
TASHKENT = timezone(timedelta(hours=5))

state = {"last_ok": None, "sent": 0, "error": None}
dp = Dispatcher()


def now():
    return datetime.now(TASHKENT).strftime("%d.%m %H:%M")


def prepare_storage():
    counter = os.environ["COUNTER_FILE"]
    seed = os.path.join(BASE_DIR, "counter.txt")
    if not os.path.exists(counter) and os.path.exists(seed):
        shutil.copy(seed, counter)  # raqamlash eski joyidan davom etadi
    db.init_db()
    if os.environ.get("RAILWAY_ENVIRONMENT") and not os.environ.get("RAILWAY_VOLUME_MOUNT_PATH"):
        log.warning("Volume ulanmagan: har deploy'da baza o'chadi va e'lonlar takrorlanadi!")


def load_seen():
    seen = set()
    seed = os.path.join(BASE_DIR, "seen_ids.txt")
    if os.path.exists(seed):
        with open(seed, encoding="utf-8") as f:
            seen.update(line.strip() for line in f if line.strip())
    with db._conn() as c:
        seen.update(r["olx_id"] for r in c.execute("SELECT olx_id FROM offers"))
    return seen


async def notify_admin(bot, text):
    if ADMIN_ID:
        try:
            await bot.send_message(ADMIN_ID, text)
        except TelegramAPIError as e:
            log.warning("Adminga xabar bormadi: %s", e)


async def send_post(bot, caption, url, photo):
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔎 E'lonni OLX'da ochish", url=url)]])
    preview = LinkPreviewOptions(url=photo or url, prefer_large_media=True, show_above_text=True)
    for _ in range(3):
        try:
            await bot.send_message(CHANNEL_ID, caption, parse_mode="HTML",
                                   reply_markup=kb, link_preview_options=preview)
            return
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
    raise RuntimeError("Telegram limiti: xabar yuborilmadi")


async def run_cycle(bot, session, seen):
    sent = 0
    for item in await olx.fetch_offers(session):
        if sent >= MAX_SEND:
            break
        item_id, url = str(item.get("id") or ""), item.get("url")
        if not item_id or not url or item_id in seen:
            continue
        if not olx.is_valid(item, item_id):
            seen.add(item_id)
            continue
        price = olx.format_price(*olx.get_price(item))
        district = olx.get_location(item)[2]
        post_no = db.next_post_no()
        photos = olx.extract_photos(item)
        await send_post(bot, olx.build_caption(post_no, item, district, price),
                        url, photos[0] if photos else None)
        # Egasining telefon raqami yig'ilmaydi va saqlanmaydi.
        db.save_offer(post_no, item_id, item.get("title") or "", "", price,
                      ", ".join(x for x in ("Toshkent", district) if x))
        seen.add(item_id)
        sent += 1
        log.info("Yuborildi: #%s (OLX %s)", post_no, item_id)
        await asyncio.sleep(3)
    return sent


async def scraper_loop(bot):
    seen, blocked = load_seen(), 0
    async with aiohttp.ClientSession(trust_env=True) as session:
        while True:
            delay = CHECK_MINUTES * 60
            try:
                state["sent"] += await run_cycle(bot, session, seen)
                state.update(last_ok=now(), error=None)
                blocked = 0
            except olx.OlxBlocked as e:
                blocked += 1
                delay = min(3600 * 2 ** (blocked - 1), 86400)
                state["error"] = f"{now()} — {e}"
                log.error("%s. Keyingi urinish %d soatdan keyin.", e, delay // 3600)
                if blocked == 1:
                    await notify_admin(bot, f"⚠️ {e}: OLX bu serverga ruxsat bermayapti.")
            except Exception as e:
                state["error"] = f"{now()} — {type(e).__name__}: {e}"
                log.exception("Sikl xatosi")
            await asyncio.sleep(delay)


@dp.message(CommandStart(), F.chat.type == "private")
async def on_start(message: Message):
    await message.answer("Assalomu alaykum! Toshkentdagi ijara kvartiralar kanalimizda chiqadi.\n"
                         "Egasi bilan bog'lanish uchun e'lon ostidagi tugma orqali OLX'ga o'ting.")


@dp.message(Command("status"), F.chat.type == "private")
async def on_status(message: Message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        await message.answer(f"Sizning ID: {message.from_user.id}")
        return
    await message.answer(f"Oxirgi muvaffaqiyatli tekshiruv: {state['last_ok'] or 'hali yo‘q'}\n"
                         f"Ishga tushgandan beri yuborildi: {state['sent']}\n"
                         f"Xato: {state['error'] or 'yo‘q'}")


async def test():
    async with aiohttp.ClientSession(trust_env=True) as session:
        offers = await olx.fetch_offers(session)
    good = [o for o in offers if olx.is_valid(o, o.get("id"))]
    print(f"OLX ishlayapti: {len(offers)} e'lon, filtrdan o'tdi: {len(good)}")


async def main():
    missing = [n for n, v in (("BOT_TOKEN", BOT_TOKEN), ("CHANNEL_ID", CHANNEL_ID)) if not v]
    if missing:
        log.error("Railway > Variables bo'limida yo'q: %s", ", ".join(missing))
        try:
            await test()
        except Exception as e:
            log.error("OLX tekshiruvi: %s: %s", type(e).__name__, e)
        # O'zgaruvchi qo'shilganda Railway o'zi qayta deploy qiladi.
        await asyncio.Event().wait()
    prepare_storage()
    async with Bot(BOT_TOKEN) as bot:
        chat = await bot.get_chat(CHANNEL_ID)
        log.info("Kanal topildi: %s", chat.title)
        task = asyncio.create_task(scraper_loop(bot))
        try:
            await dp.start_polling(bot)
        finally:
            task.cancel()


if __name__ == "__main__":
    asyncio.run(test() if sys.argv[1:2] == ["test"] else main())
