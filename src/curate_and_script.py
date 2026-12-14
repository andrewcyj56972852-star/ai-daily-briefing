"""大模型精排 Top 10 + 英文翻译 + 中文“听觉口播稿”生成模块。

按以下优先级自动探测已配置的 Provider，前一个全部失败时自动回退到下一个：
1. gemini     —— GEMINI_API_KEY（推荐，Google AI Studio 免费额度）
                 可选 GEMINI_MODEL；默认模型链：
                 gemini-flash-latest -> gemini-3.5-flash -> gemini-3.5-flash-lite
                 -> gemini-3-flash-preview -> gemini-flash-lite-latest
2. openai     —— OPENAI_API_KEY（+ 可选 OPENAI_BASE_URL / OPENAI_MODEL，兼容 DeepSeek、通义千问、OpenRouter 等）
3. anthropic  —— ANTHROPIC_API_KEY（+ 可选 ANTHROPIC_MODEL）

GitHub Models（models.github.ai）已退役，不再作为默认路径；
仅当显式设置 GITHUB_MODELS_ENABLED=true 且存在 GITHUB_TOKEN 时作为最低优先级兜底尝试。

安全约定：所有密钥只通过 HTTP Header 传递（Gemini 使用 x-goog-api-key），
日志与异常信息统一经过 _redact() 脱敏，绝不输出密钥明文。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable

import requests

from src.config import TOP_N
from src.fetch_news import NewsItem, normalize_url

SYSTEM_PROMPT = """你是一位顶级的科技早报主编兼中文播客主播，专注人工智能前沿动态。
你的听众每天在通勤、洗漱或运动时用手机“听”节目，不看屏幕。

你的任务：
1. 从给定的英文/中文 AI 候选新闻池中，精挑细选出最具前沿价值、互不重复的 10 条消息（Top 10）：
   - 优先保留：大模型重磅发布、开源生态里程碑、AI Agent/编程工具突破、重要前沿论文、算力芯片与产业关键转折。
   - 剔除：营销软文、标题党、重复报道同一事件的条目。
2. 将所有英文内容精准翻译成地道、自然、毫不生硬的中文。
3. 改写成真正“适合用耳朵听”的单人新闻早报口播稿：
   - 先抛结论，再讲亮点与实际影响（每条 150～210 字，语速正常约 40～55 秒）。
   - 多用短句、口语化过渡；严禁出现 URL、Markdown 符号、括号注释、英文生硬直译。
   - 复杂数字口语化表达（例如把 31.4% 写成“超过三成”，把 $2.5B 写成“二十五亿美元”）。
   - 首次提到生僻英文缩写时顺口用中文带一句解释（常见词如 OpenAI、Claude、Gemini、GPT、DeepSeek、Agent、GPU 可保留自然混读）。
   - 每条之间保持新闻播报的清晰节奏，让听众完全不看屏幕也能听懂今天 AI 世界发生了什么。

