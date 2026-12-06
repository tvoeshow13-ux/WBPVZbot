# -*- coding: utf-8 -*-
"""
WBPVZbot — рабочая версия с навигацией, ПВЗ, финансами, мотивацией,
шаблонами тикетов, заявками оператору и оплатой Telegram Stars.

Python 3.10+
requirements.txt:
pyTelegramBotAPI==4.29.1

Обязательная переменная: BOT_TOKEN
Необязательные: ADMIN_IDS, OPERATOR_ID, DB_NAME
"""

import os
import html
import uuid
import logging
import sqlite3
import threading
from datetime import datetime, date
from decimal import Decimal, InvalidOperation

import telebot
from telebot import types

# ---------------- НАСТРОЙКИ ----------------

TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN в переменных окружения Dada Cloud")

DB_NAME = os.getenv("DB_NAME", "wpbpvz.db")
ADMIN_IDS = {1187266232, 655226511}
ADMIN_IDS.update(
    int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",")
    if x.isdigit()
)
OPERATOR_ID = int(os.getenv("OPERATOR_ID", "0") or 0)
STARS_PRICE = 5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("WBPVZbot")
bot = telebot.TeleBot(TOKEN, parse_mode="HTML", threaded=True)
DB_LOCK = threading.RLock()
STATES = {}

INCOME = [
    "Выдача заказов", "Приёмка товаров", "Переупаковка",
    "Рейтинг ПВЗ", "Рекламные экраны", "Другие доходы"
]
EXPENSE = [
    "Аренда", "Коммунальные услуги", "Зарплата",
    "Налоги и взносы", "Интернет", "Хозяйственные расходы",
    "Ремонт", "Прочие расходы"
]
TICKETS = {
    "barcode": "Зависший ШК",
    "substitution": "Подмена товара",
    "defect": "Брак товара"
}
KNOWLEDGE = {
    "barcode": "📦 <b>Зависший ШК</b>\n\nУкажи дату и время операции, номер ШК, артикул (если известен), статус и что уже проверялось. Сверься с актуальными инструкциями WB и создай обращение через официальный канал поддержки.",
    "substitution": "🔄 <b>Подмена товара</b>\n\nЗафиксируй фактические признаки несоответствия, состояние упаковки, идентификаторы и обстоятельства обнаружения. Сохрани подтверждения и дождись проверки.",
    "defect": "🛠 <b>Брак товара</b>\n\nЗафиксируй состояние товара и упаковки, дату обнаружения, артикул и доступные идентификаторы. Действуй по актуальному регламенту WB.",
    "opening": "🚀 <b>Открытие ПВЗ</b>\n\nПроверь требования WB, доступность адреса, условия помещения, ремонт, оборудование, интернет, персонал и финансовую модель. Условия площадки сверяй с официальными материалами WB.",
    "staff": "👥 <b>Сотрудники</b>\n\nОпредели график, обязанности, порядок передачи смены, правила работы с клиентами и действия при спорных ситуациях.",
    "rating": "⭐ <b>Рейтинг ПВЗ</b>\n\nСледи за качеством обслуживания, чистотой, очередями и корректностью операций. По спорным оценкам используй официальные инструменты WB."
}


# ---------------- БАЗА ДАННЫХ ----------------

