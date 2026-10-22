# S2 · InputChannel 四档输入通道抽象 —— 设计方案

> 状态：**待评审**（未实现）
> 日期：2026-10-22
> 作用域：`server_A/server/services/executor/`（uia_bridge.py / hid.py / permit.py）
> 前置关系：S2 是 S1（许可绑定动作快照）的前置。S1 要在档位边界上落门，通道抽象不定，许可接口必然返工。

---

## 0. 结论先行

**要做的**：把「输入档位」从 `_act_click` / `_act_type` / `_act_coord` 三个方法里的 if 链，提升为一等对象 `InputChannel`，每条动作声明自己的通道序列，由统一的 `ChannelChain` 调度。

**为什么现在做**：不是整洁度问题。现状存在一个 **fail-closed 破口** —— 在部分授权场景下，系统会把「许可不足」误判成「能力不可用」，从而自动升级到**侵入性更强、所需许可更多**的档位（详见 §2 D1）。当前 `grant_all=True` 恰好掩盖了它，一旦 S1 收紧许可就会变成真实路径。

**不为改造而改造的行为承诺**：改造前后 `via` 取值、错误码、hint 文案、以及 `UIABridge._act_*` 私有方法签名**全部保持不变**（现有测试直接调这些私有方法，见 §6）。

---

## 1. 现状事实清单（可核查）

所有行号基于 master `f84ec79d`。

### 1.1 动作分派入口

`UIABridge.perform()`（uia_bridge.py:1202-1218）在 actionability 前置谓词校验（`:1179`）通过之后，按 `action` 字符串分发到单个 `_act_*` 方法：

```python
if action == "click":
    if via in ("coordinate", "message"):
        r = self._act_coord(ctrl, element_id, clicks=1, via=via)
    else:
        r = self._act_click(ctrl, element_id)
elif action == "double_click":   r = self._act_coord(ctrl, element_id, clicks=2, via=via)
elif action == "right_click":    r = self._act_coord(ctrl, element_id, clicks=1, button="right", via=via)
elif action == "set_range":      r = self._act_set_range(ctrl, element_id, value)
elif action == "type":           r = self._act_type(ctrl, element_id, text or "")
elif action in ("expand","collapse"): r = self._act_expand(ctrl, element_id, expand=(action=="expand"))
```

### 1.2 各 `_act_*` 的真实档位行为

| 方法 | 行 | 涉及档位 | 是否降级 | 许可门位置 |
|---|---|---|---|---|
| `_act_click` | 1266 | **U**（UIA pattern，按 `_CLICK_PATTERN_TABLE[ctype]` 选 invoke / toggle / selectionitem / expandcollapse） | **否**。无匹配 → `action_ambiguous`；执行失败 → `pattern_failed` | 无（U 档不需前台许可） |
| `_act_coord` | 1739 | **W**（`hid.post_click`）/ **X**（`hid.click` SendInput） | **否**。按 `via` 或 `input_mode(hwnd)` **静态选路**，失败不降级 | 各 hid 函数内部 `_guard()` |
| `_act_type` | 1379 | **U**（ValuePattern.SetValue）→ **W**（WM_CHAR `hid.post_text`）→ **X**（`set_focus` + `paste`） | **是，全仓唯一真降级链** | 仅第 3 档前置 `precheck(permit, (ACTIVATE, CLIPBOARD, KEYBOARD), …)`（`:1426`）；第 2 档依赖 `hid._guard()` |
| `_act_expand` | 1347 | U | 否 | 无 |
| `_act_set_range` | 1445 | U | 否 | 无 |

### 1.3 S 档不在降级链内（重要修正）

`browser_*` 工具（agent.py:265-313）走 `services/browser/controller.py` 的 `BrowserController`，是 **LLM 显式选择的并列工具集**，与 UIA 路径**不在同一条链上**，不存在"UIA 失败自动降级到 DOM"的机制。

> 修正：此前架构材料里把 S/U/W/X 画成一条单一降级链，**与代码不符**。真实关系是「并列选路（S vs UIA）」+「链内降级（仅 type 的 U→W→X）」+「链内静态选路（coord 的 W|X）」三种语义并存。本方案把它们统一到一个调度模型下（§4.3）。

