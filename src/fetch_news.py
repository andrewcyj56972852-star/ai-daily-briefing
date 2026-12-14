"""多源全球 AI 前沿资讯抓取、去重、跨天过滤与初筛打分模块。"""

from __future__ import annotations

import calendar
import html
import json
import math
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import feedparser
import requests

from src.config import (
    AI_KEYWORDS,
    BROWSER_HEADERS,
    CANDIDATE_POOL_SIZE,
    ENABLE_REDDIT,
    FETCH_LOOKBACK_HOURS,
    HISTORY_FILE,
    HTTP_HEADERS,
    RSS_FEEDS,
)

# 403/429 等常见限流状态：温和重试一次（换浏览器 UA）后放弃，不影响主流程
SOFT_BLOCK_STATUS = {403, 429}

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "ref", "source", "fbclid", "gclid", "mc_cid", "mc_eid",
}

KEYWORD_PATTERN = re.compile(
    r"(?<![a-z0-9])(" + "|".join(re.escape(k) for k in AI_KEYWORDS) + r")(?![a-z0-9])",
    re.IGNORECASE,
)


@dataclass
class NewsItem:
    title: str
    url: str
    source: str
    summary: str = ""
    published_at: str = ""
    popularity: float = 0.0
    source_weight: float = 20.0
    cross_sources: list[str] = field(default_factory=list)
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_url(url: str) -> str:
    """URL 归一化：去除追踪参数、www 前缀与尾部斜杠。"""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS
    ]
    path = parsed.path.rstrip("/")
    return urlunparse(("https", netloc, path, "", urlencode(query_pairs), ""))


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", title.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def strip_html(text: str, max_len: int = 420) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def is_ai_related(title: str, summary: str = "") -> bool:
    blob = f"{title} {summary[:200]}"
    return bool(KEYWORD_PATTERN.search(blob))


def title_similarity(a: str, b: str) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq_ratio = SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    jaccard = len(ta & tb) / max(1, len(ta | tb))
    return max(seq_ratio, jaccard)


def fetch_hacker_news(cutoff: datetime) -> list[NewsItem]:
    """通过 HN Algolia API 抓取近 48 小时高分 AI 相关讨论。"""
    items: list[NewsItem] = []
    cutoff_ts = int(cutoff.timestamp())
    url = "https://hn.algolia.com/api/v1/search"
    params = {
        "tags": "story",
        "numericFilters": f"created_at_i>{cutoff_ts},points>45",
        "hitsPerPage": 120,
    }
    try:
        resp = requests.get(url, params=params, headers=HTTP_HEADERS, timeout=15)
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
        for hit in hits:
            title = (hit.get("title") or "").strip()
            story_url = (hit.get("url") or "").strip()
            if not story_url:
                story_url = f"https://news.ycombinator.com/item?id={hit.get('objectID', '')}"
            story_text = strip_html(hit.get("story_text") or "")
            if not title or not is_ai_related(title, story_text):
                continue
            points = float(hit.get("points") or 0)
            comments = float(hit.get("num_comments") or 0)
            pop = min(45.0, math.log1p(points) * 6.0 + math.log1p(comments) * 2.5)
            created_i = hit.get("created_at_i")
            pub_iso = (
                datetime.fromtimestamp(created_i, tz=timezone.utc).isoformat()
                if created_i
                else ""
            )
            items.append(
                NewsItem(
                    title=title,
                    url=story_url,
                    source="Hacker News",
                    summary=story_text or f"Hacker News 热度 {int(points)} 赞 / {int(comments)} 评论",
                    published_at=pub_iso,
                    popularity=pop,
                    source_weight=32.0,
                )
            )
        print(f"[fetch] Hacker News: {len(items)} 条 AI 候选")
    except Exception as exc:
        print(f"[fetch][warn] Hacker News 抓取失败: {exc}")
    return items


