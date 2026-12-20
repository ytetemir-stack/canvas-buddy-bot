"""Тесты расчёта GPA (gpa.py): шкала Innotech, кредиты из учебного плана, средневзвешенный балл."""

import pytest

import gpa


def course(name: str, pct: float | None, code: str = "", letter: str | None = None) -> dict:
    """Курс в том виде, в каком его отдаёт Canvas API (/courses?include[]=total_scores)."""
    enr = {"type": "student", "computed_current_score": pct}
    if letter is not None:
        enr["computed_current_grade"] = letter
    return {"id": hash(name) % 10_000, "name": name, "course_code": code, "enrollments": [enr]}


@pytest.mark.parametrize(
    ("pct", "letter", "points"),
    [
        (100, "A", 4.0),
        (95, "A", 4.0),
        (94.99, "A-", 3.67),
        (90, "A-", 3.67),
        (85, "B+", 3.33),
        (80, "B", 3.0),
        (75, "B-", 2.67),
        (70, "C+", 2.33),
        (65, "C", 2.0),
        (60, "C-", 1.67),
        (55, "D+", 1.33),
        (50, "D-", 1.0),
        (49.9, "FX", 0.5),
        (30, "FX", 0.5),
        (29.9, "F", 0.0),
        (0, "F", 0.0),
    ],
)
def test_to_letter_innotech_scale(pct, letter, points):
    assert gpa.to_letter(pct) == (letter, points)


def test_to_letter_below_zero_falls_back_to_lowest():
    assert gpa.to_letter(-5) == ("F", 0.0)


def test_pass_threshold_is_d_minus():
    assert gpa.to_letter(gpa.PASS_PCT) == ("D-", 1.0)


def test_scale_from_env(monkeypatch):
    monkeypatch.setenv("GPA_SCALE", "90:A:4,80:B:3,0:F:0")
    assert gpa._scale() == [(90.0, "A", 4.0), (80.0, "B", 3.0), (0.0, "F", 0.0)]


@pytest.mark.parametrize(
    ("c", "credits"),
    [
        ({"course_code": "IFT101", "name": ""}, 6),
        ({"course_code": "IFT 101", "name": ""}, 6),
        ({"course_code": "IFT-101-02", "name": ""}, 6),
        ({"course_code": "", "name": "inn101 History"}, 5),
        ({"course_code": "", "name": "History of Kazakhstan"}, 5),
        ({"course_code": "", "name": "Казахский язык"}, 5),
        ({"course_code": "", "name": "Fundamentals of Programming"}, 6),
        ({"course_code": "", "name": "Operating Systems"}, 6),
        ({"course_code": "XIFT101", "name": ""}, None),  # буквы кода не должны прилипать к чужим
        ({"course_code": "IFT1010", "name": ""}, None),  # и цифры тоже
        ({"course_code": "", "name": "Orientation week"}, None),
    ],
)
def test_plan_credits(c, credits):
    assert gpa.plan_credits(c) == credits


def test_enrollment_picks_student_role():
    c = {"enrollments": [{"type": "TeacherEnrollment", "x": 1}, {"type": "StudentEnrollment", "x": 2}]}
    assert gpa.enrollment(c) == {"type": "StudentEnrollment", "x": 2}
    assert gpa.enrollment({"enrollments": None}) == {}


def test_course_key_fallbacks():
    assert gpa.course_key({"course_code": "IFT101", "name": "x", "id": 1}) == "IFT101"
    assert gpa.course_key({"course_code": "", "name": "Math", "id": 1}) == "Math"
    assert gpa.course_key({"id": 7}) == "7"


def test_gpa_weighted_by_plan_credits():
    cs = [course("History", 96, "INN101"), course("Programming", 81, "IFT101")]  # 5 кр. A, 6 кр. B
    rows, value, has_credits = gpa.gpa_rows(cs, {})
    assert has_credits
    assert [r["letter"] for r in rows] == ["A", "B"]
    assert value == pytest.approx((4.0 * 5 + 3.0 * 6) / 11)


def test_student_credits_override_plan():
    cs = [course("History", 96, "INN101"), course("Programming", 81, "IFT101")]
    _, value, _ = gpa.gpa_rows(cs, {"INN101": 1, "IFT101": 1})
    assert value == pytest.approx(3.5)


def test_without_any_credits_all_courses_weigh_equally():
    cs = [course("Art", 96, "ART1"), course("Music", 66, "MUS1")]
    rows, value, has_credits = gpa.gpa_rows(cs, {})
    assert not has_credits
    assert all(r["credits"] == 1 for r in rows)
    assert value == pytest.approx((4.0 + 2.0) / 2)


def test_unknown_graded_course_gets_typical_credits_and_is_marked():
    cs = [course("History", 96, "INN101"), course("Programming", 90, "IFT101"), course("Elective", 70, "ZZZ999")]
    rows, _, _ = gpa.gpa_rows(cs, {})
    by_name = {r["name"]: r for r in rows}
    assert by_name["Elective"]["guessed"] is True
    assert by_name["Elective"]["credits"] == 6  # медиана из [5, 6]
    assert by_name["History"]["guessed"] is False


def test_non_academic_courses_are_not_counted():
    cs = [course("History", 96, "INN101"), course("Library orientation", 10, "")]
    rows, value, _ = gpa.gpa_rows(cs, {})
    lib = next(r for r in rows if r["name"] == "Library orientation")
    assert lib["credits"] is None and lib["guessed"] is False
    assert value == pytest.approx(4.0)


def test_courses_without_grade_are_skipped():
    cs = [course("History", None, "INN101"), course("Programming", 81, "IFT101")]
    rows, value, _ = gpa.gpa_rows(cs, {})
    assert "letter" not in rows[0]
    assert value == pytest.approx(3.0)


def test_no_grades_at_all_gives_none():
    _, value, _ = gpa.gpa_rows([course("History", None, "INN101")], {})
    assert value is None
    assert gpa.gpa_rows([], {})[1] is None


def test_canvas_letter_wins_over_percent():
    # в курсе настроена буквенная шкала: Canvas говорит B+, хотя процент на A-
    rows, _, _ = gpa.gpa_rows([course("History", 91, "INN101", letter="B+")], {})
    assert (rows[0]["letter"], rows[0]["points"]) == ("B+", 3.33)


def test_canvas_letter_is_case_insensitive():
    rows, _, _ = gpa.gpa_rows([course("History", 70, "INN101", letter="a-")], {})
    assert (rows[0]["letter"], rows[0]["points"]) == ("A-", 3.67)


def test_canvas_letter_with_sign_on_plain_scale(monkeypatch):
    monkeypatch.setattr(gpa, "SCALE", [(90.0, "A", 4.0), (80.0, "B", 3.0), (0.0, "F", 0.0)])
    rows, _, _ = gpa.gpa_rows([course("History", 70, "INN101", letter="B+")], {})
    assert (rows[0]["letter"], rows[0]["points"]) == ("B", 3.0)


def test_unknown_canvas_letter_falls_back_to_percent():
    rows, _, _ = gpa.gpa_rows([course("History", 81, "INN101", letter="Pass")], {})
    assert (rows[0]["letter"], rows[0]["points"]) == ("B", 3.0)


def test_thresholds():
    ok = gpa.gpa_thresholds(3.2)
    assert ok.count("✅") == 2
    low = gpa.gpa_thresholds(2.5)
    assert "✅ Диплом Innotech" in low
    assert "⚠️ Перевод в ASU: нужно 3.0, не хватает 0.50" in low
    assert gpa.gpa_thresholds(1.0).count("⚠️") == 2
