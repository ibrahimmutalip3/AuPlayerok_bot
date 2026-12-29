from __future__ import annotations

import inspect
import logging
from contextlib import closing
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any

from aiogram import Dispatcher
from aiogram.filters import Command
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from PlayerokAPI.transport import Upload

log = logging.getLogger("playerok_manager.ui")

MAIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📦 Заказы"), KeyboardButton(text="💬 Чаты")],
        [KeyboardButton(text="🛍 Мои товары"), KeyboardButton(text="➕ Создать товар")],
        [KeyboardButton(text="📊 Статистика"), KeyboardButton(text="📦 Склад")],
        [KeyboardButton(text="🤖 Автоматизация"), KeyboardButton(text="⚙️ Настройки")],
    ],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="Выбери нужное действие",
)
CANCEL_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="❌ Отмена")]],
    resize_keyboard=True,
    is_persistent=True,
)


def inline(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data=data) for label, data in row]
            for row in rows
        ]
    )


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _enum_text(value: Any) -> str:
    return str(getattr(value, "value", value))


def _is_type(value: Any, expected: str) -> bool:
    return _enum_text(value).upper().split(".")[-1] == expected


def _safe_label(value: Any, limit: int = 70) -> str:
    return str(value or "Без названия").replace("<", "‹").replace(">", "›")[:limit]


