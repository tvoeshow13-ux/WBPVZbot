# -*- coding: utf-8 -*-
"""
WB Support Expert — Telegram bot.
Python 3.10+
Install: pip install -r requirements.txt

Required environment:
  BOT_TOKEN
  OPENAI_API_KEY
  ADMIN_IDS              comma-separated Telegram user IDs

Optional:
  OPENAI_MODEL           default gpt-6.3-astra
  DB_NAME                default wb_support_expert.db
  FILES_DIR              default user_files
  MAX_FILE_MB            default 15
  SUPPORT_USERNAME       without @
  TERMS_URL              optional URL
  STARS_SIMPLE, STARS_FINE, STARS_HOLD, STARS_BARCODE, STARS_CONSULT, STARS_FULL
                          Telegram Stars prices. Set these in Dada Cloud or in Admin > Tariffs.
IMPORTANT: RUB prices are display prices. Digital services inside Telegram are paid in XTR Stars.
Do not set Stars prices until you have chosen and checked the actual prices.
"""

import os
import re
import io
import json
import uuid
import html
import base64
import logging
import sqlite3
import threading
from pathlib import Path
from datetime import datetime, timedelta

import telebot
from telebot import types
from openai import OpenAI

# ---------------- CONFIG ----------------

TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("BOT_TOKEN is missing. Add it to Dada Cloud environment variables.")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6.3-astra").strip()
DB_NAME = os.getenv("DB_NAME", "wb_support_expert.db")
FILES_DIR = Path(os.getenv("FILES_DIR", "user_files"))
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "15"))
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@")
TERMS_URL = os.getenv("TERMS_URL", "").strip()

ADMIN_IDS = {
    int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",")
    if x.isdigit()
}
if not ADMIN_IDS:
    logging.warning("ADMIN_IDS is empty. Admin panel will not be available until configured.")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
log = logging.getLogger("wb_support_expert")

bot = telebot.TeleBot(TOKEN, parse_mode="HTML", threaded=True)
ai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None
DB_LOCK = threading.RLock()
AI_LOCK = threading.RLock()

# Service keys and customer-facing RUB prices.
SERVICE_DEFAULTS = [
    ("simple", "✍️ Простое обращение", 99, "Подготовка одного текста обращения по одной проблеме."),
    ("fine", "⚖️ Оспаривание штрафа", 149, "Разбор одного штрафа и подготовка одного проекта обращения."),
    ("hold", "💳 Проверка удержания", 199, "Анализ одного удержания по предоставленным данным и проект возражения."),
    ("barcode", "📦 Зависший ШК / брак", 149, "Разбор одной ситуации и подготовка одного проекта обращения."),
    ("consult", "💬 Персональная консультация", 299, "Разбор одной ситуации и письменные рекомендации."),
    ("full", "🧩 Комплексное сопровождение", 300, "Одна проблема, один ПВЗ, анализ материалов и одно обращение.")
]
SERVICE_KEYS = {x[0] for x in SERVICE_DEFAULTS}
STAR_ENV = {
    "simple": "STARS_SIMPLE", "fine": "STARS_FINE", "hold": "STARS_HOLD",
    "barcode": "STARS_BARCODE", "consult": "STARS_CONSULT", "full": "STARS_FULL"
}

SYSTEM_PROMPT = """
Ты — ИИ-консультант независимого сервиса WB Support Expert, который помогает собственникам
и менеджерам пунктов выдачи заказов Wildberries. Ты не являешься сотрудником или официальным
представителем Wildberries и не имеешь доступа к внутренним системам WB.
Отвечай на русском, спокойно, практично и по делу. Не выдумывай правила, пункты оферты,
сроки, тарифы, внутренние инструкции, статусы и факты. Если не уверен — прямо скажи, что
нужен актуальный документ/скриншот или проверка человеком. Не обещай отмену штрафа или возврат
денег. Не проси пароль, SMS-код, код Telegram, доступ к кабинету или банковские данные.
Разделяй подтверждённые факты, предположения и вопросы. Для спорных штрафов/удержаний проси
дату, сумму, формулировку причины, ID/номер операции, скриншоты и уже предпринятые действия.
ИИ может дать предварительную информацию и подготовить черновик, но окончательное заключение
и отправка платного результата клиенту выполняются только после проверки и одобрения владельцем
сервиса. Не называй черновик утверждённым решением.
"""

# ---------------- DB ----------------

