"""确定性恢复：动作失败后做一次 *有依据* 的补救，而不是盲目重试。

参考 mio-cua ``agent/recover.py``。它的策略刻意很朴素 —— 失败后把目标窗口
拉回前台（多数失败其实是"点击打到了别的窗口"），然后原样重发一次，每个动作
最多重试 ``max_retries`` 次。朴素但有效，因为它是**确定性**的：不依赖模型
再猜一次。

本模块额外加了 HAJIMI 需要的一条纪律：**不是所有失败都能靠重发解决**。

``NON_RECOVERABLE`` 里的错误码重发一万次也是同一个结果，重发只会让模型
在错误的路上多走几步、把步数预算烧光（这正是 240s 超时的成因之一）：

* ``grounding_ambiguous``：目标本身有歧义，必须换更具体的目标（replan），
  重发只会再错一次 —— mio-cua 在 loop 里用
  ``retryable = not getattr(e, "ambiguous", False)`` 表达同一条规则。
* ``permit_required``：许可门没开，重发不会让许可出现。
* ``element_stale``：控件句柄已失效，必须先重新观察拿到新 id。
* ``unknown_tool`` / ``tool_exception``：参数或实现问题。

默认关闭（``enabled=False``），便于与现状 A/B 对比。
"""

import time
from typing import Any, Callable, Dict, Optional

__all__ = ["Recovery"]

# 可以靠"前台拉回 + 原样重发"补救的动作
RECOVERABLE_TOOLS = frozenset({
    "click", "double_click", "right_click",
    "type_text", "paste_text", "press_key", "set_range", "scroll",
})

# 重发无用：必须换策略（replan / 重新观察 / 开许可）
NON_RECOVERABLE_CODES = frozenset({
    "grounding_ambiguous",
    "permit_required",
    "element_stale",
    "unknown_tool",
    "tool_exception",
    "action_ambiguous",
})


class Recovery:
    def __init__(
        self,
        dispatch: Callable[[str, Dict[str, Any]], Dict[str, Any]],
        focus: Optional[Callable[[], None]] = None,
        max_retries: int = 2,
        wait_s: float = 0.5,
        enabled: bool = False,
        verify_context: Optional[Callable[[], bool]] = None,
    ):
        self.dispatch = dispatch
        self.focus = focus
        self.max_retries = max_retries
        self.wait_s = wait_s
        self.enabled = enabled
        # 上下文不变量（mio-cua _check_context）：focus 之后、重发之前，
        # 验证目标上下文没漂（用**进程名**，标题会骗人）。返回 False =
        # 目标已换，原样重发等于把动作打到别的应用里，跳过恢复。
        # 拿不到信息时应返回 True（fail-open，恢复本来就是尽力而为）。
        self.verify_context = verify_context
        self._retries: Dict[str, int] = {}

    @staticmethod
    def _sig(tool_name: str, tool_args: Dict[str, Any]) -> str:
        return f"{tool_name}({sorted((tool_args or {}).items(), key=lambda kv: kv[0])})"

    def should_recover(self, tool_name: str, result: Dict[str, Any]) -> bool:
        if not self.enabled or tool_name not in RECOVERABLE_TOOLS:
            return False
        if not isinstance(result, dict) or result.get("success"):
            return False
        if (result.get("error_code") or "") in NON_RECOVERABLE_CODES:
            return False
        return True

    def recover(
        self,
        tool_name: str,
        tool_args: Dict[str, Any],
        result: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """尝试补救一次；返回新结果，或 None 表示"没有补救，沿用原结果"。"""
        if not self.should_recover(tool_name, result):
            return None
        sig = self._sig(tool_name, tool_args)
        n = self._retries.get(sig, 0)
        if n >= self.max_retries:
            return None
        self._retries[sig] = n + 1

        if self.focus is not None:
            try:
                self.focus()
            except Exception:
                pass
        if self.wait_s:
            time.sleep(self.wait_s)
        # focus 之后目标上下文可能已经漂了（动作失败的原因可能正是窗口被
        # 切走）。先验证再重发；不等上下文时原样重发（fail-open）。
        if self.verify_context is not None:
            try:
                ctx_ok = self.verify_context()
            except Exception:
                ctx_ok = True
            if not ctx_ok:
                skipped = dict(result)
                skipped["recovery_skipped"] = "context_mismatch"
                skipped["hint"] = (
                    "已跳过确定性重发：focus 之后目标上下文已变化"
                    "（前台进程与动作下发时不一致），原样重发会把动作打到别的"
                    "应用里。请 get_screen_info 重新观察后再决策。"
                )
                if skipped.get("error"):
                    skipped["error"] = (
                        str(skipped["error"]) + "; recovery skipped: context mismatch"
                    )
                return skipped

        try:
            retry = self.dispatch(tool_name, dict(tool_args or {}))
        except Exception as exc:
            return dict(result, error=f"{result.get('error')}; recovery raised {exc}")

        if isinstance(retry, dict):
            retry = dict(retry)
            retry["recovered"] = True
            retry["recovery_attempt"] = n + 1
            return retry
        return None
