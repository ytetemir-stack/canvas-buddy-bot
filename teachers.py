"""Преподаватели и их почты по группам (Innotech, 1 курс, осень 2026–2027).

Кто ведёт предмет у группы — берём из расписания экзаменов (exams.py): там указан принимающий преподаватель.
Почты — от студентов; добавляйте новые в EMAILS. Обновлять каждый семестр.
"""

import exams

# ФИО как в exams.py → почта
EMAILS = {
    "Альберто Фриджерио": "f.alberto@innotech.edu.kz",
    "Сералин Галымбек": "g.seralin@innotech.edu.kz",
    "Белоус Светлана Геннадьевна": "s.belous@innotech.edu.kz",
    "Ахметов Тимур": "t.akhmetov@innotech.edu.kz",
    "Кожабаева Динара Абылайкызы": "d.kozhabayeva@innotech.edu.kz",
    "Ким Венера Габитовна": "k.venera@innotech.edu.kz",
}

# Если у предмета несколько преподавателей на весь поток, а у группы ведёт один из них
# История Казахстана: Белоус ведёт 5–7 группы, Сарсенбаев — 1–4 (со слов студента 5-й группы)
OVERRIDES = {(exams.HIST, g): "Белоус Светлана Геннадьевна" for g in (5, 6, 7)}
OVERRIDES.update({(exams.HIST, g): "Сарсенбаев Акылбек Беделханович" for g in (1, 2, 3, 4)})


def for_group(group: int) -> list[dict]:
    """[{subject, teachers: [(ФИО, почта|None)]}] по предметам группы, без повторов."""
    seen: dict[str, list[str]] = {}
    for subj, teacher, _d, _s, _e, _room, groups in exams.EXAMS:
        if group not in groups:
            continue
        names = [OVERRIDES[(subj, group)]] if (subj, group) in OVERRIDES else [t.strip() for t in teacher.split(",")]
        lst = seen.setdefault(subj, [])
        for n in names:
            if n not in lst:
                lst.append(n)
    return [{"subject": s, "teachers": [(n, EMAILS.get(n)) for n in names]} for s, names in seen.items()]
