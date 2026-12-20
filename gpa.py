"""GPA по оценкам Canvas: шкала Innotech, кредиты из учебного плана, средневзвешенный балл.

Чистая логика без Telegram и сети, чтобы её можно было покрыть тестами (tests/test_gpa.py)."""

import os
import re

# Шкала Innotech из силлабуса (8. Grading policy): буквы с плюсами и минусами.
# GPA = сумма (балл × кредиты) / сумма кредитов. Шкалу можно поменять в .env (GPA_SCALE).
DEFAULT_SCALE = ("95:A:4.0,90:A-:3.67,85:B+:3.33,80:B:3.0,75:B-:2.67,70:C+:2.33,65:C:2.0,"
                 "60:C-:1.67,55:D+:1.33,50:D-:1.0,30:FX:0.5,0:F:0")
PASS_PCT = 50  # меньше 50% за семестр — FX/F (не сдано)
GPA_DIPLOMA = float(os.environ.get("GPA_DIPLOMA", "2.0"))   # минимум для диплома Innotech
GPA_ASU = float(os.environ.get("GPA_ASU", "3.0"))           # минимум для перевода в ASU


def _scale() -> list[tuple[float, str, float]]:
    raw = os.environ.get("GPA_SCALE", "").strip() or DEFAULT_SCALE
    out = []
    for part in raw.split(","):
        lo, letter, pts = part.strip().split(":")
        out.append((float(lo), letter, float(pts)))
    return sorted(out, reverse=True)


SCALE = _scale()


def to_letter(pct: float) -> tuple[str, float]:
    for lo, letter, pts in SCALE:
        if pct >= lo:
            return letter, pts
    return SCALE[-1][1], SCALE[-1][2]


def enrollment(c: dict) -> dict:
    for e in c.get("enrollments") or []:
        if e.get("type") in ("student", "StudentEnrollment"):
            return e
    return {}


def course_key(c: dict) -> str:
    return str(c.get("course_code") or c.get("name") or c.get("id"))


# Кредиты из учебного плана (код курса → кредиты). Дополнить/переопределить: CREDITS_MAP="IFT101:6,MAT210:5" в .env,
# а каждый студент может поправить свои через /credits.
DEFAULT_CREDITS = {
    # 1 курс, 1 семестр
    "INN101": 5, "INN102": 5, "CEE181": 6, "IFT101": 6, "HSE101": 6, "IFT103": 6,
    # 1 курс, 2 семестр (IFT210 / CSE240 — элективы на выбор)
    "IFT166": 6, "COM225": 6, "INN109": 6, "INN111": 6, "INN103": 5, "IFT210": 6, "CSE240": 6,
}
for _pair in re.findall(r"([A-Za-z]+\s*\d+)\s*:\s*(\d+(?:\.\d+)?)", os.environ.get("CREDITS_MAP", "")):
    DEFAULT_CREDITS[re.sub(r"\s+", "", _pair[0]).upper()] = float(_pair[1])


def plan_credits(c: dict) -> float | None:
    """Кредиты курса по учебному плану: ищем код (IFT101, «IFT 101», «IFT-101-02») в коде или названии курса Canvas."""
    hay = f"{c.get('course_code', '')} {c.get('name', '')}".upper()
    for code, cr in DEFAULT_CREDITS.items():
        letters, digits = re.match(r"([A-Z]+)(\d+)", code).groups()
        if re.search(rf"(?<![A-Z]){letters}[\s\-_.]*{digits}(?!\d)", hay):
            return cr
    # в Canvas у части курсов кода нет, только название (часто на английском) — ищем по ключевым словам
    name = f"{c.get('course_code', '')} {c.get('name', '')}".lower()
    for pattern, code in NAME_TO_CODE:
        if re.search(pattern, name) and code in DEFAULT_CREDITS:
            return DEFAULT_CREDITS[code]
    return None


# название курса → код учебного плана (1 курс Innotech)
NAME_TO_CODE = [
    (r"history\s+of\s+kazakhstan|истори[яи]\s+казахстан|қазақстан\s+тарих", "INN101"),
    (r"kazakh\s+lang|казахск|қазақ\s+тілі", "INN102"),
    (r"tech(nology)?,?\s+soci|sustainab|устойчив", "CEE181"),
    (r"fundamentals\s+of\s+(pal|program)|основы\s+программ", "IFT101"),
    (r"\bhse\b|human[\s-]+systems|человеко-машин", "HSE101"),
    (r"operating\s+system|операционн", "IFT103"),
]
# не учебные курсы, которые не входят в GPA
NOT_ACADEMIC = re.compile(r"orientation|ориентац|advising|эдвайз|library|библиотек|sandbox|песочниц", re.I)


def gpa_rows(cs: list[dict], credits: dict) -> tuple[list[dict], float | None, bool]:
    """Строки по курсам и средний GPA. Третий элемент — известны ли кредиты хоть у одного курса.
    Порядок: кредиты студента (/credits) → учебный план → без кредитов (тогда все курсы с равным весом)."""
    known = {course_key(c): credits.get(course_key(c), plan_credits(c)) for c in cs}
    has_credits = any(v for v in known.values())
    guessed = set()
    if has_credits:
        # курс с оценкой, но без найденных кредитов: считаем со средним числом кредитов, а не выкидываем
        vals = sorted(v for v in known.values() if v)
        typical = vals[len(vals) // 2]
        for c in cs:
            k = course_key(c)
            if known[k] is None and not NOT_ACADEMIC.search(c.get("name") or ""):
                known[k] = typical
                guessed.add(k)
    rows = []
    for c in cs:
        e = enrollment(c)
        pct = e.get("computed_current_score")
        key = course_key(c)
        cr = known[key] if has_credits else 1
        row = {"name": c.get("name"), "key": key, "pct": pct, "credits": cr, "guessed": key in guessed}
        if pct is not None:
            row["letter"], row["points"] = to_letter(pct)
            # если в курсе настроена буквенная шкала вуза — верим букве из Canvas
            canvas_letter = str(e.get("computed_current_grade") or "").strip().upper()
            by_letter = {let.upper(): (let, p) for _, let, p in SCALE}
            if canvas_letter not in by_letter:
                canvas_letter = canvas_letter.rstrip("+-")  # A- / B+ при шкале без плюсов и минусов
            if canvas_letter in by_letter:
                row["letter"], row["points"] = by_letter[canvas_letter]
        rows.append(row)
    counted = [r for r in rows if r["pct"] is not None and r["credits"]]
    total = sum(r["credits"] for r in counted)
    gpa = sum(r["points"] * r["credits"] for r in counted) / total if total else None
    return rows, gpa, has_credits


def gpa_thresholds(gpa: float) -> str:
    def line(limit: float, what: str) -> str:
        if gpa >= limit:
            return f"✅ {what}: нужно {limit:.1f}, у вас не ниже"
        return f"⚠️ {what}: нужно {limit:.1f}, не хватает {limit - gpa:.2f}"
    return line(GPA_DIPLOMA, "Диплом Innotech") + "\n" + line(GPA_ASU, "Перевод в ASU")
