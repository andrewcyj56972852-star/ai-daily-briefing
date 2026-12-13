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
RSS_FEEDS = [
    {
        "name": "OpenAI Official",
        "url": "https://openai.com/news/rss.xml",
        "weight": 42,
        "ai_only": True,
    },
    {
        "name": "Google AI Blog",
        "url": "https://blog.google/technology/ai/rss/",
        "weight": 40,
        "ai_only": True,
    },
    {
        "name": "Hugging Face Blog",
        "url": "https://huggingface.co/blog/feed.xml",
        "weight": 38,
        "ai_only": True,
    },
    {
        "name": "NVIDIA AI Blog",
        "url": "https://blogs.nvidia.com/blog/category/deep-learning/feed/",
        "weight": 34,
        "ai_only": True,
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
        "name": "VentureBeat AI",
        "url": "https://venturebeat.com/category/ai/feed/",
        "weight": 25,
        "ai_only": True,
    },
    {
        "name": "arXiv cs.AI",
        "url": "https://rss.arxiv.org/rss/cs.AI",
        "weight": 18,
        "ai_only": True,
        "max_items": 8,
    },
]
