"""E'lonni bot orqali qabul qilish: rasm -> tuman -> xona -> narx -> izoh -> aloqa -> kanal.

Kanal adminlari yuborgan e'lon darhol chiqadi, boshqalarniki admin tasdig'idan keyin.
"""

import html
import json
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           InputMediaPhoto, Message)

import database as db
from olx import ADMIN_NAME, TELEGRAM_CONTACT, env

log = logging.getLogger("submit")
CHANNEL_ID = env("CHANNEL_ID")
MAX_PENDING = 3
DISTRICTS = ["Bektemir", "Chilonzor", "Mirobod", "Mirzo Ulug'bek", "Olmazor", "Sergeli",
             "Shayxontohur", "Uchtepa", "Yakkasaroy", "Yangihayot", "Yashnobod", "Yunusobod"]

router = Router()
router.message.filter(F.chat.type == "private")


class Form(StatesGroup):
    photos = State()
    district = State()
    rooms = State()
    price = State()
    desc = State()
    contact = State()
    confirm = State()


def init():
    with db._conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, data TEXT,
            status TEXT DEFAULT 'pending', created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows])


def parse_contact(text):
    """Telefon, @username yoki havola; mos kelmasa None."""
    text = text.strip()
    if re.fullmatch(r"@[A-Za-z]\w{3,31}", text) or re.fullmatch(r"https?://\S{4,300}", text):
        return text
    digits = re.sub(r"\D", "", text)
    if re.fullmatch(r"[\d\s()+-]+", text):
        if len(digits) == 9:
            return "+998" + digits
        if len(digits) == 12 and digits.startswith("998"):
            return "+" + digits
    return None


def build_post(d, post_no=None):
    e = html.escape
    tag = re.sub(r"\W", "", d["district"])
    lines = [f"🏠 <b>IJARAGA | {e(d['rooms'])} XONALI KVARTIRA</b>", f"#Kvartira_Ijara #{tag}", ""]
    if post_no:
        lines += [f"#{post_no}", ""]
    lines += [f"📍 {e(d['district'])} tumani", f"🛏 {e(d['rooms'])} xonali",
              f"💵 Narx: {e(d['price'])}"]
    if d.get("desc"):
        lines += ["", e(d["desc"])]
    lines += ["", f"📞 Aloqa: {e(d['contact'])}", "",
              f"🧑‍💻 Kanal admini: {e(ADMIN_NAME)} {e(TELEGRAM_CONTACT)}"]
    return "\n".join(lines)


async def send_ad(bot, chat_id, d, text):
    photos = d["photos"]
    if len(photos) == 1:
        await bot.send_photo(chat_id, photos[0], caption=text, parse_mode="HTML")
    else:
        await bot.send_media_group(chat_id, [
            InputMediaPhoto(media=p, caption=text if i == 0 else None,
                            parse_mode="HTML" if i == 0 else None)
            for i, p in enumerate(photos)])


async def admin_ids(bot):
    return [m.user.id for m in await bot.get_chat_administrators(CHANNEL_ID) if not m.user.is_bot]


async def publish(bot, sub_id, d):
    post_no = db.next_post_no()
    await send_ad(bot, CHANNEL_ID, d, build_post(d, post_no))
    db.save_offer(post_no, f"bot-{sub_id}", f"{d['rooms']} xonali", "", d["price"], d["district"])
    log.info("Kanalga joylandi: #%s", post_no)
    return post_no


def claim(sub_id, status, old="pending"):
    """Holatni bir marta o'zgartiradi: ikki admin birga bossa ham bitta post chiqadi."""
    with db._conn() as c:
        return c.execute("UPDATE submissions SET status=? WHERE id=? AND status=?",
                         (status, sub_id, old)).rowcount == 1


# ------------------------------------------------------------------ FORMA --

@router.message(CommandStart())
@router.message(Command("elon"))
async def start(m: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Form.photos)
    await state.update_data(photos=[])
    await m.answer("Kvartirangizni ijaraga e'lon qilamiz 🏠\n\n1/6. Rasmlarni yuboring (1–10 ta), "
                   "keyin «Tayyor»ni bosing.\n\nBekor qilish: /bekor",
                   reply_markup=kb([("✅ Tayyor", "photos_ok")]))