def db():
    con = sqlite3.connect(DB_NAME, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def esc(value):
    return html.escape(str(value or ""))


def is_admin(uid):
    return uid in ADMIN_IDS


def init_db():
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    with DB_LOCK, db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            username TEXT DEFAULT '',
            full_name TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_state(
            user_id INTEGER PRIMARY KEY,
            state TEXT NOT NULL,
            data TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chat_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_chat_history_user ON chat_history(user_id,id);
        CREATE TABLE IF NOT EXISTS pvz(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            address TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS services(
            service_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            price_rub INTEGER NOT NULL,
            price_stars INTEGER NOT NULL DEFAULT 0,
            description TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS requests(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            service_key TEXT NOT NULL,
            service_title TEXT NOT NULL,
            price_rub INTEGER NOT NULL,
            price_stars INTEGER NOT NULL DEFAULT 0,
            pvz_name TEXT DEFAULT '',
            details TEXT NOT NULL,
            ai_draft TEXT DEFAULT '',
            admin_result TEXT DEFAULT '',
            terms_accepted_at TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Ожидает оплаты',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_requests_user ON requests(user_id,id);
        CREATE TABLE IF NOT EXISTS attachments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            file_id TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            mime_type TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY(request_id) REFERENCES requests(id)
        );
        CREATE TABLE IF NOT EXISTS payments(
            payload TEXT PRIMARY KEY,
            request_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            amount_stars INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            charge_id TEXT UNIQUE,
            created_at TEXT NOT NULL,
            paid_at TEXT DEFAULT '',
            FOREIGN KEY(request_id) REFERENCES requests(id)
        );
        """)        CREATE TABLE IF NOT EXISTS support_threads(
            user_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'Открыто',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS support_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            sender_role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_support_messages_user
        ON support_messages(user_id,id);
        request_cols = {row["name"] for row in con.execute("PRAGMA table_info(requests)")}
        if "terms_accepted_at" not in request_cols:
            con.execute("ALTER TABLE requests ADD COLUMN terms_accepted_at TEXT DEFAULT ''")
        for key, title, rub, description in SERVICE_DEFAULTS:
            env_stars = int(os.getenv(STAR_ENV[key], "0") or 0)
            con.execute(
                """INSERT OR IGNORE INTO services
                   (service_key,title,price_rub,price_stars,description,active)
                   VALUES(?,?,?,?,?,1)""",
                (key, title, rub, env_stars, description)
            )


def register(user):
    full_name = " ".join(x for x in [user.first_name, user.last_name] if x)
    with DB_LOCK, db() as con:
        con.execute(
            """INSERT INTO users(user_id,username,full_name,created_at,last_seen)
               VALUES(?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
               username=excluded.username,full_name=excluded.full_name,last_seen=excluded.last_seen""",
            (user.id, user.username or "", full_name, now(), now())
        )


def set_state(uid, state="", data=None):
    with DB_LOCK, db() as con:
        if not state:
            con.execute("DELETE FROM user_state WHERE user_id=?", (uid,))
        else:
            con.execute(
                """INSERT INTO user_state(user_id,state,data,updated_at) VALUES(?,?,?,?)
                   ON CONFLICT(user_id) DO UPDATE SET state=excluded.state,
                   data=excluded.data,updated_at=excluded.updated_at""",
                (uid, state, json.dumps(data or {}, ensure_ascii=False), now())
            )


def get_state(uid):
    with db() as con:
        row = con.execute("SELECT state,data FROM user_state WHERE user_id=?", (uid,)).fetchone()
    if not row:
        return None
    try:
        return {"state": row["state"], "data": json.loads(row["data"] or "{}")}
    except Exception:
        return None


def get_service(key):
    with db() as con:
        return con.execute("SELECT * FROM services WHERE service_key=?", (key,)).fetchone()


def active_services():
    with db() as con:
        return con.execute("SELECT * FROM services WHERE active=1 ORDER BY rowid").fetchall()


# ---------------- KEYBOARDS / MENUS ----------------

def main_keyboard(uid):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("🧠 Задать вопрос ИИ", "🧾 Заказать помощь")
    kb.row("📂 Мои заявки", "🏢 Мои ПВЗ")
    kb.row("👤 Мой профиль", "🆘 Поддержка")
    if is_admin(uid):
        kb.row("🔐 Админ-панель")
    return kb


def back_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("⬅️ Главное меню", "❌ Отмена")
    return kb


def main_menu(chat_id, uid, text="Главное меню WB Support Expert. Выбери действие:"):
    bot.send_message(chat_id, text, reply_markup=main_keyboard(uid))


def inline_service_keyboard():
    kb = types.InlineKeyboardMarkup(row_width=1)
    for s in active_services():
        kb.add(types.InlineKeyboardButton(
            f"{s['title']} — {s['price_rub']} ₽",
            callback_data=f"service:{s['service_key']}"
        ))
    kb.add(types.InlineKeyboardButton("⬅️ Главное меню", callback_data="menu"))
    return kb


def admin_keyboard():
    kb = types.InlineKeyboardMarkup(row_width=1)

    kb.add(types.InlineKeyboardButton(
        "🆕 Новые / в работе",
        callback_data="adm:requests"
    ))

    kb.add(types.InlineKeyboardButton(
        "💰 Тарифы и Stars",
        callback_data="adm:tariffs"
    ))

    kb.add(types.InlineKeyboardButton(
        "📊 Статистика",
        callback_data="adm:stats"
    ))

    kb.add(types.InlineKeyboardButton(
        "👥 Пользователи",
        callback_data="adm:users"
    ))

    kb.add(types.InlineKeyboardButton(
        "🆘 Обращения поддержки",
        callback_data="sup:list"
    ))

    kb.add(types.InlineKeyboardButton(
        "⬅️ Главное меню",
        callback_data="menu"
    ))

    return kb


# ---------------- AI ----------------

def save_chat(uid, role, content):
    with DB_LOCK, db() as con:
        con.execute(
            "INSERT INTO chat_history(user_id,role,content,created_at) VALUES(?,?,?,?)",
            (uid, role, content[:12000], now())
        )
        # Keep the latest 24 messages per user.
        con.execute(
            """DELETE FROM chat_history WHERE user_id=? AND id NOT IN
               (SELECT id FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT 24)""",
            (uid, uid)
        )


def ai_reply(uid, user_text, image_path=None):
    if not ai_client:
        return ("ИИ пока не подключён: администратор должен добавить OPENAI_API_KEY "
                "в переменные окружения Dada Cloud.")
    with AI_LOCK:
        with db() as con:
            rows = con.execute(
                "SELECT role,content FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT 12",
                (uid,)
            ).fetchall()
        history = [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
        content = [{"type": "input_text", "text": user_text}]
        if image_path and Path(image_path).exists():
            raw = Path(image_path).read_bytes()
            mime = "image/jpeg"
            suffix = Path(image_path).suffix.lower()
            if suffix == ".png":
                mime = "image/png"
            elif suffix == ".webp":
                mime = "image/webp"
            data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            content.append({"type": "input_image", "image_url": data_url})
        try:
            response = ai_client.responses.create(
                model=OPENAI_MODEL,
                instructions=SYSTEM_PROMPT,
                input=history + [{"role": "user", "content": content}],
                max_output_tokens=900
            )
            answer = (response.output_text or "").strip()
            if not answer:
                answer = "Не получилось сформировать ответ. Попробуй переформулировать вопрос."
            save_chat(uid, "user", user_text)
            save_chat(uid, "assistant", answer)
            return answer
        except Exception:
            log.exception("OpenAI API error for user %s", uid)
            return ("Сейчас не удалось получить ответ от ИИ. Попробуй ещё раз через минуту "
                    "или передай вопрос оператору.")


def ai_request_draft(uid, service_title, details, attachment_text="", attachments=None):
    prompt = (
        "Подготовь ВНУТРЕННИЙ ЧЕРНОВИК для проверки владельцем сервиса. "
        "Не обращайся к клиенту как будто решение уже утверждено. "
        "Структура: 1) краткое резюме; 2) что подтверждено; 3) чего не хватает; "
        "4) возможные направления проверки без выдуманных пунктов правил; "
        "5) черновик обращения, только если данных достаточно; 6) риски и вопросы владельцу. "
        "Не обещай отмену штрафа/возврат денег.\n\n"
        f"Услуга: {service_title}\nДанные клиента:\n{details}\n"
        f"Текст из приложений (если есть):\n{attachment_text[:10000]}"
    )
    if not ai_client:
        return "ИИ не подключён. Нужна ручная проверка заявки."
    try:
        content = [{"type": "input_text", "text": prompt}]
        image_count = 0
        for item in (attachments or []):
            path = Path(item.get("path", ""))
            mime = item.get("mime", "")
            if path.exists() and mime.startswith("image/") and image_count < 4 and path.stat().st_size <= 8 * 1024 * 1024:
                raw = path.read_bytes()
                mime_safe = mime if mime in ("image/jpeg", "image/png", "image/webp", "image/gif") else "image/jpeg"
                data_url = f"data:{mime_safe};base64,{base64.b64encode(raw).decode('ascii')}"
                content.append({"type": "input_image", "image_url": data_url})
                image_count += 1
        response = ai_client.responses.create(
            model=OPENAI_MODEL,
            instructions=SYSTEM_PROMPT + "\nТы выполняешь предварительный анализ заявки для внутренней проверки. Если изображение нечёткое или не содержит нужных данных, прямо укажи это.",
            input=[{"role": "user", "content": content}],
            max_output_tokens=1400
        )
        return (response.output_text or "ИИ не вернул черновик.").strip()
    except Exception:
        log.exception("AI draft error")
        return "Не удалось сформировать ИИ-черновик. Требуется ручной анализ."


# ---------------- REQUEST INTAKE AGENT ----------------

INTAKE_QUESTIONS = {
    "simple": [
        ("pvz", "Как называется ПВЗ и где он находится? Можно написать название и город."),
        ("problem", "Что произошло? Опиши ситуацию своими словами."),
        ("date", "Когда это произошло? Укажи дату и примерное время или напиши «не знаю»."),
        ("goal", "Что именно нужно получить от поддержки WB?"),
        ("proof", "Какие есть доказательства: скриншоты, номера операций, переписка? Напиши или приложи файлы.")
    ],
    "fine": [
        ("pvz", "Как называется ПВЗ и в каком городе он находится?"),
        ("fine", "Какая сумма штрафа и как WB указал его причину?"),
        ("date", "Когда выставили штраф? Укажи дату."),
        ("id", "Есть ли номер штрафа, операции или обращения? Если нет — напиши «нет»."),
        ("story", "Опиши, почему считаешь штраф ошибочным. Что произошло фактически?"),
        ("proof", "Какие доказательства есть? Прикрепи скриншоты/документы или перечисли их.")
    ],
    "hold": [
        ("pvz", "Как называется ПВЗ и в каком городе он находится?"),
        ("amount", "Какая сумма удержания?"),
        ("date", "Когда появилось удержание?"),
        ("reason", "Как WB объяснил удержание? Укажи формулировку максимально точно."),
        ("id", "Есть ли номер операции, акта или обращения?"),
        ("proof", "Прикрепи документы/скриншоты или напиши, какие подтверждения есть.")
    ],
    "barcode": [
        ("pvz", "Как называется ПВЗ и в каком городе он находится?"),
        ("type", "Что случилось: зависший ШК, брак или другая проблема?"),
        ("barcode", "Укажи ШК, артикул или другие идентификаторы, если они есть."),
        ("date", "Когда обнаружили проблему?"),
        ("story", "Что уже предпринимали и какой ответ получили?"),
        ("proof", "Прикрепи скриншоты/фото или опиши имеющиеся доказательства.")
    ],
    "consult": [
        ("pvz", "Как называется ПВЗ и в каком городе он находится?"),
        ("topic", "По какому вопросу нужна консультация?"),
        ("story", "Опиши ситуацию и чего хочешь добиться."),
        ("date", "Когда возникла проблема?"),
        ("proof", "Есть ли документы или скриншоты, которые помогут разобраться?")
    ],
    "full": [
        ("pvz", "Как называется ПВЗ и в каком городе он находится?"),
        ("topic", "Опиши одну главную проблему, которую нужно решить."),
        ("date", "Когда всё произошло?"),
        ("actions", "Что уже делали и какие ответы получили?"),
        ("proof", "Прикрепи документы и скриншоты по этой проблеме.")
    ]
}


def begin_intake(chat_id, uid, service_key):
    service = get_service(service_key)
    if not service or not service["active"]:
        bot.send_message(chat_id, "Эта услуга сейчас недоступна.")
        return
    set_state(uid, "intake", {"service_key": service_key, "step": 0, "answers": {}, "files": []})
    questions = INTAKE_QUESTIONS[service_key]
    bot.send_message(
        chat_id,
        f"🧠 <b>ИИ-агент собирает данные</b>\nУслуга: {esc(service['title'])}\n"
        f"Цена: <b>{service['price_rub']} ₽</b>\n\n"
        f"{esc(questions[0][1])}\n\n"
        "Можно прикреплять фото и документы по ходу заполнения. Не отправляй пароли и коды доступа.",
        reply_markup=back_keyboard()
    )


def intake_next(message, state):
    uid, chat_id = message.from_user.id, message.chat.id
    data = state["data"]
    service_key = data["service_key"]
    questions = INTAKE_QUESTIONS[service_key]
    step = int(data.get("step", 0))
    key, _ = questions[step]
    data.setdefault("answers", {})[key] = message.text.strip()[:3000]
    step += 1
    if step < len(questions):
        data["step"] = step
        set_state(uid, "intake", data)
        bot.send_message(chat_id, esc(questions[step][1]), reply_markup=back_keyboard())
        return
    details = "\n".join(f"{k}: {v}" for k, v in data["answers"].items())
    create_request(message, data, details)


def extract_attachment_text(path, mime_type):
    try:
        if mime_type == "application/pdf" or str(path).lower().endswith(".pdf"):
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            return "\n".join((page.extract_text() or "") for page in reader.pages[:10])[:12000]
        if str(path).lower().endswith(".txt"):
            return Path(path).read_text(encoding="utf-8", errors="ignore")[:12000]
    except Exception:
        log.exception("Attachment text extraction failed")
    return ""


def create_request(message, data, details):
    uid, chat_id = message.from_user.id, message.chat.id
    service = get_service(data["service_key"])
    if not service:
        set_state(uid)
        bot.send_message(chat_id, "Услуга не найдена. Вернись в меню и начни заново.")
        return
    pvz_name = data.get("answers", {}).get("pvz", "")
    files = data.get("files", [])
    attachment_text_parts = []
    for item in files:
        extracted = extract_attachment_text(item.get("path", ""), item.get("mime", ""))
        if extracted:
            attachment_text_parts.append(f"Файл {item.get('name', '')}:\n{extracted}")
    draft = ai_request_draft(
        uid, service["title"], details, "\n\n".join(attachment_text_parts), attachments=files
    )
    with DB_LOCK, db() as con:
        cur = con.execute(
            """INSERT INTO requests(user_id,service_key,service_title,price_rub,price_stars,
               pvz_name,details,ai_draft,status,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (uid, service["service_key"], service["title"], service["price_rub"],
             service["price_stars"], pvz_name, details, draft,
             "Ожидает настройки оплаты" if service["price_stars"] <= 0 else "Ожидает оплаты",
             now(), now())
        )
        request_id = cur.lastrowid
        for item in files:
            con.execute(
                """INSERT INTO attachments(request_id,user_id,file_id,file_path,file_name,mime_type,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (request_id, uid, item.get("file_id", ""), item.get("path", ""),
                 item.get("name", "file"), item.get("mime", ""), now())
            )
    set_state(uid)
    if service["price_stars"] <= 0:
        bot.send_message(
            chat_id,
            f"✅ Данные собраны. Заявка <b>#{request_id}</b> сохранена.\n"
            "ИИ подготовил предварительный черновик, но оплата этой услуги пока не настроена.\n"
            "Администратор должен установить цену в Telegram Stars. До этого платная работа не начинается.",
            reply_markup=main_keyboard(uid)
        )
        notify_admins_request(request_id)
        return
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(types.InlineKeyboardButton("✅ Принимаю условия и перейти к оплате", callback_data=f"terms:accept:{request_id}"))
    kb.add(types.InlineKeyboardButton("❌ Не принимаю", callback_data=f"terms:decline:{request_id}"))
    bot.send_message(
        chat_id,
        f"Перед оплатой ознакомься с условиями: /terms\n\n"
        f"Услуга: <b>{esc(service['title'])}</b>\nЦена: {service['price_rub']} ₽ (оплата в Stars: {service['price_stars']} ⭐).\n"
        "Оплачивается подготовка анализа/материала, а не гарантированное решение Wildberries.",
        reply_markup=kb
    )
    notify_admins_request(request_id)


def create_invoice(chat_id, uid, request_id, service):
    payload = "wbse:" + uuid.uuid4().hex
    stars = int(service["price_stars"])
    with DB_LOCK, db() as con:
        con.execute(
            """INSERT INTO payments(payload,request_id,user_id,amount_stars,status,created_at)
               VALUES(?,?,?,?,?,?)""",
            (payload, request_id, uid, stars, "pending", now())
        )
    try:
        bot.send_invoice(
            chat_id=chat_id,
            title=str(service["title"])[:32],
            description=f"Услуга WB Support Expert. Цена-ориентир {service['price_rub']} RUB."[:255],
            invoice_payload=payload,
            provider_token="",
            currency="XTR",
            prices=[types.LabeledPrice(label=str(service["title"])[:32], amount=stars)]
        )
        bot.send_message(
            chat_id,
            f"Заявка <b>#{request_id}</b> создана. После подтверждения платежа она попадёт в очередь проверки.\n"
            "Итоговый материал будет отправлен только после одобрения владельцем сервиса."
        )
    except Exception:
        log.exception("Invoice creation failed")
        with db() as con:
            con.execute("UPDATE payments SET status='invoice_error' WHERE payload=?", (payload,))
        bot.send_message(chat_id, "Не удалось создать счёт Stars. Заявка сохранена, обратись в поддержку.")


# ---------------- ATTACHMENTS ----------------

def safe_filename(name):
    name = Path(name or "file").name
    return re.sub(r"[^A-Za-zА-Яа-яЁё0-9._-]+", "_", name)[:100] or "file"


def save_attachment(message):
    uid, chat_id = message.from_user.id, message.chat.id
    state = get_state(uid)
    if not state:
        bot.send_message(chat_id, "Чтобы прикрепить документ, сначала открой ИИ-чат или начни оформление заявки.")
        return
    file_id, file_name, mime = None, None, ""
    if message.content_type == "photo":
        photo = message.photo[-1]
        file_id, file_name, mime = photo.file_id, f"photo_{photo.file_unique_id}.jpg", "image/jpeg"
    elif message.content_type == "document":
        doc = message.document
        file_id, file_name, mime = doc.file_id, safe_filename(doc.file_name), doc.mime_type or ""
    else:
        bot.send_message(chat_id, "Поддерживаются фотографии и документы.")
        return
    try:
        file_info = bot.get_file(file_id)
        if file_info.file_size and file_info.file_size > MAX_FILE_MB * 1024 * 1024:
            bot.send_message(chat_id, f"Файл слишком большой. Лимит: {MAX_FILE_MB} МБ.")
            return
        downloaded = bot.download_file(file_info.file_path)
        unique_name = f"{uid}_{uuid.uuid4().hex}_{file_name}"
        path = FILES_DIR / unique_name
        path.write_bytes(downloaded)

        if state["state"] == "ai_chat":
            bot.send_chat_action(chat_id, "typing")
            if mime.startswith("image/"):
                answer = ai_reply(uid, "Проанализируй прикреплённое изображение. Опиши, что на нём видно, и ответь на вопрос пользователя, если он задан.", image_path=str(path))
            else:
                extracted = extract_attachment_text(path, mime)
                if extracted:
                    answer = ai_reply(uid, f"Проанализируй текст документа и объясни его простыми словами. Не делай окончательных юридических выводов.\n\n{extracted}")
                else:
                    answer = "Файл получил, но не смог извлечь из него текст. Попробуй отправить PDF с текстовым слоем или фотографию документа."
            bot.send_message(chat_id, esc(answer), reply_markup=back_keyboard())
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
            return

        if state["state"] != "intake":
            bot.send_message(chat_id, "Сейчас нет активного сценария для вложения. Выбери услугу или открой ИИ-чат.")
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
            return

        data = state["data"]
        data.setdefault("files", []).append({
            "file_id": file_id, "path": str(path), "name": file_name, "mime": mime
        })
        set_state(uid, "intake", data)
        bot.send_message(chat_id, f"📎 Файл «{esc(file_name)}» добавлен к заявке. Продолжай отвечать на вопросы агента.")
    except Exception:
        log.exception("Attachment download failed")
        bot.send_message(chat_id, "Не удалось сохранить файл. Попробуй отправить его ещё раз.")


# ---------------- ADMIN NOTIFICATIONS / REVIEW ----------------

def notify_admins_request(request_id):
    with db() as con:
        r = con.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        u = con.execute("SELECT username,full_name FROM users WHERE user_id=?", (r["user_id"],)).fetchone()
        files = con.execute("SELECT * FROM attachments WHERE request_id=?", (request_id,)).fetchall()
    if not r:
        return
    user_name = (u["full_name"] if u else "") or "Клиент"
    username = u["username"] if u else ""
    msg = (
        f"📩 <b>Заявка #{r['id']}</b>\nУслуга: {esc(r['service_title'])}\n"
        f"Клиент: {esc(user_name)} @{esc(username)}\nTelegram ID: <code>{r['user_id']}</code>\n"
        f"Цена: {r['price_rub']} ₽ / {r['price_stars']} ⭐\nСтатус: {esc(r['status'])}\n\n"
        f"<b>Данные:</b>\n{esc(r['details'][:3500])}\n\n"
        f"<b>ИИ-черновик:</b>\n{esc(r['ai_draft'][:3500])}"
    )
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(types.InlineKeyboardButton("📄 Открыть полную заявку", callback_data=f"adm:view:{request_id}"))
    kb.add(types.InlineKeyboardButton("✍️ Подготовить итог клиенту", callback_data=f"adm:reply:{request_id}"))
    kb.add(types.InlineKeyboardButton("❓ Запросить данные", callback_data=f"adm:need:{request_id}"))
    for admin_id in ADMIN_IDS:
        try:
            bot.send_message(admin_id, msg, reply_markup=kb)
            for f in files:
                if Path(f["file_path"]).exists():
                    with open(f["file_path"], "rb") as stream:
                        bot.send_document(admin_id, stream, caption=f"Файл к заявке #{request_id}: {esc(f['file_name'])}")
        except Exception:
            log.exception("Could not notify admin %s about request %s", admin_id, request_id)


def admin_request_view(chat_id, request_id):
    with db() as con:
        r = con.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        files = con.execute("SELECT * FROM attachments WHERE request_id=?", (request_id,)).fetchall()
    if not r:
        bot.send_message(chat_id, "Заявка не найдена.")
        return
    bot.send_message(
        chat_id,
        f"📄 <b>Заявка #{r['id']}</b>\nКлиент: <code>{r['user_id']}</code>\n"
        f"Услуга: {esc(r['service_title'])}\nСтатус: {esc(r['status'])}\n\n"
        f"<b>Данные клиента:</b>\n{esc(r['details'])}\n\n"
        f"<b>ИИ-черновик:</b>\n{esc(r['ai_draft'])}\n\n"
        f"<b>Текущий итог:</b>\n{esc(r['admin_result']) or 'Пока не подготовлен.'}"
    )
    for f in files:
        if Path(f["file_path"]).exists():
            try:
                with open(f["file_path"], "rb") as stream:
                    bot.send_document(chat_id, stream, caption=f"Вложение #{f['id']}: {esc(f['file_name'])}")
            except Exception:
                log.exception("Could not send attachment to admin")


def admin_set_status(request_id, status):
    with db() as con:
        con.execute("UPDATE requests SET status=?,updated_at=? WHERE id=?", (status, now(), request_id))


# ---------------- PAYMENTS ----------------

@bot.pre_checkout_query_handler(func=lambda q: True)
def pre_checkout(query):
    try:
        with db() as con:
            p = con.execute(
                "SELECT * FROM payments WHERE payload=? AND user_id=? AND status='pending'",
                (query.invoice_payload, query.from_user.id)
            ).fetchone()
        valid = bool(p and query.currency == "XTR" and query.total_amount == p["amount_stars"])
        bot.answer_pre_checkout_query(
            query.id, ok=valid,
            error_message=None if valid else "Счёт не найден, сумма не совпадает или он уже использован."
        )
    except Exception:
        log.exception("Pre-checkout error")
        bot.answer_pre_checkout_query(query.id, ok=False, error_message="Не удалось проверить платёж.")


@bot.message_handler(content_types=["successful_payment"])
def successful_payment(message):
    pay = message.successful_payment
    with DB_LOCK, db() as con:
        p = con.execute(
            "SELECT * FROM payments WHERE payload=? AND user_id=? AND status='pending'",
            (pay.invoice_payload, message.from_user.id)
        ).fetchone()
        if not p or pay.currency != "XTR" or pay.total_amount != p["amount_stars"]:
            bot.send_message(message.chat.id, "Платёж получен, но автоматическая сверка не прошла. Напиши в поддержку.")
            return
        cur = con.execute(
            """UPDATE payments SET status='paid',charge_id=?,paid_at=?
               WHERE payload=? AND status='pending'""",
            (pay.telegram_payment_charge_id, now(), pay.invoice_payload)
        )
        if cur.rowcount != 1:
            bot.send_message(message.chat.id, "Этот платёж уже обработан.")
            return
        con.execute(
            "UPDATE requests SET status='Оплачена — ожидает проверки',updated_at=? WHERE id=?",
            (now(), p["request_id"])
        )
    bot.send_message(
        message.chat.id,
        f"✅ Оплата получена. Заявка <b>#{p['request_id']}</b> передана на проверку.\n"
        "ИИ подготовит черновик, а итоговый ответ будет отправлен после одобрения владельцем сервиса.",
        reply_markup=main_keyboard(message.from_user.id)
    )
    notify_admins_request(p["request_id"])


# ---------------- COMMANDS ----------------

@bot.message_handler(commands=["start", "menu"])
def start(message):
    register(message.from_user)
    set_state(message.from_user.id)
    bot.send_message(
        message.chat.id,
        "Здравствуйте! Это <b>WB Support Expert</b> — независимый сервис экспертной помощи собственникам и менеджерам ПВЗ.\n\n"
        "ИИ отвечает на общие вопросы, помогает собрать факты и подготовить черновик обращения. "
        "Платные материалы проверяет и утверждает владелец сервиса.\n\n"
        "Мы не являемся официальной поддержкой Wildberries и не гарантируем отмену штрафов или возврат удержаний.",
        reply_markup=main_keyboard(message.from_user.id)
    )


@bot.message_handler(commands=["cancel"])
def cancel(message):
    set_state(message.from_user.id)
    main_menu(message.chat.id, message.from_user.id, "Действие отменено.")


@bot.message_handler(commands=["terms"])
def terms(message):
    text = (
        "<b>Условия WB Support Expert</b>\n"
        "Сервис независимый и не является подразделением Wildberries. Оплачивается подготовка анализа, "
        "рекомендаций и/или проекта обращения, а не гарантированный результат рассмотрения WB. "
        "Отмена штрафа или возврат денег не гарантируются. Не отправляйте пароли, одноразовые коды "
        "и данные доступа к кабинету. Платёж за цифровую услугу внутри Telegram проводится в Stars. "
        "По вопросам заказа и возврата используйте /paysupport."
    )
    if TERMS_URL:
        text += f"\n\nПолная версия: {esc(TERMS_URL)}"
    bot.send_message(message.chat.id, text)


@bot.message_handler(commands=["support", "paysupport"])
def support(message):
    extra = f"\nКонтакт: @{esc(SUPPORT_USERNAME)}" if SUPPORT_USERNAME else "\nНапиши свой вопрос следующим сообщением."
    bot.send_message(message.chat.id, "🆘 Поддержка по услугам и оплате." + extra)


# ---------------- UNIVERSAL CALLBACK ROUTER ----------------

@bot.callback_query_handler(func=lambda c: True)
def callback_router(call):
    uid = call.from_user.id
    chat_id = call.message.chat.id if call.message else uid
    data = call.data or ""
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass

    if data == "menu":
        set_state(uid)
        main_menu(chat_id, uid)
        return

    if data == "pvz:add":
        set_state(uid, "pvz_name", {})
        bot.send_message(chat_id, "Введи название ПВЗ:", reply_markup=back_keyboard())
        return

    if data.startswith("terms:"):
        parts = data.split(":")
        if len(parts) != 3:
            bot.send_message(chat_id, "Не удалось обработать согласие.")
            return
        action, rid = parts[1], int(parts[2])
        with db() as con:
            r = con.execute("SELECT * FROM requests WHERE id=? AND user_id=?", (rid, uid)).fetchone()
            service = con.execute("SELECT * FROM services WHERE service_key=?", (r["service_key"],)).fetchone() if r else None
        if not r or not service:
            bot.send_message(chat_id, "Заявка не найдена.")
            return
        if action == "decline":
            admin_set_status(rid, "Отказ от условий")
            bot.send_message(chat_id, "Условия не приняты. Оплата не выставлена.", reply_markup=main_keyboard(uid))
            return
        if action == "accept":
            with db() as con:
                con.execute("UPDATE requests SET terms_accepted_at=?,updated_at=? WHERE id=?",
                            (now(), now(), rid))
            create_invoice(chat_id, uid, rid, service)
            return
        bot.send_message(chat_id, "Неизвестное действие.")
        return

    if data.startswith("service:"):
        key = data.split(":", 1)[1]
        if key not in SERVICE_KEYS:
            bot.send_message(chat_id, "Неизвестная услуга.")
            return
        begin_intake(chat_id, uid, key)
        return

    if data == "adm:home":
        if not is_admin(uid):
            return
        bot.send_message(chat_id, "🔐 <b>Админ-панель</b>", reply_markup=admin_keyboard())    if data.startswith("sup:"):
        if not is_admin(uid):
            bot.send_message(chat_id, "Доступ запрещён.")
            return

        parts = data.split(":")
        action = parts[1]

        if action == "list":
            with db() as con:
                rows = con.execute("""
                    SELECT t.user_id,t.status,t.updated_at,
                    u.full_name,u.username
                    FROM support_threads t
                    LEFT JOIN users u ON u.user_id=t.user_id
                    ORDER BY t.updated_at DESC LIMIT 25
                """).fetchall()

            if not rows:
                bot.send_message(chat_id, "Обращений пока нет.")
                return

            for r in rows:
                kb = types.InlineKeyboardMarkup()
                kb.add(types.InlineKeyboardButton(
                    "✍️ Ответить",
                    callback_data=f"sup:reply:{r['user_id']}"
                ))
                kb.add(types.InlineKeyboardButton(
                    "✅ Закрыть",
                    callback_data=f"sup:close:{r['user_id']}"
                ))

                bot.send_message(
                    chat_id,
                    f"🆘 Обращение\n"
                    f"Клиент: {esc(r['full_name'])}\n"
                    f"ID: <code>{r['user_id']}</code>\n"
                    f"Статус: {esc(r['status'])}",
                    reply_markup=kb
                )
            return

        if len(parts) == 3 and action == "reply":
            target = int(parts[2])
            set_state(uid, "support_reply", {"user_id": target})
            bot.send_message(
                chat_id,
                f"Напиши ответ пользователю {target}:",
                reply_markup=back_keyboard()
            )
            return

        if len(parts) == 3 and action == "close":
            target = int(parts[2])
            with db() as con:
                con.execute(
                    "UPDATE support_threads SET status='Закрыто', updated_at=? WHERE user_id=?",
                    (now(), target)
                )
            bot.send_message(chat_id, "Обращение закрыто.")
            try:
                bot.send_message(
                    target,
                    "✅ Твоё обращение закрыто. Если появится новый вопрос, снова нажми «🆘 Поддержка»."
                )
            except Exception:
                log.exception("Support close notification failed")
            return
        return

    if data.startswith("adm:"):
        if not is_admin(uid):
            bot.send_message(chat_id, "Доступ запрещён.")
            return
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        if action == "requests":
            with db() as con:
                rows = con.execute(
                    "SELECT id,service_title,status,user_id,created_at FROM requests ORDER BY id DESC LIMIT 30"
                ).fetchall()
            if not rows:
                bot.send_message(chat_id, "Заявок пока нет.")
                return
            for r in rows:
                kb = types.InlineKeyboardMarkup()
                kb.add(types.InlineKeyboardButton("Открыть", callback_data=f"adm:view:{r['id']}"))
                bot.send_message(
                    chat_id,
                    f"#{r['id']} · {esc(r['service_title'])}\nКлиент: <code>{r['user_id']}</code>\n"
                    f"Статус: {esc(r['status'])}\n{esc(r['created_at'])}",
                    reply_markup=kb
                )
            return
        if action == "view" and len(parts) == 3:
            admin_request_view(chat_id, int(parts[2]))
            return
        if action == "reply" and len(parts) == 3:
            rid = int(parts[2])
            set_state(uid, "admin_result", {"request_id": rid})
            bot.send_message(chat_id, f"Отправь текст итогового ответа для заявки #{rid}. Он сохранится как черновик и не уйдёт клиенту автоматически.", reply_markup=back_keyboard())
            return
        if action == "need" and len(parts) == 3:
            rid = int(parts[2])
            set_state(uid, "admin_need", {"request_id": rid})
            bot.send_message(chat_id, f"Напиши, какие дополнительные сведения запросить у клиента по заявке #{rid}.")
            return
        if action == "send" and len(parts) == 3:
            rid = int(parts[2])
            with db() as con:
                r = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
                paid = con.execute(
                    "SELECT COUNT(*) n FROM payments WHERE request_id=? AND status='paid'", (rid,)
                ).fetchone()["n"]
            if not r or not r["admin_result"].strip():
                bot.send_message(chat_id, "Сначала подготовь итоговый текст.")
                return
            if not paid:
                bot.send_message(chat_id, "Заявка ещё не оплачена. Отправка платного результата заблокирована.")
                return
            try:
                bot.send_message(r["user_id"], f"✅ <b>Проверенный ответ по заявке #{rid}</b>\n\n{esc(r['admin_result'])}")
                admin_set_status(rid, "Результат отправлен клиенту")
                bot.send_message(chat_id, "Ответ отправлен клиенту.")
            except Exception:
                log.exception("Could not send result to customer")
                bot.send_message(chat_id, "Не удалось отправить ответ клиенту.")
            return
        if action == "tariffs":
            with db() as con:
                rows = con.execute("SELECT * FROM services ORDER BY rowid").fetchall()
            for s in rows:
                kb = types.InlineKeyboardMarkup()
                kb.add(types.InlineKeyboardButton(
                    f"Изменить Stars для {s['service_key']}", callback_data=f"adm:editstars:{s['service_key']}"
                ))
                bot.send_message(
                    chat_id,
                    f"{esc(s['title'])}\nЦена для клиента: {s['price_rub']} ₽\n"
                    f"Оплата Telegram: {s['price_stars']} ⭐\nСтатус: {'активна' if s['active'] else 'выключена'}",
                    reply_markup=kb
                )
            return
        if action == "editstars" and len(parts) == 3:
            key = parts[2]
            if key not in SERVICE_KEYS:
                bot.send_message(chat_id, "Неизвестная услуга.")
                return
            set_state(uid, "admin_stars", {"service_key": key})
            bot.send_message(chat_id, f"Введи целое число Stars для услуги {key}. 0 отключит выставление счёта. Выбирай цену самостоятельно, после проверки.", reply_markup=back_keyboard())
            return
        if action == "stats":
            with db() as con:
                users = con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
                requests = con.execute("SELECT COUNT(*) n FROM requests").fetchone()["n"]
                paid = con.execute("SELECT COUNT(*) n FROM payments WHERE status='paid'").fetchone()["n"]
                stars = con.execute("SELECT COALESCE(SUM(amount_stars),0) n FROM payments WHERE status='paid'").fetchone()["n"]
            bot.send_message(chat_id, f"📊 Пользователей: {users}\nЗаявок: {requests}\nОплачено: {paid}\nПолучено: {stars} ⭐")
            return
        if action == "users":
            with db() as con:
                count = con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
                recent = con.execute("SELECT user_id,full_name,username,last_seen FROM users ORDER BY last_seen DESC LIMIT 15").fetchall()
            bot.send_message(chat_id, f"👥 Всего пользователей: {count}")
            for u in recent:
                bot.send_message(chat_id, f"{esc(u['full_name'])} @{esc(u['username'])}\nID: <code>{u['user_id']}</code>\nБыл: {esc(u['last_seen'])}")
            return

    bot.send_message(chat_id, "Кнопка не распознана. Нажми /start и выбери действие.")


# ---------------- TEXT / MEDIA ROUTERS ----------------

@bot.message_handler(content_types=["photo", "document"])
def media_router(message):
    register(message.from_user)
    save_attachment(message)


@bot.message_handler(content_types=["text"], func=lambda m: True)
def text_router(message):
    uid, chat_id = message.from_user.id, message.chat.id
    text = (message.text or "").strip()
    if text.startswith("/"):
        return
    register(message.from_user)

    if text in ("⬅️ Главное меню", "❌ Отмена"):
        set_state(uid)
        main_menu(chat_id, uid)
        return
    if text == "🧠 Задать вопрос ИИ":
        set_state(uid, "ai_chat", {})
        bot.send_message(
            chat_id,
            "Задай вопрос о работе ПВЗ, штрафах, удержаниях, сотрудниках или спорной ситуации. "
            "Я отвечу автоматически. Если потребуется разбор документов или итоговое решение, предложу оформить заявку.",
            reply_markup=back_keyboard()
        )
        return
    if text == "🧾 Заказать помощь":
        set_state(uid)
        bot.send_message(chat_id, "Выбери услугу:", reply_markup=inline_service_keyboard())
        return
    if text == "📂 Мои заявки":
        set_state(uid)
        with db() as con:
            rows = con.execute(
                "SELECT id,service_title,status,created_at FROM requests WHERE user_id=? ORDER BY id DESC LIMIT 15",
                (uid,)
            ).fetchall()
        if not rows:
            bot.send_message(chat_id, "У тебя пока нет заявок.", reply_markup=main_keyboard(uid))
        else:
            for r in rows:
                bot.send_message(chat_id, f"Заявка <b>#{r['id']}</b>\n{esc(r['service_title'])}\nСтатус: <b>{esc(r['status'])}</b>\n{esc(r['created_at'])}")
        return
    if text == "🏢 Мои ПВЗ":
        set_state(uid)
        with db() as con:
            rows = con.execute("SELECT * FROM pvz WHERE user_id=? ORDER BY id DESC", (uid,)).fetchall()
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("➕ Добавить ПВЗ", callback_data="pvz:add"))
        bot.send_message(chat_id, "🏢 <b>Мои ПВЗ</b>", reply_markup=kb)
        if rows:
            for p in rows:
                bot.send_message(chat_id, f"<b>{esc(p['name'])}</b>\n{esc(p['address'])}")
        else:
            bot.send_message(chat_id, "Пока нет сохранённых ПВЗ.")
        return
    if text == "👤 Мой профиль":
        set_state(uid)
        with db() as con:
            u = con.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
            n = con.execute("SELECT COUNT(*) n FROM requests WHERE user_id=?", (uid,)).fetchone()["n"]
        bot.send_message(chat_id, f"👤 <b>Профиль</b>\nИмя: {esc(u['full_name'])}\nTelegram ID: <code>{uid}</code>\nЗаявок: {n}")
        return
    if text == "🆘 Поддержка":
        set_state(uid, "support_message", {})
        bot.send_message(chat_id, "Напиши сообщение для поддержки. Оно будет передано администратору.", reply_markup=back_keyboard())
        return
    if text == "🔐 Админ-панель":
        if is_admin(uid):
            set_state(uid)
            bot.send_message(chat_id, "🔐 <b>Админ-панель</b>", reply_markup=admin_keyboard())
        else:
            bot.send_message(chat_id, "Доступ запрещён.")
        return

    state = get_state(uid)
    if not state:
        bot.send_message(chat_id, "Не понял сообщение. Выбери раздел или отправь /start.", reply_markup=main_keyboard(uid))
        return

    current, data = state["state"], state["data"]
    if current == "pvz_name":
        if not text or len(text) > 100:
            bot.send_message(chat_id, "Название должно быть от 1 до 100 символов.")
            return
        data["name"] = text
        set_state(uid, "pvz_address", data)
        bot.send_message(chat_id, "Введи адрес или город ПВЗ. Можно отправить «-», если не хочешь указывать адрес.")
        return
    if current == "pvz_address":
        address = "" if text == "-" else text[:250]
        with db() as con:
            con.execute("INSERT INTO pvz(user_id,name,address,created_at) VALUES(?,?,?,?)",
                        (uid, data["name"], address, now()))
        set_state(uid)
        bot.send_message(chat_id, f"✅ ПВЗ «{esc(data['name'])}» сохранён.", reply_markup=main_keyboard(uid))
        return
    if current == "intake":
        intake_next(message, state)
        return
    if current == "ai_chat":
        bot.send_chat_action(chat_id, "typing")
        answer = ai_reply(uid, text)
        bot.send_message(chat_id, esc(answer), reply_markup=back_keyboard())
        return
    if current == "admin_stars" and is_admin(uid):
        try:
            stars = int(text)
            if stars < 0 or stars > 100000:
                raise ValueError
        except ValueError:
            bot.send_message(chat_id, "Введи целое число от 0 до 100000.")
            return
        with db() as con:
            con.execute("UPDATE services SET price_stars=? WHERE service_key=?", (stars, data["service_key"]))
        set_state(uid)
        bot.send_message(chat_id, f"Сохранено: {data['service_key']} = {stars} ⭐", reply_markup=admin_keyboard())
        return
    if current == "admin_result" and is_admin(uid):
        rid = int(data["request_id"])
        with db() as con:
            con.execute("UPDATE requests SET admin_result=?,status='Ожидает одобрения владельца',updated_at=? WHERE id=?", (text[:8000], now(), rid))
        set_state(uid)
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("✅ Одобрить и отправить клиенту", callback_data=f"adm:send:{rid}"))
        kb.add(types.InlineKeyboardButton("📄 Посмотреть заявку", callback_data=f"adm:view:{rid}"))
        bot.send_message(chat_id, f"Черновик для заявки #{rid} сохранён. Клиент его ещё не получил.", reply_markup=kb)
        return
    if current == "admin_need" and is_admin(uid):
        rid = int(data["request_id"])
        with db() as con:
            r = con.execute("SELECT user_id FROM requests WHERE id=?", (rid,)).fetchone()
        if r:
            bot.send_message(r["user_id"], f"По заявке #{rid} нужны дополнительные сведения:\n\n{esc(text)}")
            admin_set_status(rid, "Ожидает дополнительные данные")
        set_state(uid)
        bot.send_message(chat_id, "Запрос отправлен клиенту.", reply_markup=admin_keyboard())
        return
    if current == "support_message":
         if current == "support_message":
        with DB_LOCK, db() as con:
            con.execute("""
                INSERT INTO support_threads
                (user_id,status,created_at,updated_at)
                VALUES(?,?,?,?)
                ON CONFLICT(user_id)
                DO UPDATE SET status='Открыто',
                updated_at=excluded.updated_at
            """, (uid, "Открыто", now(), now()))

            con.execute("""
                INSERT INTO support_messages
                (user_id,sender_id,sender_role,content,created_at)
                VALUES(?,?,?,?,?)
            """, (uid, uid, "user", text, now()))

        delivered = 0

        for aid in ADMIN_IDS:
            try:
                kb = types.InlineKeyboardMarkup()
                kb.add(types.InlineKeyboardButton(
                    "✍️ Ответить клиенту",
                    callback_data=f"sup:reply:{uid}"
                ))

                bot.send_message(
                    aid,
                    f"🆘 НОВОЕ ОБРАЩЕНИЕ\n\n"
                    f"Клиент: {esc(message.from_user.first_name)}\n"
                    f"ID: <code>{uid}</code>\n\n"
                    f"{esc(text)}",
                    reply_markup=kb
                )
                delivered += 1
            except Exception:
                log.exception("Support notification failed")

        set_state(uid)

        if delivered:
            bot.send_message(
                chat_id,
                "✅ Сообщение передано администратору. Ответ придёт сюда.",
                reply_markup=main_keyboard(uid)
            )
        else:
            bot.send_message(
                chat_id,
                "Не удалось уведомить администратора. Попробуй позже.",
                reply_markup=main_keyboard(uid)
            )
        return

    if current == "support_reply" and is_admin(uid):
        target = int(data["user_id"])

        try:
            bot.send_message(
                target,
                f"💬 <b>Ответ поддержки</b>\n\n{esc(text)}"
            )

            with DB_LOCK, db() as con:
                con.execute("""
                    INSERT INTO support_messages
                    (user_id,sender_id,sender_role,content,created_at)
                    VALUES(?,?,?,?,?)
                """, (target, uid, "admin", text, now()))

                con.execute("""
                    UPDATE support_threads
                    SET status='В работе',updated_at=?
                    WHERE user_id=?
                """, (now(), target))

            set_state(uid)

            bot.send_message(
                chat_id,
                "✅ Ответ доставлен клиенту.",
                reply_markup=admin_keyboard()
            )

        except Exception:
            log.exception("Support reply failed")
            bot.send_message(chat_id, "Не удалось отправить ответ.")

        return


# ---------------- RUN ----------------

def run():
    init_db()
    log.info("WB Support Expert started. DB=%s, admins=%s, AI=%s",
             DB_NAME, sorted(ADMIN_IDS), bool(ai_client))
    bot.remove_webhook()
    bot.infinity_polling(
        timeout=30,
        long_polling_timeout=25,
        skip_pending=True,
        allowed_updates=["message", "callback_query", "pre_checkout_query"]
    )


if __name__ == "__main__":
    run()
