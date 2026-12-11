"""Минимальный асинхронный клиент Canvas LMS REST API (личный токен)."""

import os
import re
from datetime import datetime, timezone

import httpx

CANVAS_URL = os.environ.get("CANVAS_URL", "https://innotech-kz.instructure.com").rstrip("/")
TOKEN_RE = r"\b\d{3,6}~[A-Za-z0-9]{40,80}\b"  # так выглядят личные токены Canvas


class CanvasError(RuntimeError):
    pass


class TokenInvalid(CanvasError):
    pass


_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=CANVAS_URL,
            timeout=30,
            follow_redirects=True,
        )
    return _client


async def close() -> None:
    if _client is not None:
        await _client.aclose()


def _next_link(resp: httpx.Response) -> str | None:
    for part in resp.headers.get("link", "").split(","):
        m = re.search(r'<([^>]+)>;\s*rel="next"', part)
        if m:
            return m.group(1)
    return None


async def get(tok: str, path: str, params=None, max_pages: int = 20):
    """GET с обходом пагинации: для списков возвращает все страницы одним списком."""
    url: str | None = path
    out = []
    first = True
    for _ in range(max_pages):
        resp = await client().get(url, params=params if first else None, headers={"Authorization": f"Bearer {tok}"})
        first = False
        if resp.status_code == 401:
            raise TokenInvalid("Canvas не принял ваш токен: возможно, он удалён или истёк. Подключите заново: /connect")
        if resp.status_code == 403:
            raise CanvasError(f"Нет доступа к {path} (403).")
        if resp.status_code == 404:
            raise CanvasError(f"Не найдено: {path} (404).")
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return data
        out.extend(data)
        url = _next_link(resp)
        if not url:
            break
    return out


def parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ данные

async def me(tok: str) -> dict:
    return await get(tok, "/api/v1/users/self")


async def courses(tok: str) -> list[dict]:
    """Активные курсы с итоговыми оценками."""
    data = await get(tok, "/api/v1/courses", {
        "enrollment_state": "active",
        "include[]": ["total_scores", "term"],
        "per_page": 100,
    })
    return [c for c in data if c.get("name") and not c.get("access_restricted_by_date")]


async def planner(tok: str, start: datetime, end: datetime) -> list[dict]:
    """Задания, тесты, обсуждения и события календаря в промежутке (со статусом сдачи)."""
    return await get(tok, "/api/v1/planner/items", {
        "start_date": iso(start), "end_date": iso(end), "per_page": 100,
    })


async def graded_submissions(tok: str, course_id: int) -> list[dict]:
    return await get(tok, f"/api/v1/courses/{course_id}/students/submissions", {
        "student_ids[]": "self",
        "workflow_state": "graded",
        "include[]": ["assignment", "submission_comments"],
        "per_page": 100,
    })


async def attendance_submissions(tok: str, course_id: int, pattern) -> list[dict]:
    """Оценка за задание посещаемости (Roll Call Attendance и похожие) — в т.ч. ещё не выставленная."""
    subs = await get(tok, f"/api/v1/courses/{course_id}/students/submissions", {
        "student_ids[]": "self",
        "include[]": ["assignment"],
        "per_page": 100,
    })
    return [s for s in subs if pattern.search((s.get("assignment") or {}).get("name", ""))]


async def assignment(tok: str, course_id: int, assignment_id: int) -> dict:
    return await get(tok, f"/api/v1/courses/{course_id}/assignments/{assignment_id}", {
        "include[]": ["submission"],
    })


async def announcements(tok: str, course_ids: list[int], since: datetime) -> list[dict]:
    """Объявления курсов с даты since."""
    if not course_ids:
        return []
    return await get(tok, "/api/v1/announcements", {
        "context_codes[]": [f"course_{c}" for c in course_ids],
        "start_date": iso(since), "per_page": 50,
    }, max_pages=3)


async def conversations(tok: str) -> list[dict]:
    """Последние беседы во входящих Canvas (Inbox)."""
    return await get(tok, "/api/v1/conversations", {"scope": "inbox", "per_page": 20}, max_pages=1)


async def assignment_groups(tok: str, course_id: int) -> list[dict]:
    """Группы заданий курса с весами, заданиями и оценками студента."""
    return await get(tok, f"/api/v1/courses/{course_id}/assignment_groups", {
        "include[]": ["assignments", "submission"], "per_page": 100,
    })


async def course(tok: str, course_id: int) -> dict:
    return await get(tok, f"/api/v1/courses/{course_id}", {"include[]": ["total_scores"]})


async def course_page(tok: str, course_id: int, url: str) -> dict:
    return await get(tok, f"/api/v1/courses/{course_id}/pages/{url}")


def html_to_text(html: str | None) -> str:
    """Грубое превращение HTML описания задания в текст."""
    if not html:
        return ""
    t = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>|</tr>", "\n", t)
    t = re.sub(r"(?i)<li[^>]*>", "• ", t)
    t = re.sub(r'(?i)<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', r"\2 (\1)", t)
    t = re.sub(r"<[^>]+>", "", t)
    import html as _h
    t = _h.unescape(t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n\n", t)
    return t.strip()
