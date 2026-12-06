# -*- coding: utf-8 -*-
"""
WBPVZbot — стабильная базовая версия.
Python 3.10+
requirements.txt: pyTelegramBotAPI==4.29.1

Обязательная переменная окружения: BOT_TOKEN
Необязательные: ADMIN_IDS="123,456", OPERATOR_ID="123", DB_NAME="wpbpvz.db"

Все новые таблицы имеют префикс wb2_, чтобы не конфликтовать со старой БД.
Существующие таблицы и данные не удаляются.
"""

import os
import re
import html
import uuid
import logging
import sqlite3
import threading
from datetime import datetime, date
from decimal import Decimal, InvalidOperation

import telebot
from telebot import types

# -------------------- НАСТРОЙКИ --------------------

TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN. Добавь его в переменные окружения Dada Cloud.")

DB_NAME = os.getenv("DB_NAME", "wpbpvz.db")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()}
# Ранее в проекте были указаны эти администраторы.
ADMIN_IDS.update({1187266232, 655226511})
OPERATOR_ID = int(os.getenv("OPERATOR_ID", "0") or 0)
STARS_PRICE = 5
LOCK = threading.RLock()
USER_STATE = {}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
logger = logging.getLogger("WBPVZbot")
bot = telebot.TeleBot(TOKEN, parse_mode="HTML", threaded=True)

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
KB_TEXT = {
    "barcode": "📦 <b>Зависший ШК</b>\n\nУкажи дату и время операции, номер ШК, артикул (если известен), текущий статус и что уже проверялось. Сверься с актуальными инструкциями WB и создай обращение через официальный канал поддержки.",
    "substitution": "🔄 <b>Подмена товара</b>\n\nЗафиксируй фактические признаки несоответствия, состояние упаковки, идентификаторы и обстоятельства обнаружения. Сохрани подтверждения и не делай категоричных выводов до проверки.",
    "defect": "🛠 <b>Брак товара</b>\n\nЗафиксируй состояние товара и упаковки, дату обнаружения, артикул и доступные идентификаторы. Действуй по актуальному регламенту WB.",
    "opening": "🚀 <b>Открытие ПВЗ</b>\n\nПроверь актуальные требования WB, доступность адреса, условия помещения, ремонт, оборудование, интернет, персонал и финансовую модель. Условия площадки могут меняться — сверяй их с официальными материалами WB.",
    "staff": "👥 <b>Сотрудники</b>\n\nЗафиксируй график, обязанности, порядок передачи смены, правила работы с клиентами и действия при спорных ситуациях. Не передавай доступы и персональные данные посторонним.",
    "rating": "⭐ <b>Рейтинг ПВЗ</b>\n\nСледи за качеством обслуживания, чистотой, очередями и корректностью операций. По спорным оценкам используй только официальные инструменты WB."
}


# -------------------- БАЗА ДАННЫХ --------------------

