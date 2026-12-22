"""HTML для Telegram: чинит разметку и делит длинный текст на сообщения, не ломая теги.

Telegram отклоняет сообщение целиком, если в нём есть незакрытый тег или голый «<». Claude иногда так пишет
(«#include <iostream>», «a < b»), а при делении длинного ответа тег может остаться открытым.
Чистая логика без Telegram и сети, тесты в tests/test_tghtml.py."""

import html
import re

LIMIT = 3900  # в Telegram до 4096 символов, оставляем запас
_SIMPLE = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "blockquote", "tg-spoiler"}
_TOKEN = re.compile(r"</?[a-zA-Z][^<>]*>|&(?:lt|gt|amp|quot|#\d+|#x[0-9a-fA-F]+);|.", re.S)
_TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)\s*([^<>]*)>")
_ESCAPE = {"<": "&lt;", ">": "&gt;", "&": "&amp;"}


def _name(tag: str) -> str:
    return _TAG.fullmatch(tag)[2].lower()


def _is_tag(atom: str) -> bool:
    return len(atom) > 1 and atom[0] == "<"


def _closing(opened: list[str]) -> str:
    return "".join(f"</{_name(t)}>" for t in reversed(opened))


def _known(name: str, attrs: str) -> bool:
    if name == "a":
        return re.fullmatch(r'href="[^"]+"', attrs) is not None
    if name == "code" and attrs:
        return re.fullmatch(r'class="language-[^"]+"', attrs) is not None
    return name in _SIMPLE and not attrs


def _atoms(text: str) -> list[str]:
    """Текст как список неделимых частей: тег, HTML-сущность или один символ. Все теги парные и вложены правильно."""
    out: list[str] = []
    opened: list[str] = []
    for m in _TOKEN.finditer(text):
        token = m[0]
        tag = _TAG.fullmatch(token) if len(token) > 1 and token[0] == "<" else None
        if tag is None:
            out.append(_ESCAPE.get(token, token))
            continue
        close, name, attrs = tag[1], tag[2].lower(), tag[3].strip()
        names = [_name(t) for t in opened]
        if close and name in names:
            # <b><i></b></i>: закрываем внутренние теги и открываем их снова после нужного
            at = len(names) - 1 - names[::-1].index(name)
            inner = opened[at + 1:]
            out += [f"</{_name(t)}>" for t in reversed(inner)] + [f"</{name}>"] + inner
            opened = opened[:at] + inner
            continue
        in_code = "code" in names or "pre" in names
        has_end = name in ("code", "pre") or re.search(rf"</{name}\s*>", text[m.end():], re.I) is not None
        if not close and _known(name, attrs) and has_end and (not in_code or (names[-1] == "pre" and name == "code")):
            tag_text = f"<{name}{' ' + attrs if attrs else ''}>"
            out.append(tag_text)
            opened.append(tag_text)
            continue
        out += [_ESCAPE.get(ch, ch) for ch in token]  # <iostream>, List<T> и т.п. — обычный текст
    out += [f"</{_name(t)}>" for t in reversed(opened)]
    return out


def split(text: str, limit: int = LIMIT) -> list[str]:
    """Сообщения не длиннее limit. Режет по строкам, если можно; открытые теги закрывает и открывает в следующей части."""
    atoms = _atoms(text)
    parts: list[str] = []
    opened: list[str] = []
    start = 0
    while start < len(atoms):
        prefix = "".join(opened)
        stack = list(opened)
        size = len(prefix) + len(_closing(stack))
        end, line_end, word_end = start, 0, 0
        while end < len(atoms):
            atom = atoms[end]
            is_tag = _is_tag(atom)
            closes = is_tag and atom[1] == "/"
            # закрывающий тег уже посчитан вместе с открывающим
            grow = 0 if closes else len(atom) + (len(_name(atom)) + 3 if is_tag else 0)
            if size + grow > limit and end > start:
                break
            size += grow
            if closes:
                stack.pop()
            elif is_tag:
                stack.append(atom)
            end += 1
            if size > limit // 2:
                if atom == "\n":
                    line_end = end
                elif atom == " ":
                    word_end = end
        if end < len(atoms):
            end = line_end or word_end or end
        body = atoms[start:end]
        for atom in body:
            if _is_tag(atom):
                if atom[1] == "/":
                    opened.pop()
                else:
                    opened.append(atom)
        if any(not _is_tag(a) and not a.isspace() for a in body):
            parts.append((prefix + "".join(body) + _closing(opened)).strip("\n"))
        start = end
        while start < len(atoms) and atoms[start] == "\n":
            start += 1
    return parts


def plain(text: str) -> str:
    """Тот же текст без разметки."""
    return html.unescape("".join(a for a in _atoms(text) if not _is_tag(a)))
