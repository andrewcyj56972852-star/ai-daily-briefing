"""全局配置：播客元数据、AI 一手信源清单、去重与语音参数。"""

from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
SITE_DIR = ROOT_DIR / "site"
EPISODES_DIR = SITE_DIR / "episodes"

HISTORY_FILE = DATA_DIR / "history.json"
EPISODES_FILE = DATA_DIR / "episodes.json"


def _default_site_base_url() -> str:
    env_url = os.getenv("SITE_BASE_URL", "").strip().rstrip("/")
    if env_url:
        return env_url
    gh_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if "/" in gh_repo:
        owner, repo = gh_repo.split("/", 1)
        return f"https://{owner}.github.io/{repo}"
    return "https://andrewcyj56972852-star.github.io/ai-daily-briefing"


SITE_BASE_URL = _default_site_base_url()

PODCAST_TITLE = os.getenv("PODCAST_TITLE", "AI 世界趋势观测 · 每日早报")
PODCAST_SUBTITLE = "每天 8 分钟，用听的方式掌握全球 AI 最前沿 Top 10"
PODCAST_DESCRIPTION = (
    "全自动每日追踪全球 AI 领域最前沿动态（Hacker News、Hugging Face 热门论文、"
    "OpenAI/DeepMind/Anthropic 等一手源与顶级科技媒体），英文自动精译并改写为"
    "自然流畅的中文口播早报，每天早上准时更新。"
)
PODCAST_AUTHOR = os.getenv("PODCAST_AUTHOR", "AI Trend Radar")
PODCAST_EMAIL = os.getenv("PODCAST_EMAIL", "ai-trend-radar@example.com")
PODCAST_LANGUAGE = "zh-cn"

# 微软 edge-tts 免费中文音色
# 推荐男声：zh-CN-YunxiNeural / zh-CN-YunjianNeural
# 推荐女声：zh-CN-XiaoxiaoNeural / zh-CN-XiaoyiNeural
TTS_VOICE = os.getenv("TTS_VOICE", "zh-CN-YunxiNeural")
TTS_RATE = os.getenv("TTS_RATE", "+5%")

# 保留最近多少期音频（防止 GitHub 仓库体积无限增长）
MAX_EPISODES = int(os.getenv("MAX_EPISODES", "45"))

# 抓取时间窗口（小时）：抓取近 48 小时，优先近 24 小时
FETCH_LOOKBACK_HOURS = int(os.getenv("FETCH_LOOKBACK_HOURS", "48"))

# 官方一手博客更新频率低（周末常停更），单独放宽时间窗口，避免周一抓到 0 条；
# 由 data/history.json 跨天去重，保证不会重复播报。
OFFICIAL_LOOKBACK_HOURS = int(os.getenv("OFFICIAL_LOOKBACK_HOURS", "72"))

# Reddit 在 GitHub Actions 云端 runner 上固定返回 403，可通过 ENABLE_REDDIT=false 关闭
ENABLE_REDDIT = os.getenv("ENABLE_REDDIT", "true").strip().lower() not in {"0", "false", "no", "off"}

# 候选池保留数量（交给大模型精排 Top 10）
CANDIDATE_POOL_SIZE = 32
TOP_N = 10

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; AITrendRadarBot/1.0; "
        "+https://github.com/ai-daily-briefing)"
    ),
    "Accept": "application/json, application/xml, application/rss+xml, text/xml;q=0.9, */*;q=0.8",
}

# 部分媒体（如 VentureBeat）对 Bot UA 返回 429，遇到 403/429 时用常规浏览器 UA 温和重试一次
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

# Hacker News AI 关键词过滤（不区分大小写）
AI_KEYWORDS = [
    "ai", "llm", "gpt", "claude", "gemini", "openai", "anthropic", "deepmind",
    "deepseek", "qwen", "llama", "mistral", "huggingface", "hugging face",
    "transformer", "diffusion", "agent", "agentic", "mcp", "rag",
    "reasoning", "multimodal", "vlm", "tts", "whisper", "sora", "veo",
    "nvidia", "cuda", "gpu", "tpu", "inference", "fine-tun", "rlhf",
    "neural", "machine learning", "deep learning", "foundation model",
    "cursor", "copilot", "windsurf", "codex", "open-source model",
    "benchmark", "evals", "robotics", "embodied", "world model",
]

# RSS / Atom 一手源与权威 AI 科技媒体
# weight 越高，表示越接近一手官方或高密度信号源
# ai_only=True 表示整站均为 AI 内容；False 表示需经过 AI_KEYWORDS 关键词过滤
# lookback_hours：单独覆盖抓取窗口（官方博客默认 OFFICIAL_LOOKBACK_HOURS）
# browser_ua=True：直接使用浏览器 UA（对 Bot UA 限流的站点）
# 2026-12-14 实测：以下源均 HTTP 200 且最新条目在 4 天内（VentureBeat 对 Bot UA 返回 429，已启用 browser_ua）
RSS_FEEDS = [
    {
        "name": "OpenAI Official",
        "url": "https://openai.com/news/rss.xml",
        "weight": 42,
        "ai_only": True,
        "lookback_hours": OFFICIAL_LOOKBACK_HOURS,
    },
    {
        "name": "Google DeepMind Blog",
        "url": "https://deepmind.google/blog/rss.xml",
        "weight": 41,
        "ai_only": True,
        "lookback_hours": OFFICIAL_LOOKBACK_HOURS,
    },
    {
        "name": "Google AI Blog",
        "url": "https://blog.google/technology/ai/rss/",
        "weight": 40,
        "ai_only": True,
        "lookback_hours": OFFICIAL_LOOKBACK_HOURS,
    },
    {
        "name": "Hugging Face Blog",
        "url": "https://huggingface.co/blog/feed.xml",
        "weight": 38,
        "ai_only": True,
        "lookback_hours": OFFICIAL_LOOKBACK_HOURS,
    },
    {
        "name": "Google Research Blog",
        "url": "https://research.google/blog/rss/",
        "weight": 36,
        "ai_only": False,
        "lookback_hours": OFFICIAL_LOOKBACK_HOURS,
    },
    {
        # 原 /blog/category/deep-learning/feed/ 自 2026-10 停更，改用官方主站 RSS + 关键词过滤
        "name": "NVIDIA Blog",
        "url": "https://blogs.nvidia.com/feed/",
        "weight": 34,
        "ai_only": False,
        "lookback_hours": OFFICIAL_LOOKBACK_HOURS,
    },
    {
        "name": "Simon Willison",
        "url": "https://simonwillison.net/atom/everything/",
        "weight": 32,
        "ai_only": False,
    },
    {
        "name": "MIT Tech Review AI",
        "url": "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "weight": 30,
        "ai_only": True,
    },
    {
        "name": "TechCrunch AI",
        "url": "https://techcrunch.com/category/artificial-intelligence/feed/",
        "weight": 28,
        "ai_only": True,
    },
    {
        "name": "The Verge AI",
        "url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
        "weight": 26,
        "ai_only": True,
    },
    {
        # 原 /category/ai/feed/ 自 2026-08 停更；主站 RSS 活跃，配合关键词过滤
        "name": "VentureBeat AI",
        "url": "https://venturebeat.com/feed/",
        "weight": 25,
        "ai_only": False,
        "browser_ua": True,
    },
    {
        "name": "arXiv cs.AI",
        "url": "https://rss.arxiv.org/rss/cs.AI",
        "weight": 18,
        "ai_only": True,
        "max_items": 8,
    },
]
