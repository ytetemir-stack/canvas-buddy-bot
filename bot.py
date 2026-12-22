"""Canvas Buddy — учебный Telegram-бот для студентов: Canvas (дедлайны, оценки, GPA, посещаемость)
+ репетитор на Claude. Каждый студент подключает свой токен Canvas (/connect), токены хранятся зашифрованными.

Настройки в .env (см. .env.example).
"""

import asyncio
import base64
import html
import logging
import math
import os
import re
import time
from datetime import UTC, datetime, timedelta, timezone

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, Forbidden
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import academic
import backup
import canvas
import db
import exams
import teachers
import tghtml
import tutor
from gpa import (
    PASS_PCT,
    SCALE,
    course_key,
    enrollment,
    gpa_rows,
    gpa_thresholds,
    plan_credits,
    to_letter,
)

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
# Админы: без лимита на ИИ, видят /stats, могут /block. Остальные студенты пользуются с дневным лимитом.
ADMINS = {int(x) for x in re.findall(r"\d+", os.environ.get("ADMIN_IDS", "") or os.environ.get("ALLOWED_USERS", ""))}
# Если задан — только эти Telegram ID могут пользоваться ботом (закрытый режим). Пусто — открыт всем.
WHITELIST = {int(x) for x in re.findall(r"\d+", os.environ.get("ONLY_USERS", ""))}
# ---- защита от злоупотреблений
RATE_PER_MIN = int(os.environ.get("RATE_PER_MIN", "20"))        # сообщений/нажатий в минуту от одного человека
AUTOBLOCK_MIN = int(os.environ.get("AUTOBLOCK_MINUTES", "60"))  # на сколько отключать флудера
MAX_USERS = int(os.environ.get("MAX_USERS", "500"))             # максимум зарегистрированных пользователей
CONNECT_TRIES_PER_HOUR = 5
AI_PARALLEL = int(os.environ.get("AI_PARALLEL", "5"))           # одновременных запросов к Claude на весь бот
MAX_TEXT_FOR_AI = 6000                                          # символов в одном сообщении к ИИ
AI_IMAGES = {"image/jpeg", "image/png", "image/gif", "image/webp"}  # что понимает Claude (HEIC с айфона — нет)
MAX_FILE_FOR_AI = 10 * 1024 * 1024                              # файл к ИИ до 10 МБ
DAILY_AI_LIMIT = int(os.environ.get("DAILY_AI_LIMIT", "20") or 0)
TZ = timezone(timedelta(hours=float(os.environ.get("TZ_OFFSET", "5"))))
GRADES_EVERY = max(10, int(os.environ.get("GRADES_CHECK_MINUTES", "30") or 30))
CANVAS_PROFILE_URL = canvas.CANVAS_URL + "/profile/settings"
AI_MODE_HOURS = float(os.environ.get("AI_MODE_HOURS", "2") or 2)  # на сколько включается режим «ИИ разрешён»
OVERDUE_DAYS = int(os.environ.get("OVERDUE_DAYS", "7") or 7)  # просроченное больше чем на столько дней — не показываем
MAX_ALBUM_FOR_AI = 20 * 1024 * 1024  # все файлы альбома вместе: запрос к Claude ограничен 32 МБ, base64 добавляет треть
ALBUM_WAIT = 1.0  # секунд тишины, после которых альбом считаем полученным целиком
MAX_HISTORY = 24  # сообщений диалога с репетитором в памяти

BTN_TODAY, BTN_DL, BTN_GRADES, BTN_HW, BTN_AN = "📅 Сегодня", "⏰ Дедлайны", "📊 Оценки", "📚 Домашка", "🧠 Анализ учёбы"
BTN_GPA, BTN_ATT, BTN_SET, BTN_EX = "🎓 GPA", "🙋 Посещаемость", "⚙️ Настройки", "📝 Экзамены"
BTN_CAL = "🗓 Календарь"
BTN_IDEA = "💡 Предложить идею"
BTN_TEACH = "👩‍🏫 Преподаватели"
BTN_FILES = "📁 Материалы"
IDEAS_PER_DAY = 5
MENU = ReplyKeyboardMarkup(
    [[KeyboardButton(BTN_TODAY), KeyboardButton(BTN_DL)],
     [KeyboardButton(BTN_GRADES), KeyboardButton(BTN_HW)],
     [KeyboardButton(BTN_GPA), KeyboardButton(BTN_ATT)],
     [KeyboardButton(BTN_EX), KeyboardButton(BTN_AN)],
     [KeyboardButton(BTN_CAL), KeyboardButton(BTN_FILES)],
     [KeyboardButton(BTN_SET)],
     [KeyboardButton(BTN_TEACH), KeyboardButton(BTN_IDEA)]],
    resize_keyboard=True,
    input_field_placeholder="💬 Напишите вопрос по учёбе — я отвечу",
)
MENU_BUTTONS = {b.text for row in MENU.keyboard for b in row}

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
TYPE_ICON = {"assignment": "📝", "quiz": "❓", "discussion_topic": "💬", "calendar_event": "📌",
             "wiki_page": "📄", "planner_note": "🗒"}

# ================================================================ утилиты

def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def local(dt: datetime | None) -> datetime | None:
    return dt.astimezone(TZ) if dt else None


def fmt_when(dt: datetime | None, with_day: bool = True) -> str:
    if not dt:
        return "без срока"
    dt = local(dt)
    today = datetime.now(TZ).date()
    d = dt.date()
    if d == today:
        day = "сегодня"
    elif d == today + timedelta(days=1):
        day = "завтра"
    else:
        day = f"{WEEKDAYS[dt.weekday()]} {dt:%d.%m}"
    return f"{day} {dt:%H:%M}" if with_day else f"{dt:%H:%M}"


def fmt_score(score, possible) -> str:
    if score is None:
        return "—"
    s = f"{score:g}" if isinstance(score, (int, float)) else str(score)
    if possible:
        pct = (score / possible * 100) if isinstance(score, (int, float)) and possible else None
        s += f"/{possible:g}" + (f" ({pct:.0f}%)" if pct is not None else "")
    return s


async def send(bot, chat_id: int, text: str, **kw) -> None:
    """HTML-сообщение, длинное — по частям; если Telegram не разобрал разметку — тем же текстом без тегов."""
    parts = tghtml.split(text)
    markup = kw.pop("reply_markup", None)
    for i, part in enumerate(parts):
        if i == len(parts) - 1 and markup is not None:
            kw["reply_markup"] = markup
        try:
            await bot.send_message(chat_id, part, parse_mode=ParseMode.HTML,
                                   disable_web_page_preview=True, **kw)
        except BadRequest as e:
            if "parse" not in str(e).lower() and "tag" not in str(e).lower():
                raise
            await bot.send_message(chat_id, tghtml.plain(part), disable_web_page_preview=True, **kw)


async def ack(q, text: str | None = None) -> None:
    """Ответ на нажатие кнопки. Если Telegram его уже не ждёт (бот перезапускался), само действие всё равно выполняем."""
    try:
        await q.answer(text)
    except BadRequest as e:
        log.info("Ответ на кнопку не принят: %s", e)


CONNECT_HELP = f"""<b>Как подключить Canvas</b> (1 минута)

1. Откройте Canvas → <a href="{CANVAS_PROFILE_URL}">Аккаунт → Настройки</a>.
2. Внизу раздела «Утверждённые интеграции» нажмите <b>«+ Новый маркер доступа»</b>.
3. Назначение: <code>Canvas Buddy</code>. Срок действия лучше поставить до конца семестра (так безопаснее). Нажмите «Создать маркер».
4. Скопируйте маркер (длинная строка вида <code>12345~AbCd…</code>) и пришлите его сюда одним сообщением.

🔐 Токен хранится на сервере в зашифрованном виде и нужен только чтобы читать ваши курсы, задания и оценки. Сообщение с токеном бот сразу удалит из чата. Отключиться в любой момент: /disconnect, а сам токен можно удалить в тех же настройках Canvas. Подробнее: /privacy"""


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id in ADMINS)


_hits: dict[int, list[float]] = {}
_strikes: dict[int, list[float]] = {}
_muted: dict[int, float] = {}
_ai_busy: set[int] = set()
_ai_sem: asyncio.Semaphore | None = None


def ai_sem() -> asyncio.Semaphore:
    global _ai_sem
    if _ai_sem is None:
        _ai_sem = asyncio.Semaphore(AI_PARALLEL)
    return _ai_sem


def rate_check(uid: int) -> str:
    """'ok' | 'slow' (предупредить) | 'drop' (молча игнорировать) | 'block' (только что отключён)."""
    if uid in ADMINS:
        return "ok"
    now = time.monotonic()
    if _muted.get(uid, 0) > now:
        return "drop"
    hits = [t for t in _hits.get(uid, []) if t > now - 60]
    hits.append(now)
    _hits[uid] = hits
    if len(hits) <= RATE_PER_MIN:
        return "ok"
    if len(hits) == RATE_PER_MIN + 1:
        strikes = [t for t in _strikes.get(uid, []) if t > now - 3600] + [now]
        _strikes[uid] = strikes
        if len(strikes) >= 3:
            _muted[uid] = now + AUTOBLOCK_MIN * 60
            return "block"
        return "slow"
    return "drop"


async def notify_admins(bot, text: str) -> None:
    for a in ADMINS:
        try:
            await send(bot, a, text)
        except Exception:
            pass


def guard(fn=None, *, need_canvas: bool = True):
    """Регистрирует пользователя, проверяет блокировку и подключение Canvas.
    Токен текущего пользователя кладёт в ctx.user_data["_tok"].
    nested=True — вызов из другого обработчика: это то же сообщение, второй раз в лимит частоты его не считаем."""
    if fn is None:
        return lambda f: guard(f, need_canvas=need_canvas)

    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE, *, nested: bool = False):
        u = update.effective_user
        msg = update.effective_message
        if not u or not update.effective_chat or update.effective_chat.type != "private":
            return
        # остальные фото альбома, который уже собираем, — то же сообщение
        same_album = bool(msg and msg.media_group_id and msg.media_group_id in ctx.user_data.get("albums", {}))
        rc = "ok" if nested or same_album else rate_check(u.id)
        if rc != "ok":
            if update.callback_query:
                try:
                    await update.callback_query.answer("Слишком часто, подождите минуту")
                except Exception:
                    pass
            if rc == "slow" and msg:
                await msg.reply_text("⏳ Слишком много сообщений подряд. Подождите минуту, пожалуйста.")
            elif rc == "block":
                if msg:
                    await msg.reply_text(f"⛔ Бот временно не отвечает вам {AUTOBLOCK_MIN} мин из-за слишком частых сообщений.")
                await notify_admins(ctx.bot, f"⛔ Автоблок на {AUTOBLOCK_MIN} мин за флуд: <code>{u.id}</code> "
                                             f"@{esc(u.username or u.full_name or '')}. Навсегда: /block {u.id}")
                log.warning("Автоблок за флуд: %s", u.id)
            return
        if WHITELIST and u.id not in WHITELIST and u.id not in ADMINS:
            if msg:
                await msg.reply_text(f"Бот пока работает в закрытом режиме. Ваш Telegram ID: {u.id}")
            return
        if not db.get(u.id) and u.id not in ADMINS and db.count_users() >= MAX_USERS:
            if msg:
                await msg.reply_text("Сейчас бот принял максимум пользователей. Попробуйте позже.")
            if db.count_users() == MAX_USERS:
                log.warning("Достигнут MAX_USERS=%s", MAX_USERS)
            return
        user = db.ensure(u.id, u.username or u.full_name or "")
        if user.get("blocked"):
            return
        ctx.user_data["_user"] = user
        if msg and msg.text and msg.text.startswith("/") and fn.__name__ != "cmd_idea":
            ctx.user_data.pop("await_idea", None)  # другая команда отменяет ожидание идеи
            ctx.user_data.pop("await_files", None)
            ctx.user_data.pop("await_submit", None)
        ctx.user_data["_tok"] = db.token(user) if user.get("token_ok") else None
        if need_canvas and not ctx.user_data["_tok"]:
            if update.callback_query:
                await ack(update.callback_query)
            text = ("Canvas больше не принимает ваш токен — подключите заново.\n\n" if user.get("canvas_token") else "Сначала подключите свой Canvas.\n\n") + CONNECT_HELP
            ctx.user_data["await_token"] = True
            await send(ctx.bot, update.effective_chat.id, text)
            return
        try:
            await fn(update, ctx)
        except canvas.TokenInvalid as e:
            db.set_field(u.id, "token_ok", 0)
            await msg.reply_text(f"⚠️ {e}")
        except canvas.CanvasError as e:
            await msg.reply_text(f"⚠️ Canvas: {e}")
        except tutor.TutorError as e:
            await msg.reply_text(f"⚠️ {e}")
        except Exception as e:
            if isinstance(e, BadRequest) and "not modified" in str(e):
                return  # кнопку нажали дважды: всё уже показано
            log.exception("Ошибка в обработчике")
            await msg.reply_text("⚠️ Что-то пошло не так. Попробуйте ещё раз чуть позже.")
    return wrapper


def T(ctx) -> str:
    return ctx.user_data["_tok"]


async def typing(ctx, chat_id):
    try:
        await ctx.bot.send_chat_action(chat_id, ChatAction.TYPING)
    except Exception:
        pass


# ================================================================ Canvas → текст

def item_line(it: dict, show_day: bool = True) -> str:
    p = it.get("plannable") or {}
    kind = it.get("plannable_type", "")
    icon = TYPE_ICON.get(kind, "•")
    sub = it.get("submissions") or {}
    when = canvas.parse_dt(p.get("due_at") or p.get("todo_date") or it.get("plannable_date"))
    status = ""
    if isinstance(sub, dict):
        if sub.get("graded"):
            status = " ✅ оценено"
        elif sub.get("submitted"):
            status = " ✅ сдано"
        elif sub.get("missing"):
            status = " ❗ не сдано"
        elif sub.get("excused"):
            status = " (освобождён)"
    pts = f", {p['points_possible']:g} б." if p.get("points_possible") else ""
    course = it.get("context_name") or ""
    url = it.get("html_url") or ""
    if url.startswith("/"):
        url = canvas.CANVAS_URL + url
    title = esc(p.get("title") or p.get("name") or "без названия")
    if url:
        title = f'<a href="{esc(url)}">{title}</a>'
    return (f"{icon} <b>{esc(fmt_when(when, show_day))}</b> — {title}{status}\n"
            f"     <i>{esc(course)}{pts}</i>")


def is_done(it: dict) -> bool:
    sub = it.get("submissions")
    return isinstance(sub, dict) and bool(sub.get("submitted") or sub.get("graded") or sub.get("excused"))


def needs_work(it: dict) -> bool:
    return it.get("plannable_type") in ("assignment", "quiz", "discussion_topic") and not is_done(it)


