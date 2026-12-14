"""视频号竖屏短视频：快节奏口播脚本 + 发布文案生成模块。

内容同源：直接读取 data/episodes.json 中已精选翻译好的 Top 10，不重新抓取新闻。

LLM 调用复用 src.curate_and_script 的 Provider 探测、Gemini 模型链、Header 传 Key、
退避重试与 _redact 脱敏能力；本模块只替换 System Prompt 与输出结构。
任何 LLM 失败（或 --no-llm / 无 Key）时自动回退为基于原 episode 截断拼装的兜底脚本，保证零断更。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src import curate_and_script as cs
from src.config import EPISODES_FILE, PODCAST_AUTHOR

COLUMN_NAME = "AI 世界趋势观测"
SLOGAN = "每天掌握全球 AI 最前沿 Top 10"
HASHTAGS = "#AI早报 #人工智能 #AI前沿 #科技资讯 #Andrew777"

# 字数 / 时长护栏
SPOKEN_SHORT_SOFT_MAX = 90
SPOKEN_SHORT_HARD_MAX = 105
INTRO_MAX = 60
OUTRO_MAX = 55
TITLE_ZH_MAX = 20
VIDEO_TITLE_MAX = 24
COVER_HEADLINE_MAX = 18
# 全片口播总字数上限（含每条的「第N条，标题。」播报前缀）；+8% 语速实测约 4.6 字/秒 ≈ 4 分 25 秒
TOTAL_SPOKEN_MAX = 1200
FALLBACK_TOTAL_MAX = 1150
CHARS_PER_SEC_EST = 4.6
# 视频脚本是短文本浓缩任务，单次请求超时比播客精排更短，避免拖慢流水线
LLM_TIMEOUT_SEC = int(os.getenv("VIDEO_LLM_TIMEOUT_SEC", "120"))

CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]

VIDEO_SYSTEM_PROMPT = """你是微信视频号头部科技博主的短视频编导兼口播撰稿人，栏目名「AI 世界趋势观测」，作者 Andrew777。
你会拿到今天已经精选好的 10 条全球 AI 前沿新闻（中文标题、一句话结论、完整口播稿）。
请把它们浓缩为一条 3 分 30 秒到 4 分 30 秒的竖屏快节奏口播短视频脚本：
- 每条必须用你自己的话重新浓缩改写，严禁照抄原口播稿的句子；
- spoken_short 第一句直接给出核心事实结论（谁、做了什么、关键数字），第二句点明意义或影响；
- 禁止「首先来看」「重磅炸弹」「让我们」等空洞开场套话；纯中文口语，短句，节奏明快；
- 严禁 URL、Markdown、括号注释、表情符号；数字口语化；
- 不要在 spoken_short 里重复说「第几条」（系统会统一加序号）。

