from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from dotenv import load_dotenv
from PlayerokAPI import Account, EventType, ItemDealDirection
from ui import register_ui

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
PLAYEROK_API_KEY = os.getenv("PLAYEROK_API_KEY", "").strip()
ADMIN_ID_RAW = os.getenv("TELEGRAM_ADMIN_ID", "").strip()
DB_PATH = os.getenv("DATABASE_PATH", "data/bot.sqlite3")

if not BOT_TOKEN:
    raise SystemExit("Не задан TELEGRAM_BOT_TOKEN в .env")
if not PLAYEROK_API_KEY:
    raise SystemExit("Не задан PLAYEROK_API_KEY в .env")
if not ADMIN_ID_RAW.isdigit():
    raise SystemExit("TELEGRAM_ADMIN_ID должен быть числовым Telegram user ID")
ADMIN_ID = int(ADMIN_ID_RAW)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("playerok_manager")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with closing(connect_db()) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reply_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL COLLATE NOCASE,
            response TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS stock (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'available'
                CHECK(state IN ('available', 'reserved', 'delivered')),
            reserved_for TEXT,
            created_at TEXT NOT NULL,
            delivered_at TEXT
        );
        CREATE INDEX IF NOT EXISTS stock_item_state_idx
            ON stock(item_id, state, id);
        CREATE TABLE IF NOT EXISTS processed_events (
            event_key TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS delivery_log (
            deal_id TEXT PRIMARY KEY,
            stock_id INTEGER NOT NULL,
            chat_id TEXT NOT NULL,
            sent_at TEXT NOT NULL
        );
        """)
        conn.commit()


def setting(key: str, default: str = "0") -> str:
    with closing(connect_db()) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with closing(connect_db()) as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        conn.commit()


def event_once(key: str) -> bool:
    with closing(connect_db()) as conn:
        try:
            conn.execute(
                "INSERT INTO processed_events(event_key,created_at) VALUES(?,?)",
                (key, now_iso()),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False


def enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


def safe_text(value: Any, limit: int = 700) -> str:
    text = "—" if value is None else str(value)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def admin_only(message: Message) -> bool:
    return bool(message.from_user and message.from_user.id == ADMIN_ID)


async def deny_unless_admin(message: Message) -> bool:
    if not admin_only(message):
        await message.answer("Доступ запрещён.")
        return False
    return True


def parse_command(text: str | None, count: int) -> list[str] | None:
    if not text:
        return None
    parts = text.split(maxsplit=count)
    return parts if len(parts) == count + 1 else None


async def notify(bot: Bot, text: str) -> None:
    try:
        await bot.send_message(ADMIN_ID, text)
    except Exception:
        log.exception("Не удалось отправить уведомление в Telegram")


def reserve_stock(item_id: str, deal_id: str) -> sqlite3.Row | None:
    """Atomically reserve one stock row; a deal can be delivered only once."""
    with closing(connect_db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM delivery_log WHERE deal_id=?", (deal_id,)).fetchone():
            conn.rollback()
            return None
        row = conn.execute(
            "SELECT id,payload FROM stock WHERE item_id=? AND state='available' "
            "ORDER BY id LIMIT 1",
            (item_id,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return None
        changed = conn.execute(
            "UPDATE stock SET state='reserved',reserved_for=? "
            "WHERE id=? AND state='available'",
            (deal_id, row["id"]),
        ).rowcount
        if changed != 1:
            conn.rollback()
            return None
        conn.commit()
        return row


def finalize_delivery(deal_id: str, stock_id: int, chat_id: str) -> None:
    with closing(connect_db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE stock SET state='delivered',delivered_at=? "
            "WHERE id=? AND state='reserved' AND reserved_for=?",
            (now_iso(), stock_id, deal_id),
        )
        conn.execute(
            "INSERT INTO delivery_log(deal_id,stock_id,chat_id,sent_at) VALUES(?,?,?,?)",
            (deal_id, stock_id, chat_id, now_iso()),
        )
        conn.commit()


async def deliver_paid_deal(acc: Account, deal: Any, *, automatic: bool) -> str:
    deal_id = str(getattr(deal, "id", "") or "")
    if not deal_id:
        return "У сделки отсутствует ID."
    if bool(getattr(deal, "is_purchase", False)):
        return f"Сделка {deal_id}: пропущена, это покупка, а не продажа."
    if enum_value(getattr(deal, "status", "" )).upper() != "PAID":
        return f"Сделка {deal_id}: статус не PAID, выдача не выполнена."
    item = getattr(deal, "item", None)
    item_id = str(getattr(item, "id", "") or "")
    chat_id = str(getattr(deal, "chat_id", "") or "")
    if not item_id or not chat_id:
        return f"Сделка {deal_id}: нет ID товара или чата."
    row = reserve_stock(item_id, deal_id)
    if row is None:
        with closing(connect_db()) as conn:
            already = conn.execute(
                "SELECT 1 FROM delivery_log WHERE deal_id=?", (deal_id,)
            ).fetchone()
            reserved = conn.execute(
                "SELECT 1 FROM stock WHERE reserved_for=? AND state='reserved'",
                (deal_id,),
            ).fetchone()
        if already:
            return f"Сделка {deal_id}: товар уже выдавался, повтор заблокирован."
        if reserved:
            return f"Сделка {deal_id}: товар уже в резерве после неоднозначной отправки. Проверь чат вручную."
        return f"Сделка {deal_id}: нет доступного товара на складе для ITEM_ID {item_id}."

    try:
        await acc.chats.send(chat_id, row["payload"])
    except Exception:
        # Do not release stock after an uncertain network result: it may have been sent.
        log.exception("Delivery failed or outcome is uncertain for deal %s", deal_id)
        return (
            f"Сделка {deal_id}: ошибка/неопределённый результат отправки. "
            "Товар оставлен в резерве; проверь чат Playerok вручную."
        )

    finalize_delivery(deal_id, row["id"], chat_id)
    prefix = "Автовыдача" if automatic else "Ручная выдача"
    return f"{prefix}: товар отправлен по сделке {deal_id}. Статус сделки не менялся."


async def main() -> None:
    init_db()
    bot = Bot(BOT_TOKEN)
    dp = Dispatcher()
    register_ui(dp, {
    "ADMIN_ID": ADMIN_ID,
    "admin_only": admin_only,
    "connect_db": connect_db,
    "setting": setting,
    "set_setting": set_setting,
    "safe_text": safe_text,
    "enum_value": enum_value,
    "now_iso": now_iso,
    "deliver_paid_deal": deliver_paid_deal,
    "ItemDealDirection": ItemDealDirection,
})

    @dp.message(CommandStart())
    async def start(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        await message.answer(
            "Playerok Manager v2\n\n"
            "/status — подключение и профиль\n"
            "/orders — последние продажи\n"
            "/chats — последние чаты\n"
            "/reply CHAT_ID текст — ответ покупателю\n\n"
            "АВТОМАТИЗАЦИЯ\n"
            "/autodelivery on|off — автовыдача из склада\n"
            "/autoreply on|off — автоответчик по правилам\n"
            "/rule_add слово|ответ — добавить правило\n"
            "/rule_list — список правил\n"
            "/rule_del ID — удалить правило\n\n"
            "СКЛАД\n"
            "/addstock ITEM_ID текст — добавить единицу\n"
            "/stock — остатки\n"
            "/deliver DEAL_ID — ручная выдача\n\n"
            "ОБЪЯВЛЕНИЯ\n"
            "/item ID — посмотреть объявление\n"
            "/item_edit ID JSON — изменить поля объявления\n"
            "/item_pause ID — снять с продажи\n"
            "/item_resume ID — вернуть в продажу\n"
            "/item_delete ID — удалить объявление (необратимо)\n"
            "/item_create CATEGORY_ID | PRICE | NAME | DESCRIPTION — создать и опубликовать\n"
            "/help — подробная справка\n\n"
            "Все опасные действия доступны только администратору."
        )

    @dp.message(Command("help"))
    async def help_command(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        await message.answer(
            "Автовыдача:\n"
            "1) Добавь цифровой секрет через /addstock ITEM_ID текст.\n"
            "2) Включи /autodelivery on.\n"
            "3) При событии PAID бот проверит, что сделка — продажа, "
            "и выдаст одну единицу для соответствующего ITEM_ID.\n"
            "4) Если отправка завершилась неопределённой ошибкой, товар останется в резерве.\n\n"
            "Автоответчик:\n"
            "/rule_add цена|Цена указана в объявлении.\n"
            "/autoreply on\n"
            "Отвечает только на совпавшие ключевые слова, не генерирует факты и не пишет сам себе.\n\n"
            "Объявления:\n"
            "/item ID — карточка объявления.\n"
            "/item_edit ID {\"price\":1200,\"description\":\"Новое описание\"}\n"
            "/item_pause ID и /item_resume ID.\n"
            "/item_delete ID — необратимое удаление.\n"
            "/item_create CATEGORY_ID | PRICE | NAME | DESCRIPTION — простое объявление.\n"
            "Для категорий с обязательными полями, способом получения, количественным "
            "остатком или изображениями сначала настрой категорию через веб-сайт: "
            "универсальный мастер таких полей в этой версии не подставляет.\n\n"
            "Важно: библиотека PlayerokAPI неофициальная; изменения API площадки могут "
            "потребовать обновления."
        )

    @dp.message(Command("status"))
    async def status(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        try:
            me = await acc.get_me()
            balance = me.balance
            await message.answer(
                f"Подключение успешно\nАккаунт: {safe_text(me.username)}\n"
                f"ID: {safe_text(me.id)}\n"
                f"Баланс: {safe_text(getattr(balance, 'available', None))}\n"
                f"Автовыдача: {'ВКЛ' if setting('autodelivery') == '1' else 'ВЫКЛ'}\n"
                f"Автоответчик: {'ВКЛ' if setting('autoreply') == '1' else 'ВЫКЛ'}"
            )
        except Exception:
            log.exception("Profile request failed")
            await message.answer("Не удалось получить профиль. Проверь ключ и журнал сервера.")

    @dp.message(Command("orders"))
    async def orders(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        try:
            page = await acc.deals.search(
                filter={"direction": ItemDealDirection.OUT.value, "status": ["PAID", "SENT"]},
                first=15,
            )
            lines = [
                f"• {safe_text(d.id, 30)} | {safe_text(enum_value(d.status), 16)} | "
                f"{safe_text(d.item.name if d.item else '—', 55)}"
                for d in page
            ]
            await message.answer("Последние продажи:\n" + ("\n".join(lines) if lines else "Нет сделок."))
        except Exception:
            log.exception("Deals search failed")
            await message.answer("Не удалось загрузить продажи. Подробности в журнале.")

    @dp.message(Command("chats"))
    async def chats(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        try:
            page = await acc.chats.search(first=10)
            lines = []
            for chat in page:
                last = chat.last_message.text if chat.last_message else "—"
                lines.append(
                    f"• CHAT_ID: {chat.id}\n"
                    f"  Непрочитано: {chat.unread_messages_counter}\n"
                    f"  Последнее: {safe_text(last, 180)}"
                )
            await message.answer("Последние чаты:\n" + ("\n".join(lines) if lines else "Чатов нет."))
        except Exception:
            log.exception("Chats search failed")
            await message.answer("Не удалось загрузить чаты. Подробности в журнале.")

    @dp.message(Command("reply"))
    async def reply(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 2)
        if not parts:
            await message.answer("Формат: /reply CHAT_ID текст")
            return
        try:
            await acc.chats.send(parts[1], parts[2])
            await message.answer("Сообщение отправлено.")
        except Exception:
            log.exception("Manual reply failed")
            await message.answer("Не удалось отправить сообщение. Проверь CHAT_ID и журнал.")

    @dp.message(Command("autodelivery"))
    async def autodelivery(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts or parts[1].lower() not in {"on", "off"}:
            await message.answer("Формат: /autodelivery on или /autodelivery off")
            return
        set_setting("autodelivery", "1" if parts[1].lower() == "on" else "0")
        await message.answer(f"Автовыдача {'включена' if parts[1].lower() == 'on' else 'выключена'}.")

    @dp.message(Command("autoreply"))
    async def autoreply(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts or parts[1].lower() not in {"on", "off"}:
            await message.answer("Формат: /autoreply on или /autoreply off")
            return
        set_setting("autoreply", "1" if parts[1].lower() == "on" else "0")
        await message.answer(f"Автоответчик {'включён' if parts[1].lower() == 'on' else 'выключен'}.")

    @dp.message(Command("rule_add"))
    async def rule_add(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts or "|" not in parts[1]:
            await message.answer("Формат: /rule_add ключевое слово|ответ")
            return
        keyword, response = (x.strip() for x in parts[1].split("|", 1))
        if not keyword or not response or len(keyword) > 100 or len(response) > 1500:
            await message.answer("Ключевое слово или ответ пустой/слишком длинный.")
            return
        with closing(connect_db()) as conn:
            cur = conn.execute(
                "INSERT INTO reply_rules(keyword,response) VALUES(?,?)",
                (keyword, response),
            )
            conn.commit()
            rule_id = cur.lastrowid
        await message.answer(f"Правило #{rule_id} добавлено.")

    @dp.message(Command("rule_list"))
    async def rule_list(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        with closing(connect_db()) as conn:
            rows = conn.execute(
                "SELECT id,keyword,response,enabled FROM reply_rules ORDER BY id"
            ).fetchall()
        if not rows:
            await message.answer("Правил пока нет.")
            return
        await message.answer("\n".join(
            f"#{r['id']} [{ 'ВКЛ' if r['enabled'] else 'ВЫКЛ' }] "
            f"{r['keyword']} → {safe_text(r['response'], 120)}"
            for r in rows
        ))

    @dp.message(Command("rule_del"))
    async def rule_del(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts or not parts[1].isdigit():
            await message.answer("Формат: /rule_del ID")
            return
        with closing(connect_db()) as conn:
            cur = conn.execute("DELETE FROM reply_rules WHERE id=?", (int(parts[1]),))
            conn.commit()
        await message.answer("Правило удалено." if cur.rowcount else "Правило не найдено.")

    @dp.message(Command("addstock"))
    async def add_stock(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 2)
        if not parts or not parts[1].strip() or not parts[2].strip():
            await message.answer("Формат: /addstock ITEM_ID текст выдачи")
            return
        with closing(connect_db()) as conn:
            conn.execute(
                "INSERT INTO stock(item_id,payload,created_at) VALUES(?,?,?)",
                (parts[1].strip(), parts[2].strip(), now_iso()),
            )
            conn.commit()
            amount = conn.execute(
                "SELECT COUNT(*) FROM stock WHERE item_id=? AND state='available'",
                (parts[1].strip(),),
            ).fetchone()[0]
        await message.answer(f"Добавлено. Доступно для товара {parts[1]}: {amount} шт.")

    @dp.message(Command("stock"))
    async def stock(message: Message) -> None:
        if not await deny_unless_admin(message):
            return
        with closing(connect_db()) as conn:
            rows = conn.execute(
                "SELECT item_id,COUNT(*) amount FROM stock "
                "WHERE state='available' GROUP BY item_id ORDER BY item_id"
            ).fetchall()
            reserved = conn.execute(
                "SELECT COUNT(*) FROM stock WHERE state='reserved'"
            ).fetchone()[0]
        lines = [f"• {r['item_id']}: {r['amount']} шт." for r in rows]
        await message.answer(
            "Склад:\n" + ("\n".join(lines) if lines else "Доступных товаров нет.") +
            f"\nВ резерве: {reserved}"
        )

    @dp.message(Command("deliver"))
    async def manual_deliver(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts:
            await message.answer("Формат: /deliver DEAL_ID")
            return
        try:
            deal = await acc.deals.get(parts[1])
            result = await deliver_paid_deal(acc, deal, automatic=False)
            await message.answer(result)
        except Exception:
            log.exception("Manual delivery failed")
            await message.answer("Не удалось обработать сделку. Проверь её и журнал.")

    @dp.message(Command("item"))
    async def item_info(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts:
            await message.answer("Формат: /item ITEM_ID")
            return
        try:
            item = await acc.items.get(item_id=parts[1])
            await message.answer(
                f"Объявление\nID: {item.id}\nНазвание: {safe_text(item.name)}\n"
                f"Цена: {safe_text(item.price)}\nСтатус: {safe_text(enum_value(item.status))}\n"
                f"Моё: {bool(item.is_mine)}\nСсылка: {safe_text(item.url)}\n"
                f"Описание: {safe_text(item.description, 1500)}\n"
                f"Снять можно: {bool(item.pause_available)}\n"
                f"Вернуть можно: {bool(item.republish_available)}"
            )
        except Exception:
            log.exception("Item lookup failed")
            await message.answer("Не удалось получить объявление. Проверь ID.")

    @dp.message(Command("item_edit"))
    async def item_edit(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 2)
        if not parts:
            await message.answer('Формат: /item_edit ITEM_ID {"price":1200,"description":"Текст"}')
            return
        try:
            changes = json.loads(parts[2])
            if not isinstance(changes, dict) or not changes:
                raise ValueError("JSON должен быть непустым объектом.")
            allowed = {"name", "description", "price", "keepInSale"}
            unknown = set(changes) - allowed
            if unknown:
                raise ValueError("Неподдерживаемые поля: " + ", ".join(sorted(unknown)))
            if "price" in changes and (isinstance(changes["price"], bool) or not isinstance(changes["price"], (int, float)) or changes["price"] <= 0):
                raise ValueError("Цена должна быть положительным числом.")
            item = await acc.items.get(item_id=parts[1])
            if not item.is_mine:
                await message.answer("Отказ: это объявление не принадлежит твоему аккаунту.")
                return
            await acc.items.update(item.id, changes)
            await message.answer("Объявление обновлено.")
        except (json.JSONDecodeError, ValueError) as exc:
            await message.answer(f"Ошибка данных: {exc}")
        except Exception:
            log.exception("Item update failed")
            await message.answer("Не удалось изменить объявление. Проверь ID, поля и журнал.")

    @dp.message(Command("item_pause"))
    async def item_pause(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts:
            await message.answer("Формат: /item_pause ITEM_ID")
            return
        try:
            item = await acc.items.get(item_id=parts[1])
            if not item.is_mine or not item.pause_available:
                await message.answer("Нельзя снять это объявление: проверь владельца и доступность действия.")
                return
            await acc.items.discontinue(item.id)
            await message.answer("Объявление снято с продажи.")
        except Exception:
            log.exception("Item discontinue failed")
            await message.answer("Не удалось снять объявление. Проверь ID и журнал.")

    @dp.message(Command("item_resume"))
    async def item_resume(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts:
            await message.answer("Формат: /item_resume ITEM_ID")
            return
        try:
            item = await acc.items.get(item_id=parts[1])
            if not item.is_mine or not item.republish_available:
                await message.answer("Нельзя вернуть это объявление: проверь владельца и доступность действия.")
                return
            await acc.items.republish(item.id)
            await message.answer("Объявление возвращено в продажу.")
        except Exception:
            log.exception("Item republish failed")
            await message.answer("Не удалось вернуть объявление. Проверь ID и журнал.")

    @dp.message(Command("item_delete"))
    async def item_delete(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts:
            await message.answer("Формат: /item_delete ITEM_ID")
            return
        try:
            item = await acc.items.get(item_id=parts[1])
            if not item.is_mine:
                await message.answer("Отказ: объявление не принадлежит твоему аккаунту.")
                return
            await acc.items.remove(item.id)
            await message.answer("Объявление удалено. Восстановить его через API нельзя.")
        except Exception:
            log.exception("Item removal failed")
            await message.answer("Не удалось удалить объявление. Проверь ID и журнал.")

    @dp.message(Command("item_create"))
    async def item_create(message: Message, acc: Account) -> None:
        if not await deny_unless_admin(message):
            return
        parts = parse_command(message.text, 1)
        if not parts:
            await message.answer(
                "Формат: /item_create CATEGORY_ID | PRICE | NAME | DESCRIPTION\n"
                "Создаёт простой черновик и публикует его на бесплатном тарифе."
            )
            return
        fields = [x.strip() for x in parts[1].split("|", 3)]
        if len(fields) != 4 or not fields[0] or not fields[1].isdigit() or not fields[2] or not fields[3]:
            await message.answer("Неверный формат. Нужны CATEGORY_ID | целая цена | NAME | DESCRIPTION.")
            return
        try:
            category_id, price, name, description = fields
            if int(price) <= 0:
                await message.answer("Цена должна быть больше нуля.")
                return
            category = await acc.games.get_category(category_id=category_id)
            item = await acc.items.create(
                game_category_id=category.id,
                name=name,
                description=description,
                price=int(price),
            )
            await acc.items.publish(item.id)
            await message.answer(
                f"Объявление создано и отправлено на публикацию.\n"
                f"ID: {item.id}\nНазвание: {safe_text(item.name)}\n"
                f"Проверь модерацию на Playerok."
            )
        except Exception:
            log.exception("Item create/publish failed")
            await message.answer(
                "Не удалось создать/опубликовать объявление. Возможно, категория требует "
                "способ получения, обязательные поля или соглашения. Подробности в журнале."
            )

    async def handle_playerok_events(acc: Account) -> None:
        me = await acc.get_me()
        listener = acc.listener(
            events=[
                EventType.NEW_DEAL,
                EventType.DEAL_UPDATED,
                EventType.NEW_MESSAGE,
                EventType.ITEM_CREATED,
                EventType.ITEM_UPDATED,
                EventType.ITEM_REMOVED,
            ]
        )

        @listener.on(EventType.NEW_DEAL, EventType.DEAL_UPDATED)
        async def on_deal(event: Any) -> None:
            deal = getattr(event, "deal", None)
            if deal is None:
                return
            deal_id = str(getattr(deal, "id", "") or "")
            status = enum_value(getattr(deal, "status", ""))
            if not deal_id:
                return
            # Notify once per observed status transition.
            if event_once(f"deal:{deal_id}:{status}"):
                item = getattr(deal, "item", None)
                buyer = getattr(deal, "buyer", None)
                await notify(
                    bot,
                    f"Сделка Playerok\nID: {deal_id}\n"
                    f"Товар: {safe_text(getattr(item, 'name', None))}\n"
                    f"Покупатель: {safe_text(getattr(buyer, 'username', None))}\n"
                    f"Статус: {status}\n"
                    f"Чат: {safe_text(getattr(deal, 'chat_id', None))}"
                )
            if setting("autodelivery") == "1" and status == "PAID":
                result = await deliver_paid_deal(acc, deal, automatic=True)
                await notify(bot, result)

        @listener.on(EventType.NEW_MESSAGE)
        async def on_new_message(event: Any) -> None:
            msg = getattr(event, "message", None)
            if (
                msg is None
                or not getattr(msg, "chat_id", None)
                or getattr(msg, "is_system", False)
                or getattr(msg, "author_id", None) == me.id
            ):
                return
            msg_id = getattr(msg, "id", None)
            if not msg_id or not event_once(f"message:{msg_id}"):
                return

            incoming = (getattr(msg, "text", "") or "").strip()
            await notify(
                bot,
                f"Новое сообщение Playerok\nЧат: {msg.chat_id}\n"
                f"От: {safe_text(getattr(getattr(msg, 'user', None), 'username', None))}\n"
                f"Текст: {safe_text(incoming, 2200)}\n"
                f"Ответ: /reply {msg.chat_id} текст"
            )

            if setting("autoreply") != "1" or not incoming:
                return
            with closing(connect_db()) as conn:
                rules = conn.execute(
                    "SELECT keyword,response FROM reply_rules WHERE enabled=1 ORDER BY id"
                ).fetchall()
            normalized = incoming.casefold()
            matched = next((r for r in rules if r["keyword"].casefold() in normalized), None)
            if matched is None:
                return
            # Re-check event uniqueness is already handled above; no model-generated claims.
            try:
                await acc.chats.send(msg.chat_id, matched["response"])
                await notify(bot, f"Автоответ отправлен в чат {msg.chat_id} по правилу «{matched['keyword']}».")
            except Exception:
                log.exception("Auto-reply failed for chat %s", msg.chat_id)
                await notify(bot, f"Не удалось отправить автоответ в чат {msg.chat_id}.")

        @listener.on(EventType.ITEM_CREATED, EventType.ITEM_UPDATED, EventType.ITEM_REMOVED)
        async def on_item_event(event: Any) -> None:
            item = getattr(event, "item", None)
            if item is None:
                return
            event_type = enum_value(getattr(event, "type", "item"))
            item_id = getattr(item, "id", "—")
            if event_once(f"{event_type}:{item_id}:{getattr(item, 'updated_at', '')}"):
                await notify(
                    bot,
                    f"Изменение объявления Playerok\nСобытие: {event_type}\n"
                    f"ID: {item_id}\nНазвание: {safe_text(getattr(item, 'name', None))}"
                )

        await listener.run()

    async with Account(api_key=PLAYEROK_API_KEY) as acc:
        me = await acc.get_me()
        log.info("Connected to Playerok as %s", me.username)
        event_task = asyncio.create_task(handle_playerok_events(acc), name="playerok-events")
        try:
            await dp.start_polling(bot, acc=acc, allowed_updates=dp.resolve_used_update_types())
        finally:
            event_task.cancel()
            await asyncio.gather(event_task, return_exceptions=True)
            await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
