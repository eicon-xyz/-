"""执行前确定性 grounding：把模型的动作意图落到 *当前* 桌面上再放行。

参考 mio-cua ``automation/grounding.py``，但语义按 HAJIMI 的执行模型改过：

* mio-cua 是 SendInput **坐标驱动**，所以它的 ``Grounder.resolve`` 返回
  ``(x, y)`` 供真键鼠去点。
* HAJIMI 是 UIA **句柄驱动**（``_handles[eid] -> control``，走 Invoke/
  ValuePattern/Select 等 pattern），动作根本不经过坐标。这里若也去解析坐标
  等于绕开自己的强路径去走弱路径。

所以本模块的职责是 **verify-before-act**：动作下发前重新读一遍 live UIA 树，
确认目标还在、没被遮挡到活动窗口外、且不歧义；不通过就拦下并给出可执行的
hint，让模型重新观察，而不是把一次错误的点击投出去。

三条设计约束（都来自 mio-cua 的教训）：

1. ``ambiguous`` 必须让模型 **replan**，不能当"可重试"处理 —— 两个一样的
   "确定"按钮，重试只会再错一次。因此 ``GroundingError.ambiguous=True`` 时
   错误码是 ``grounding_ambiguous``，且调用方不应走 Recover。
2. live 桌面读不到时 **降级放行**（返回 None），不拦。否则 UIA 抖动会让
   每一次点击都失败，比误点还糟。
3. live 源必须用临时 store 读，绝不污染 ``UIABridge._last_controls`` ——
   那个字典是 element_id → 控件的句柄表，打乱它等于让模型手里所有 id 作废。

本模块不 import uia_bridge（避免循环依赖），bridge 以 duck typing 传入：
只需要 ``_snapshot_into(store)`` 与 ``target_window()`` 两个方法。
"""

from typing import Any, List, Optional, Tuple

from server.models.schemas import UIElement

__all__ = ["Grounder", "GroundingError"]


class GroundingError(Exception):
    """动作无法安全落到当前桌面。

    ``ambiguous`` 标出"多个候选同样匹配"的情况（例如两个同名按钮）。这类
    失败应当让模型换一个更具体的目标重新规划，而不是原地重试。
    """

    def __init__(self, message: str = "", *, ambiguous: bool = False):
        super().__init__(message)
        self.ambiguous = ambiguous

    @property
    def code(self) -> str:
        return "grounding_ambiguous" if self.ambiguous else "grounding_unresolved"


def _center(bbox: List[float]) -> Tuple[float, float]:
    left, top, width, height = bbox[0], bbox[1], bbox[2], bbox[3]
    return left + width / 2.0, top + height / 2.0


def _contains(bbox: List[float], x: float, y: float) -> bool:
    left, top, width, height = bbox[0], bbox[1], bbox[2], bbox[3]
    return left <= x <= left + width and top <= y <= top + height


def _area(e: UIElement) -> float:
    return float(e.bbox[2]) * float(e.bbox[3])