async def today_text(tok: str) -> str:
    now = datetime.now(TZ)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    items = await canvas.planner(tok, start - timedelta(days=OVERDUE_DAYS), start + timedelta(days=4))
    def when(it):
        p = it.get("plannable") or {}
        return local(canvas.parse_dt(p.get("due_at") or p.get("todo_date") or it.get("plannable_date")))
    overdue = [i for i in items if when(i) and when(i) < now and needs_work(i)]
    today = [i for i in items if when(i) and when(i).date() == now.date()]
    soon = [i for i in items if when(i) and now.date() < when(i).date() <= (now + timedelta(days=3)).date() and not is_done(i)]

    lines = [f"<b>📅 {WEEKDAYS[now.weekday()].capitalize()}, {now:%d.%m}</b>"]
    if overdue:
        lines.append("\n<b>❗ Просрочено и не сдано</b>")
        lines += [item_line(i) for i in sorted(overdue, key=when)]
    lines.append("\n<b>Сегодня</b>")
    lines += [item_line(i, show_day=False) for i in sorted(today, key=when)] or ["Ничего не запланировано 🎉"]
    if soon:
        lines.append("\n<b>Ближайшие 3 дня</b>")
        lines += [item_line(i) for i in sorted(soon, key=when)]
    return "\n".join(lines)


async def deadlines_text(tok: str, days: int = 14) -> str:
    now = datetime.now(TZ)
    items = await canvas.planner(tok, now, now + timedelta(days=days))
    items = [i for i in items if i.get("plannable_type") != "planner_note"]
    if not items:
        return f"На ближайшие {days} дней дедлайнов нет 🎉"
    def when(it):
        p = it.get("plannable") or {}
        return canvas.parse_dt(p.get("due_at") or p.get("todo_date") or it.get("plannable_date"))
    items.sort(key=lambda i: when(i) or now)
    lines = [f"<b>⏰ Дедлайны на {days} дней</b>"]
    left = sum(1 for i in items if needs_work(i))
    lines.append(f"Осталось сделать: <b>{left}</b> из {len(items)}\n")
    lines += [item_line(i) for i in items]
    return "\n".join(lines)


def raise_if_down(results: list) -> None:
    """Если Canvas не ответил ни по одному курсу, говорим об этом, а не «оценок нет»."""
    if results and all(isinstance(r, canvas.CanvasUnavailable) for r in results):
        raise results[0]


async def all_graded(tok: str) -> tuple[list[dict], list[dict]]:
    """(курсы, все оценённые работы с полями course_name)."""
    cs = await canvas.courses(tok)
    results = await asyncio.gather(*(canvas.graded_submissions(tok, c["id"]) for c in cs), return_exceptions=True)
    subs = []
    for c, r in zip(cs, results):
        if isinstance(r, canvas.TokenInvalid):
            raise r
        if isinstance(r, Exception):
            log.warning("Оценки курса %s: %s", c.get("id"), r)
            continue
        for s in r:
            if s.get("score") is None and not s.get("grade"):
                continue
            s["course_name"] = c.get("course_code") or c.get("name")
            subs.append(s)
    raise_if_down(results)
    subs.sort(key=lambda s: s.get("graded_at") or "", reverse=True)
    return cs, subs


def course_score(c: dict) -> str:
    for e in c.get("enrollments") or []:
        if e.get("type") in ("student", "StudentEnrollment"):
            score = e.get("computed_current_score")
            grade = e.get("computed_current_grade")
            if score is None and not grade:
                return "—"
            return " ".join(x for x in [f"{score:g}%" if score is not None else "", grade or ""] if x)
    return "—"


def sub_line(s: dict) -> str:
    a = s.get("assignment") or {}
    when = local(canvas.parse_dt(s.get("graded_at")))
    score = fmt_score(s.get("score"), a.get("points_possible"))
    g = str(s.get("grade") or "")
    if g and g.rstrip("%") != f"{s.get('score'):g}".rstrip("%") if isinstance(s.get("score"), (int, float)) else g:
        score += f" [{esc(s['grade'])}]"
    flags = " ⏰ опоздание" if s.get("late") else ""
    return (f"• <b>{esc(score)}</b> — {esc(a.get('name', 'задание'))}{flags}\n"
            f"     <i>{esc(s.get('course_name'))}{', ' + when.strftime('%d.%m') if when else ''}</i>")


# ---------------------------------------------------------------- GPA
# Расчёт GPA вынесен в gpa.py (шкала, кредиты, gpa_rows).



async def gpa_text(tok: str, credits: dict) -> str:
    cs = await canvas.courses(tok)
    rows, gpa, has_credits = gpa_rows(cs, credits)
    lines = ["<b>🎓 GPA (по текущим оценкам Canvas)</b>"]
    for r in rows:
        cr = r["credits"]
        crs = (f", {cr:g} кр.{'?' if r.get('guessed') else ''}" if has_credits and cr
               else (", не учитывается" if has_credits and not cr else ""))
        if r["pct"] is None:
            lines.append(f"• {esc(r['name'])}: <i>оценок ещё нет</i>{esc(crs)}")
        else:
            lines.append(f"• {esc(r['name'])}: {r['pct']:g}% → <b>{r['letter']}</b> ({r['points']:.2f}){esc(crs)}")
    if gpa is None:
        lines.append("\nПосчитать GPA пока не из чего: ни по одному курсу нет оценок.")
    else:
        lines.append(f"\n<b>GPA: {gpa:.2f}</b> из 4.00")
        lines.append(gpa_thresholds(gpa))
    if any(r.get("guessed") for r in rows):
        lines.append("\n<i>кр.? — кредитов этого курса нет в учебном плане, считаю как у большинства курсов. "
                     "Поправить: /credits</i>")
    if not has_credits:
        lines.append("\n<i>Сейчас все курсы считаются с одинаковым весом. Чтобы считать по кредитам, задайте их, например:</i>\n"
                     "<code>/credits " + esc(rows[0]["key"] if rows else "MATH101") + " 5</code>\n"
                     "<i>(0 — не учитывать курс). Коды курсов покажет /credits.</i>")
    lines.append("\n<i>Как считается (шкала Innotech): A 95–100 = 4.0, A- 90–94 = 3.67, B+ 85–89 = 3.33, "
                 "B 80–84 = 3.0, B- 75–79 = 2.67, C+ 70–74 = 2.33, C 65–69 = 2.0, C- 60–64 = 1.67, "
                 "D+ 55–59 = 1.33, D- 50–54 = 1.0, FX 30–49 = 0.5, F 0–29 = 0. Балл каждого курса умножается "
                 "на его кредиты, всё складывается и делится на сумму кредитов.</i>")
    lines.append("<i>F ставят и при пропусках больше 30% (посещаемость ниже 70%).</i>")
    lines.append("<i>Это прогноз по текущим процентам в Canvas. Официальный GPA считает вуз по итоговым оценкам.</i>")
    return "\n".join(lines)


# ---------------------------------------------------------------- посещаемость
# В Canvas посещаемость видна, только если преподаватель ведёт её через Roll Call Attendance
# (или отдельным заданием «Посещаемость»): тогда это обычное оценённое задание с процентом.
ATT_MIN = float(os.environ.get("ATTENDANCE_MIN", "70"))  # минимум посещаемости, %
ATT_RE = re.compile(os.environ.get("ATTENDANCE_PATTERN", "").strip() or r"roll\s*call|attendance|посещ|қатысу|явк", re.I)


async def attendance_text(tok: str) -> str:
    cs = await canvas.courses(tok)
    results = await asyncio.gather(*(canvas.attendance_submissions(tok, c["id"], ATT_RE) for c in cs), return_exceptions=True)
    raise_if_down(results)
    lines = ["<b>🙋 Посещаемость по курсам</b>"]
    found = 0
    for c, r in zip(cs, results):
        if isinstance(r, Exception) or not r:
            continue
        for s in r:
            a = s.get("assignment") or {}
            score, possible = s.get("score"), a.get("points_possible")
            if score is None:
                val = "ещё не выставлена"
            elif possible:
                val = f"<b>{score / possible * 100:.0f}%</b>"
            else:
                val = f"<b>{esc(s.get('grade') or score)}</b>"
            pct = score / possible * 100 if score is not None and possible else None
            warn = " ⚠️" if pct is not None and pct < ATT_MIN else ""
            lines.append(f"• {esc(c.get('name'))}: {val}{warn}")
            found += 1
    missing = [c.get("name") for c, r in zip(cs, results) if not r or isinstance(r, Exception)]
    if not found:
        return ("<b>🙋 Посещаемость</b>\nВ Canvas нет данных о посещаемости ни по одному курсу. "
                "Она появляется только если преподаватель отмечает её через Roll Call Attendance "
                "(или ведёт заданием «Посещаемость»). Если вуз ведёт её в другой системе (Platonus, Univer и т.п.), бот её не видит.")
    if missing:
        lines.append("\n<i>Нет данных в Canvas: " + esc(", ".join(missing)) + "</i>")
    lines.append(f"<i>⚠️ — меньше {ATT_MIN:g}%: при посещаемости ниже {ATT_MIN:g}% могут не допустить к экзамену.</i>")
    return "\n".join(lines)


async def grades_text(tok: str, credits: dict) -> str:
    cs, subs = await all_graded(tok)
    lines = ["<b>📊 Текущие оценки по курсам</b>"]
    rows, gpa, _ = gpa_rows(cs, credits)
    for c, r in zip(cs, rows):
        letter = f" → {r['letter']}" if r.get("letter") and r["letter"] not in course_score(c).split() else ""
        lines.append(f"• {esc(c.get('name'))}: <b>{esc(course_score(c))}{letter}</b>")
    if gpa is not None:
        lines.append(f"Прогноз GPA: <b>{gpa:.2f}</b> (подробнее /gpa)")
    lines.append("\n<b>Последние оценённые работы</b>")
    lines += [sub_line(s) for s in subs[:12]] or ["Пока нет оценок."]
    return "\n".join(lines)


def sub_key(s: dict) -> str:
    return f"{s.get('score')}|{s.get('grade')}|{s.get('graded_at')}"


# ================================================================ фоновые задачи

async def check_grades(app: Application, user: dict) -> int:
    """Новые/изменённые оценки одного студента. Первый прогон молча запоминает уже выставленные."""
    tok = db.token(user)
    if not tok:
        return 0
    seen = db.get_json(user, "seen_grades")
    first_run = not user.get("grades_initialized")
    _, subs = await all_graded(tok)
    new = []
    for s in subs:
        k = str(s.get("id"))
        if seen.get(k) != sub_key(s):
            if k in seen or not first_run:
                new.append(s)
            seen[k] = sub_key(s)

    def remember() -> None:
        db.set_json(user["tg_id"], "seen_grades", seen)
        db.set_field(user["tg_id"], "grades_initialized", 1)

    if first_run or not new or not user.get("notify_grades"):
        remember()
        return 0
    text = "<b>🔔 Новые оценки</b>\n" + "\n".join(sub_line(s) for s in new[:15])
    for s in new[:15]:
        comments = [c.get("comment") for c in s.get("submission_comments") or [] if c.get("comment")]
        if comments:
            text += f"\n💬 <i>{esc((s.get('assignment') or {}).get('name'))}</i>: {esc(comments[-1][:500])}"
    await send(app.bot, user["tg_id"], text)
    remember()  # только после отправки: если Telegram не принял сообщение, пришлём в следующий раз
    return len(new)


async def _for_user(app: Application, user: dict, job) -> None:
    try:
        await job(app, user)
    except canvas.TokenInvalid:
        db.set_field(user["tg_id"], "token_ok", 0)
        try:
            await send(app.bot, user["tg_id"], "⚠️ Canvas перестал принимать ваш токен (удалён или истёк), "
                                               "поэтому уведомления остановлены. Подключите заново: /connect")
        except Exception:
            pass
    except Forbidden:
        log.info("Пользователь %s заблокировал бота — отключаю уведомления", user["tg_id"])
        db.set_field(user["tg_id"], "notify_grades", 0)
        db.set_field(user["tg_id"], "morning", "")
        db.set_field(user["tg_id"], "remind_hours", "")
        db.set_field(user["tg_id"], "notify_announce", 0)
        db.set_field(user["tg_id"], "weekly", 0)
    except Exception as e:
        log.warning("Фоновая задача для %s: %s", user["tg_id"], e)


async def grades_loop(app: Application) -> None:
    await asyncio.sleep(15)
    sem = asyncio.Semaphore(4)  # не больше 4 студентов одновременно, чтобы не душить Canvas

    async def one(user):
        async with sem:
            await _for_user(app, user, check_grades)

    while True:
        users = db.all_connected()
        await asyncio.gather(*(one(u) for u in users))
        await asyncio.sleep(GRADES_EVERY * 60)


async def send_morning(app: Application, user: dict) -> None:
    tok = db.token(user)
    if tok:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔕 Не присылать план", callback_data="set:moff"),
                                    InlineKeyboardButton("⚙️ Настройки", callback_data="set:open")]])
        await send(app.bot, user["tg_id"], "☀️ Доброе утро! План на сегодня:\n\n" + exams_banner(user.get("group_no"))
                   + await today_text(tok), reply_markup=kb)


async def morning_loop(app: Application) -> None:
    """Раз в минуту: кому сейчас пора присылать утренний план (у каждого своё время).
    Рассылка идёт отдельными задачами: если Canvas тормозит, цикл не пропустит следующие минуты."""
    sem = asyncio.Semaphore(4)
    running: set[asyncio.Task] = app.bot_data.setdefault("mailing", set())

    async def one(user: dict, job) -> None:
        async with sem:
            await _for_user(app, user, job)

    def start(user: dict, job) -> None:
        task = asyncio.create_task(one(user, job))
        running.add(task)
        task.add_done_callback(running.discard)

    while True:
        now = datetime.now(TZ)
        await asyncio.sleep(60 - now.second + 1)
        hhmm = datetime.now(TZ).strftime("%H:%M")
        users = [u for u in db.all_connected() if (u.get("morning") or "") == hhmm]
        for u in users:
            start(u, send_morning)
        if datetime.now(TZ).weekday() == 6 and hhmm == WEEKLY_TIME:
            for u in db.all_connected():
                if u.get("weekly", 1):
                    start(u, send_weekly)


# ================================================================ напоминания о дедлайнах

REMIND_EVERY = int(os.environ.get("REMIND_MINUTES", "10"))  # как часто проверять дедлайны и объявления
REMIND_CHOICES = [1, 2, 3, 6, 12, 24, 48]
WEEKLY_TIME = os.environ.get("WEEKLY_TIME", "19:00")  # итог недели: воскресенье, в это время


def remind_hours(user: dict) -> list[int]:
    raw = user.get("remind_hours")
    if raw is None:
        raw = "2"
    return sorted({int(x) for x in re.findall(r"\d+", raw) if 0 < int(x) <= 168})


def fmt_left(hours: float) -> str:
    mins = max(1, int(round(hours * 60)))
    h, m = divmod(mins, 60)
    if h >= 24:
        d, h = divmod(h, 24)
        return f"{d} {days_word(d)}" + (f" {h} ч" if h else "")
    if h and m:
        return f"{h} ч {m} мин"
    return f"{h} ч" if h else f"{m} мин"