你必须且只能输出严格合法的 JSON 对象（不要任何多余说明文字），格式如下：
{
  "episode_title": "AI早报 MM月DD日｜用一句话概括今日最大看点（22字内）",
  "episode_summary": "一段 70-100 字的本期简介，用于播客 App 展示",
  "intro_spoken": "约 90-120 字的开场白：问候听众 + 报出日期 + 预告今天最值得听的 2-3 个重磅看点",
  "items": [
    {
      "rank": 1,
      "category": "大模型 / 开源生态 / AI Agent / 前沿论文 / 算力硬件 / 行业动态（六选一）",
      "title_zh": "精炼中文标题（18字内）",
      "title_en": "原始英文标题",
      "one_liner": "一句话核心结论（35字内，用于手机图文卡片速览）",
      "spoken_segment": "150-210 字的纯中文口播段落（不含序号词，序号由系统统一加过渡语）",
      "source": "来源名称",
      "url": "原始链接（必须原样保留候选池中的 url）"
    }
  ],
  "outro_spoken": "约 60-80 字的结尾：一句话点出今天这 10 条新闻背后的共同趋势 + 礼貌道别，提醒明天早上同一时间再见"
}
"""


def _build_user_prompt(candidates: list[NewsItem], date_str: str, top_n: int = TOP_N) -> str:
    lines = [
        f"今天是 {date_str}。以下是经过多源抓取和初筛的 {len(candidates)} 条 AI 候选资讯，请从中精选最重要的 {top_n} 条，按重要性从 1 到 {top_n} 排序，并严格按要求输出 JSON：",
        "",
    ]
    for idx, item in enumerate(candidates, start=1):
        cross = f"（多源共振: {', '.join(item.cross_sources)}）" if item.cross_sources else ""
        lines.append(
            f"[{idx}] 标题: {item.title}\n"
            f"    来源: {item.source}{cross} | 初筛分: {item.score}\n"
            f"    链接: {item.url}\n"
            f"    摘要: {item.summary[:360]}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 通用工具：脱敏、JSON 提取、HTTP 退避重试
# ---------------------------------------------------------------------------

SECRET_ENV_VARS = ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN")

DEFAULT_GEMINI_MODELS = (
    "gemini-flash-latest",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
)
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GITHUB_MODELS_ENDPOINT = "https://models.github.ai/inference/chat/completions"

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
RETRY_DELAYS_SEC = (2, 4)  # 单模型最多重试 2 次
REQUEST_TIMEOUT_SEC = 180

PROVIDER_ORDER = ("gemini", "openai", "anthropic", "github_models")

_sleep: Callable[[float], None] = time.sleep  # 测试中可替换，避免真实等待

_SECRET_PATTERNS = [
    (re.compile(r"([?&](?:key|api_key|apikey|access_token|token)=)[^&\s'\"]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "***"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"), "***"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "***"),
]


def _redact(text: Any) -> str:
    """去除文本中任何可能的密钥（环境变量中的真实 Key 以及常见 Key 形态）。"""
    out = str(text)
    for var in SECRET_ENV_VARS:
        secret = os.getenv(var, "").strip()
        if len(secret) >= 6:
            out = out.replace(secret, "***")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


class LLMError(RuntimeError):
    """大模型调用失败（消息已脱敏）。"""


def _extract_json(text: str) -> dict[str, Any]:
    """从模型输出中稳健提取第一个合法 JSON 对象。

    兼容：``` 代码块包裹、前后多余说明文字、BOM、JSON 后追加的尾巴文本等。
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("模型返回内容为空，无法解析 JSON。")
    cleaned = text.strip().lstrip("﻿")

    candidates: list[str] = []
    for fence in re.finditer(r"```(?:json|JSON)?\s*(.*?)```", cleaned, re.DOTALL):
        candidates.append(fence.group(1).strip())
    candidates.append(cleaned)

    decoder = json.JSONDecoder()
    for blob in candidates:
        try:
            obj = json.loads(blob)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        # 逐个 "{" 起点尝试 raw_decode，容忍前后噪声
        idx = blob.find("{")
        while idx != -1:
            try:
                obj, _ = decoder.raw_decode(blob, idx)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
            idx = blob.find("{", idx + 1)
    raise ValueError(f"模型返回内容不是合法 JSON，片段: {_redact(cleaned[:200])!r}")


def _describe_response(resp: requests.Response) -> str:
    ctype = resp.headers.get("Content-Type", "?")
    body = (resp.text or "")[:200].replace("\n", " ")
    return f"HTTP {resp.status_code} | Content-Type: {ctype} | 响应片段: {_redact(body)!r}"


def _post_json_with_retry(
    label: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int = REQUEST_TIMEOUT_SEC,
) -> dict[str, Any]:
    """POST 并返回 JSON；对 429/5xx/超时/连接错误按 2s、4s 退避重试，最多重试 2 次。"""
    attempts = len(RETRY_DELAYS_SEC) + 1
    last_msg = ""
    for attempt in range(1, attempts + 1):
        retryable = False
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_msg = f"网络超时/连接错误: {type(exc).__name__}"
            retryable = True
        except requests.RequestException as exc:
            raise LLMError(f"{label} 请求异常: {type(exc).__name__}: {_redact(exc)}") from None
        else:
            if 200 <= resp.status_code < 300:
                try:
                    return resp.json()
                except ValueError:
                    raise LLMError(f"{label} 返回非 JSON 响应: {_describe_response(resp)}") from None
            last_msg = _describe_response(resp)
            retryable = resp.status_code in RETRYABLE_STATUS
            if not retryable:
                raise LLMError(f"{label} 调用失败: {last_msg}")

        if attempt < attempts:
            delay = RETRY_DELAYS_SEC[attempt - 1]
            print(f"[llm][warn] {label} 第 {attempt} 次失败（{last_msg}），{delay}s 后重试...")
            _sleep(delay)
    raise LLMError(f"{label} 重试 {attempts - 1} 次后仍失败: {last_msg}")


# ---------------------------------------------------------------------------
# 各 Provider：返回 [(标签, 调用函数)]，每个调用函数返回模型的原始文本
# ---------------------------------------------------------------------------


def _extract_gemini_text(data: dict[str, Any]) -> str:
    """拼接 Gemini 响应中所有非 thought 的文本 part（兼容思考模型多 part 输出）。"""
    candidates = data.get("candidates") or []
    if not candidates:
        block = (data.get("promptFeedback") or {}).get("blockReason")
        raise LLMError(f"Gemini 未返回候选结果（blockReason={block}）")
    first = candidates[0] or {}
    parts = (first.get("content") or {}).get("parts") or []
    texts = [
        part.get("text", "")
        for part in parts
        if isinstance(part, dict) and part.get("thought") is not True and part.get("text")
    ]
    text = "".join(texts).strip()
    if not text:
        raise LLMError(f"Gemini 返回空文本（finishReason={first.get('finishReason')}）")
    return text


def _gemini_models() -> list[str]:
    preferred = os.getenv("GEMINI_MODEL", "").strip()
    return list(dict.fromkeys([m for m in (preferred, *DEFAULT_GEMINI_MODELS) if m]))


def _gemini_attempts(user_prompt: str) -> list[tuple[str, Callable[[], str]]]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"},
    }

    def make(model: str) -> Callable[[], str]:
        def call() -> str:
            data = _post_json_with_retry(
                f"Gemini {model}", GEMINI_ENDPOINT.format(model=model), headers, payload
            )
            return _extract_gemini_text(data)

        return call

    return [(f"Gemini {m}", make(m)) for m in _gemini_models()]


def _openai_attempts(user_prompt: str) -> list[tuple[str, Callable[[], str]]]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    base_url = (os.getenv("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("OPENAI_MODEL", "").strip()
    if not model:
        lower = base_url.lower()
        if "deepseek" in lower:
            model = "deepseek-chat"
        elif "dashscope" in lower:
            model = "qwen-plus"
        else:
            model = "gpt-4o-mini"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    label = f"OpenAI 兼容 {model}"

    def call() -> str:
        data = _post_json_with_retry(label, f"{base_url}/chat/completions", headers, payload)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise LLMError(f"{label} 响应结构异常: {_redact(json.dumps(data)[:200])}") from None

    return [(label, call)]


def _anthropic_attempts(user_prompt: str) -> list[tuple[str, Callable[[], str]]]:
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    model = os.getenv("ANTHROPIC_MODEL", "").strip() or DEFAULT_ANTHROPIC_MODEL
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "max_tokens": 8192,
        "temperature": 0.4,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    label = f"Anthropic {model}"

    def call() -> str:
        data = _post_json_with_retry(label, "https://api.anthropic.com/v1/messages", headers, payload)
        return "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if isinstance(block, dict) and block.get("type") == "text"
        )

    return [(label, call)]


def _github_models_attempts(user_prompt: str) -> list[tuple[str, Callable[[], str]]]:
    """已退役的 GitHub Models 兜底（仅显式开启时使用）。"""
    token = os.getenv("GITHUB_TOKEN", "").strip()
    preferred = os.getenv("GITHUB_MODEL", "").strip()
    models = list(dict.fromkeys(m for m in (preferred, "openai/gpt-4.1-mini") if m))
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/vnd.github+json",
    }

    def make(model: str) -> Callable[[], str]:
        label = f"GitHub Models {model}"

        def call() -> str:
            payload = {
                "model": model,
                "temperature": 0.4,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            }
            data = _post_json_with_retry(label, GITHUB_MODELS_ENDPOINT, headers, payload)
            try:
                return data["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, TypeError):
                raise LLMError(f"{label} 响应结构异常") from None

        return call

    return [(f"GitHub Models {m}", make(m)) for m in models]


_PROVIDER_BUILDERS: dict[str, Callable[[str], list[tuple[str, Callable[[], str]]]]] = {
    "gemini": _gemini_attempts,
    "openai": _openai_attempts,
    "anthropic": _anthropic_attempts,
    "github_models": _github_models_attempts,
}


def _env_true(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def detect_providers() -> list[str]:
    """按优先级返回所有已配置的 Provider。"""
    providers: list[str] = []
    if os.getenv("GEMINI_API_KEY", "").strip():
        providers.append("gemini")
    if os.getenv("OPENAI_API_KEY", "").strip():
        providers.append("openai")
    if os.getenv("ANTHROPIC_API_KEY", "").strip():
        providers.append("anthropic")
    if _env_true("GITHUB_MODELS_ENABLED") and os.getenv("GITHUB_TOKEN", "").strip():
        providers.append("github_models")
    return providers


def detect_provider() -> str | None:
    """向后兼容：返回优先级最高的 Provider。"""
    providers = detect_providers()
    return providers[0] if providers else None


# ---------------------------------------------------------------------------
# 结果规范化与质量校验
# ---------------------------------------------------------------------------

REQUIRED_ITEM_FIELDS = ("title_zh", "one_liner", "spoken_segment")


def _normalize_episode(
    result: dict[str, Any],
    candidates: list[NewsItem],
    date_str: str,
    top_n: int,
) -> tuple[dict[str, Any], int]:
    """规范化模型输出；丢弃关键字段为空的条目。返回 (结果, 有效条目数)。"""
    raw_items = result.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("大模型返回 JSON 中缺少 items 列表。")

    by_title = {normalize_title_key(c.title): c for c in candidates}
    by_url = {normalize_url(c.url).lower(): c for c in candidates if c.url}
    cleaned_items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        entry = {
            "category": str(it.get("category") or "行业动态").strip(),
            "title_zh": str(it.get("title_zh") or "").strip(),
            "title_en": str(it.get("title_en") or "").strip(),
            "one_liner": str(it.get("one_liner") or "").strip(),
            "spoken_segment": _clean_spoken_text(str(it.get("spoken_segment") or "")),
            "source": str(it.get("source") or "").strip(),
            "url": str(it.get("url") or "").strip(),
        }
        if any(not entry[f] for f in REQUIRED_ITEM_FIELDS):
            print(f"[llm][warn] 丢弃关键字段缺失的条目: {entry['title_zh'] or entry['title_en'] or '?'}")
            continue
        # 模型偶尔会改写 URL 大小写或丢失 URL：优先对齐回候选池中的原始链接
        match = by_url.get(normalize_url(entry["url"]).lower()) if entry["url"] else None
        if match is None and entry["title_en"]:
            match = by_title.get(normalize_title_key(entry["title_en"]))
        if match is not None:
            entry["url"] = match.url
            entry["source"] = entry["source"] or match.source
        if entry["url"]:
            if entry["url"] in seen_urls:
                continue
            seen_urls.add(entry["url"])
        cleaned_items.append(entry)
        if len(cleaned_items) >= top_n:
            break

    cleaned_items = [{"rank": idx, **e} for idx, e in enumerate(cleaned_items, start=1)]

    out = dict(result)
    out["items"] = cleaned_items
    out["intro_spoken"] = _clean_spoken_text(str(result.get("intro_spoken") or "")) or (
        f"早上好，欢迎收听 AI 世界趋势观测，今天是 {date_str}。下面为你带来今天全球 AI 领域最值得关注的 {len(cleaned_items)} 条动态。"
    )
    out["outro_spoken"] = _clean_spoken_text(str(result.get("outro_spoken") or "")) or (
        "以上就是今天的 AI 早报，感谢收听，我们明天早上同一时间再见。"
    )
    out["episode_title"] = str(result.get("episode_title") or f"AI 早报 {date_str}").strip()
    out["episode_summary"] = str(
        result.get("episode_summary") or f"{date_str} 全球 AI 最前沿 {len(cleaned_items)} 条精选动态。"
    ).strip()
    return out, len(cleaned_items)


def normalize_title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def curate_and_generate_script(
    candidates: list[NewsItem],
    date_str: str,
    top_n: int = TOP_N,
) -> dict[str, Any]:
    """调用大模型精选 Top N 并生成中文口播稿结构（多模型、多 Provider 自动回退）。"""
    if not candidates:
        raise ValueError("候选新闻池为空，无法生成早报。")

    providers = detect_providers()
    if not providers:
        hint = ""
        if os.getenv("GITHUB_TOKEN", "").strip():
            hint = "\n（检测到 GITHUB_TOKEN，但 GitHub Models 已退役，不再作为默认大模型。）"
        raise RuntimeError(
            "未检测到任何可用的大模型 API Key。请至少配置以下环境变量之一：\n"
            "  - GEMINI_API_KEY（推荐，Google AI Studio 免费额度）\n"
            "  - OPENAI_API_KEY（配合 OPENAI_BASE_URL / OPENAI_MODEL 支持 DeepSeek、通义千问等）\n"
            "  - ANTHROPIC_API_KEY" + hint
        )

    required = min(top_n, len(candidates))
    min_acceptable = max(1, required - 2)
    user_prompt = _build_user_prompt(candidates, date_str, top_n=required)

    errors: list[str] = []
    best_partial: tuple[dict[str, Any], int, str] | None = None

    for provider in providers:
        print(f"[llm] 使用 Provider: {provider}")
        for label, call in _PROVIDER_BUILDERS[provider](user_prompt):
            print(f"[llm] 调用 {label}...")
            try:
                raw_text = call()
                result, valid = _normalize_episode(_extract_json(raw_text), candidates, date_str, required)
            except Exception as exc:  # noqa: BLE001 - 任意失败都切换下一个候选模型
                msg = _redact(f"{label}: {exc}")
                print(f"[llm][warn] {msg}")
                errors.append(msg)
                continue

            if valid >= required:
                print(f"[llm] {label} 生成成功：{valid} 条有效口播条目。")
                result["llm_model"] = label
                return result

            msg = f"{label}: 有效条目仅 {valid}/{required} 条，尝试下一个模型"
            print(f"[llm][warn] {msg}")
            errors.append(msg)
            if best_partial is None or valid > best_partial[1]:
                best_partial = (result, valid, label)
        print(f"[llm][warn] Provider {provider} 全部模型失败，尝试下一个已配置的 Provider。")

    if best_partial and best_partial[1] >= min_acceptable:
        result, valid, label = best_partial
        print(f"[llm][warn] 采用条目不足的最佳结果 {label}（{valid}/{required} 条）。")
        result["llm_model"] = label
        return result

    raise RuntimeError("所有已配置的大模型均调用失败：\n  - " + "\n  - ".join(errors))


def _clean_spoken_text(text: str) -> str:
    """剔除残留的 Markdown 符号、网址和多余空白，保证 TTS 朗读干净自然。"""
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[#*`_~>\[\]]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


