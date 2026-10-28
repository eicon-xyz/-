"""观察差分：判断"上一次动作之后，屏幕到底有没有变"。

参考 mio-cua ``agent/diff.py``。它存在的理由写在 mio-cua 的 `agent/verify.py`
docstring 里 —— 那里的 ``observation_changed`` 只是"新观察里有元素"，是个
**假的**变化信号，真 diff 在 `agent/diff.py` 但**没接线**。HAJIMI 现在的
``state_changed`` 也是同一类近似：它只看目标控件自身属性（value 等）变没变，
看不到"整个界面发生了什么"。

本模块给出真正的差分，供两类用途：

1. **卡死判定**：连续 N 次动作后 diff 为空 → 动作没有产生任何可见效果，
   应当让模型换路，而不是继续重复（mio-cua 用 ``no_change >= 2``）。
2. **进度感知**：added/removed/text_changed 的描述可以直接进 hint，
   让模型知道"刚才那一步实际发生了什么"。

匹配口径（对齐 mio-cua）：``(element_type, text)`` 相同且 bbox 中心相距
``TOL_PX`` 以内视为同一元素；否则：
- 类型相同、位置相近但文本不同 → ``text_changed``（读数/标签刷新）
- 当前有、上次没有 → ``added``（新弹窗、新出现的列表项）
- 上次有、当前没有 → ``removed``（弹窗关闭、元素消失）

本模块是**纯函数**，不碰 UIA、不 import uia_bridge，可独立测试。
"""

from dataclasses import dataclass, field
from typing import List, Optional, Sequence

__all__ = ["TOL_PX", "Change", "ObservationDiff", "compute_diff", "has_changes", "summarize"]

# bbox 中心距离容差（像素）：同元素在两帧之间允许的小幅漂移
TOL_PX: int = 5


@dataclass(frozen=True)
class Change:
    kind: str                      # added | removed | text_changed
    element_id: Optional[str]
    description: str


@dataclass
class ObservationDiff:
    prev: Optional[Sequence[object]]
    current: Optional[Sequence[object]]
    changes: List[Change] = field(default_factory=list)


def _key(e) -> tuple:
    return (getattr(e, "element_type", "") or "", getattr(e, "text", "") or "")


def _role(e) -> str:
    return getattr(e, "element_type", "") or ""


def _center(bbox) -> tuple:
    try:
        left, top, width, height = bbox[0], bbox[1], bbox[2], bbox[3]
    except Exception:
        return (0.0, 0.0)
    return (left + width / 2.0, top + height / 2.0)


def _nearby(a, b, tol: int = TOL_PX) -> bool:
    ax, ay = _center(a)
    bx, by = _center(b)
    return abs(ax - bx) <= tol and abs(ay - by) <= tol


def _label(e) -> str:
    return (getattr(e, "text", "") or "").strip() or _role(e) or "unknown"


def compute_diff(prev, current) -> ObservationDiff:
    """两次观察的差分。``prev`` 为 None（首帧）时返回空 changes。"""
    if prev is None or current is None:
        return ObservationDiff(prev=prev, current=current, changes=[])

    prev_elements = list(prev)
    curr_elements = list(current)
    changes: List[Change] = []
    matched_prev = set()
    consumed_cur = set()

    # 1) 稳定匹配：(type, text) 相同且位置相近 -> 同一元素，无变化
    for ci, e in enumerate(curr_elements):
        for pi, p in enumerate(prev_elements):
            if pi in matched_prev:
                continue
            if _key(p) == _key(e) and _nearby(p.bbox, e.bbox):
                matched_prev.add(pi)
                consumed_cur.add(ci)
                break

    # 2) 文本变化：同类型、同位置，但文本不同（读数/标签刷新）
    for ci, e in enumerate(curr_elements):
        if ci in consumed_cur:
            continue
        for pi, p in enumerate(prev_elements):
            if pi in matched_prev:
                continue
            pt = getattr(p, "text", "") or ""
            et = getattr(e, "text", "") or ""
            if _role(p) == _role(e) and _nearby(p.bbox, e.bbox) and pt != et:
                matched_prev.add(pi)
                consumed_cur.add(ci)
                changes.append(Change("text_changed", getattr(e, "element_id", None),
                                      f"{_label(p)} -> {_label(e)}"))
                break

    # 3) 新增 / 消失
    for ci, e in enumerate(curr_elements):
        if ci not in consumed_cur:
            changes.append(Change("added", getattr(e, "element_id", None), _label(e)))
    for pi, p in enumerate(prev_elements):
        if pi not in matched_prev:
            changes.append(Change("removed", getattr(p, "element_id", None), _label(p)))

    return ObservationDiff(prev=prev, current=current, changes=changes)


def has_changes(diff: ObservationDiff) -> bool:
    return bool(diff is not None and diff.changes)


def summarize(diff: ObservationDiff, limit: int = 8) -> str:
    """给 LLM 看的一句话摘要；无变化时返回空串。"""
    if not has_changes(diff):
        return ""
    parts = []
    for c in diff.changes[:limit]:
        parts.append(f"{c.kind}:{c.description}")
    extra = len(diff.changes) - limit
    if extra > 0:
        parts.append(f"...+{extra}")
    return "变化(" + "; ".join(parts) + ")"