async def check_reminders(app: Application, user: dict) -> int:
    hours = remind_hours(user)
    tok = db.token(user)
    if not hours or not tok:
        return 0
    now = datetime.now(TZ)
    items = await canvas.planner(tok, now, now + timedelta(hours=max(hours) + 1))
    seen = db.get_json(user, "seen_reminders")
    due_list = []
    for it in items:
        if not needs_work(it):
            continue
        p = it.get("plannable") or {}
        due = canvas.parse_dt(p.get("due_at") or it.get("plannable_date"))
        if not due or due <= now:
            continue
        left = (due - now).total_seconds() / 3600
        hs = [h for h in hours if left <= h]
        if not hs:
            continue
        base = f"{it.get('plannable_type')}:{it.get('plannable_id')}|{due.isoformat()}"
        if f"{base}|{min(hs)}" in seen:
            continue
        for h in hs:  # более ранние пороги уже не нужны
            seen[f"{base}|{h}"] = due.isoformat()
        due_list.append((left, it))
    # чистим старые записи
    seen = {k: v for k, v in seen.items() if (canvas.parse_dt(v) or now) > now - timedelta(days=2)}
    if not due_list:
        db.set_json(user["tg_id"], "seen_reminders", seen)
        return 0
    due_list.sort(key=lambda x: x[0])
    lines = ["<b>⏰ Скоро дедлайн</b>"]
    for left, it in due_list:
        lines.append(f"⌛ осталось <b>{fmt_left(left)}</b>\n" + item_line(it))
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Когда напоминать", callback_data="set:rem")]])
    await send(app.bot, user["tg_id"], "\n".join(lines), reply_markup=kb)
    db.set_json(user["tg_id"], "seen_reminders", seen)  # после отправки, чтобы не потерять напоминание
    return len(due_list)


# ================================================================ объявления и сообщения преподавателей

async def check_announcements(app: Application, user: dict) -> int:
    tok = db.token(user)
    if not tok or not user.get("notify_announce"):
        return 0
    first = not user.get("announce_initialized")
    seen = db.get_json(user, "seen_announce")
    now = datetime.now(TZ)
    cs = await canvas.courses(tok)
    names = {f"course_{c['id']}": c.get("name") for c in cs}
    anns = await canvas.announcements(tok, [c["id"] for c in cs], now - timedelta(days=14))
    convs = await canvas.conversations(tok)
    new_anns, new_convs, keep = [], [], {}
    for a in anns:
        k = f"a{a['id']}"
        keep[k] = a.get("posted_at") or ""
        if k not in seen and not first:
            new_anns.append(a)
    for c in convs:
        k = f"c{c['id']}"
        v = c.get("last_message_at") or ""
        keep[k] = v
        if not first and seen.get(k) != v and c.get("workflow_state") == "unread":
            new_convs.append(c)
    to_send = sorted(new_anns, key=lambda a: a.get("posted_at") or "")[:5]
    # что ещё не отправлено, помним по-старому: если Telegram не примет сообщение, пришлём в следующий раз
    unsent = {f"a{a['id']}" for a in to_send} | {f"c{c['id']}" for c in new_convs[:5]}

    def remember(key: str | None = None) -> None:
        unsent.discard(key)
        state = {k: v for k, v in keep.items() if k not in unsent}
        state.update({k: seen[k] for k in unsent if k in seen})
        db.set_json(user["tg_id"], "seen_announce", state)

    remember()
    db.set_field(user["tg_id"], "announce_initialized", 1)
    for a in to_send:
        body = canvas.html_to_text(a.get("message"))
        if len(body) > 900:
            body = body[:900].rsplit(" ", 1)[0] + "…"
        url = a.get("html_url") or ""
        author = (a.get("author") or {}).get("display_name") or a.get("user_name") or ""
        text = (f"📢 <b>Объявление</b> · {esc(names.get(a.get('context_code'), ''))}\n"
                f"<b>{esc(a.get('title'))}</b>" + (f"\n<i>{esc(author)}</i>" if author else "") + f"\n\n{esc(body)}")
        if url:
            text += f'\n\n<a href="{esc(url)}">Открыть в Canvas</a>'
        await send(app.bot, user["tg_id"], text)
        remember(f"a{a['id']}")
    for c in new_convs[:5]:
        who = ", ".join(p.get("name", "") for p in (c.get("participants") or [])
                        if p.get("name") and p.get("name") != user.get("canvas_name"))
        msg = (c.get("last_message") or "").strip()
        if len(msg) > 700:
            msg = msg[:700] + "…"
        text = ("✉️ <b>Сообщение в Canvas</b>" + (f" от {esc(who)}" if who else "")
                + (f" · {esc(c.get('context_name'))}" if c.get("context_name") else "")
                + f"\n<b>{esc(c.get('subject') or 'без темы')}</b>\n\n{esc(msg)}"
                + f'\n\n<a href="{canvas.CANVAS_URL}/conversations">Ответить в Canvas</a>')
        await send(app.bot, user["tg_id"], text)
        remember(f"c{c['id']}")
    return len(new_anns) + len(new_convs)


async def fast_jobs(app: Application, user: dict) -> None:
    await check_reminders(app, user)
    await check_announcements(app, db.get(user["tg_id"]) or user)


async def fast_loop(app: Application) -> None:
    """Каждые REMIND_EVERY минут: напоминания о дедлайнах, объявления и сообщения."""
    await asyncio.sleep(30)
    sem = asyncio.Semaphore(4)

    async def one(user):
        async with sem:
            await _for_user(app, user, fast_jobs)

    while True:
        await asyncio.gather(*(one(u) for u in db.all_connected()))
        await asyncio.sleep(REMIND_EVERY * 60)


async def backup_loop(app: Application) -> None:
    """Раз в час: если ежедневной копии базы нет или ей больше суток, сделать новую. Сбой — сообщение админам."""
    warned: datetime | None = None
    while True:
        try:
            if backup.daily_due():
                path = await asyncio.to_thread(backup.create, "daily")
                log.info("Копия базы: %s", path.name)
                warned = None
        except Exception as e:
            log.exception("Копия базы не сделана")
            now = datetime.now(UTC)
            if warned is None or now - warned >= timedelta(days=1):  # не чаще раза в сутки
                warned = now
                await notify_admins(app.bot, f"⚠️ Не получилось сделать копию базы: {esc(e)}")
        await asyncio.sleep(3600)


# ================================================================ сколько нужно набрать

def need_calc(groups: list[dict], weighted: bool) -> dict:
    """Итог курса как функция среднего результата x (0..1) по ещё не оценённым работам: final = a + b·x (в долях)."""
    parts = []
    for g in groups:
        earned = graded = rem = 0.0
        n_rem = 0
        for a in g.get("assignments") or []:
            pts = a.get("points_possible") or 0
            if pts <= 0 or a.get("omit_from_final_grade") or a.get("published") is False:
                continue
            s = a.get("submission") or {}
            if s.get("excused"):
                continue
            if s.get("score") is not None and s.get("workflow_state") == "graded":
                earned += s["score"]
                graded += pts
            else:
                rem += pts
                n_rem += 1
        tot = graded + rem
        if tot > 0:
            parts.append({"w": g.get("group_weight") or 0, "earned": earned, "graded": graded, "rem": rem,
                          "tot": tot, "n_rem": n_rem})
    if not parts:
        return {"a": None, "b": 0, "n_rem": 0}
    n_rem = sum(p["n_rem"] for p in parts)
    if weighted and sum(p["w"] for p in parts) > 0:
        w = sum(p["w"] for p in parts)
        a = sum(p["w"] * p["earned"] / p["tot"] for p in parts) / w
        b = sum(p["w"] * p["rem"] / p["tot"] for p in parts) / w
    else:
        tot = sum(p["tot"] for p in parts)
        a = sum(p["earned"] for p in parts) / tot
        b = sum(p["rem"] for p in parts) / tot
    return {"a": a, "b": b, "n_rem": n_rem}


NEED_LETTERS = {"A", "A-", "B+", "B", "C+", "C", "D-"}  # главные пороги, чтобы список был коротким


def need_text(course: dict, calc: dict) -> str:
    name = esc(course.get("name"))
    e = enrollment(course)
    cur = e.get("computed_current_score")
    lines = [f"<b>🎯 {name}</b>"]
    if cur is not None:
        letter, _ = to_letter(cur)
        lines.append(f"Сейчас: <b>{cur:g}% → {letter}</b> (по уже оценённым работам)")
    if calc["a"] is None:
        lines.append("\nВ курсе пока нет заданий с баллами, посчитать нечего.")
        return "\n".join(lines)
    a, b = calc["a"], calc["b"]
    if b <= 0.0001:
        lines.append(f"\nВсе задания уже оценены, итог: <b>{a * 100:.1f}%</b>.")
        return "\n".join(lines)
    lines.append(f"Осталось оценить: {calc['n_rem']} раб., это {b * 100:.0f}% итоговой оценки.")
    lines.append(f"Итог будет от <b>{a * 100:.0f}%</b> (если больше ничего не сдать) до <b>{(a + b) * 100:.0f}%</b> (если всё на 100%).\n")
    lines.append("<b>Нужно в среднем по оставшимся работам:</b>")
    for lo, letter, _pts in SCALE:
        if lo < PASS_PCT or (len(SCALE) > 6 and letter not in NEED_LETTERS):
            continue
        x = (lo / 100 - a) / b
        if x <= 0:
            res = "✅ уже обеспечено"
        elif x > 1:
            res = "❌ уже не получится"
        else:
            res = f"<b>{math.ceil(x * 100 - 1e-6)}%</b>"  # вверх: с 92% при нужных 92.4% не хватит
        lines.append(f"• {letter} (от {lo:g}%){' — минимум, чтобы сдать' if lo == PASS_PCT else ''}: {res}")
    lines.append("\n<i>Считаю по весам заданий в Canvas. Если преподаватель добавит новые задания или поменяет веса, "
                 "расчёт изменится.</i>")
    return "\n".join(lines)


def need_courses_kb(cs: list[dict]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton((c.get("name") or "")[:60], callback_data=f"need:{c['id']}")]
                                 for c in cs[:20]])


@guard
async def cmd_need(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    cs = await canvas.courses(T(ctx))
    if not cs:
        await update.effective_message.reply_text("Активных курсов не нашёл.")
        return
    await update.effective_message.reply_text("🎯 По какому курсу посчитать, сколько нужно набрать на A/B/C?",
                                              reply_markup=need_courses_kb(cs))


@guard
async def on_need(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    val = q.data.split(":")[1]
    tok = T(ctx)
    if val == "list":
        cs = await canvas.courses(tok)
        await q.message.reply_text("🎯 По какому курсу посчитать?", reply_markup=need_courses_kb(cs))
        return
    cid = int(val)
    await typing(ctx, update.effective_chat.id)
    course, groups = await asyncio.gather(canvas.course(tok, cid), canvas.assignment_groups(tok, cid))
    calc = need_calc(groups, bool(course.get("apply_assignment_group_weights")))
    await send(ctx.bot, update.effective_chat.id, need_text(course, calc),
               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎯 Другой курс", callback_data="need:list")]]))


# ================================================================ итог недели

async def weekly_text(tok: str, user: dict) -> str:
    now = datetime.now(TZ)
    week_ago = now - timedelta(days=7)
    (cs, subs), items = await asyncio.gather(all_graded(tok), canvas.planner(tok, week_ago, now + timedelta(days=8)))

    def when(it):
        p = it.get("plannable") or {}
        return local(canvas.parse_dt(p.get("due_at") or p.get("todo_date") or it.get("plannable_date")))

    new_grades = [s for s in subs if (canvas.parse_dt(s.get("graded_at")) or week_ago) > week_ago]
    missed = [i for i in items if when(i) and week_ago <= when(i) < now and needs_work(i)]
    upcoming = sorted([i for i in items if when(i) and now <= when(i) and needs_work(i)], key=when)
    lines = [f"<b>🗓 Итог недели</b> · {week_ago:%d.%m}–{now:%d.%m}"]
    lines.append(f"\n<b>📊 Новые оценки ({len(new_grades)})</b>")
    lines += [sub_line(s) for s in new_grades[:10]] or ["За неделю новых оценок не было."]
    _, gpa, _ = gpa_rows(cs, db.get_json(user, "credits"))
    if gpa is not None:
        lines.append(f"Прогноз GPA: <b>{gpa:.2f}</b>")
    if missed:
        lines.append(f"\n<b>❗ Не сдано на этой неделе ({len(missed)})</b>")
        lines += [item_line(i) for i in missed[:8]]
    lines.append(f"\n<b>⏰ Следующая неделя</b> (заданий: {len(upcoming)})")
    lines += [item_line(i) for i in upcoming[:12]] or ["Дедлайнов нет 🎉"]
    today = now.date()
    cal = [e for e in academic.EVENTS if today < e["start"] <= today + timedelta(days=7)]
    group = user.get("group_no")
    ex = [e for e in (exams.for_group(group) if group else []) if today < e["date"] <= today + timedelta(days=7)]
    if cal or ex:
        lines.append("\n<b>📌 На следующей неделе</b>")
        lines += [f"{academic.ICON[e['kind']]} {academic.fmt_range(e)} — {esc(e['title'])}" for e in cal]
        lines += [f"📝 {e['date']:%d.%m} {e['start']} — экзамен: {esc(e['subject'])}, {esc(e['room'])}" for e in ex]
    lines.append("\nУдачной недели! 💪")
    return "\n".join(lines)


async def send_weekly(app: Application, user: dict) -> None:
    tok = db.token(user)
    if tok:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔕 Не присылать итог недели", callback_data="set:woff")]])
        await send(app.bot, user["tg_id"], await weekly_text(tok, user), reply_markup=kb)


# ================================================================ материалы курса

FILE_SEND_LIMIT = 49 * 1024 * 1024  # Telegram: бот может отправить файл до 50 МБ
SYNONYMS = {"лекция": "lecture", "лекцию": "lecture", "лекции": "lecture", "лек": "lecture",
            "презентация": "presentation", "презентацию": "presentation", "слайды": "slides",
            "лаба": "lab", "лабу": "lab", "лабораторная": "lab", "неделя": "week", "неделю": "week",
            "семинар": "seminar", "практика": "practice", "силлабус": "syllabus", "задание": "assignment",
            "экзамен": "exam", "мидтерм": "midterm", "финал": "final", "тест": "quiz", "глава": "chapter"}
STOP_WORDS = {"найди", "найти", "скинь", "дай", "мне", "про", "по", "на", "в", "и", "файл", "файлы", "материал",
              "материалы", "пожалуйста", "the", "a", "of", "about", "тема", "тему"}


def _norm(s: str) -> str:
    return " " + re.sub(r"[\s_\-.,()\[\]]+", " ", (s or "").lower()) + " "


def search_files(files: list[dict], query: str, limit: int = 8) -> list[dict]:
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in STOP_WORDS]
    if not words:
        return []
    scored = []
    for f in files:
        name = _norm(f.get("display_name") or f.get("filename"))
        score = 0
        for w in words:
            variants = {w, SYNONYMS.get(w, w)}
            if w.isdigit():
                if re.search(rf"(?<!\d)0*{int(w)}(?!\d)", name):
                    score += 2
            elif any(v in name for v in variants):
                score += 1
        if score:
            scored.append((score, f.get("updated_at") or "", f))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [f for _, _, f in scored[:limit]]


async def load_course_files(ctx, tok: str, cid: int) -> list[dict]:
    cache = ctx.user_data.setdefault("files_cache", {})
    hit = cache.get(cid)
    if hit and hit[0] > datetime.now(UTC) - timedelta(minutes=10):
        return hit[1]
    try:
        files = await canvas.course_files(tok, cid)
    except (canvas.TokenInvalid, canvas.CanvasUnavailable):
        raise
    except canvas.CanvasError:
        files = []
    if not files:  # вкладка «Файлы» закрыта — ищем в модулях
        try:
            files = await canvas.module_files(tok, cid)
        except (canvas.TokenInvalid, canvas.CanvasUnavailable):
            raise
        except canvas.CanvasError:
            files = []
    cache[cid] = (datetime.now(UTC), files)
    return files


def file_buttons(files: list[dict], cid: int) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(("📄 " + (f.get("display_name") or "файл"))[:60], callback_data=f"mat:f:{f['id']}")]
            for f in files]
    rows.append([InlineKeyboardButton("🔎 Искать ещё здесь", callback_data=f"mat:c:{cid}"),
                 InlineKeyboardButton("⬅️ Другой предмет", callback_data="mat:list")])
    return InlineKeyboardMarkup(rows)