class Grounder:
    """执行前 live 校验。默认关闭（``enabled=False``）以便 A/B。"""

    # 两个候选中心距离差 <= TIE_PX 视为并列 -> 歧义（mio-cua 取 4px）
    TIE_PX: float = 4.0

    def __init__(self, bridge: Any, enabled: bool = False):
        self._bridge = bridge
        self.enabled = enabled

    # -- live 源 --------------------------------------------------------
    def _live(self) -> List[UIElement]:
        """读 live UIA 树。

        传临时 store，保证 ``UIABridge._last_controls``（element_id → 控件
        句柄表）不被打乱。读失败返回 []，由调用方按"降级放行"处理。
        """
        if self._bridge is None:
            return []
        try:
            return list(self._bridge._snapshot_into({}) or [])
        except Exception:
            return []

    def _win_rect(self) -> Optional[List[float]]:
        """活动窗口 rect —— 必须与 live 元素同源。

        优先用 ``bridge.live_window_rect()``，它与 ``_snapshot_into`` 取同一个
        前台窗口。回退到 ``target_window()`` 只在拿不到时发生：后者可能是
        "钉住的目标"或"上一次 snapshot 的窗口"，与本次 live 元素不同源会误判
        （弹出模态对话框时尤其明显：元素来自对话框，rect 却还是主窗口）。
        """
        if self._bridge is None:
            return None
        getter = getattr(self._bridge, "live_window_rect", None)
        if callable(getter):
            try:
                rect = getter()
            except Exception:
                rect = None
            if rect and len(rect) >= 4:
                return list(rect)
        try:
            tw = self._bridge.target_window()
        except Exception:
            return None
        if not tw:
            return None
        rect = tw.get("rect")
        return list(rect) if rect and len(rect) >= 4 else None

    # -- 匹配 -----------------------------------------------------------
    def _match_live(self, ref: UIElement, live: List[UIElement]) -> Optional[UIElement]:
        """在 live 树里找与 ``ref`` 对应的元素。

        有文本时先按 ``(text)`` 收窄候选池，再按 bbox 中心最近选出最优；
        没有文本时直接在全部候选里取最近。若有两个候选中心距离差在
        ``TIE_PX`` 以内（且它们的中心并不相同），判定为歧义并抛出 —— 这种
        情况猜哪一个都可能错，必须让模型换更具体的目标。

        与 mio-cua 的一处**刻意偏离**：mio-cua 在文本匹配不到时会退化成
        ``pool = candidates``（取几何最近的元素）。对纯坐标驱动那没问题，
        但在这里意味着"找不到'确定'按钮就去点离它最近的那个控件"——一次
        确定的错误放行。所以本实现在 ``ref`` 有文本而 live 里**完全没有**
        同名元素时直接判失败，要求模型重新观察。
        """
        if not live:
            return None
        rcx, rcy = _center(ref.bbox)
        ref_text = (ref.text or "").strip()
        if ref_text:
            pool = [e for e in live if (e.text or "").strip() == ref_text]
            if not pool:
                raise GroundingError(
                    f"目标 {ref_text!r} 在当前桌面上已不存在（可能窗口已切换、"
                    f"内容已刷新或该控件是动态生成的）。请重新观察后再操作。"
                )
        else:
            pool = live

        best: Optional[UIElement] = None
        best_d: Optional[float] = None
        tie_count = 0
        for e in pool:
            if not e.bbox or len(e.bbox) < 4:
                continue
            lcx, lcy = _center(e.bbox)
            d = (lcx - rcx) ** 2 + (lcy - rcy) ** 2
            if best_d is None or d < best_d:
                best, best_d, tie_count = e, d, 1
            elif abs(d - best_d) <= (self.TIE_PX ** 2):
                tie_count += 1

        if best is None:
            return None
        if tie_count > 1 and len({_center(e.bbox) for e in pool if e.bbox}) > 1:
            raise GroundingError(
                f"目标 {ref_text or ref.element_id!r} 在当前桌面上匹配到 "
                f"{tie_count} 个位置几乎相同的元素，无法安全选定其一；"
                f"请改用更具体的目标（带父容器 / 唯一文本）",
                ambiguous=True,
            )
        return best

    def _hit_test(self, x: float, y: float, live: List[UIElement]) -> Optional[UIElement]:
        """(x, y) 处最上层的可交互元素：包含该点且面积最小者。"""
        hits = [e for e in live if e.bbox and len(e.bbox) >= 4 and _contains(e.bbox, x, y)]
        if not hits:
            return None
        return min(hits, key=_area)

    # -- 对外 -----------------------------------------------------------
    def verify_element(self, ref: Optional[UIElement]) -> Optional[UIElement]:
        """校验 element_id 指向的目标在 live 桌面上仍可安全操作。

        返回匹配到的 live 元素；live 读不到时返回 ``None`` 表示"降级放行"。
        校验不通过抛 ``GroundingError``。
        """
        if ref is None:
            return None
        live = self._live()
        if not live:
            return None  # 桌面读不到 -> 降级，不拦
        matched = self._match_live(ref, live)
        if matched is None:
            label = (ref.text or "").strip() or ref.element_id
            raise GroundingError(
                f"目标 {label!r} 在当前桌面上已找不到（窗口可能被切换、关闭或内容刷新）。"
                f"请重新观察后再操作。"
            )
        rect = self._win_rect()
        if rect is not None:
            cx, cy = _center(matched.bbox)
            if not _contains(rect, cx, cy):
                label = (ref.text or "").strip() or ref.element_id
                raise GroundingError(
                    f"目标 {label!r} 落在当前活动窗口之外（可能被遮挡或最小化）。"
                    f"请先聚焦目标窗口。"
                )
        return matched

    def verify_coords(self, x: float, y: float) -> Optional[UIElement]:
        """校验坐标点击：(x, y) 在活动窗口内且命中有元素。

        返回命中的元素（可能 None，表示降级放行）。不通过抛 ``GroundingError``。
        """
        live = self._live()
        rect = self._win_rect()
        if rect is not None and not _contains(rect, x, y):
            raise GroundingError(
                f"点击坐标 ({int(x)}, {int(y)}) 落在当前活动窗口之外。"
            )
        if not live:
            return None
        top = self._hit_test(x, y, live)
        if top is None:
            raise GroundingError(
                f"点击坐标 ({int(x)}, {int(y)}) 处没有任何可交互元素（点在空白处）。"
            )
        return top
