from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

ACTION = re.compile(r"\{\{ (.*?) \}\}", re.S)
WORD = re.compile(r'"(?:[^"\\]|\\.)*"|\(|\)|\||[^\s()|]+')
ESCAPED = re.compile(r"\\(.)")
INVALID = object()

Node = tuple[str, str, list[Any], list[Any]]


class GoTemplateError(ValueError):
    pass


def parse(source: str) -> dict[str, list[Any]]:
    pieces = ACTION.split(source)
    parts = iter([(index % 2 == 1, piece) for index, piece in enumerate(pieces) if piece])
    defines: dict[str, list[Any]] = {}
    _, ended = block(parts, defines)
    if ended:
        raise GoTemplateError(f"unexpected {ended}")
    return defines


def block(
    parts: Iterator[tuple[bool, str]], defines: dict[str, list[Any]]
) -> tuple[list[Any], str]:
    nodes: list[Any] = []
    for action, text in parts:
        word, _, rest = text.partition(" ")
        if not action:
            nodes.append(text)
        elif word in ("end", "else"):
            return nodes, text
        elif word == "define":
            body, _ = block(parts, defines)
            defines[rest.strip('"')] = body
        elif word in ("if", "range"):
            nodes.append(branch(word, rest, parts, defines))
        else:
            nodes.append(("put", text, [], []))
    return nodes, ""


def branch(
    word: str, rest: str, parts: Iterator[tuple[bool, str]], defines: dict[str, list[Any]]
) -> Node:
    body, ended = block(parts, defines)
    other: list[Any] = []
    if ended.startswith("else if "):
        other = [branch("if", ended.removeprefix("else if "), parts, defines)]
    elif ended == "else":
        other, ended = block(parts, defines)
    if not ended:
        raise GoTemplateError(f"{word} {rest} has no end")
    return (word, rest, body, other)


class Engine:
    def __init__(self, source: str) -> None:
        self.defines = parse(source)
        self.functions: dict[str, Callable[..., Any]] = {
            "len": len,
            "gt": lambda a, b: a > b,
            "eq": lambda a, b: a == b,
            "index": lambda items, at: items[at],
            "slice": lambda items, start: items[start:],
            "printf": self.printf,
            "reReplaceAll": self.replace,
            "tmpl.Exec": lambda name, data: self.run(name, data, INVALID),
        }

    @staticmethod
    def printf(form: str, value: Any) -> str:
        if not isinstance(value, str):
            raise GoTemplateError(f"printf got {value!r}")
        return form % value

    @staticmethod
    def replace(pattern: str, new: str, value: Any) -> str:
        if not isinstance(value, str):
            raise GoTemplateError("invalid value; expected string")
        return re.sub(pattern, new, value)

    def run(self, name: str, data: Any, missing: Any = "") -> str:
        return self.nodes(self.defines[name], data, missing)

    def nodes(self, nodes: list[Any], dot: Any, missing: Any) -> str:
        return "".join(
            node if isinstance(node, str) else self.node(node, dot, missing) for node in nodes
        )

    def node(self, node: Node, dot: Any, missing: Any) -> str:
        kind, text, body, other = node
        if kind == "put":
            return self.put(text, dot, missing)
        value = self.pipeline(text, dot, missing)
        if value is INVALID or not value:
            return self.nodes(other, dot, missing)
        if kind == "if":
            return self.nodes(body, dot, missing)
        return "".join(self.nodes(body, item, missing) for item in value)

    def put(self, text: str, dot: Any, missing: Any) -> str:
        if text.startswith("template "):
            _, name, rest = text.split(" ", 2)
            return self.run(name.strip('"'), self.pipeline(rest, dot, missing), missing)
        value = self.pipeline(text, dot, missing)
        return "<no value>" if value is INVALID else str(value)

    def pipeline(self, text: str, dot: Any, missing: Any) -> Any:
        words = WORD.findall(text)
        value = self.expression(words, dot, missing)
        if words:
            raise GoTemplateError(f"unexpected {words[0]} in {text}")
        return value

    def expression(self, words: list[str], dot: Any, missing: Any) -> Any:
        piped: list[Any] = []
        while True:
            values = []
            while words and words[0] not in ("|", ")"):
                values.append(self.operand(words, dot, missing))
            head, *rest = [*values, *piped]
            value = head(*rest) if callable(head) else head
            if not words or words[0] == ")":
                return value
            words.pop(0)
            piped = [value]

    def operand(self, words: list[str], dot: Any, missing: Any) -> Any:
        word = words.pop(0)
        if word == "(":
            value = self.expression(words, dot, missing)
            words.pop(0)
            return value
        if word.startswith('"'):
            return ESCAPED.sub(r"\1", word[1:-1])
        if word.isdigit():
            return int(word)
        if word.startswith("."):
            return self.field(word, dot, missing)
        return self.functions[word]

    @staticmethod
    def field(path: str, dot: Any, missing: Any) -> Any:
        value = dot
        for name in filter(None, path.split(".")):
            value = value.get(name, missing)
        return value
