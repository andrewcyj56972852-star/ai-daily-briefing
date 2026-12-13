"""大模型精排 Top 10 + 英文翻译 + 中文“听觉口播稿”生成模块。

自动识别并支持任意一家大模型 API（优先级：GEMINI -> OPENAI兼容/DeepSeek/千问 -> ANTHROPIC -> GitHub Models 免费内置）：
- GEMINI_API_KEY (+ 可选 GEMINI_MODEL)
- OPENAI_API_KEY (+ 可选 OPENAI_BASE_URL, OPENAI_MODEL)
- ANTHROPIC_API_KEY (+ 可选 ANTHROPIC_MODEL)
- GITHUB_TOKEN（GitHub Actions 内置 models: read 权限，零外部 Key 免费可用）
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

from src.config import TOP_N
from src.fetch_news import NewsItem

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


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


def _call_gemini(user_prompt: str) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    preferred = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    models = [preferred] + [m for m in ("gemini-2.5-flash", "gemini-2.0-flash") if m != preferred]

    last_err: Exception | None = None
    for model in models:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.4,
                "responseMimeType": "application/json",
            },
        }
        try:
            print(f"[llm] 调用 Gemini ({model})...")
            resp = requests.post(url, json=payload, timeout=120)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except Exception as exc:
            print(f"[llm][warn] Gemini {model} 调用失败: {exc}")
            last_err = exc
    raise RuntimeError(f"Gemini 全部模型调用失败: {last_err}")


def _call_openai_compatible(user_prompt: str) -> str:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    model = os.getenv("OPENAI_MODEL", "").strip()
    if not model:
        if "deepseek" in base_url.lower():
            model = "deepseek-chat"
        elif "dashscope" in base_url.lower():
            model = "qwen-plus"
        else:
            model = "gpt-4o-mini"

    url = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.4,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    # OpenAI / DeepSeek / Qwen 均支持 json_object
    if "anthropic" not in base_url.lower():
        payload["response_format"] = {"type": "json_object"}

    print(f"[llm] 调用 OpenAI 兼容接口 ({model} @ {base_url})...")
    resp = requests.post(url, headers=headers, json=payload, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def _call_anthropic(user_prompt: str) -> str:
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    model = os.getenv("ANTHROPIC_MODEL", "claude-3-5-haiku-latest").strip()
    url = "https://api.anthropic.com/v1/messages"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "max_tokens": 4096,
        "temperature": 0.4,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    print(f"[llm] 调用 Anthropic ({model})...")
    resp = requests.post(url, headers=headers, json=payload, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    return "".join(
        block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"
    )


def _call_github_models(user_prompt: str) -> str:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    preferred = os.getenv("GITHUB_MODEL", "").strip()
    models = [m for m in (preferred, "openai/gpt-4.1-mini", "openai/gpt-4o-mini", "openai/gpt-4o") if m]
    # 去重保序
    dedup_models = list(dict.fromkeys(models))

    url = "https://models.github.ai/inference/chat/completions"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/vnd.github+json",
    }

    last_err: Exception | None = None
    for model in dedup_models:
        payload = {
            "model": model,
            "temperature": 0.4,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            print(f"[llm] 调用 GitHub Models 免费内置接口 ({model})...")
            resp = requests.post(url, headers=headers, json=payload, timeout=120)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except Exception as exc:
            print(f"[llm][warn] GitHub Models {model} 调用失败: {exc}")
            last_err = exc
    raise RuntimeError(f"GitHub Models 全部候选模型调用失败: {last_err}")


def detect_provider() -> str | None:
    if os.getenv("GEMINI_API_KEY", "").strip():
        return "gemini"
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    if os.getenv("ANTHROPIC_API_KEY", "").strip():
        return "anthropic"
    if os.getenv("GITHUB_TOKEN", "").strip():
        return "github_models"
    return None


def curate_and_generate_script(
    candidates: list[NewsItem],
    date_str: str,
    top_n: int = TOP_N,
) -> dict[str, Any]:
    """调用大模型精选 Top N 并生成中文口播稿结构。"""
    if not candidates:
        raise ValueError("候选新闻池为空，无法生成早报。")

    provider = detect_provider()
    if not provider:
        raise RuntimeError(
            "未检测到任何大模型 API Key。请至少配置以下环境变量之一：\n"
            "  - GITHUB_TOKEN（GitHub Actions 开启 models: read 后自动提供，免外部 Key）\n"
            "  - GEMINI_API_KEY（Google AI Studio）\n"
            "  - OPENAI_API_KEY（配合 OPENAI_BASE_URL / OPENAI_MODEL 支持 DeepSeek、通义千问等）\n"
            "  - ANTHROPIC_API_KEY"
        )

    user_prompt = _build_user_prompt(candidates, date_str, top_n=min(top_n, len(candidates)))

    if provider == "gemini":
        raw_text = _call_gemini(user_prompt)
    elif provider == "openai":
        raw_text = _call_openai_compatible(user_prompt)
    elif provider == "anthropic":
        raw_text = _call_anthropic(user_prompt)
    else:
        raw_text = _call_github_models(user_prompt)

    result = _extract_json(raw_text)
    items = result.get("items") or []
    if not items:
        raise ValueError("大模型返回 JSON 中缺少 items 字段。")

    # 规范化每条字段，确保 url 和序号完整
    cleaned_items: list[dict[str, Any]] = []
    for idx, it in enumerate(items[:top_n], start=1):
        cleaned_items.append(
            {
                "rank": idx,
                "category": (it.get("category") or "行业动态").strip(),
                "title_zh": (it.get("title_zh") or it.get("title_en") or f"AI 动态 {idx}").strip(),
                "title_en": (it.get("title_en") or "").strip(),
                "one_liner": (it.get("one_liner") or "").strip(),
                "spoken_segment": _clean_spoken_text(it.get("spoken_segment") or ""),
                "source": (it.get("source") or "").strip(),
                "url": (it.get("url") or "").strip(),
            }
        )

    result["items"] = cleaned_items
    result["intro_spoken"] = _clean_spoken_text(result.get("intro_spoken") or "")
    result["outro_spoken"] = _clean_spoken_text(result.get("outro_spoken") or "")
    result["episode_title"] = (
        result.get("episode_title") or f"AI 早报 {date_str}"
    ).strip()
    result["episode_summary"] = (
        result.get("episode_summary") or f"{date_str} 全球 AI 最前沿 {len(cleaned_items)} 条精选动态。"
    ).strip()
    return result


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