async def courses_picker(tok: str, prefix: str) -> InlineKeyboardMarkup:
    cs = await canvas.courses(tok)
    if not cs:
        raise canvas.CanvasError("активных курсов не нашёл.")
    return InlineKeyboardMarkup([[InlineKeyboardButton((c.get("name") or "")[:60], callback_data=f"{prefix}:{c['id']}")]
                                 for c in cs[:20]])


@guard
async def cmd_files(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.pop("await_files", None)
    await update.effective_message.reply_text("📁 В каком предмете искать материалы?",
                                              reply_markup=await courses_picker(T(ctx), "mat:c"))


@guard
async def on_files(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":")
    kind = parts[1]
    tok = T(ctx)
    if kind == "list":
        await ack(q)
        await q.message.reply_text("📁 В каком предмете искать?", reply_markup=await courses_picker(tok, "mat:c"))
        return
    if kind == "c":
        await ack(q)
        cid = int(parts[2])
        name = next((c.get("name") for c in await canvas.courses(tok) if c["id"] == cid), "")
        ctx.user_data["await_files"] = {"cid": cid, "name": name}
        await send(ctx.bot, update.effective_chat.id,
                   f"📁 <b>{esc(name)}</b>\nЧто найти? Напишите, например: «лекция 5», «week 3», «syllabus», «lab 2».",
                   reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🆕 Последние файлы", callback_data=f"mat:n:{cid}")],
                                                      [InlineKeyboardButton("⬅️ Другой предмет", callback_data="mat:list")]]))
        return
    if kind == "n":
        await ack(q)
        cid = int(parts[2])
        ctx.user_data.pop("await_files", None)
        files = await load_course_files(ctx, tok, cid)
        files = sorted(files, key=lambda f: f.get("updated_at") or "", reverse=True)[:8]
        if not files:
            await q.message.reply_text("В этом курсе не нашёл файлов, доступных студентам.")
            return
        await q.message.reply_text("🆕 Последние файлы курса — нажмите, чтобы получить:", reply_markup=file_buttons(files, cid))
        return
    if kind == "f":
        await ack(q, "Загружаю…")
        await send_canvas_file(ctx, update.effective_chat.id, tok, int(parts[2]))


async def files_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE, query: str) -> None:
    st = ctx.user_data.pop("await_files")
    await typing(ctx, update.effective_chat.id)
    files = await load_course_files(ctx, T(ctx), st["cid"])
    found = search_files(files, query)
    if not files:
        await update.message.reply_text("В этом курсе не нашёл файлов, доступных студентам: возможно, преподаватель их скрыл.")
        return
    if not found:
        await update.message.reply_text(
            f"По запросу «{query}» ничего не нашёл в «{st['name']}». Попробуйте другое слово, как в названии файла "
            "(часто они на английском: Lecture, Week, Lab).",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔎 Искать ещё", callback_data=f"mat:c:{st['cid']}"),
                                                InlineKeyboardButton("🆕 Последние файлы", callback_data=f"mat:n:{st['cid']}")]]))
        return
    await update.message.reply_text(f"Нашёл в «{st['name']}» — нажмите, чтобы получить файл:",
                                    reply_markup=file_buttons(found, st["cid"]))


async def send_canvas_file(ctx, chat_id: int, tok: str, file_id: int) -> None:
    f = await canvas.file_info(tok, file_id)
    name = f.get("display_name") or f.get("filename") or "file"
    url = f.get("url")
    page = f"{canvas.CANVAS_URL}/files/{file_id}"
    if f.get("locked_for_user") or not url:
        await send(ctx.bot, chat_id, f"🔒 Файл «{esc(name)}» пока закрыт преподавателем. <a href=\"{page}\">Открыть в Canvas</a>")
        return
    if (f.get("size") or 0) > FILE_SEND_LIMIT:
        await send(ctx.bot, chat_id, f"Файл «{esc(name)}» слишком большой для Telegram. <a href=\"{esc(url)}\">Скачать</a>")
        return
    await ctx.bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
    data = await canvas.download(tok, url, FILE_SEND_LIMIT)
    if data is None:
        await send(ctx.bot, chat_id, f"Файл «{esc(name)}» слишком большой для Telegram. <a href=\"{esc(url)}\">Скачать</a>")
        return
    if not data:
        await send(ctx.bot, chat_id, f"Файл «{esc(name)}» пустой: в нём 0 байт. <a href=\"{page}\">Открыть в Canvas</a>")
        return
    # display_name — имя, которое видит студент; filename в Canvas бывает закодирован (Lecture+5.pdf, %D0%9B…)
    await ctx.bot.send_document(chat_id, document=data, filename=name, caption=name[:1000])


# ================================================================ сдача домашки файлом

SUBMIT_LIMIT = 20 * 1024 * 1024  # больше Telegram не даёт боту скачать


async def check_submittable(tok: str, cid: int, aid: int) -> tuple[dict, str | None]:
    """(задание, причина, почему нельзя сдать через бота | None)."""
    a = await canvas.assignment(tok, cid, aid)
    types = a.get("submission_types") or []
    now = datetime.now(UTC)
    if "online_upload" not in types:
        how = ", ".join(types) or "не указан"
        return a, f"Это задание не принимает файлы (способ сдачи: {how}). Сдайте его в Canvas."
    if a.get("is_quiz_assignment") or a.get("quiz_id"):
        return a, "Тесты через бота не сдаются. Откройте тест в Canvas."
    if a.get("locked_for_user"):
        return a, "Задание закрыто для сдачи в Canvas."
    lock = canvas.parse_dt(a.get("lock_at"))
    if lock and lock < now:
        return a, "Срок сдачи закрыт: Canvas больше не принимает работы по этому заданию."
    return a, None


@guard
async def on_submit(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    action, *ids = q.data.split(":")[1:]
    tok = T(ctx)
    pending = ctx.user_data.setdefault("pending_submit", {})  # номер сообщения с файлом → что сдаём
    if action == "no":
        await ack(q, "Отменено")
        ctx.user_data.pop("await_submit", None)
        if ids:
            pending.pop(ids[0], None)
        await q.edit_message_text("Отменил, ничего не сдано.")
        return
    if action == "start":
        await ack(q)
        hw = await select_hw(ctx, ids)
        if not hw.get("aid"):
            await q.message.reply_text("Сначала выберите задание: /hw")
            return
        a, why = await check_submittable(tok, hw["cid"], hw["aid"])
        if why:
            await send(ctx.bot, update.effective_chat.id, f"⚠️ {esc(why)}" + (f'\n<a href="{esc(a.get("html_url"))}">Открыть задание</a>' if a.get("html_url") else ""))
            return
        ctx.user_data["await_submit"] = {"cid": hw["cid"], "aid": hw["aid"], "name": a.get("name"), "course": hw.get("course", ""),
                                         "ext": [e.lower().lstrip(".") for e in a.get("allowed_extensions") or []]}
        ext = ctx.user_data["await_submit"]["ext"]
        await send(ctx.bot, update.effective_chat.id,
                   f"📤 Пришлите файл для задания <b>{esc(a.get('name'))}</b>.\n"
                   + (f"Разрешённые форматы: <b>{esc(', '.join(ext))}</b>\n" if ext else "")
                   + "Отправьте его именно как файл (скрепка → Файл), не как фото. Перед сдачей я переспрошу.",
                   reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Отмена", callback_data="sub:no")]]))
        return
    if action == "yes":
        pend = pending.pop(ids[0], None) if ids else None
        if not pend:
            await ack(q, "Нечего сдавать")
            return
        if (ctx.user_data.get("await_submit") or {}).get("aid") == pend["aid"]:
            ctx.user_data.pop("await_submit", None)
        await ack(q, "Сдаю…")
        await q.edit_message_text(f"⏳ Загружаю «{pend['file_name']}» в Canvas…")
        a, why = await check_submittable(tok, pend["cid"], pend["aid"])
        if why:
            await q.edit_message_text(f"⚠️ {why}")
            return
        try:
            f = await ctx.bot.get_file(pend["file_id"])
            data = bytes(await f.download_as_bytearray())
            await canvas.submit_file(tok, pend["cid"], pend["aid"], pend["file_name"], data, pend["mime"])
            sub = await canvas.my_submission(tok, pend["cid"], pend["aid"])
        except canvas.TokenInvalid:
            raise
        except Exception as e:
            log.warning("Сдача не удалась: %s", e)
            await q.edit_message_text("❌ Не получилось сдать через бота. Сдайте, пожалуйста, в Canvas: "
                                      + (a.get("html_url") or canvas.CANVAS_URL))
            return
        if sub.get("submitted_at") and sub.get("workflow_state") in ("submitted", "pending_review", "graded"):
            when = fmt_when(local(canvas.parse_dt(sub["submitted_at"])))
            late = " ⚠️ после срока" if sub.get("late") else ""
            await q.edit_message_text(f"✅ Сдано в Canvas ({when}){late}\nЗадание: {pend['name']}\nФайл: {pend['file_name']}\n"
                                      f"Проверить: {a.get('html_url') or ''}")
        else:
            await q.edit_message_text("⚠️ Файл загружен, но Canvas не подтвердил сдачу. Проверьте в Canvas: "
                                      + (a.get("html_url") or canvas.CANVAS_URL))


async def take_submission_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    st = ctx.user_data["await_submit"]
    m = update.message
    if m.photo or not m.document:
        await m.reply_text("Пришлите работу как файл (скрепка → Файл), а не как фото: так Canvas получит оригинал.")
        return
    doc = m.document
    name = doc.file_name or "file"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if st["ext"] and ext not in st["ext"]:
        await m.reply_text(f"Это задание принимает только: {', '.join(st['ext'])}. Пришлите файл в нужном формате.")
        return
    if (doc.file_size or 0) > SUBMIT_LIMIT:
        await m.reply_text("Файл больше 20 МБ: Telegram не даёт боту его скачать. Сдайте его прямо в Canvas.")
        return
    sub = await canvas.my_submission(T(ctx), st["cid"], st["aid"])
    already = sub.get("submitted_at") and sub.get("workflow_state") != "unsubmitted"
    pending = ctx.user_data.setdefault("pending_submit", {})
    key = str(m.message_id)  # у каждого файла своя кнопка «Да, сдать»
    pending[key] = {**st, "file_id": doc.file_id, "file_name": name, "mime": doc.mime_type or "application/octet-stream"}
    for old in list(pending)[:-5]:
        del pending[old]
    text = (f"📤 <b>Сдать этот файл?</b>\n\nФайл: <b>{esc(name)}</b>\nЗадание: <b>{esc(st['name'])}</b>\n"
            + (f"Курс: {esc(st['course'])}\n" if st.get("course") else "")
            + ("\n⚠️ Вы уже сдавали это задание. Будет новая попытка, преподаватель увидит последнюю.\n" if already else ""))
    await send(ctx.bot, update.effective_chat.id, text,
               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Да, сдать", callback_data=f"sub:yes:{key}"),
                                                   InlineKeyboardButton("Отмена", callback_data=f"sub:no:{key}")]]))


# ================================================================ экзамены

def group_picker(prefix: str = "grp") -> InlineKeyboardMarkup:
    b = [InlineKeyboardButton(f"{g}-я", callback_data=f"{prefix}:{g}") for g in exams.GROUPS]
    return InlineKeyboardMarkup([b[:4], b[4:]])


def days_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "день"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "дня"
    return "дней"


def exams_text(group: int) -> str:
    today = datetime.now(TZ).date()
    items = exams.for_group(group)
    lines = [f"<b>📝 Расписание экзаменов — {group}-я группа</b>", f"<i>{esc(exams.SESSION_TITLE)}</i>"]
    nxt = next((e for e in items if e["date"] >= today), None)
    if nxt:
        n = (nxt["date"] - today).days
        when = "сегодня" if n == 0 else "завтра" if n == 1 else f"через {n} {days_word(n)}"
        lines.append(f"Ближайший — <b>{when}</b>: {esc(nxt['subject'])}")
    elif items:
        lines.append("Сессия завершена 🎉")
    cur = None
    for e in items:
        if e["date"] != cur:
            cur = e["date"]
            mark = " ✅" if cur < today else (" ⬅️ сегодня" if cur == today else "")
            lines.append(f"\n<b>{WEEKDAYS[cur.weekday()].upper()}, {cur:%d.%m.%Y}</b>{mark}")
        together = f" (вместе с {' и '.join(str(g) for g in e['together'])}-й группой)" if e["together"] and len(e["together"]) < 3 else ""
        lines.append(f"🕘 <b>{e['start']}–{e['end']}</b> · {esc(e['subject'])}\n"
                     f"     📍 {esc(e['room'])}{together}\n     👤 {esc(e['teacher'])}")
    lines.append("\n<i>Сверяйтесь с официальным расписанием: оно может измениться. Сменить группу — ⚙️ Настройки.</i>")
    return "\n".join(lines)


def exams_soon(group: int | None, days: int = 1) -> list[dict]:
    """Экзамены группы сегодня и в ближайшие `days` дней — для утреннего плана."""
    if not group:
        return []
    today = datetime.now(TZ).date()
    return [e for e in exams.for_group(group) if 0 <= (e["date"] - today).days <= days]


