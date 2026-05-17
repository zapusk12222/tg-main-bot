from __future__ import annotations

import asyncio
import csv
import html
import io
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
try:
    from aiogram.client.default import DefaultBotProperties
except Exception:  # aiogram < 3.7 fallback
    DefaultBotProperties = None
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)
from dotenv import load_dotenv

from username_engine import USERNAME_LENGTHS, find_available_usernames

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR / ".env.example")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
DB_PATH = os.getenv("DB_PATH", str(BASE_DIR / "bot.db"))


def parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for chunk in raw.replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            ids.add(int(chunk))
    return ids


ADMIN_IDS = parse_admin_ids(os.getenv("ADMIN_IDS", ""))

SEARCH_AMOUNT = int(os.getenv("SEARCH_AMOUNT", "20"))
SEARCH_MAX_ATTEMPTS = int(os.getenv("SEARCH_MAX_ATTEMPTS", "9000"))
SEARCH_CONCURRENCY = int(os.getenv("SEARCH_CONCURRENCY", "45"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "4.0"))
SEARCH_BATCH_PAUSE = float(os.getenv("SEARCH_BATCH_PAUSE", "0.02"))
REF_BONUS_DAYS = int(os.getenv("REF_BONUS_DAYS", "1"))
FREE_SEARCH_FOR_ADMINS = os.getenv("FREE_SEARCH_FOR_ADMINS", "1").strip() in {"1", "true", "True", "yes", "YES"}

PLANS = {
    "sub_1": {"days": 1, "stars": 10, "title": "1 день"},
    "sub_7": {"days": 7, "stars": 35, "title": "7 дней"},
    "sub_15": {"days": 15, "stars": 90, "title": "15 дней"},
    "sub_30": {"days": 30, "stars": 150, "title": "30 дней"},
}

router = Router()


class AdminStates(StatesGroup):
    find_user = State()
    grant_user = State()
    revoke_user = State()
    ban_user = State()
    broadcast = State()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def fmt_dt(value: Optional[str]) -> str:
    dt = parse_dt(value)
    if not dt:
        return "нет"
    return dt.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def is_admin(user_id: Optional[int]) -> bool:
    return bool(user_id and user_id in ADMIN_IDS)


def sub_active(sub_until: Optional[str]) -> bool:
    dt = parse_dt(sub_until)
    return bool(dt and dt > now_utc())


def ikb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, callback_data=data) for text, data in row]
            for row in rows
        ]
    )


def main_kb(user_id: Optional[int]) -> InlineKeyboardMarkup:
    rows = [
        [("🔎 Найти username", "search")],
        [("⭐ Тарифы", "plans"), ("👤 Профиль", "profile")],
        [("🎁 Рефералка", "ref"), ("ℹ️ Помощь", "help")],
    ]
    if is_admin(user_id):
        rows.append([("🛡 Админ-панель", "admin")])
    return ikb(rows)


def back_kb(user_id: Optional[int]) -> InlineKeyboardMarkup:
    rows = []
    if is_admin(user_id):
        rows.append([("🛡 Админ-панель", "admin")])
    rows.append([("⬅️ Главное меню", "menu")])
    return ikb(rows)


