
import os
import sqlite3
import logging
from datetime import date
import telebot
from telebot import types

# ================= НАСТРОЙКИ =================

TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise ValueError("Не найден BOT_TOKEN в переменных Dada Cloud")

bot = telebot.TeleBot(TOKEN)

ADMIN_IDS = {1187266232, 655226511}
DB_NAME = "wpbpvz.db"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

# Состояния пользователей
states = {}
selected_pvz = {}
admin_selected_pvz = {}

INCOME = [
    "Выдача заказов",
    "Приёмка товаров",
    "Переупаковка",
    "Рейтинг ПВЗ",
    "Рекламные экраны",
    "Другие доходы"
]

EXPENSE = [
    "Аренда",
    "Коммунальные услуги",
    "Зарплата",
    "Налоги и взносы",
    "Интернет",
    "Хозяйственные расходы",
    "Ремонт",
    "Прочие расходы"
]

# ================= БАЗА ДАННЫХ =================

def db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT
        )
        """)

        c.execute("""
        CREATE TABLE IF NOT EXISTS pvz (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            address TEXT,
            archived INTEGER DEFAULT 0
        )
        """)

        c.execute("""
        CREATE TABLE IF NOT EXISTS operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            pvz_id INTEGER,
            kind TEXT,
            category TEXT,
            amount REAL,
            month TEXT
        )
        """)

def register_user(user):
    with db() as c:
        c.execute(
            "INSERT OR IGNORE INTO users VALUES (?, ?)",
            (user.id, user.username or "")
        )

def money(value):
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")

# ================= МЕНЮ =================

def main_menu(uid):
    m = types.ReplyKeyboardMarkup(resize_keyboard=True)
    m.row("🏢 Мои ПВЗ", "➕ Добавить ПВЗ")
    m.row("📊 Общий отчёт", "💰 Добавить операцию")
    m.row("📈 Мотивация WB", "📝 Помощь с тикетами")
    m.row("🚀 Открытие ПВЗ", "❓ Помощь")

    if uid in ADMIN_IDS:
        m.row("🛠 Админ-панель")

    return m

def inline_menu():
    m = types.InlineKeyboardMarkup()
    m.add(types.InlineKeyboardButton(
        "🏢 Мои ПВЗ", callback_data="my_pvz"))
    m.add(types.InlineKeyboardButton(
        "📊 Общий отчёт", callback_data="report"))
    m.add(types.InlineKeyboardButton(
        "📝 Шаблоны тикетов", callback_data="tickets"))
    return m

def send_home(message):
    uid = message.from_user.id
    bot.send_message(
        message.chat.id,
        "Финансовый помощник собственника ПВЗ Wildberries.\n\nВыберите нужный раздел:",
        reply_markup=main_menu(uid)
    )

@bot.message_handler(commands=["start"])
def start(message):
    register_user(message.from_user)
    send_home(message)

# ================= ПВЗ =================

def get_pvz(uid):
    with db() as c:
        return c.execute(
            "SELECT * FROM pvz WHERE user_id=? AND archived=0",
            (uid,)
        ).fetchall()

def pvz_keyboard(uid):
    m = types.InlineKeyboardMarkup()
    rows = get_pvz(uid)

    for p in rows:
        m.add(types.InlineKeyboardButton(
            f"🏢 {p['name']}",
            callback_data=f"pvz_{p['id']}"
        ))

    return m

@bot.message_handler(func=lambda m: m.text == "➕ Добавить ПВЗ")
def add_pvz(message):
    states[message.from_user.id] = {"step": "pvz_name"}
    bot.send_message(message.chat.id, "Введите название ПВЗ:")

@bot.message_handler(func=lambda m: m.text == "🏢 Мои ПВЗ")
def my_pvz(message):
    uid = message.from_user.id
    rows = get_pvz(uid)

    if not rows:
        bot.send_message(message.chat.id, "У вас пока нет добавленных ПВЗ.")
        return

    bot.send_message(
        message.chat.id,
        "Ваши пункты выдачи:",
        reply_markup=pvz_keyboard(uid)
    )

# ================= ОТЧЁТЫ =================

def report_text(uid, pvz_id=None):
    with db() as c:
        if pvz_id:
            rows = c.execute("""
                SELECT kind, SUM(amount) total
                FROM operations
                WHERE user_id=? AND pvz_id=?
                GROUP BY kind
            """, (uid, pvz_id)).fetchall()
        else:
            rows = c.execute("""
                SELECT kind, SUM(amount) total
                FROM operations
                WHERE user_id=?
                GROUP BY kind
            """, (uid,)).fetchall()

    income = sum(r["total"] or 0 for r in rows if r["kind"] == "income")
    expense = sum(r["total"] or 0 for r in rows if r["kind"] == "expense")

    return (
        "📊 ФИНАНСОВЫЙ ОТЧЁТ\n\n"
        f"💰 Доходы: {money(income)} ₽\n"
        f"💸 Расходы: {money(expense)} ₽\n"
        f"━━━━━━━━━━━━\n"
        f"📈 Прибыль: {money(income-expense)} ₽"
    )

@bot.message_handler(func=lambda m: m.text == "📊 Общий отчёт")
def total_report(message):
    bot.send_message(
        message.chat.id,
        report_text(message.from_user.id)
    )

# ================= ОПЕРАЦИИ =================

@bot.message_handler(func=lambda m: m.text == "💰 Добавить операцию")
def operation_start(message):
    rows = get_pvz(message.from_user.id)

    if not rows:
        bot.send_message(message.chat.id, "Сначала добавьте ПВЗ.")
        return

    bot.send_message(
        message.chat.id,
        "Выберите ПВЗ:",
        reply_markup=pvz_keyboard(message.from_user.id)
    )
    states[message.from_user.id] = {"step": "operation_pvz"}

def choose_operation(uid, kind, category):
    states[uid] = {
        "step": "operation_amount",
        "kind": kind,
        "category": category,
        "pvz_id": selected_pvz.get(uid)
    }

# ================= МОТИВАЦИЯ =================

@bot.message_handler(func=lambda m: m.text == "📈 Мотивация WB")
def motivation(message):
    states[message.from_user.id] = {"step": "motivation"}
    bot.send_message(
        message.chat.id,
        "Введите сумму мотивации Wildberries в рублях:"
    )

# ================= ТИКЕТЫ =================

TICKETS = {
    "stuck": (
        "ЗАВИСШИЙ ШК\n\n"
        "Здравствуйте!\n"
        "Прошу проверить статус ШК заказа.\n"
        "ШК: [укажите ШК]\n"
        "Дата: [укажите дату]\n"
        "Проблема: заказ завис в системе.\n"
        "Прошу провести проверку и помочь решить вопрос."
    ),
    "sub": (
        "ПОДМЕНА\n\n"
        "Здравствуйте!\n"
        "Прошу провести проверку по факту возможной подмены.\n"
        "ШК: [укажите ШК]\n"
        "Описание ситуации: [укажите подробности]\n"
        "Прошу разобраться и предоставить решение."
    ),
    "defect": (
        "БРАК\n\n"
        "Здравствуйте!\n"
        "Прошу проверить товар по факту обнаружения брака.\n"
        "ШК: [укажите ШК]\n"
        "Описание дефекта: [укажите дефект]\n"
        "Прошу провести проверку."
    )
}

@bot.message_handler(func=lambda m: m.text == "📝 Помощь с тикетами")
def tickets(message):
    m = types.InlineKeyboardMarkup()
    m.add(types.InlineKeyboardButton("Зависший ШК", callback_data="ticket_stuck"))
    m.add(types.InlineKeyboardButton("Подмена", callback_data="ticket_sub"))
    m.add(types.InlineKeyboardButton("Брак", callback_data="ticket_defect"))
    bot.send_message(message.chat.id, "Выберите тему тикета:", reply_markup=m)

# ================= ОТКРЫТИЕ ПВЗ =================

@bot.message_handler(func=lambda m: m.text == "🚀 Открытие ПВЗ")
def opening(message):
    bot.send_message(
        message.chat.id,
        "🚀 СОПРОВОЖДЕНИЕ ОТКРЫТИЯ ПВЗ\n\n"
        "Помогаем пройти путь от идеи до запуска:\n"
        "• Подбор помещения\n"
        "• Подготовка документов\n"
        "• Ремонт и оборудование\n"
        "• Подготовка к открытию\n\n"
        "Для получения консультации напишите администратору."
    )

@bot.message_handler(func=lambda m: m.text == "❓ Помощь")
def help_message(message):
    bot.send_message(
        message.chat.id,
        "WBPVZbot — финансовый помощник собственника ПВЗ.\n"
        "Используйте кнопки главного меню для работы."
    )

# ================= АДМИНКА =================

@bot.message_handler(func=lambda m: m.text == "🛠 Админ-панель")
def admin_panel(message):
    if message.from_user.id not in ADMIN_IDS:
        return

    m = types.InlineKeyboardMarkup()
    m.add(types.InlineKeyboardButton("👥 Пользователи", callback_data="admin_users"))
    m.add(types.InlineKeyboardButton("🏢 Все ПВЗ", callback_data="admin_pvz"))
    m.add(types.InlineKeyboardButton("📊 Общий отчёт", callback_data="admin_report"))

    bot.send_message(message.chat.id, "АДМИН-ПАНЕЛЬ", reply_markup=m)

# ================= ОБРАБОТКА ТЕКСТА =================

@bot.message_handler(content_types=["text"])
def text_handler(message):
    uid = message.from_user.id
    state = states.get(uid)

    if not state:
        return

    step = state.get("step")

    if step == "pvz_name":
        state["name"] = message.text
        state["step"] = "pvz_address"
        bot.send_message(message.chat.id, "Введите адрес ПВЗ:")
        return

    if step == "pvz_address":
        with db() as c:
            c.execute(
                "INSERT INTO pvz (user_id,name,address) VALUES (?,?,?)",
                (uid, state["name"], message.text)
            )
        states.pop(uid, None)
        bot.send_message(message.chat.id, "✅ ПВЗ добавлен!", reply_markup=main_menu(uid))
        return

    if step == "operation_amount":
        try:
            amount = float(message.text.replace(",", ".").replace(" ", ""))
            if amount <= 0:
                raise ValueError
        except ValueError:
            bot.send_message(message.chat.id, "Введите положительную сумму числом.")
            return

        with db() as c:
            c.execute("""
                INSERT INTO operations
                (user_id,pvz_id,kind,category,amount,month)
                VALUES (?,?,?,?,?,?)
            """, (
                uid, state["pvz_id"], state["kind"],
                state["category"], amount, date.today().strftime("%Y-%m")
            ))

        states.pop(uid, None)
        bot.send_message(message.chat.id, "✅ Операция сохранена!")
        return

    if step == "motivation":
        try:
            amount = float(message.text.replace(",", ".").replace(" ", ""))
            if amount < 0:
                raise ValueError
        except ValueError:
            bot.send_message(message.chat.id, "Введите корректную сумму.")
            return

        states.pop(uid, None)
        bot.send_message(
            message.chat.id,
            f"💰 Указанная сумма мотивации: {money(amount)} ₽\n\n"
            "Для точного расчёта выплаты WB необходимо добавить тарифы и показатели вашего ПВЗ."
        )
        return

# ================= CALLBACKS =================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    uid = call.from_user.id
    data = call.data

    bot.answer_callback_query(call.id)

    if data == "my_pvz":
        bot.send_message(uid, "Ваши ПВЗ:", reply_markup=pvz_keyboard(uid))
        return

    if data == "report":
        bot.send_message(uid, report_text(uid))
        return

    if data == "tickets":
        bot.send_message(uid, "Откройте раздел «Помощь с тикетами».")
        return

    if data.startswith("ticket_"):
        key = data.replace("ticket_", "")
        if key in TICKETS:
            bot.send_message(uid, TICKETS[key])
        return

    if data.startswith("pvz_"):
        try:
            pid = int(data.split("_")[1])
        except ValueError:
            return

        with db() as c:
            p = c.execute(
                "SELECT * FROM pvz WHERE id=? AND user_id=? AND archived=0",
                (pid, uid)
            ).fetchone()

        if not p:
            bot.send_message(uid, "ПВЗ не найден.")
            return

        selected_pvz[uid] = pid
        states[uid] = {"step": "operation_category"}

        m = types.InlineKeyboardMarkup()
        m.add(types.InlineKeyboardButton("➕ Доход", callback_data="kind_income"))
        m.add(types.InlineKeyboardButton("➖ Расход", callback_data="kind_expense"))
        m.add(types.InlineKeyboardButton("🗑 Удалить ПВЗ", callback_data=f"delete_{pid}"))

        bot.send_message(
            uid,
            f"🏢 {p['name']}\n{p['address']}\n\nВыберите действие:",
            reply_markup=m
        )
        return

    if data in ("kind_income", "kind_expense"):
        kind = data.replace("kind_", "")
        categories = INCOME if kind == "income" else EXPENSE
        m = types.InlineKeyboardMarkup()

        for i, category in enumerate(categories):
            m.add(types.InlineKeyboardButton(
                category, callback_data=f"cat_{kind}_{i}"
            ))

        bot.send_message(uid, "Выберите категорию:", reply_markup=m)
        return

    if data.startswith("cat_"):
        parts = data.split("_")
        kind = parts[1]
        index = int(parts[2])
        categories = INCOME if kind == "income" else EXPENSE

        if index >= len(categories) or uid not in selected_pvz:
            return

        choose_operation(uid, kind, categories[index])
        bot.send_message(uid, "Введите сумму в рублях:")
        return

    if data.startswith("delete_"):
        pid = int(data.split("_")[1])
        with db() as c:
            c.execute(
                "UPDATE pvz SET archived=1 WHERE id=? AND user_id=?",
                (pid, uid)
            )
        selected_pvz.pop(uid, None)
        bot.send_message(uid, "✅ ПВЗ перемещён в архив.")
        return

    if uid not in ADMIN_IDS:
        return

    if data == "admin_users":
        with db() as c:
            count = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        bot.send_message(uid, f"👥 Пользователей: {count}")
        return

    if data == "admin_pvz":
        with db() as c:
            rows = c.execute(
                "SELECT id,name,address,user_id FROM pvz WHERE archived=0"
            ).fetchall()

        if not rows:
            bot.send_message(uid, "ПВЗ пока нет.")
            return

        for p in rows:
            bot.send_message(
                uid,
                f"ПВЗ #{p['id']}: {p['name']}\n"
                f"Адрес: {p['address']}\n"
                f"Владелец ID: {p['user_id']}"
            )
        return

    if data == "admin_report":
        with db() as c:
            users = c.execute("SELECT user_id FROM users").fetchall()

        income = 0
        expense = 0

        with db() as c:
            rows = c.execute(
                "SELECT kind,SUM(amount) total FROM operations GROUP BY kind"
            ).fetchall()

        for r in rows:
            if r["kind"] == "income":
                income = r["total"] or 0
            else:
                expense = r["total"] or 0

        bot.send_message(
            uid,
            f"📊 ВСЕ ПВЗ\n\nДоходы: {money(income)} ₽\n"
            f"Расходы: {money(expense)} ₽\n"
            f"Прибыль: {money(income-expense)} ₽"
        )

# ================= ЗАПУСК =================

if __name__ == "__main__":
    init_db()
    log.info("WBPVZbot запущен")
    bot.infinity_polling(
        skip_pending=True,
        timeout=30,
        long_polling_timeout=30
    )
