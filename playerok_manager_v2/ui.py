from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation
from contextlib import closing
from typing import Any
from io import BytesIO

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
        [
            KeyboardButton(text="📦 Заказы"),
            KeyboardButton(text="💬 Чаты"),
        ],
        [
            KeyboardButton(text="🛍 Мои товары"),
            KeyboardButton(text="➕ Создать товар"),
        ],
        [
            KeyboardButton(text="📊 Статистика"),
            KeyboardButton(text="📦 Склад"),
        ],
        [
            KeyboardButton(text="🤖 Автоматизация"),
            KeyboardButton(text="⚙️ Настройки"),
        ],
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
            [
                InlineKeyboardButton(text=label, callback_data=data)
                for label, data in row
            ]
            for row in rows
        ]
    )


def home_button() -> InlineKeyboardMarkup:
    return inline([[("⬅️ Главное меню", "ui:home")]])


def register_ui(dp: Dispatcher, ctx: dict[str, Any]) -> None:
    pending: dict[int, dict[str, Any]] = {}
    drafts: dict[int, str] = {}

    def is_admin(user_id: int) -> bool:
        return user_id == ctx["ADMIN_ID"]

    async def show_home(message: Message) -> None:
        await message.answer(
            "🎮 <b>PLAYEROK MANAGER</b>\n\n"
            "Панель управления аккаунтом Playerok.\n"
            "Выбери нужный раздел в меню ниже.",
            reply_markup=MAIN_MENU,
            parse_mode="HTML",
        )

    async def cancel(message: Message, user_id: int) -> None:
        pending.pop(user_id, None)
        drafts.pop(user_id, None)
        await message.answer(
            "Действие отменено.",
            reply_markup=MAIN_MENU,
        )

    async def ask(message: Message, user_id: int, state: str, text: str) -> None:
        pending[user_id] = {"step": state}
        await message.answer(text, reply_markup=CANCEL_KEYBOARD)

    async def show_error(message: Message, text: str) -> None:
        await message.answer(
            "⚠️ " + text,
            reply_markup=MAIN_MENU,
        )

    @dp.message(Command("menu"))
    async def menu_command(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            await message.answer("Доступ запрещён.")
            return
        await show_home(message)

    # Главное меню

    @dp.message(lambda m: m.text == "❌ Отмена")
    async def cancel_action(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        await cancel(message, message.from_user.id)

    @dp.message(lambda m: m.text == "➕ Создать товар")
    async def create_start(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return

        user_id = message.from_user.id
        pending[user_id] = {"step": "game_search"}

        await message.answer(
            "➕ <b>Создание нового объявления</b>\n\n"
            "Напиши название игры или приложения.\n"
            "Например: Roblox, Minecraft, Steam.\n\n"
            "Я найду доступные варианты на Playerok.",
            parse_mode="HTML",
            reply_markup=CANCEL_KEYBOARD,
        )

    @dp.message(lambda m: m.text == "📦 Заказы")
    async def orders_button(message: Message, acc: Any) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        try:
            page = await acc.deals.search(
                filter={
                    "direction": ctx["ItemDealDirection"].OUT.value,
                    "status": ["PAID", "SENT"],
                },
                first=15,
            )
            lines = []
            for deal in page:
                buyer = getattr(deal, "user", None)
                username = getattr(buyer, "username", None) or "Пользователь"
                item_name = deal.item.name if deal.item else "Товар"
                lines.append(
                    f"• <b>{ctx['safe_text'](item_name, 60)}</b>\n"
                    f"  Покупатель: {ctx['safe_text'](username, 50)}\n"
                    f"  Статус: {ctx['safe_text'](ctx['enum_value'](deal.status), 20)}\n"
                    f"  ID: <code>{ctx['safe_text'](deal.id, 40)}</code>"
                )

            await message.answer(
                "📦 <b>Последние продажи</b>\n\n"
                + ("\n\n".join(lines) if lines else "Активных продаж нет."),
                parse_mode="HTML",
                reply_markup=MAIN_MENU,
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
            for chat in page:
                companion = None
                if hasattr(chat, "companion"):
                    me = await acc.get_me()
                    companion = chat.companion(me.id)

                username = getattr(companion, "username", None) or "Пользователь"
                last = chat.last_message.text if chat.last_message else "Нет сообщений"

                lines.append(
                    f"👤 <b>{ctx['safe_text'](username, 50)}</b>\n"
                    f"Непрочитано: {chat.unread_messages_counter}\n"
                    f"{ctx['safe_text'](last, 180)}\n"
                    f"<code>{ctx['safe_text'](chat.id, 50)}</code>"
                )

            await message.answer(
                "💬 <b>Последние чаты</b>\n\n"
                + ("\n\n".join(lines) if lines else "Чатов пока нет."),
                parse_mode="HTML",
                reply_markup=MAIN_MENU,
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
            lines = []
            buttons = []

            for item in page:
                lines.append(
                    f"• <b>{ctx['safe_text'](item.name, 70)}</b>\n"
                    f"Цена: {ctx['safe_text'](item.price)}\n"
                    f"Статус: {ctx['safe_text'](ctx['enum_value'](item.status))}\n"
                    f"ID: <code>{ctx['safe_text'](item.id, 50)}</code>"
                )
                if item.is_mine:
                    buttons.append([
                        ("⏸ " + str(item.name or "Снять с продажи")[:35],
                         "ui:pause:" + item.id)
                    ])

            await message.answer(
                "🛍 <b>Мои объявления</b>\n\n"
                + ("\n\n".join(lines) if lines else "Объявлений не найдено."),
                parse_mode="HTML",
                reply_markup=MAIN_MENU,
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
                "SELECT item_id, COUNT(*) amount FROM stock "
                "WHERE state='available' GROUP BY item_id ORDER BY item_id"
            ).fetchall()
            reserved = conn.execute(
                "SELECT COUNT(*) FROM stock WHERE state='reserved'"
            ).fetchone()[0]
            delivered = conn.execute(
                "SELECT COUNT(*) FROM stock WHERE state='delivered'"
            ).fetchone()[0]

        lines = [
            f"• <code>{row['item_id']}</code> — {row['amount']} шт."
            for row in rows
        ]

        await message.answer(
            "📦 <b>Склад</b>\n\n"
            + ("\n".join(lines) if lines else "Свободных товаров нет.")
            + f"\n\n⏳ В резерве: {reserved}"
            + f"\n✅ Выдано: {delivered}"
            + "\n\nЧтобы добавить товар, используй команду:\n"
            "/addstock ITEM_ID текст",
            parse_mode="HTML",
            reply_markup=MAIN_MENU,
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
                available = conn.execute(
                    "SELECT COUNT(*) FROM stock WHERE state='available'"
                ).fetchone()[0]
                delivered = conn.execute(
                    "SELECT COUNT(*) FROM stock WHERE state='delivered'"
                ).fetchone()[0]

            await message.answer(
                "📊 <b>Статистика</b>\n\n"
                f"Аккаунт: {ctx['safe_text'](me.username)}\n"
                f"Баланс: {ctx['safe_text'](getattr(balance, 'available', None))}\n\n"
                f"Всего единиц на складе: {total}\n"
                f"Доступно: {available}\n"
                f"Выдано: {delivered}\n\n"
                f"Автовыдача: {'ВКЛ' if ctx['setting']('autodelivery') == '1' else 'ВЫКЛ'}\n"
                f"Автоответчик: {'ВКЛ' if ctx['setting']('autoreply') == '1' else 'ВЫКЛ'}",
                parse_mode="HTML",
                reply_markup=MAIN_MENU,
            )
        except Exception:
            log.exception("Statistics request failed")
            await show_error(message, "Не удалось получить статистику.")

    @dp.message(lambda m: m.text == "🤖 Автоматизация")
    async def automation(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return

        auto_delivery = ctx["setting"]("autodelivery") == "1"
        auto_reply = ctx["setting"]("autoreply") == "1"

        await message.answer(
            "🤖 <b>Автоматизация</b>\n\n"
            f"Автовыдача: {'🟢 Включена' if auto_delivery else '🔴 Выключена'}\n"
            f"Автоответчик: {'🟢 Включён' if auto_reply else '🔴 Выключен'}",
            parse_mode="HTML",
            reply_markup=inline([
                [("Автовыдача: " + ("ВЫКЛ" if auto_delivery else "ВКЛ"),
                  "ui:toggle:autodelivery")],
                [("Автоответчик: " + ("ВЫКЛ" if auto_reply else "ВКЛ"),
                  "ui:toggle:autoreply")],
                [("📋 Правила автоответов", "ui:rules")],
            ]),
        )

    @dp.message(lambda m: m.text == "⚙️ Настройки")
    async def settings(message: Message) -> None:
        if not message.from_user or not is_admin(message.from_user.id):
            return
        await message.answer(
            "⚙️ <b>Настройки</b>\n\n"
            "Здесь можно управлять автоматизацией и правилами ответов.\n"
            "Ключи API и конфигурация хранятся в .env.",
            parse_mode="HTML",
            reply_markup=inline([
                [("🤖 Автоматизация", "ui:automation")],
                [("📋 Правила автоответов", "ui:rules")],
                [("⬅️ Главное меню", "ui:home")],
            ]),
        )

    # Мастер создания объявления

    async def show_games(message: Message, user_id: int, query: str, acc: Any) -> None:
        try:
            page = await acc.games.search(name=query, first=15)
            games = list(page)
            if not games:
                await message.answer(
                    "Ничего не найдено. Попробуй другое название.",
                    reply_markup=CANCEL_KEYBOARD,
                )
                return

            pending[user_id]["games"] = games
            rows = []
            for index, game in enumerate(games):
                rows.append([
                    (str(game.name)[:55], f"ui:game:{index}")
                ])

            await message.answer(
                "🎮 <b>Выбери игру</b>",
                parse_mode="HTML",
                reply_markup=inline(rows),
            )
        except Exception:
            log.exception("Game search failed")
            await show_error(message, "Не удалось найти игры. Проверь подключение Playerok.")

    async def show_categories(query: CallbackQuery, acc: Any, index: int) -> None:
        user_id = query.from_user.id
        state = pending.get(user_id)
        if not state:
            await query.answer("Начни создание товара заново.", show_alert=True)
            return

        games = state.get("games", [])
        if index < 0 or index >= len(games):
            await query.answer("Игра не найдена.", show_alert=True)
            return

        game = games[index]
        try:
            categories = await acc.games.categories(game_id=game.id)
            if not categories:
                await query.message.answer("Для этой игры нет доступных категорий.")
                return

            state.update({
                "game": game,
                "categories": categories,
                "step": "category",
            })

            rows = [
                [(str(category.name)[:55], f"ui:category:{i}")]
                for i, category in enumerate(categories[:40])
            ]

            await query.message.answer(
                f"🎮 <b>{game.name}</b>\n\nВыбери категорию:",
                parse_mode="HTML",
                reply_markup=inline(rows),
            )
            await query.answer()
        except Exception:
            log.exception("Category lookup failed")
            await query.answer("Не удалось загрузить категории.", show_alert=True)

    async def show_obtaining(query: CallbackQuery, acc: Any, index: int) -> None:
        user_id = query.from_user.id
        state = pending.get(user_id)
        if not state:
            await query.answer("Создание товара завершено или отменено.", show_alert=True)
            return

        categories = state.get("categories", [])
        if index < 0 or index >= len(categories):
            await query.answer("Категория не найдена.", show_alert=True)
            return

        category = categories[index]
        quantity = getattr(category, "quantity", None)
        if quantity and getattr(quantity, "enabled", False):
            await query.message.answer(
                "В этой категории используется количественный товар.\n"
                "Мастер пока не поддерживает его параметры. Выбери другую категорию."
            )
            await query.answer()
            return

        try:
            obtaining_types = await acc.games.obtaining_types(category.id)
            state["category"] = category
            state["obtaining_types"] = obtaining_types

            if not obtaining_types:
                state["obtaining_type"] = None
                await load_item_fields(query.message, acc, user_id)
            else:
                state["step"] = "obtaining"
                rows = [
                    [(str(obtaining.name)[:55], f"ui:obtaining:{i}")]
                    for i, obtaining in enumerate(obtaining_types[:40])
                ]
                await query.message.answer(
                    "📦 <b>Выбери способ получения</b>",
                    parse_mode="HTML",
                    reply_markup=inline(rows),
                )
            await query.answer()
        except Exception:
            log.exception("Obtaining types lookup failed")
            await query.answer("Не удалось загрузить способы получения.", show_alert=True)

    async def load_item_fields(message: Message, acc: Any, user_id: int) -> None:
        state = pending.get(user_id)
        if not state:
            return
        try:
            category = state["category"]
            obtaining = state.get("obtaining_type")

            fields = await acc.games.data_fields(
                category.id,
                obtaining_type_id=obtaining.id if obtaining else None,
                type="ITEM_DATA",
            )
            fields = [
                field for field in fields
                if not getattr(field, "hidden", False)
            ]
            fields.sort(key=lambda field: getattr(field, "sequence", 0) or 0)

            required = [field for field in fields if field.required]
            state["fields"] = required
            state["field_values"] = {}
            state["field_index"] = 0

            if required:
                await ask_next_field(message, user_id)
            else:
                state["step"] = "name"
                await message.answer(
                    "📝 <b>Название объявления</b>\n\n"
                    "Напиши название товара.",
                    parse_mode="HTML",
                    reply_markup=CANCEL_KEYBOARD,
                )
        except Exception:
            log.exception("Item fields lookup failed")
            await show_error(message, "Не удалось получить обязательные поля категории.")

    async def ask_next_field(message: Message, user_id: int) -> None:
        state = pending[user_id]
        index = state["field_index"]
        fields = state["fields"]

        if index >= len(fields):
            state["step"] = "name"
            await message.answer(
                "📝 <b>Название объявления</b>\n\nНапиши название товара.",
                parse_mode="HTML",
                reply_markup=CANCEL_KEYBOARD,
            )
            return

        field = fields[index]
        label = field.label or f"Поле {index + 1}"
        validation = getattr(field, "validation", None)
        limits = ""
        if validation:
            if validation.min_length:
                limits += f"\nМинимум символов: {validation.min_length}"
            if validation.max_length:
                limits += f"\nМаксимум символов: {validation.max_length}"

        await message.answer(
            f"🔐 <b>{label}</b>\n\n"
            f"Поле {index + 1} из {len(fields)}."
            f"{limits}\n\nОтправь значение:",
            parse_mode="HTML",
            reply_markup=CANCEL_KEYBOARD,
        )

    async def show_preview(message: Message, user_id: int) -> None:
        state = pending[user_id]
        fields = state.get("field_values", {})
        field_lines = []

        for field in state.get("fields", []):
            value = fields.get(field.id, "")
            field_lines.append(
                f"• {field.label}: {value if value else '—'}"
            )

        obtaining = state.get("obtaining_type")
        text = (
            "🧾 <b>Проверь объявление</b>\n\n"
            f"Игра: {state['game'].name}\n"
            f"Категория: {state['category'].name}\n"
            f"Способ получения: {obtaining.name if obtaining else 'Не требуется'}\n\n"
            f"<b>Название:</b> {state['name']}\n"
            f"<b>Описание:</b>\n{state['description']}\n\n"
            f"<b>Цена:</b> {state['price']}\n\n"
            + ("\n".join(field_lines) + "\n\n" if field_lines else "")
            + "После подтверждения будет создан черновик Playerok."
        )

        state["step"] = "preview"
        await message.answer(
            text[:3900],
            parse_mode="HTML",
            reply_markup=inline([
                [("✅ Создать черновик", "ui:create_draft")],
                [("❌ Отменить", "ui:cancel")],
            ]),
        )

        @dp.message(
            lambda m: bool(
                m.from_user
                and m.from_user.id in pending
                and m.photo
            )
        )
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

            photo = message.photo[-1]

            try:
                file = await message.bot.get_file(photo.file_id)
                buffer = BytesIO()

                await message.bot.download_file(
                    file.file_path,
                    destination=buffer,
                )

                content = buffer.getvalue()
                if not content:
                    await message.answer("Не удалось загрузить фотографию. Попробуй ещё раз.")
                    return

                photos.append(
                    Upload(
                        content=content,
                        filename=f"photo_{len(photos) + 1}.jpg",
                        content_type="image/jpeg",
                    )
                )

                await message.answer(
                    f"Фото добавлено: {len(photos)}/10\n"
                    "Можешь отправить ещё фотографии или нажать «Готово»."
                )

            except Exception:
                log.exception("Photo download failed")
                await message.answer("Не удалось загрузить фотографию. Попробуй ещё раз.")

    @dp.callback_query(lambda q: bool(q.data and q.data.startswith("ui:")))
    async def callback_handler(query: CallbackQuery, acc: Any) -> None:
        if not is_admin(query.from_user.id):
            await query.answer("Доступ запрещён.", show_alert=True)
            return

        data = (query.data or "").split(":")
        action = data[1] if len(data) > 1 else ""

        if action == "home":
            pending.pop(query.from_user.id, None)
            drafts.pop(query.from_user.id, None)
            await query.answer()
            await show_home(query.message)
            return

        if action == "cancel":
            pending.pop(query.from_user.id, None)
            await query.answer("Отменено")
            await query.message.answer("Создание объявления отменено.", reply_markup=MAIN_MENU)
            return

        if action == "game" and len(data) == 3 and data[2].isdigit():
            await show_categories(query, acc, int(data[2]))
            return

        if action == "category" and len(data) == 3 and data[2].isdigit():
            await show_obtaining(query, acc, int(data[2]))
            return

        if action == "obtaining" and len(data) == 3 and data[2].isdigit():
            state = pending.get(query.from_user.id)
            if not state:
                await query.answer("Начни заново.", show_alert=True)
                return
            index = int(data[2])
            types = state.get("obtaining_types", [])
            if index >= len(types):
                await query.answer("Способ получения не найден.", show_alert=True)
                return
            state["obtaining_type"] = types[index]
            await query.answer()
            await load_item_fields(query.message, acc, query.from_user.id)
            return

        if action == "photos_done":
            user_id = query.from_user.id
            state = pending.get(user_id)

            if not state or state.get("step") != "photos":
                await query.answer("Шаг создания объявления устарел.", show_alert=True)
                return

            if not state.get("photos"):
                await query.answer(
                    "Сначала отправь хотя бы одну фотографию.",
                    show_alert=True,
                )
                return

            await query.answer("Фотографии сохранены.")
            await show_preview(query.message, user_id)
            return

        if action == "create_draft":
            user_id = query.from_user.id
            state = pending.get(user_id)
            if not state or state.get("step") != "preview":
                await query.answer("Предпросмотр устарел.", show_alert=True)
                return

            await query.answer("Создаю черновик…")
            try:
                price = float(Decimal(state["price"].replace(",", ".")))
                item = await acc.items.create(
                    game_category_id=state["category"].id,
                    name=state["name"],
                    description=state["description"],
                    price=price,
                    obtaining_type_id=(
                        state["obtaining_type"].id
                        if state.get("obtaining_type") else None
                    ),
                    data_fields=state.get("field_values") or None,
                    attachments=state["photos"],
                )
                drafts[user_id] = item.id
                pending.pop(user_id, None)

                await query.message.answer(
                    "✅ <b>Черновик создан</b>\n\n"
                    f"Название: {ctx['safe_text'](item.name, 100)}\n"
                    f"ID: <code>{ctx['safe_text'](item.id, 80)}</code>\n"
                    f"Статус: {ctx['safe_text'](ctx['enum_value'](item.status))}\n\n"
                    "Объявление ещё не опубликовано.",
                    parse_mode="HTML",
                    reply_markup=inline([
                        [("🚀 Опубликовать", "ui:publish_draft")],
                        [("⬅️ Главное меню", "ui:home")],
                    ]),
                )
            except Exception as exc:
                log.exception("Item draft creation failed")
                await query.message.answer(
                    "❌ Не удалось создать черновик.\n\n"
                    + ctx["safe_text"](exc, 1200),
                    reply_markup=MAIN_MENU,
                )
            return

        if action == "publish_draft":
            user_id = query.from_user.id
            item_id = drafts.get(user_id)
            if not item_id:
                await query.answer("Черновик не найден.", show_alert=True)
                return

            await query.answer("Проверяю объявление…")
            try:
                item = await acc.items.get(item_id=item_id)
                obtaining_id = (
                    item.obtaining_type.id
                    if getattr(item, "obtaining_type", None) else None
                )

                valid = await acc.items.validate_data(
                    item_id,
                    obtaining_type_id=obtaining_id,
                )
                if not valid:
                    await query.message.answer(
                        "⚠️ Playerok сообщает, что данные объявления заполнены не полностью.\n"
                        "Открой черновик на Playerok и проверь обязательные поля.",
                        reply_markup=MAIN_MENU,
                    )
                    return

                published = await acc.items.publish(
                    item_id,
                    transaction_provider_id="LOCAL",
                )
                drafts.pop(user_id, None)

                await query.message.answer(
                    "🚀 <b>Запрос на публикацию отправлен!</b>\n\n"
                    f"Название: {ctx['safe_text'](published.name, 100)}\n"
                    f"Статус: {ctx['safe_text'](ctx['enum_value'](published.status))}\n"
                    f"Ссылка: {ctx['safe_text'](published.url, 300)}",
                    parse_mode="HTML",
                    reply_markup=MAIN_MENU,
                )
            except Exception as exc:
                log.exception("Item publish failed")
                await query.message.answer(
                    "❌ Не удалось опубликовать объявление.\n\n"
                    + ctx["safe_text"](exc, 1200),
                    reply_markup=MAIN_MENU,
                )
            return

        if action == "toggle" and len(data) == 3:
            key = data[2]
            if key not in {"autodelivery", "autoreply"}:
                await query.answer("Неизвестная настройка.", show_alert=True)
                return
            current = ctx["setting"](key) == "1"
            ctx["set_setting"](key, "0" if current else "1")
            await query.answer("Настройка обновлена.")
            await query.message.answer(
                f"{'Автовыдача' if key == 'autodelivery' else 'Автоответчик'} "
                f"{'включена' if not current else 'выключена'}.",
                reply_markup=MAIN_MENU,
            )
            return

        if action == "automation":
            await query.answer()
            await query.message.answer(
                "🤖 <b>Автоматизация</b>",
                parse_mode="HTML",
                reply_markup=inline([
                    [("Автовыдача", "ui:toggle:autodelivery")],
                    [("Автоответчик", "ui:toggle:autoreply")],
                    [("Правила ответов", "ui:rules")],
                    [("⬅️ Главное меню", "ui:home")],
                ]),
            )
            return

        if action == "rules":
            with closing(ctx["connect_db"]()) as conn:
                rows = conn.execute(
                    "SELECT id, keyword, response, enabled FROM reply_rules ORDER BY id"
                ).fetchall()

            if not rows:
                await query.answer()
                await query.message.answer("Правил автоответов пока нет.", reply_markup=MAIN_MENU)
                return

            lines = [
                f"#{r['id']} {'🟢' if r['enabled'] else '🔴'} "
                f"{ctx['safe_text'](r['keyword'], 60)} → "
                f"{ctx['safe_text'](r['response'], 120)}"
                for r in rows[:20]
            ]
            await query.answer()
            await query.message.answer(
                "📋 <b>Правила автоответов</b>\n\n" + "\n".join(lines),
                parse_mode="HTML",
                reply_markup=MAIN_MENU,
            )
            return

        if action in {"pause", "resume"} and len(data) == 3:
            try:
                item = await acc.items.get(item_id=data[2])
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

    # Единый обработчик ввода мастера. Зарегистрирован только для сообщений,
    # когда у пользователя действительно есть активный шаг.

    @dp.message(
        lambda m: bool(
            m.from_user
            and m.from_user.id in pending
            and m.text
        )
    )
    async def wizard_input(message: Message, acc: Any) -> None:
        user_id = message.from_user.id
        if not is_admin(user_id):
            return

        value = (message.text or "").strip()
        if not value:
            return

        if value == "❌ Отмена":
            await cancel(message, user_id)
            return

        state = pending.get(user_id)
        if not state:
            return

        step = state.get("step")

        if step == "game_search":
            if len(value) < 2:
                await message.answer("Введи хотя бы два символа.")
                return
            await show_games(message, user_id, value, acc)
            return

        if step == "field":
            index = state["field_index"]
            field = state["fields"][index]
            validation = getattr(field, "validation", None)

            if validation and validation.min_length and len(value) < validation.min_length:
                await message.answer(f"Минимум {validation.min_length} символов.")
                return
            if validation and validation.max_length and len(value) > validation.max_length:
                await message.answer(f"Максимум {validation.max_length} символов.")
                return

            state["field_values"][field.id] = value
            state["field_index"] += 1
            await ask_next_field(message, user_id)
            return

        if step == "name":
            if len(value) < 3 or len(value) > 100:
                await message.answer("Название должно содержать от 3 до 100 символов.")
                return
            state["name"] = value
            state["step"] = "description"
            await message.answer(
                "📝 <b>Описание объявления</b>\n\nНапиши подробное описание.",
                parse_mode="HTML",
                reply_markup=CANCEL_KEYBOARD,
            )
            return

        if step == "description":
            if len(value) < 5 or len(value) > 5000:
                await message.answer("Описание должно содержать от 5 до 5000 символов.")
                return
            state["description"] = value
            state["step"] = "price"
            await message.answer(
                "💰 <b>Цена объявления</b>\n\n"
                "Введи цену числом. Например: 150 или 499.99.",
                parse_mode="HTML",
                reply_markup=CANCEL_KEYBOARD,
            )
            return

        if step == "price":
            try:
                price = Decimal(value.replace(",", "."))
                if not price.is_finite() or price <= 0:
                    raise InvalidOperation
                if price.as_tuple().exponent < -2:
                    await message.answer("Используй не более двух знаков после запятой.")
                    return
            except InvalidOperation:
                await message.answer("Введи корректную цену больше нуля.")
                return

            state["price"] = format(price, "f")
            state["photos"] = []
            state["step"] = "photos"

            await message.answer(
                "🖼 <b>Фотографии объявления</b>\n\n"
                "Отправь хотя бы одну фотографию товара.\n"
                "Можно добавить до 10 фотографий.\n\n"
                "Когда закончишь, нажми «Готово».",
                parse_mode="HTML",
                reply_markup=inline([
                    [("✅ Готово", "ui:photos_done")],
                    [("❌ Отмена", "ui:cancel")],
                ]),
            )
            return
            

        await message.answer(
            "Неизвестный шаг. Нажми «❌ Отмена» и начни заново.",
            reply_markup=CANCEL_KEYBOARD,
        )
