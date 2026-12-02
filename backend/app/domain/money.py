"""金额解析与整数分运算。

设计要点
--------
1. 对外记账只认 ``amount_fen: int`` + ``currency: str``（ISO 4217），
   杜绝 float 带来的精度误差；所有累加都在分上做整数加法。
2. 解析器同时接受数字（旧库可能是 float/int）与文本（“1500.50元”、
   “1,500.50”、“500 元人民币”）。
3. 对 ``1.500`` 这类“单个分隔符 + 恰好三位尾组”的写法，小数与千分位
   两种解释都成立时返回 ``ambiguous`` 并列出候选，由经办人补证后再落正式应付。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any

FEN_PROTOCOL = "integer-fen/v1"

CURRENCY_CNY = "CNY"

# 旧系统里常见的币种写法 -> ISO 4217。
CURRENCY_ALIASES: dict[str, str] = {
    "CNY": "CNY",
    "RMB": "CNY",
    "人民币": "CNY",
    "元": "CNY",
    "圆": "CNY",
    "￥": "CNY",
    "¥": "CNY",
    "china yuan": "CNY",
    "RMB 元": "CNY",
    "USD": "USD",
    "美元": "USD",
    "美金": "USD",
    "$": "USD",
    "HKD": "HKD",
    "港币": "HKD",
    "港元": "HKD",
    "EUR": "EUR",
    "欧元": "EUR",
    "JPY": "JPY",
    "日元": "JPY",
}

# 币种符号/词在金额文本里可能出现的形态（长词优先）。
_CURRENCY_TOKENS = [
    "人民币", "美元", "美金", "港币", "港元", "欧元", "日元",
    "RMB", "CNY", "USD", "HKD", "EUR", "JPY",
    "￥", "¥", "$", "元", "圆",
]

_AMOUNT_CHARS = re.compile(r"[0-9.,+\-]")


@dataclass(frozen=True)
class AmountCandidate:
    """一种可成立的金额解释。"""

    label: str
    yuan: str
    amount_fen: int
    meaning: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "yuan": self.yuan,
            "amount_fen": self.amount_fen,
            "meaning": self.meaning,
        }


@dataclass(frozen=True)
class ParsedAmount:
    """旧金额写法的解析结果。

    status:
      - ``clear``：含义唯一且可精确到分，``amount_fen`` 可用；
      - ``ambiguous``：分隔符含义不明，``amount_fen is None``，候选见 ``candidates``；
      - ``unrepresentable``：数字本身合法但超出分精度（小数超过两位且无法按分隔符解释）；
      - ``invalid``：无法识别为金额。
    """

    raw: Any
    raw_text: str
    currency: str | None
    status: str
    amount_fen: int | None = None
    yuan_text: str | None = None
    reason: str = ""
    candidates: tuple[AmountCandidate, ...] = field(default_factory=tuple)
    protocol: str = FEN_PROTOCOL

    @property
    def is_usable(self) -> bool:
        return self.status == "clear" and self.amount_fen is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "raw_text": self.raw_text,
            "currency": self.currency,
            "status": self.status,
            "amount_fen": self.amount_fen,
            "yuan_text": self.yuan_text,
            "reason": self.reason,
            "candidates": [c.to_dict() for c in self.candidates],
            "protocol": self.protocol,
        }


@dataclass(frozen=True)
class Money:
    """整数分金额值对象：同币种才能加减与核销。"""

    amount_fen: int
    currency: str = CURRENCY_CNY

    def __post_init__(self) -> None:
        if not isinstance(self.amount_fen, int) or isinstance(self.amount_fen, bool):
            raise TypeError("amount_fen 必须是整数")
        if self.amount_fen < 0:
            raise ValueError("金额不能为负")
        if not self.currency:
            raise ValueError("币种不能为空")

    @property
    def yuan(self) -> Decimal:
        return Decimal(self.amount_fen) / Decimal(100)

    def format(self) -> str:
        return format_fen(self.amount_fen, self.currency)

    def add(self, other: "Money") -> "Money":
        self._require_same_currency(other)
        return Money(self.amount_fen + other.amount_fen, self.currency)

    def subtract(self, other: "Money") -> "Money":
        self._require_same_currency(other)
        if other.amount_fen > self.amount_fen:
            raise ValueError("余额不足，不能扣成负数")
        return Money(self.amount_fen - other.amount_fen, self.currency)

    def _require_same_currency(self, other: "Money") -> None:
        if other.currency != self.currency:
            raise ValueError(f"币种不一致：{self.currency} 与 {other.currency} 不能混算")

    def to_dict(self) -> dict[str, Any]:
        return {"amount_fen": self.amount_fen, "currency": self.currency, "yuan": self.format()}


def normalize_currency(token: str | None, hint: str | None = None) -> str | None:
    """把币种写法归一为 ISO 代码；无法识别返回 None。"""
    candidate = (token or hint or "").strip()
    if not candidate:
        return None
    key = candidate.upper() if candidate.isascii() else candidate
    if key in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[key]
    if candidate in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[candidate]
    # 形如 “500元人民币” 已被拆词时，hint 可能是整段。
    for alias, code in CURRENCY_ALIASES.items():
        if alias and alias in candidate:
            return code
    return None


def format_fen(amount_fen: int, currency: str = CURRENCY_CNY) -> str:
    """把分格式化为两位小数的元文本，如 150050 -> ``1500.50``。"""
    if not isinstance(amount_fen, int) or isinstance(amount_fen, bool):
        raise TypeError("amount_fen 必须是整数")
    sign = "-" if amount_fen < 0 else ""
    value = abs(amount_fen)
    yuan, fen = divmod(value, 100)
    text = f"{sign}{yuan}.{fen:02d}"
    if currency == CURRENCY_CNY:
        return f"{text}元"
    return f"{currency} {text}"


def fen_to_yuan(amount_fen: int) -> str:
    return f"{amount_fen // 100}.{amount_fen % 100:02d}"


def _decimal_to_fen(value: Decimal) -> int:
    return int((value * Decimal(100)).to_integral_value(rounding="ROUND_HALF_UP"))


def _extract_currency(text: str, currency_hint: str | None) -> tuple[str, str | None]:
    """从文本中摘出币种词，返回（去掉币种词后的文本, 币种）。"""
    found: str | None = None
    cleaned = text
    for token in sorted(_CURRENCY_TOKENS, key=len, reverse=True):
        if token in cleaned:
            found = normalize_currency(token) or found
            cleaned = cleaned.replace(token, " ")
    if found is None and currency_hint:
        found = normalize_currency(currency_hint)
    return cleaned, found


def _parse_numeric(raw: int | float, currency: str | None) -> ParsedAmount:
    # 旧库数字一律按“元”理解；用 str() 经 Decimal 转换避免 0.1+0.2 类误差。
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return ParsedAmount(raw=raw, raw_text=str(raw), currency=currency,
                            status="invalid", reason="数字无法解析")
    if value < 0:
        return ParsedAmount(raw=raw, raw_text=str(raw), currency=currency,
                            status="invalid", reason="应付金额不能为负")
    if value != value and value.is_nan():  # pragma: no cover - 防御
        return ParsedAmount(raw=raw, raw_text=str(raw), currency=currency,
                            status="invalid", reason="金额不是有效数字")
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        fen = _decimal_to_fen(value)
        return ParsedAmount(
            raw=raw, raw_text=str(raw), currency=currency,
            status="unrepresentable", amount_fen=None,
            yuan_text=format(value),
            reason=f"数字 {raw} 的小数超过两位，无法精确到分",
        )
    return ParsedAmount(
        raw=raw, raw_text=str(raw), currency=currency or CURRENCY_CNY,
        status="clear", amount_fen=_decimal_to_fen(value),
        yuan_text=format(value),
        reason="数字金额按元精确转换为分",
    )


def _candidate_from_separator(text: str, separator: str, as_decimal: bool) -> AmountCandidate | None:
    """对单个分隔符的写法生成一种解释候选。"""
    if as_decimal:
        normalized = text.replace(separator, ".")
        meaning = f"分隔符「{separator}」是小数点"
    else:
        normalized = text.replace(separator, "")
        meaning = f"分隔符「{separator}」是千分位符"
    try:
        value = Decimal(normalized)
    except InvalidOperation:
        return None
    if value < 0:
        return None
    fen = _decimal_to_fen(value)
    return AmountCandidate(
        label="小数解释" if as_decimal else "千分位解释",
        yuan=format(value), amount_fen=fen, meaning=meaning,
    )


def parse_amount(raw: Any, currency_hint: str | None = None) -> ParsedAmount:
    """把任意旧金额写法解析为整数分结果（不做歧义自动裁决）。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return ParsedAmount(raw=raw, raw_text="", currency=normalize_currency(currency_hint),
                            status="invalid", reason="金额为空")

    if isinstance(raw, bool):
        return ParsedAmount(raw=raw, raw_text=str(raw), currency=currency_hint,
                            status="invalid", reason="布尔值不是金额")
    if isinstance(raw, (int, float)):
        return _parse_numeric(raw, normalize_currency(currency_hint))

    if not isinstance(raw, str):
        return ParsedAmount(raw=raw, raw_text=str(raw), currency=currency_hint,
                            status="invalid", reason="金额类型不受支持")

    original = raw.strip()
    text, currency = _extract_currency(original, currency_hint)
    text = text.replace(" ", " ").strip()
    # 去掉残留的空白与千分位空格。
    text = re.sub(r"\s+", "", text)

    if not text or not _AMOUNT_CHARS.search(text):
        return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                            status="invalid", reason=f"无法从「{original}」识别金额数字")

    has_dot = "." in text
    has_comma = "," in text

    # 同时存在 . 与 ,：按“最后一个分隔符是小数点”的通行规则，
    # 另一个是千分位；若形态反常（如 1.500,50 欧洲写法）也能正确处理。
    if has_dot and has_comma:
        if text.rfind(".") > text.rfind(","):
            decimal_sep, group_sep = ".", ","
        else:
            decimal_sep, group_sep = ",", "."
        normalized = text.replace(group_sep, "").replace(decimal_sep, ".")
        try:
            value = Decimal(normalized)
        except InvalidOperation:
            return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                                status="invalid", reason=f"分隔符组合「{original}」无法解析")
        if value < 0:
            return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                                status="invalid", reason="应付金额不能为负")
        places = -value.as_tuple().exponent
        if places > 2:
            return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                                status="unrepresentable",
                                reason=f"「{original}」小数超过两位，无法精确到分")
        return ParsedAmount(
            raw=raw, raw_text=original, currency=currency or CURRENCY_CNY,
            status="clear", amount_fen=_decimal_to_fen(value), yuan_text=format(value),
            reason=f"按分隔符规则解析为 {format(value)}（{_decimal_to_fen(value)} 分）",
        )

    # 只有一种分隔符。
    sep = "." if has_dot else ("," if has_comma else None)
    if sep is None:
        try:
            value = Decimal(text)
        except InvalidOperation:
            return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                                status="invalid", reason=f"「{original}」不是合法数字")
        if value < 0:
            return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                                status="invalid", reason="应付金额不能为负")
        places = -value.as_tuple().exponent
        if places > 2:
            return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                                status="unrepresentable",
                                reason=f"「{original}」小数超过两位，无法精确到分")
        return ParsedAmount(
            raw=raw, raw_text=original, currency=currency or CURRENCY_CNY,
            status="clear", amount_fen=_decimal_to_fen(value), yuan_text=format(value),
            reason=f"纯数字按元解析为 {format(value)}",
        )

    # 单分隔符：取尾组位数判断是否“三位一组”的歧义形态。
    head, _, tail = text.partition(sep)
    tail_digits = re.sub(r"\D", "", tail)
    head_digits = re.sub(r"\D", "", head)

    if len(tail_digits) == 3 and head_digits and len(head_digits) <= 4:
        decimal_candidate = _candidate_from_separator(text, sep, as_decimal=True)
        group_candidate = _candidate_from_separator(text, sep, as_decimal=False)
        candidates = tuple(c for c in (decimal_candidate, group_candidate) if c)
        return ParsedAmount(
            raw=raw, raw_text=original, currency=currency,
            status="ambiguous", amount_fen=None,
            reason=(
                f"「{original}」的分隔符「{sep}」含义不明："
                "既可作小数点（金额很小），也可作千分位符（金额为整数千级）；"
                "在经办人补证前不得改写为正式应付"
            ),
            candidates=candidates,
        )

    # 尾组 1~2 位：按小数点处理，可精确到分。
    decimal_candidate = _candidate_from_separator(text, sep, as_decimal=True)
    if decimal_candidate is None:
        return ParsedAmount(raw=raw, raw_text=original, currency=currency,
                            status="invalid", reason=f"「{original}」无法解析")
    if len(tail_digits) > 2:
        return ParsedAmount(
            raw=raw, raw_text=original, currency=currency,
            status="unrepresentable",
            amount_fen=decimal_candidate.amount_fen,
            yuan_text=decimal_candidate.yuan,
            reason=f"「{original}」小数位超过两位，整数分协议无法无损落账",
        )
    return ParsedAmount(
        raw=raw, raw_text=original, currency=currency or CURRENCY_CNY,
        status="clear", amount_fen=decimal_candidate.amount_fen,
        yuan_text=decimal_candidate.yuan,
        reason=f"分隔符按小数点解析为 {decimal_candidate.yuan}（{decimal_candidate.amount_fen} 分）",
    )


def money_from_parsed(parsed: ParsedAmount, currency: str | None = None) -> Money:
    if not parsed.is_usable:
        raise ValueError(f"金额未确定，不能构造整数分金额：{parsed.reason}")
    code = currency or parsed.currency or CURRENCY_CNY
    return Money(parsed.amount_fen or 0, normalize_currency(code) or code)
