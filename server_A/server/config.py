"""
HAJIMI L5 Sidecar 配置。

唯一后端进程（:8011）。模型 key 与运行开关都由 server/.env 提供，
本模块只做「环境变量 → 带类型常量」的一次性读取。

本文件曾经 import server_A/core/defaults.py 来取默认端口，而那里写的是
A 端已删端口 8010 —— 一个死文件决定活服务的默认端口。现在默认值就地声明，
依赖边为零。
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# 与 HAJIMI_UI/core/defaults.py 的 DEFAULT_L5_PORT / DEFAULT_DEMO_KEY 必须一致：
# B 端按这个端口探活、用这个 key 打 X-Demo-Key。不一致会在首次请求时立刻失败。
_DEFAULT_L5_PORT = 8011
_DEFAULT_DEMO_KEY = "hajimi-demo-2026"

# 加载 .env 文件 — 先检查 server/.env，再检查项目根目录
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    load_dotenv(_env_path)
else:
    load_dotenv()  # fallback: 从当前工作目录查找


class Config:
    """HAJIMI 服务配置"""

    # 服务
    HOST: str = os.getenv("HAJIMI_HOST", "0.0.0.0")
    PORT: int = int(os.getenv("HAJIMI_PORT", str(_DEFAULT_L5_PORT)))
    DEBUG: bool = os.getenv("HAJIMI_DEBUG", "true").lower() == "true"

    # Demo 认证
    DEMO_KEY: str = os.getenv("HAJIMI_DEMO_KEY", _DEFAULT_DEMO_KEY)

    # ═════════════════════════════════════════════════════════════════════
    # OmniParser 远程 GPU
    # ═════════════════════════════════════════════════════════════════════
    OMNIPARSER_URL: str = os.getenv("OMNIPARSER_URL", "http://127.0.0.1:9800")
    OMNIPARSER_TIMEOUT: int = int(os.getenv("OMNIPARSER_TIMEOUT", "30"))
    OMNIPARSER_RETRY: int = int(os.getenv("OMNIPARSER_RETRY", "1"))
    OMNIPARSER_RETRY_DELAY: float = float(os.getenv("OMNIPARSER_RETRY_DELAY", "3.0"))
    # 默认关：OmniParser 已于 2026-09 退役。开启会让无 UIA 时去打 :9800，
    # timeout 30s × retry 1 = 60s 静默卡顿（用户视角是“卡住”）。
    OMNIPARSER_ENABLED: bool = (
        os.getenv("OMNIPARSER_ENABLED", "false").lower() in ("1", "true", "yes")
    )

    # ═════════════════════════════════════════════════════════════════════
    # LLM 提供商选择
    # ═════════════════════════════════════════════════════════════════════
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "qwen")

    # 通用 LLM（默认/回退）
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")
    LLM_BASE_URL: str = os.getenv(
        "LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    LLM_MODEL: str = os.getenv("LLM_MODEL", "qwen-vl-max")
    LLM_TIMEOUT: int = int(os.getenv("LLM_TIMEOUT", "120"))

    # 执行链是否把截图喂给 LLM（多模态）。默认关 —— 只有确认当前 provider/model
    # 支持图像输入才能打开：给纯文本模型发 image_url 会直接 400，且每张图
    # 数百 token，会显著拖慢工具调用循环。
    # 打开后行为：get_screen_info 等返回的 annotated_image 不再被丢弃，
    # 而是作为**独立 user 消息**的 image_url 送进 LLM（tool 消息的 content
    # 是 JSON 字符串，放不了图片）。
    LLM_VISION_ENABLED: bool = os.getenv(
        "LLM_VISION_ENABLED", "false"
    ).lower() in ("1", "true", "yes")

    # 执行前确定性 grounding（参考 mio-cua automation/grounding.py）：动作下发
    # 前重读 live UIA 树，确认目标仍在、未被遮挡到活动窗口外、且不歧义。
    # 默认 false 便于与现状 A/B；读不到 live 桌面时降级放行，不会把 UIA 抖动
    # 变成"每次点击都失败"。
    GROUNDING_ENABLED: bool = os.getenv(
        "GROUNDING_ENABLED", "false"
    ).lower() in ("1", "true", "yes")

    # 确定性恢复（参考 mio-cua agent/recover.py）：可恢复动作失败后把目标窗口
    # 拉回前台再原样重发，每动作最多 2 次。歧义/许可缺失等"重发无用"的错误码
    # 不在恢复范围内，避免把步数预算烧在错误的路上。
    RECOVERY_ENABLED: bool = os.getenv(
        "RECOVERY_ENABLED", "false"
    ).lower() in ("1", "true", "yes")

    # 观察差分（参考 mio-cua agent/diff.py）：相邻两次观察做元素级 diff，
    # 回答"刚才那个动作到底有没有让屏幕变化"。现有停滞检测用的是整屏指纹，
    # 只能回答"变没变"且阈值是 5 次；diff 阈值 2 次就能提示换路，并且能把
    # "变了什么"回灌给模型。默认 false 便于与现状 A/B。
    DIFF_ENABLED: bool = os.getenv("DIFF_ENABLED", "false").lower() in (
        "1",
        "true",
        "yes",
    )

    # 未确认编辑闸门（参考 mio-cua 的 _unconfirmed_edit）：最后一次
    # type_text/paste_text 之后没有任何"提交"动作（Enter / 点确定 / 菜单）时，
    # 拒收 mark_step_done —— 只改了控件 value 不等于任务完成。
    # 第二次调用放行（沿用 done gate 的防死锁规则）。默认 false 便于 A/B。
    EDIT_CONFIRM_ENABLED: bool = os.getenv("EDIT_CONFIRM_ENABLED", "false").lower() in (
        "1",
        "true",
        "yes",
    )

    # 各供应商独立配置
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    OPENAI_BASE_URL: str = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o")

    CLAUDE_API_KEY: str = os.getenv("CLAUDE_API_KEY", "")
    CLAUDE_MODEL: str = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-20250514")

    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "llama-3.2-11b-vision-preview")

    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "")

    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "llama3.2-vision")

    QWEN_API_KEY: str = os.getenv("QWEN_API_KEY", "")
    QWEN_BASE_URL: str = os.getenv("QWEN_BASE_URL", "https://api.siliconflow.cn/v1")
    QWEN_MODEL: str = os.getenv("QWEN_MODEL", "qwen-vl-max")

    GLM_API_KEY: str = os.getenv("GLM_API_KEY", "")
    GLM_BASE_URL: str = os.getenv("GLM_BASE_URL", "")
    GLM_MODEL: str = os.getenv("GLM_MODEL", "")

    # DeepSeek 兼容
    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
    DEEPSEEK_TIMEOUT: int = int(os.getenv("DEEPSEEK_TIMEOUT", "30"))

    # ═════════════════════════════════════════════════════════════════════
    # Memory extractor — cheap model for background memory extraction
    # ═════════════════════════════════════════════════════════════════════
    MEMORY_EXTRACTOR_MODEL: str = os.getenv("MEMORY_EXTRACTOR_MODEL", "qwen-turbo")
    MEMORY_EXTRACTOR_PROVIDER: str = os.getenv("MEMORY_EXTRACTOR_PROVIDER", "qwen")

    # ═════════════════════════════════════════════════════════════════════
    # 特性开关
    # ═════════════════════════════════════════════════════════════════════
    USE_REAL_LLM: bool = os.getenv("USE_REAL_LLM", "true").lower() == "true"
    STRICT_FINGERPRINT: bool = (
        os.getenv("STRICT_FINGERPRINT", "false").lower() == "true"
    )

    # SetFit 意图分类模型
    INTENT_MODEL_PATH: str = os.getenv(
        "INTENT_MODEL_PATH", "server/services/intent/model"
    )

    # 浏览器工具是否发给 LLM。browser_* 是第二套执行基座（Playwright DOM），
    # 与桌面 UIA 动作混在同一张工具表里。默认不发：省 8 份 schema（约 7K 字符/轮），
    # 也避免桌面任务里误调 DOM 工具。需要浏览器任务时置 1。
    BROWSER_TOOLS_ENABLED: bool = (
        os.getenv("BROWSER_TOOLS_ENABLED", "false").lower() == "true"
    )
    # Phase 1：/api/demo/debug/click 调试后门。默认关；开启后也走签发许可的
    # 同一条 hid 路径，不存在"绕过许可的点击"。
    HID_DEBUG_ALLOWED: bool = (
        os.getenv("HID_DEBUG_ALLOWED", "false").lower() in ("1", "true", "yes")
    )

    # Agent loop tuning
    MAX_TOOL_CALL_ROUNDS: int = int(os.getenv("MAX_TOOL_CALL_ROUNDS", "50"))
    STEP_RETRY_LIMIT: int = int(os.getenv("STEP_RETRY_LIMIT", "3"))



settings = Config()