### 1.4 许可六域（permit.py:47-55）

`POINTER` / `KEYBOARD` / `CLIPBOARD` / `ACTIVATE` / `FULLSCREEN_GRAB` / `WINDOW_MESSAGE`。
`_guard()`（hid.py:154）是唯一守卫，三种拒绝：`no_permit` → `permit_required`；`expired` → `permit_revoked`；缺域 → `permit_required`（detail 带 `required_actions` / `granted_actions`）。

---

## 2. 三个必须解决的缺陷

### D1 · 许可不足被误判为能力不可用，从而静默升级档位（严重）

`_act_type` 第 2 档（uia_bridge.py:1398-1415）：

```python
own = self._own_hwnd(ctrl)
if own:
    posted = hid_post_text(self._permit, own, text)
    if posted.ok:  return {...}
    if posted.detail.get("posted", 0):
        return {"success": False, ...}      # 投了一半 → 报失败，禁止降级（正确）
    # 一个字都没投递（无 pywin32 / 句柄失效 / 无 WINDOW_MESSAGE 许可）→ 落到第 3 档
```

`hid.post_text` 被 `_guard` 拒绝时返回的 detail 是
`{"required_actions": [...], "granted_actions": [...]}`（hid.py:168/197-200），**没有 `posted` 键**，于是 `.get("posted", 0) == 0` → 判为「没投出去」→ **继续落到第 3 档**。

第 3 档是 X：抢焦点 + 改写全局剪贴板，需要 `ACTIVATE + CLIPBOARD + KEYBOARD` 三域 —— 比 W 档的 `WINDOW_MESSAGE` 单域**侵入性更强、许可要求更高**。

即：**用户没授权 WINDOW_MESSAGE，系统反而自动改用需要三域的更强手段。**

当前为何不发作：`engine.py` 用 `BROKER.resolve(policy, consent=consent, grant_all=True)` 签发六域全集，W 档永远不会被拒。**这是 S1 收紧许可后必然踩到的雷。**

### D2 · 许可门落点不一致

- `_act_type` 第 3 档：进入前显式 `precheck`（"避免抢完焦点才发现粘贴被拒"）
- 其余档位：靠 hid 函数内部 `_guard()` 兜

结果是同一条链上两种门，且第 2 档根本没有"动手之前"的门。

### D3 · 档位不可枚举、不可单测、不可观测

- 加一档要改 `_act_*` 里至少两处（选路 + 执行）
- 测试只能从 `_act_type` 整体进入，无法对 W 档单独构造用例
- 返回值只有最终 `via`，没有"试过哪些档、各自为什么没成"的轨迹，故障归因靠猜

---

## 3. 设计目标与非目标

**目标**

1. 档位 = 对象：每档自己声明能力判断、所需许可、执行体
2. 许可被拒（`DENIED`）**终止整条链**，绝不降级；只有能力不可用（`UNSUPPORTED`）才推进到下一档
3. 许可门统一落在档位执行**之前**，由调度器调用，不在各档内部重复实现
4. 档位轨迹可返回、可单测
5. 行为等价：`via` / 错误码 / hint / `_act_*` 签名不变

**非目标（本轮不做）**

- S1（许可绑定动作快照 / 防重放）
- S3（`UIABridge` 1857 行拆分）
- S4（`engine.py` 无类、任务状态在模块级 dict）
- S5（`UIABridge` 与 `BrowserController` 无共同协议）
- S 档（COM/CDP）接线 —— 那是 C06 ticket 的范围，S2 只预留插槽

---

## 4. 设计

### 4.1 新文件 `server/services/executor/channels.py`

