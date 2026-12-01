"""兼容层：文本特征实际在 ``core.text``。

归一化和冲突规则都要判断「标题是不是同一件事」，这类工具放在 ``core`` 里，
两个子包都可以用，而不用互相互相 import。
"""

from ..core.text import (
    GENERIC_TOKENS, TYPE_RULES, canonical_kind, compact, extract_number, infer_task_type,
    normalize_text, similarity, title_key, title_tokens, tokens, type_family,
)

__all__ = [
    "GENERIC_TOKENS", "TYPE_RULES", "normalize_text", "tokens", "title_tokens",
    "title_key", "compact", "similarity", "infer_task_type", "extract_number",
    "type_family", "canonical_kind",
]