只输出严格合法的 JSON 对象，不要任何多余文字：
{
  "video_title": "20字内吸睛视频号标题，如：12月14日 AI前沿Top10｜GPT-6.3引爆3D与电网AI",
  "cover_headline": "18字内封面大字主标题，可用 \\n 换行",
  "intro_spoken": "35-50字开场钩子：报日期 + 抛出今天最炸裂的1-2个看点",
  "items": [
    {"rank": 1, "category": "大模型/开源生态/AI Agent/前沿论文/算力硬件/行业动态", "title_zh": "16字内标题",
     "spoken_short": "75-90字口播（不少于70字），约17-22秒", "source": "来源", "url": "原样保留"}
  ],
  "outro_spoken": "30-45字结尾：一句话总结今天趋势 + 引导关注 Andrew777，每天早上准时更新"
}
"""


# ---------------------------------------------------------------------------
# 数据读取与日期格式
# ---------------------------------------------------------------------------


def load_episode(date: str | None = None, path: Path = EPISODES_FILE) -> dict[str, Any]:
    """读取指定日期（默认最新一期）的 episode 记录。"""
    if not path.exists():
        raise FileNotFoundError(f"未找到节目数据文件: {path}")
    episodes = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(episodes, list) or not episodes:
        raise ValueError(f"{path} 中没有任何节目记录。")
    episodes = [e for e in episodes if isinstance(e, dict) and isinstance(e.get("items"), list)]
    episodes.sort(key=lambda e: e.get("date", ""), reverse=True)
    if date:
        for ep in episodes:
            if ep.get("date") == date:
                return ep
        raise ValueError(f"data/episodes.json 中不存在日期 {date} 的节目。")
    return episodes[0]


def date_labels(date_str: str) -> dict[str, str]:
    """返回 {'cn': '12月14日', 'dot': '2026.12.14', 'weekday': '周一'}。"""
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    weekday = "一二三四五六日"[dt.weekday()]
    return {
        "cn": f"{dt.month}月{dt.day}日",
        "dot": dt.strftime("%Y.%m.%d"),
        "weekday": f"周{weekday}",
    }


# ---------------------------------------------------------------------------
# 文本护栏
# ---------------------------------------------------------------------------

_SENT_END = "。！？!?；;"


def clean_text(text: Any) -> str:
    text = cs._clean_spoken_text(str(text or ""))
    # 去除表情符号与括号注释
    text = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", text)
    text = re.sub(r"（[^）]{0,30}）|\([^)]{0,30}\)", "", text)
    return text.strip()


def truncate_at_sentence(text: str, max_chars: int, min_keep: int = 0) -> str:
    """超过 max_chars 时按句号等自然断句截断；找不到合适断点则在逗号处或硬截断并补句号。"""
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    cut = max(head.rfind(ch) for ch in _SENT_END)
    if cut + 1 >= max(min_keep, int(max_chars * 0.45)):
        return head[: cut + 1]
    comma = max(head.rfind(ch) for ch in "，,、")
    if comma + 1 >= max(min_keep, int(max_chars * 0.45)):
        return head[:comma] + "。"
    return head[: max_chars - 1] + "。"


def vis_len(text: str) -> float:
    """视觉宽度：汉字/全角计 1，ASCII 计 0.5（「16 字内」按视觉宽度衡量）。"""
    return sum(0.5 if ord(ch) < 128 else 1.0 for ch in text or "")


def shorten_title(title: str, max_chars: int = TITLE_ZH_MAX) -> str:
    """标题护栏：按视觉宽度截断，优先在冒号/逗号处断开，绝不切断英文单词。"""
    title = clean_text(title).rstrip("。")
    if vis_len(title) <= max_chars:
        return title
    for sep in ("：", ":", "，", ",", "｜", "|"):
        if sep in title:
            head = title[: title.index(sep)].strip()
            if 4 <= vis_len(head) <= max_chars:
                return head
    out = ""
    for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-+]*|\s+|.", title):
        if vis_len(out + tok) > max_chars:
            break
        out += tok
    return out.strip() or title[: int(max_chars)]


def item_spoken_text(item: dict[str, Any]) -> str:
    """单条新闻最终送入 TTS 的口播文本（含统一序号前缀）。"""
    rank = int(item.get("rank") or 1)
    num = CN_NUM[rank - 1] if 1 <= rank <= 10 else str(rank)
    prefix = "最后，第十条，" if rank == 10 else f"第{num}条，"
    title = item.get("title_zh", "").strip()
    body = item.get("spoken_short", "").strip()
    if title and title not in body[:24]:
        return f"{prefix}{title}。{body}"
    return f"{prefix}{body}"


def total_spoken_chars(script: dict[str, Any]) -> int:
    return (
        len(script.get("intro_spoken", ""))
        + sum(len(item_spoken_text(it)) for it in script.get("items", []))
        + len(script.get("outro_spoken", ""))
    )


def estimate_duration_sec(script: dict[str, Any]) -> float:
    """粗估配音总时长（含 1.5s 片头定帧与段间停顿）。"""
    segments = len(script.get("items", [])) + 2
    return total_spoken_chars(script) / CHARS_PER_SEC_EST + 1.5 + segments * 0.4


def enforce_budget(script: dict[str, Any], total_max: int = TOTAL_SPOKEN_MAX) -> dict[str, Any]:
    """逐步收紧每条 spoken_short 上限，直到全片字数落入预算（保证 < 5 分钟）。"""
    for it in script.get("items", []):
        it["spoken_short"] = truncate_at_sentence(it.get("spoken_short", ""), SPOKEN_SHORT_HARD_MAX)
    limit = SPOKEN_SHORT_HARD_MAX
    while total_spoken_chars(script) > total_max and limit > 40:
        limit -= 5
        for it in script["items"]:
            it["spoken_short"] = truncate_at_sentence(it["spoken_short"], limit)
    return script


# ---------------------------------------------------------------------------
# 发布文案
# ---------------------------------------------------------------------------


def build_caption(script: dict[str, Any], date_str: str) -> str:
    labels = date_labels(date_str)
    lines = [
        script.get("video_title") or f"{labels['cn']} AI前沿Top10",
        "",
        f"📅 {labels['dot']} {labels['weekday']} · {COLUMN_NAME}",
        f"{SLOGAN}，一条视频看懂今天全球 AI 大事：",
        "",
    ]
    for it in script.get("items", []):
        lines.append(f"{int(it.get('rank', 0)):02d}｜{it.get('title_zh', '')}")
    lines += [
        "",
        f"关注 @{PODCAST_AUTHOR}，每天早上准时更新 AI 早报 🔔",
        "",
        HASHTAGS,
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 兜底脚本（零断更）
# ---------------------------------------------------------------------------


def _sentences(text: str) -> list[str]:
    parts = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", text or "")
    return [p.strip() for p in parts if p.strip()]


_FILLER = re.compile(r"^(首先|接着|然后|最后|另外|此外)?(来看|看看)?(今天|本期)?.{0,10}(重磅|消息|炸弹|新闻|动态)[。！]$")


def _fallback_spoken_short(item: dict[str, Any], max_chars: int) -> str:
    one = clean_text(item.get("one_liner", "")).rstrip("。") + "。"
    body = [s for s in _sentences(clean_text(item.get("spoken_segment", ""))) if not _FILLER.match(s)]
    out = one if len(one) > 1 else ""
    # 结论句 +（能放下的）中段事实句 + 原口播最后一句「意义」总结
    last = body[-1] if body else ""
    if last and len(out) + len(last) > max_chars:
        last = ""
    for mid in body[1:-1]:
        if len(out) + len(mid) + len(last) <= max_chars:
            out += mid
            break
    out += last
    if len(out) < 55 and len(body) > 1:
        out = one + truncate_at_sentence("".join(body[1:]), max_chars - len(one))
    if len(out) < 30 and body:
        out = truncate_at_sentence("".join(body), max_chars)
    return truncate_at_sentence(out, max_chars)


_OPENING_FILLER = re.compile(r"^[^。！？]{0,22}(首先|重磅|炸弹|让我们|来看|欢迎)[^。！？]{0,22}[。！？]")


def strip_filler(text: str) -> str:
    """去掉首句空洞套话（如「首先来看今天最受瞩目的重磅炸弹。」），仅当后面还有实质内容时。"""
    m = _OPENING_FILLER.match(text or "")
    if m and len(text) - m.end() >= 30:
        return text[m.end():].strip()
    return text


def is_copied(spoken: str, original: str, threshold: float = 0.85) -> bool:
    """spoken_short 的句子大部分原样出现在原口播稿中 → 判定为照抄。"""
    sents = [x for x in _sentences(spoken) if len(x) >= 8]
    if not sents or not original:
        return False
    hit = sum(len(x) for x in sents if x.rstrip("。！？!?；;") in original)
    return hit / max(1, sum(len(x) for x in sents)) >= threshold


def build_fallback_script(episode: dict[str, Any]) -> dict[str, Any]:
    date_str = episode["date"]
    labels = date_labels(date_str)
    items: list[dict[str, Any]] = []
    for idx, it in enumerate(episode.get("items", [])[:10], start=1):
        items.append(
            {
                "rank": idx,
                "category": str(it.get("category") or "行业动态").strip(),
                "title_zh": shorten_title(it.get("title_zh", "")),
                "spoken_short": _fallback_spoken_short(it, 96),
                "source": str(it.get("source") or "").strip(),
                "url": str(it.get("url") or "").strip(),
                "one_liner": clean_text(it.get("one_liner", "")),
                "title_en": str(it.get("title_en") or "").strip(),
            }
        )
    t1 = items[0]["title_zh"] if items else "AI 新动态"
    t2 = items[1]["title_zh"] if len(items) > 1 else ""
    hook = f"{t1}，还有{t2}" if t2 else t1
    intro = truncate_at_sentence(f"{labels['cn']}，全球AI前沿Top10来了！今天最炸裂的是{hook}，马上开看。", INTRO_MAX)
    outro = f"以上就是{labels['cn']}的AI前沿Top10。关注{PODCAST_AUTHOR}，每天早上准时更新，带你看懂AI世界。"
    script = {
        "video_title": f"{labels['cn']} AI前沿Top10｜{shorten_title(_headline_from(episode, items), 9)}",
        "cover_headline": _headline_from(episode, items),
        "intro_spoken": intro,
        "items": items,
        "outro_spoken": outro,
        "llm_model": "fallback",
    }
    return enforce_budget(script, total_max=FALLBACK_TOTAL_MAX)


def _headline_from(episode: dict[str, Any], items: list[dict[str, Any]]) -> str:
    title = str(episode.get("title") or "")
    if "｜" in title:
        head = title.split("｜", 1)[1].strip()
    elif items:
        head = items[0]["title_zh"]
    else:
        head = "今日 AI 前沿速览"
    return shorten_title(head, COVER_HEADLINE_MAX)


# ---------------------------------------------------------------------------
# LLM 浓缩（复用 curate_and_script 的 Provider/重试/脱敏能力）
# ---------------------------------------------------------------------------


def _build_user_prompt(episode: dict[str, Any]) -> str:
    labels = date_labels(episode["date"])
    lines = [f"今天是 {episode['date']}（{labels['cn']}）。本期播客标题：{episode.get('title', '')}", ""]
    for it in episode.get("items", [])[:10]:
        lines.append(
            f"[{it.get('rank')}] 分类: {it.get('category')} | 标题: {it.get('title_zh')} | 来源: {it.get('source')}\n"
            f"    链接: {it.get('url')}\n"
            f"    一句话: {it.get('one_liner')}\n"
            f"    口播稿: {it.get('spoken_segment', '')[:260]}"
        )
    return "\n".join(lines)


def _llm_attempts(system_prompt: str, user_prompt: str) -> list[tuple[str, Callable[[], str]]]:
    attempts: list[tuple[str, Callable[[], str]]] = []
    for provider in cs.detect_providers():
        if provider == "gemini":
            key = os.getenv("GEMINI_API_KEY", "").strip()
            headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
            payload = {
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {"temperature": 0.5, "responseMimeType": "application/json"},
            }

            def make(model: str, headers=headers, payload=payload) -> Callable[[], str]:
                return lambda: cs._extract_gemini_text(
                    cs._post_json_with_retry(
                        f"Gemini {model}", cs.GEMINI_ENDPOINT.format(model=model), headers, payload,
                        timeout=LLM_TIMEOUT_SEC,
                    )
                )

            attempts += [(f"Gemini {m}", make(m)) for m in cs._gemini_models()]
        elif provider == "openai":
            key = os.getenv("OPENAI_API_KEY", "").strip()
            base = (os.getenv("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1").rstrip("/")
            model = os.getenv("OPENAI_MODEL", "").strip()
            if not model:
                lower = base.lower()
                model = "deepseek-chat" if "deepseek" in lower else "qwen-plus" if "dashscope" in lower else "gpt-4o-mini"
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            payload = {
                "model": model,
                "temperature": 0.5,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            label = f"OpenAI 兼容 {model}"

            def call_openai(label=label, base=base, headers=headers, payload=payload) -> str:
                data = cs._post_json_with_retry(label, f"{base}/chat/completions", headers, payload, timeout=LLM_TIMEOUT_SEC)
                try:
                    return data["choices"][0]["message"]["content"] or ""
                except (KeyError, IndexError, TypeError):
                    raise cs.LLMError(f"{label} 响应结构异常") from None

            attempts.append((label, call_openai))
        elif provider == "anthropic":
            key = os.getenv("ANTHROPIC_API_KEY", "").strip()
            model = os.getenv("ANTHROPIC_MODEL", "").strip() or cs.DEFAULT_ANTHROPIC_MODEL
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"}
            payload = {
                "model": model,
                "max_tokens": 4096,
                "temperature": 0.5,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
            label = f"Anthropic {model}"

            def call_anthropic(label=label, headers=headers, payload=payload) -> str:
                data = cs._post_json_with_retry(label, "https://api.anthropic.com/v1/messages", headers, payload, timeout=LLM_TIMEOUT_SEC)
                return "".join(
                    b.get("text", "") for b in data.get("content", []) if isinstance(b, dict) and b.get("type") == "text"
                )

            attempts.append((label, call_anthropic))
    return attempts


def normalize_video_script(raw: dict[str, Any], episode: dict[str, Any]) -> dict[str, Any]:
    """把 LLM 输出与兜底脚本合并：缺失/过短字段逐项回退，统一施加字数护栏。"""
    fallback = build_fallback_script(episode)
    raw_items = raw.get("items") if isinstance(raw.get("items"), list) else []
    by_rank = {}
    for it in raw_items:
        if isinstance(it, dict):
            try:
                by_rank[int(it.get("rank"))] = it
            except (TypeError, ValueError):
                continue
    originals = {int(it.get("rank") or i): clean_text(it.get("spoken_segment", ""))
                 for i, it in enumerate(episode.get("items", [])[:10], start=1)}
    items = []
    copied = 0
    for fb in fallback["items"]:
        src = by_rank.get(fb["rank"], {})
        spoken = strip_filler(clean_text(src.get("spoken_short", "")))
        if spoken and is_copied(spoken, originals.get(fb["rank"], "")):
            copied += 1
        title = shorten_title(src.get("title_zh", "")) if src.get("title_zh") else ""
        items.append(
            {
                **fb,
                "title_zh": title or fb["title_zh"],
                "category": str(src.get("category") or fb["category"]).strip()[:8] or fb["category"],
                "spoken_short": spoken if len(spoken) >= 30 else fb["spoken_short"],
                # url / source 以 episode 原始数据为准（防止模型改写链接）
            }
        )
    if len(items) < 1:
        raise ValueError("视频脚本没有任何条目。")
    if copied >= 5:
        raise ValueError(f"模型照抄原口播稿（{copied}/10 条），视为低质量输出。")

    def pick(key: str, max_chars: int, min_chars: int) -> str:
        val = clean_text(raw.get(key, ""))
        return truncate_at_sentence(val, max_chars) if len(val) >= min_chars else fallback[key]

    headline = str(raw.get("cover_headline") or "").replace("\\n", "\n").strip()
    headline = re.sub(r"[ \t]+", " ", headline)
    if not (4 <= len(headline.replace("\n", "")) <= COVER_HEADLINE_MAX + 2):
        headline = fallback["cover_headline"]
    video_title = clean_text(raw.get("video_title", ""))
    if not (6 <= vis_len(video_title) <= VIDEO_TITLE_MAX):
        video_title = fallback["video_title"]

    script = {
        "video_title": video_title,
        "cover_headline": headline,
        "intro_spoken": pick("intro_spoken", INTRO_MAX, 15),
        "items": items,
        "outro_spoken": pick("outro_spoken", OUTRO_MAX, 12),
    }
    if PODCAST_AUTHOR not in script["outro_spoken"]:
        script["outro_spoken"] = truncate_at_sentence(script["outro_spoken"], 30).rstrip("。") + f"。关注{PODCAST_AUTHOR}，每天早上准时更新。"
    return enforce_budget(script)


def generate_video_script(episode: dict[str, Any], use_llm: bool = True) -> dict[str, Any]:
    """生成视频号脚本；返回字段含 caption_text 与 llm_model（fallback 表示兜底）。"""
    script: dict[str, Any] | None = None
    if use_llm and cs.detect_providers():
        user_prompt = _build_user_prompt(episode)
        for label, call in _llm_attempts(VIDEO_SYSTEM_PROMPT, user_prompt):
            print(f"[video-llm] 调用 {label}...")
            try:
                script = normalize_video_script(cs._extract_json(call()), episode)
                script["llm_model"] = label
                print(f"[video-llm] {label} 生成成功。")
                break
            except Exception as exc:  # noqa: BLE001 - 任意失败切换下一个模型
                print(f"[video-llm][warn] {cs._redact(f'{label}: {exc}')}")
                script = None
    elif use_llm:
        print("[video-llm] 未检测到大模型 API Key，使用兜底精华版脚本。")
    if script is None:
        if use_llm:
            print("[video-llm] 所有 LLM 不可用，自动使用兜底精华版脚本（零断更）。")
        script = build_fallback_script(episode)

    script["date"] = episode["date"]
    script["caption_text"] = build_caption(script, episode["date"])
    script["total_chars"] = total_spoken_chars(script)
    script["estimated_sec"] = round(estimate_duration_sec(script), 1)
    return script


def spoken_segments(script: dict[str, Any]) -> list[dict[str, Any]]:
    """[{kind: intro|item|outro, text, item?}]，用于 TTS 与画面分段。"""
    segs: list[dict[str, Any]] = [{"kind": "intro", "text": script["intro_spoken"], "item": None}]
    for it in script["items"]:
        segs.append({"kind": "item", "text": item_spoken_text(it), "item": it})
    segs.append({"kind": "outro", "text": script["outro_spoken"], "item": None})
    return segs