```python
class ChannelState(str, Enum):
    APPLIED     = "applied"       # 执行成功
    UNSUPPORTED = "unsupported"   # 能力不可用（控件/环境不具备）→ 允许推进下一档
    DENIED      = "denied"        # 许可不足 → 终止整条链，禁止推进
    FAILED      = "failed"        # 执行了但失败（如 pattern 抛异常）→ 按动作策略决定是否推进
    PARTIAL     = "partial"       # 部分生效（如 WM_CHAR 投了一半）→ 终止，禁止推进（避免重复输入）


@dataclass(frozen=True)
class ChannelResult:
    state: ChannelState
    via: Optional[str] = None          # 沿用现有命名：uia_invoke / message / coordinate / coord_clipboard …
    payload: dict = field(default_factory=dict)   # 追加进动作返回值的字段
    error_code: Optional[str] = None
    error: Optional[str] = None
    hint: Optional[str] = None


class InputChannel(ABC):
    """一条具体的输入路径。纯能力对象：不持有 permit，不做许可判断。"""

    tier: ClassVar[str]                      # "S" | "U" | "W" | "X"
    requires: ClassVar[frozenset[ForegroundAction]]

    @abstractmethod
    def can(self, ctx: "ChannelContext") -> bool:
        """只判能力，不执行、不碰许可。返回 False 时给出 unavailable 理由。"""

    @abstractmethod
    def unavailable(self, ctx: "ChannelContext") -> ChannelResult:
        """can() == False 时的具体理由（保留 path_unavailable / action_ambiguous 等错误码）。"""

    @abstractmethod
    def apply(self, ctx: "ChannelContext") -> ChannelResult:
        """唯一执行入口。内部**不得**自行判许可——由 ChannelChain 统一前置。"""
```

`ChannelContext` 是不可变入参包：`(ctrl, element_id, action, text, clicks, button, via, meta, bridge)` —— 把现在散落在 `_act_*` 形参里的东西收拢，避免每加一个参数改所有档位。

### 4.2 通道清单与现状映射

| 通道类 | 档 | `requires` | 覆盖的现有代码 | `via` 取值（不变） |
|---|---|---|---|---|
| `UiaPatternChannel` | U | ∅ | `_act_click`（`:1316-1339`）、`_act_expand`、`_act_set_range` | `uia_invoke` / `uia_select` / `uia_toggle` / `uia_expand` / `uia_setrange` |
| `UiaValueChannel` | U | ∅ | `_act_type` 第 1 步（`:1386-1394`） | `uia_setvalue` |
| `MessageChannel` | W | `{WINDOW_MESSAGE}` | `_act_type` 第 2 步（`:1395-1415`）+ `_act_coord` 的 `use_message` 分支（`:1777-1800`） | `message` |
| `ClipboardPasteChannel` | X | `{ACTIVATE, KEYBOARD, CLIPBOARD}` | `_act_type` 第 3 步（`:1416-1443`） | `coord_clipboard` |
| `PointerChannel` | X | `{POINTER}` | `_act_coord` 的 `hid.click` 分支（`:1802-1814`） | `coordinate` |
| `ComChannel` | S | ∅ | **本轮不实现**，仅留插槽（对应 C06） | `dom` |

要点：

- X 档拆成两个类而非一个，是因为 `requires` 因动作而异 —— 用类区分比运行时传参更可审计。
- `MessageChannel.can()` 内含 `input_mode(hwnd)["mode"] == "message"` 判断与 `_own_hwnd` 校验，把现在 `_act_coord` 里 `use_message` 的三元表达式（`:1762-1764`）挪进来。

### 4.3 调度器 `ChannelChain`

```python
def run(self, ctx) -> tuple[ChannelResult, list[dict]]:
    trace = []
    for ch in self.channels:
        if not ch.can(ctx):
            r = ch.unavailable(ctx)
            trace.append({"tier": ch.tier, "state": "unsupported", "why": r.error_code})
            continue                                  # 能力不可用 → 推进
        denied = precheck(ctx.permit, tuple(ch.requires), f"channel.{ch.tier}")
        if denied is not None:
            trace.append({"tier": ch.tier, "state": "denied"})
            return ChannelResult(ChannelState.DENIED, error_code=denied["error_code"], ...), trace
        r = ch.apply(ctx)
        if r.state is ChannelState.APPLIED:
            return r, trace
        if r.state in (ChannelState.DENIED, ChannelState.PARTIAL):
            return r, trace                           # 终止，禁止推进
        trace.append({"tier": ch.tier, "state": r.state, "why": r.error_code})
        if not self.fallback:                         # 静态选路模式：不推进
            return r, trace
    return ChannelResult(ChannelState.UNSUPPORTED, error_code="action_ambiguous", ...), trace
```

三条铁律：

