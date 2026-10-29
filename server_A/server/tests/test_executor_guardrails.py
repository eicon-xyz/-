"""确定性护栏（grounding / recovery）的行为测试。

对应的生产语义见 executor/grounding.py 与 executor/recovery.py 的模块 docstring。
这里刻意用假 bridge，不碰真实桌面 —— 护栏必须是纯可测的纯逻辑。
"""
import pytest

from server.models.schemas import UIElement
from server.services.executor.diff import compute_diff, has_changes, summarize
from server.services.executor.grounding import GroundingError, Grounder
from server.services.executor.recovery import Recovery


def _el(eid, bbox, text="", etype="button"):
    return UIElement(
        element_id=eid, bbox=list(bbox), element_type=etype,
        text=text, confidence=0.9,
    )


class _FakeBridge:
    """只需要 _snapshot_into(store) 与 target_window() 两个方法。"""

    def __init__(self, elements, rect=None, raise_on_snapshot=False, live_rect=None):
        self._els = elements
        self._rect = rect
        self._live_rect = live_rect
        self._raise = raise_on_snapshot
        self._last_controls = {}          # 护栏绝不能写它
        self._ui_cache = {}
        self._last_window_title = "Fake"

    def _snapshot_into(self, store):
        if self._raise:
            raise RuntimeError("uia unavailable")
        return list(self._els)

    def live_window_rect(self):
        return list(self._live_rect) if self._live_rect else None

    def target_window(self):
        return {"rect": self._rect, "title": "Fake"} if self._rect else None


# ── Grounder ────────────────────────────────────────────────────────────

def test_live_unreadable_degrades_to_pass():
    """live 读不到时必须放行：UIA 抖动不该让每次点击都失败。"""
    g = Grounder(_FakeBridge([], raise_on_snapshot=True), enabled=True)
    assert g.verify_element(_el("1", [0, 0, 10, 10], "OK")) is None


def test_no_live_elements_degrades_to_pass():
    g = Grounder(_FakeBridge([]), enabled=True)
    assert g.verify_element(_el("1", [0, 0, 10, 10], "OK")) is None


def test_matching_target_passes_and_returns_live_element():
    live = [_el("1", [0, 0, 10, 10], "确定")]
    g = Grounder(_FakeBridge(live), enabled=True)
    got = g.verify_element(_el("1", [0, 0, 10, 10], "确定"))
    assert got is not None and got.element_id == "1"


def test_ambiguous_target_raises_with_ambiguous_flag():
    """两个中心几乎相同的同名元素 = 歧义，必须要求 replan 而不是猜。"""
    live = [_el("1", [0, 0, 10, 10], "确定"), _el("2", [1, 1, 10, 10], "确定")]
    g = Grounder(_FakeBridge(live), enabled=True)
    with pytest.raises(GroundingError) as ei:
        g.verify_element(_el("1", [0, 0, 10, 10], "确定"))
    assert ei.value.ambiguous is True
    assert ei.value.code == "grounding_ambiguous"


def test_clearly_separated_same_text_is_not_ambiguous():
    """同名但位置分得很开 —— 不算歧义，取最近的那个。"""
    live = [_el("1", [0, 0, 10, 10], "确定"), _el("2", [500, 500, 10, 10], "确定")]
    g = Grounder(_FakeBridge(live), enabled=True)
    got = g.verify_element(_el("1", [0, 0, 10, 10], "确定"))
    assert got is not None and got.element_id == "1"


def test_target_outside_active_window_raises():
    live = [_el("1", [900, 900, 10, 10], "确定")]
    g = Grounder(_FakeBridge(live, rect=[0, 0, 800, 600]), enabled=True)
    with pytest.raises(GroundingError) as ei:
        g.verify_element(_el("1", [900, 900, 10, 10], "确定"))
    assert ei.value.ambiguous is False
    assert ei.value.code == "grounding_unresolved"


def test_target_gone_raises():
    """观察过但 live 里已完全没有近似元素 -> 要求重新观察。"""
    live = [_el("9", [400, 400, 10, 10], "别的按钮")]
    g = Grounder(_FakeBridge(live, rect=[0, 0, 800, 600]), enabled=True)
    with pytest.raises(GroundingError):
        g.verify_element(_el("1", [0, 0, 10, 10], "确定"))


