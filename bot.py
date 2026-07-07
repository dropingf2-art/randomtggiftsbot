import os
import random
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import telebot
from telebot import types


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "prezents.db"


def load_env() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(item.strip())
    for item in os.getenv("ADMIN_IDS", "").replace(";", ",").split(",")
    if item.strip().isdigit()
}
START_BALANCE = int(os.getenv("START_BALANCE", "500"))
DAILY_BONUS = int(os.getenv("DAILY_BONUS", "250"))

if not BOT_TOKEN or BOT_TOKEN.startswith("123456") or "PASTE_TOKEN" in BOT_TOKEN:
    raise SystemExit(
        "Добавь настоящий BOT_TOKEN в файл .env. Пример есть в .env.example"
    )

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")


@dataclass(frozen=True)
class Prize:
    title: str
    icon: str
    value: int
    weight: int


@dataclass(frozen=True)
class Case:
    code: str
    title: str
    icon: str
    price: int
    accent: str
    prizes: tuple[Prize, ...]


CASES = {
    "neon": Case(
        code="neon",
        title="Neon Box",
        icon="💠",
        price=100,
        accent="быстрый старт и частые подарки",
        prizes=(
            Prize("Sticker Pack", "🎟", 30, 420),
            Prize("Mini Gift", "🎁", 80, 290),
            Prize("Star Drop", "⭐", 140, 180),
            Prize("Premium Shard", "💎", 280, 85),
            Prize("Neon Jackpot", "👑", 900, 25),
        ),
    ),
    "royale": Case(
        code="royale",
        title="Royale Case",
        icon="🎰",
        price=300,
        accent="крупнее ставки, сочнее редкости",
        prizes=(
            Prize("Soft Gift", "🎀", 120, 380),
            Prize("Star Gift", "🌟", 260, 280),
            Prize("Rare Present", "🎁", 520, 190),
            Prize("Royal Crystal", "💎", 950, 110),
            Prize("Crown Drop", "👑", 2200, 40),
        ),
    ),
    "diamond": Case(
        code="diamond",
        title="Diamond Vault",
        icon="💎",
        price=800,
        accent="дорогой кейс для охоты за топ-дропом",
        prizes=(
            Prize("Crystal Dust", "✨", 300, 360),
            Prize("Vault Gift", "🎁", 720, 270),
            Prize("Diamond Prize", "💎", 1500, 210),
            Prize("Legend Box", "🏆", 3200, 120),
            Prize("Mythic Gift", "🔥", 8000, 40),
        ),
    ),
}


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                balance INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_daily_at TEXT
            );

            CREATE TABLE IF NOT EXISTS inventory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                prize_title TEXT NOT NULL,
                prize_icon TEXT NOT NULL,
                value INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'available',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS openings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                case_code TEXT NOT NULL,
                prize_title TEXT NOT NULL,
                prize_icon TEXT NOT NULL,
                prize_value INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                inventory_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                decided_at TEXT,
                admin_id INTEGER
            );
            """
        )


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat()


def pretty_time(iso_value: str | None) -> str:
    if not iso_value:
        return "никогда"
    return datetime.fromisoformat(iso_value).strftime("%d.%m %H:%M")


def ensure_user(message_or_user) -> sqlite3.Row:
    user = message_or_user.from_user if hasattr(message_or_user, "from_user") else message_or_user
    with db() as conn:
        existing = conn.execute(
            "SELECT * FROM users WHERE user_id = ?", (user.id,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
                (user.username, user.first_name, user.id),
            )
            return conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user.id,)
            ).fetchone()

        conn.execute(
            """
            INSERT INTO users (user_id, username, first_name, balance, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user.id, user.username, user.first_name, START_BALANCE, now_iso()),
        )
        return conn.execute("SELECT * FROM users WHERE user_id = ?", (user.id,)).fetchone()


def add_balance(user_id: int, amount: int) -> None:
    with db() as conn:
        conn.execute(
            "UPDATE users SET balance = balance + ? WHERE user_id = ?",
            (amount, user_id),
        )


