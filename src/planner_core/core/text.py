"""文本特征：标题归一化、相似度、任务类型与题号推断。

同一份作业在不同渠道的写法差异很大（"Assignment 3" / "Übungsblatt 3" / "作业3"），
所以实体对齐不能只看字符串相等，要同时用「课程 + 类型 + 题号」和「标题相似度 + 截止日期接近」。
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

# 这些词只说明「这是什么」，不区分具体哪一次作业，参与相似度时会干扰判断。
GENERIC_TOKENS = {
    "assignment", "assignments", "homework", "hw", "exercise", "exercises", "sheet", "sheets",
    "problem", "problems", "set", "pset", "submission", "submit", "deadline", "due", "upload",
    "abgabe", "aufgabe", "aufgaben", "blatt", "uebung", "ubung", "ubungsblatt", "hausaufgabe",
    "test", "tests", "quiz", "quizzes", "exam", "exams", "klausur", "prufung", "pruefung",
    "作业", "练习", "习题", "考试", "测验", "小测", "截止", "提交", "第", "次", "周",
}

TYPE_RULES = (
    ("practice_exam", ("mock exam", "practice exam", "probeklausur", "模拟考试", "模拟")),
    ("exam", ("final exam", "midterm", "exam", "klausur", "prufung", "pruefung", "考试", "期末", "期中")),
    ("quiz", ("quiz", "short test", "pop quiz", "小测", "测验")),
    ("project", ("project", "projekt", "项目")),
    ("registration", ("registration", "anmeldung", "报名", "注册")),
    ("withdrawal", ("withdrawal", "rucktritt", "ruecktritt", "退课")),
    ("tutorial", ("tutorial", "tutorium", "辅导")),
    ("lecture", ("lecture", "vorlesung", "讲座")),
    ("exercise", ("exercise", "ubungsblatt", "uebungsblatt", "blatt", "tutorial sheet", "练习", "习题")),
    ("assignment", ("assignment", "homework", "hausaufgabe", "abgabe", "作业")),
)

_NUMBER_PATTERNS = (
    re.compile(r"(?:assignment|exercise|sheet|blatt|uebung|ubung|aufgabe|quiz|homework|pset|problem\s+set)"
               r"\s*(?:no\.?|nr\.?|number)?\s*([0-9]{1,3})", re.I),
    re.compile(r"(?:no\.?|nr\.?|number)\s*([0-9]{1,3})(?!\d)", re.I),
    re.compile(r"(?:^|\s)#\s*([0-9]{1,3})(?!\d)"),
    re.compile(r"第\s*([0-9]{1,3})\s*(?:次|讲|周|章|回|套)"),
    re.compile(r"([0-9]{1,3})\s*(?:次作业|套练习)"),
)

_TYPE_FAMILY = {
    "assignment": "deliverable", "exercise": "deliverable", "homework": "deliverable",
    "quiz": "quiz", "exam": "exam", "practice_exam": "exam",
    "project": "project", "lecture": "material", "tutorial": "material",
    "registration": "admin", "withdrawal": "admin", "notice": "admin",
}


def normalize_text(value: str) -> str:
    """NFKC + 大小写折叠 + 空白压缩；保留德语变音和汉字。"""
    if not isinstance(value, str):
        raise ValueError("文本必须是字符串。")
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def tokens(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", normalize_text(value))


def title_tokens(value: str) -> tuple[str, ...]:
    """去掉泛化词和纯数字后的实词；用于实体相似度。"""
    return tuple(token for token in tokens(value)
                 if token not in GENERIC_TOKENS and not token.isdigit())


def title_key(value: str) -> str:
    return " ".join(title_tokens(value))


def compact(value: str) -> str:
    return "".join(tokens(value))


def _ngrams(text: str, size: int = 2) -> set[str]:
    if len(text) <= size:
        return {text} if text else set()
    return {text[index:index + size] for index in range(len(text) - size + 1)}


def similarity(left: str, right: str) -> float:
    """返回 0–1；词袋、字符二元组和序列相似度取最大值，兼顾英文短标题和中文长标题。"""
    a, b = normalize_text(left), normalize_text(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    a_tokens, b_tokens = set(tokens(a)), set(tokens(b))
    a_content, b_content = set(title_tokens(a)), set(title_tokens(b))
    scores = []
    if a_tokens and b_tokens:
        scores.append(len(a_tokens & b_tokens) / len(a_tokens | b_tokens))
    if a_content and b_content:
        scores.append(len(a_content & b_content) / len(a_content | b_content))
    a_chars, b_chars = _ngrams(compact(a)), _ngrams(compact(b))
    if a_chars and b_chars:
        scores.append(len(a_chars & b_chars) / len(a_chars | b_chars))
    scores.append(SequenceMatcher(None, compact(a), compact(b)).ratio())
    return round(max(scores), 4)


def infer_task_type(title: str) -> str:
    text = normalize_text(title)
    for kind, words in TYPE_RULES:
        if any(word in text for word in words):
            return kind
    return "unknown"


def extract_number(title: str) -> int | None:
    text = normalize_text(title)
    for pattern in _NUMBER_PATTERNS:
        match = pattern.search(text)
        if match:
            number = int(match.group(1))
            if number <= 200:
                return number
    return None


def type_family(kind: str) -> str:
    return _TYPE_FAMILY.get(kind, "other")


def canonical_kind(kind: str, title: str = "") -> str:
    """把来源里的类型写法收敛成统一枚举；未知时从标题推断。"""
    value = normalize_text(kind or "").replace(" ", "_")
    aliases = {
        "test": "quiz", "short_test": "quiz", "homework": "assignment",
        "uebungsblatt": "exercise", "ubungsblatt": "exercise", "blatt": "exercise",
        "klausur": "exam", "pruefung": "exam", "prufung": "exam",
        "vorlesung": "lecture", "projekt": "project",
    }
    value = aliases.get(value, value)
    known = {kind for kind, _ in TYPE_RULES} | {"schedule", "grade", "notice"}
    if value in known:
        return value
    return infer_task_type(title)

__all__ = [
    "GENERIC_TOKENS", "TYPE_RULES", "normalize_text", "tokens", "title_tokens",
    "title_key", "compact", "similarity", "infer_task_type", "extract_number",
    "type_family", "canonical_kind",
]