def test_window_rect_prefers_live_source_over_pinned_target():
    """窗口 rect 必须与 live 元素同源。

    典型错配：弹出"打开"对话框后前台已切成对话框（live 元素来自对话框），
    而 target_window() 还是主窗口 -> 对话框里的按钮全被判"落在活动窗口之外"。
    live_window_rect() 存在时必须优先用它。
    """
    # 主窗口 rect 不含对话框按钮，但 live rect（对话框）含
    b = _FakeBridge([_el("1", [200, 200, 10, 10], "打开(O)")],
                    rect=[0, 0, 100, 100], live_rect=[150, 150, 300, 300])
    g = Grounder(b, enabled=True)
    assert g.verify_element(_el("1", [200, 200, 10, 10], "打开(O)")) is not None


def test_window_rect_falls_back_to_target_window():
    """拿不到 live rect 时回退到 target_window()（不因此放行）。"""
    b = _FakeBridge([_el("1", [200, 200, 10, 10], "打开(O)")],
                    rect=[0, 0, 100, 100], live_rect=None)
    g = Grounder(b, enabled=True)
    with pytest.raises(GroundingError):
        g.verify_element(_el("1", [200, 200, 10, 10], "打开(O)"))


def test_grounding_does_not_pollute_handle_table():
    """live 源必须走临时 store，不能动 _last_controls。"""
    b = _FakeBridge([_el("1", [0, 0, 10, 10], "确定")])
    Grounder(b, enabled=True).verify_element(_el("1", [0, 0, 10, 10], "确定"))
    assert b._last_controls == {}


def test_verify_coords_outside_window_raises():
    g = Grounder(_FakeBridge([], rect=[0, 0, 800, 600]), enabled=True)
    with pytest.raises(GroundingError):
        g.verify_coords(900, 900)


def test_verify_coords_hits_topmost_element():
    """hit-test 取包含该点且面积最小者（最上层）。"""
    outer = _el("1", [0, 0, 100, 100], "容器", etype="other")
    inner = _el("2", [10, 10, 20, 20], "按钮")
    g = Grounder(_FakeBridge([outer, inner], rect=[0, 0, 800, 600]), enabled=True)
    assert g.verify_coords(20, 20).element_id == "2"


def test_verify_coords_on_empty_space_raises():
    """live 读得到、但该点没有任何元素 -> 点在空白处，拦下。

    注意：live 读不到（空列表）时是"降级放行"（见
    test_no_live_elements_degrades_to_pass），两者语义不同。
    """
    g = Grounder(_FakeBridge([_el("1", [0, 0, 10, 10], "按钮")],
                             rect=[0, 0, 800, 600]), enabled=True)
    with pytest.raises(GroundingError):
        g.verify_coords(500, 500)


# ── Recovery ────────────────────────────────────────────────────────────

def test_ambiguous_is_never_retried():
    """歧义重发一万次也是同一个结果 —— 必须 replan。"""
    calls = []

    def dispatch(n, a):
        calls.append(n)
        return {"success": False}

    r = Recovery(dispatch=dispatch, enabled=True)
    out = r.recover("click", {"element_id": "1"},
                    {"success": False, "error_code": "grounding_ambiguous"})
    assert out is None and calls == []


def test_permit_required_is_never_retried():
    calls = []
    r = Recovery(dispatch=lambda n, a: calls.append(n) or {"success": False}, enabled=True)
    out = r.recover("press_key", {"keys": "ctrl+n"},
                    {"success": False, "error_code": "permit_required"})
    assert out is None and calls == []


def test_non_recoverable_tool_is_skipped():
    calls = []
    r = Recovery(dispatch=lambda n, a: calls.append(n) or {"success": False}, enabled=True)
    out = r.recover("get_screen_info", {}, {"success": False, "error_code": "unknown_error"})
    assert out is None and calls == []


def test_success_is_not_recovered():
    calls = []
    r = Recovery(dispatch=lambda n, a: calls.append(n) or {"success": True}, enabled=True)
    assert r.recover("click", {"element_id": "1"}, {"success": True}) is None
    assert calls == []


def test_retryable_failure_is_retried_once_then_marked():
    focused = []
    calls = []

    def dispatch(n, a):
        calls.append((n, dict(a)))
        return {"success": True, "action_summary": "ok"}

    r = Recovery(dispatch=dispatch, focus=lambda: focused.append(1),
                 max_retries=2, wait_s=0, enabled=True)
    out = r.recover("click", {"element_id": "1"},
                    {"success": False, "error_code": "pattern_failed"})
    assert out is not None and out["success"] is True
    assert out["recovered"] is True and out["recovery_attempt"] == 1
    assert focused == [1] and len(calls) == 1