def lengths_kb() -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    row: list[tuple[str, str]] = []
    for length in USERNAME_LENGTHS:
        row.append((f"{length} символов", f"len:{length}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("⬅️ Главное меню", "menu")])
    return ikb(rows)


def plans_kb() -> InlineKeyboardMarkup:
    rows = [[(f"⭐ {plan['title']} — {plan['stars']} Stars", f"buy:{key}")] for key, plan in PLANS.items()]
    rows.append([("⬅️ Главное меню", "menu")])
    return ikb(rows)


def admin_kb() -> InlineKeyboardMarkup:
    return ikb([
        [("📊 Статистика", "admin:stats"), ("👥 Последние", "admin:recent")],
        [("🔍 Найти юзера", "admin:find"), ("🎁 Выдать доступ", "admin:grant")],
        [("🧹 Снять доступ", "admin:revoke"), ("🚫 Бан/разбан", "admin:ban")],
        [("📣 Рассылка", "admin:broadcast"), ("💳 Платежи", "admin:payments")],
        [("📤 CSV экспорт", "admin:export"), ("⚙️ Настройки", "admin:settings")],
        [("⬅️ Главное меню", "menu")],
    ])


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            referrer_id INTEGER,
            ref_count INTEGER DEFAULT 0,
            sub_until TEXT,
            is_banned INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            plan_key TEXT NOT NULL,
            stars INTEGER NOT NULL,
            days INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """)
        await db.commit()


async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
        return await cur.fetchone()


async def all_user_ids() -> list[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        rows = await (await db.execute("SELECT user_id FROM users WHERE is_banned=0")).fetchall()
    return [int(row[0]) for row in rows]


async def ensure_user_exists(db: aiosqlite.Connection, user_id: int) -> None:
    row = await (await db.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,))).fetchone()
    if not row:
        ts = now_utc().isoformat()
        await db.execute(
            "INSERT INTO users(user_id, username, first_name, created_at, updated_at) VALUES(?,?,?,?,?)",
            (user_id, None, None, ts, ts),
        )


async def add_subscription(db: aiosqlite.Connection, user_id: int, days: int) -> str:
    await ensure_user_exists(db, user_id)
    row = await (await db.execute("SELECT sub_until FROM users WHERE user_id=?", (user_id,))).fetchone()
    current = parse_dt(row[0]) if row and row[0] else None
    base = current if current and current > now_utc() else now_utc()
    until = base + timedelta(days=days)
    await db.execute(
        "UPDATE users SET sub_until=?, updated_at=? WHERE user_id=?",
        (until.isoformat(), now_utc().isoformat(), user_id),
    )
    return until.isoformat()


async def upsert_user(message: Message, referrer_id: Optional[int] = None) -> None:
    user = message.from_user
    if not user:
        return
    ts = now_utc().isoformat()
    valid_ref = referrer_id if referrer_id and referrer_id != user.id else None
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT user_id FROM users WHERE user_id=?", (user.id,))).fetchone()
        if row:
            await db.execute(
                "UPDATE users SET username=?, first_name=?, updated_at=? WHERE user_id=?",
                (user.username, user.first_name, ts, user.id),
            )
        else:
            await db.execute(
                "INSERT INTO users(user_id, username, first_name, referrer_id, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                (user.id, user.username, user.first_name, valid_ref, ts, ts),
            )
            if valid_ref:
                await ensure_user_exists(db, valid_ref)
                await db.execute("UPDATE users SET ref_count=COALESCE(ref_count,0)+1 WHERE user_id=?", (valid_ref,))
                if REF_BONUS_DAYS > 0:
                    await add_subscription(db, valid_ref, REF_BONUS_DAYS)
        await db.commit()


async def has_access(user_id: int) -> bool:
    if is_admin(user_id) and FREE_SEARCH_FOR_ADMINS:
        return True
    user = await get_user(user_id)
    return bool(user and not user["is_banned"] and sub_active(user["sub_until"]))


async def safe_edit(call: CallbackQuery, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None) -> None:
    if not call.message:
        return
    try:
        await call.message.edit_text(text, reply_markup=reply_markup, disable_web_page_preview=True)
    except TelegramBadRequest:
        await call.message.answer(text, reply_markup=reply_markup, disable_web_page_preview=True)


async def show_menu(target: Message | CallbackQuery) -> None:
    user = target.from_user
    admin_hint = "\n\n🛡 <i>Админ-панель доступна.</i>" if is_admin(user.id if user else None) else ""
    text = (
        "<b>✨ Username Finder Bot</b>\n\n"
        "Ищу свободные Telegram username и показываю готовые варианты.\n"
        "Выбери действие кнопками ниже 👇" + admin_hint
    )
    if isinstance(target, CallbackQuery):
        await safe_edit(target, text, main_kb(user.id if user else None))
    else:
        await target.answer(text, reply_markup=main_kb(user.id if user else None))


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    ref = None
    if command.args and command.args.strip().isdigit():
        ref = int(command.args.strip())
    await upsert_user(message, ref)
    await show_menu(message)


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    uid = message.from_user.id if message.from_user else "unknown"
    await message.answer(
        f"🆔 Твой Telegram ID:\n<code>{uid}</code>\n\n"
        "Чтобы открыть админ-панель, добавь этот ID в <code>ADMIN_IDS</code> в файле <code>.env</code> и перезапусти бота."
    )


@router.message(Command("menu"))
async def cmd_menu(message: Message) -> None:
    await upsert_user(message)
    await show_menu(message)


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    await upsert_user(message)
    uid = message.from_user.id if message.from_user else None
    if not is_admin(uid):
        return await message.answer(
            "⛔️ Нет доступа.\n\n"
            f"Твой ID: <code>{uid or 'unknown'}</code>\n"
            "Добавь его в <code>ADMIN_IDS</code> и перезапусти бота."
        )
    await message.answer("<b>🛡 Админ-панель</b>\nВыбери раздел:", reply_markup=admin_kb())


@router.callback_query(F.data == "menu")
async def cb_menu(call: CallbackQuery) -> None:
    await call.answer()
    await show_menu(call)


@router.callback_query(F.data == "help")
async def cb_help(call: CallbackQuery) -> None:
    await call.answer()
    await safe_edit(call, (
        "<b>ℹ️ Помощь</b>\n\n"
        "<b>Команды:</b>\n"
        "• /start — открыть меню\n"
        "• /menu — показать кнопки\n"
        "• /id — узнать Telegram ID\n"
        "• /admin — админ-панель\n\n"
        "Для поиска нужна подписка. Для админов бесплатный поиск включается параметром <code>FREE_SEARCH_FOR_ADMINS=1</code>."
    ), back_kb(call.from_user.id))


@router.callback_query(F.data == "profile")
async def cb_profile(call: CallbackQuery) -> None:
    await call.answer()
    user = await get_user(call.from_user.id)
    if not user:
        return await safe_edit(call, "Нажми /start, чтобы создать профиль.", back_kb(call.from_user.id))
    status = "активна ✅" if sub_active(user["sub_until"]) else "нет ❌"
    text = (
        "<b>👤 Профиль</b>\n\n"
        f"ID: <code>{user['user_id']}</code>\n"
        f"Username: @{html.escape(user['username'] or '-')}\n"
        f"Подписка: <b>{status}</b>\n"
        f"До: <b>{fmt_dt(user['sub_until'])}</b>\n"
        f"Рефералов: <b>{user['ref_count'] or 0}</b>\n"
        f"Бан: <b>{'да' if user['is_banned'] else 'нет'}</b>"
    )
    await safe_edit(call, text, back_kb(call.from_user.id))


@router.callback_query(F.data == "ref")
async def cb_ref(call: CallbackQuery) -> None:
    await call.answer()
    link = f"https://t.me/{BOT_USERNAME}?start={call.from_user.id}" if BOT_USERNAME else "Укажи BOT_USERNAME в .env"
    user = await get_user(call.from_user.id)
    await safe_edit(call, (
        "<b>🎁 Рефералка</b>\n\n"
        f"Бонус за нового пользователя: <b>+{REF_BONUS_DAYS} дн.</b> подписки.\n\n"
        f"Твоя ссылка:\n<code>{html.escape(link)}</code>\n\n"
        f"Приглашено: <b>{(user['ref_count'] if user else 0) or 0}</b>"
    ), back_kb(call.from_user.id))


@router.callback_query(F.data == "plans")
async def cb_plans(call: CallbackQuery) -> None:
    await call.answer()
    await safe_edit(call, "<b>⭐ Тарифы</b>\n\nВыбери подписку и оплати Telegram Stars:", plans_kb())


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(call: CallbackQuery, bot: Bot) -> None:
    await call.answer()
    key = call.data.split(":", 1)[1]
    plan = PLANS.get(key)
    if not plan:
        return await safe_edit(call, "Тариф не найден.", plans_kb())
    await bot.send_invoice(
        chat_id=call.from_user.id,
        title=f"Подписка {plan['title']}",
        description="Доступ к поиску свободных Telegram username",
        payload=key,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Подписка {plan['title']}", amount=int(plan["stars"]))],
    )


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery) -> None:
    await query.answer(ok=query.invoice_payload in PLANS)


@router.message(F.successful_payment)
async def successful_payment(message: Message) -> None:
    payment = message.successful_payment
    if not payment or not message.from_user:
        return
    plan = PLANS.get(payment.invoice_payload)
    if not plan:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await add_subscription(db, message.from_user.id, int(plan["days"]))
        await db.execute(
            "INSERT INTO payments(user_id, plan_key, stars, days, created_at) VALUES(?,?,?,?,?)",
            (message.from_user.id, payment.invoice_payload, int(plan["stars"]), int(plan["days"]), now_utc().isoformat()),
        )
        await db.commit()
    await message.answer(f"✅ Оплата прошла. Доступ продлён на <b>{plan['title']}</b>.", reply_markup=main_kb(message.from_user.id))


@router.callback_query(F.data == "search")
async def cb_search(call: CallbackQuery) -> None:
    await call.answer()
    user = await get_user(call.from_user.id)
    if user and user["is_banned"]:
        return await safe_edit(call, "🚫 Ты заблокирован.", back_kb(call.from_user.id))
    if not await has_access(call.from_user.id):
        return await safe_edit(call, "<b>🔒 Нужна подписка</b>\n\nОформи доступ через Telegram Stars.", plans_kb())
    await safe_edit(call, "<b>🔎 Поиск username</b>\n\nВыбери длину:", lengths_kb())


@router.callback_query(F.data.startswith("len:"))
async def cb_len(call: CallbackQuery) -> None:
    try:
        length = int(call.data.split(":", 1)[1])
    except Exception:
        return await call.answer("Некорректная длина", show_alert=True)
    if length not in USERNAME_LENGTHS:
        return await call.answer("Такой длины нет", show_alert=True)
    await call.answer("Ищу варианты…")
    if not await has_access(call.from_user.id):
        return await safe_edit(call, "<b>🔒 Нужна подписка</b>", plans_kb())
    await safe_edit(call, f"⏳ Ищу свободные username длиной <b>{length}</b>…")
    try:
        names = await find_available_usernames(
            length=length,
            amount=SEARCH_AMOUNT,
            max_attempts=SEARCH_MAX_ATTEMPTS,
            concurrency=SEARCH_CONCURRENCY,
            request_timeout=REQUEST_TIMEOUT,
            batch_pause=SEARCH_BATCH_PAUSE,
        )
    except Exception as exc:
        logging.exception("username search failed")
        return await safe_edit(call, f"⚠️ Ошибка поиска: <code>{html.escape(str(exc))}</code>", lengths_kb())
    if not names:
        return await safe_edit(call, "Не нашёл варианты. Попробуй другую длину.", lengths_kb())
    text = "<b>✅ Свободные варианты</b>\n\n" + "\n".join(f"<code>@{name}</code>" for name in names) + "\n\n⚠️ Перед регистрацией проверь username вручную."
    await safe_edit(call, text, ikb([
        [("🔁 Искать ещё", f"len:{length}"), ("🔎 Другая длина", "search")],
        [("⬅️ Главное меню", "menu")],
    ]))


@router.callback_query(F.data == "admin")
async def cb_admin(call: CallbackQuery) -> None:
    await call.answer()
    if not is_admin(call.from_user.id):
        return await safe_edit(call, "⛔️ Нет доступа. Узнай ID через /id и добавь его в ADMIN_IDS.", back_kb(call.from_user.id))
    await safe_edit(call, "<b>🛡 Админ-панель</b>\nВыбери раздел:", admin_kb())


@router.callback_query(F.data.startswith("admin:"))
async def cb_admin_action(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await call.answer()
    if not is_admin(call.from_user.id):
        return await safe_edit(call, "⛔️ Нет доступа.", back_kb(call.from_user.id))
    action = call.data.split(":", 1)[1]
    if action == "stats":
        async with aiosqlite.connect(DB_PATH) as db:
            total = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
            active = (await (await db.execute("SELECT COUNT(*) FROM users WHERE sub_until > ?", (now_utc().isoformat(),))).fetchone())[0]
            banned = (await (await db.execute("SELECT COUNT(*) FROM users WHERE is_banned=1")).fetchone())[0]
            refs = (await (await db.execute("SELECT COALESCE(SUM(ref_count),0) FROM users")).fetchone())[0]
            stars = (await (await db.execute("SELECT COALESCE(SUM(stars),0) FROM payments")).fetchone())[0]
        await safe_edit(call, f"<b>📊 Статистика</b>\n\nПользователей: <b>{total}</b>\nАктивных подписок: <b>{active}</b>\nЗабанено: <b>{banned}</b>\nРефералов: <b>{refs}</b>\nПолучено Stars: <b>{stars}</b>", admin_kb())
    elif action == "recent":
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute("SELECT * FROM users ORDER BY created_at DESC LIMIT 15")).fetchall()
        lines = ["<b>👥 Последние пользователи</b>\n"]
        lines += [f"<code>{u['user_id']}</code> · @{html.escape(u['username'] or '-')} · sub: {fmt_dt(u['sub_until'])} · ban: {'yes' if u['is_banned'] else 'no'}" for u in rows]
        await safe_edit(call, "\n".join(lines) if len(lines) > 1 else "Пользователей пока нет.", admin_kb())
    elif action == "find":
        await state.set_state(AdminStates.find_user)
        await safe_edit(call, "🔍 Отправь Telegram ID пользователя.", admin_kb())
    elif action == "grant":
        await state.set_state(AdminStates.grant_user)
        await safe_edit(call, "🎁 Отправь: <code>ID дни</code>\nПример: <code>123456789 30</code>", admin_kb())
    elif action == "revoke":
        await state.set_state(AdminStates.revoke_user)
        await safe_edit(call, "🧹 Отправь Telegram ID, у которого нужно снять подписку.", admin_kb())
    elif action == "ban":
        await state.set_state(AdminStates.ban_user)
        await safe_edit(call, "🚫 Отправь: <code>ID ban</code> или <code>ID unban</code>", admin_kb())
    elif action == "broadcast":
        await state.set_state(AdminStates.broadcast)
        await safe_edit(call, "📣 Отправь текст рассылки. HTML поддерживается.", admin_kb())
    elif action == "payments":
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute("SELECT * FROM payments ORDER BY created_at DESC LIMIT 10")).fetchall()
        lines = ["<b>💳 Последние платежи</b>\n"]
        lines += [f"<code>{p['user_id']}</code> · {p['stars']} ⭐ · {p['days']} дн · <code>{p['created_at']}</code>" for p in rows]
        await safe_edit(call, "\n".join(lines) if len(lines) > 1 else "Платежей пока нет.", admin_kb())
    elif action == "settings":
        await safe_edit(call, (
            "<b>⚙️ Настройки</b>\n\n"
            f"BOT_USERNAME: <code>{html.escape(BOT_USERNAME or 'не задан')}</code>\n"
            f"ADMIN_IDS: <code>{html.escape(', '.join(map(str, ADMIN_IDS)) or 'не заданы')}</code>\n"
            f"SEARCH_AMOUNT: <code>{SEARCH_AMOUNT}</code>\n"
            f"SEARCH_MAX_ATTEMPTS: <code>{SEARCH_MAX_ATTEMPTS}</code>\n"
            f"SEARCH_CONCURRENCY: <code>{SEARCH_CONCURRENCY}</code>\n"
            f"REQUEST_TIMEOUT: <code>{REQUEST_TIMEOUT}</code>\n"
            f"REF_BONUS_DAYS: <code>{REF_BONUS_DAYS}</code>\n"
            f"FREE_SEARCH_FOR_ADMINS: <code>{int(FREE_SEARCH_FOR_ADMINS)}</code>"
        ), admin_kb())
    elif action == "export":
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute("SELECT * FROM users ORDER BY created_at DESC")).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["user_id", "username", "first_name", "referrer_id", "ref_count", "sub_until", "is_banned", "created_at", "updated_at"])
        for user in rows:
            writer.writerow([user["user_id"], user["username"], user["first_name"], user["referrer_id"], user["ref_count"], user["sub_until"], user["is_banned"], user["created_at"], user["updated_at"]])
        await bot.send_document(call.from_user.id, BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename="users.csv"), caption="📤 Экспорт пользователей")
        await safe_edit(call, "✅ CSV отправлен файлом.", admin_kb())


@router.message(AdminStates.find_user)
async def admin_find(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id if message.from_user else None):
        return
    text = (message.text or "").strip()
    if not text.isdigit():
        return await message.answer("Нужен числовой ID.")
    await state.clear()
    user = await get_user(int(text))
    if not user:
        return await message.answer("Пользователь не найден.", reply_markup=admin_kb())
    await message.answer(
        "<b>👤 Пользователь</b>\n\n"
        f"ID: <code>{user['user_id']}</code>\nUsername: @{html.escape(user['username'] or '-')}\nИмя: {html.escape(user['first_name'] or '-')}\n"
        f"Реферер: <code>{user['referrer_id'] or '-'}</code>\nРефералов: <b>{user['ref_count'] or 0}</b>\n"
        f"Подписка до: <b>{fmt_dt(user['sub_until'])}</b>\nБан: <b>{'да' if user['is_banned'] else 'нет'}</b>\n"
        f"Создан: <code>{user['created_at']}</code>",
        reply_markup=admin_kb(),
    )


@router.message(AdminStates.grant_user)
async def admin_grant(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id if message.from_user else None):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return await message.answer("Формат: <code>ID дни</code>")
    await state.clear()
    user_id, days = int(parts[0]), int(parts[1])
    async with aiosqlite.connect(DB_PATH) as db:
        until = await add_subscription(db, user_id, days)
        await db.commit()
    await message.answer(f"✅ Выдано <b>{days}</b> дн.\nДо: <b>{fmt_dt(until)}</b>", reply_markup=admin_kb())


@router.message(AdminStates.revoke_user)
async def admin_revoke(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id if message.from_user else None):
        return
    text = (message.text or "").strip()
    if not text.isdigit():
        return await message.answer("Нужен числовой ID.")
    await state.clear()
    user_id = int(text)
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_user_exists(db, user_id)
        await db.execute("UPDATE users SET sub_until=NULL, updated_at=? WHERE user_id=?", (now_utc().isoformat(), user_id))
        await db.commit()
    await message.answer("✅ Подписка снята.", reply_markup=admin_kb())


@router.message(AdminStates.ban_user)
async def admin_ban(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id if message.from_user else None):
        return
    parts = (message.text or "").lower().split()
    if len(parts) != 2 or not parts[0].isdigit() or parts[1] not in {"ban", "unban"}:
        return await message.answer("Формат: <code>ID ban</code> или <code>ID unban</code>")
    await state.clear()
    user_id = int(parts[0])
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_user_exists(db, user_id)
        await db.execute("UPDATE users SET is_banned=?, updated_at=? WHERE user_id=?", (1 if parts[1] == "ban" else 0, now_utc().isoformat(), user_id))
        await db.commit()
    await message.answer("✅ Готово.", reply_markup=admin_kb())


@router.message(AdminStates.broadcast)
async def admin_broadcast(message: Message, state: FSMContext, bot: Bot) -> None:
    if not is_admin(message.from_user.id if message.from_user else None):
        return
    await state.clear()
    text = message.html_text or message.text or ""
    if not text.strip():
        return await message.answer("Пустую рассылку отправлять нельзя.", reply_markup=admin_kb())
    ok = 0
    failed = 0
    for uid in await all_user_ids():
        try:
            await bot.send_message(uid, text, disable_web_page_preview=True)
            ok += 1
            await asyncio.sleep(0.05)
        except (TelegramForbiddenError, TelegramBadRequest):
            failed += 1
    await message.answer(f"📣 Рассылка завершена.\nДоставлено: <b>{ok}</b>\nОшибок: <b>{failed}</b>", reply_markup=admin_kb())


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN or BOT_TOKEN == "123456:ABCDEF":
        raise RuntimeError("BOT_TOKEN is empty. Create .env and set BOT_TOKEN=your_token")
    await init_db()
    if DefaultBotProperties:
        bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    else:
        bot = Bot(BOT_TOKEN, parse_mode=ParseMode.HTML)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Bot started. Admin IDs: %s", sorted(ADMIN_IDS))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