@router.message(Command("bekor"))
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Bekor qilindi. Yangi e'lon: /elon")


@router.message(Form.photos, F.photo)
async def got_photo(m: Message, state: FSMContext):
    photos = (await state.get_data())["photos"]
    if len(photos) < 10:
        photos.append(m.photo[-1].file_id)
        await state.update_data(photos=photos)


@router.callback_query(Form.photos, F.data == "photos_ok")
async def photos_ok(q: CallbackQuery, state: FSMContext):
    if not (await state.get_data())["photos"]:
        await q.answer("Avval kamida bitta rasm yuboring", show_alert=True)
        return
    await q.answer()
    await state.set_state(Form.district)
    rows = [[(n, f"d:{n}") for n in DISTRICTS[i:i + 2]] for i in range(0, len(DISTRICTS), 2)]
    await q.message.answer("2/6. Qaysi tuman?", reply_markup=kb(*rows))


@router.callback_query(Form.district, F.data.startswith("d:"))
async def got_district(q: CallbackQuery, state: FSMContext):
    await q.answer()
    await state.update_data(district=q.data[2:])
    await state.set_state(Form.rooms)
    await q.message.answer("3/6. Necha xona?",
                           reply_markup=kb([(x, f"r:{x}") for x in ("1", "2", "3", "4", "5+")]))


@router.callback_query(Form.rooms, F.data.startswith("r:"))
async def got_rooms(q: CallbackQuery, state: FSMContext):
    await q.answer()
    await state.update_data(rooms=q.data[2:])
    await state.set_state(Form.price)
    await q.message.answer("4/6. Oylik narxi? Masalan: 400$ yoki 5 000 000 so'm")


@router.message(Form.price, F.text)
async def got_price(m: Message, state: FSMContext):
    if not re.search(r"\d", m.text) or len(m.text) > 40:
        await m.answer("Narxni raqam bilan yozing. Masalan: 400$")
        return
    await state.update_data(price=m.text.strip())
    await state.set_state(Form.desc)
    await m.answer("5/6. Qisqa izoh: qavat, maydon, mebel, mo'ljal (500 belgigacha).",
                   reply_markup=kb([("O'tkazib yuborish", "no_desc")]))


async def ask_contact(m, state):
    await state.set_state(Form.contact)
    await m.answer("6/6. Aloqa uchun telefon, @username yoki e'lon havolasi?\nU kanalda hammaga ko'rinadi.")


@router.callback_query(Form.desc, F.data == "no_desc")
async def no_desc(q: CallbackQuery, state: FSMContext):
    await q.answer()
    await state.update_data(desc="")
    await ask_contact(q.message, state)


@router.message(Form.desc, F.text)
async def got_desc(m: Message, state: FSMContext):
    if len(m.text) > 500:
        await m.answer(f"Izoh uzun: {len(m.text)} belgi. 500 tagacha qisqartiring.")
        return
    await state.update_data(desc=m.text.strip())
    await ask_contact(m, state)


@router.message(Form.contact, F.text)
async def got_contact(m: Message, state: FSMContext):
    contact = parse_contact(m.text)
    if not contact:
        await m.answer("Tushunmadim. Masalan: +998901234567, @username yoki https://...")
        return
    d = await state.update_data(contact=contact)
    await state.set_state(Form.confirm)
    await send_ad(m.bot, m.chat.id, d, build_post(d))
    await m.answer("Shunday chiqadi. Yuborsangiz, bu e'lonni joylashga haqqingiz borligini "
                   "tasdiqlaysiz.", reply_markup=kb([("✅ Yuborish", "send"), ("❌ Bekor", "drop")]))


@router.callback_query(Form.confirm, F.data == "drop")
async def drop(q: CallbackQuery, state: FSMContext):
    await q.answer()
    await state.clear()
    await q.message.edit_text("Bekor qilindi. Yangi e'lon: /elon")