def spend_balance(user_id: int, amount: int) -> bool:
    with db() as conn:
        user = conn.execute(
            "SELECT balance FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if not user or user["balance"] < amount:
            return False
        conn.execute(
            "UPDATE users SET balance = balance - ? WHERE user_id = ?",
            (amount, user_id),
        )
        return True


def choose_prize(case: Case) -> Prize:
    total = sum(prize.weight for prize in case.prizes)
    ticket = secrets.randbelow(total) + 1
    cursor = 0
    for prize in case.prizes:
        cursor += prize.weight
        if ticket <= cursor:
            return prize
    return case.prizes[-1]


def keyboard_main() -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🎁 Кейсы", callback_data="menu:cases"),
        types.InlineKeyboardButton("💼 Инвентарь", callback_data="menu:inventory"),
        types.InlineKeyboardButton("🧾 История", callback_data="menu:history"),
        types.InlineKeyboardButton("⚡ Бонус", callback_data="daily"),
    )
    kb.add(types.InlineKeyboardButton("📤 Вывод", callback_data="menu:withdraw"))
    return kb


def keyboard_cases() -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup(row_width=1)
    for case in CASES.values():
        kb.add(
            types.InlineKeyboardButton(
                f"{case.icon} {case.title} · {case.price} монет",
                callback_data=f"case:{case.code}",
            )
        )
    kb.add(types.InlineKeyboardButton("← Назад", callback_data="menu:home"))
    return kb


def keyboard_case(case: Case) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton(
            f"Открыть за {case.price} монет", callback_data=f"open:{case.code}"
        )
    )
    kb.add(types.InlineKeyboardButton("← К кейсам", callback_data="menu:cases"))
    return kb


def home_text(user: sqlite3.Row) -> str:
    return (
        f"<b>🎁 PrezentsBot</b>\n"
        f"<i>Демо-кейсы с подарками, инвентарем и заявками на вывод.</i>\n\n"
        f"Баланс: <b>{user['balance']} монет</b>\n"
        f"Игрок: <b>{user['first_name'] or 'Player'}</b>\n\n"
        f"Выбирай кейс, смотри дроп и собирай подарки в инвентаре."
    )


def send_or_edit(chat_id: int, message_id: int | None, text: str, kb=None) -> None:
    if message_id:
        bot.edit_message_text(text, chat_id, message_id, reply_markup=kb)
    else:
        bot.send_message(chat_id, text, reply_markup=kb)


@bot.message_handler(commands=["start"])
def cmd_start(message: types.Message) -> None:
    user = ensure_user(message)
    bot.send_message(message.chat.id, home_text(user), reply_markup=keyboard_main())


@bot.message_handler(commands=["admin"])
def cmd_admin(message: types.Message) -> None:
    ensure_user(message)
    if message.from_user.id not in ADMIN_IDS:
        bot.reply_to(message, "Админка доступна только владельцу.")
        return

    with db() as conn:
        users_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        pending = conn.execute(
            "SELECT COUNT(*) AS c FROM withdrawals WHERE status = 'pending'"
        ).fetchone()["c"]
        openings = conn.execute("SELECT COUNT(*) AS c FROM openings").fetchone()["c"]

    bot.send_message(
        message.chat.id,
        f"<b>Админ-панель</b>\n\n"
        f"Игроков: <b>{users_count}</b>\n"
        f"Открытий: <b>{openings}</b>\n"
        f"Заявок на вывод: <b>{pending}</b>",
    )


@bot.callback_query_handler(func=lambda call: call.data == "menu:home")
def cb_home(call: types.CallbackQuery) -> None:
    user = ensure_user(call)
    bot.answer_callback_query(call.id)
    send_or_edit(call.message.chat.id, call.message.message_id, home_text(user), keyboard_main())


@bot.callback_query_handler(func=lambda call: call.data == "menu:cases")
def cb_cases(call: types.CallbackQuery) -> None:
    ensure_user(call)
    lines = ["<b>🎁 Витрина кейсов</b>", ""]
    for case in CASES.values():
        lines.append(
            f"{case.icon} <b>{case.title}</b> · {case.price} монет\n"
            f"<i>{case.accent}</i>"
        )
    bot.answer_callback_query(call.id)
    send_or_edit(call.message.chat.id, call.message.message_id, "\n\n".join(lines), keyboard_cases())


