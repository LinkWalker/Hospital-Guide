"""Agent 执行轨迹（Trace）记录器。

用途：把导诊流程拆成可观察的步骤，每步记录
    工具名（tool）、参数（params）、耗时（duration_ms）、结果（result）、状态（status）。

两个消费方：
1. POST /api/v1/chat       —— 一次性返回完整 trace 数组；
2. POST /api/v1/chat/stream —— 每步完成即通过 SSE 推送一条 step 事件。

设计约束：
- trace 是**旁路观测**，任何记录失败都不能影响导诊主流程；
- 参数与结果里的长文本统一裁剪，避免响应体膨胀（前端也不需要全文）；
- 耗时用 time.perf_counter() 计算，单位毫秒，保留 2 位小数。
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

# 单条字符串在 trace 里的最大长度；超出截断并加省略号
_MAX_TEXT = 120
# 列表类结果最多保留的条目数
_MAX_ITEMS = 8


def _clip_text(value: str, limit: int = _MAX_TEXT) -> str:
    value = value or ""
    return value if len(value) <= limit else value[:limit] + "…"


def _shrink(value: Any, depth: int = 0) -> Any:
    """把任意结构裁剪成适合放进 trace 的精简形式。"""
    if depth > 3:
        return "…"
    if isinstance(value, str):
        return _clip_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _shrink(v, depth + 1) for k, v in list(value.items())[:12]}
    if isinstance(value, (list, tuple, set)):
        items = [_shrink(v, depth + 1) for v in list(value)[:_MAX_ITEMS]]
        if len(value) > _MAX_ITEMS:
            items.append(f"…共{len(value)}项")
        return items
    return _clip_text(str(value))


class TraceRecorder:
    """按顺序收集步骤，生成前端可直接渲染的轨迹数组。"""

    def __init__(self) -> None:
        self._steps: List[Dict[str, Any]] = []
        self._started_at = time.perf_counter()
        self._seq = 0

    # ------------------------------------------------------------------
    @contextmanager
    def step(
        self,
        name: str,
        tool: str,
        params: Optional[Dict[str, Any]] = None,
        note: str = "",
    ):
        """with 语句记录一步：自动计时，异常也不会吞掉（只标记 status=error）。

        用法：
            with rec.step("意图识别", "nlu.extract", {"text": msg}) as s:
                s["result"] = {...}
        """
        self._seq += 1
        record: Dict[str, Any] = {
            "step": self._seq,
            "name": name,
            "tool": tool,
            "status": "ok",
            "duration_ms": 0.0,
            "params": _shrink(params or {}),
            "result": {},
            "note": note,
        }
        started = time.perf_counter()
        try:
            yield record
        except Exception as exc:  # noqa: BLE001 - 记录失败不能影响主流程
            record["status"] = "error"
            record["result"] = {"error": type(exc).__name__, "message": _clip_text(str(exc))}
            raise
        finally:
            record["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
            self._steps.append(record)

    def skip(self, name: str, tool: str, reason: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """记录一个被跳过/未启用的步骤（例如未配置坐标时的医院检索）。

        如实标注比省略更能反映真实执行情况，也方便答辩时解释边界。
        """
        self._seq += 1
        record = {
            "step": self._seq,
            "name": name,
            "tool": tool,
            "status": "skipped",
            "duration_ms": 0.0,
            "params": _shrink(params or {}),
            "result": {"reason": reason},
            "note": "",
        }
        self._steps.append(record)
        return record

    # ------------------------------------------------------------------
    def to_list(self) -> List[Dict[str, Any]]:
        return list(self._steps)

    @property
    def total_ms(self) -> float:
        return round((time.perf_counter() - self._started_at) * 1000, 2)

    def __len__(self) -> int:
        return len(self._steps)
