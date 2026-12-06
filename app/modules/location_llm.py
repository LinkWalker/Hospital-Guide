"""位置搜索词的模型规范化。

只做“把口语整理成地图可搜索的地点名”，不判断医院、不诊断。
模型失败或输出异常时，调用方继续使用原始输入。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


def normalize_location_query(text: str, llm=None) -> Tuple[str, bool]:
    original = str(text or "").strip()
    if not original or not llm or getattr(llm, "is_mock", True):
        return original, False
    messages = [
        {
            "role": "system",
            "content": (
                "你是福州医院导诊系统的地点搜索词规范化器。"
                "只把用户口语整理成高德地图可以搜索的地点名，不回答其他问题。"
                "保留院区、校区、门、楼等限定词；用户只给简称时可以补全常见机构名；"
                "无法判断时原样返回，不要编造地点。"
                "只输出 JSON：{\"query\":\"...\",\"confidence\":0.0}。"
            ),
        },
        {"role": "user", "content": "用户输入：" + original},
    ]
    try:
        content = llm.chat_json(messages, max_tokens=100, timeout=6.0)
        if not content:
            return original, False
        start, end = content.find("{"), content.rfind("}")
        data = json.loads(content[start:end + 1]) if start != -1 and end != -1 else {}
        query = str(data.get("query") or "").strip()
        query = re.sub(r"[\r\n]+", " ", query).strip()
        if not query or len(query) > 80:
            return original, False
        if "http" in query.lower() or any(ch in query for ch in "<>{}"):
            return original, False
        if query == original:
            return original, False
        return query, True
    except Exception as exc:  # noqa: BLE001 - 定位失败必须回退原输入
        logger.warning("位置搜索词规范化失败，使用原输入：%s: %s", type(exc).__name__, exc)
        return original, False