def exams_banner(group: int | None) -> str:
    """Шапка утреннего плана и /today: даты академ-календаря и экзамены группы на сегодня/завтра."""
    today = datetime.now(TZ).date()
    out = ""
    cal = academic.reminders(today)
    if cal:
        out += "<b>🗓 Календарь</b>\n" + "\n".join(cal) + "\n\n"
    soon = exams_soon(group)
    if soon:
        lines = ["<b>📝 Экзамены</b>"]
        for e in soon:
            day = "сегодня" if e["date"] == today else "завтра"
            lines.append(f"❗ <b>{day} {e['start']}</b> — {esc(e['subject'])}, {esc(e['room'])}")
        out += "\n".join(lines) + "\n\n"
    return out


def calendar_text(sem: str) -> str:
    today = datetime.now(TZ).date()
    name = "Осень 2026" if sem == "fall" else "Весна 2027"
    lines = [f"<b>🗓 {academic.YEAR_TITLE}: {name}</b>", ""]
    for e in academic.semester_events(sem):
        past = e["end"] < today
        now = e["start"] <= today <= e["end"]
        mark = "✅" if past else ("👉" if now else academic.ICON[e["kind"]])
        row = f"{mark} <b>{academic.fmt_range(e)}</b> — {esc(e['title'])}"
        lines.append(f"<s>{row}</s>" if past else row)
    lines.append("\n<i>Мидтермы и финалы проходят на парах, на 8–9 и 15–16 неделях. "
                 "Если праздник выпадает на выходной, отдыхаем в понедельник. Дата Курбан айта предварительная.</i>")
    return "\n".join(lines)


def calendar_kb(sem: str) -> InlineKeyboardMarkup:
    other, label = ("spring", "➡️ Весна 2027") if sem == "fall" else ("fall", "⬅️ Осень 2026")
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=f"cal:{other}")]])


