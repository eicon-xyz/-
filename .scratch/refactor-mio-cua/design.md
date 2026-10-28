# 重构：移植 mio-cua 的确定性护栏层

分支 `refactor/mio-cua`，工作区 `D:\HAJIMI_B\hajimi-eval-mio`（基于 master `ed07c284`）。
mio-cua 参考克隆：`D:\HAJIMI_B\_mio-probe`（`9f4a13e`，2026-10-28）。

## 1. 范围决策

用户 2026-10-28 拍板：**A · 移植确定性护栏层** + **手工场景对比验收**。

| 档 | 内容 | 取舍 |
|---|---|---|
| A（选） | 新增 grounding / diff / recovery，护栏接入现有 agent 循环 | 保留六域许可、S/U/W/X 四档、L2-L3、蓝图 |
| B | 执行层按 perception/planner/registry/safety/events 重写 agent.py(3289)+uia_bridge(1857) | 改动 2000+ 行，回归风险高 |
| C | 全项目一比一重写 | 丢掉全部差异化，否决 |

## 2. mio-cua 值得抄的三件事（均已读源码核实）

| 件 | 位置 | 实现要点 |
|---|---|---|
| Grounder | `automation/grounding.py:59` | 执行时重读 live UIA；`(text, role)` 收窄候选后取 bbox 中心最近；中心距 ≤4px 并列 → `GroundingError(ambiguous=True)`；`_hit_test` 取包含点的最小面积元素；目标须落在活动窗口 rect 内；live 读不到则**降级**用缓存 bbox |
| 歧义不可重试 | `agent/loop.py:535` | `retryable = not getattr(e, "ambiguous", False)` —— 歧义必须 replan，重发只会再错一次 |
| Recover | `agent/recover.py:24` | 失败后 focus 目标窗口再原样重发，`max_retries=2`；只覆盖 `click/type/key/scroll/move_mouse` |

主循环里另有一批确定性护栏（`agent/loop.py`）：`_check_context`（目标窗口不变量，focus 后用**进程名**而非标题验证，避免浏览器标题陷阱）、`_detect_obstruction`（右键菜单 → Esc）、`_check_target_visibility`、`_unconfirmed_edit`（type 后未按 Enter 不许 success）、`no_change>=2` / `repeat>=6` 卡死判定。

**名不副实的两处**（抄之前先看清）：`agent/verify.py` 的 `observation_changed` 只是"元素非空"，真 diff 在 `agent/diff.py` **未接线**；`automation/desktop_lock.py` 的"虚拟桌面隔离"是 Win+Ctrl+D 快捷键。

## 3. 一处必须改的语义差异

mio-cua 是 **SendInput 坐标驱动**，所以 `Grounder.resolve()` 返回 `(x, y)` 供真键鼠去点。
HAJIMI 是 **UIA 句柄驱动**（`_handles[eid] -> control`，走 Invoke/ValuePattern/Select）。

若照搬解析坐标，等于绕开自己的强路径去走弱路径。因此本实现的 Grounder 职责是
**verify-before-act**：下发前确认目标仍在、未被遮挡出活动窗口、不歧义；校验通过仍走原句柄路径。

### 对 mio-cua 的一处刻意偏离

mio-cua 在文本匹配不到时 `pool = candidates`（取几何最近元素）。对坐标驱动没问题，
在这里意味着"找不到'确定'按钮就去点离它最近的控件"——一次确定的错误放行。
本实现在 `ref` 有文本而 live 中**完全没有**同名元素时直接判失败，要求重新观察。

## 4. 已实施

| 文件 | 内容 |
|---|---|
| `services/executor/grounding.py`（新增） | `Grounder.verify_element` / `verify_coords`；live 源用 `bridge._snapshot_into({})` 临时 store，不污染 `_last_controls` 句柄表 |
| `services/executor/recovery.py`（新增） | `Recovery.recover`；`NON_RECOVERABLE_CODES` 含 `grounding_ambiguous` / `permit_required` / `element_stale` |
| `config.py` | `GROUNDING_ENABLED` / `RECOVERY_ENABLED`，均默认 `false`（fail-safe + A/B） |
| `services/executor/agent.py` | `_dispatch_tool_inner` 前插 `_grounding_precheck`；`dispatch_tool` 归一化后插 `_maybe_recover`；新增 `_recovery_focus`（走 `window_action(op="activate")`） |
| `tests/test_executor_guardrails.py`（新增） | 18 例：降级放行、歧义、出窗、目标消失、不污染句柄表、hit-test、恢复上限、歧义不重试 |

## 5. 基线（before，护栏全关，视觉开）

5 场景 oracle 走文件系统，脚本 `D:\HAJIMI_B\_scenarios.py`。

| 场景 | before | 耗时 |
|---|---|---|
| s1 记事本写文案+另存为 | 1/1 | 75.9s |
| s2 新建文件夹并命名 | 3/3 | 86.4 / 69.0 / 77.7 |
| s3 重命名文件夹 | 3/3 | 95.2 / 153.1 / 125.6 |
| s4 打开已有文件输入并保存 | **1/3** | 181.9✗ / 162.7✓ / 181.5✗ |
| s5 负向点击不存在按钮 | 1/1 | 19.6s |

### 基线期间发现的关键事实（推翻了"效果差"的前提）

早一批"0/3 超时"是**许可门 fail-closed** 造成的，不是模型或 grounding 问题：
`permit.py:279` 的 `if not consent: return None` 使 `grant_all=True` 根本没机会生效，
`hid.hotkey` / `hid.post_click` 全部以 `permit_required` 被拒，LLM 只能反复往地址栏打字。
脚本补 `takeover_consent: True` 后 s2/s3/s4 成功率显著上升。
**未授权模式下测出来的数字不代表 B 端真实体验。**

## 6. 待实施（未做）

1. `diff.py`：真 diff（对齐 `mio_cua/agent/diff.py`，scene 优先、能检出读数变化），替代现有 `state_changed`。
2. hints：`no_change>=2`（屏幕没变别重复）、`repeat>=6` stuck、`_confirm_hint`（type 后未按 Enter 不许 success）。
3. 目标上下文不变量：`_check_context`，focus 后用**进程名**验证（当前只用标题，浏览器场景会误判）。
4. 感知质量门：`assess_quality`，元素过少时提示 scroll/search 而非盲点。

## 7. 待决议

- R1：`channel_trace` 是否入返回值（与 S2 InputChannel 方案联动）
- R2：`Grounder` 是否要在 `type_text` 上也做（当前只覆盖 click/double_click/right_click/set_range/select_menu_path）
- R3：护栏默认是否改为开启（当前默认 false，需先有 after 数据支撑）
- R4：S2（InputChannel 四档抽象）与本重构的先后 —— 通道抽象未定，许可门落点会返工