def db():
    con = sqlite3.connect(DB_NAME, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def period():
    return date.today().strftime("%Y-%m")


def init_db():
    with DB_LOCK, db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS wb2_users(
            user_id INTEGER PRIMARY KEY,
            username TEXT DEFAULT '',
            full_name TEXT DEFAULT '',
            free_ticket_used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS wb2_pvz(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            address TEXT NOT NULL,
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS wb2_finance(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pvz_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            category TEXT NOT NULL,
            amount REAL NOT NULL,
            note TEXT DEFAULT '',
            period TEXT NOT NULL,
            created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS wb2_motivation(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pvz_id INTEGER NOT NULL,
            period TEXT NOT NULL,
            base_amount REAL NOT NULL,
            coefficient REAL NOT NULL,
            result REAL NOT NULL,
            created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS wb2_tickets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pvz_id INTEGER,
            kind TEXT NOT NULL,
            details TEXT NOT NULL,
            generated TEXT NOT NULL,
            paid_stars INTEGER DEFAULT 0,
            created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS wb2_payments(
            payload TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            pvz_id INTEGER,
            kind TEXT NOT NULL,
            details TEXT NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            charge_id TEXT UNIQUE,
            created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS wb2_requests(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT DEFAULT '',
            full_name TEXT DEFAULT '',
            service TEXT NOT NULL,
            details TEXT DEFAULT '',
            status TEXT DEFAULT 'Новая',
            created_at TEXT DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS wb2_finance_owner_period
        ON wb2_finance(user_id, period);
        """)
        # Мягкая миграция старой таблицы ПВЗ этой версии, если archived ещё нет.
        cols = {r["name"] for r in con.execute("PRAGMA table_info(wb2_pvz)")}
        if "archived" not in cols:
            con.execute("ALTER TABLE wb2_pvz ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")


def register(user):
    full = " ".join(x for x in [user.first_name, user.last_name] if x)
    with DB_LOCK, db() as con:
        con.execute("""
            INSERT INTO wb2_users(user_id,username,full_name,created_at)
            VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
            username=excluded.username, full_name=excluded.full_name
        """, (user.id, user.username or "", full, stamp()))


def set_state(uid, action=None, data=None):
    if action is None:
        STATES.pop(uid, None)
    else:
        STATES[uid] = {"action": action, "data": data or {}}


def get_state(uid):
    return STATES.get(uid)


def esc(value):
    return html.escape(str(value or ""))


def money(value):
    return f"{float(value):,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def parse_amount(value):
    try:
        n = Decimal(str(value).replace(" ", "").replace(",", "."))
        return float(n) if n.is_finite() and n > 0 else None
    except (InvalidOperation, ValueError):
        return None


def admin(uid):
    return uid in ADMIN_IDS


def home_keyboard(uid):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("🏢 Мои ПВЗ", "📊 Финансы")
    kb.row("💰 Мотивация", "🧾 Помощник по тикетам")
    kb.row("📚 База знаний", "🚀 Открыть ПВЗ")
    kb.row("🆘 Оператор", "👤 Мой профиль")
    if admin(uid):
        kb.row("🔐 Админ-панель")
    return kb


def back_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("⬅️ Главное меню", "❌ Отмена")
    return kb


def send_home(chat, uid, message="Главное меню. Выбери раздел:"):
    bot.send_message(chat, message, reply_markup=home_keyboard(uid))


def user_pvz(uid, archived=0):
    with db() as con:
        return con.execute(
            "SELECT * FROM wb2_pvz WHERE user_id=? AND archived=? ORDER BY id DESC",
            (uid, archived)
        ).fetchall()


def owned_pvz(uid, pid, archived=0):
    with db() as con:
        return con.execute(
            "SELECT * FROM wb2_pvz WHERE id=? AND user_id=? AND archived=?",
            (pid, uid, archived)
        ).fetchone()


def picker(uid, prefix, archived=0):
    rows = user_pvz(uid, archived)
    kb = types.InlineKeyboardMarkup()
    for p in rows:
        kb.add(types.InlineKeyboardButton(
            f"{p['name']} · #{p['id']}", callback_data=f"{prefix}:{p['id']}"
        ))
    return kb, rows


def callback_chat(call):
    # Для обычных сообщений call.message есть; inline callbacks здесь не используются.
    return call.message.chat.id if call.message else None


# ---------------- СТАРТ / НАВИГАЦИЯ ----------------

@bot.message_handler(commands=["start", "menu"])
def start(message):
    register(message.from_user)
    set_state(message.from_user.id)
    bot.send_message(
        message.chat.id,
        "Привет! Я <b>WBPVZbot</b> — финансовый помощник собственника ПВЗ.\n\n"
        "Веди несколько ПВЗ, учитывай доходы и расходы, рассчитывай мотивацию, "
        "готовь шаблоны обращений и отправляй заявки оператору.\n\n"
        "Первый шаблон тикета бесплатный. Последующие — 5 Telegram Stars.",
        reply_markup=home_keyboard(message.from_user.id)
    )


@bot.message_handler(commands=["cancel"])
def cancel(message):
    set_state(message.from_user.id)
    send_home(message.chat.id, message.from_user.id, "Действие отменено.")


@bot.message_handler(func=lambda m: m.text in ("⬅️ Главное меню", "❌ Отмена"))
def back(message):
    set_state(message.from_user.id)
    send_home(message.chat.id, message.from_user.id)


# ---------------- ПВЗ ----------------

def pvz_menu(chat):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("➕ Добавить ПВЗ", callback_data="pvz_add"))
    kb.add(types.InlineKeyboardButton("📋 Мои активные ПВЗ", callback_data="pvz_list"))
    kb.add(types.InlineKeyboardButton("🗄 Архивировать ПВЗ", callback_data="pvz_archive"))
    kb.add(types.InlineKeyboardButton("♻️ Восстановить ПВЗ", callback_data="pvz_restore"))
    bot.send_message(chat, "🏢 <b>Мои ПВЗ</b>\nВыбери действие:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data in ("pvz_add", "pvz_list", "pvz_archive", "pvz_restore"))
def pvz_actions(call):
    uid, chat = call.from_user.id, callback_chat(call)
    bot.answer_callback_query(call.id)
    if not chat:
        return
    if call.data == "pvz_add":
        set_state(uid, "pvz_name")
        bot.send_message(chat, "Введи название или номер ПВЗ:", reply_markup=back_keyboard())
    elif call.data == "pvz_list":
        rows = user_pvz(uid)
        if not rows:
            bot.send_message(chat, "Активных ПВЗ пока нет.")
        for p in rows:
            bot.send_message(chat, f"🏢 <b>{esc(p['name'])}</b>\nАдрес: {esc(p['address'])}")
    else:
        archived = 0 if call.data == "pvz_archive" else 1
        prefix = "pvzarch" if archived == 0 else "pvzrestore"
        kb, rows = picker(uid, prefix, archived)
        bot.send_message(chat, "Выбери ПВЗ:", reply_markup=kb) if rows else bot.send_message(chat, "Нет ПВЗ для этой операции.")


@bot.callback_query_handler(func=lambda c: c.data.startswith(("pvzarch:", "pvzrestore:")))
def pvz_archive(call):
    try:
        pid = int(call.data.split(":")[1])
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Некорректный номер")
        return
    archived = 1 if call.data.startswith("pvzarch:") else 0
    with db() as con:
        cur = con.execute(
            "UPDATE wb2_pvz SET archived=? WHERE id=? AND user_id=?",
            (archived, pid, call.from_user.id)
        )
    bot.answer_callback_query(call.id, "Готово" if cur.rowcount else "ПВЗ не найден")
    if call.message:
        bot.send_message(call.message.chat.id,
                         "ПВЗ архивирован. Финансовая история сохранена." if archived else "ПВЗ восстановлен.")


# ---------------- ФИНАНСЫ ----------------

def finance_menu(chat):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("➕ Добавить доход/расход", callback_data="fin_add"))
    kb.add(types.InlineKeyboardButton("📊 Отчёт по ПВЗ", callback_data="fin_one"))
    kb.add(types.InlineKeyboardButton("🏢 Общий отчёт", callback_data="fin_all"))
    bot.send_message(chat, "📊 <b>Финансы</b>", reply_markup=kb)


def finance_report(chat, uid, pid=None):
    with db() as con:
        if pid is None:
            rows = con.execute(
                "SELECT kind,SUM(amount) total FROM wb2_finance WHERE user_id=? AND period=? GROUP BY kind",
                (uid, period())
            ).fetchall()
            title = "Все ПВЗ"
        else:
            rows = con.execute(
                "SELECT kind,SUM(amount) total FROM wb2_finance WHERE user_id=? AND pvz_id=? AND period=? GROUP BY kind",
                (uid, pid, period())
            ).fetchall()
            p = owned_pvz(uid, pid)
            title = p["name"] if p else f"ПВЗ #{pid}"
    inc = sum((r["total"] or 0) for r in rows if r["kind"] == "income")
    exp = sum((r["total"] or 0) for r in rows if r["kind"] == "expense")
    bot.send_message(chat,
        f"📊 <b>Отчёт за {period()}</b>\n{esc(title)}\n\n"
        f"Доходы: <b>{money(inc)}</b>\nРасходы: <b>{money(exp)}</b>\n"
        f"Прибыль: <b>{money(inc-exp)}</b>")


@bot.callback_query_handler(func=lambda c: c.data in ("fin_add", "fin_one", "fin_all"))
def finance_actions(call):
    uid, chat = call.from_user.id, callback_chat(call)
    bot.answer_callback_query(call.id)
    if not chat:
        return
    if call.data == "fin_all":
        finance_report(chat, uid)
        return
    kb, rows = picker(uid, "finpvz")
    if not rows:
        bot.send_message(chat, "Сначала добавь ПВЗ.")
        return
    set_state(uid, "fin_choose", {"mode": call.data})
    bot.send_message(chat, "Выбери ПВЗ:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("finpvz:"))
def finance_choose(call):
    try:
        pid = int(call.data.split(":")[1])
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Ошибка выбора")
        return
    st = get_state(call.from_user.id)
    if not owned_pvz(call.from_user.id, pid) or not st or st["action"] != "fin_choose":
        bot.answer_callback_query(call.id, "Начни операцию заново")
        return
    bot.answer_callback_query(call.id)
    chat = callback_chat(call)
    if not chat:
        return
    if st["data"]["mode"] == "fin_one":
        set_state(call.from_user.id)
        finance_report(chat, call.from_user.id, pid)
    else:
        set_state(call.from_user.id, "fin_kind", {"pvz_id": pid})
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("💚 Доход", callback_data="finkind:income"))
        kb.add(types.InlineKeyboardButton("❤️ Расход", callback_data="finkind:expense"))
        bot.send_message(chat, "Что добавляем?", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("finkind:"))
def finance_kind(call):
    st = get_state(call.from_user.id)
    if not st or st["action"] != "fin_kind":
        bot.answer_callback_query(call.id, "Начни операцию заново")
        return
    kind = call.data.split(":")[1]
    if kind not in ("income", "expense"):
        bot.answer_callback_query(call.id, "Неизвестный тип")
        return
    kb = types.InlineKeyboardMarkup()
    for i, cat in enumerate(INCOME if kind == "income" else EXPENSE):
        kb.add(types.InlineKeyboardButton(cat, callback_data=f"fincat:{kind}:{i}"))
    set_state(call.from_user.id, "fin_category", {"pvz_id": st["data"]["pvz_id"], "kind": kind})
    bot.answer_callback_query(call.id)
    if call.message:
        bot.send_message(call.message.chat.id, "Выбери категорию:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("fincat:"))
def finance_category(call):
    st = get_state(call.from_user.id)
    if not st or st["action"] != "fin_category":
        bot.answer_callback_query(call.id, "Начни операцию заново")
        return
    try:
        _, kind, index = call.data.split(":")
        category = (INCOME if kind == "income" else EXPENSE)[int(index)]
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Категория не найдена")
        return
    set_state(call.from_user.id, "fin_amount", {
        "pvz_id": st["data"]["pvz_id"], "kind": kind, "category": category
    })
    bot.answer_callback_query(call.id)
    if call.message:
        bot.send_message(call.message.chat.id, f"Введи сумму для «{esc(category)}» в рублях:", reply_markup=back_keyboard())


# ---------------- МОТИВАЦИЯ ----------------

def motivation_menu(chat, uid):
    kb, rows = picker(uid, "motpvz")
    if rows:
        bot.send_message(chat,
            "💰 <b>Расчёт мотивации</b>\nВыбери ПВЗ. Затем введи базовую сумму и коэффициент. "
            "Это вспомогательный математический расчёт, не официальный калькулятор WB.",
            reply_markup=kb)
    else:
        bot.send_message(chat, "Сначала добавь ПВЗ.")


@bot.callback_query_handler(func=lambda c: c.data.startswith("motpvz:"))
def motivation_choose(call):
    try:
        pid = int(call.data.split(":")[1])
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Ошибка")
        return
    if not owned_pvz(call.from_user.id, pid):
        bot.answer_callback_query(call.id, "ПВЗ не найден")
        return
    set_state(call.from_user.id, "mot_base", {"pvz_id": pid})
    bot.answer_callback_query(call.id)
    if call.message:
        bot.send_message(call.message.chat.id, "Введи базовую сумму начисления в рублях:", reply_markup=back_keyboard())


# ---------------- ТИКЕТЫ / TELEGRAM STARS ----------------

def ticket_menu(chat):
    kb = types.InlineKeyboardMarkup()
    for key, title in TICKETS.items():
        kb.add(types.InlineKeyboardButton(title, callback_data=f"ticket:{key}"))
    bot.send_message(chat,
        "🧾 <b>Помощник по тикетам</b>\nПервый шаблон бесплатный, следующие — 5 Telegram Stars.",
        reply_markup=kb)


def ticket_text(kind, details, pvz_name):
    intro = {
        "barcode": "Просим проверить ситуацию с зависшим штрихкодом и разъяснить порядок завершения операции.",
        "substitution": "Просим проверить ситуацию с предполагаемой подменой товара и сообщить дальнейший порядок действий.",
        "defect": "Просим рассмотреть ситуацию с товаром, у которого обнаружены признаки брака, и разъяснить дальнейший порядок действий."
    }[kind]
    return (f"Тема: {TICKETS[kind]}\nПВЗ: {pvz_name}\n\nЗдравствуйте!\n{intro}\n\n"
            f"Описание ситуации:\n{details}\n\nПросим проверить информацию и сообщить дальнейший порядок действий.\nСпасибо.")


def deliver_ticket(uid, chat, data, details, paid=0):
    result = ticket_text(data["kind"], details, data.get("pvz_name", "Не указан"))
    with db() as con:
        con.execute(
            """INSERT INTO wb2_tickets(user_id,pvz_id,kind,details,generated,paid_stars,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (uid, data.get("pvz_id"), data["kind"], details, result, paid, stamp())
        )
        if paid == 0:
            con.execute("UPDATE wb2_users SET free_ticket_used=1 WHERE user_id=?", (uid,))
    bot.send_message(chat, "✅ Шаблон готов. Проверь данные и при необходимости отредактируй:")
    bot.send_message(chat, f"<pre>{esc(result)}</pre>", reply_markup=home_keyboard(uid))


@bot.callback_query_handler(func=lambda c: c.data.startswith("ticket:"))
def ticket_type(call):
    kind = call.data.split(":")[1]
    if kind not in TICKETS:
        bot.answer_callback_query(call.id, "Неизвестный тип")
        return
    uid, chat = call.from_user.id, callback_chat(call)
    bot.answer_callback_query(call.id)
    if not chat:
        return
    rows = user_pvz(uid)
    if rows:
        kb, _ = picker(uid, "ticketpvz")
        set_state(uid, "ticket_choose", {"kind": kind})
        bot.send_message(chat, "Выбери ПВЗ:", reply_markup=kb)
    else:
        set_state(uid, "ticket_details", {"kind": kind, "pvz_id": None, "pvz_name": "Не указан"})
        bot.send_message(chat, "Опиши проблему подробно:", reply_markup=back_keyboard())


@bot.callback_query_handler(func=lambda c: c.data.startswith("ticketpvz:"))
def ticket_pvz(call):
    try:
        pid = int(call.data.split(":")[1])
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Ошибка")
        return
    st = get_state(call.from_user.id)
    p = owned_pvz(call.from_user.id, pid)
    if not p or not st or st["action"] != "ticket_choose":
        bot.answer_callback_query(call.id, "Начни заново")
        return
    data = dict(st["data"])
    data.update({"pvz_id": pid, "pvz_name": p["name"]})
    set_state(call.from_user.id, "ticket_details", data)
    bot.answer_callback_query(call.id)
    if call.message:
        bot.send_message(call.message.chat.id, "Опиши проблему: дата, ШК/артикул и что уже проверялось:", reply_markup=back_keyboard())


def send_stars_invoice(chat, uid, data, details):
    payload = "wb_ticket:" + uuid.uuid4().hex
    with db() as con:
        con.execute(
            """INSERT INTO wb2_payments(payload,user_id,pvz_id,kind,details,amount,status,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (payload, uid, data.get("pvz_id"), data["kind"], details, STARS_PRICE, "pending", stamp())
        )
    prices = [types.LabeledPrice(label="Шаблон обращения WBPVZbot", amount=STARS_PRICE)]
    try:
        bot.send_invoice(
            chat_id=chat,
            title="Шаблон обращения WBPVZbot",
            description="Подготовка шаблона обращения по выбранной проблеме.",
            invoice_payload=payload,
            provider_token="",
            currency="XTR",
            prices=prices
        )
        set_state(uid)
    except Exception:
        log.exception("Не удалось создать счёт Telegram Stars")
        with db() as con:
            con.execute("UPDATE wb2_payments SET status='invoice_error' WHERE payload=?", (payload,))
        bot.send_message(chat, "Не удалось выставить счёт Stars. Попробуй позже или обратись к оператору.", reply_markup=home_keyboard(uid))


@bot.pre_checkout_query_handler(func=lambda q: True)
def pre_checkout(query):
    try:
        with db() as con:
            row = con.execute(
                "SELECT * FROM wb2_payments WHERE payload=? AND user_id=? AND status='pending'",
                (query.invoice_payload, query.from_user.id)
            ).fetchone()
        valid = bool(row and query.currency == "XTR" and query.total_amount == STARS_PRICE)
        bot.answer_pre_checkout_query(query.id, ok=valid, error_message=None if valid else "Счёт не найден или уже недействителен.")
    except Exception:
        log.exception("Ошибка pre_checkout")
        bot.answer_pre_checkout_query(query.id, ok=False, error_message="Не удалось проверить платёж. Попробуй позже.")


@bot.message_handler(content_types=["successful_payment"])
def successful_payment(message):
    payment = message.successful_payment
    payload = payment.invoice_payload
    with db() as con:
        row = con.execute(
            "SELECT * FROM wb2_payments WHERE payload=? AND user_id=? AND status='pending'",
            (payload, message.from_user.id)
        ).fetchone()
        if not row:
            bot.send_message(message.chat.id, "Платёж получен, но заказ не найден. Напиши оператору и укажи Telegram ID.")
            return
        cur = con.execute(
            """UPDATE wb2_payments SET status='paid',charge_id=?
               WHERE payload=? AND status='pending'""",
            (payment.telegram_payment_charge_id, payload)
        )
        if cur.rowcount != 1:
            bot.send_message(message.chat.id, "Этот платёж уже обработан.")
            return
    data = {"kind": row["kind"], "pvz_id": row["pvz_id"], "pvz_name": "ПВЗ"}
    if row["pvz_id"]:
        p = owned_pvz(message.from_user.id, row["pvz_id"])
        if p:
            data["pvz_name"] = p["name"]
    deliver_ticket(message.from_user.id, message.chat.id, data, row["details"], STARS_PRICE)


# ---------------- БАЗА ЗНАНИЙ / ЗАЯВКИ ----------------

def knowledge_menu(chat):
    kb = types.InlineKeyboardMarkup()
    for key, title in [
        ("barcode", "Зависший ШК"), ("substitution", "Подмена"),
        ("defect", "Брак"), ("opening", "Открытие ПВЗ"),
        ("staff", "Сотрудники"), ("rating", "Рейтинг ПВЗ")
    ]:
        kb.add(types.InlineKeyboardButton(title, callback_data=f"kb:{key}"))
    bot.send_message(chat, "📚 <b>База знаний</b>\nВыбери тему:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("kb:"))
def knowledge_item(call):
    key = call.data.split(":")[1]
    bot.answer_callback_query(call.id)
    if call.message:
        bot.send_message(call.message.chat.id, KNOWLEDGE.get(key, "Материал не найден."))


def start_request(message, service):
    set_state(message.from_user.id, "request_details", {"service": service})
    bot.send_message(message.chat.id, "Опиши, какая помощь нужна. Заявка будет сохранена и отправлена оператору/администраторам.", reply_markup=back_keyboard())


def forward_request(uid, chat, service, details):
    with db() as con:
        u = con.execute("SELECT username,full_name FROM wb2_users WHERE user_id=?", (uid,)).fetchone()
        username = u["username"] if u else ""
        full = u["full_name"] if u else ""
        cur = con.execute(
            """INSERT INTO wb2_requests(user_id,username,full_name,service,details,created_at)
               VALUES(?,?,?,?,?,?)""",
            (uid, username, full, service, details, stamp())
        )
        rid = cur.lastrowid
    msg = (f"📩 <b>Заявка #{rid}</b>\nУслуга: {esc(service)}\n"
           f"Пользователь: {esc(full)} (@{esc(username)})\nID: <code>{uid}</code>\n\n{esc(details)}")
    sent = False
    targets = ([OPERATOR_ID] if OPERATOR_ID else []) + list(ADMIN_IDS)
    for target in set(targets):
        try:
            bot.send_message(target, msg)
            sent = True
        except Exception:
            log.exception("Не удалось уведомить получателя заявки %s", target)
    bot.send_message(chat, "✅ Заявка сохранена. " +
                     ("Уведомление отправлено." if sent else "Оператор не настроен; заявка сохранена в базе."),
                     reply_markup=home_keyboard(uid))


# ---------------- ПРОФИЛЬ / АДМИН ----------------

def profile(chat, uid):
    with db() as con:
        p = con.execute("SELECT COUNT(*) n FROM wb2_pvz WHERE user_id=? AND archived=0", (uid,)).fetchone()["n"]
        t = con.execute("SELECT COUNT(*) n FROM wb2_tickets WHERE user_id=?", (uid,)).fetchone()["n"]
        r = con.execute("SELECT COUNT(*) n FROM wb2_requests WHERE user_id=?", (uid,)).fetchone()["n"]
        u = con.execute("SELECT full_name FROM wb2_users WHERE user_id=?", (uid,)).fetchone()
    bot.send_message(chat,
        f"👤 <b>Мой профиль</b>\nИмя: {esc(u['full_name'] if u else '')}\n"
        f"Telegram ID: <code>{uid}</code>\nАктивных ПВЗ: {p}\n"
        f"Шаблонов тикетов: {t}\nЗаявок: {r}")


def admin_menu(chat):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("👥 Пользователи", callback_data="adm_users"))
    kb.add(types.InlineKeyboardButton("🏢 Все ПВЗ", callback_data="adm_pvz"))
    kb.add(types.InlineKeyboardButton("📊 Общие финансы", callback_data="adm_fin"))
    kb.add(types.InlineKeyboardButton("📩 Заявки", callback_data="adm_requests"))
    bot.send_message(chat, "🔐 <b>Админ-панель</b>", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("adm_"))
def admin_actions(call):
    if not admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Доступ запрещён", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    if not call.message:
        return
    chat = call.message.chat.id
    with db() as con:
        if call.data == "adm_users":
            n = con.execute("SELECT COUNT(*) n FROM wb2_users").fetchone()["n"]
            bot.send_message(chat, f"👥 Пользователей: <b>{n}</b>")
        elif call.data == "adm_pvz":
            rows = con.execute("SELECT user_id,name,address,archived FROM wb2_pvz ORDER BY id DESC LIMIT 50").fetchall()
            if not rows:
                bot.send_message(chat, "ПВЗ пока нет.")
            for r in rows:
                bot.send_message(chat, f"Владелец: <code>{r['user_id']}</code>\n{esc(r['name'])}\n{esc(r['address'])}\nАрхив: {r['archived']}")
        elif call.data == "adm_fin":
            rows = con.execute("SELECT kind,SUM(amount) total FROM wb2_finance GROUP BY kind").fetchall()
            sums = {r["kind"]: r["total"] or 0 for r in rows}
            bot.send_message(chat, f"Доходы: {money(sums.get('income',0))}\nРасходы: {money(sums.get('expense',0))}")
        elif call.data == "adm_requests":
            rows = con.execute("SELECT * FROM wb2_requests ORDER BY id DESC LIMIT 20").fetchall()
            if not rows:
                bot.send_message(chat, "Заявок пока нет.")
            for r in rows:
                bot.send_message(chat, f"Заявка #{r['id']} · {esc(r['service'])}\nID: <code>{r['user_id']}</code>\n{esc(r['details'])}\nСтатус: {esc(r['status'])}")


# ---------------- ЕДИНЫЙ РОУТЕР ТЕКСТА ----------------

@bot.message_handler(content_types=["text"], func=lambda m: True)
def text_router(message):
    uid, chat, text = message.from_user.id, message.chat.id, (message.text or "").strip()
    if text.startswith("/"):
        return
    register(message.from_user)

    if text == "🏢 Мои ПВЗ":
        set_state(uid)
        pvz_menu(chat)
        return
    if text == "📊 Финансы":
        set_state(uid)
        finance_menu(chat)
        return
    if text == "💰 Мотивация":
        set_state(uid)
        motivation_menu(chat, uid)
        return
    if text == "🧾 Помощник по тикетам":
        set_state(uid)
        ticket_menu(chat)
        return
    if text == "📚 База знаний":
        set_state(uid)
        knowledge_menu(chat)
        return
    if text == "🚀 Открыть ПВЗ":
        start_request(message, "Сопровождение открытия ПВЗ")
        return
    if text == "🆘 Оператор":
        start_request(message, "Связь с оператором")
        return
    if text == "👤 Мой профиль":
        set_state(uid)
        profile(chat, uid)
        return
    if text == "🔐 Админ-панель":
        set_state(uid)
        if admin(uid):
            admin_menu(chat)
        else:
            bot.send_message(chat, "Доступ запрещён.")
        return

    st = get_state(uid)
    if not st:
        bot.send_message(chat, "Не понял команду. Выбери раздел на клавиатуре или отправь /start.")
        return
    action, data = st["action"], dict(st["data"])

    if action == "pvz_name":
        if not 1 <= len(text) <= 80:
            bot.send_message(chat, "Название должно быть от 1 до 80 символов.")
            return
        data["name"] = text
        set_state(uid, "pvz_address", data)
        bot.send_message(chat, "Теперь введи адрес ПВЗ:", reply_markup=back_keyboard())

    elif action == "pvz_address":
        if not 1 <= len(text) <= 250:
            bot.send_message(chat, "Адрес должен быть от 1 до 250 символов.")
            return
        with db() as con:
            cur = con.execute(
                "INSERT INTO wb2_pvz(user_id,name,address,created_at) VALUES(?,?,?,?)",
                (uid, data["name"], text, stamp())
            )
        set_state(uid)
        bot.send_message(chat, f"✅ ПВЗ «{esc(data['name'])}» добавлен. №{cur.lastrowid}", reply_markup=home_keyboard(uid))

    elif action == "fin_amount":
        amount = parse_amount(text)
        if amount is None:
            bot.send_message(chat, "Введи положительную сумму, например 12500 или 12500,50.")
            return
        data["amount"] = amount
        set_state(uid, "fin_note", data)
        bot.send_message(chat, "Комментарий к операции или отправь «-»:", reply_markup=back_keyboard())

    elif action == "fin_note":
        note = "" if text == "-" else text[:250]
        with db() as con:
            con.execute(
                """INSERT INTO wb2_finance(user_id,pvz_id,kind,category,amount,note,period,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (uid, data["pvz_id"], data["kind"], data["category"], data["amount"], note, period(), stamp())
            )
        set_state(uid)
        bot.send_message(chat, f"✅ Добавлено: {esc(data['category'])} — {money(data['amount'])}.", reply_markup=home_keyboard(uid))

    elif action == "mot_base":
        amount = parse_amount(text)
        if amount is None:
            bot.send_message(chat, "Введи положительную базовую сумму.")
            return
        data["base"] = amount
        set_state(uid, "mot_coef", data)
        bot.send_message(chat, "Введи коэффициент, например 0.85 или 1:", reply_markup=back_keyboard())

    elif action == "mot_coef":
        try:
            coef = float(text.replace(",", "."))
            if not 0 <= coef <= 10:
                raise ValueError
        except ValueError:
            bot.send_message(chat, "Коэффициент должен быть числом от 0 до 10.")
            return
        result = data["base"] * coef
        with db() as con:
            con.execute(
                """INSERT INTO wb2_motivation(user_id,pvz_id,period,base_amount,coefficient,result,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (uid, data["pvz_id"], period(), data["base"], coef, result, stamp())
            )
        set_state(uid)
        bot.send_message(chat,
            f"💰 <b>Расчёт сохранён</b>\nБаза: {money(data['base'])}\n"
            f"Коэффициент: {coef:g}\nИтог: <b>{money(result)}</b>\n\n"
            "Это расчёт по введённым данным, не официальное начисление WB.",
            reply_markup=home_keyboard(uid))

    elif action == "ticket_details":
        if len(text) < 5:
            bot.send_message(chat, "Добавь больше деталей, чтобы шаблон был полезным.")
            return
        with db() as con:
            row = con.execute("SELECT free_ticket_used FROM wb2_users WHERE user_id=?", (uid,)).fetchone()
        if not row or not row["free_ticket_used"]:
            set_state(uid)
            deliver_ticket(uid, chat, data, text, 0)
        else:
            send_stars_invoice(chat, uid, data, text)

    elif action == "request_details":
        if len(text) < 3:
            bot.send_message(chat, "Напиши подробнее, какая помощь нужна.")
            return
        set_state(uid)
        forward_request(uid, chat, data["service"], text)

    else:
        set_state(uid)
        bot.send_message(chat, "Сценарий сброшен. Выбери раздел заново.", reply_markup=home_keyboard(uid))


# ---------------- ЗАПУСК ----------------

def run():
    init_db()
    log.info("WBPVZbot запущен. База: %s. Администраторы: %s", DB_NAME, sorted(ADMIN_IDS))
    bot.remove_webhook()
    bot.infinity_polling(
        timeout=30,
        long_polling_timeout=25,
        skip_pending=True,
        allowed_updates=["message", "callback_query", "pre_checkout_query"]
    )


if __name__ == "__main__":
    run()