def connect():
    con = sqlite3.connect(DB_NAME, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def month_now():
    return date.today().strftime("%Y-%m")


def init_db():
    with LOCK, connect() as con:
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
            note TEXT DEFAULT '',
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
        """)
        con.execute("CREATE INDEX IF NOT EXISTS wb2_pvz_owner ON wb2_pvz(user_id,archived)")
        con.execute("CREATE INDEX IF NOT EXISTS wb2_finance_month ON wb2_finance(user_id,period)")


def register(tg_user):
    full = " ".join(x for x in [tg_user.first_name, tg_user.last_name] if x)
    with LOCK, connect() as con:
        con.execute("""
            INSERT INTO wb2_users(user_id,username,full_name,created_at)
            VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
            username=excluded.username, full_name=excluded.full_name
        """, (tg_user.id, tg_user.username or "", full, now()))


def state(uid, action=None, data=None):
    if action is None:
        USER_STATE.pop(uid, None)
    else:
        USER_STATE[uid] = {"action": action, "data": data or {}}


def get_state(uid):
    return USER_STATE.get(uid)


def esc(s):
    return html.escape(str(s or ""))


def fmt(n):
    return f"{float(n):,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def amount_from(s):
    try:
        n = Decimal(str(s).replace(" ", "").replace(",", "."))
        return float(n) if n.is_finite() and n > 0 else None
    except (InvalidOperation, ValueError):
        return None


def is_admin(uid):
    return uid in ADMIN_IDS


def home_kb(uid):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("🏢 Мои ПВЗ", "📊 Финансы")
    kb.row("💰 Мотивация", "🧾 Помощник по тикетам")
    kb.row("📚 База знаний", "🚀 Открыть ПВЗ")
    kb.row("🆘 Оператор", "👤 Мой профиль")
    if is_admin(uid):
        kb.row("🔐 Админ-панель")
    return kb


def back_kb():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("⬅️ Главное меню", "❌ Отмена")
    return kb


def main(chat_id, text="Выбери раздел:", uid=None):
    bot.send_message(chat_id, text, reply_markup=home_kb(uid or chat_id))


def list_pvz(uid, archived=0):
    with connect() as con:
        return con.execute(
            "SELECT * FROM wb2_pvz WHERE user_id=? AND archived=? ORDER BY id DESC",
            (uid, archived)
        ).fetchall()


def owned_pvz(uid, pid, archived=0):
    with connect() as con:
        return con.execute(
            "SELECT * FROM wb2_pvz WHERE id=? AND user_id=? AND archived=?",
            (pid, uid, archived)
        ).fetchone()


def pvz_picker(uid, prefix, archived=0):
    rows = list_pvz(uid, archived)
    kb = types.InlineKeyboardMarkup()
    for p in rows:
        kb.add(types.InlineKeyboardButton(
            f"{p['name']} · #{p['id']}", callback_data=f"{prefix}:{p['id']}"
        ))
    return kb, rows


# -------------------- СТАРТ И НАВИГАЦИЯ --------------------

@bot.message_handler(commands=["start", "menu"])
def start(message):
    register(message.from_user)
    state(message.from_user.id)
    text = (
        "Привет! Я <b>WBPVZbot</b> — финансовый помощник собственника ПВЗ.\n\n"
        "Веди несколько ПВЗ, учитывай доходы и расходы, рассчитывай мотивацию, "
        "готовь шаблоны обращений и отправляй заявки оператору.\n\n"
        "Первый шаблон тикета бесплатный. Последующие — 5 Telegram Stars."
    )
    bot.send_message(message.chat.id, text, reply_markup=home_kb(message.from_user.id))


@bot.message_handler(commands=["cancel"])
def cancel(message):
    state(message.from_user.id)
    main(message.chat.id, "Действие отменено.", message.from_user.id)


@bot.message_handler(func=lambda m: m.text in ("⬅️ Главное меню", "❌ Отмена"))
def back(message):
    state(message.from_user.id)
    main(message.chat.id, "Главное меню.", message.from_user.id)


# -------------------- ПВЗ --------------------

def show_pvz_menu(chat_id):
    kb = types.InlineKeyboardMarkup()
    for label, data in [
        ("➕ Добавить ПВЗ", "pvz_add"),
        ("📋 Мои активные ПВЗ", "pvz_list"),
        ("🗄 Архивировать ПВЗ", "pvz_archive"),
        ("♻️ Восстановить ПВЗ", "pvz_restore"),
    ]:
        kb.add(types.InlineKeyboardButton(label, callback_data=data))
    bot.send_message(chat_id, "🏢 <b>Мои ПВЗ</b>\nВыбери действие:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data in ("pvz_add", "pvz_list", "pvz_archive", "pvz_restore"))
def pvz_actions(call):
    uid, chat = call.from_user.id, call.message.chat.id
    bot.answer_callback_query(call.id)
    if call.data == "pvz_add":
        state(uid, "pvz_name")
        bot.send_message(chat, "Введи название или номер ПВЗ:", reply_markup=back_kb())
    elif call.data == "pvz_list":
        rows = list_pvz(uid)
        if not rows:
            bot.send_message(chat, "Пока нет активных ПВЗ.")
        else:
            for p in rows:
                bot.send_message(chat, f"🏢 <b>{esc(p['name'])}</b>\nАдрес: {esc(p['address'])}")
    else:
        archived = 0 if call.data == "pvz_archive" else 1
        prefix = "pvzarch" if archived == 0 else "pvzrestore"
        kb, rows = pvz_picker(uid, prefix, archived)
        if rows:
            bot.send_message(chat, "Выбери ПВЗ:", reply_markup=kb)
        else:
            bot.send_message(chat, "Нет ПВЗ для этой операции.")


@bot.callback_query_handler(func=lambda c: c.data.startswith(("pvzarch:", "pvzrestore:")))
def pvz_archive_callback(call):
    try:
        pid = int(call.data.split(":")[1])
    except ValueError:
        bot.answer_callback_query(call.id, "Некорректный ID")
        return
    archive = 1 if call.data.startswith("pvzarch:") else 0
    with connect() as con:
        cur = con.execute(
            "UPDATE wb2_pvz SET archived=? WHERE id=? AND user_id=?",
            (archive, pid, call.from_user.id)
        )
    bot.answer_callback_query(call.id, "Готово" if cur.rowcount else "ПВЗ не найден")
    bot.send_message(call.message.chat.id,
                     "ПВЗ архивирован, финансовая история сохранена." if archive else "ПВЗ восстановлен.")


# -------------------- ФИНАНСЫ --------------------

def finance_menu(chat):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("➕ Добавить доход/расход", callback_data="fin_add"))
    kb.add(types.InlineKeyboardButton("📊 Отчёт по ПВЗ", callback_data="fin_one"))
    kb.add(types.InlineKeyboardButton("🏢 Общий отчёт", callback_data="fin_all"))
    bot.send_message(chat, "📊 <b>Финансы</b>", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data in ("fin_add", "fin_one", "fin_all"))
def finance_actions(call):
    uid, chat = call.from_user.id, call.message.chat.id
    bot.answer_callback_query(call.id)
    if call.data == "fin_all":
        finance_report(chat, uid, None)
        return
    rows = list_pvz(uid)
    if not rows:
        bot.send_message(chat, "Сначала добавь ПВЗ.")
        return
    kb, _ = pvz_picker(uid, "finpvz")
    state(uid, "fin_choose", {"mode": call.data})
    bot.send_message(chat, "Выбери ПВЗ:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("finpvz:"))
def finance_choose_pvz(call):
    try:
        pid = int(call.data.split(":")[1])
    except ValueError:
        bot.answer_callback_query(call.id, "Ошибка выбора")
        return
    p = owned_pvz(call.from_user.id, pid)
    st = get_state(call.from_user.id)
    if not p or not st or st["action"] != "fin_choose":
        bot.answer_callback_query(call.id, "Начни операцию заново")
        return
    bot.answer_callback_query(call.id)
    if st["data"]["mode"] == "fin_one":
        state(call.from_user.id)
        finance_report(call.message.chat.id, call.from_user.id, pid)
    else:
        state(call.from_user.id, "fin_kind", {"pvz_id": pid})
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("💚 Доход", callback_data="finkind:income"))
        kb.add(types.InlineKeyboardButton("❤️ Расход", callback_data="finkind:expense"))
        bot.send_message(call.message.chat.id, "Что добавляем?", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("finkind:"))
def finance_kind(call):
    st = get_state(call.from_user.id)
    if not st or st["action"] != "fin_kind":
        bot.answer_callback_query(call.id, "Начни заново")
        return
    kind = call.data.split(":")[1]
    cats = INCOME if kind == "income" else EXPENSE
    kb = types.InlineKeyboardMarkup()
    for i, cat in enumerate(cats):
        kb.add(types.InlineKeyboardButton(cat, callback_data=f"fincat:{kind}:{i}"))
    bot.answer_callback_query(call.id)
    state(call.from_user.id, "fin_category", {"pvz_id": st["data"]["pvz_id"], "kind": kind})
    bot.send_message(call.message.chat.id, "Выбери категорию:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("fincat:"))
def finance_category(call):
    st = get_state(call.from_user.id)
    if not st or st["action"] != "fin_category":
        bot.answer_callback_query(call.id, "Начни заново")
        return
    _, kind, index = call.data.split(":")
    cats = INCOME if kind == "income" else EXPENSE
    try:
        cat = cats[int(index)]
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Категория не найдена")
        return
    data = dict(st["data"])
    data["category"] = cat
    state(call.from_user.id, "fin_amount", data)
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, f"Введи сумму для категории «{esc(cat)}» в рублях:", reply_markup=back_kb())


def finance_report(chat, uid, pid):
    period = month_now()
    with connect() as con:
        if pid is None:
            rows = con.execute("""
                SELECT kind, SUM(amount) total FROM wb2_finance
                WHERE user_id=? AND period=? GROUP BY kind
            """, (uid, period)).fetchall()
            count = con.execute("SELECT COUNT(*) n FROM wb2_pvz WHERE user_id=? AND archived=0", (uid,)).fetchone()["n"]
            title = f"Все активные ПВЗ ({count})"
        else:
            rows = con.execute("""
                SELECT kind, SUM(amount) total FROM wb2_finance
                WHERE user_id=? AND pvz_id=? AND period=? GROUP BY kind
            """, (uid, pid, period)).fetchall()
            p = owned_pvz(uid, pid)
            title = p["name"] if p else f"ПВЗ #{pid}"
    inc = sum(r["total"] for r in rows if r["kind"] == "income")
    exp = sum(r["total"] for r in rows if r["kind"] == "expense")
    bot.send_message(chat,
        f"📊 <b>Отчёт за {period}</b>\n{esc(title)}\n\n"
        f"Доходы: <b>{fmt(inc)}</b>\nРасходы: <b>{fmt(exp)}</b>\n"
        f"Прибыль: <b>{fmt(inc-exp)}</b>")


# -------------------- МОТИВАЦИЯ --------------------

def motivation_menu(chat):
    rows_text = (
        "💰 <b>Расчёт мотивации</b>\n\n"
        "Введи базовую сумму начисления WB и коэффициент (например, 0.85 или 1.0). "
        "Бот рассчитает произведение суммы на коэффициент. Это вспомогательный "
        "расчёт, а не официальный калькулятор WB: используй фактические правила "
        "и показатели из своего кабинета."
    )
    kb, rows = pvz_picker_for_message(chat, "motpvz")
    if rows:
        bot.send_message(chat, rows_text, reply_markup=kb)
    else:
        bot.send_message(chat, "Сначала добавь ПВЗ.")


def pvz_picker_for_message(chat, prefix):
    # Для текущего пользователя chat_id совпадает с Telegram user_id в личном чате.
    return pvz_picker(chat, prefix)


@bot.callback_query_handler(func=lambda c: c.data.startswith("motpvz:"))
def motivation_choose(call):
    try:
        pid = int(call.data.split(":")[1])
    except ValueError:
        bot.answer_callback_query(call.id, "Ошибка")
        return
    p = owned_pvz(call.from_user.id, pid)
    if not p:
        bot.answer_callback_query(call.id, "ПВЗ не найден")
        return
    state(call.from_user.id, "mot_base", {"pvz_id": pid})
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, "Введи базовую сумму начисления в рублях:", reply_markup=back_kb())


# -------------------- ТИКЕТЫ --------------------

def ticket_menu(chat):
    kb = types.InlineKeyboardMarkup()
    for key, title in TICKETS.items():
        kb.add(types.InlineKeyboardButton(title, callback_data=f"ticket:{key}"))
    bot.send_message(chat, "🧾 <b>Помощник по тикетам</b>\nПервый шаблон бесплатный, следующие — 5 Stars.", reply_markup=kb)


def make_ticket(kind, details, pvz_name):
    intro = {
        "barcode": "Просим проверить ситуацию с зависшим штрихкодом и разъяснить порядок завершения операции.",
        "substitution": "Просим проверить ситуацию с предполагаемой подменой товара и сообщить дальнейший порядок действий.",
        "defect": "Просим рассмотреть ситуацию с товаром, у которого обнаружены признаки брака, и разъяснить дальнейший порядок действий."
    }[kind]
    return (f"Тема: {TICKETS[kind]}\nПВЗ: {pvz_name}\n\nЗдравствуйте!\n{intro}\n\n"
            f"Описание ситуации:\n{details}\n\nПросим проверить информацию и сообщить дальнейший порядок действий.\nСпасибо.")


def save_ticket(uid, chat, data, details, stars=0):
    text = make_ticket(data["kind"], details, data.get("pvz_name", "Не указан"))
    with connect() as con:
        con.execute("""INSERT INTO wb2_tickets(user_id,pvz_id,kind,details,generated,paid_stars,created_at)
                       VALUES(?,?,?,?,?,?,?)""",
                    (uid, data.get("pvz_id"), data["kind"], details, text, stars, now()))
        if stars == 0:
            con.execute("UPDATE wb2_users SET free_ticket_used=1 WHERE user_id=?", (uid,))
    bot.send_message(chat, "✅ Шаблон готов. Проверь данные и при необходимости отредактируй перед отправкой:")
    bot.send_message(chat, f"<pre>{esc(text)}</pre>", reply_markup=home_kb(uid))


@bot.callback_query_handler(func=lambda c: c.data.startswith("ticket:"))
def ticket_type(call):
    kind = call.data.split(":")[1]
    if kind not in TICKETS:
        bot.answer_callback_query(call.id, "Неизвестный тип")
        return
    rows = list_pvz(call.from_user.id)
    bot.answer_callback_query(call.id)
    if rows:
        kb, _ = pvz_picker(call.from_user.id, "ticketpvz")
        state(call.from_user.id, "ticket_choose", {"kind": kind})
        bot.send_message(call.message.chat.id, "Выбери ПВЗ:", reply_markup=kb)
    else:
        state(call.from_user.id, "ticket_details", {"kind": kind, "pvz_id": None, "pvz_name": "Не указан"})
        bot.send_message(call.message.chat.id, "Опиши проблему подробно:", reply_markup=back_kb())


@bot.callback_query_handler(func=lambda c: c.data.startswith("ticketpvz:"))
def ticket_pvz(call):
    try:
        pid = int(call.data.split(":")[1])
    except ValueError:
        bot.answer_callback_query(call.id, "Ошибка")
        return
    p = owned_pvz(call.from_user.id, pid)
    st = get_state(call.from_user.id)
    if not p or not st or st["action"] != "ticket_choose":
        bot.answer_callback_query(call.id, "Начни заново")
        return
    data = dict(st["data"])
    data.update({"pvz_id": pid, "pvz_name": p["name"]})
    state(call.from_user.id, "ticket_details", data)
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, "Опиши проблему: дата, ШК/артикул и что уже проверялось.", reply_markup=back_kb())


# -------------------- БАЗА ЗНАНИЙ --------------------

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
    bot.send_message(call.message.chat.id, KB_TEXT.get(key, "Материал не найден."))


# -------------------- ОПЕРАТОР / ОТКРЫТИЕ ПВЗ --------------------

def operator_request(chat, user, service):
    state(user.id, "request_details", {"service": service})
    bot.send_message(chat, "Опиши, какая помощь нужна. Оператор получит заявку.", reply_markup=back_kb())


def forward_request(uid, chat, service, details):
    with connect() as con:
        row = con.execute("SELECT username,full_name FROM wb2_users WHERE user_id=?", (uid,)).fetchone()
        username = row["username"] if row else ""
        full = row["full_name"] if row else ""
        cur = con.execute("""INSERT INTO wb2_requests(user_id,username,full_name,service,details,created_at)
                             VALUES(?,?,?,?,?,?)""",
                          (uid, username, full, service, details, now()))
        req_id = cur.lastrowid
    msg = (f"📩 <b>Новая заявка #{req_id}</b>\nУслуга: {esc(service)}\n"
           f"Пользователь: {esc(full)} (@{esc(username)})\nID: <code>{uid}</code>\n\n{esc(details)}")
    delivered = False
    if OPERATOR_ID:
        try:
            bot.send_message(OPERATOR_ID, msg)
            delivered = True
        except Exception:
            logger.exception("Не удалось отправить заявку оператору")
    for admin in ADMIN_IDS:
        try:
            bot.send_message(admin, msg)
            delivered = True
        except Exception:
            logger.exception("Не удалось отправить заявку администратору %s", admin)
    bot.send_message(chat, "✅ Заявка сохранена. " + ("Оператору отправлено уведомление." if delivered else "Заявка сохранена; оператор не настроен, администратор сможет увидеть её в панели."), reply_markup=home_kb(uid))


# -------------------- ПРОФИЛЬ И АДМИН --------------------

def profile(chat, uid):
    with connect() as con:
        u = con.execute("SELECT * FROM wb2_users WHERE user_id=?", (uid,)).fetchone()
        p = con.execute("SELECT COUNT(*) n FROM wb2_pvz WHERE user_id=? AND archived=0", (uid,)).fetchone()["n"]
        t = con.execute("SELECT COUNT(*) n FROM wb2_tickets WHERE user_id=?", (uid,)).fetchone()["n"]
        r = con.execute("SELECT COUNT(*) n FROM wb2_requests WHERE user_id=?", (uid,)).fetchone()["n"]
    bot.send_message(chat,
        f"👤 <b>Мой профиль</b>\nИмя: {esc(u['full_name'] if u else '')}\n"
        f"Telegram ID: <code>{uid}</code>\nАктивных ПВЗ: {p}\n"
        f"Создано шаблонов тикетов: {t}\nЗаявок оператору: {r}")


def admin_menu(chat):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("👥 Пользователи", callback_data="adm_users"))
    kb.add(types.InlineKeyboardButton("🏢 Все ПВЗ", callback_data="adm_pvz"))
    kb.add(types.InlineKeyboardButton("📊 Финансы пользователей", callback_data="adm_fin"))
    kb.add(types.InlineKeyboardButton("📩 Заявки оператору", callback_data="adm_requests"))
    bot.send_message(chat, "🔐 <b>Админ-панель</b>", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("adm_"))
def admin_actions(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Доступ запрещён", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    chat = call.message.chat.id
    with connect() as con:
        if call.data == "adm_users":
            n = con.execute("SELECT COUNT(*) n FROM wb2_users").fetchone()["n"]
            bot.send_message(chat, f"👥 Всего пользователей в новой версии: <b>{n}</b>")
        elif call.data == "adm_pvz":
            rows = con.execute("SELECT user_id,name,address,archived FROM wb2_pvz ORDER BY id DESC LIMIT 50").fetchall()
            if not rows:
                bot.send_message(chat, "ПВЗ пока нет.")
            else:
                for r in rows:
                    bot.send_message(chat, f"ID владельца: <code>{r['user_id']}</code>\n{esc(r['name'])}\n{esc(r['address'])}\nАрхив: {r['archived']}")
        elif call.data == "adm_fin":
            rows = con.execute("SELECT kind,SUM(amount) total FROM wb2_finance GROUP BY kind").fetchall()
            totals = {r["kind"]: r["total"] for r in rows}
            bot.send_message(chat, f"Доходы: {fmt(totals.get('income',0))}\nРасходы: {fmt(totals.get('expense',0))}")
        elif call.data == "adm_requests":
            rows = con.execute("SELECT * FROM wb2_requests ORDER BY id DESC LIMIT 20").fetchall()
            if not rows:
                bot.send_message(chat, "Заявок пока нет.")
            for r in rows:
                bot.send_message(chat, f"Заявка #{r['id']} · {esc(r['service'])}\nПользователь: <code>{r['user_id']}</code>\n{esc(r['details'])}\nСтатус: {esc(r['status'])}")


# -------------------- ОБРАБОТЧИКИ ТЕКСТА --------------------

@bot.message_handler(content_types=["text"], func=lambda m: True)
def text_router(message):
    uid, chat, text = message.from_user.id, message.chat.id, (message.text or "").strip()
    if text.startswith("/"):
        return
    register(message.from_user)

    # Навигация по основным разделам
    if text == "🏢 Мои ПВЗ":
        state(uid)
        show_pvz_menu(chat)
        return
    if text == "📊 Финансы":
        state(uid)
        finance_menu(chat)
        return
    if text == "💰 Мотивация":
        state(uid)
        motivation_menu(chat)
        return
    if text == "🧾 Помощник по тикетам":
        state(uid)
        ticket_menu(chat)
        return
    if text == "📚 База знаний":
        state(uid)
        knowledge_menu(chat)
        return
    if text == "🚀 Открыть ПВЗ":
        operator_request(chat, message.from_user, "Сопровождение открытия ПВЗ")
        return
    if text == "🆘 Оператор":
        operator_request(chat, message.from_user, "Связь с оператором")
        return
    if text == "👤 Мой профиль":
        state(uid)
        profile(chat, uid)
        return
    if text == "🔐 Админ-панель":
        if is_admin(uid):
            state(uid)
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
        if len(text) > 80:
            bot.send_message(chat, "Название слишком длинное. Введи до 80 символов.")
            return
        data["name"] = text
        state(uid, "pvz_address", data)
        bot.send_message(chat, "Теперь введи адрес ПВЗ:", reply_markup=back_kb())
    elif action == "pvz_address":
        if len(text) > 250:
            bot.send_message(chat, "Адрес слишком длинный. Сократи его.")
            return
        with connect() as con:
            cur = con.execute("INSERT INTO wb2_pvz(user_id,name,address,created_at) VALUES(?,?,?,?)",
                              (uid, data["name"], text, now()))
        state(uid)
        bot.send_message(chat, f"✅ ПВЗ «{esc(data['name'])}» добавлен. Номер записи: #{cur.lastrowid}", reply_markup=home_kb(uid))
    elif action == "fin_amount":
        amount = amount_from(text)
        if amount is None:
            bot.send_message(chat, "Введи положительную сумму, например 12500 или 12500,50.")
            return
        data["amount"] = amount
        state(uid, "fin_note", data)
        bot.send_message(chat, "Комментарий к операции (или отправь «-»):", reply_markup=back_kb())
    elif action == "fin_note":
        note = "" if text == "-" else text[:250]
        with connect() as con:
            con.execute("""INSERT INTO wb2_finance(user_id,pvz_id,kind,category,amount,note,period,created_at)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (uid, data["pvz_id"], data["kind"], data["category"], data["amount"], note, month_now(), now()))
        state(uid)
        bot.send_message(chat, f"✅ Запись добавлена: {esc(data['category'])} — {fmt(data['amount'])}.", reply_markup=home_kb(uid))
    elif action == "mot_base":
        amount = amount_from(text)
        if amount is None:
            bot.send_message(chat, "Введи положительную сумму начисления.")
            return
        data["base"] = amount
        state(uid, "mot_coef", data)
        bot.send_message(chat, "Введи коэффициент числом (например, 0.85 или 1):", reply_markup=back_kb())
    elif action == "mot_coef":
        try:
            coef = float(text.replace(",", "."))
            if not 0 <= coef <= 10:
                raise ValueError
        except ValueError:
            bot.send_message(chat, "Коэффициент должен быть числом от 0 до 10.")
            return
        result = data["base"] * coef
        with connect() as con:
            con.execute("""INSERT INTO wb2_motivation(user_id,pvz_id,period,base_amount,coefficient,result,created_at)
                           VALUES(?,?,?,?,?,?,?)""",
                        (uid, data["pvz_id"], month_now(), data["base"], coef, result, now()))
        state(uid)
        bot.send_message(chat, f"💰 <b>Расчёт сохранён</b>\nБаза: {fmt(data['base'])}\nКоэффициент: {coef:g}\nИтог: <b>{fmt(result)}</b>\n\nЭто математический расчёт по введённым данным, не официальное начисление WB.", reply_markup=home_kb(uid))
    elif action == "ticket_details":
        if len(text) < 5:
            bot.send_message(chat, "Добавь больше деталей, чтобы шаблон был полезным.")
            return
        with connect() as con:
            u = con.execute("SELECT free_ticket_used FROM wb2_users WHERE user_id=?", (uid,)).fetchone()
        if u and not u["free_ticket_used"]:
            save_ticket(uid, chat, data, text, 0)
        else:
            state(uid, "ticket_payment_pending", {"ticket_data": data, "details": text})
            bot.send_message(chat, "Бесплатный шаблон уже использован. Следующий шаблон стоит 5 Telegram Stars. В этой версии оплата включается отдельным проверенным платёжным модулем; пока отправь заявку оператору для оформления.")
            forward_request(uid, chat, "Платный шаблон тикета", f"{TICKETS[data['kind']]}\n\n{text}")
            state(uid)
    elif action == "request_details":
        if len(text) < 3:
            bot.send_message(chat, "Напиши несколько слов о том, какая помощь нужна.")
            return
        service = data["service"]
        state(uid)
        forward_request(uid, chat, service, text)
    else:
        state(uid)
        bot.send_message(chat, "Сценарий сброшен. Выбери раздел заново.", reply_markup=home_kb(uid))


# -------------------- ЗАПУСК --------------------

def run():
    init_db()
    logger.info("WBPVZbot started. DB=%s, admins=%s", DB_NAME, sorted(ADMIN_IDS))
    # Удаляем накопившиеся старые обновления, затем запускаем long polling.
    bot.remove_webhook()
    bot.infinity_polling(
        timeout=30,
        long_polling_timeout=25,
        skip_pending=True,
        allowed_updates=["message", "callback_query", "pre_checkout_query"]
    )


if __name__ == "__main__":
    run()