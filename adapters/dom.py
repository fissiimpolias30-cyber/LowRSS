"""Минимальный DOM на стандартном html.parser для адаптеров статей."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Callable, Iterator
from urllib.parse import urljoin, urlparse

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}

BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}

SKIP_TAGS = {"script", "style", "noscript"}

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

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        node = self._make_node(tag, attrs)
        self.stack[-1].children.append(node)
        if node.tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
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