1. `DENIED` / `PARTIAL` → 立即返回，**永远不推进下一档**（修 D1）
2. `UNSUPPORTED`（`can()==False`）→ 推进
3. `FAILED` → 由链构造时声明的 `fallback` 决定；现有语义下**只有 type 链是 `fallback=True`**

### 4.4 各动作的通道序列（行为等价映射）

| 动作 | 入参 | 通道序列 | `fallback` | 等价现状 |
|---|---|---|---|---|
| `click`，`via is None` | — | `[UiaPatternChannel]` | — | `_act_click`：无匹配报 `action_ambiguous`，失败报 `pattern_failed` |
| `click`，`via="message"` | — | `[MessageChannel]` | False | `_act_coord`：无 hwnd 报 `path_unavailable` |
| `click`，`via="coordinate"` | — | `[PointerChannel]` | False | `_act_coord`：`hid.click` |
| `double_click` / `right_click`，`via is None` | — | `[MessageChannel, PointerChannel]` | True† | `_act_coord`：`MessageChannel.can()` 内含 `input_mode=="message"`，等价于现在 `use_message` 的自动选路 |
| `type` | — | `[UiaValueChannel, MessageChannel, ClipboardPasteChannel]` | True | `_act_type` 三步 |
| `expand` / `collapse` / `set_range` | — | `[UiaPatternChannel]` | — | 现状 |

† `double_click` / `right_click` 的 "推进" 实际是**静态选路**（W 档 `can()` 为 False 时走 X），与现在的 `use_message` 三元表达式语义一致，不会冒险二次执行。

### 4.5 `UIABridge` 侧改动

`_act_click` / `_act_type` / `_act_coord` / `_act_expand` / `_act_set_range` **保留同名同签名**，内部改为构造 `ChannelContext` + 取预建链 + 调 `run()` + 把 `ChannelResult` 折算回现有 dict 形状。测试与各 `_act_*` 的调用方零改动。

`via` 的返回值由 `ChannelResult.via` 提供；`payload` 直接 `**` 展开合并（保持 `hwnd` / `x` / `y` / `posted` / `input_mode` 等字段照旧出现）。

---

## 5. 行为等价矩阵（改造前后必须逐格一致）

| 场景 | 现在 | 改造后 |
|---|---|---|
| click，控件 invoke 可用 | `via=uia_invoke` | 同 |
| click，无任何 pattern | `action_ambiguous` + hint | 同（链耗尽 → 末档 `unavailable()`） |
| click，pattern 抛异常 | `pattern_failed` + hint | 同 |
| coord，`via="message"` 且无 hwnd | `path_unavailable` | 同（`MessageChannel.unavailable()`） |
| coord，`via=None` + classic 窗 | `via=message` | 同（W 档 `can()` True） |
| coord，`via=None` + Chromium | `via=coordinate` | 同（W 档 `can()` False → 推进 X） |
| type，有 ValuePattern | `via=uia_setvalue` | 同 |
| type，无 ValuePattern + 有自身 hwnd + 有 WINDOW_MESSAGE | `via=message` + `posted=True` | 同 |
| type，WM_CHAR 投了一半后异常 | 失败，**不降级** | 同（`PARTIAL` 终止链） |
| type，无许可 → 第 3 档被 precheck 拒 | `permit_required` | **同结果，但** 改造后是 W 档 `DENIED` 直接终止，不再经过 X 档（修 D1） |
| type，三域齐全 + 无 ValuePattern + 无 hwnd | `via=coord_clipboard` | 同 |

---

## 6. 测试清单

**必须保持全绿（现有，不改）**

| 文件 | 覆盖 |
|---|---|
| `server_A/server/tests/test_phase1_x_entries.py` | 直接调 `bridge._act_coord` / `bridge._act_type`（`:86,95,105,115,125,157,180,217,244`），断言 `permit_required` |
| `server_A/server/tests/test_phase1_message_tier.py` | `_act_coord` 选路三例（`:261,271,279,290`） |
| `server_A/server/tests/test_phase1_permit.py` | `grant_all` 相关 4 例 |
| `server_A/server/tests/test_executor_p0.py` | `_act_coord` 拦截 hid.click（`:1225,1485`） |

