"""Тесты tghtml.py: разметка для Telegram всегда корректна, текст не теряется."""

import re

import pytest

import tghtml


def assert_valid(part: str) -> None:
    """Теги парные и правильно вложены, вне тегов нет голых < и >."""
    stack = []
    for close, name in re.findall(r"<(/?)([a-z-]+)[^<>]*>", part):
        if close:
            assert stack.pop() == name, part
        else:
            stack.append(name)
    assert not stack, part
    assert not re.search(r"[<>]", re.sub(r"</?[a-z-]+[^<>]*>", "", part)), part


@pytest.mark.parametrize("text", [
    "просто текст",
    "<b>жирный</b> и <i>курсив</i>",
    '<a href="https://x.kz/a?b=1&amp;c=2">ссылка</a>',
    '<pre><code class="language-python">x = 1</code></pre>',
    "a &lt; b &amp; c",
])
def test_good_markup_is_unchanged(text):
    assert tghtml.split(text) == [text]


@pytest.mark.parametrize(("text", "expected"), [
    ("#include <iostream>", "#include &lt;iostream&gt;"),
    ("a < 5 && b > 3", "a &lt; 5 &amp;&amp; b &gt; 3"),
    ("i<b and c>d", "i&lt;b and c&gt;d"),
    ("List<T> и <b>да</b>", "List&lt;T&gt; и <b>да</b>"),
    ("тег <b> не закрыт", "тег &lt;b&gt; не закрыт"),
    ("<pre>std::vector<b> v;</pre>", "<pre>std::vector&lt;b&gt; v;</pre>"),
    ("<pre>код без конца", "<pre>код без конца</pre>"),
    ("<b>x<i>y</b>z</i>", "<b>x<i>y</i></b><i>z</i>"),
    ("Alice <3", "Alice &lt;3"),
])
def test_broken_markup_is_repaired(text, expected):
    assert tghtml.split(text) == [expected]


def test_plain_keeps_text_that_looks_like_tags():
    assert tghtml.plain("<b>код:</b> #include <iostream> &lt;x&gt;") == "код: #include <iostream> <x>"


def test_long_code_stays_code_in_every_part():
    lines = [f"print({i})  # строка" for i in range(500)]
    parts = tghtml.split("Код:\n<pre>" + "\n".join(lines) + "</pre>\nконец")
    assert len(parts) > 2
    for part in parts:
        assert_valid(part)
        assert len(part) <= tghtml.LIMIT
        assert "<pre>" in part
    assert [x for p in parts for x in tghtml.plain(p).split("\n") if x.startswith("print")] == lines


def test_long_line_is_cut_between_words_and_entities():
    text = "<b>" + "слово &lt; " * 1500 + "</b>"
    parts = tghtml.split(text)
    for part in parts:
        assert_valid(part)
        assert len(part) <= tghtml.LIMIT
    assert "".join(tghtml.plain(p) for p in parts).count("<") == 1500


def test_line_without_spaces_is_cut_too():
    assert [len(p) for p in tghtml.split("x" * 8000)] == [3900, 3900, 200]


@pytest.mark.parametrize("text", ["", " \n ", "<b></b>"])
def test_nothing_to_send(text):
    assert tghtml.split(text) == []