def test_retries_are_capped():
    calls = []
    r = Recovery(dispatch=lambda n, a: calls.append(n) or {"success": False},
                 max_retries=2, wait_s=0, enabled=True)
    bad = {"success": False, "error_code": "pattern_failed"}
    for _ in range(5):
        r.recover("click", {"element_id": "1"}, bad)
    assert len(calls) == 2  # 同一签名最多 2 次


def test_disabled_recovery_does_nothing():
    calls = []
    r = Recovery(dispatch=lambda n, a: calls.append(n) or {"success": True},
                 enabled=False)
    assert r.recover("click", {"element_id": "1"},
                     {"success": False, "error_code": "pattern_failed"}) is None
    assert calls == []


# ── 观察差分 ────────────────────────────────────────────────────────────

def test_first_observation_has_no_changes():
    d = compute_diff(None, [_el("1", [0, 0, 10, 10], "A")])
    assert d.changes == [] and has_changes(d) is False


def test_identical_frames_have_no_changes():
    els = [_el("1", [0, 0, 10, 10], "A"), _el("2", [20, 20, 10, 10], "B")]
    d = compute_diff(els, [_el("1", [0, 0, 10, 10], "A"), _el("2", [20, 20, 10, 10], "B")])
    assert d.changes == []


def test_small_drift_is_not_a_change():
    """同元素在两帧间抖了 3px —— 不该被算成变化，否则 no_change 永远为 0。"""
    d = compute_diff([_el("1", [0, 0, 10, 10], "A")],
                     [_el("1", [3, 3, 10, 10], "A")])
    assert d.changes == []


def test_new_element_is_added():
    d = compute_diff([_el("1", [0, 0, 10, 10], "A")],
                     [_el("1", [0, 0, 10, 10], "A"), _el("2", [50, 50, 10, 10], "保存")])
    assert [(c.kind, c.element_id) for c in d.changes] == [("added", "2")]


def test_vanished_element_is_removed():
    d = compute_diff([_el("1", [0, 0, 10, 10], "A"), _el("2", [50, 50, 10, 10], "弹窗")],
                     [_el("1", [0, 0, 10, 10], "A")])
    assert [(c.kind, c.description) for c in d.changes] == [("removed", "弹窗")]


def test_text_change_is_detected():
    """同一位置的读数刷新（如计算器 0 -> 7）属于变化。"""
    d = compute_diff([_el("1", [0, 0, 10, 10], "0", etype="text")],
                     [_el("1", [0, 0, 10, 10], "7", etype="text")])
    assert [c.kind for c in d.changes] == ["text_changed"]
    assert "0 -> 7" in d.changes[0].description


def test_summarize_is_empty_when_nothing_changed():
    d = compute_diff([_el("1", [0, 0, 10, 10], "A")], [_el("1", [0, 0, 10, 10], "A")])
    assert summarize(d) == ""


def test_summarize_describes_changes():
    d = compute_diff([], [_el("1", [0, 0, 10, 10], "保存")])
    assert "added" in summarize(d) and "保存" in summarize(d)


# ── 观察差分：投影 dict 口径（get_screen_info 给 LLM 的格式） ────────────


def _proj(eid, bbox, name="", etype="button"):
    return {"id": eid, "bbox": list(bbox), "name": name, "type": etype}


def test_diff_accepts_projection_dicts():
    """投影 dict（type/name/bbox）与 UIElement 两种输入必须同口径。"""
    prev = [_proj("1", [0, 0, 10, 10], "A")]
    curr = [prev[0], _proj("2", [50, 50, 10, 10], "保存")]
    d = compute_diff(prev, curr)
    assert [(c.kind, c.element_id) for c in d.changes] == [("added", "2")]


def test_diff_mixes_projection_and_element_inputs():
    d = compute_diff([_el("1", [0, 0, 10, 10], "0", etype="text")],
                     [_proj("u1", [0, 0, 10, 10], "7", etype="text")])
    assert [c.kind for c in d.changes] == ["text_changed"]


def test_diff_tolerates_missing_bbox():
    """投影里 bbox 缺失（感知兜底路径）不炸、不误报。"""
    d = compute_diff([{"id": "1", "name": "A", "type": "button"}],
                     [{"id": "1", "name": "A", "type": "button"}])
    assert d.changes == []