@router.callback_query(Form.confirm, F.data == "send")
async def send(q: CallbackQuery, state: FSMContext):
    await q.answer()
    d, user = await state.get_data(), q.from_user
    await state.clear()
    admins = await admin_ids(q.bot)
    with db._conn() as c:
        waiting = c.execute("SELECT COUNT(*) FROM submissions WHERE user_id=? AND status='pending'",
                            (user.id,)).fetchone()[0]
        if user.id not in admins and waiting >= MAX_PENDING:
            await q.message.edit_text("Avvalgi e'lonlaringiz tekshirilmoqda. Biroz kuting.")
            return
        sub_id = c.execute("INSERT INTO submissions (user_id, data) VALUES (?,?)",
                           (user.id, json.dumps(d, ensure_ascii=False))).lastrowid
    if user.id in admins:
        await approve(q.bot, sub_id, q.message)
        return
    reached = 0
    for admin in admins:
        try:
            await send_ad(q.bot, admin, d, build_post(d))
            await q.bot.send_message(admin, f"Yangi e'lon №{sub_id}, yuborgan: {user.full_name}",
                                     reply_markup=kb([("✅ Joylash", f"ok:{sub_id}"),
                                                      ("❌ Rad etish", f"no:{sub_id}")]))
            reached += 1
        except TelegramAPIError as e:
            log.warning("Admin %s ga bormadi (botga /start bosmagan bo'lishi mumkin): %s", admin, e)
    if not reached:
        log.error("E'lon №%s hech bir adminga yetmadi", sub_id)
    await q.message.edit_text("Rahmat! Admin tekshirgach, e'lon kanalga chiqadi.")


# ------------------------------------------------------------------ ADMIN --

async def approve(bot: Bot, sub_id, message):
    if not claim(sub_id, "approved"):
        await message.edit_text("Bu e'lon allaqachon ko'rib chiqilgan.")
        return None
    with db._conn() as c:
        row = c.execute("SELECT * FROM submissions WHERE id=?", (sub_id,)).fetchone()
    try:
        post_no = await publish(bot, sub_id, json.loads(row["data"]))
    except TelegramAPIError as e:
        claim(sub_id, "pending", "approved")
        log.error("Kanalga joylanmadi: %s", e)
        await message.answer(f"⚠️ Kanalga joylanmadi: {e}\nBot kanalda admin ekanini tekshiring.",
                             reply_markup=kb([("🔁 Qayta urinish", f"ok:{sub_id}")]))
        return None
    await message.edit_text(f"✅ Kanalga joylandi: #{post_no}\nYana e'lon: /elon")
    return row["user_id"]


@router.callback_query(StateFilter("*"), F.data.regexp(r"^(ok|no):\d+$"))
async def review(q: CallbackQuery):
    if q.from_user.id not in await admin_ids(q.bot):
        await q.answer("Faqat kanal admini uchun", show_alert=True)
        return
    await q.answer()
    action, sub_id = q.data.split(":")
    if action == "ok":
        user_id, text = await approve(q.bot, int(sub_id), q.message), "✅ E'loningiz kanalga chiqdi!"
    else:
        user_id, text = None, "❌ E'loningiz qabul qilinmadi."
        if claim(int(sub_id), "rejected"):
            with db._conn() as c:
                user_id = c.execute("SELECT user_id FROM submissions WHERE id=?",
                                    (int(sub_id),)).fetchone()[0]
        await q.message.edit_text(f"❌ Rad etilgan yoki ko'rib chiqilgan: №{sub_id}")
    if user_id and user_id != q.from_user.id:
        try:
            await q.bot.send_message(user_id, text)
        except TelegramAPIError:
            pass


@router.message(StateFilter(None))
async def fallback(m: Message):
    await m.answer("E'lon berish uchun /elon ni bosing.")


@router.message()
async def wrong_input(m: Message):
    await m.answer("Yuqoridagi savolga javob bering yoki tugmani bosing. Bekor qilish: /bekor")
