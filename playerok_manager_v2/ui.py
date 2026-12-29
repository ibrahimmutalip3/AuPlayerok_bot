
from __future__ import annotations

import logging
from contextlib import closing
from typing import Any

from aiogram import Dispatcher
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

log = logging.getLogger("playerok_manager.ui")


def register_ui(dp: Dispatcher, ctx: dict[str, Any]) -> None:
    # Состояния пошагового ввода для каждого администратора.
    pending: dict[int, str] = {}

    def menu() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="📦 Заказы", callback_data="ui:orders"),
                InlineKeyboardButton(text="💬 Чаты", callback_data="ui:chats"),
            ],
            [
                InlineKeyboardButton(text="🛍 Товар", callback_data="ui:item"),
                InlineKeyboardButton(text="🏬 Склад", callback_data="ui:stock"),
            ],
            [
                InlineKeyboardButton(text="⚡ Автовыдача", callback_data="ui:autodelivery"),
                InlineKeyboardButton(text="🤖 Автоответы", callback_data="ui:autoreply"),
            ],
            [
                InlineKeyboardButton(text="📋 Правила", callback_data="ui:rules"),
                InlineKeyboardButton(text="➕ Добавить правило", callback_data="ui:add_rule"),
            ],
            [
                InlineKeyboardButton(text="➕ На склад", callback_data="ui:add_stock"),
                InlineKeyboardButton(text="🚚 Выдать заказ", callback_data="ui:deliver"),
            ],
            [
                InlineKeyboardButton(text="📊 Статус", callback_data="ui:status"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data="ui:home"),
            ],
        ])

    def back() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text="⬅️ Главное меню",
                callback_data="ui:home",
            )]
        ])

    async def prompt(
        message: Message,
        user_id: int,
        state: str,
        text: str,
    ) -> None:
        pending[user_id] = state
        await message.answer(text, reply_markup=back())

    @dp.message(Command("menu"))
    async def menu_command(message: Message) -> None:
        if not ctx["admin_only"](message):
            await message.answer("Доступ запрещён.")
            return

        await message.answer(
            "Панель управления Playerok:",
            reply_markup=menu(),
        )

    @dp.callback_query(
        lambda q: bool(q.data and q.data.startswith("ui:"))
    )
    async def callback_handler(
        query: CallbackQuery,
        acc: Any,
    ) -> None:
        if not query.from_user or query.from_user.id != ctx["ADMIN_ID"]:
            await query.answer("Доступ запрещён.", show_alert=True)
            return

        await query.answer()

        parts = query.data.split(":")
        action = parts[1]

        if action == "home":
            await query.message.answer(
                "Панель управления Playerok:",
                reply_markup=menu(),
            )
            return

        prompts = {
            "item": ("item", "Отправь ID объявления Playerok."),
            "add_stock": (
                "stock_item",
                "Отправь ID объявления, к которому добавить товар.",
            ),
            "add_rule": (
                "rule",
                "Отправь правило в формате:\nключевое слово|текст ответа",
            ),
            "deliver": (
                "deal",
                "Отправь ID сделки для ручной выдачи.",
            ),
            "reply": (
                "chat_id",
                "Отправь ID чата покупателя.",
            ),
        }

        if action in prompts:
            state, text = prompts[action]
            await prompt(query.message, query.from_user.id, state, text)
            return

        if action == "orders":
            try:
                page = await acc.deals.search(
                    filter={
                        "direction": ctx["ItemDealDirection"].OUT.value,
                        "status": ["PAID", "SENT"],
                    },
                    first=15,
                )

                lines = [
                    "• {} | {} | {}".format(
                        ctx["safe_text"](deal.id, 30),
                        ctx["safe_text"](ctx["enum_value"](deal.status), 16),
                        ctx["safe_text"](
                            deal.item.name if deal.item else "—",
                            55,
                        ),
                    )
                    for deal in page
                ]

                text = "Последние продажи:\n"
                text += "\n".join(lines) if lines else "Нет сделок."

            except Exception:
                log.exception("UI orders failed")
                text = "Не удалось загрузить заказы."

            await query.message.answer(text, reply_markup=back())
            return

        if action == "chats":
            try:
                page = await acc.chats.search(first=10)
                lines = []

                for chat in page:
                    last = (
                        chat.last_message.text
                        if chat.last_message
                        else "—"
                    )

                    lines.append(
                        "Чат: {}\n"
                        "Непрочитано: {}\n"
                        "Последнее: {}".format(
                            chat.id,
                            chat.unread_messages_counter,
                            ctx["safe_text"](last, 150),
                        )
                    )

                text = "Последние чаты:\n\n"
                text += "\n\n".join(lines) if lines else "Чатов нет."

            except Exception:
                log.exception("UI chats failed")
                text = "Не удалось загрузить чаты."

            await query.message.answer(text[:4000], reply_markup=back())
            return

        if action == "stock":
            with closing(ctx["connect_db"]()) as conn:
                rows = conn.execute(
                    "SELECT item_id, COUNT(*) amount FROM stock "
                    "WHERE state='available' GROUP BY item_id "
                    "ORDER BY item_id"
                ).fetchall()

                reserved = conn.execute(
                    "SELECT COUNT(*) FROM stock WHERE state='reserved'"
                ).fetchone()[0]

                delivered = conn.execute(
                    "SELECT COUNT(*) FROM stock WHERE state='delivered'"
                ).fetchone()[0]

            lines = [
                "• {}: {} шт.".format(row["item_id"], row["amount"])
                for row in rows
            ]

            text = "Склад:\n"
            text += "\n".join(lines) if lines else "Доступных товаров нет."
            text += "\nВ резерве: {}\nВыдано: {}".format(
                reserved,
                delivered,
            )

            await query.message.answer(text, reply_markup=back())
            return

        if action in {"autodelivery", "autoreply"}:
            current = ctx["setting"](action) == "1"
            new_value = "0" if current else "1"

            ctx["set_setting"](action, new_value)

            title = (
                "Автовыдача"
                if action == "autodelivery"
                else "Автоответчик"
            )

            state = "включена" if new_value == "1" else "выключена"

            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="Выключить" if new_value == "1" else "Включить",
                    callback_data="ui:" + action,
                )],
                [InlineKeyboardButton(
                    text="⬅️ Главное меню",
                    callback_data="ui:home",
                )],
            ])

            await query.message.answer(
                "{} {}.".format(title, state),
                reply_markup=keyboard,
            )
            return

        if action == "rules":
            with closing(ctx["connect_db"]()) as conn:
                rows = conn.execute(
                    "SELECT id, keyword, response, enabled "
                    "FROM reply_rules ORDER BY id"
                ).fetchall()

            if not rows:
                await query.message.answer(
                    "Правил пока нет.",
                    reply_markup=back(),
                )
                return

            lines = []
            buttons = []

            for row in rows[:20]:
                lines.append(
                    "#{0} [{1}] {2} → {3}".format(
                        row["id"],
                        "ВКЛ" if row["enabled"] else "ВЫКЛ",
                        ctx["safe_text"](row["keyword"], 60),
                        ctx["safe_text"](row["response"], 100),
                    )
                )

                buttons.append([
                    InlineKeyboardButton(
                        text="🗑 Удалить правило #{}".format(row["id"]),
                        callback_data="ui:rule_delete:{}".format(row["id"]),
                    )
                ])

            buttons.append([
                InlineKeyboardButton(
                    text="⬅️ Главное меню",
                    callback_data="ui:home",
                )
            ])

            await query.message.answer(
                "\n".join(lines),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            )
            return

        if action == "rule_delete" and len(parts) == 3:
            if not parts[2].isdigit():
                return

            with closing(ctx["connect_db"]()) as conn:
                cur = conn.execute(
                    "DELETE FROM reply_rules WHERE id=?",
                    (int(parts[2]),),
                )
                conn.commit()

            await query.message.answer(
                "Правило удалено." if cur.rowcount else "Правило не найдено.",
                reply_markup=back(),
            )
            return

        if action == "status":
            try:
                me = await acc.get_me()
                balance = me.balance

                text = (
                    "Подключение успешно\n"
                    "Аккаунт: {}\n"
                    "ID: {}\n"
                    "Баланс: {}\n"
                    "Автовыдача: {}\n"
                    "Автоответчик: {}"
                ).format(
                    ctx["safe_text"](me.username),
                    ctx["safe_text"](me.id),
                    ctx["safe_text"](
                        getattr(balance, "available", None)
                    ),
                    "ВКЛ" if ctx["setting"]("autodelivery") == "1" else "ВЫКЛ",
                    "ВКЛ" if ctx["setting"]("autoreply") == "1" else "ВЫКЛ",
                )

            except Exception:
                log.exception("UI status failed")
                text = "Не удалось получить профиль Playerok."

            await query.message.answer(text, reply_markup=back())
            return

        if action in {"pause", "resume"} and len(parts) == 3:
            item_id = parts[2]

            try:
                item = await acc.items.get(item_id=item_id)

                if not item.is_mine:
                    raise ValueError(
                        "Объявление не принадлежит твоему аккаунту."
                    )

                if action == "pause":
                    if not item.pause_available:
                        raise ValueError("Снятие с продажи недоступно.")

                    await acc.items.discontinue(item.id)
                    text = "Объявление снято с продажи."

                else:
                    if not item.republish_available:
                        raise ValueError("Возврат в продажу недоступен.")

                    await acc.items.republish(item.id)
                    text = "Объявление возвращено в продажу."

            except ValueError as exc:
                text = str(exc)

            except Exception:
                log.exception("UI item action failed")
                text = "Не удалось выполнить действие."

            await query.message.answer(text, reply_markup=back())
            return

        if action == "delete" and len(parts) == 3:
            item_id = parts[2]

            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="Подтвердить удаление",
                    callback_data="ui:delete_confirm:" + item_id,
                )],
                [InlineKeyboardButton(
                    text="Отмена",
                    callback_data="ui:home",
                )],
            ])

            await query.message.answer(
                "Удалить объявление {} без возможности восстановления?".format(
                    item_id
                ),
                reply_markup=keyboard,
            )
            return

        if action == "delete_confirm" and len(parts) == 3:
            item_id = parts[2]

            try:
                item = await acc.items.get(item_id=item_id)

                if not item.is_mine:
                    raise ValueError(
                        "Объявление не принадлежит твоему аккаунту."
                    )

                await acc.items.remove(item.id)
                text = "Объявление удалено."

            except ValueError as exc:
                text = str(exc)

            except Exception:
                log.exception("UI item delete failed")
                text = "Не удалось удалить объявление."

            await query.message.answer(text, reply_markup=back())
            return

    @dp.message(
        lambda message: bool(
            message.from_user
            and message.from_user.id in pending
        )
    )
    async def text_input(message: Message, acc: Any) -> None:
        user_id = message.from_user.id
        state = pending.get(user_id)
        value = (message.text or "").strip()

        if not value or value.startswith("/"):
            await message.answer(
                "Отправь текстовое значение или нажми «Главное меню»."
            )
            return

        if state == "stock_item":
            pending[user_id] = "stock_payload:" + value
            await message.answer(
                "Теперь отправь сам код или текст для выдачи."
            )
            return

        if state.startswith("stock_payload:"):
            item_id = state.split(":", 1)[1]

            with closing(ctx["connect_db"]()) as conn:
                conn.execute(
                    "INSERT INTO stock(item_id, payload, created_at) "
                    "VALUES(?, ?, ?)",
                    (item_id, value, ctx["now_iso"]()),
                )
                conn.commit()

                count = conn.execute(
                    "SELECT COUNT(*) FROM stock "
                    "WHERE item_id=? AND state='available'",
                    (item_id,),
                ).fetchone()[0]

            pending.pop(user_id, None)

            await message.answer(
                "Добавлено. Доступно для товара {}: {} шт.".format(
                    item_id,
                    count,
                ),
                reply_markup=menu(),
            )
            return

        if state == "rule":
            if "|" not in value:
                await message.answer(
                    "Формат: ключевое слово|текст ответа."
                )
                return

            keyword, response = (
                part.strip()
                for part in value.split("|", 1)
            )

            if (
                not keyword
                or not response
                or len(keyword) > 100
                or len(response) > 1500
            ):
                await message.answer(
                    "Проверь заполнение и длину текста."
                )
                return

            with closing(ctx["connect_db"]()) as conn:
                cur = conn.execute(
                    "INSERT INTO reply_rules(keyword, response) VALUES(?, ?)",
                    (keyword, response),
                )
                conn.commit()

            pending.pop(user_id, None)

            await message.answer(
                "Правило #{} добавлено.".format(cur.lastrowid),
                reply_markup=menu(),
            )
            return

        if state == "deal":
            pending.pop(user_id, None)

            try:
                deal = await acc.deals.get(value)
                result = await ctx["deliver_paid_deal"](
                    acc,
                    deal,
                    automatic=False,
                )

                await message.answer(result, reply_markup=menu())

            except Exception:
                log.exception("UI manual delivery failed")
                await message.answer(
                    "Не удалось обработать сделку. Проверь ID и журнал.",
                    reply_markup=menu(),
                )
            return

        if state == "chat_id":
            pending[user_id] = "reply_text:" + value
            await message.answer(
                "Теперь отправь текст сообщения покупателю."
            )
            return

        if state.startswith("reply_text:"):
            chat_id = state.split(":", 1)[1]

            try:
                await acc.chats.send(chat_id, value)
                await message.answer(
                    "Сообщение отправлено.",
                    reply_markup=menu(),
                )

            except Exception:
                log.exception("UI reply failed")
                await message.answer(
                    "Не удалось отправить сообщение. Проверь ID чата.",
                    reply_markup=menu(),
                )

            finally:
                pending.pop(user_id, None)

            return

        if state == "item":
            pending.pop(user_id, None)

            try:
                item = await acc.items.get(item_id=value)

                text = (
                    "Объявление\n"
                    "ID: {}\n"
                    "Название: {}\n"
                    "Цена: {}\n"
                    "Статус: {}\n"
                    "Моё: {}\n"
                    "Ссылка: {}\n"
                    "Описание: {}"
                ).format(
                    item.id,
                    ctx["safe_text"](item.name),
                    ctx["safe_text"](item.price),
                    ctx["safe_text"](ctx["enum_value"](item.status)),
                    "да" if item.is_mine else "нет",
                    ctx["safe_text"](item.url),
                    ctx["safe_text"](item.description, 1200),
                )

                buttons = []

                if item.is_mine and item.pause_available:
                    buttons.append([
                        InlineKeyboardButton(
                            text="⏸ Снять с продажи",
                            callback_data="ui:pause:{}".format(item.id),
                        )
                    ])

                if item.is_mine and item.republish_available:
                    buttons.append([
                        InlineKeyboardButton(
                            text="▶️ Вернуть в продажу",
                            callback_data="ui:resume:{}".format(item.id),
                        )
                    ])

                if item.is_mine:
                    buttons.append([
                        InlineKeyboardButton(
                            text="🗑 Удалить",
                            callback_data="ui:delete:{}".format(item.id),
                        )
                    ])

                buttons.append([
                    InlineKeyboardButton(
                        text="⬅️ Главное меню",
                        callback_data="ui:home",
                    )
                ])

                await message.answer(
                    text[:4000],
                    reply_markup=InlineKeyboardMarkup(
                        inline_keyboard=buttons
                    ),
                )

            except Exception:
                log.exception("UI item lookup failed")
                await message.answer(
                    "Не удалось получить объявление. Проверь ID.",
                    reply_markup=menu(),
                )
 
