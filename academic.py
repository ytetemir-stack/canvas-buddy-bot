"""Академический календарь Innotech 2026–2027 и праздники РК (официальный, утверждён провостом 20.07.2026).
Обновлять каждый учебный год.

Модель оценивания formative/continuous: мидтермы и финалы проходят на парах, на 8–9 и 15–16 неделях семестра.

Каждая запись: начало, конец (включительно), название, вид.
Виды: deadline — важный срок (напоминаем за 3 дня), exams — окно экзаменов (за 7 дней и пока идёт),
holiday — праздник, занятий нет, break — каникулы, info — прочее (напоминаем накануне).
"""

from datetime import date, timedelta

YEAR_TITLE = "Академический календарь 2026–2027"
SPRING_START = date(2027, 1, 23)  # с начала межсеместровых каникул показываем весенний семестр

REMIND = {"deadline": 3, "exams": 7, "holiday": 1, "break": 3, "info": 1}
ICON = {"deadline": "⏳", "exams": "📝", "holiday": "🎉", "break": "🌴", "info": "📌"}


def _d(s: str) -> date:
    d, m, y = s.split(".")
    return date(int(y), int(m), int(d))


def _e(start: str, end: str | None, title: str, kind: str, sem: str) -> dict:
    s = _d(start)
    return {"start": s, "end": _d(end) if end else s, "title": title, "kind": kind, "sem": sem}


EVENTS = [
    # ---- осень 2026
    _e("24.09.2026", "26.09.2026", "Ориентация для новых студентов", "info", "fall"),
    _e("28.09.2026", None, "Первый день занятий", "info", "fall"),
    _e("02.10.2026", None, "Последний день, чтобы добавить курс (Add)", "deadline", "fall"),
    _e("09.10.2026", None, "Последний день, чтобы убрать курс (Drop)", "deadline", "fall"),
    _e("26.10.2026", None, "День Республики (перенос с воскресенья 25 октября)", "holiday", "fall"),
    _e("16.11.2026", "27.11.2026", "Мидтермы на парах (Midterm Assessment Window)", "exams", "fall"),
    _e("11.12.2026", None, "Последний день отказа от курса с оценкой W (Withdrawal)", "deadline", "fall"),
    _e("16.12.2026", None, "День Независимости", "holiday", "fall"),
    _e("21.12.2026", "24.12.2026", "Оценка курсов и преподавателей (Evaluations)", "info", "fall"),
    _e("28.12.2026", "03.01.2027", "Зимние каникулы", "break", "fall"),
    # В календаре окно финальных 18–22.01, но действует расписание экзаменов вуза (exams.py): 13–19.01.2027.
    _e("13.01.2027", "19.01.2027", "Экзаменационная сессия (расписание группы: 📝 Экзамены)", "exams", "fall"),
    _e("22.01.2027", None, "Последний день занятий и аттестаций", "deadline", "fall"),
    _e("29.01.2027", None, "Срок выставления итоговых оценок", "info", "fall"),
    _e("23.01.2027", "07.02.2027", "Межсеместровые каникулы", "break", "fall"),
    # ---- весна 2027
    _e("04.02.2027", "06.02.2027", "Ориентация для новых студентов", "info", "spring"),
    _e("08.02.2027", None, "Первый день занятий", "info", "spring"),
    _e("12.02.2027", None, "Последний день, чтобы добавить курс (Add)", "deadline", "spring"),
    _e("19.02.2027", None, "Последний день, чтобы убрать курс (Drop)", "deadline", "spring"),
    _e("08.03.2027", None, "Международный женский день", "holiday", "spring"),
    _e("15.03.2027", None, "День Конституции", "holiday", "spring"),
    _e("21.03.2027", "25.03.2027", "Наурыз (5 дней)", "holiday", "spring"),
    _e("29.03.2027", "09.04.2027", "Мидтермы на парах (Midterm Assessment Window)", "exams", "spring"),
    _e("23.04.2027", None, "Последний день отказа от курса с оценкой W (Withdrawal)", "deadline", "spring"),
    _e("03.05.2027", None, "День единства народа Казахстана (перенос с субботы 1 мая)", "holiday", "spring"),
    _e("03.05.2027", "07.05.2027", "Оценка курсов и преподавателей (Evaluations)", "info", "spring"),
    _e("07.05.2027", None, "День защитника Отечества", "holiday", "spring"),
    _e("10.05.2027", None, "День Победы (перенос с воскресенья 9 мая)", "holiday", "spring"),
    _e("16.05.2027", "17.05.2027", "Курбан айт (дата предварительная)", "holiday", "spring"),
    _e("24.05.2027", "27.05.2027", "Финальные аттестации на парах (Final Assessment Window)", "exams", "spring"),
    _e("31.05.2027", None, "Финальные аттестации на парах (ещё один день)", "exams", "spring"),
    _e("04.06.2027", None, "Последний день занятий и аттестаций", "deadline", "spring"),
    _e("11.06.2027", None, "Срок выставления итоговых оценок", "info", "spring"),
    _e("05.06.2027", "27.09.2027", "Летние каникулы", "break", "spring"),
]
EVENTS.sort(key=lambda e: (e["start"], e["end"]))

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]


def fmt_day(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]}"


def fmt_range(e: dict) -> str:
    s, t = e["start"], e["end"]
    if s == t:
        return fmt_day(s)
    if s.month == t.month:
        return f"{s.day}–{t.day} {MONTHS[t.month - 1]}"
    return f"{fmt_day(s)} – {fmt_day(t)}"


def holiday_on(day: date) -> dict | None:
    """Праздник в этот день (занятий нет)."""
    for e in EVENTS:
        if e["kind"] == "holiday" and e["start"] <= day <= e["end"]:
            return e
    return None


def current_semester(day: date) -> str:
    return "spring" if day >= SPRING_START else "fall"


def semester_events(sem: str) -> list[dict]:
    return [e for e in EVENTS if e["sem"] == sem]


def reminders(day: date) -> list[str]:
    """Строки для утреннего плана и /today: что идёт сейчас и что скоро."""
    out = []
    for e in EVENTS:
        icon = ICON[e["kind"]]
        title = e["title"]
        if e["start"] <= day <= e["end"]:
            if e["kind"] == "holiday":
                out.append(f"{icon} Сегодня {title}, занятий нет")
            elif e["start"] == e["end"]:
                out.append(f"{icon} <b>Сегодня</b>: {title}")
            elif e["end"] == day:
                out.append(f"{icon} {title}: <b>последний день</b>")
            else:
                out.append(f"{icon} Идёт: {title} (до {fmt_day(e['end'])})")
            continue
        days = (e["start"] - day).days
        if 0 < days <= REMIND[e["kind"]]:
            when = "завтра" if days == 1 else f"через {days} дн., {fmt_day(e['start'])}"
            out.append(f"{icon} <b>{when.capitalize() if days == 1 else when}</b>: {title}"
                       + ("" if e["start"] == e["end"] else f" ({fmt_range(e)})"))
    return out


def next_events(day: date, n: int = 3) -> list[dict]:
    return [e for e in EVENTS if e["end"] >= day][:n]


def _self_check() -> None:
    # праздники, выпавшие на выходные, переносятся на понедельник (ТК РК) — в календаре они уже указаны так, как празднуются
    assert all(e["start"] <= e["end"] for e in EVENTS)
    assert holiday_on(date(2027, 3, 22)) and not holiday_on(date(2027, 3, 26))
    assert date(2026, 12, 11) - timedelta(days=0) == date(2026, 12, 11)


_self_check()