def register_ui(dp: Dispatcher, ctx: dict[str, Any]) -> None:
    pending: dict[int, dict[str, Any]] = {}
    drafts: dict[int, str] = {}

    def is_admin(user_id: int) -> bool:
        return user_id == ctx["ADMIN_ID"]

    async def show_home(message: Message) -> None:
        await message.answer(
            "🎮 <b>PLAYEROK MANAGER</b>\n\nПанель управления аккаунтом Playerok.",
            parse_mode="HTML",
            reply_markup=MAIN_MENU,
        )

    async def show_error(message: Message, text: Any) -> None:
        await message.answer("⚠️ " + ctx["safe_text"](text, 1500), reply_markup=MAIN_MENU)

    async def cancel(message: Message, user_id: int) -> None:
        pending.pop(user_id, None)
        drafts.pop(user_id, None)
        await message.answer("Действие отменено.", reply_markup=MAIN_MENU)

    async def ask_next_item_field(message: Message, user_id: int) -> None:
        state = pending[user_id]
        fields = state["item_fields"]
        index = state["item_field_index"]
        if index >= len(fields):
            await ask_next_option(message, user_id)
            return

        field = fields[index]
        label = _value(field, "label") or f"Поле {index + 1}"
        validation = _value(field, "validation")
        limits = ""
        if validation:
            minimum = _value(validation, "min_length")
            maximum = _value(validation, "max_length")
            if minimum is not None:
                limits += f"\nМинимум символов: {minimum}"
            if maximum is not None:
                limits += f"\nМаксимум символов: {maximum}"
        # Playerok may require values even when its metadata says required=False.
        # Therefore every ITEM_DATA field is collected and cannot be skipped.
        suffix = "\nЭто поле тоже нужно заполнить для создания объявления."
        state["step"] = "item_field"
        await message.answer(
            f"🔐 <b>{_safe_label(label)}</b>\n\n"
            f"Поле {index + 1} из {len(fields)}.{limits}{suffix}\n\nОтправь значение:",
            parse_mode="HTML",
            reply_markup=CANCEL_KEYBOARD,
        )

    async def ask_next_option(message: Message, user_id: int) -> None:
        state = pending[user_id]
        options = state.get("option_groups", [])
        index = state.get("option_index", 0)
        if index >= len(options):
            state["step"] = "name"
            await message.answer(
                "📝 <b>Название объявления</b>\n\nНапиши название товара.",
                parse_mode="HTML",
                reply_markup=CANCEL_KEYBOARD,
            )
            return

        group = options[index]
        label = group["label"]
        kind = group["kind"]
        choices = group["choices"]
        state["step"] = "option"
        if kind == "SWITCH":
            rows = [[("Да", f"ui:option:{index}:1"), ("Нет", f"ui:option:{index}:0")]]
            await message.answer(
                f"⚙️ <b>{_safe_label(label)}</b>\nВыбери значение:",
                parse_mode="HTML",
                reply_markup=inline(rows),
            )
        elif kind == "SELECTOR" and choices:
            if group.get("multiple"):
                state["option_multi_selected"] = set()
                rows = []
                for choice_index, choice in enumerate(choices[:45]):
                    caption = _safe_label(_value(choice, "label") or _value(choice, "value"))
                    rows.append([(caption, f"ui:option_multi:{index}:{choice_index}")])
                rows.append([("✅ Готово", f"ui:option_multi_done:{index}")])
                await message.answer(
                    f"⚙️ <b>{_safe_label(label)}</b>\nМожно выбрать несколько вариантов:",
                    parse_mode="HTML", reply_markup=inline(rows),
                )
            else:
                rows = []
                for choice_index, choice in enumerate(choices[:50]):
                    rows.append([(_safe_label(_value(choice, "label") or _value(choice, "value")),
                                  f"ui:option:{index}:{choice_index}")])
                await message.answer(
                    f"⚙️ <b>{_safe_label(label)}</b>\nВыбери вариант:",
                    parse_mode="HTML", reply_markup=inline(rows),
                )
        else:
            limit = group.get("range_limit") or {}
            min_value = _value(limit, "min")
            max_value = _value(limit, "max")
            range_text = ""
            if min_value is not None or max_value is not None:
                range_text = f"\nДиапазон: {min_value if min_value is not None else '—'} – {max_value if max_value is not None else '—'}"
            await message.answer(
                f"⚙️ <b>{_safe_label(label)}</b>{range_text}\n\nВведи значение:",
                parse_mode="HTML",
                reply_markup=CANCEL_KEYBOARD,
            )

    def build_option_groups(category: Any) -> list[dict[str, Any]]:
        raw_options = list(_value(category, "options", None) or [])
        grouped: dict[str, list[Any]] = {}
        for option in raw_options:
            field_key = str(_value(option, "field") or _value(option, "group") or _value(option, "id"))
            grouped.setdefault(field_key, []).append(option)

        result: list[dict[str, Any]] = []
        for field_key, entries in grouped.items():
            first = entries[0]
            kind = _enum_text(_value(first, "type", "INPUT")).upper().split(".")[-1]
            label = _value(first, "group") or _value(first, "label") or field_key
            range_limit = _value(first, "value_range_limit")
            result.append({
                "field": field_key,
                "label": str(label),
                "kind": kind,
                "choices": entries if kind == "SELECTOR" else [],
                "range_limit": range_limit,
                "multiple": bool(_value(first, "multiple", False)),
            })
        return result

    async def fetch_all_seller_fields(acc: Any, category_id: str, obtaining_type_id: str | None) -> list[Any]:
        """Fetch every ITEM_DATA page for the selected category/obtaining method."""
        method = acc.games.data_fields
        try:
            parameters = inspect.signature(method).parameters
        except (TypeError, ValueError):
            parameters = {}

        collected: list[Any] = []
        seen_ids: set[str] = set()
        cursor: str | None = None

        for _ in range(100):
            kwargs: dict[str, Any] = {}
            if "obtaining_type_id" in parameters or not parameters:
                kwargs["obtaining_type_id"] = obtaining_type_id
            if "type" in parameters or not parameters:
                kwargs["type"] = "ITEM_DATA"
            if "count" in parameters:
                kwargs["count"] = 24
            elif "first" in parameters:
                kwargs["first"] = 24
            if cursor:
                if "after_cursor" in parameters:
                    kwargs["after_cursor"] = cursor
                elif "after" in parameters:
                    kwargs["after"] = cursor
                else:
                    raise RuntimeError(
                        "Playerok вернул следующую страницу полей, но установленная версия "
                        "PlayerokAPI не поддерживает передачу курсора. Обнови PlayerokAPI."
                    )

            if "category_id" in parameters:
                kwargs["category_id"] = category_id
                page = await method(**kwargs)
            else:
                page = await method(category_id, **kwargs)

            # Page из PlayerokAPI обычно итерируемая; поддерживаем также модели со списком data_fields.
            page_items = getattr(page, "data_fields", None)
            if page_items is None:
                page_items = list(page or [])
            for field in page_items:
                field_id = _value(field, "id")
                if field_id is None:
                    continue
                key = str(field_id)
                if key not in seen_ids:
                    seen_ids.add(key)
                    collected.append(field)

            page_info = _value(page, "page_info")
            has_next = _value(page, "has_next_page", _value(page_info, "has_next_page", False))
            next_cursor = _value(page, "end_cursor", _value(page_info, "end_cursor"))
            if not has_next:
                break
            if not next_cursor or next_cursor == cursor:
                raise RuntimeError("Playerok сообщил о следующих полях, но не вернул корректный курсор страницы.")
            cursor = str(next_cursor)
        else:
            raise RuntimeError("Превышен лимит страниц полей Playerok (100).")

        return collected

    async def load_category_requirements(message: Message, acc: Any, user_id: int) -> None:
        state = pending[user_id]
        category = state["category"]
        obtaining = state.get("obtaining_type")
        try:
            # ITEM_DATA — только данные продавца. OBTAINING_DATA оставляем покупателю.
            # Загружаем все страницы, не отбрасывая hidden и required=False.
            item_fields = await fetch_all_seller_fields(
                acc,
                str(category.id),
                str(obtaining.id) if obtaining else None,
            )
            item_fields.sort(key=lambda f: _value(f, "sequence", 0) or 0)
            state["item_fields"] = item_fields
            state["item_field_values"] = {}
            state["item_field_index"] = 0
            state["option_groups"] = build_option_groups(category)
            state["option_values"] = {}
            state["option_index"] = 0
            if item_fields:
                await message.answer(
                    f"Playerok вернул {len(item_fields)} полей продавца. Бот запросит каждое из них, включая необязательные.",
                    reply_markup=CANCEL_KEYBOARD,
                )
                await ask_next_item_field(message, user_id)
            else:
                await ask_next_option(message, user_id)
        except Exception as exc:
            log.exception("Category requirements lookup failed")
            await show_error(message, f"Не удалось загрузить все поля категории: {exc}")

    async def show_preview(message: Message, user_id: int) -> None:
        state = pending[user_id]
        obtaining = state.get("obtaining_type")
        field_lines = []
        for field in state.get("item_fields", []):
            value = state["item_field_values"].get(str(field.id), "")
            if value:
                shown_value = "••••••" if _value(field, "hidden", False) else ctx["safe_text"](value, 180)
                field_lines.append(f"• {_safe_label(_value(field, 'label'))}: {shown_value}")
        option_lines = []
        for group in state.get("option_groups", []):
            value = state["option_values"].get(group["field"])
            if value is not None:
                option_lines.append(f"• {_safe_label(group['label'])}: {ctx['safe_text'](value, 120)}")
        photos_count = len(state.get("photos", []))
        preview = (
            "🧾 <b>Проверь объявление</b>\n\n"
            f"Игра: {_safe_label(state['game'].name)}\n"
            f"Категория: {_safe_label(state['category'].name)}\n"
            f"Способ получения: {_safe_label(obtaining.name) if obtaining else 'Не требуется'}\n\n"
            f"<b>Название:</b> {ctx['safe_text'](state['name'], 120)}\n"
            f"<b>Описание:</b>\n{ctx['safe_text'](state['description'], 1200)}\n\n"
            f"<b>Цена:</b> {state['price']}\n"
            f"<b>Фотографий:</b> {photos_count}\n\n"
            + ("<b>Данные товара:</b>\n" + "\n".join(field_lines) + "\n\n" if field_lines else "")
            + ("<b>Характеристики:</b>\n" + "\n".join(option_lines) + "\n\n" if option_lines else "")
            + "Данные покупателя бот не запрашивает. Их покупатель заполнит на Playerok.\n"
            "После подтверждения будет создан черновик."
        )
        state["step"] = "preview"
        await message.answer(
            preview[:3900],
            parse_mode="HTML",
            reply_markup=inline([
                [("✅ Создать черновик", "ui:create_draft")],
                [("❌ Отменить", "ui:cancel")],
            ]),
        )

    @dp.message(Command("menu"))
    async def menu_command(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            await message.answer("Доступ запрещён.")
            return
        await show_home(message)

    @dp.message(lambda m: m.text == "❌ Отмена")
    async def cancel_action(message: Message) -> None:
        if message.from_user and is_admin(message.from_user.id):
            await cancel(message, message.from_user.id)

    @dp.message(lambda m: m.text == "➕ Создать товар")
    async def create_start(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        pending[message.from_user.id] = {"step": "game_search"}
        await message.answer(
            "➕ <b>Создание объявления</b>\n\nНапиши название игры или приложения.",
            parse_mode="HTML",
            reply_markup=CANCEL_KEYBOARD,
        )

    @dp.message(lambda m: m.text == "📦 Заказы")
    async def orders_button(message: Message, acc: Any) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        try:
            page = await acc.deals.search(
                filter={"direction": ctx["ItemDealDirection"].OUT.value, "status": ["PAID", "SENT"]},
                first=15,
            )
            lines = []
            for deal in page:
                buyer = getattr(deal, "user", None)
                username = getattr(buyer, "username", None) or "Пользователь"
                item_name = deal.item.name if deal.item else "Товар"
                lines.append(
                    f"• <b>{ctx['safe_text'](item_name, 60)}</b>\n"
                    f"Покупатель: {ctx['safe_text'](username, 50)}\n"
                    f"Статус: {ctx['safe_text'](ctx['enum_value'](deal.status), 20)}\n"
                    f"ID: <code>{ctx['safe_text'](deal.id, 40)}</code>"
                )
            await message.answer(
                "📦 <b>Последние продажи</b>\n\n" + ("\n\n".join(lines) if lines else "Активных продаж нет."),
                parse_mode="HTML", reply_markup=MAIN_MENU,
            )
        except Exception:
            log.exception("Orders request failed")
            await show_error(message, "Не удалось загрузить заказы.")

    @dp.message(lambda m: m.text == "💬 Чаты")
    async def chats_button(message: Message, acc: Any) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        try:
            page = await acc.chats.search(first=10)
            lines = []
            me = await acc.get_me()
            for chat in page:
                companion = chat.companion(me.id) if hasattr(chat, "companion") else None
                username = getattr(companion, "username", None) or "Пользователь"
                last = chat.last_message.text if chat.last_message else "Нет сообщений"
                lines.append(
                    f"👤 <b>{ctx['safe_text'](username, 50)}</b>\n"
                    f"Непрочитано: {chat.unread_messages_counter}\n"
                    f"{ctx['safe_text'](last, 180)}\n<code>{ctx['safe_text'](chat.id, 50)}</code>"
                )
            await message.answer(
                "💬 <b>Последние чаты</b>\n\n" + ("\n\n".join(lines) if lines else "Чатов пока нет."),
                parse_mode="HTML", reply_markup=MAIN_MENU,
            )
        except Exception:
            log.exception("Chats request failed")
            await show_error(message, "Не удалось загрузить чаты.")

    @dp.message(lambda m: m.text == "🛍 Мои товары")
    async def my_items(message: Message, acc: Any) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        try:
            page = await acc.items.search(first=15)
            lines = [
                f"• <b>{ctx['safe_text'](item.name, 70)}</b>\n"
                f"Цена: {ctx['safe_text'](item.price)}\n"
                f"Статус: {ctx['safe_text'](ctx['enum_value'](item.status))}\n"
                f"ID: <code>{ctx['safe_text'](item.id, 50)}</code>"
                for item in page
            ]
            await message.answer(
                "🛍 <b>Мои объявления</b>\n\n" + ("\n\n".join(lines) if lines else "Объявлений не найдено."),
                parse_mode="HTML", reply_markup=MAIN_MENU,
            )
        except Exception:
            log.exception("Items search failed")
            await show_error(message, "Не удалось загрузить объявления.")

    @dp.message(lambda m: m.text == "📦 Склад")
    async def stock_button(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        with closing(ctx["connect_db"]()) as conn:
            rows = conn.execute(
                "SELECT item_id, COUNT(*) amount FROM stock WHERE state='available' GROUP BY item_id ORDER BY item_id"
            ).fetchall()
            reserved = conn.execute("SELECT COUNT(*) FROM stock WHERE state='reserved'").fetchone()[0]
            delivered = conn.execute("SELECT COUNT(*) FROM stock WHERE state='delivered'").fetchone()[0]
        lines = [f"• <code>{row['item_id']}</code> — {row['amount']} шт." for row in rows]
        await message.answer(
            "📦 <b>Склад</b>\n\n" + ("\n".join(lines) if lines else "Свободных товаров нет.")
            + f"\n\n⏳ В резерве: {reserved}\n✅ Выдано: {delivered}\n\n/addstock ITEM_ID текст",
            parse_mode="HTML", reply_markup=MAIN_MENU,
        )

    @dp.message(lambda m: m.text == "📊 Статистика")
    async def statistics(message: Message, acc: Any) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        try:
            me = await acc.get_me()
            balance = getattr(me, "balance", None)
            with closing(ctx["connect_db"]()) as conn:
                total = conn.execute("SELECT COUNT(*) FROM stock").fetchone()[0]
                available = conn.execute("SELECT COUNT(*) FROM stock WHERE state='available'").fetchone()[0]
                delivered = conn.execute("SELECT COUNT(*) FROM stock WHERE state='delivered'").fetchone()[0]
            await message.answer(
                "📊 <b>Статистика</b>\n\n"
                f"Аккаунт: {ctx['safe_text'](me.username)}\n"
                f"Баланс: {ctx['safe_text'](getattr(balance, 'available', None))}\n\n"
                f"Всего на складе: {total}\nДоступно: {available}\nВыдано: {delivered}\n\n"
                f"Автовыдача: {'ВКЛ' if ctx['setting']('autodelivery') == '1' else 'ВЫКЛ'}\n"
                f"Автоответчик: {'ВКЛ' if ctx['setting']('autoreply') == '1' else 'ВЫКЛ'}",
                parse_mode="HTML", reply_markup=MAIN_MENU,
            )
        except Exception:
            log.exception("Statistics request failed")
            await show_error(message, "Не удалось получить статистику.")

    @dp.message(lambda m: m.text == "🤖 Автоматизация")
    async def automation(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        delivery = ctx["setting"]("autodelivery") == "1"
        autoreply = ctx["setting"]("autoreply") == "1"
        await message.answer(
            "🤖 <b>Автоматизация</b>\n\n"
            f"Автовыдача: {'🟢 Включена' if delivery else '🔴 Выключена'}\n"
            f"Автоответчик: {'🟢 Включён' if autoreply else '🔴 Выключен'}",
            parse_mode="HTML",
            reply_markup=inline([
                [("Автовыдача: " + ("ВЫКЛ" if delivery else "ВКЛ"), "ui:toggle:autodelivery")],
                [("Автоответчик: " + ("ВЫКЛ" if autoreply else "ВКЛ"), "ui:toggle:autoreply")],
                [("📋 Правила автоответов", "ui:rules")],
            ]),
        )

    @dp.message(lambda m: m.text == "⚙️ Настройки")
    async def settings(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        await message.answer(
            "⚙️ <b>Настройки</b>\n\nУправление автоматизацией и правилами ответов.",
            parse_mode="HTML",
            reply_markup=inline([
                [("🤖 Автоматизация", "ui:automation")],
                [("📋 Правила автоответов", "ui:rules")],
                [("⬅️ Главное меню", "ui:home")],
            ]),
        )

    @dp.message(lambda m: bool(m.from_user and m.from_user.id in pending and m.photo))
    async def wizard_photo(message: Message) -> None:
        user_id = message.from_user.id
        if not is_admin(user_id):
            return
        state = pending.get(user_id)
        if not state or state.get("step") != "photos":
            return
        photos = state.setdefault("photos", [])
        if len(photos) >= 10:
            await message.answer("Можно добавить не более 10 фотографий.")
            return
        try:
            photo = message.photo[-1]
            file_info = await message.bot.get_file(photo.file_id)
            buffer = BytesIO()
            await message.bot.download_file(file_info.file_path, destination=buffer)
            content = buffer.getvalue()
            if not content:
                await message.answer("Не удалось загрузить фотографию. Попробуй ещё раз.")
                return
            photos.append(Upload(content=content, filename=f"photo_{len(photos) + 1}.jpg", content_type="image/jpeg"))
            await message.answer(f"Фото добавлено: {len(photos)}/10. Отправь ещё или нажми «Готово».")
        except Exception:
            log.exception("Photo download failed")
            await message.answer("Не удалось загрузить фотографию. Попробуй ещё раз.")

    @dp.callback_query(lambda q: bool(q.data and q.data.startswith("ui:")))
    async def callback_handler(query: CallbackQuery, acc: Any) -> None:
        user_id = query.from_user.id
        if not is_admin(user_id):
            await query.answer("Доступ запрещён.", show_alert=True)
            return
        parts = (query.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        state = pending.get(user_id)

        if action == "home":
            pending.pop(user_id, None)
            drafts.pop(user_id, None)
            await query.answer()
            await show_home(query.message)
            return
        if action == "cancel":
            pending.pop(user_id, None)
            await query.answer("Отменено")
            await query.message.answer("Создание объявления отменено.", reply_markup=MAIN_MENU)
            return
        if action == "game" and len(parts) == 3 and parts[2].isdigit():
            if not state:
                await query.answer("Начни создание заново.", show_alert=True)
                return
            index = int(parts[2])
            games = state.get("games", [])
            if index >= len(games):
                await query.answer("Игра не найдена.", show_alert=True)
                return
            game = games[index]
            try:
                categories = await acc.games.categories(game_id=game.id)
                if not categories:
                    await query.answer("Категории не найдены.", show_alert=True)
                    return
                state.update(game=game, categories=list(categories), step="category")
                rows = [[(_safe_label(cat.name), f"ui:category:{i}")] for i, cat in enumerate(categories[:40])]
                await query.message.answer(f"🎮 <b>{_safe_label(game.name)}</b>\nВыбери категорию:",
                                           parse_mode="HTML", reply_markup=inline(rows))
                await query.answer()
            except Exception:
                log.exception("Category lookup failed")
                await query.answer("Не удалось загрузить категории.", show_alert=True)
            return
        if action == "category" and len(parts) == 3 and parts[2].isdigit():
            if not state:
                await query.answer("Начни создание заново.", show_alert=True)
                return
            index = int(parts[2])
            categories = state.get("categories", [])
            if index >= len(categories):
                await query.answer("Категория не найдена.", show_alert=True)
                return
            try:
                summary = categories[index]
                # Fetch the full category: search/category summaries may not include options.
                category = await acc.games.get_category(category_id=summary.id)
                state["category"] = category
                obtaining_types = list(await acc.games.obtaining_types(category.id))
                state["obtaining_types"] = obtaining_types
                if obtaining_types:
                    state["step"] = "obtaining"
                    rows = [[(_safe_label(item.name), f"ui:obtaining:{i}")] for i, item in enumerate(obtaining_types[:40])]
                    await query.message.answer("📦 <b>Выбери способ получения</b>", parse_mode="HTML", reply_markup=inline(rows))
                else:
                    state["obtaining_type"] = None
                    await load_category_requirements(query.message, acc, user_id)
                await query.answer()
            except Exception:
                log.exception("Full category lookup failed")
                await query.answer("Не удалось загрузить категорию.", show_alert=True)
            return
        if action == "obtaining" and len(parts) == 3 and parts[2].isdigit():
            if not state:
                await query.answer("Начни заново.", show_alert=True)
                return
            index = int(parts[2])
            types = state.get("obtaining_types", [])
            if index >= len(types):
                await query.answer("Способ получения не найден.", show_alert=True)
                return
            state["obtaining_type"] = types[index]
            await query.answer()
            await load_category_requirements(query.message, acc, user_id)
            return
        if action == "option_multi" and len(parts) == 4:
            if not state or state.get("step") != "option":
                await query.answer("Шаг устарел.", show_alert=True)
                return
            try:
                option_index = int(parts[2])
                choice_index = int(parts[3])
                group = state["option_groups"][option_index]
                choice = group["choices"][choice_index]
                selected = state.setdefault("option_multi_selected", set())
                value = _value(choice, "value")
                if value is None:
                    value = _value(choice, "label")
                if value in selected:
                    selected.remove(value)
                else:
                    selected.add(value)
                rows = []
                for i, option in enumerate(group["choices"][:45]):
                    option_value = _value(option, "value")
                    if option_value is None:
                        option_value = _value(option, "label")
                    prefix = "☑ " if option_value in selected else "□ "
                    rows.append([(prefix + _safe_label(_value(option, "label") or option_value),
                                  f"ui:option_multi:{option_index}:{i}")])
                rows.append([("✅ Готово", f"ui:option_multi_done:{option_index}")])
                await query.message.edit_reply_markup(reply_markup=inline(rows))
                await query.answer("Выбор обновлён")
            except (IndexError, ValueError, KeyError):
                await query.answer("Некорректный вариант.", show_alert=True)
            return
        if action == "option_multi_done" and len(parts) == 3:
            if not state or state.get("step") != "option":
                await query.answer("Шаг устарел.", show_alert=True)
                return
            try:
                option_index = int(parts[2])
                group = state["option_groups"][option_index]
                if option_index != state.get("option_index"):
                    raise ValueError
                selected = list(state.get("option_multi_selected", set()))
                if not selected:
                    await query.answer("Выбери хотя бы один вариант.", show_alert=True)
                    return
                state["option_values"][group["field"]] = selected
                state["option_index"] += 1
                await query.answer("Сохранено")
                await ask_next_option(query.message, user_id)
            except (IndexError, ValueError, KeyError):
                await query.answer("Некорректный шаг.", show_alert=True)
            return
        if action == "option" and len(parts) == 4:
            if not state or state.get("step") != "option":
                await query.answer("Шаг устарел.", show_alert=True)
                return
            try:
                option_index = int(parts[2])
                group = state["option_groups"][option_index]
                raw_choice = parts[3]
                if group["kind"] == "SWITCH":
                    selected: Any = raw_choice == "1"
                elif group["kind"] == "SELECTOR":
                    choice_index = int(raw_choice)
                    selected_option = group["choices"][choice_index]
                    selected = _value(selected_option, "value")
                    if selected is None:
                        selected = _value(selected_option, "label")
                else:
                    await query.answer("Введи значение сообщением.", show_alert=True)
                    return
                state["option_values"][group["field"]] = selected
                state["option_index"] += 1
                await query.answer()
                await ask_next_option(query.message, user_id)
            except (IndexError, ValueError, KeyError):
                await query.answer("Некорректный вариант.", show_alert=True)
            return
        if action == "photos_done":
            if not state or state.get("step") != "photos":
                await query.answer("Шаг устарел.", show_alert=True)
                return
            if not state.get("photos"):
                await query.answer("Сначала отправь хотя бы одну фотографию.", show_alert=True)
                return
            await query.answer("Фотографии сохранены.")
            await show_preview(query.message, user_id)
            return
        if action == "create_draft":
            if not state or state.get("step") != "preview":
                await query.answer("Предпросмотр устарел.", show_alert=True)
                return
            await query.answer("Создаю черновик…")
            try:
                price = Decimal(state["price"])
                if not price.is_finite() or price <= 0:
                    raise ValueError("Цена должна быть больше нуля.")
                # PlayerokAPI 0.6.1 accepts seller-side values as {field_id: value}.
                # OBTAINING_DATA is never requested or sent.
                data_fields = dict(state.get("item_field_values", {}))
                create_kwargs = {
                    "game_category_id": state["category"].id,
                    "name": state["name"],
                    "description": state["description"],
                    "price": float(price),
                    "data_fields": data_fields or None,
                    "attachments": state["photos"],
                }
                if state.get("obtaining_type"):
                    create_kwargs["obtaining_type_id"] = state["obtaining_type"].id
                if state.get("option_values"):
                    # ItemsMethods.create() does not accept `options`.
                    # Category attributes are passed inside CreateItemInput.fields.
                    create_kwargs["fields"] = {
                        "attributes": dict(state["option_values"])
                    }
                item = await acc.items.create(**create_kwargs)
                drafts[user_id] = item.id
                pending.pop(user_id, None)
                await query.message.answer(
                    "✅ <b>Черновик создан</b>\n\n"
                    f"Название: {ctx['safe_text'](item.name, 100)}\n"
                    f"ID: <code>{ctx['safe_text'](item.id, 80)}</code>\n"
                    f"Статус: {ctx['safe_text'](ctx['enum_value'](item.status))}\n\nОбъявление ещё не опубликовано.",
                    parse_mode="HTML",
                    reply_markup=inline([[("🚀 Опубликовать", "ui:publish_draft")], [("⬅️ Главное меню", "ui:home")]]),
                )
            except Exception as exc:
                log.exception("Item draft creation failed")
                await query.message.answer("❌ Не удалось создать черновик.\n\n" + ctx["safe_text"](exc, 1200), reply_markup=MAIN_MENU)
            return
        if action == "publish_draft":
            item_id = drafts.get(user_id)
            if not item_id:
                await query.answer("Черновик не найден.", show_alert=True)
                return
            await query.answer("Проверяю объявление…")
            try:
                item = await acc.items.get(item_id=item_id)
                obtaining_id = item.obtaining_type.id if getattr(item, "obtaining_type", None) else None
                valid = await acc.items.validate_data(item_id, obtaining_type_id=obtaining_id)
                if not valid:
                    await query.message.answer("⚠️ Playerok сообщает, что данные объявления заполнены не полностью. Проверь черновик на Playerok.", reply_markup=MAIN_MENU)
                    return
                published = await acc.items.publish(item_id, transaction_provider_id="LOCAL")
                drafts.pop(user_id, None)
                await query.message.answer(
                    "🚀 <b>Запрос на публикацию отправлен!</b>\n\n"
                    f"Название: {ctx['safe_text'](published.name, 100)}\n"
                    f"Статус: {ctx['safe_text'](ctx['enum_value'](published.status))}\n"
                    f"Ссылка: {ctx['safe_text'](published.url, 300)}",
                    parse_mode="HTML", reply_markup=MAIN_MENU,
                )
            except Exception as exc:
                log.exception("Item publish failed")
                await query.message.answer("❌ Не удалось опубликовать объявление.\n\n" + ctx["safe_text"](exc, 1200), reply_markup=MAIN_MENU)
            return
        if action == "toggle" and len(parts) == 3:
            key = parts[2]
            if key not in {"autodelivery", "autoreply"}:
                await query.answer("Неизвестная настройка.", show_alert=True)
                return
            current = ctx["setting"](key) == "1"
            ctx["set_setting"](key, "0" if current else "1")
            await query.answer("Настройка обновлена.")
            await query.message.answer(f"{key}: {'выключено' if current else 'включено'}.", reply_markup=MAIN_MENU)
            return
        if action == "automation":
            await query.answer()
            await automation(query.message)
            return
        if action == "rules":
            try:
                with closing(ctx["connect_db"]()) as conn:
                    rows = conn.execute("SELECT id, keyword, response, enabled FROM reply_rules ORDER BY id").fetchall()
                if not rows:
                    await query.answer()
                    await query.message.answer("Правил автоответов пока нет.", reply_markup=MAIN_MENU)
                    return
                lines = [
                    f"#{r['id']} {'🟢' if r['enabled'] else '🔴'} {ctx['safe_text'](r['keyword'], 60)} → {ctx['safe_text'](r['response'], 120)}"
                    for r in rows[:20]
                ]
                await query.answer()
                await query.message.answer("📋 <b>Правила автоответов</b>\n\n" + "\n".join(lines), parse_mode="HTML", reply_markup=MAIN_MENU)
            except Exception:
                log.exception("Reply rules lookup failed")
                await query.answer("Не удалось загрузить правила.", show_alert=True)
            return
        if action in {"pause", "resume"} and len(parts) == 3:
            try:
                item = await acc.items.get(item_id=parts[2])
                if not item.is_mine:
                    raise ValueError("Это объявление не принадлежит твоему аккаунту.")
                if action == "pause":
                    if not item.pause_available:
                        raise ValueError("Снять объявление с продажи сейчас нельзя.")
                    await acc.items.discontinue(item.id)
                    result = "Объявление снято с продажи."
                else:
                    if not item.republish_available:
                        raise ValueError("Вернуть объявление сейчас нельзя.")
                    await acc.items.republish(item.id)
                    result = "Объявление возвращено в продажу."
                await query.answer("Готово")
                await query.message.answer(result, reply_markup=MAIN_MENU)
            except Exception as exc:
                log.exception("Item status change failed")
                await query.answer("Ошибка", show_alert=True)
                await query.message.answer(ctx["safe_text"](exc, 1000), reply_markup=MAIN_MENU)
            return
        await query.answer("Неизвестное действие.", show_alert=True)

    @dp.message(lambda m: bool(m.from_user and m.from_user.id in pending and m.text))
    async def wizard_input(message: Message, acc: Any) -> None:
        user_id = message.from_user.id
        if not is_admin(user_id):
            return
        value = (message.text or "").strip()
        state = pending.get(user_id)
        if not state or not value:
            return
        if value == "❌ Отмена":
            await cancel(message, user_id)
            return
        step = state.get("step")
        if step == "game_search":
            if len(value) < 2:
                await message.answer("Введи хотя бы два символа.")
                return
            try:
                page = await acc.games.search(name=value, first=15)
                games = list(page)
                if not games:
                    await message.answer("Ничего не найдено. Попробуй другое название.", reply_markup=CANCEL_KEYBOARD)
                    return
                state["games"] = games
                rows = [[(_safe_label(game.name), f"ui:game:{i}")] for i, game in enumerate(games)]
                await message.answer("🎮 <b>Выбери игру</b>", parse_mode="HTML", reply_markup=inline(rows))
            except Exception:
                log.exception("Game search failed")
                await show_error(message, "Не удалось найти игры. Проверь подключение Playerok.")
            return
        if step == "item_field":
            index = state["item_field_index"]
            field = state["item_fields"][index]
            if value == "-":
                await message.answer("Это поле нельзя пропустить. Playerok может требовать даже поля с отметкой «необязательно».")
                return
            validation = _value(field, "validation")
            if validation:
                min_len = _value(validation, "min_length")
                max_len = _value(validation, "max_length")
                if min_len and len(value) < min_len:
                    await message.answer(f"Минимум {min_len} символов.")
                    return
                if max_len and len(value) > max_len:
                    await message.answer(f"Максимум {max_len} символов.")
                    return
            state["item_field_values"][str(field.id)] = value
            state["item_field_index"] += 1
            await ask_next_item_field(message, user_id)
            return
        if step == "option":
            group = state["option_groups"][state["option_index"]]
            try:
                number = Decimal(value.replace(",", "."))
                if not number.is_finite():
                    raise InvalidOperation
                bounds = group.get("range_limit")
                minimum = _value(bounds, "min") if bounds else None
                maximum = _value(bounds, "max") if bounds else None
                if minimum is not None and number < Decimal(str(minimum)):
                    await message.answer(f"Значение должно быть не меньше {minimum}.")
                    return
                if maximum is not None and number > Decimal(str(maximum)):
                    await message.answer(f"Значение должно быть не больше {maximum}.")
                    return
                selected = float(number) if number % 1 else int(number)
            except InvalidOperation:
                await message.answer("Введи корректное числовое значение.")
                return
            state["option_values"][group["field"]] = selected
            state["option_index"] += 1
            await ask_next_option(message, user_id)
            return
        if step == "name":
            if not 3 <= len(value) <= 100:
                await message.answer("Название должно содержать от 3 до 100 символов.")
                return
            state["name"] = value
            state["step"] = "description"
            await message.answer("📝 <b>Описание объявления</b>\n\nНапиши описание.", parse_mode="HTML", reply_markup=CANCEL_KEYBOARD)
            return
        if step == "description":
            if not 5 <= len(value) <= 5000:
                await message.answer("Описание должно содержать от 5 до 5000 символов.")
                return
            state["description"] = value
            state["step"] = "price"
            await message.answer("💰 <b>Цена</b>\n\nВведи цену числом, например 150 или 499.99.", parse_mode="HTML", reply_markup=CANCEL_KEYBOARD)
            return
        if step == "price":
            try:
                price = Decimal(value.replace(",", "."))
                if not price.is_finite() or price <= 0 or price.as_tuple().exponent < -2:
                    raise InvalidOperation
            except InvalidOperation:
                await message.answer("Введи цену больше нуля, не более двух знаков после запятой.")
                return
            state["price"] = format(price, "f")
            state["photos"] = []
            state["step"] = "photos"
            await message.answer(
                "🖼 <b>Фотографии объявления</b>\n\nОтправь хотя бы одну фотографию (до 10). После этого нажми «Готово».",
                parse_mode="HTML",
                reply_markup=inline([[("✅ Готово", "ui:photos_done")], [("❌ Отмена", "ui:cancel")]]),
            )
            return
        await message.answer("Неизвестный шаг. Нажми «❌ Отмена» и начни заново.", reply_markup=CANCEL_KEYBOARD)