def fetch_huggingface_papers() -> list[NewsItem]:
    """抓取 Hugging Face Daily Papers 热门论文。"""
    items: list[NewsItem] = []
    url = "https://huggingface.co/api/daily_papers"
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return items
        for entry in data[:15]:
            paper = entry.get("paper") or {}
            paper_id = paper.get("id") or ""
            title = (paper.get("title") or entry.get("title") or "").strip()
            summary = strip_html(paper.get("summary") or entry.get("summary") or "")
            upvotes = float(paper.get("upvotes") or 0)
            if not title or not paper_id:
                continue
            pub_str = entry.get("publishedAt") or paper.get("publishedAt") or ""
            pop = min(35.0, math.log1p(upvotes) * 7.5)
            items.append(
                NewsItem(
                    title=title,
                    url=f"https://huggingface.co/papers/{paper_id}",
                    source="Hugging Face Daily Papers",
                    summary=summary,
                    published_at=pub_str,
                    popularity=pop,
                    source_weight=34.0,
                )
            )
        print(f"[fetch] Hugging Face Daily Papers: {len(items)} 条论文候选")
    except Exception as exc:
        print(f"[fetch][warn] Hugging Face Daily Papers 抓取失败: {exc}")
    return items


def fetch_reddit_ai() -> list[NewsItem]:
    """抓取 Reddit r/LocalLLaMA 与 r/MachineLearning 当日热帖（容错可选源）。"""
    items: list[NewsItem] = []
    if not ENABLE_REDDIT:
        print("[fetch] Reddit 已通过 ENABLE_REDDIT=false 关闭，跳过")
        return items
    headers = {"User-Agent": "python:ai-trend-radar:v1.0 (daily news digest)"}
    for sub in ("LocalLLaMA", "MachineLearning"):
        url = f"https://www.reddit.com/r/{sub}/top.json?t=day&limit=12"
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            if resp.status_code in SOFT_BLOCK_STATUS:
                # 云端 runner IP 常被 Reddit 整体封禁，后续子版块同样会失败，直接跳过全部
                print(
                    f"[fetch][info] Reddit 返回 HTTP {resp.status_code}（云端 IP 常见限流/封禁），"
                    "本次跳过 Reddit 信源"
                )
                break
            if resp.status_code != 200:
                print(f"[fetch][warn] Reddit r/{sub} 返回 HTTP {resp.status_code}，已跳过")
                continue
            children = resp.json().get("data", {}).get("children", [])
            added = 0
            for child in children:
                d = child.get("data") or {}
                if d.get("stickied"):
                    continue
                title = (d.get("title") or "").strip()
                score = float(d.get("ups") or d.get("score") or 0)
                if not title or score < 120:
                    continue
                permalink = f"https://www.reddit.com{d.get('permalink', '')}"
                target_url = d.get("url_overridden_by_dest") or permalink
                if target_url.startswith("https://i.redd.it") or target_url.startswith("https://v.redd.it"):
                    target_url = permalink
                summary = strip_html(d.get("selftext") or "") or f"Reddit r/{sub} 热度 {int(score)} 赞"
                created_utc = d.get("created_utc")
                pub_iso = (
                    datetime.fromtimestamp(created_utc, tz=timezone.utc).isoformat()
                    if created_utc
                    else ""
                )
                items.append(
                    NewsItem(
                        title=title,
                        url=target_url,
                        source=f"Reddit r/{sub}",
                        summary=summary,
                        published_at=pub_iso,
                        popularity=min(32.0, math.log1p(score) * 4.5),
                        source_weight=24.0,
                    )
                )
                added += 1
            print(f"[fetch] Reddit r/{sub}: {added} 条候选")
        except Exception as exc:
            print(f"[fetch][warn] Reddit r/{sub} 抓取失败: {exc}")
    return items