# ── no_change 卡死判定（_LoopDetector + DIFF_ENABLED） ──────────────────


class _Det:
    """构造开了 DIFF 的检测器，绕开 settings 启动期快照。"""

    def __init__(self, monkeypatch):
        from server.services.executor import agent as agent_mod

        monkeypatch.setattr(agent_mod, "_DIFF_ENABLED", True)
        self.mod = agent_mod
        self.det = agent_mod._LoopDetector()


def test_no_change_counts_consecutive_empty_diffs(monkeypatch):
    t = _Det(monkeypatch)
    obs = [_proj("1", [0, 0, 10, 10], "A")]
    t.det.record_observation(obs)  # 首帧：不计数
    assert t.det.no_change_streak() == 0
    t.det.record_observation(list(obs))
    assert t.det.no_change_streak() == 1
    t.det.record_observation(list(obs))
    assert t.det.no_change_streak() == 2
    assert "没有任何元素级变化" in t.det.build_nudge()
    assert t.det.events["no_change"] == 1  # 越界只记一次，不重复计数


def test_change_resets_no_change_and_gives_note(monkeypatch):
    t = _Det(monkeypatch)
    t.det.record_observation([_proj("1", [0, 0, 10, 10], "A")])
    t.det.record_observation([_proj("1", [0, 0, 10, 10], "A")])
    assert t.det.no_change_streak() == 1
    t.det.record_observation(
        [_proj("1", [0, 0, 10, 10], "A"), _proj("2", [60, 60, 10, 10], "弹窗")]
    )
    assert t.det.no_change_streak() == 0
    assert "弹窗" in t.det.last_diff_note()
    assert "变化" in t.det.build_nudge()


def test_diff_disabled_is_inert(monkeypatch):
    from server.services.executor import agent as agent_mod

    monkeypatch.setattr(agent_mod, "_DIFF_ENABLED", False)
    det = agent_mod._LoopDetector()
    obs = [_proj("1", [0, 0, 10, 10], "A")]
    det.record_observation(obs)
    det.record_observation(list(obs))
    det.record_observation(list(obs))
    assert det.no_change_streak() == 0
    assert det.last_diff_note() == ""
    assert "没有任何元素级变化" not in det.build_nudge()


def test_diff_failure_is_swallowed(monkeypatch):
    """compute_diff 抛异常（脏投影/脏对象）不能拖垮指纹停滞检测。"""
    t = _Det(monkeypatch)

    def boom(prev, cur):
        raise RuntimeError("dirty projection")

    monkeypatch.setattr(t.mod, "compute_diff", boom)
    t.det.record_observation([_proj("1", [0, 0, 10, 10], "A")])
    t.det.record_observation([_proj("2", [60, 60, 10, 10], "弹窗")])
    # 指纹路径正常推进（obs 变了 → same_obs 归零），diff 异常被吞
    assert t.det._same_obs == 0
    assert t.det.last_diff_note() == ""
    assert t.det.no_change_streak() == 0


# ── 未确认编辑闸门（mio-cua _unconfirmed_edit） ─────────────────────────


def _agent(monkeypatch):
    from server.services.executor import agent as agent_mod

    monkeypatch.setattr(agent_mod, "_EDIT_CONFIRM_ENABLED", True)
    return agent_mod.ExecutionAgent()


def test_done_rejected_right_after_typing(monkeypatch):
    a = _agent(monkeypatch)
    a._action_evidence = [
        {"tool": "type_text", "target": "文件名输入框", "state_changed": True,
         "verified": True, "via": None},
    ]
    a._observation_count = 1
    rej = a._gate_mark_step_done("done", "输入框 value 已变化，步骤完成")
    assert rej is not None
    assert rej["error_code"] == "done_unconfirmed_edit"
    assert "提交" in rej["hint"]


def test_done_passes_after_enter(monkeypatch):
    a = _agent(monkeypatch)
    a._action_evidence = [
        {"tool": "type_text", "target": "文件名输入框", "state_changed": True,
         "verified": True, "via": None},
        {"tool": "press_key", "target": "enter", "state_changed": False,
         "verified": True, "via": None},
    ]
    a._observation_count = 1
    assert a._gate_mark_step_done("done", "输入后已回车确认") is None


