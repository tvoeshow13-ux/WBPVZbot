
import os
import re
import json
import time
import html
import sqlite3
import logging
import threading
import traceback
from datetime import datetime

import telebot
from telebot import types
from openai import OpenAI


# =========================================================
# 1. НАСТРОЙКИ
# =========================================================

TOKEN = os.getenv("BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

if not TOKEN:
    raise RuntimeError("Не найдена переменная BOT_TOKEN в DADA Cloud")

if not OPENAI_API_KEY:
    logging.warning("OPENAI_API_KEY отсутствует. ИИ временно отключён.")

ADMIN_IDS = {1187266232, 655226511}

DB_NAME = "wpbpvz.db"
AI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

logger = logging.getLogger("WB_SUPPORT")

bot = telebot.TeleBot(TOKEN, threaded=True)

client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

user_states = {}
user_locks = {}
global_lock = threading.Lock()


# =========================================================
# 2. БАЗА ДАННЫХ
# =========================================================

def db():
    conn = sqlite3.connect(DB_NAME, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            created_at TEXT,
            free_ai_used INTEGER DEFAULT 0
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            message TEXT,
            status TEXT DEFAULT 'open',
            created_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS admin_messages (
            admin_chat_id INTEGER,
            admin_message_id INTEGER,
            ticket_id INTEGER,
            PRIMARY KEY(admin_chat_id, admin_message_id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            service TEXT,
            amount INTEGER,
            payload TEXT UNIQUE,
            status TEXT DEFAULT 'pending',
            created_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS pvz (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            address TEXT,
            archived INTEGER DEFAULT 0
        )
    """)

    cur.execute("""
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

    cur.execute("""
        CREATE TABLE IF NOT EXISTS ai_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            role TEXT,
            content TEXT,
            created_at TEXT
        )
    """)

    conn.commit()
    conn.close()

    logger.info("База данных готова")


def save_user(user):
    conn = db()
    conn.execute("""
        INSERT INTO users(user_id, username, first_name, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username=excluded.username,
            first_name=excluded.first_name
    """, (
        user.id,
        user.username or "",
        user.first_name or "",
        datetime.now().isoformat()
    ))
    conn.commit()
    conn.close()


def get_user(user_id):
    conn = db()
    result = conn.execute(
        "SELECT * FROM users WHERE user_id=?",
        (user_id,)
    ).fetchone()
    conn.close()
    return result


def set_state(user_id, state):
    user_states[user_id] = state


def clear_state(user_id):
    user_states.pop(user_id, None)


def get_lock(user_id):
    with global_lock:
        if user_id not in user_locks:
            user_locks[user_id] = threading.Lock()
        return user_locks[user_id]


# =========================================================
# 3. ГЛАВНОЕ МЕНЮ
# =========================================================

def main_menu(user_id):
    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        row_width=2
    )

    buttons = [
        "🤖 Задать вопрос ИИ",
        "⚠️ Штрафы и удержания",
        "📦 Зависшие ШК",
        "📸 Помощь с браком",
        "👥 Подмены сотрудников",
        "🏢 Открытие нового ПВЗ",
        "💬 Поддержка специалиста",
        "📚 База знаний",
        "🏢 Мои ПВЗ",
        "➕ Добавить ПВЗ",
        "📊 Общий отчёт"
    ]

    for button in buttons:
        markup.add(types.KeyboardButton(button))

    if user_id in ADMIN_IDS:
        markup.add(types.KeyboardButton("🛠 Админ-панель"))

    return markup


def send_main_menu(message, text=None):
    bot.send_message(
        message.chat.id,
        text or "Выбери нужный раздел:",
        reply_markup=main_menu(message.from_user.id)
    )


# =========================================================
# 4. СТАРТ
# =========================================================

@bot.message_handler(commands=["start"])
def start(message):
    save_user(message.from_user)
    clear_state(message.from_user.id)

    text = (
        "👋 <b>Добро пожаловать в WB Support Expert!</b>\n\n"
        "Твой помощник по работе с Wildberries.\n\n"
        "Здесь ты можешь:\n"
        "🤖 Получать консультации ИИ\n"
        "⚠️ Разбирать штрафы и удержания\n"
        "📦 Решать вопросы с зависшими ШК\n"
        "📸 Получать помощь с браком\n"
        "🏢 Получать сопровождение при открытии ПВЗ\n"
        "💬 Обращаться к специалисту\n\n"
        "Выбери интересующий раздел ниже."
    )

    send_main_menu(message, text)


@bot.message_handler(commands=["menu"])
def menu(message):
    clear_state(message.from_user.id)
    send_main_menu(message)


# =========================================================
# 5. ИСКУССТВЕННЫЙ ИНТЕЛЛЕКТ
# =========================================================

AI_PROMPT = """
Ты — WB Support Expert, профессиональный помощник
владельцев и управляющих пунктами выдачи Wildberries.

Твои задачи:

1. Помогать владельцам ПВЗ разбираться в рабочих вопросах.
2. Объяснять штрафы, удержания и финансовые показатели.
3. Помогать с зависшими ШК.
4. Разбирать ситуации с браком и возвратами.
5. Помогать составлять обращения в поддержку Wildberries.
6. Помогать с управлением сотрудниками.
7. Давать рекомендации по открытию и работе ПВЗ.

Правила:

- Отвечай на русском языке.
- Пиши понятно и по существу.
- Не выдумывай правила Wildberries.
- Если не хватает информации, задай уточняющие вопросы.
- Не обещай отмену штрафа или положительное решение обращения.
- Отделяй подтверждённые факты от предположений.
- При подготовке обращения используй деловой стиль.
- Не утверждай, что имеешь доступ к внутренней системе Wildberries.
"""


def save_ai_message(user_id, role, content):
    conn = db()
    conn.execute("""
        INSERT INTO ai_history(user_id, role, content, created_at)
        VALUES (?, ?, ?, ?)
    """, (
        user_id,
        role,
        content,
        datetime.now().isoformat()
    ))
    conn.commit()
    conn.close()


def get_ai_history(user_id):
    conn = db()
    rows = conn.execute("""
        SELECT role, content
        FROM ai_history
        WHERE user_id=?
        ORDER BY id DESC
        LIMIT 12
    """, (user_id,)).fetchall()
    conn.close()

    return list(reversed(rows))


def ask_ai(user_id, question):
    if not client:
        return (
            "ИИ временно недоступен. "
            "Проверьте настройку OPENAI_API_KEY."
        )

    save_ai_message(user_id, "user", question)

    history = get_ai_history(user_id)

    messages = [
        {"role": "system", "content": AI_PROMPT}
    ]

    for item in history:
        messages.append({
            "role": item["role"],
            "content": item["content"]
        })

    try:
        response = client.chat.completions.create(
            model=AI_MODEL,
            messages=messages,
            temperature=0.4,
            max_tokens=1200
        )

        answer = response.choices[0].message.content

        if not answer:
            answer = "Не удалось сформировать ответ. Попробуйте ещё раз."

        save_ai_message(user_id, "assistant", answer)

        return answer

    except Exception as error:
        logger.exception("Ошибка OpenAI: %s", error)
        return (
            "Не удалось получить ответ от ИИ.\n\n"
            "Попробуйте немного позже или обратитесь "
            "к специалисту."
        )


# =========================================================
# 6. ОПЛАТА TELEGRAM STARS
# =========================================================

SERVICES = {
    "ai_question": ("Консультация ИИ", 99),
    "simple": ("Простой запрос", 99),
    "application": ("Подготовка обращения", 149),
    "analysis": ("Анализ проблемы", 199),
    "defect": ("Помощь с браком", 149),
    "fine": ("Анализ штрафов и удержаний", 299),
    " сопровождение": ("Комплексное сопровождение", 300)
}

def create_payment(user_id, service_code):
    if service_code not in SERVICES:
        return

    service_name, amount = SERVICES[service_code]

    payload = (
        f"{service_code}:{user_id}:{int(time.time())}"
    )

    conn = db()
    conn.execute("""
        INSERT INTO orders(
            user_id, service, amount, payload,
            status, created_at
        )
        VALUES (?, ?, ?, ?, 'pending', ?)
    """, (
        user_id,
        service_name,
        amount,
        payload,
        datetime.now().isoformat()
    ))
    conn.commit()
    conn.close()

    prices = [
        types.LabeledPrice(
            label=service_name,
            amount=amount
        )
    ]

    try:
        bot.send_invoice(
            chat_id=user_id,
            title=service_name,
            description="Услуга WB Support Expert",
            invoice_payload=payload,
            provider_token="",
            currency="XTR",
            prices=prices
        )
    except Exception:
        logger.exception("Ошибка создания платежа")
        bot.send_message(
            user_id,
            "Не удалось создать счёт. Попробуйте позже."
        )


@bot.pre_checkout_query_handler(func=lambda query: True)
def process_pre_checkout(query):
    conn = db()
    order = conn.execute(
        "SELECT * FROM orders WHERE payload=?",
        (query.invoice_payload,)
    ).fetchone()
    conn.close()

    if not order or order["status"] != "pending":
        bot.answer_pre_checkout_query(
            query.id,
            ok=False,
            error_message="Счёт не найден или уже обработан."
        )
        return

    bot.answer_pre_checkout_query(
        query.id,
        ok=True
    )


@bot.message_handler(
    content_types=["successful_payment"]
)
def successful_payment(message):
    payment = message.successful_payment
    payload = payment.invoice_payload
    user_id = message.from_user.id

    conn = db()

    order = conn.execute(
        "SELECT * FROM orders WHERE payload=?",
        (payload,)
    ).fetchone()

    if not order or order["status"] != "pending":
        conn.close()
        bot.send_message(
            user_id,
            "Платёж не найден или уже обработан. "
            "Если деньги списались, напишите специалисту."
        )
        return

    if payment.currency != "XTR" or payment.total_amount != order["amount"]:
        conn.close()
        bot.send_message(
            user_id,
            "Не удалось подтвердить параметры платежа. "
            "Обратитесь к специалисту."
        )
        return

    conn.execute("""
        UPDATE orders SET status='paid'
        WHERE payload=?
    """, (payload,))

    conn.commit()
    conn.close()

    service_code = payload.split(":")[0]

    bot.send_message(
        user_id,
        "✅ <b>Оплата успешно подтверждена!</b>\n\n"
        f"Услуга: {html.escape(order['service'])}\n"
        f"Оплачено: {order['amount']} Stars.\n\n"
        "Теперь опишите вашу проблему. "
        "Специалист получит обращение."
    )

    if service_code == "ai_question":
        set_state(user_id, "ai")
        bot.send_message(
            user_id,
            "Напишите вопрос для ИИ."
        )
    else:
        set_state(user_id, "paid_service")
        bot.send_message(
            user_id,
            "Напишите подробности вашей ситуации."
        )


# =========================================================
# 7. СОЗДАНИЕ ОБРАЩЕНИЙ
# =========================================================

def create_ticket(user_id, message_text):
    conn = db()

    cur = conn.execute("""
        INSERT INTO tickets(
            user_id, message, status, created_at
        )
        VALUES (?, ?, 'open', ?)
    """, (
        user_id,
        message_text,
        datetime.now().isoformat()
    ))

    ticket_id = cur.lastrowid
    conn.commit()
    conn.close()

    return ticket_id


def notify_admins(ticket_id, user, message_text):
    text = (
        f"📩 <b>НОВОЕ ОБРАЩЕНИЕ №{ticket_id}</b>\n\n"
        f"Имя: {html.escape(user.first_name or '')}\n"
        f"Username: @{html.escape(user.username or 'нет')}\n"
        f"ID: <code>{user.id}</code>\n\n"
        f"Сообщение:\n{html.escape(message_text)}\n\n"
        "Чтобы ответить клиенту, нажми Reply на это сообщение."
    )

    for admin_id in ADMIN_IDS:
        try:
            sent = bot.send_message(admin_id, text)

            conn = db()
            conn.execute("""
                INSERT OR REPLACE INTO admin_messages(
                    admin_chat_id, admin_message_id, ticket_id
                )
                VALUES (?, ?, ?)
            """, (
                admin_id,
                sent.message_id,
                ticket_id
            ))
            conn.commit()
            conn.close()

        except Exception:
            logger.exception(
                "Не удалось уведомить администратора %s",
                admin_id
            )


def send_support_reply(ticket_id, answer):
    conn = db()
    ticket = conn.execute(
        "SELECT * FROM tickets WHERE id=?",
        (ticket_id,)
    ).fetchone()

    if not ticket:
        conn.close()
        return False

    user_id = ticket["user_id"]

    conn.execute("""
        UPDATE tickets SET status='answered'
        WHERE id=?
    """, (ticket_id,))

    conn.commit()
    conn.close()

    bot.send_message(
        user_id,
        "💬 <b>Ответ специалиста</b>\n\n"
        + html.escape(answer)
    )

    return True


# =========================================================
# 8. АДМИН-ПАНЕЛЬ
# =========================================================

def admin_keyboard():
    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True
    )

    markup.add("👥 Пользователи", "📩 Обращения")
    markup.add("🏢 Все ПВЗ", "📊 Общая статистика")
    markup.add("⬅️ Главное меню")

    return markup


def is_admin(user_id):
    return user_id in ADMIN_IDS


@bot.message_handler(
    func=lambda m: m.from_user.id in ADMIN_IDS
    and m.reply_to_message is not None
)
def admin_reply(message):
    conn = db()

    record = conn.execute("""
        SELECT ticket_id
        FROM admin_messages
        WHERE admin_chat_id=? AND admin_message_id=?
    """, (
        message.chat.id,
        message.reply_to_message.message_id
    )).fetchone()

    conn.close()

    if not record:
        return

    answer = message.text or ""

    if not answer.strip():
        bot.reply_to(
            message,
            "Для ответа отправьте текстовое сообщение."
        )
        return

    try:
        if send_support_reply(record["ticket_id"], answer):
            bot.reply_to(
                message,
                "✅ Ответ отправлен клиенту."
            )
        else:
            bot.reply_to(
                message,
                "Обращение не найдено."
            )
    except Exception:
        logger.exception("Ошибка ответа администратора")
        bot.reply_to(
            message,
            "Не удалось отправить ответ."
        )


@bot.message_handler(
    func=lambda m: m.text == "🛠 Админ-панель"
)
def admin_panel(message):
    if not is_admin(message.from_user.id):
        return

    clear_state(message.from_user.id)

    bot.send_message(
        message.chat.id,
        "🛠 <b>Панель администратора</b>\n\n"
        "Управление WB Support Expert.",
        reply_markup=admin_keyboard()
    )


@bot.message_handler(
    func=lambda m: m.text == "👥 Пользователи"
)
def admin_users(message):
    if not is_admin(message.from_user.id):
        return

    conn = db()
    count = conn.execute(
        "SELECT COUNT(*) FROM users"
    ).fetchone()[0]
    conn.close()

    bot.send_message(
        message.chat.id,
        f"👥 Всего зарегистрировано пользователей: {count}"
    )


@bot.message_handler(
    func=lambda m: m.text == "📩 Обращения"
)
def admin_tickets(message):
    if not is_admin(message.from_user.id):
        return

    conn = db()

    rows = conn.execute("""
        SELECT id, user_id, message, status, created_at
        FROM tickets
        ORDER BY id DESC
        LIMIT 20
    """).fetchall()

    conn.close()

    if not rows:
        bot.send_message(message.chat.id, "Обращений пока нет.")
        return

    for row in rows:
        bot.send_message(
            message.chat.id,
            f"📩 <b>Обращение №{row['id']}</b>\n"
            f"Пользователь: <code>{row['user_id']}</code>\n"
            f"Статус: {html.escape(row['status'])}\n"
            f"Текст: {html.escape(row['message'][:700])}"
        )


@bot.message_handler(
    func=lambda m: m.text == "🏢 Все ПВЗ"
)
def admin_all_pvz(message):
    if not is_admin(message.from_user.id):
        return

    conn = db()

    rows = conn.execute("""
        SELECT id, user_id, name, address
        FROM pvz
        WHERE archived=0
        ORDER BY id DESC
        LIMIT 50
    """).fetchall()

    conn.close()

    if not rows:
        bot.send_message(message.chat.id, "ПВЗ пока не добавлены.")
        return

    for row in rows:
        bot.send_message(
            message.chat.id,
            f"🏢 <b>{html.escape(row['name'])}</b>\n"
            f"Адрес: {html.escape(row['address'] or '')}\n"
            f"Владелец ID: <code>{row['user_id']}</code>"
        )


@bot.message_handler(
    func=lambda m: m.text == "📊 Общая статистика"
)
def admin_statistics(message):
    if not is_admin(message.from_user.id):
        return

    conn = db()

    users = conn.execute(
        "SELECT COUNT(*) FROM users"
    ).fetchone()[0]

    pvz_count = conn.execute(
        "SELECT COUNT(*) FROM pvz WHERE archived=0"
    ).fetchone()[0]

    tickets = conn.execute(
        "SELECT COUNT(*) FROM tickets"
    ).fetchone()[0]

    paid = conn.execute("""
        SELECT COUNT(*), COALESCE(SUM(amount), 0)
        FROM orders
        WHERE status='paid'
    """).fetchone()

    conn.close()

    bot.send_message(
        message.chat.id,
        "📊 <b>Статистика проекта</b>\n\n"
        f"Пользователи: {users}\n"
        f"ПВЗ: {pvz_count}\n"
        f"Обращения: {tickets}\n"
        f"Оплаченных заказов: {paid[0]}\n"
        f"Получено Stars: {paid[1]}"
    )


# =========================================================
# 9. МОИ ПВЗ
# =========================================================

@bot.message_handler(
    func=lambda m: m.text == "🏢 Мои ПВЗ"
)
def my_pvz(message):
    user_id = message.from_user.id

    conn = db()

    rows = conn.execute("""
        SELECT id, name, address
        FROM pvz
        WHERE user_id=? AND archived=0
        ORDER BY id DESC
    """, (user_id,)).fetchall()

    conn.close()

    if not rows:
        bot.send_message(
            message.chat.id,
            "У тебя пока нет добавленных ПВЗ.\n"
            "Нажми «➕ Добавить ПВЗ»."
        )
        return

    text = "🏢 <b>Твои пункты выдачи:</b>\n\n"

    for row in rows:
        text += (
            f"#{row['id']} — {html.escape(row['name'])}\n"
            f"Адрес: {html.escape(row['address'] or '')}\n\n"
        )

    bot.send_message(message.chat.id, text)


@bot.message_handler(
    func=lambda m: m.text == "➕ Добавить ПВЗ"
)
def add_pvz(message):
    set_state(message.from_user.id, "add_pvz")
    bot.send_message(
        message.chat.id,
        "Напиши название и адрес ПВЗ через запятую.\n\n"
        "Пример:\n"
        "ПВЗ Центральный, Ростов-на-Дону, ул. Ленина 10"
    )


@bot.message_handler(
    func=lambda m: m.text == "📊 Общий отчёт"
)
def general_report(message):
    user_id = message.from_user.id

    conn = db()

    rows = conn.execute("""
        SELECT kind, SUM(amount) AS total
        FROM operations
        WHERE user_id=?
        GROUP BY kind
    """, (user_id,)).fetchall()

    conn.close()

    income = 0
    expenses = 0

    for row in rows:
        if row["kind"] == "income":
            income += row["total"] or 0
        else:
            expenses += row["total"] or 0

    bot.send_message(
        message.chat.id,
        "📊 <b>Общий финансовый отчёт</b>\n\n"
        f"Доходы: {income:,.2f} ₽\n"
        f"Расходы: {expenses:,.2f} ₽\n"
        f"Прибыль: {income - expenses:,.2f} ₽\n\n"
        "Для полноценного отчёта добавляй операции "
        "в финансовом модуле."
    )


# =========================================================
# 10. УСЛУГИ И РАЗДЕЛЫ
# =========================================================

def show_services(message, title, description):
    markup = types.InlineKeyboardMarkup(row_width=1)

    buttons = [
        ("99 ⭐ — Простой запрос", "simple"),
        ("149 ⭐ — Подготовка обращения", "application"),
        ("199 ⭐ — Анализ проблемы", "analysis"),
        ("149 ⭐ — Помощь с браком", "defect"),
        ("299 ⭐ — Анализ штрафов", "fine"),
        ("300 ⭐ — Комплексное сопровождение", " сопровождение")
    ]

    for label, code in buttons:
        markup.add(
            types.InlineKeyboardButton(
                label,
                callback_data="pay:" + code
            )
        )

    bot.send_message(
        message.chat.id,
        f"{title}\n\n{description}\n\n"
        "Выбери подходящую услугу:",
        reply_markup=markup
    )


@bot.message_handler(
    func=lambda m: m.text == "⚠️ Штрафы и удержания"
)
def fines(message):
    show_services(
        message,
        "⚠️ <b>Штрафы и удержания</b>",
        "Поможем разобраться в причинах начислений, "
        "проанализировать ситуацию и подготовить обращение."
    )


@bot.message_handler(
    func=lambda m: m.text == "📦 Зависшие ШК"
)
def barcodes(message):
    show_services(
        message,
        "📦 <b>Зависшие штрихкоды</b>",
        "Опиши ситуацию с товаром и штрихкодом. "
        "Поможем подготовить обращение."
    )


@bot.message_handler(
    func=lambda m: m.text == "📸 Помощь с браком"
)
def defects(message):
    show_services(
        message,
        "📸 <b>Помощь с браком</b>",
        "Разбор ситуации, подготовка текста обращения "
        "и рекомендации по дальнейшим действиям."
    )


@bot.message_handler(
    func=lambda m: m.text == "👥 Подмены сотрудников"
)
def employees(message):
    show_services(
        message,
        "👥 <b>Помощь с персоналом</b>",
        "Помощь с организацией подмен, распределением "
        "обязанностей и рабочими ситуациями."
    )


@bot.message_handler(
    func=lambda m: m.text == "🏢 Открытие нового ПВЗ"
)
def new_pvz(message):
    show_services(
        message,
        "🏢 <b>Открытие нового ПВЗ</b>",
        "Пошаговое сопровождение открытия пункта выдачи "
        "и помощь с организационными вопросами."
    )


@bot.callback_query_handler(
    func=lambda call: call.data.startswith("pay:")
)
def payment_callback(call):
    service_code = call.data.split(":", 1)[1]

    bot.answer_callback_query(call.id)

    create_payment(
        call.from_user.id,
        service_code
    )


# =========================================================
# 11. ИИ И ПОДДЕРЖКА
# =========================================================

@bot.message_handler(
    func=lambda m: m.text == "🤖 Задать вопрос ИИ"
)
def ai_start(message):
    user_id = message.from_user.id

    clear_state(user_id)
    user = get_user(user_id)

    if user and user["free_ai_used"]:
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton(
                "99 ⭐ — Задать вопрос ИИ",
                callback_data="pay:ai_question"
            )
        )

        bot.send_message(
            message.chat.id,
            "Первая консультация уже использована.\n\n"
            "Следующий вопрос ИИ стоит 99 Stars.",
            reply_markup=markup
        )
        return

    set_state(user_id, "ai")

    bot.send_message(
        message.chat.id,
        "🤖 Напиши свой вопрос по работе ПВЗ.\n\n"
        "Первая консультация бесплатная."
    )


@bot.message_handler(
    func=lambda m: m.text == "💬 Поддержка специалиста"
)
def support_start(message):
    set_state(message.from_user.id, "support")

    bot.send_message(
        message.chat.id,
        "💬 Напиши свою проблему одним сообщением.\n\n"
        "Твоё обращение будет передано специалисту."
    )


@bot.message_handler(
    func=lambda m: m.text == "📚 База знаний"
)
def knowledge(message):
    bot.send_message(
        message.chat.id,
        "📚 <b>База знаний WB Support Expert</b>\n\n"
        "Здесь будут собраны инструкции по:\n"
        "• Работе с зависшими ШК\n"
        "• Браку и возвратам\n"
        "• Штрафам и удержаниям\n"
        "• Финансам ПВЗ\n"
        "• Управлению персоналом\n"
        "• Открытию новых пунктов выдачи\n\n"
        "Задай вопрос ИИ, чтобы получить консультацию."
    )


# =========================================================
# 12. ОБРАБОТКА ТЕКСТОВЫХ СООБЩЕНИЙ
# =========================================================

@bot.message_handler(
    content_types=["text"],
    func=lambda m: True
)
def text_handler(message):
    user_id = message.from_user.id
    text = message.text.strip()

    if text.startswith("/"):
        return

    save_user(message.from_user)

    state = user_states.get(user_id)

    if state == "ai":
        lock = get_lock(user_id)

        if not lock.acquire(blocking=False):
            bot.send_message(
                message.chat.id,
                "Предыдущий запрос ещё обрабатывается. Подожди немного."
            )
            return

        try:
            conn = db()
            user = conn.execute(
                "SELECT free_ai_used FROM users WHERE user_id=?",
                (user_id,)
            ).fetchone()
            conn.close()

            if user and user["free_ai_used"]:
                create_payment(user_id, "ai_question")
                return

            if not client:
                bot.send_message(
                    message.chat.id,
                    "ИИ пока не подключён. "
                    "Проверь OPENAI_API_KEY в DADA Cloud."
                )
                return

            bot.send_message(
                message.chat.id,
                "🤖 Анализирую твой вопрос..."
            )

            answer = ask_ai(user_id, text)

            conn = db()
            conn.execute("""
                UPDATE users SET free_ai_used=1
                WHERE user_id=?
            """, (user_id,))
            conn.commit()
            conn.close()

            bot.send_message(
                message.chat.id,
                html.escape(answer),
                reply_markup=main_menu(user_id)
            )

        finally:
            lock.release()

        return

    if state == "support":
        ticket_id = create_ticket(user_id, text)

        notify_admins(
            ticket_id,
            message.from_user,
            text
        )

        clear_state(user_id)

        bot.send_message(
            message.chat.id,
            f"✅ Обращение №{ticket_id} зарегистрировано.\n\n"
            "Специалист получил твоё сообщение. "
            "Ответ придёт сюда в Telegram.",
            reply_markup=main_menu(user_id)
        )
        return

    if state == "paid_service":
        ticket_id = create_ticket(user_id, text)

        notify_admins(
            ticket_id,
            message.from_user,
            text
        )

        clear_state(user_id)

        bot.send_message(
            message.chat.id,
            f"✅ Оплаченное обращение №{ticket_id} передано специалисту.\n"
            "Ответ придёт сюда в Telegram.",
            reply_markup=main_menu(user_id)
        )
        return

    if state == "add_pvz":
        parts = text.split(",", 1)

        if len(parts) != 2 or not all(p.strip() for p in parts):
            bot.send_message(
                message.chat.id,
                "Неверный формат.\n"
                "Напиши: Название ПВЗ, адрес"
            )
            return

        conn = db()
        conn.execute("""
            INSERT INTO pvz(user_id, name, address, archived)
            VALUES (?, ?, ?, 0)
        """, (
            user_id,
            parts[0].strip(),
            parts[1].strip()
        ))
        conn.commit()
        conn.close()

        clear_state(user_id)

        bot.send_message(
            message.chat.id,
            "✅ ПВЗ успешно добавлен!",
            reply_markup=main_menu(user_id)
        )
        return

    send_main_menu(
        message,
        "Не совсем понял запрос. Выбери раздел в меню."
    )


# =========================================================
# 13. ОБРАБОТКА ФОТОГРАФИЙ
# =========================================================

@bot.message_handler(
    content_types=["photo"]
)
def photo_handler(message):
    user_id = message.from_user.id

    save_user(message.from_user)

    state = user_states.get(user_id)

    if state in ("support", "paid_service"):
        ticket_id = create_ticket(
            user_id,
            "[Пользователь отправил фотографию]"
        )

        notify_admins(
            ticket_id,
            message.from_user,
            "Пользователь отправил фотографию."
        )

        for admin_id in ADMIN_IDS:
            try:
                bot.send_photo(
                    admin_id,
                    message.photo[-1].file_id,
                    caption=f"Фото к обращению №{ticket_id}"
                )
            except Exception:
                logger.exception("Ошибка передачи фото")

        bot.send_message(
            message.chat.id,
            "📸 Фотография передана специалисту."
        )
        return

    bot.send_message(
        message.chat.id,
        "📸 Фотография получена.\n\n"
        "Чтобы передать её специалисту, открой раздел "
        "«💬 Поддержка специалиста»."
    )


# =========================================================
# 14. ПРОЧИЕ КОМАНДЫ
# =========================================================

@bot.message_handler(commands=["help"])
def help_command(message):
    bot.send_message(
        message.chat.id,
        "WB Support Expert — помощник владельца ПВЗ.\n\n"
        "/start — главное меню\n"
        "/menu — открыть меню\n"
        "/help — помощь"
    )


# =========================================================
# 15. ЗАПУСК
# =========================================================

def run_bot():
    init_db()

    logger.info("WB Support Expert запускается...")

    try:
        bot.remove_webhook()
        time.sleep(2)

        logger.info("Telegram polling запущен")

        bot.infinity_polling(
            timeout=30,
            long_polling_timeout=25,
            skip_pending=True,
            allowed_updates=[
                "message",
                "callback_query",
                "pre_checkout_query"
            ]
        )

    except Exception as error:
        logger.exception("Ошибка запуска бота: %s", error)
        raise


if __name__ == "__main__":
    run_bot()