@bot.callback_query_handler(func=lambda call: call.data.startswith("case:"))
def cb_case(call: types.CallbackQuery) -> None:
    ensure_user(call)
    code = call.data.split(":", 1)[1]
    case = CASES.get(code)
    if not case:
        bot.answer_callback_query(call.id, "Кейс не найден")
        return

    prize_lines = [
        f"{prize.icon} {prize.title} · ценность {prize.value}"
        for prize in case.prizes
    ]
    text = (
        f"{case.icon} <b>{case.title}</b>\n"
        f"<i>{case.accent}</i>\n\n"
        f"Цена открытия: <b>{case.price} монет</b>\n\n"
        f"<b>Внутри может выпасть:</b>\n" + "\n".join(prize_lines)
    )
    bot.answer_callback_query(call.id)
    send_or_edit(call.message.chat.id, call.message.message_id, text, keyboard_case(case))


@bot.callback_query_handler(func=lambda call: call.data.startswith("open:"))
def cb_open(call: types.CallbackQuery) -> None:
    user = ensure_user(call)
    code = call.data.split(":", 1)[1]
    case = CASES.get(code)
    if not case:
        bot.answer_callback_query(call.id, "Кейс не найден")
        return

    if not spend_balance(user["user_id"], case.price):
        bot.answer_callback_query(call.id, "Не хватает монет", show_alert=True)
        return

    bot.answer_callback_query(call.id, "Открываем...")
    frames = [
        f"{case.icon} <b>{case.title}</b>\n\n▰▱▱▱▱ Подключаем витрину...",
        f"{case.icon} <b>{case.title}</b>\n\n▰▰▱▱▱ Перемешиваем подарки...",
        f"{case.icon} <b>{case.title}</b>\n\n▰▰▰▱▱ Проверяем редкость...",
        f"{case.icon} <b>{case.title}</b>\n\n▰▰▰▰▱ Почти готово...",
        f"{case.icon} <b>{case.title}</b>\n\n▰▰▰▰▰ Открываем!",
    ]
    for frame in frames:
        bot.edit_message_text(frame, call.message.chat.id, call.message.message_id)
        time.sleep(0.55)

    prize = choose_prize(case)
    with db() as conn:
        conn.execute(
            """
            INSERT INTO inventory (user_id, prize_title, prize_icon, value, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user["user_id"], prize.title, prize.icon, prize.value, now_iso()),
        )
        conn.execute(
            """
            INSERT INTO openings (user_id, case_code, prize_title, prize_icon, prize_value, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user["user_id"], case.code, prize.title, prize.icon, prize.value, now_iso()),
        )
        fresh = conn.execute(
            "SELECT balance FROM users WHERE user_id = ?", (user["user_id"],)
        ).fetchone()

    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("Открыть еще", callback_data=f"open:{case.code}"),
        types.InlineKeyboardButton("К кейсам", callback_data="menu:cases"),
    )
    kb.add(types.InlineKeyboardButton("В инвентарь", callback_data="menu:inventory"))

    text = (
        f"<b>Выпало!</b>\n\n"
        f"{prize.icon} <b>{prize.title}</b>\n"
        f"Ценность: <b>{prize.value}</b>\n\n"
        f"Остаток баланса: <b>{fresh['balance']} монет</b>"
    )
    bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb)