@guard(need_canvas=False)
async def cmd_calendar(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    sem = academic.current_semester(datetime.now(TZ).date())
    await send(ctx.bot, update.effective_chat.id, calendar_text(sem), reply_markup=calendar_kb(sem))


@guard(need_canvas=False)
async def on_calendar(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    sem = q.data.split(":")[1]
    await q.edit_message_text(calendar_text(sem), parse_mode=ParseMode.HTML, reply_markup=calendar_kb(sem))


@guard(need_canvas=False)
async def cmd_exams(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    group = ctx.user_data["_user"].get("group_no")
    if not group:
        await update.effective_message.reply_text("В какой вы группе?", reply_markup=group_picker())
        return
    await send(ctx.bot, update.effective_chat.id, exams_text(group),
               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👥 Сменить группу", callback_data="grp:ask")]]))


@guard(need_canvas=False)
async def on_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    val = q.data.split(":")[1]
    if val == "ask":
        await q.message.reply_text("В какой вы группе?", reply_markup=group_picker())
        return
    group = int(val)
    db.set_field(update.effective_user.id, "group_no", group)
    try:
        await q.edit_message_text(f"✅ Ваша группа: {group}-я")
    except BadRequest:
        pass
    await send(ctx.bot, update.effective_chat.id, exams_text(group))


def teachers_text(group: int) -> str:
    lines = [f"<b>👩‍🏫 Преподаватели {group}-й группы</b>", ""]
    missing = False
    for item in teachers.for_group(group):
        lines.append(f"<b>{esc(item['subject'])}</b>")
        for name, email in item["teachers"]:
            if email:
                lines.append(f"• {esc(name)} — {email}")
            else:
                missing = True
                lines.append(f"• {esc(name)} — <i>почта пока не добавлена</i>")
        lines.append("")
    if missing:
        lines.append("<i>Знаете почту, которой нет? Пришлите через «💡 Предложить идею», добавлю.</i>")
    lines.append("<i>Нажмите на почту, чтобы написать письмо. В письме укажите ФИО, группу и предмет.</i>")
    return "\n".join(lines)


@guard(need_canvas=False)
async def cmd_teachers(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    group = ctx.user_data["_user"].get("group_no")
    if not group:
        await update.effective_message.reply_text("В какой вы группе?", reply_markup=group_picker("grpt"))
        return
    await send(ctx.bot, update.effective_chat.id, teachers_text(group),
               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👥 Сменить группу", callback_data="grpt:ask")]]))


@guard(need_canvas=False)
async def on_group_teachers(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    val = q.data.split(":")[1]
    if val == "ask":
        await q.message.reply_text("В какой вы группе?", reply_markup=group_picker("grpt"))
        return
    group = int(val)
    db.set_field(update.effective_user.id, "group_no", group)
    try:
        await q.edit_message_text(f"✅ Ваша группа: {group}-я")
    except BadRequest:
        pass
    await send(ctx.bot, update.effective_chat.id, teachers_text(group))


# ================================================================ команды

PRIVACY = f"""<b>🔐 Конфиденциальность</b>

<b>Что хранит бот:</b> ваш Telegram ID и ник, токен Canvas (в зашифрованном виде), имя из Canvas, группу, настройки, \
какие оценки и объявления вы уже видели (чтобы не присылать их дважды), счётчик вопросов к ИИ, ваши идеи.

<b>Чего бот не хранит:</b> переписку с ИИ (она живёт только в памяти до перезапуска), файлы, которые вы присылаете, пароли.

<b>Куда уходят данные:</b> запросы к Canvas идут только на {canvas.CANVAS_URL}. Вопросы и файлы, которые вы присылаете ИИ, \
отправляются в Claude (Anthropic) для ответа. Больше никуда.

<b>Как защищён токен:</b> сообщение с ним бот сразу удаляет, хранит его зашифрованным и никому не показывает. \
Токен даёт доступ только к вашим собственным курсам. Совет: при создании токена в Canvas поставьте срок действия до конца семестра.

<b>Как всё удалить:</b> /disconnect стирает токен и данные об оценках. А сам токен можно в любой момент удалить в Canvas: \
Аккаунт → Настройки → Утверждённые интеграции. После этого у бота сразу пропадёт доступ. \
В резервных копиях базы, которые нужны на случай поломки, ваши данные (токен в зашифрованном виде) могут оставаться \
до {backup.MAX_AGE_DAYS} дней, потом копии удаляются.

Код бота открыт: github.com/ytetemir-stack/canvas-buddy-bot"""


@guard(need_canvas=False)
async def cmd_privacy(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await send(ctx.bot, update.effective_chat.id, PRIVACY)


TUTOR_NOTE = ("🧠 Помогаю напрямую: решаю задачи, пишу и проверяю код, делаю черновики, объясняю шаги, чтобы вы понимали, что сдаёте. "
              "На открытые тесты и экзамены в Canvas ответы не даю — помогу подготовиться."
              if tutor.MODE == "direct" else
              "🎓 Репетитор объясняет, подсказывает и проверяет, но не пишет работу за вас и не даёт ответы на открытые тесты.\n"
              "🟢 Если преподаватель разрешил ИИ на паре — включите /ai: на 2 часа буду помогать напрямую.")

HELP = f"""<b>Canvas Buddy</b> — помощник по учёбе в Canvas

💬 <b>Мне можно просто писать</b>, как в обычном чате: «реши задачу», «объясни производные», «напиши черновик эссе», «проверь мой код». Можно присылать фото и PDF.

{BTN_TODAY} /today — что сегодня, что просрочено, что на ближайшие 3 дня
{BTN_DL} /deadlines — все дедлайны на 2 недели (/deadlines 30 — на 30 дней)
{BTN_GRADES} /grades — оценки по курсам и последние оценённые работы
{BTN_GPA} /gpa — прогноз GPA по текущим процентам (кредиты курсов: /credits)
🎯 /need — сколько нужно набрать по оставшимся работам, чтобы выйти на A/B/C
{BTN_ATT} /attendance — посещаемость, если преподаватели ведут её в Canvas
{BTN_HW} /hw — выбрать задание и разобрать его с репетитором
{BTN_EX} /exams — расписание экзаменов вашей группы
{BTN_CAL} /calendar — академический календарь: сроки Add/Drop/Withdrawal, мидтермы, каникулы, праздники
{BTN_FILES} /files — найти лекцию или файл курса и получить его прямо сюда
{BTN_TEACH} /teachers — преподаватели вашей группы и их почты
{BTN_IDEA} /idea — предложить, что добавить в бота
🔐 /privacy — какие данные хранит бот и как их удалить
{BTN_AN} /analyze — разбор учёбы: где риск, что делать в первую очередь
/new — начать новый разговор с репетитором
{BTN_SET} /settings — утренний план (вкл/выкл, время), уведомления об оценках, Canvas
/connect, /disconnect — подключить или отключить свой Canvas

Просто напишите вопрос (или пришлите фото/PDF своего решения) — ответит репетитор. Если выбрано задание через /hw, он учитывает его условие.
{TUTOR_NOTE}

Сам бот присылает утренний план (по умолчанию в 08:00) и уведомления о новых оценках."""


@guard(need_canvas=False)
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP, parse_mode=ParseMode.HTML, reply_markup=MENU, disable_web_page_preview=True)
    if not ctx.user_data.get("_tok"):
        ctx.user_data["await_token"] = True
        await send(ctx.bot, update.effective_chat.id, CONNECT_HELP)


@guard(need_canvas=False)
async def cmd_connect(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["await_token"] = True
    await send(ctx.bot, update.effective_chat.id, CONNECT_HELP)


async def try_connect(update: Update, ctx: ContextTypes.DEFAULT_TYPE, tok: str) -> None:
    chat = update.effective_chat.id
    try:
        await update.message.delete()  # не оставляем токен в истории чата
    except Exception:
        pass
    now = time.monotonic()
    tries = [t for t in ctx.user_data.get("connect_tries", []) if t > now - 3600]
    if len(tries) >= CONNECT_TRIES_PER_HOUR and update.effective_user.id not in ADMINS:
        await ctx.bot.send_message(chat, "Слишком много попыток подключения. Попробуйте через час.")
        return
    ctx.user_data["connect_tries"] = tries + [now]
    try:
        me = await canvas.me(tok)
    except canvas.TokenInvalid:
        await ctx.bot.send_message(chat, "❌ Canvas не принял этот токен. Проверьте, что скопировали его целиком, и пришлите ещё раз.")
        return
    except Exception as e:
        log.warning("Проверка токена: %s", e)
        await ctx.bot.send_message(chat, "⚠️ Не получилось связаться с Canvas. Попробуйте через пару минут.")
        return
    db.set_token(update.effective_user.id, tok, me.get("name") or "")
    ctx.user_data.pop("await_token", None)
    await ctx.bot.send_message(chat, f"✅ Canvas подключён: {me.get('name', '')}. Сообщение с токеном я удалил.\n\n"
                                     "Попробуйте «📅 Сегодня» или «📊 Оценки». Уведомления о новых оценках начнут приходить "
                                     "в течение получаса (уже выставленные оценки бот просто запомнит).\n\n"
                                     "💬 А ещё мне можно просто написать вопрос по учёбе или прислать фото задания — я отвечу.",
                               reply_markup=MENU)
    if not db.get(update.effective_user.id).get("group_no"):
        await ctx.bot.send_message(chat, "И ещё: в какой вы группе? Это нужно для расписания экзаменов.", reply_markup=group_picker())


@guard(need_canvas=False)
async def cmd_disconnect(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    db.forget(update.effective_user.id)
    for k in ("history", "hw", "_tok"):
        ctx.user_data.pop(k, None)
    await update.message.reply_text(
        "Готово: токен и данные о ваших оценках удалены из бота. "
        f"В резервных копиях они могут оставаться до {backup.MAX_AGE_DAYS} дней (токен зашифрован). "
        f"Сам токен можно удалить и в Canvas: {CANVAS_PROFILE_URL}\nПодключиться снова: /connect")


def ai_mode_left(user: dict) -> int:
    """Сколько минут ещё действует режим «преподаватель разрешил ИИ» (0 — выключен)."""
    until = user.get("ai_mode_until") if user else None
    if not until:
        return 0
    left = (datetime.fromisoformat(until) - datetime.now(UTC)).total_seconds()
    return max(0, int(left // 60) + (1 if left % 60 else 0)) if left > 0 else 0


AI_CONFIRM = (f"🟢 <b>Режим «Преподаватель разрешил ИИ»</b>\n\n"
              f"Включайте его, только если преподаватель <b>прямо разрешил</b> использовать ИИ на этой паре или работе. "
              f"Тогда я буду помогать напрямую: решения, код, черновики, а не только подсказки.\n\n"
              f"• Режим сам выключится через {AI_MODE_HOURS:g} ч.\n"
              "• На открытые тесты и экзамены он не действует.\n"
              "• Ответственность за честное использование — на вас. Если преподаватель просит, укажите, что пользовались ИИ.")


@guard(need_canvas=False)
async def cmd_ai(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    left = ai_mode_left(ctx.user_data["_user"])
    if left:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⛔ Выключить сейчас", callback_data="ai:off")]])
        await send(ctx.bot, update.effective_chat.id, f"🟢 Режим «ИИ разрешён» включён, осталось {left} мин.", reply_markup=kb)
        return
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Да, преподаватель разрешил", callback_data="ai:on")],
                               [InlineKeyboardButton("Отмена", callback_data="ai:cancel")]])
    await send(ctx.bot, update.effective_chat.id, AI_CONFIRM, reply_markup=kb)


@guard(need_canvas=False)
async def on_ai(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    uid = update.effective_user.id
    action = q.data.split(":")[1]
    if action == "on":
        until = datetime.now(UTC) + timedelta(hours=AI_MODE_HOURS)
        db.set_field(uid, "ai_mode_until", until.isoformat())
        log.info("AI-режим включён пользователем %s до %s", uid, until.isoformat())
        text = (f"🟢 Режим включён до {until.astimezone(TZ):%H:%M}. Пишите задание — помогу напрямую.\n"
                "Выключить раньше: /ai")
    elif action == "off":
        db.set_field(uid, "ai_mode_until", None)
        text = "⚪️ Режим выключен. Снова объясняю и подсказываю, без готовых решений."
    else:
        text = "Ок, остаёмся в обычном режиме."
    try:
        await q.edit_message_text(text)
    except BadRequest:
        await q.message.reply_text(text)


MORNING_TIMES = ["07:00", "07:30", "08:00", "08:30", "09:00"]


def remind_label(user: dict) -> str:
    hs = remind_hours(user)
    return ("за " + ", ".join(f"{h} ч" for h in sorted(hs, reverse=True)) + " до срока") if hs else "выключены"


def remind_view(user: dict) -> tuple[str, InlineKeyboardMarkup]:
    hs = remind_hours(user)
    text = ("<b>⏰ Напоминания о дедлайнах</b>\n\n"
            f"Сейчас: <b>{remind_label(user)}</b>\n\n"
            "Выберите, за сколько часов до срока напомнить. Можно отметить несколько вариантов, например за сутки и за 2 часа. "
            "Напоминаю только о том, что ещё не сдано.")
    b = [InlineKeyboardButton(("✅ " if h in hs else "") + (f"{h} ч" if h < 24 else f"{h // 24} сут"),
                              callback_data=f"set:rh{h}") for h in REMIND_CHOICES]
    rows = [b[:4], b[4:],
            [InlineKeyboardButton("🔕 Не напоминать", callback_data="set:rhoff")],
            [InlineKeyboardButton("⬅️ Назад к настройкам", callback_data="set:back")]]
    return text, InlineKeyboardMarkup(rows)


def settings_view(user: dict) -> tuple[str, InlineKeyboardMarkup]:
    m = user.get("morning") or ""
    notify = bool(user.get("notify_grades"))
    connected = bool(user.get("canvas_token") and user.get("token_ok"))
    today = datetime.now(TZ).date().isoformat()
    used = db.ai_used_today(user, today)
    limit = "без лимита" if user["tg_id"] in ADMINS or not DAILY_AI_LIMIT else f"{used} из {DAILY_AI_LIMIT} сегодня"
    text = ("<b>⚙️ Настройки</b>\n\n"
            f"☀️ Утренний план: <b>{'каждый день в ' + esc(m) if m else 'выключен'}</b>\n"
            f"🔔 Уведомления о новых оценках: <b>{'включены' if notify else 'выключены'}</b>\n"
            f"⏰ Напоминания о дедлайнах: <b>{remind_label(user)}</b>\n"
            f"📢 Объявления и сообщения преподавателей: <b>{'присылаю' if user.get('notify_announce', 1) else 'выключены'}</b>\n"
            f"🗓 Итог недели (воскресенье, {WEEKLY_TIME}): <b>{'включён' if user.get('weekly', 1) else 'выключен'}</b>\n"
            f"👥 Группа: <b>{str(user['group_no']) + '-я' if user.get('group_no') else 'не выбрана'}</b>\n"
            f"🎓 Canvas: <b>{'подключён — ' + esc(user.get('canvas_name') or '') if connected else 'не подключён'}</b>\n"
            f"🧠 Вопросы к ИИ: <b>{limit}</b>\n"
            + (f"🟢 Режим «ИИ разрешён»: <b>{'включён, ещё ' + str(ai_mode_left(user)) + ' мин' if ai_mode_left(user) else 'выключен'}</b>\n"
               if tutor.MODE != "direct" else "") + "\n"
            "Время плана — кнопками ниже или своё: <code>/morning 06:45</code>")
    times = [InlineKeyboardButton(("✅ " if t == m else "") + t, callback_data=f"set:t{t}") for t in MORNING_TIMES]
    rows = [
        [InlineKeyboardButton("🔕 Выключить утренний план" if m else "☀️ Включить утренний план", callback_data="set:morning")],
        times[:3], times[3:],
        [InlineKeyboardButton("🔕 Выключить уведомления об оценках" if notify else "🔔 Включить уведомления об оценках",
                              callback_data="set:notify")],
        [InlineKeyboardButton("⏰ Когда напоминать о дедлайнах", callback_data="set:rem")],
        [InlineKeyboardButton("🔕 Выключить объявления" if user.get("notify_announce", 1) else "📢 Включить объявления и сообщения",
                              callback_data="set:ann")],
        [InlineKeyboardButton("🔕 Выключить итог недели" if user.get("weekly", 1) else "🗓 Включить итог недели",
                              callback_data="set:week")],
    ] + ([[InlineKeyboardButton("⛔ Выключить режим «ИИ разрешён»" if ai_mode_left(user) else "🟢 Преподаватель разрешил ИИ",
                                callback_data="ai:off" if ai_mode_left(user) else "set:ai")]] if tutor.MODE != "direct" else []) + [
        [InlineKeyboardButton("👥 Сменить группу" if user.get("group_no") else "👥 Выбрать группу", callback_data="grp:ask")],
        [InlineKeyboardButton("🔌 Отключить Canvas" if connected else "🔗 Подключить Canvas",
                              callback_data="set:disc" if connected else "set:conn")],
    ]
    return text, InlineKeyboardMarkup(rows)


@guard(need_canvas=False)
async def cmd_settings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text, kb = settings_view(ctx.user_data["_user"])
    await send(ctx.bot, update.effective_chat.id, text, reply_markup=kb)


@guard(need_canvas=False)
async def on_settings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = update.effective_user.id
    user = ctx.user_data["_user"]
    action = q.data.split(":", 1)[1]
    if action == "morning":
        db.set_field(uid, "morning", "" if user.get("morning") else "08:00")
        await ack(q)
    elif action == "moff":  # кнопка под утренним планом
        db.set_field(uid, "morning", "")
        await ack(q, "Утренний план выключен")
        await q.edit_message_reply_markup(InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Настройки", callback_data="set:open")]]))
        await ctx.bot.send_message(uid, "🔕 Утренний план больше не придёт. Включить снова: ⚙️ Настройки или /morning 08:00")
        return
    elif action.startswith("t") and action[1:] in MORNING_TIMES:
        db.set_field(uid, "morning", action[1:])
        await ack(q, f"План будет в {action[1:]}")
    elif action == "notify":
        db.set_field(uid, "notify_grades", 0 if user.get("notify_grades") else 1)
        await ack(q)
    elif action in ("rem", "rhoff") or (action.startswith("rh") and action[2:].isdigit()):
        if action == "rhoff":
            db.set_field(uid, "remind_hours", "")
        elif action != "rem":
            h = int(action[2:])
            hs = set(remind_hours(user))
            hs ^= {h}
            db.set_field(uid, "remind_hours", ",".join(str(x) for x in sorted(hs)))
        await ack(q)
        text, kb = remind_view(db.get(uid))
        try:
            if action == "rem" and q.message and "Скоро дедлайн" in (q.message.text or ""):
                await send(ctx.bot, uid, text, reply_markup=kb)
            else:
                await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except BadRequest:
            pass
        return
    elif action == "ann":
        db.set_field(uid, "notify_announce", 0 if user.get("notify_announce", 1) else 1)
        await ack(q)
    elif action == "week":
        db.set_field(uid, "weekly", 0 if user.get("weekly", 1) else 1)
        await ack(q)
    elif action == "woff":  # кнопка под итогом недели
        db.set_field(uid, "weekly", 0)
        await ack(q, "Итог недели выключен")
        await q.edit_message_reply_markup(InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Настройки", callback_data="set:open")]]))
        return
    elif action == "back":
        await ack(q)
    elif action == "conn":
        await ack(q)
        ctx.user_data["await_token"] = True
        await send(ctx.bot, uid, CONNECT_HELP)
        return
    elif action == "disc":
        await ack(q)
        await q.message.reply_text("Точно отключить Canvas? Токен и данные об оценках будут удалены.",
                                   reply_markup=InlineKeyboardMarkup([[
                                       InlineKeyboardButton("Да, отключить", callback_data="set:discyes"),
                                       InlineKeyboardButton("Отмена", callback_data="set:open")]]))
        return
    elif action == "discyes":
        await ack(q, "Canvas отключён")
        db.forget(uid)
        for k in ("history", "hw", "_tok"):
            ctx.user_data.pop(k, None)
    elif action == "ai":
        await ack(q)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Да, преподаватель разрешил", callback_data="ai:on")],
                                   [InlineKeyboardButton("Отмена", callback_data="ai:cancel")]])
        await send(ctx.bot, uid, AI_CONFIRM, reply_markup=kb)
        return
    elif action == "open":
        await ack(q)
        text, kb = settings_view(db.get(uid))
        await send(ctx.bot, uid, text, reply_markup=kb)
        return
    text, kb = settings_view(db.get(uid))
    try:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except BadRequest:
        pass


@guard(need_canvas=False)
async def cmd_morning(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    arg = (ctx.args or [""])[0].lower()
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", arg)
    if arg in ("off", "выкл", "0"):
        db.set_field(update.effective_user.id, "morning", "")
        await update.message.reply_text("Утренний план выключен. Включить: /morning 08:00")
    elif m and int(m[1]) < 24 and int(m[2]) < 60:
        t = f"{int(m[1]):02d}:{m[2]}"
        db.set_field(update.effective_user.id, "morning", t)
        await update.message.reply_text(f"Утренний план будет приходить в {t} (время Алматы).")
    else:
        await update.message.reply_text("Формат: /morning 07:30 или /morning off")


# ---------------------------------------------------------------- админ

@guard(need_canvas=False)
async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    users = db.all_users()
    today = datetime.now(TZ).date().isoformat()
    connected = [u for u in users if u.get("canvas_token") and u.get("token_ok")]
    ai_today = sum(u.get("ai_count") or 0 for u in users if u.get("ai_day") == today)
    top = sorted(users, key=lambda u: u.get("ai_total") or 0, reverse=True)[:10]
    lines = [f"<b>Статистика</b>\nВсего пользователей: {len(users)}\nПодключили Canvas: {len(connected)}\n"
             f"Вопросов к ИИ сегодня: {ai_today} (лимит {DAILY_AI_LIMIT or '∞'}/чел.)\n", "<b>Самые активные (всего вопросов):</b>"]
    lines += [f"• <code>{u['tg_id']}</code> @{esc(u.get('tg_name'))} {esc(u.get('canvas_name') or '')} — {u.get('ai_total') or 0}"
              + (" ⛔" if u.get("blocked") else "") for u in top]
    last = backup.last_time()
    lines.append(f"\nПоследняя копия базы: {fmt_when(last) if last else 'ещё нет'}")
    lines.append("\n/block ID — заблокировать, /unblock ID — разблокировать\n/ideas — идеи студентов, /reply ID текст — ответить")
    await send(ctx.bot, update.effective_chat.id, "\n".join(lines))


@guard(need_canvas=False)
async def cmd_block(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    if not ctx.args or not ctx.args[0].isdigit():
        await update.message.reply_text("Формат: /block 123456789")
        return
    val = 1 if update.message.text.startswith("/block") else 0
    if not db.get(int(ctx.args[0])):  # у знакомого пользователя не затираем ник
        db.ensure(int(ctx.args[0]), "")
    db.set_field(int(ctx.args[0]), "blocked", val)
    await update.message.reply_text("Заблокирован." if val else "Разблокирован.")


@guard
async def cmd_today(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await typing(ctx, update.effective_chat.id)
    await send(ctx.bot, update.effective_chat.id, exams_banner(ctx.user_data["_user"].get("group_no")) + await today_text(T(ctx)))


@guard
async def cmd_deadlines(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await typing(ctx, update.effective_chat.id)
    days = 14
    if ctx.args and ctx.args[0].isdigit():
        days = max(1, min(90, int(ctx.args[0])))
    await send(ctx.bot, update.effective_chat.id, await deadlines_text(T(ctx), days))


@guard
async def cmd_grades(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await typing(ctx, update.effective_chat.id)
    await send(ctx.bot, update.effective_chat.id, await grades_text(T(ctx), db.get_json(ctx.user_data["_user"], "credits")),
               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎯 Сколько нужно на A/B/C", callback_data="need:list")]]))


@guard
async def cmd_analyze(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await ai_slot(update, _analyze(update, ctx))


async def _analyze(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat.id
    if not await ai_allowed(update, ctx):
        return
    await update.message.reply_text("🧠 Собираю данные из Canvas и анализирую, ~1 минута…")
    await typing(ctx, chat)
    now = datetime.now(TZ)
    cs, subs = await all_graded(T(ctx))
    items = await canvas.planner(T(ctx), now - timedelta(days=14), now + timedelta(days=14))
    dump = [f"Сегодня {now:%d.%m.%Y} ({WEEKDAYS[now.weekday()]}).", "", "КУРСЫ (текущий итог):"]
    rows, gpa, _ = gpa_rows(cs, db.get_json(ctx.user_data["_user"], "credits"))
    dump += [f"- {c.get('name')}: {course_score(c)}" + (f" → {r['letter']} ({r['points']:.2f})" if r.get("letter") else "")
             for c, r in zip(cs, rows)]
    if gpa is not None:
        dump.append(f"Прогноз GPA по текущим процентам: {gpa:.2f} из 4.00")
    att = [s for s in subs if ATT_RE.search((s.get("assignment") or {}).get("name", ""))]
    if att:
        dump += ["", "ПОСЕЩАЕМОСТЬ (Roll Call):"]
        dump += [f"- {s.get('course_name')}: {fmt_score(s.get('score'), (s.get('assignment') or {}).get('points_possible'))}" for s in att]
    dump += ["", "ОЦЕНЁННЫЕ РАБОТЫ (последние 40):"]
    for s in subs[:40]:
        a = s.get("assignment") or {}
        dump.append(f"- {s.get('course_name')} | {a.get('name')} | {fmt_score(s.get('score'), a.get('points_possible'))}"
                    f" | оценено {(s.get('graded_at') or '')[:10]}{' | опоздание' if s.get('late') else ''}")
    dump += ["", "ЗАДАНИЯ ±14 ДНЕЙ:"]
    for it in items:
        p = it.get("plannable") or {}
        sub = it.get("submissions") or {}
        st = ("оценено" if sub.get("graded") else "сдано" if sub.get("submitted") else
              "НЕ СДАНО/просрочено" if sub.get("missing") else "не сдано") if isinstance(sub, dict) else "-"
        dump.append(f"- {it.get('context_name')} | {it.get('plannable_type')} | {p.get('title')} | срок "
                    f"{fmt_when(canvas.parse_dt(p.get('due_at') or it.get('plannable_date')))} | {st}"
                    f"{' | ' + format(p['points_possible'], 'g') + ' б.' if p.get('points_possible') else ''}")
    answer = await tutor.analyze("\n".join(dump))
    db.ai_inc(update.effective_user.id, datetime.now(TZ).date().isoformat())
    await send(ctx.bot, chat, answer)


@guard
async def cmd_gpa(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await typing(ctx, update.effective_chat.id)
    await send(ctx.bot, update.effective_chat.id, await gpa_text(T(ctx), db.get_json(ctx.user_data["_user"], "credits")),
               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎯 Сколько нужно на A/B/C", callback_data="need:list")]]))


@guard
async def cmd_attendance(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await typing(ctx, update.effective_chat.id)
    await send(ctx.bot, update.effective_chat.id, await attendance_text(T(ctx)))


@guard
async def cmd_credits(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/credits — показать; /credits КОД 5 — задать; /credits КОД 0 — не учитывать; /credits reset — сбросить."""
    uid = update.effective_user.id
    credits = db.get_json(ctx.user_data["_user"], "credits")
    cs = await canvas.courses(T(ctx))
    keys = {course_key(c).lower(): course_key(c) for c in cs}
    args = ctx.args or []
    if args and args[0].lower() == "reset":
        db.set_json(uid, "credits", {})
        await update.message.reply_text("Ваши кредиты сброшены: снова считаю по учебному плану.")
        return
    if len(args) >= 2:
        code, val = " ".join(args[:-1]), args[-1].replace(",", ".")
        key = keys.get(code.lower()) or next((k for low, k in keys.items() if code.lower() in low), None)
        try:
            num = float(val)
        except ValueError:
            num = None
        if not key or num is None or not 0 <= num < 1000:  # заодно отсекает nan и inf
            await update.message.reply_text("Формат: /credits КОД_КУРСА 5 (коды — в списке /credits)")
            return
        credits[key] = num
        db.set_json(uid, "credits", credits)
    lines = ["<b>Кредиты курсов</b> (для расчёта GPA)"]
    for c in cs:
        k = course_key(c)
        v = credits.get(k)
        if v is not None:
            val = f"{v:g} (ваше)"
        elif plan_credits(c) is not None:
            val = f"{plan_credits(c):g} (по учебному плану)"
        else:
            val = "не задано"
        lines.append(f"• <code>{esc(k)}</code> — {esc(c.get('name'))}: <b>{val}</b>")
    lines.append("\nЗадать: <code>/credits КОД 5</code> · не учитывать курс: <code>/credits КОД 0</code> · сбросить: <code>/credits reset</code>")
    if credits:
        lines.append("<i>Курсы с 0 кредитов в GPA не входят.</i>")
    await send(ctx.bot, update.effective_chat.id, "\n".join(lines))


@guard(need_canvas=False)
async def cmd_new(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.pop("history", None)
    ctx.user_data.pop("hw", None)
    await update.message.reply_text("Начали с чистого листа. Выберите задание через /hw или просто задайте вопрос.")


@guard
async def cmd_hw(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await typing(ctx, update.effective_chat.id)
    now = datetime.now(TZ)
    items = await canvas.planner(T(ctx), now - timedelta(days=OVERDUE_DAYS), now + timedelta(days=21))
    overdue, upcoming = [], []
    for it in items:
        aid = hw_aid(it)
        if not aid:
            continue
        p = it.get("plannable") or {}
        when = canvas.parse_dt(p.get("due_at") or it.get("plannable_date"))
        past = bool(when and when < now)
        if past and when < now - timedelta(days=OVERDUE_DAYS):
            continue
        if past and not is_done(it):
            overdue.append((when, f"❗ {fmt_when(when)} · {p.get('title', '')}", it, aid))
        else:
            upcoming.append((when or now, f"{'✅ ' if is_done(it) else ''}{fmt_when(when)} · {p.get('title', '')}", it, aid))
    overdue.sort(key=lambda x: x[0])
    upcoming.sort(key=lambda x: x[0])
    shown = overdue[-15:]
    rows = [[InlineKeyboardButton(label[:60], callback_data=f"hw:{it['course_id']}:{aid}")]
            for _, label, it, aid in shown + upcoming[:29 - len(shown)]]
    rows.append([InlineKeyboardButton(f"📂 Просроченные больше {OVERDUE_DAYS} дн.", callback_data="hwold")])
    rows.append([InlineKeyboardButton("📚 Все задания по предмету", callback_data="hwc:list")])
    head = "Выберите задание:" if len(rows) > 2 else "Заданий на ближайшие 3 недели нет. Можно просто задать вопрос текстом."
    if overdue:
        head = f"❗ Просрочено и не сдано за последние {OVERDUE_DAYS} дн.: {len(overdue)}, они сверху.\n\nВыберите задание:"
    await update.effective_message.reply_text(head, reply_markup=InlineKeyboardMarkup(rows))


def assignment_label(a: dict, now: datetime) -> tuple[int, str]:
    """(порядок, подпись кнопки) для задания из списка курса."""
    sub = a.get("submission") or {}
    due = canvas.parse_dt(a.get("due_at"))
    done = bool(sub.get("submitted_at") or sub.get("workflow_state") == "graded" or sub.get("excused"))
    name = a.get("name") or "без названия"
    if done:
        mark = "✅ "
    elif due and due < now:
        mark = "❗ "
    else:
        mark = ""
    when = fmt_when(local(due)) if due else "без срока"
    order = 0 if (due and due >= now) else (1 if not due else 2)
    return order, f"{mark}{when} · {name}"


@guard
async def on_hw_course(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """«📚 Все задания по предмету»: полный список заданий курса, включая задания без срока и дальние."""
    q = update.callback_query
    await ack(q)
    val = q.data.split(":")[1]
    tok = T(ctx)
    if val == "list":
        await q.message.reply_text("📚 Задания какого предмета показать?", reply_markup=await courses_picker(tok, "hwc"))
        return
    cid = int(val)
    items = [a for a in await canvas.course_assignments(tok, cid) if a.get("published", True)]
    if not items:
        await q.message.reply_text("В этом курсе нет опубликованных заданий.")
        return
    now = datetime.now(TZ)
    labeled = []
    for a in items:
        order, label = assignment_label(a, now)
        due = canvas.parse_dt(a.get("due_at"))
        # сначала ближайшие будущие, потом без срока, потом прошедшие (свежие сверху)
        key = (order, (due.timestamp() if due else 0) * (-1 if order == 2 else 1))
        labeled.append((key, label, a))
    labeled.sort(key=lambda x: x[0])
    rows = [[InlineKeyboardButton(label[:60], callback_data=f"hw:{cid}:{a['id']}")] for _, label, a in labeled[:40]]
    more = f"\nПоказаны первые 40 из {len(labeled)}." if len(labeled) > 40 else ""
    await q.message.reply_text(f"📚 Все задания курса ({len(labeled)}): сначала ближайшие, потом без срока, потом прошедшие. "
                               f"✅ сдано, ❗ просрочено.{more}", reply_markup=InlineKeyboardMarkup(rows))


def hw_aid(it: dict):
    """ID задания для /hw (у тестов и обсуждений — связанное задание) или None."""
    if it.get("plannable_type") not in ("assignment", "quiz", "discussion_topic") or not it.get("course_id"):
        return None
    p = it.get("plannable") or {}
    return it.get("plannable_id") if it.get("plannable_type") == "assignment" else p.get("assignment_id")


@guard
async def on_hw_old(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Кнопка «📂 Просроченные»: несданные задания, просроченные больше чем на OVERDUE_DAYS (до 120 дней назад)."""
    q = update.callback_query
    await ack(q)
    now = datetime.now(TZ)
    items = await canvas.planner(T(ctx), now - timedelta(days=120), now - timedelta(days=OVERDUE_DAYS))
    old = []
    for it in items:
        aid = hw_aid(it)
        if not aid or is_done(it):
            continue
        p = it.get("plannable") or {}
        when = canvas.parse_dt(p.get("due_at") or it.get("plannable_date"))
        if when and when < now - timedelta(days=OVERDUE_DAYS):
            old.append((when, f"❗ {fmt_when(when)} · {p.get('title', '')}", it, aid))
    old.sort(key=lambda x: x[0], reverse=True)
    if not old:
        await q.message.reply_text(f"Несданных заданий, просроченных больше чем на {OVERDUE_DAYS} дней, нет 👍")
        return
    rows = [[InlineKeyboardButton(label[:60], callback_data=f"hw:{it['course_id']}:{aid}")] for _, label, it, aid in old[:30]]
    await q.message.reply_text(f"📂 Просрочено больше чем на {OVERDUE_DAYS} дней и не сдано: {len(old)}.\n"
                               "Можно открыть задание и разобрать его с репетитором. "
                               "Принимает ли преподаватель сдачу с опозданием, смотрите в Canvas.",
                               reply_markup=InlineKeyboardMarkup(rows))


HW_ACTIONS = {
    "explain": ("🔍 Разбор задания", "Разбери это задание: что именно требуется, критерии оценки, на что обратить внимание, типичные ошибки."),
    "plan": ("🗺 План", "Составь пошаговый план выполнения этого задания с примерным временем на каждый шаг, учитывая срок сдачи."),
    "theory": ("📖 Объясни тему", "Объясни теорию и методы, которые нужны для этого задания, с примером на похожей (но другой) задаче."),
    "check": ("✅ Проверить решение", None),
}


def hw_keyboard(cid: int, aid: int, can_submit: bool = False) -> InlineKeyboardMarkup:
    b = [InlineKeyboardButton(v[0], callback_data=f"act:{k}:{cid}:{aid}") for k, v in HW_ACTIONS.items()]
    rows = [b[:2], b[2:]]
    if can_submit:
        rows.append([InlineKeyboardButton("📤 Сдать файл в Canvas", callback_data=f"sub:start:{cid}:{aid}")])
    return InlineKeyboardMarkup(rows)


async def open_hw(ctx: ContextTypes.DEFAULT_TYPE, cid: int, aid: int) -> tuple[str, InlineKeyboardMarkup]:
    """Делает задание текущим (разговор с репетитором начинается заново). Возвращает карточку и кнопки."""
    a = await canvas.assignment(T(ctx), cid, aid)
    course = next((c for c in await canvas.courses(T(ctx)) if c["id"] == cid), {})
    desc = canvas.html_to_text(a.get("description"))
    due = canvas.parse_dt(a.get("due_at"))
    ctx_lines = [
        f"Курс: {course.get('name', cid)}",
        f"Задание: {a.get('name')}",
        f"Срок: {fmt_when(due)} (сейчас {datetime.now(TZ):%d.%m %H:%M})",
        f"Баллы: {a.get('points_possible')}",
        f"Формат сдачи: {', '.join(a.get('submission_types') or [])}",
    ]
    if a.get("allowed_extensions"):
        ctx_lines.append(f"Допустимые файлы: {', '.join(a['allowed_extensions'])}")
    rubric = a.get("rubric") or []
    if rubric:
        ctx_lines.append("Критерии (рубрика):")
        ctx_lines += [f"- {r.get('description')}: {r.get('points')} б. {r.get('long_description') or ''}".strip() for r in rubric]
    is_test = bool(a.get("is_quiz_assignment") or a.get("quiz_id") or "online_quiz" in (a.get("submission_types") or [])
                   or re.search(r"exam|midterm|quiz|экзам|тест|контрольн|рубежн|емтихан|аралық бақылау", a.get("name") or "", re.I))
    closed = bool(due and due < datetime.now(UTC) and (a.get("lock_at") is None or canvas.parse_dt(a["lock_at"]) < datetime.now(UTC)))
    if is_test and not closed:
        ctx_lines.append("ВНИМАНИЕ: это тест/экзам/контрольная, и он ещё открыт. Ответы на его вопросы не давай и конкретные вопросы не решай — "
                         "только общее объяснение тем и как готовиться.")
    elif is_test:
        ctx_lines.append("Это тест/экзам, срок уже прошёл: можно разбирать вопросы и ошибки студента для работы над ошибками.")
    ctx_lines.append("Описание:\n" + (desc[:15000] or "(описание пустое — возможно, задание в приложенном файле)"))
    ctx.user_data["hw"] = {"title": a.get("name"), "context": "\n".join(ctx_lines), "url": a.get("html_url"),
                           "test_open": bool(is_test and not closed), "cid": cid, "aid": aid,
                           "course": course.get("name", "")}
    can_submit = "online_upload" in (a.get("submission_types") or []) and not is_test and not a.get("locked_for_user")
    ctx.user_data["history"] = []

    preview = desc[:1200] + ("…" if len(desc) > 1200 else "")
    text = (f"<b>📝 {esc(a.get('name'))}</b>\n<i>{esc(course.get('name', ''))}</i>\n"
            f"Срок: <b>{esc(fmt_when(due))}</b> · {fmt_score(a.get('points_possible') or None, None)} б.\n\n"
            f"{esc(preview) or '<i>Описание пустое — задание, скорее всего, в файле. Пришлите его сюда фото или PDF.</i>'}\n\n"
            + ("🔒 <b>Это открытый тест/экзам.</b> С ответами на его вопросы не помогу, но объясню темы и помогу подготовиться.\n\n"
               if is_test and not closed else "")
            + "Что делаем? Можно и просто написать вопрос.")
    return text, hw_keyboard(cid, aid, can_submit)


async def select_hw(ctx: ContextTypes.DEFAULT_TYPE, ids: list[str]) -> dict:
    """Задание, под карточкой которого нажали кнопку: выше в чате может быть карточка другого задания."""
    for k in ("await_submit", "await_files", "await_idea"):
        ctx.user_data.pop(k, None)
    hw = ctx.user_data.get("hw") or {}
    if ids and [hw.get("cid"), hw.get("aid")] != [int(x) for x in ids]:
        await open_hw(ctx, int(ids[0]), int(ids[1]))
        hw = ctx.user_data["hw"]
    return hw


@guard
async def on_hw(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    _, cid, aid = q.data.split(":")
    text, kb = await open_hw(ctx, int(cid), int(aid))
    for k in ("await_submit", "await_files", "await_idea"):
        ctx.user_data.pop(k, None)
    await send(ctx.bot, update.effective_chat.id, text, reply_markup=kb)


@guard
async def on_action(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    key, *ids = q.data.split(":")[1:]
    if not await select_hw(ctx, ids):
        await q.message.reply_text("Сначала выберите задание: /hw")
        return
    if key == "check":
        await q.message.reply_text("Пришлите своё решение: текстом, фото или PDF. Я проверю по условию и критериям.")
        return
    await ask_tutor(update, ctx, [{"type": "text", "text": HW_ACTIONS[key][1]}])


async def ai_allowed(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    if is_admin(update) or not DAILY_AI_LIMIT:
        return True
    user = db.get(update.effective_user.id)
    if db.ai_used_today(user, datetime.now(TZ).date().isoformat()) < DAILY_AI_LIMIT:
        return True
    await ctx.bot.send_message(update.effective_chat.id,
                               f"На сегодня лимит вопросов к ИИ исчерпан ({DAILY_AI_LIMIT} в день). Завтра лимит обновится. "
                               "Дедлайны, оценки, GPA и уведомления работают без ограничений.")
    return False


async def ai_slot(update: Update, job) -> None:
    """Запрос к ИИ: один на человека и не больше AI_PARALLEL на весь бот."""
    uid = update.effective_user.id
    if uid in _ai_busy:
        job.close()
        await update.effective_message.reply_text("⏳ Ещё отвечаю на прошлый вопрос, подождите немного.")
        return
    _ai_busy.add(uid)
    try:
        async with ai_sem():
            await job
    finally:
        _ai_busy.discard(uid)


async def ask_tutor(update: Update, ctx: ContextTypes.DEFAULT_TYPE, content: list[dict]):
    await ai_slot(update, _ask_tutor(update, ctx, content))


async def _ask_tutor(update: Update, ctx: ContextTypes.DEFAULT_TYPE, content: list[dict]):
    chat = update.effective_chat.id
    if not await ai_allowed(update, ctx):
        return
    for b in content:
        if b.get("type") == "text" and len(b["text"]) > MAX_TEXT_FOR_AI and not b["text"].startswith("Файл "):
            b["text"] = b["text"][:MAX_TEXT_FOR_AI] + "\n[сообщение обрезано]"
    history: list = ctx.user_data.setdefault("history", [])
    history.append({"role": "user", "content": content})
    await typing(ctx, chat)
    hw = ctx.user_data.get("hw") or {}
    try:
        answer = await tutor.tutor(history, hw.get("context", ""),
                                   ai_allowed=bool(ai_mode_left(db.get(update.effective_user.id))) and not hw.get("test_open"))
    except Exception:
        history.pop()
        raise
    history.append({"role": "assistant", "content": answer})
    db.ai_inc(update.effective_user.id, datetime.now(TZ).date().isoformat())
    # в памяти держим только последние сообщения; картинки из старых сообщений убираем
    del history[:-MAX_HISTORY]
    while history and history[0]["role"] != "user":
        history.pop(0)
    for m in history[:-2]:
        if isinstance(m["content"], list):
            m["content"] = [b if b.get("type") == "text" else {"type": "text", "text": "[файл, присланный ранее]"}
                            for b in m["content"]]
    await send(ctx.bot, chat, answer)


# ---------------------------------------------------------------- идеи от студентов
IDEA_ASK = ("💡 <b>Что добавить в бота?</b>\n\nНапишите идею одним сообщением: новая функция, что неудобно, что сломалось. "
            "Её прочитает автор бота.")


@guard(need_canvas=False)
async def cmd_idea(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = " ".join(ctx.args or []).strip()
    if text:
        await save_idea(update, ctx, text)
        return
    ctx.user_data["await_idea"] = True
    await send(ctx.bot, update.effective_chat.id, IDEA_ASK,
               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Отмена", callback_data="idea:cancel")]]))


@guard(need_canvas=False)
async def on_idea_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await ack(q)
    ctx.user_data.pop("await_idea", None)
    ctx.user_data.pop("await_files", None)
    await q.edit_message_text("Хорошо, отменил. Если появится идея, нажмите «💡 Предложить идею».")


async def save_idea(update: Update, ctx: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    ctx.user_data.pop("await_idea", None)
    u = update.effective_user
    if db.ideas_today(u.id) >= IDEAS_PER_DAY and u.id not in ADMINS:
        await update.effective_message.reply_text(f"Сегодня вы уже прислали {IDEAS_PER_DAY} идей, спасибо! Остальные можно завтра.")
        return
    idea_id = db.add_idea(u.id, text[:3000])
    user = db.get(u.id) or {}
    who = f"@{u.username}" if u.username else esc(u.full_name)
    canvas_name = f" ({esc(user['canvas_name'])})" if user.get("canvas_name") else ""
    group = f", {user['group_no']}-я группа" if user.get("group_no") else ""
    msg = (f"💡 <b>Идея #{idea_id}</b> от {who}{canvas_name}{group}\n\n{esc(text[:3000])}\n\n"
           f"<i>Ответить: /reply {u.id} текст</i>")
    for admin in ADMINS:
        try:
            await send(ctx.bot, admin, msg)
        except Exception:
            log.exception("Не удалось отправить идею админу %s", admin)
    await update.effective_message.reply_text("Спасибо! Идею получил и передал автору бота 🙌", reply_markup=MENU)


async def cmd_ideas(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    ideas = db.last_ideas(20)
    if not ideas:
        await update.message.reply_text("Идей пока нет.")
        return
    lines = ["<b>💡 Последние идеи</b>"]
    for i in ideas:
        who = "@" + esc(i["tg_name"]) if i.get("tg_name") else str(i["tg_id"])
        lines.append(f"\n<b>#{i['id']}</b> {esc(i['created_at'][:16])} {who} (<code>{i['tg_id']}</code>)\n{esc(i['text'][:500])}")
    await send(ctx.bot, update.effective_chat.id, "\n".join(lines))


async def cmd_reply(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Админ отвечает студенту: /reply ID текст."""
    if not is_admin(update):
        return
    if len(ctx.args or []) < 2 or not ctx.args[0].isdigit():
        await update.message.reply_text("Формат: /reply ID текст")
        return
    text = " ".join(ctx.args[1:])
    try:
        await send(ctx.bot, int(ctx.args[0]), "✉️ <b>Ответ от автора бота</b>\n\n" + esc(text))
        await update.message.reply_text("Отправлено.")
    except Exception as e:
        await update.message.reply_text(f"Не удалось отправить: {e}")


@guard(need_canvas=False)
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    t = update.message.text.strip()
    m = re.search(canvas.TOKEN_RE, t)
    if m:  # раньше всего остального: токен не должен уйти в идеи, поиск файлов или ИИ
        for k in ("await_idea", "await_files"):
            ctx.user_data.pop(k, None)
        await try_connect(update, ctx, m.group(0))
        return
    if t == BTN_FILES:
        ctx.user_data.pop("await_idea", None)
        await cmd_files(update, ctx, nested=True)
        return
    if ctx.user_data.get("await_files") and t not in MENU_BUTTONS and ctx.user_data.get("_tok"):
        await files_search(update, ctx, t)
        return
    if t == BTN_TEACH:
        ctx.user_data.pop("await_idea", None)
        await cmd_teachers(update, ctx, nested=True)
        return
    if t == BTN_IDEA:
        ctx.args = []
        await cmd_idea(update, ctx, nested=True)
        return
    if ctx.user_data.get("await_idea") and t not in MENU_BUTTONS:
        await save_idea(update, ctx, t)
        return
    ctx.user_data.pop("await_idea", None)
    ctx.user_data.pop("await_files", None)
    if t in MENU_BUTTONS:
        ctx.user_data.pop("await_submit", None)
    if not ctx.user_data.get("_tok"):
        if ctx.user_data.get("await_token") and len(t) > 30 and " " not in t:
            await try_connect(update, ctx, t)
            return
        ctx.user_data["await_token"] = True
        await send(ctx.bot, update.effective_chat.id, "Сначала подключите свой Canvas.\n\n" + CONNECT_HELP)
        return
    routes = {BTN_TODAY: cmd_today, BTN_DL: cmd_deadlines, BTN_GRADES: cmd_grades, BTN_HW: cmd_hw, BTN_AN: cmd_analyze,
              BTN_GPA: cmd_gpa, BTN_ATT: cmd_attendance, BTN_SET: cmd_settings,
              BTN_EX: cmd_exams, BTN_CAL: cmd_calendar}
    if t in routes:
        ctx.args = []
        await routes[t](update, ctx, nested=True)
        return
    await ask_tutor(update, ctx, [{"type": "text", "text": t}])


async def whole_album(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> list:
    """Сообщения альбома по порядку. Telegram присылает их по одному: первое ждёт остальные, для остальных — пустой список."""
    m = update.message
    if not m.media_group_id:
        return [m]
    albums = ctx.user_data.setdefault("albums", {})
    if m.media_group_id in albums:
        albums[m.media_group_id].append(m)
        return []
    album = albums[m.media_group_id] = [m]
    try:
        size = 0
        while size != len(album):
            size = len(album)
            await asyncio.sleep(ALBUM_WAIT)
    finally:
        albums.pop(m.media_group_id, None)
    return sorted(album, key=lambda x: x.message_id)


async def file_for_ai(m) -> dict | None:
    """Фото или файл из сообщения в формате Claude. None — не подошёл, студенту уже ответили почему."""
    if m.photo:
        f = await m.photo[-1].get_file()
        data = bytes(await f.download_as_bytearray())
        return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(data).decode()}}
    doc = m.document
    if (doc.file_size or 0) > MAX_FILE_FOR_AI:
        await m.reply_text("Файл больше 10 МБ — для разбора пришлите поменьше (например, нужные страницы).")
        return None
    name = (doc.file_name or "").lower()
    if (doc.mime_type or "").startswith("image/") and doc.mime_type not in AI_IMAGES:
        await m.reply_text("Такой формат картинки не открою. Пришлите её как фото или в JPEG/PNG.")
        return None
    f = await doc.get_file()
    data = bytes(await f.download_as_bytearray())
    if name.endswith(".pdf") or doc.mime_type == "application/pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                               "data": base64.b64encode(data).decode()}}
    if (doc.mime_type or "").startswith("image/"):
        return {"type": "image", "source": {"type": "base64", "media_type": doc.mime_type,
                                            "data": base64.b64encode(data).decode()}}
    try:
        txt = data.decode("utf-8")
    except UnicodeDecodeError:
        await m.reply_text("Понимаю PDF, фото и текстовые файлы (код, .txt, .md). Word пока сохраните в PDF.")
        return None
    return {"type": "text", "text": f"Файл {doc.file_name}:\n{txt[:60000]}"}


@guard
async def on_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if ctx.user_data.get("await_submit"):
        await take_submission_file(update, ctx)
        return
    album = await whole_album(update, ctx)  # весь альбом — один вопрос к ИИ и одна единица дневного лимита
    if not album:
        return
    if sum((m.photo[-1] if m.photo else m.document).file_size or 0 for m in album) > MAX_ALBUM_FOR_AI and len(album) > 1:
        await update.message.reply_text("Вместе эти файлы больше 20 МБ. Пришлите их частями.")
        return
    blocks = [b for b in [await file_for_ai(m) for m in album] if b]
    if not blocks:
        return
    caption = "\n".join(m.caption.strip() for m in album if m.caption) or "Вот моё решение / материал. Проверь и прокомментируй."
    await ask_tutor(update, ctx, [*blocks, {"type": "text", "text": caption}])


# ================================================================ запуск

async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("today", "Что сегодня"),
        BotCommand("deadlines", "Дедлайны на 2 недели"),
        BotCommand("grades", "Оценки"),
        BotCommand("gpa", "GPA"),
        BotCommand("need", "Сколько нужно набрать на A/B/C"),
        BotCommand("attendance", "Посещаемость"),
        BotCommand("credits", "Кредиты курсов для GPA"),
        BotCommand("hw", "Помощь с заданием"),
        BotCommand("exams", "Расписание экзаменов"),
        BotCommand("calendar", "Академический календарь"),
        BotCommand("files", "Материалы курса"),
        BotCommand("teachers", "Преподаватели и их почты"),
        BotCommand("idea", "Предложить идею для бота"),
        BotCommand("analyze", "Анализ учёбы"),
        BotCommand("new", "Новый разговор"),
        BotCommand("settings", "Утренний план и уведомления"),
        BotCommand("connect", "Подключить Canvas"),
        BotCommand("disconnect", "Отключить Canvas и удалить данные"),
        BotCommand("privacy", "Какие данные хранит бот"),
        BotCommand("help", "Помощь"),
    ])
    try:  # текст, который видят до нажатия Start, и в профиле бота
        await app.bot.set_my_description(
            "Помощник по учёбе в Canvas: дедлайны, оценки, GPA, посещаемость, расписание экзаменов "
            "и уведомления о новых оценках.\n\n💬 Боту можно просто писать вопросы по учёбе — он объяснит тему, "
            "решит задачу, поможет с кодом и проверит решение.")
        await app.bot.set_my_short_description("Дедлайны, оценки, GPA и экзамены из Canvas. Просто напишите вопрос — отвечу 💬")
    except Exception as e:
        log.warning("Описание бота не обновлено: %s", e)
    log.info("Пользователей с подключённым Canvas: %s", len(db.all_connected()))
    app.bot_data["bg"] = [asyncio.create_task(grades_loop(app)), asyncio.create_task(morning_loop(app)),
                          asyncio.create_task(fast_loop(app)), asyncio.create_task(backup_loop(app))]


async def post_stop(app: Application) -> None:
    for t in [*app.bot_data.get("bg", []), *app.bot_data.get("mailing", ())]:
        t.cancel()
    await canvas.close()


def build_app() -> Application:
    app = (Application.builder().token(BOT_TOKEN).concurrent_updates(True)
           .post_init(post_init).post_stop(post_stop).build())
    app.add_handler(CommandHandler(["start", "help", "menu"], cmd_start))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler(["deadlines", "dl"], cmd_deadlines))
    app.add_handler(CommandHandler("grades", cmd_grades))
    app.add_handler(CommandHandler("gpa", cmd_gpa))
    app.add_handler(CommandHandler("need", cmd_need))
    app.add_handler(CallbackQueryHandler(on_need, pattern=r"^need:(\d+|list)$"))
    app.add_handler(CommandHandler(["attendance", "att"], cmd_attendance))
    app.add_handler(CommandHandler("credits", cmd_credits))
    app.add_handler(CommandHandler("hw", cmd_hw))
    app.add_handler(CommandHandler("analyze", cmd_analyze))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CommandHandler("connect", cmd_connect))
    app.add_handler(CommandHandler("disconnect", cmd_disconnect))
    app.add_handler(CommandHandler("settings", cmd_settings))
    if tutor.MODE != "direct":
        app.add_handler(CommandHandler("ai", cmd_ai))
    app.add_handler(CallbackQueryHandler(on_ai, pattern=r"^ai:(on|off|cancel)$"))
    app.add_handler(CommandHandler(["exams", "exam"], cmd_exams))
    app.add_handler(CommandHandler(["calendar", "cal"], cmd_calendar))
    app.add_handler(CommandHandler(["teachers", "teacher"], cmd_teachers))
    app.add_handler(CommandHandler(["files", "materials"], cmd_files))
    app.add_handler(CallbackQueryHandler(on_files, pattern=r"^mat:(list|[cnf]:\d+)$"))
    app.add_handler(CallbackQueryHandler(on_submit, pattern=r"^sub:(start(:\d+:\d+)?|(yes|no)(:\d+)?)$"))
    app.add_handler(CallbackQueryHandler(on_hw_course, pattern=r"^hwc:(list|\d+)$"))
    app.add_handler(CallbackQueryHandler(on_group_teachers, pattern=r"^grpt:(\d|ask)$"))
    app.add_handler(CommandHandler(["idea", "feedback"], cmd_idea))
    app.add_handler(CallbackQueryHandler(on_idea_cancel, pattern=r"^idea:cancel$"))
    app.add_handler(CommandHandler("ideas", cmd_ideas))
    app.add_handler(CommandHandler("reply", cmd_reply))
    app.add_handler(CallbackQueryHandler(on_calendar, pattern=r"^cal:(fall|spring)$"))
    app.add_handler(CallbackQueryHandler(on_group, pattern=r"^grp:(\d|ask)$"))
    app.add_handler(CommandHandler("morning", cmd_morning))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("privacy", cmd_privacy))
    app.add_handler(CommandHandler(["block", "unblock"], cmd_block))
    app.add_handler(CallbackQueryHandler(on_settings, pattern=r"^set:"))
    app.add_handler(CallbackQueryHandler(on_hw, pattern=r"^hw:\d+:\d+$"))
    app.add_handler(CallbackQueryHandler(on_hw_old, pattern=r"^hwold$"))
    app.add_handler(CallbackQueryHandler(on_action, pattern=r"^act:\w+(:\d+:\d+)?$"))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, on_file))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    return app


def main() -> None:
    db.init()
    app = build_app()
    log.info("Бот запущен. Админы: %s, лимит ИИ: %s/день, Canvas: %s", ADMINS or "—", DAILY_AI_LIMIT or "∞", canvas.CANVAS_URL)
    # правки уже отправленных сообщений не запрашиваем: обработчики рассчитаны на новые сообщения
    app.run_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])


if __name__ == "__main__":
    main()