def test_done_gate_second_call_release(monkeypatch):
    """防死锁：第二次 mark_step_done 必须放行（沿用 done gate 规则）。"""
    a = _agent(monkeypatch)
    a._action_evidence = [
        {"tool": "type_text", "target": "搜索框", "state_changed": True,
         "verified": True, "via": None},
    ]
    a._observation_count = 1
    assert a._gate_mark_step_done("done", "x" * 10) is not None
    assert a._gate_mark_step_done("done", "x" * 10) is None


def test_unconfirmed_edit_gate_disabled(monkeypatch):
    from server.services.executor import agent as agent_mod

    monkeypatch.setattr(agent_mod, "_EDIT_CONFIRM_ENABLED", False)
    a = agent_mod.ExecutionAgent()
    a._action_evidence = [
        {"tool": "type_text", "target": "搜索框", "state_changed": True,
         "verified": True, "via": None},
    ]
    a._observation_count = 1
    # state_changed=true 的强证据本来就该放行；闸门关闭时不额外拦
    assert a._gate_mark_step_done("done", "x" * 10) is None


def test_click_counts_as_confirmation(monkeypatch):
    a = _agent(monkeypatch)
    a._action_evidence = [
        {"tool": "type_text", "target": "搜索框", "state_changed": True,
         "verified": True, "via": None},
        {"tool": "click", "target": "确定", "state_changed": True,
         "verified": True, "via": None},
    ]
    a._observation_count = 1
    assert a._gate_mark_step_done("done", "x" * 10) is None


# ── 恢复的进程名上下文不变量 ────────────────────────────────────────────


def test_recovery_skipped_on_context_mismatch():
    """focus 后前台进程变了：原样重发会把动作打到别的应用，必须跳过。"""
    calls = []
    flags = {"ok": False}  # verify_context 读它：False=上下文漂了

    r = Recovery(
        dispatch=lambda n, a: calls.append(n) or {"success": True},
        focus=lambda: None,
        wait_s=0,
        enabled=True,
        verify_context=lambda: flags["ok"],
    )
    out = r.recover(
        "click", {"element_id": "1"},
        {"success": False, "error_code": "pattern_failed"},
    )
    assert out is not None
    assert out.get("recovery_skipped") == "context_mismatch"
    assert calls == []  # 没有真正重发
    assert "重新观察" in out["hint"]


def test_recovery_proceeds_when_context_intact():
    calls = []

    r = Recovery(
        dispatch=lambda n, a: calls.append(n) or {"success": True},
        focus=lambda: None,
        wait_s=0,
        enabled=True,
        verify_context=lambda: True,
    )
    out = r.recover(
        "click", {"element_id": "1"},
        {"success": False, "error_code": "pattern_failed"},
    )
    assert out is not None and out["success"] is True
    assert calls == ["click"]


def test_recovery_context_checker_failure_is_fail_open():
    """verify_context 自己抛异常：放行重发（上下文信息缺失不构成拦下理由）。"""
    calls = []

    def boom():
        raise RuntimeError("pid gone")

    r = Recovery(
        dispatch=lambda n, a: calls.append(n) or {"success": True},
        focus=lambda: None,
        wait_s=0,
        enabled=True,
        verify_context=boom,
    )
    out = r.recover(
        "click", {"element_id": "1"},
        {"success": False, "error_code": "pattern_failed"},
    )
    assert out is not None and out["success"] is True
    assert calls == ["click"]


# ── agent 侧进程名锚点（dispatch 记锚 / focus 后校验） ──────────────────


def test_verify_action_process_uses_dispatch_anchor(monkeypatch):
    from server.services.executor import agent as agent_mod

    monkeypatch.setattr(agent_mod, "_RECOVERY_ENABLED", True)
    a = agent_mod.ExecutionAgent()

    class _Bridge:
        def __init__(self):
            self.name = "notepad.exe"

        def live_process_name(self):
            return self.name

    a._uia = _Bridge()
    a._action_process = "notepad.exe"
    assert a._verify_action_process() is True
    a._uia.name = "chrome.exe"
    assert a._verify_action_process() is False


def test_verify_action_process_fail_open_without_info(monkeypatch):
    from server.services.executor import agent as agent_mod

    a = agent_mod.ExecutionAgent()  # 无桥、无锚点
    assert a._verify_action_process() is True
    a._action_process = None
    assert a._verify_action_process() is True