def _get_feed(name: str, url: str, prefer_browser: bool = False) -> requests.Response | None:
    """GET RSS；遇 403/429 时等待片刻并换浏览器 UA 温和重试一次，仍失败则返回 None。"""
    header_chain = [BROWSER_HEADERS] if prefer_browser else [HTTP_HEADERS, BROWSER_HEADERS]
    for attempt, headers in enumerate(header_chain):
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            return resp
        if resp.status_code in SOFT_BLOCK_STATUS and attempt + 1 < len(header_chain):
            retry_after = resp.headers.get("Retry-After", "")
            wait = min(5.0, float(retry_after)) if retry_after.isdigit() else 2.0
            time.sleep(wait)
            continue
        if resp.status_code in SOFT_BLOCK_STATUS:
            print(f"[fetch][info] {name} 返回 HTTP {resp.status_code}（限流），本次跳过")
            return None
        print(f"[fetch][warn] {name} 返回 HTTP {resp.status_code}，本次跳过")
        return None
    return None


def fetch_rss_feeds(cutoff: datetime, now: datetime | None = None) -> list[NewsItem]:
    """抓取官方博客与主流 AI 科技媒体 RSS/Atom。

    每个源可通过 lookback_hours 独立覆盖时间窗口（官方博客默认 72 小时）。
    """
    now = now or datetime.now(timezone.utc)
    items: list[NewsItem] = []
    for feed_cfg in RSS_FEEDS:
        name = feed_cfg["name"]
        url = feed_cfg["url"]
        weight = float(feed_cfg.get("weight", 25))
        ai_only = bool(feed_cfg.get("ai_only", True))
        max_items = int(feed_cfg.get("max_items", 15))
        feed_lookback = feed_cfg.get("lookback_hours")
        feed_cutoff = (
            min(cutoff, now - timedelta(hours=float(feed_lookback)))
            if feed_lookback
            else cutoff
        )
        try:
            resp = _get_feed(name, url, prefer_browser=bool(feed_cfg.get("browser_ua")))
            if resp is None:
                continue
            parsed = feedparser.parse(resp.content)
            added = 0
            for entry in parsed.entries[:max_items]:
                title = strip_html(entry.get("title") or "", max_len=240)
                link = (entry.get("link") or "").strip()
                if not title or not link:
                    continue
                summary = strip_html(
                    entry.get("summary") or entry.get("description") or ""
                )
                if not ai_only and not is_ai_related(title, summary):
                    continue

                pub_dt: datetime | None = None
                for time_key in ("published_parsed", "updated_parsed"):
                    st = entry.get(time_key)
                    if st:
                        try:
                            pub_dt = datetime.fromtimestamp(
                                calendar.timegm(st), tz=timezone.utc
                            )
                            break
                        except Exception:
                            pass

                if pub_dt and pub_dt < feed_cutoff:
                    continue

                items.append(
                    NewsItem(
                        title=title,
                        url=link,
                        source=name,
                        summary=summary,
                        published_at=pub_dt.isoformat() if pub_dt else "",
                        popularity=10.0,
                        source_weight=weight,
                    )
                )
                added += 1
            print(f"[fetch] {name}: {added} 条候选")
        except Exception as exc:
            print(f"[fetch][warn] {name} 抓取失败: {type(exc).__name__}: {exc}")
    return items


def load_history(path: Path = HISTORY_FILE) -> dict[str, Any]:
    if not path.exists():
        return {"urls": {}, "titles": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"urls": {}, "titles": {}}