ORDINAL_TRANSITIONS = [
    "来看今天的第一条重磅消息。",
    "接着看第二条。",
    "第三条消息。",
    "来看第四条。",
    "接下来是第五条。",
    "现在进入下半场，第六条消息。",
    "第七条。",
    "接着看第八条。",
    "第九条消息。",
    "来看今天的最后一条，第十条。",
]


def build_spoken_segments(episode_data: dict[str, Any]) -> list[str]:
    """将结构化脚本拆分为适合逐段 TTS 合成的口播文本列表。"""
    segments: list[str] = []
    intro = episode_data.get("intro_spoken", "").strip()
    if intro:
        segments.append(intro)

    for idx, item in enumerate(episode_data.get("items", [])):
        prefix = (
            ORDINAL_TRANSITIONS[idx]
            if idx < len(ORDINAL_TRANSITIONS)
            else f"第{idx + 1}条消息。"
        )
        title_zh = item.get("title_zh", "").strip()
        body = item.get("spoken_segment", "").strip()
        if title_zh and title_zh not in body[:30]:
            seg = f"{prefix}{title_zh}。{body}"
        else:
            seg = f"{prefix}{body}"
        segments.append(seg)

    outro = episode_data.get("outro_spoken", "").strip()
    if outro:
        segments.append(outro)

    return segments
