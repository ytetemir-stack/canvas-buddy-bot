"""Минимальный асинхронный клиент Canvas LMS REST API (личный токен)."""

import os
import re
from datetime import UTC, datetime

import httpx

CANVAS_URL = os.environ.get("CANVAS_URL", "https://innotech-kz.instructure.com").rstrip("/")
TOKEN_RE = r"\b\d{3,6}~[A-Za-z0-9]{40,80}\b"  # так выглядят личные токены Canvas


class CanvasError(RuntimeError):
    pass


class TokenInvalid(CanvasError):
    pass


class CanvasUnavailable(CanvasError):
    """Canvas не ответил, ответил ошибкой сервера или просит подождать: стоит повторить позже."""

    def __init__(self) -> None:
        super().__init__("сейчас не отвечает. Попробуйте через пару минут.")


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
        if not is_canvas_url(str(url)):
            raise CanvasError("Отказ: попытка отправить токен не на сервер Canvas.")
        try:
            resp = await client().get(url, params=params if first else None, headers={"Authorization": f"Bearer {tok}"})
        except httpx.TransportError as e:
            raise CanvasUnavailable from e
        first = False
        if resp.status_code == 401:
            raise TokenInvalid("Canvas не принял ваш токен: возможно, он удалён или истёк. Подключите заново: /connect")
        # при слишком частых запросах Canvas отвечает 429 или 403 с текстом «Rate Limit Exceeded»
        if resp.status_code >= 500 or resp.status_code == 429 or (resp.status_code == 403 and "rate limit" in resp.text.lower()):
            raise CanvasUnavailable
        if resp.status_code == 403:
            raise CanvasError(f"Нет доступа к {path} (403).")
        if resp.status_code == 404:
            raise CanvasError(f"Не найдено: {path} (404).")
        resp.raise_for_status()
        try:
            data = resp.json()
        except ValueError as e:  # страница «ведутся работы» вместо JSON
            raise CanvasUnavailable from e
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
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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


# ------------------------------------------------------------------ материалы курса

async def course_files(tok: str, course_id: int) -> list[dict]:
    """Все файлы курса (если у студента открыта вкладка «Файлы»), свежие сверху."""
    return await get(tok, f"/api/v1/courses/{course_id}/files", {"sort": "updated_at", "order": "desc", "per_page": 100},
                     max_pages=5)


async def module_files(tok: str, course_id: int) -> list[dict]:
    """Файлы из модулей курса (когда вкладка «Файлы» закрыта): [{id, display_name, updated_at, module}]."""
    mods = await get(tok, f"/api/v1/courses/{course_id}/modules", {"include[]": ["items"], "per_page": 50}, max_pages=5)
    out = []
    for m in mods:
        for it in m.get("items") or []:
            if it.get("type") == "File" and it.get("content_id"):
                out.append({"id": it["content_id"], "display_name": it.get("title") or "", "module": m.get("name"),
                            "updated_at": None})
    return out


async def file_info(tok: str, file_id: int) -> dict:
    return await get(tok, f"/api/v1/files/{file_id}")


def is_canvas_url(url: str) -> bool:
    """Токен отправляем только на сам Canvas вуза, никогда на сторонние адреса."""
    u = httpx.URL(url)
    return not u.host or (u.scheme == "https" and u.host == httpx.URL(CANVAS_URL).host)


async def download(tok: str, url: str, limit: int) -> bytes | None:
    """Скачать файл по ссылке Canvas. None, если больше limit байт."""
    headers = {"Authorization": f"Bearer {tok}"} if is_canvas_url(url) else {}
    async with client().stream("GET", url, headers=headers) as r:
        r.raise_for_status()
        buf = bytearray()
        async for chunk in r.aiter_bytes():
            buf.extend(chunk)
            if len(buf) > limit:
                return None
        return bytes(buf)


# ------------------------------------------------------------------ сдача задания файлом

async def _post(tok: str, path: str, data) -> dict:
    resp = await client().post(path, data=data, headers={"Authorization": f"Bearer {tok}"})
    if resp.status_code == 401:
        raise TokenInvalid("Canvas не принял ваш токен. Подключите заново: /connect")
    if resp.status_code >= 400:
        raise CanvasError(f"Canvas отклонил запрос ({resp.status_code}): {resp.text[:200]}")
    return resp.json()


async def submit_file(tok: str, course_id: int, assignment_id: int, name: str, data: bytes, content_type: str) -> dict:
    """Загрузить файл и сдать задание (online_upload). Возвращает сабмишн."""
    base = f"/api/v1/courses/{course_id}/assignments/{assignment_id}/submissions"
    pre = await _post(tok, f"{base}/self/files", {"name": name, "size": str(len(data)), "content_type": content_type})
    upload_url, params = pre.get("upload_url"), pre.get("upload_params") or {}
    if not upload_url:
        raise CanvasError("Canvas не дал адрес для загрузки файла.")
    # сам файл загружается без токена, по одноразовой ссылке
    async with httpx.AsyncClient(timeout=120, follow_redirects=False) as raw:
        up = await raw.post(upload_url, data=params, files={"file": (name, data, content_type)})
    if up.status_code in (301, 302, 303):
        loc = up.headers["location"]
        if not is_canvas_url(loc):
            raise CanvasError("Canvas вернул неожиданный адрес подтверждения загрузки.")
        info = await get(tok, loc)
    elif up.status_code < 300:
        info = up.json()
    else:
        raise CanvasError(f"Не удалось загрузить файл в Canvas ({up.status_code}).")
    file_id = info.get("id")
    if not file_id:
        raise CanvasError("Canvas не вернул номер загруженного файла.")
    return await _post(tok, base, {"submission[submission_type]": "online_upload", "submission[file_ids][]": str(file_id)})


async def my_submission(tok: str, course_id: int, assignment_id: int) -> dict:
    return await get(tok, f"/api/v1/courses/{course_id}/assignments/{assignment_id}/submissions/self")


async def course_assignments(tok: str, course_id: int) -> list[dict]:
    """Все задания курса (как во вкладке «Задания»/«Оценки»), с моей сдачей. Включая задания без срока."""
    return await get(tok, f"/api/v1/courses/{course_id}/assignments", {
        "include[]": ["submission"], "order_by": "due_at", "per_page": 100,
    }, max_pages=5)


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