def save_history(
    selected_items: list[dict[str, Any]],
    date_str: str,
    path: Path = HISTORY_FILE,
    keep_days: int = 30,
) -> None:
    """将今日已播条目写入历史表，防止后续重复播报。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    history = load_history(path)
    urls: dict[str, str] = history.get("urls", {})
    titles: dict[str, str] = history.get("titles", {})

    cutoff_str = (
        datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=keep_days)
    ).strftime("%Y-%m-%d")

    urls = {k: v for k, v in urls.items() if v >= cutoff_str}
    titles = {k: v for k, v in titles.items() if v >= cutoff_str}

    for item in selected_items:
        norm_u = normalize_url(item.get("url", ""))
        if norm_u:
            urls[norm_u] = date_str
        for key in ("title_en", "title_zh", "title"):
            t = item.get(key, "")
            if t:
                nt = normalize_title(t)
                if nt:
                    titles[nt] = date_str

    path.write_text(
        json.dumps({"urls": urls, "titles": titles}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def deduplicate_and_rank(
    raw_items: list[NewsItem],
    history: dict[str, Any],
    now: datetime,
    pool_size: int = CANDIDATE_POOL_SIZE,
) -> list[NewsItem]:
    """跨天过滤 + 站内同事件合并 + 综合打分初排。"""
    seen_urls: dict[str, str] = history.get("urls", {})
    seen_titles: list[str] = list(history.get("titles", {}).keys())

    clusters: list[NewsItem] = []

    for item in raw_items:
        norm_u = normalize_url(item.url)
        norm_t = normalize_title(item.title)
        if not norm_t:
            continue

        # 1. 跨天历史去重
        if norm_u and norm_u in seen_urls:
            continue
        if any(title_similarity(norm_t, prev) >= 0.72 for prev in seen_titles):
            continue

        # 2. 当天多源同事件聚合
        matched: NewsItem | None = None
        for existing in clusters:
            if norm_u and normalize_url(existing.url) == norm_u:
                matched = existing
                break
            if title_similarity(existing.title, item.title) >= 0.62:
                matched = existing
                break

        if matched is not None:
            old_source = matched.source
            # 保留权重更高或摘要更丰富的版本
            if item.source_weight > matched.source_weight:
                matched.source = item.source
                matched.url = item.url
                matched.source_weight = item.source_weight
                if old_source != matched.source and old_source not in matched.cross_sources:
                    matched.cross_sources.append(old_source)
                matched.cross_sources = [s for s in matched.cross_sources if s != matched.source]
            elif item.source != matched.source and item.source not in matched.cross_sources:
                matched.cross_sources.append(item.source)
            if len(item.summary) > len(matched.summary):
                matched.summary = item.summary
            matched.popularity = max(matched.popularity, item.popularity)
        else:
            clusters.append(item)

    # 3. 计算初筛综合分：一手源权重 + 热度 + 跨源交叉报道加权 + 时效性加分
    for item in clusters:
        recency_bonus = 6.0
        if item.published_at:
            try:
                dt = datetime.fromisoformat(item.published_at.replace("Z", "+00:00"))
                age_hours = max(0.0, (now - dt).total_seconds() / 3600.0)
                if age_hours <= 16:
                    recency_bonus = 12.0
                elif age_hours <= 28:
                    recency_bonus = 8.0
                else:
                    recency_bonus = 3.0
            except Exception:
                pass
        cross_bonus = min(20.0, len(item.cross_sources) * 9.0)
        item.score = round(
            item.source_weight + item.popularity + cross_bonus + recency_bonus, 2
        )

    clusters.sort(key=lambda x: x.score, reverse=True)

    # 4. 简单多样性控制：同一来源初筛最多占 8 条，避免单一站点刷屏
    diversified: list[NewsItem] = []
    per_source: dict[str, int] = {}
    for item in clusters:
        cnt = per_source.get(item.source, 0)
        if cnt >= 8:
            continue
        per_source[item.source] = cnt + 1
        diversified.append(item)
        if len(diversified) >= pool_size:
            break

    return diversified


def collect_candidates(
    lookback_hours: int = FETCH_LOOKBACK_HOURS,
    use_history: bool = True,
) -> list[NewsItem]:
    """统一执行全部信源抓取并返回初排 Top 候选列表。"""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=lookback_hours)

    raw_items: list[NewsItem] = []
    raw_items.extend(fetch_hacker_news(cutoff))
    raw_items.extend(fetch_huggingface_papers())
    raw_items.extend(fetch_rss_feeds(cutoff, now=now))
    raw_items.extend(fetch_reddit_ai())

    history = load_history() if use_history else {"urls": {}, "titles": {}}
    ranked = deduplicate_and_rank(raw_items, history, now)
    print(f"[fetch] 汇总完成：原始 {len(raw_items)} 条 -> 去重初排 {len(ranked)} 条候选")
    return ranked
