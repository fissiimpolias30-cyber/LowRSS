"""Минимальный DOM на стандартном html.parser для адаптеров статей."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Callable, Iterator
from urllib.parse import urljoin, urlparse

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}

BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "center", "dd", "div",
    "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1",
    "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol",
    "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead",
    "tr", "ul",
}

SKIP_TAGS = {"script", "style", "noscript"}

_P_CLOSING_TAGS = BLOCK_TAGS - {"br"}
_WS_RE = re.compile(r"\s+")
_SPACES_RE = re.compile(r"[ \t\r\f\v\u00a0]+")


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(
        self,
        tag: str,
        attrs: dict[str, str] | None = None,
        parent: "Node | None" = None,
    ) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[Node | str] = []
        self.parent = parent

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def get(self, name: str, default: str = "") -> str:
        return self.attrs.get(name, default) or default

    def iter_nodes(self) -> Iterator["Node"]:
        stack: list[Node] = [self]
        while stack:
            node = stack.pop()
            yield node
            children = [child for child in node.children if isinstance(child, Node)]
            stack.extend(reversed(children))

    def find_all(
        self,
        *,
        tag: str | None = None,
        class_name: str | None = None,
        id_prefix: str | None = None,
        predicate: Callable[["Node"], bool] | None = None,
    ) -> list["Node"]:
        result: list[Node] = []
        for node in self.iter_nodes():
            if tag is not None and node.tag != tag:
                continue
            if class_name is not None and class_name not in node.classes:
                continue
            if id_prefix is not None and not node.get("id").startswith(id_prefix):
                continue
            if predicate is not None and not predicate(node):
                continue
            result.append(node)
        return result

    def find(
        self,
        *,
        tag: str | None = None,
        class_name: str | None = None,
        id_prefix: str | None = None,
        predicate: Callable[["Node"], bool] | None = None,
    ) -> "Node | None":
        for node in self.iter_nodes():
            if tag is not None and node.tag != tag:
                continue
            if class_name is not None and class_name not in node.classes:
                continue
            if id_prefix is not None and not node.get("id").startswith(id_prefix):
                continue
            if predicate is not None and not predicate(node):
                continue
            return node
        return None


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack: list[Node] = [self.root]

    def _make_node(self, tag: str, attrs: list[tuple[str, str | None]]) -> Node:
        clean = {
            str(key).lower(): (value if value is not None else "")
            for key, value in attrs
        }
        return Node(tag.lower(), clean, parent=self.stack[-1])

    def _close_open(self, tag: str, stop_tags: tuple[str, ...]) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            current = self.stack[index].tag
            if current == tag:
                del self.stack[index:]
                return
            if current in stop_tags:
                return

    def _auto_close(self, tag: str) -> None:
        # HTMLParser не закрывает неявно <p>, <li>, <tr>, <td>/<th>.
        if tag in _P_CLOSING_TAGS:
            self._close_open("p", ())
        if tag == "li":
            self._close_open("li", ("ul", "ol"))
        if tag == "tr":
            self._close_open("tr", ("table", "thead", "tbody", "tfoot"))
        if tag in ("td", "th"):
            self._close_open("td", ("tr", "table"))
            self._close_open("th", ("tr", "table"))

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        self._auto_close(tag)
        node = self._make_node(tag, attrs)
        self.stack[-1].children.append(node)
        if node.tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        self._auto_close(tag)
        node = self._make_node(tag, attrs)
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def parse_html(html_text: str) -> Node:
    builder = _TreeBuilder()
    builder.feed(html_text or "")
    builder.close()
    return builder.root


def text_of(
    node: Node | None,
    *,
    skip: Callable[[Node], bool] | None = None,
) -> str:
    """Текст узла: блоки разделяются пустой строкой, script/style пропускаются."""
    if node is None:
        return ""
    parts: list[str] = []

    def walk(current: Node | str) -> None:
        if isinstance(current, str):
            parts.append(current)
            return
        if current.tag in SKIP_TAGS:
            return
        if skip is not None and skip(current):
            return
        is_block = current.tag in BLOCK_TAGS
        if is_block:
            parts.append("\n")
        for child in current.children:
            walk(child)
        if is_block:
            parts.append("\n")

    walk(node)
    lines: list[str] = []
    for raw_line in "".join(parts).splitlines():
        line = _SPACES_RE.sub(" ", raw_line).strip()
        if line:
            lines.append(line)
    return "\n\n".join(lines)


def images_in(
    node: Node | None,
    base_url: str,
    *,
    skip: Callable[[Node], bool] | None = None,
) -> list[str]:
    """URL картинок в порядке следования по документу, без дублей."""
    if node is None:
        return []
    result: list[str] = []
    for current in node.iter_nodes():
        if current.tag != "img":
            continue
        if skip is not None:
            # Проверяем ближайших родителей до самого узла.
            parent: Node | None = current
            skipped = False
            while parent is not None:
                if skip(parent):
                    skipped = True
                    break
                parent = parent.parent
            if skipped:
                continue
        src = current.get("src").strip()
        if not src:
            continue
        absolute = urljoin(base_url, src)
        parsed = urlparse(absolute)
        if parsed.scheme in ("http", "https") and absolute not in result:
            result.append(absolute)
    return result


_INLINE_TAGS = {
    "a", "abbr", "acronym", "b", "big", "br", "cite", "code", "del", "dfn",
    "em", "font", "i", "img", "ins", "kbd", "mark", "q", "s", "samp", "small",
    "span", "strike", "strong", "sub", "sup", "tt", "u", "var",
}
_CONTAINER_TAGS = {
    "address", "article", "aside", "body", "center", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "header", "html",
    "main", "nav", "section",
}
_HEADING_MAP = {
    "h1": "h2", "h2": "h2", "h3": "h3", "h4": "h3", "h5": "h4", "h6": "h4",
}
_STRUCTURAL_BLOCK_TAGS = {
    "blockquote", "hr", "li", "ol", "p", "pre", "table", "tbody", "td",
    "tfoot", "th", "thead", "tr", "ul",
}


class _SafeHtmlRenderer:
    """Сериализует DOM в безопасный HTML из ограниченного набора тегов."""

    def __init__(
        self,
        base_url: str = "",
        skip: Callable[[Node], bool] | None = None,
    ) -> None:
        self.base_url = base_url or ""
        self.skip = skip

    def _is_skipped(self, node: Node) -> bool:
        if node.tag in SKIP_TAGS:
            return True
        return bool(self.skip is not None and self.skip(node))

    def render(self, node: Node) -> str:
        return self._render_flow(node.children, wrap_loose=True)

    def _render_flow(
        self, children: list[Node | str], *, wrap_loose: bool
    ) -> str:
        parts: list[str] = []
        buffer: list[str] = []

        def flush() -> None:
            if not buffer:
                return
            content = "".join(buffer).strip()
            buffer.clear()
            if not content:
                return
            visible = re.sub(r"<br\s*/?>", "", content)
            visible = visible.replace("&nbsp;", " ").strip()
            if not visible:
                return
            if wrap_loose:
                parts.append(f"<p>{content}</p>")
            else:
                parts.append(content)

        for child in children:
            if isinstance(child, str):
                text = _WS_RE.sub(" ", child)
                if text.strip():
                    buffer.append(html.escape(text, quote=False))
                elif text and buffer:
                    buffer.append(" ")
                continue
            if self._is_skipped(child):
                continue
            tag = child.tag
            if tag in _INLINE_TAGS:
                rendered = self._render_inline(child)
                if rendered:
                    buffer.append(rendered)
            elif tag in _CONTAINER_TAGS:
                flush()
                rendered = self._render_flow(child.children, wrap_loose=True)
                if rendered:
                    parts.append(rendered)
            else:
                flush()
                rendered = self._render_block(child)
                if rendered:
                    parts.append(rendered)
        flush()
        return "".join(parts)

    def _render_inline_children(self, children: list[Node | str]) -> str:
        parts: list[str] = []
        for child in children:
            if isinstance(child, str):
                parts.append(
                    html.escape(_WS_RE.sub(" ", child), quote=False)
                )
                continue
            if self._is_skipped(child):
                continue
            parts.append(self._render_inline(child))
        return "".join(parts)

    def _wrap_inline(self, tag: str, node: Node) -> str:
        inner = self._render_inline_children(node.children)
        return f"<{tag}>{inner}</{tag}>" if inner else ""

    def _render_inline(self, node: Node) -> str:
        if self._is_skipped(node):
            return ""
        tag = node.tag
        if tag == "br":
            return "<br>"
        if tag == "img":
            # Картинки показываются отдельными локальными заглушками.
            return ""
        if tag == "a":
            # Ссылки в теле статьи оставляем текстом: так безопаснее и не
            # разрывает фразы, по которым проверяется извлечённый контент.
            return self._render_inline_children(node.children)
        if tag in ("b", "strong"):
            return self._wrap_inline("strong", node)
        if tag in ("i", "em"):
            return self._wrap_inline("em", node)
        if tag in ("code", "tt", "kbd", "samp"):
            return self._wrap_inline("code", node)
        if tag == "u":
            return self._wrap_inline("u", node)
        if tag in ("s", "strike", "del"):
            return self._wrap_inline("s", node)
        if tag in ("sub", "sup"):
            return self._wrap_inline(tag, node)
        if tag == "pre":
            pre = self._render_pre_children(node.children)
            return f"<pre>{pre}</pre>" if pre else ""
        if tag in _HEADING_MAP or tag in _STRUCTURAL_BLOCK_TAGS:
            return self._render_inline_children(node.children)
        return self._render_inline_children(node.children)

    def _render_pre_children(self, children: list[Node | str]) -> str:
        parts: list[str] = []
        for child in children:
            if isinstance(child, str):
                parts.append(html.escape(child, quote=False))
                continue
            if self._is_skipped(child):
                continue
            if child.tag == "br":
                parts.append("\n")
            elif child.tag == "code":
                inner = self._render_pre_children(child.children)
                parts.append(f"<code>{inner}</code>")
            else:
                parts.append(self._render_pre_children(child.children))
        return "".join(parts)

    def _cell_attrs(self, node: Node) -> str:
        attrs: list[str] = []
        for name in ("colspan", "rowspan"):
            raw = node.get(name).strip()
            if raw.isdigit():
                value = int(raw)
                if 1 < value <= 100:
                    attrs.append(f' {name}="{value}"')
        return "".join(attrs)

    def _render_block(self, node: Node) -> str:
        if self._is_skipped(node):
            return ""
        tag = node.tag
        if tag in _HEADING_MAP:
            target = _HEADING_MAP[tag]
            inner = self._render_inline_children(node.children).strip()
            return f"<{target}>{inner}</{target}>" if inner else ""
        if tag == "p":
            inner = self._render_inline_children(node.children).strip()
            return f"<p>{inner}</p>" if inner else ""
        if tag == "pre":
            inner = self._render_pre_children(node.children)
            if inner.startswith("\r\n"):
                inner = inner[2:]
            elif inner.startswith("\n"):
                inner = inner[1:]
            return f"<pre>{inner}</pre>" if inner else ""
        if tag in ("ul", "ol"):
            inner = self._render_flow(node.children, wrap_loose=False)
            return f"<{tag}>{inner}</{tag}>" if inner else ""
        if tag == "li":
            inner = self._render_flow(node.children, wrap_loose=False)
            return f"<li>{inner}</li>" if inner else ""
        if tag == "blockquote":
            inner = self._render_flow(node.children, wrap_loose=False)
            return f"<blockquote>{inner}</blockquote>" if inner else ""
        if tag == "table":
            inner = self._render_flow(node.children, wrap_loose=False)
            if not inner:
                return ""
            return (
                '<div class="article-table-wrap">'
                f"<table>{inner}</table></div>"
            )
        if tag in ("thead", "tbody", "tfoot", "tr"):
            inner = self._render_flow(node.children, wrap_loose=False)
            return f"<{tag}>{inner}</{tag}>" if inner else ""
        if tag in ("td", "th"):
            inner = self._render_flow(node.children, wrap_loose=False)
            attrs = self._cell_attrs(node)
            return f"<{tag}{attrs}>{inner}</{tag}>"
        if tag == "hr":
            return "<hr>"
        if tag in _CONTAINER_TAGS:
            return self._render_flow(node.children, wrap_loose=True)
        return self._render_inline(node)


def render_safe_html(
    node: Node | None,
    base_url: str = "",
    *,
    skip: Callable[[Node], bool] | None = None,
) -> str:
    """Рендерит дочерние узлы в безопасный HTML (только разрешённые теги)."""
    if node is None:
        return ""
    return _SafeHtmlRenderer(base_url, skip).render(node)


_MD_SKIP_TAGS = {"script", "style", "noscript", "head", "title"}
_MD_BR = "\x00MD_BR\x00"
_MD_INLINE_TAGS = {
    "a", "abbr", "acronym", "b", "big", "br", "cite", "code", "del", "dfn",
    "em", "font", "i", "img", "ins", "kbd", "mark", "q", "s", "samp", "small",
    "span", "strike", "strong", "sub", "sup", "tt", "u", "var",
}
_MD_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt",
    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5",
    "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}


class _MarkdownRenderer:
    """Преобразует DOM статьи в читаемый Markdown без HTML-мусора."""

    def __init__(self, base_url: str = "") -> None:
        self.base_url = base_url or ""

    def _is_skipped(self, node: Node) -> bool:
        return node.tag in _MD_SKIP_TAGS

    def _absolute_url(self, value: str) -> str:
        raw = (value or "").strip()
        if not raw:
            return ""
        absolute = urljoin(self.base_url, raw) if self.base_url else raw
        parsed = urlparse(absolute)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return absolute
        return ""

    @staticmethod
    def _clean_inline(text: str, *, keep_breaks: bool = True) -> str:
        cleaned = _WS_RE.sub(" ", text).strip()
        if keep_breaks:
            return cleaned.replace(_MD_BR, "  \n")
        cleaned = cleaned.replace(_MD_BR, " ")
        return _WS_RE.sub(" ", cleaned).strip()

    def _raw_text(self, node: Node | str) -> str:
        if isinstance(node, str):
            return node
        if self._is_skipped(node):
            return ""
        if node.tag == "br":
            return "\n"
        return "".join(self._raw_text(child) for child in node.children)

    def render(self, node: Node) -> str:
        return self._render_blocks(node.children)

    def _render_blocks(self, children: list[Node | str]) -> str:
        blocks: list[str] = []
        buffer: list[str] = []

        def flush() -> None:
            if not buffer:
                return
            text = "".join(buffer)
            buffer.clear()
            cleaned = self._clean_inline(text, keep_breaks=True)
            if cleaned:
                blocks.append(cleaned)

        for child in children:
            if isinstance(child, str):
                buffer.append(_WS_RE.sub(" ", child))
                continue
            if self._is_skipped(child):
                continue
            tag = child.tag
            if tag == "br" or tag == "img" or tag in _MD_INLINE_TAGS:
                rendered = self._render_inline(child)
                if rendered:
                    buffer.append(rendered)
            elif tag in _MD_BLOCK_TAGS:
                flush()
                rendered = self._render_block(child).strip()
                if rendered:
                    blocks.append(rendered)
            else:
                rendered = self._render_inline(child)
                if rendered:
                    buffer.append(rendered)
        flush()
        return "\n\n".join(blocks)

    def _render_inline_children(self, children: list[Node | str]) -> str:
        parts: list[str] = []
        for child in children:
            if isinstance(child, str):
                parts.append(_WS_RE.sub(" ", child))
            elif not self._is_skipped(child):
                parts.append(self._render_inline(child))
        return "".join(parts)

    def _wrap(self, node: Node, marker: str) -> str:
        inner = self._render_inline_children(node.children)
        stripped = inner.strip()
        if not stripped:
            return ""
        lead = inner[: len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()) :]
        return f"{lead}{marker}{stripped}{marker}{trail}"

    def _render_inline(self, node: Node) -> str:
        if self._is_skipped(node):
            return ""
        tag = node.tag
        if tag == "br":
            return _MD_BR
        if tag == "img":
            src = self._absolute_url(node.get("src"))
            if not src:
                return ""
            alt = _WS_RE.sub(" ", node.get("alt") or "").replace("]", "\\]").strip()
            return f"![{alt}]({src})"
        if tag == "a":
            inner = self._clean_inline(
                self._render_inline_children(node.children), keep_breaks=False
            )
            if not inner:
                return ""
            href = self._absolute_url(node.get("href"))
            return f"[{inner}]({href})" if href else inner
        if tag in ("strong", "b"):
            return self._wrap(node, "**")
        if tag in ("em", "i"):
            return self._wrap(node, "*")
        if tag in ("s", "strike", "del"):
            return self._wrap(node, "~~")
        if tag in ("code", "tt", "kbd", "samp"):
            inner = _WS_RE.sub(" ", self._raw_text(node)).strip()
            if not inner:
                return ""
            if "`" in inner:
                return f"`` {inner} ``"
            return f"`{inner}`"
        if tag == "pre":
            return self._render_pre(node)
        return self._render_inline_children(node.children)

    def _render_pre(self, node: Node) -> str:
        text = self._raw_text(node).replace("\r\n", "\n").replace("\r", "\n")
        text = text.strip("\n")
        if not text.strip():
            return ""
        longest = 0
        for match in re.finditer(r"`+", text):
            longest = max(longest, len(match.group(0)))
        fence = "`" * max(3, longest + 1)
        return f"{fence}\n{text}\n{fence}"

    def _render_list(self, node: Node, *, ordered: bool) -> str:
        items: list[str] = []
        index = 1
        for child in node.children:
            if not isinstance(child, Node) or self._is_skipped(child):
                continue
            if child.tag != "li":
                rendered = self._render_block(child).strip()
                if rendered:
                    items.append(rendered)
                continue
            marker = f"{index}. " if ordered else "- "
            body = self._render_blocks(child.children).strip()
            if not body:
                items.append(marker.rstrip())
            else:
                lines = body.splitlines()
                indent = " " * len(marker)
                entry = [marker + lines[0]]
                for line in lines[1:]:
                    entry.append(indent + line if line.strip() else "")
                items.append("\n".join(entry))
            index += 1
        return "\n".join(items)

    def _render_table(self, node: Node) -> str:
        rows: list[list[str]] = []
        for current in node.iter_nodes():
            if current is node or current.tag != "tr":
                continue
            cells: list[str] = []
            for cell in current.children:
                if not isinstance(cell, Node) or self._is_skipped(cell):
                    continue
                if cell.tag not in ("td", "th"):
                    continue
                text = self._clean_inline(
                    self._render_inline_children(cell.children), keep_breaks=False
                )
                cells.append(text.replace("|", "\\|"))
            if cells:
                rows.append(cells)
        if not rows:
            return ""
        width = max(len(row) for row in rows)
        if width == 0:
            return ""
        normalized = [row + [""] * (width - len(row)) for row in rows]
        lines = [
            "| " + " | ".join(normalized[0]) + " |",
            "| " + " | ".join("---" for _ in range(width)) + " |",
        ]
        for row in normalized[1:]:
            lines.append("| " + " | ".join(row) + " |")
        return "\n".join(lines)

    def _render_block(self, node: Node) -> str:
        if self._is_skipped(node):
            return ""
        tag = node.tag
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(tag[1])
            inner = self._clean_inline(
                self._render_inline_children(node.children), keep_breaks=False
            )
            return f"{'#' * level} {inner}" if inner else ""
        if tag == "p":
            return self._clean_inline(
                self._render_inline_children(node.children), keep_breaks=True
            )
        if tag == "pre":
            return self._render_pre(node)
        if tag in ("ul", "ol"):
            return self._render_list(node, ordered=(tag == "ol"))
        if tag == "blockquote":
            inner = self._render_blocks(node.children).strip()
            if not inner:
                return ""
            return "\n".join(
                "> " + line if line.strip() else ">" for line in inner.splitlines()
            )
        if tag == "table":
            return self._render_table(node)
        if tag == "hr":
            return "---"
        return self._render_blocks(node.children)


def html_to_markdown(html_text: str, base_url: str = "") -> str:
    """Конвертирует HTML статьи в читаемый Markdown (без загрузки картинок)."""
    if not html_text or not html_text.strip():
        return ""
    rendered = _MarkdownRenderer(base_url).render(parse_html(html_text))
    rendered = re.sub(r"\n{3,}", "\n\n", rendered)
    return rendered.strip()


def sanitize_html(html_text: str, base_url: str = "") -> str:
    """Повторно очищает сохранённый HTML перед выводом в страницу статьи."""
    if not html_text or not html_text.strip():
        return ""
    return render_safe_html(parse_html(html_text), base_url)