@bot.callback_query_handler(func=lambda call: call.data == "daily")
def cb_daily(call: types.CallbackQuery) -> None:
    user = ensure_user(call)
    last_daily = user["last_daily_at"]
    now = datetime.utcnow()
    if last_daily:
        last = datetime.fromisoformat(last_daily)
        next_bonus = last + timedelta(hours=20)
        if now < next_bonus:
            wait = next_bonus - now
            hours = int(wait.total_seconds() // 3600)
            minutes = int((wait.total_seconds() % 3600) // 60)
            bot.answer_callback_query(
                call.id,
                f"Бонус будет через {hours}ч {minutes}м",
                show_alert=True,
            )
            return

    with db() as conn:
        conn.execute(
            "UPDATE users SET balance = balance + ?, last_daily_at = ? WHERE user_id = ?",
            (DAILY_BONUS, now_iso(), user["user_id"]),
        )
        fresh = conn.execute(
            "SELECT * FROM users WHERE user_id = ?", (user["user_id"],)
        ).fetchone()

    bot.answer_callback_query(call.id, f"+{DAILY_BONUS} монет")
    send_or_edit(call.message.chat.id, call.message.message_id, home_text(fresh), keyboard_main())


@bot.callback_query_handler(func=lambda call: call.data == "menu:inventory")
def cb_inventory(call: types.CallbackQuery) -> None:
    user = ensure_user(call)
    with db() as conn:
        items = conn.execute(
            """
            SELECT * FROM inventory
            WHERE user_id = ? AND status = 'available'
            ORDER BY id DESC LIMIT 12
            """,
            (user["user_id"],),
        ).fetchall()

    if not items:
        text = "<b>💼 Инвентарь пуст</b>\n\nОткрой кейс, и подарки появятся здесь."
    else:
        lines = ["<b>💼 Твой инвентарь</b>", ""]
        total = 0
        for item in items:
            total += item["value"]
            lines.append(
                f"#{item['id']} {item['prize_icon']} <b>{item['prize_title']}</b> "
                f"· {item['value']} · {pretty_time(item['created_at'])}"
            )
        lines.append(f"\nСуммарная ценность видимых подарков: <b>{total}</b>")
        text = "\n".join(lines)

    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("📤 Вывод", callback_data="menu:withdraw"),
        types.InlineKeyboardButton("← Назад", callback_data="menu:home"),
    )
    bot.answer_callback_query(call.id)
    send_or_edit(call.message.chat.id, call.message.message_id, text, kb)


@bot.callback_query_handler(func=lambda call: call.data == "menu:history")
def cb_history(call: types.CallbackQuery) -> None:
    user = ensure_user(call)
    with db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM openings
            WHERE user_id = ?
            ORDER BY id DESC LIMIT 10
            """,
            (user["user_id"],),
        ).fetchall()

    if not rows:
        text = "<b>🧾 История пустая</b>\n\nПервые открытия появятся здесь."
    else:
        lines = ["<b>🧾 Последние открытия</b>", ""]
        for row in rows:
            case = CASES.get(row["case_code"])
            case_name = case.title if case else row["case_code"]
            lines.append(
                f"{row['prize_icon']} <b>{row['prize_title']}</b> "
                f"из {case_name} · {row['prize_value']} · {pretty_time(row['created_at'])}"
            )
        text = "\n".join(lines)

    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("← Назад", callback_data="menu:home"))
    bot.answer_callback_query(call.id)
    send_or_edit(call.message.chat.id, call.message.message_id, text, kb)


@bot.callback_query_handler(func=lambda call: call.data == "menu:withdraw")
def cb_withdraw_menu(call: types.CallbackQuery) -> None:
    user = ensure_user(call)
    with db() as conn:
        items = conn.execute(
            """
            SELECT * FROM inventory
            WHERE user_id = ? AND status = 'available'
            ORDER BY value DESC, id DESC LIMIT 8
            """,
            (user["user_id"],),
        ).fetchall()

    kb = types.InlineKeyboardMarkup(row_width=1)
    if items:
        for item in items:
            kb.add(
                types.InlineKeyboardButton(
                    f"{item['prize_icon']} {item['prize_title']} · {item['value']}",
                    callback_data=f"withdraw:{item['id']}",
                )
            )
        text = (
            "<b>📤 Вывод подарка</b>\n\n"
            "Выбери подарок. Бот создаст заявку, а админ вручную примет или отклонит ее."
        )
    else:
        text = (
            "<b>📤 Вывод пока недоступен</b>\n\n"
            "В инвентаре нет доступных подарков."
        )
    kb.add(types.InlineKeyboardButton("← Назад", callback_data="menu:home"))
    bot.answer_callback_query(call.id)
    send_or_edit(call.message.chat.id, call.message.message_id, text, kb)


@bot.callback_query_handler(func=lambda call: call.data.startswith("withdraw:"))
def cb_withdraw_create(call: types.CallbackQuery) -> None:
    user = ensure_user(call)
    item_id = int(call.data.split(":", 1)[1])
    with db() as conn:
        item = conn.execute(
            """
            SELECT * FROM inventory
            WHERE id = ? AND user_id = ? AND status = 'available'
            """,
            (item_id, user["user_id"]),
        ).fetchone()
        if not item:
            bot.answer_callback_query(call.id, "Подарок уже недоступен", show_alert=True)
            return

        cursor = conn.execute(
            """
            INSERT INTO withdrawals (user_id, inventory_id, created_at)
            VALUES (?, ?, ?)
            """,
            (user["user_id"], item_id, now_iso()),
        )
        withdrawal_id = cursor.lastrowid
        conn.execute("UPDATE inventory SET status = 'pending' WHERE id = ?", (item_id,))

    bot.answer_callback_query(call.id, "Заявка создана")
    username = f"@{call.from_user.username}" if call.from_user.username else "без username"
    admin_kb = types.InlineKeyboardMarkup(row_width=2)
    admin_kb.add(
        types.InlineKeyboardButton("✅ Принять", callback_data=f"admin_withdraw:approve:{withdrawal_id}"),
        types.InlineKeyboardButton("❌ Отклонить", callback_data=f"admin_withdraw:reject:{withdrawal_id}"),
    )
    admin_text = (
        f"<b>Новая заявка на вывод #{withdrawal_id}</b>\n\n"
        f"Игрок: <b>{call.from_user.first_name}</b> ({username})\n"
        f"ID: <code>{user['user_id']}</code>\n"
        f"Подарок: {item['prize_icon']} <b>{item['prize_title']}</b>\n"
        f"Ценность: <b>{item['value']}</b>"
    )
    for admin_id in ADMIN_IDS:
        try:
            bot.send_message(admin_id, admin_text, reply_markup=admin_kb)
        except telebot.apihelper.ApiTelegramException:
            pass

    text = (
        f"<b>Заявка #{withdrawal_id} создана</b>\n\n"
        f"{item['prize_icon']} <b>{item['prize_title']}</b>\n"
        f"Статус: <b>на проверке</b>\n\n"
        f"Админ получит уведомление и обработает вывод вручную."
    )
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("← В меню", callback_data="menu:home"))
    send_or_edit(call.message.chat.id, call.message.message_id, text, kb)


@bot.callback_query_handler(func=lambda call: call.data.startswith("admin_withdraw:"))
def cb_admin_withdraw(call: types.CallbackQuery) -> None:
    ensure_user(call)
    if call.from_user.id not in ADMIN_IDS:
        bot.answer_callback_query(call.id, "Нет доступа", show_alert=True)
        return

    _, action, withdrawal_id_raw = call.data.split(":", 2)
    withdrawal_id = int(withdrawal_id_raw)
    new_status = "approved" if action == "approve" else "rejected"

    with db() as conn:
        row = conn.execute(
            """
            SELECT w.*, i.prize_title, i.prize_icon, i.value
            FROM withdrawals w
            JOIN inventory i ON i.id = w.inventory_id
            WHERE w.id = ? AND w.status = 'pending'
            """,
            (withdrawal_id,),
        ).fetchone()
        if not row:
            bot.answer_callback_query(call.id, "Заявка уже обработана", show_alert=True)
            return

        conn.execute(
            """
            UPDATE withdrawals
            SET status = ?, decided_at = ?, admin_id = ?
            WHERE id = ?
            """,
            (new_status, now_iso(), call.from_user.id, withdrawal_id),
        )
        inventory_status = "withdrawn" if new_status == "approved" else "available"
        conn.execute(
            "UPDATE inventory SET status = ? WHERE id = ?",
            (inventory_status, row["inventory_id"]),
        )

    if new_status == "approved":
        user_text = (
            f"<b>✅ Заявка #{withdrawal_id} принята</b>\n\n"
            f"{row['prize_icon']} <b>{row['prize_title']}</b>\n"
            f"Админ обработает подарок вручную."
        )
        admin_text = f"✅ Заявка #{withdrawal_id} принята."
    else:
        user_text = (
            f"<b>❌ Заявка #{withdrawal_id} отклонена</b>\n\n"
            f"{row['prize_icon']} <b>{row['prize_title']}</b> вернулся в инвентарь."
        )
        admin_text = f"❌ Заявка #{withdrawal_id} отклонена."

    try:
        bot.send_message(row["user_id"], user_text)
    except telebot.apihelper.ApiTelegramException:
        pass

    bot.answer_callback_query(call.id, "Готово")
    bot.edit_message_text(admin_text, call.message.chat.id, call.message.message_id)


def main() -> None:
    init_db()
    print("PrezentsBot запущен. Нажми Ctrl+C для остановки.")
    bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=30)


if __name__ == "__main__":
    main()