**新增（`server_A/server/tests/test_channels.py`）**

| # | 用例 | 断言 |
|---|---|---|
| T1 | 每个通道 `requires` 与 §4.2 表格逐格相等 | 反射遍历 `InputChannel.__subclasses__()` |
| T2 | 三域齐全但缺 `WINDOW_MESSAGE` 的 permit + 无 ValuePattern + 有 hwnd 的 type | 返回 `permit_required`，**且** trace 里 X 档从未被执行（用 monkeypatch 让 `ClipboardPasteChannel.apply` 抛 AssertionError） |
| T3 | `PARTIAL`（`posted>0`）时链终止 | 返回失败，trace 末档为 W，X 未执行 |
| T4 | `can()` 不得触碰许可 | 无 permit 时调 `can()` 不抛异常、不记 hid 日志 |
| T5 | 每个通道可脱离 bridge 单独构造与执行 | 给定最小 `ChannelContext` 即可 `apply()` |
| T6 | `via` 取值矩阵（§4.2 六行） | 逐格相等 |
| T7 | 链耗尽时的 `error_code` 与现状一致 | `action_ambiguous` / `path_unavailable` 分别验证 |
| T8 | `channel_trace` 字段结构 | 见 §7 R2 |

**闸门**：`scripts/gates.py`（compile / lint 棘轮 / refs）必须过；`scripts/test_harness.py --level L1` 必须过。

---

## 7. 待决议点（需拍板）

| # | 议题 | 选项 | 建议 |
|---|---|---|---|
| **R1** | `channel_trace` 是否写入动作返回值 | A. 写入（新增字段，可观测）<br>B. 只在 debug/遥测里带，不进返回值 | **A**。归因价值大，且与现有返回值纯追加兼容；字段名定为 `channel_trace: list[{tier, state, why}]` |
| **R2** | `_act_*` 私有方法保留多久 | A. 保留为薄包装（本轮）<br>B. 本轮就把测试改到新接口上 | **A**。先行为等价，测试迁移另开一步，避免一轮里同时改实现和测试导致无法定位回归 |
| **R3** | S 档 `ComChannel` 是否本轮纳入 | A. 只留插槽<br>B. 同时接线（= C06） | **A**。C06 是独立 ticket，S2 只保证插槽存在 |
| **R4** | `fallback` 语义是否保留"FAILED 可推进" | A. 保留（兼容 type 现状）<br>B. 一律不推进，FAILED 即终止 | **A**。现状 click 已明确"失败不降级"，type 的 FAILED 也不降级（ValuePattern 异常才落到 W，见 `:1393-1394`）—— 实际两条链都是 `fallback=True` 但 FAILED 从不产生，故保留开关只为不丢语义 |
| **R5** | `channels.py` 是否需要 `__slots__` / frozen 约束 | A. 与 `ForegroundPermit` 对齐（`__slots__`）<br>B. 普通类 | **A**。与 permit.py:61 的既有风格一致 |

---

## 8. 实施分期（每期可独立提交、独立回滚）

| 期 | 内容 | 验收 |
|---|---|---|
| **P0** | 新增 `channels.py`（`ChannelState` / `ChannelResult` / `InputChannel` / `ChannelContext` / `ChannelChain` + U/W/X 五档）；`_act_type` 迁移 | §6 现有测试全绿 + T1/T3/T5/T6 |
| **P1** | `_act_coord` 迁移（含 `input_mode` 选路）；`_act_click` / `_act_expand` / `_act_set_range` 迁移 | §6 现有测试全绿 + T7 |
| **P2** | D1 修复落地 + T2 / T4 用例 | T2/T4 通过；gates + L1 通过 |
| **P3** | R1 的 `channel_trace` 字段 + T8 | T8 通过 |

---

## 9. 风险与回滚

- **风险**：`_act_type` 迁移后 W 档被拒不再降级，若有调用方依赖"被拒也能粘贴"会行为变化。**缓解**：当前 `grant_all=True` 下 W 档不会被拒，先跑 L1 全绿再收紧；P2 单独一期便于二分定位。
- **回滚**：各期独立 commit，`git revert` 单点回退即可；`channels.py` 是纯新增文件，删除即回到原状。
