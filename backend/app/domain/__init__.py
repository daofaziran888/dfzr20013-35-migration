"""整数分金额协议（integer-fen/v1）领域内核。

存量合同金额“有数字也允许文本”，迁移后统一以**整数分**记账：
- 规范金额一律是 ``int`` 类型的分（``amount_fen``），币种使用 ISO 4217 代码；
- 原始写法（含歧义写法）原样保留在业务记录里，解析结果与原文分开存放；
- 分隔符含义无法确定的写法（如 ``1.500``）判定为 ``ambiguous``，
  给出全部候选解释，但**绝不**自动改写成正式应付金额。
"""
from __future__ import annotations

from app.domain.money import (
    FEN_PROTOCOL,
    CURRENCY_CNY,
    ParsedAmount,
    Money,
    parse_amount,
    format_fen,
    fen_to_yuan,
)

__all__ = [
    "FEN_PROTOCOL",
    "CURRENCY_CNY",
    "ParsedAmount",
    "Money",
    "parse_amount",
    "format_fen",
    "fen_to_yuan",
]
