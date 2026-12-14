"""轻量离线单元测试（标准库 unittest，不访问网络、不写入 data/ 与 site/）。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from src import build_site  # noqa: E402
from src import curate_and_script as cs  # noqa: E402
from src.fetch_news import NewsItem, deduplicate_and_rank, normalize_url  # noqa: E402

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
FAKE_KEY = "AIzaFAKE-test-key-1234567890abcdefXYZ"


def _make_item(idx: int, **overrides) -> dict:
    item = {
        "rank": idx,
        "category": "大模型",
        "title_zh": f"测试标题{idx}",
        "title_en": f"Test title {idx}",
        "one_liner": f"一句话结论{idx}",
        "spoken_segment": f"这是第{idx}条新闻的完整中文口播内容，讲清楚了结论、亮点与影响。",
        "source": "Test Source",
        "url": f"https://example.com/news/{idx}",
    }
    item.update(overrides)
    return item


def _make_episode(n: int = 10) -> dict:
    return {
        "episode_title": "AI早报 12月14日｜测试",
        "episode_summary": "测试简介",
        "intro_spoken": "早上好，欢迎收听。",
        "items": [_make_item(i) for i in range(1, n + 1)],
        "outro_spoken": "明天见。",
    }


def _candidates(n: int = 12) -> list[NewsItem]:
    return [
        NewsItem(title=f"Candidate story number {i} about AI", url=f"https://example.com/news/{i}", source="Src")
        for i in range(1, n + 1)
    ]


class FakeResponse:
    def __init__(self, status: int, json_data=None, text: str = "", content_type: str = "application/json"):
        self.status_code = status
        self._json = json_data
        self.text = text if text or json_data is None else str(json_data)
        self.headers = {"Content-Type": content_type}

    def json(self):
        if self._json is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._json


def _gemini_payload(text: str, with_thought: bool = True) -> dict:
    parts = []
    if with_thought:
        parts.append({"text": "Let me think about {broken json", "thought": True})
    parts.append({"text": text})
    return {"candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}]}


# ---------------------------------------------------------------------------
# 1. URL 归一化、跨天去重与同事件聚合
# ---------------------------------------------------------------------------


class TestDedup(unittest.TestCase):
    def test_normalize_url_strips_tracking_www_and_slash(self):
        a = normalize_url("http://www.Example.com/post/1/?utm_source=x&id=5&ref=hn")
        b = normalize_url("https://example.com/post/1?id=5")
        self.assertEqual(a, b)
        self.assertEqual(normalize_url(""), "")

    def test_history_url_and_title_filtered(self):
        now = datetime.now(timezone.utc)
        history = {
            "urls": {normalize_url("https://openai.com/index/gpt-9"): "2026-12-13"},
            "titles": {"anthropic releases claude agent toolkit": "2026-12-13"},
        }
        items = [
            NewsItem(title="Introducing GPT-9", url="https://www.openai.com/index/gpt-9/?utm_source=rss", source="OpenAI Official"),
            NewsItem(title="Anthropic releases Claude agent toolkit", url="https://other.com/a", source="TechCrunch AI"),
            NewsItem(title="Brand new diffusion model beats benchmarks", url="https://new.com/x", source="HN"),
        ]
        ranked = deduplicate_and_rank(items, history, now)
        self.assertEqual([i.url for i in ranked], ["https://new.com/x"])

    def test_same_event_clustered_and_higher_weight_kept(self):
        now = datetime.now(timezone.utc)
        items = [
            NewsItem(title="Google launches Gemini 4 model", url="https://techcrunch.com/gemini-4", source="TechCrunch AI", source_weight=28),
            NewsItem(title="Google launches Gemini 4 model today", url="https://blog.google/gemini-4", source="Google AI Blog", source_weight=40),
            NewsItem(title="Unrelated robotics startup raises funding", url="https://x.com/robot", source="The Verge AI", source_weight=26),
        ]
        ranked = deduplicate_and_rank(items, {"urls": {}, "titles": {}}, now)
        self.assertEqual(len(ranked), 2)
        gemini = next(i for i in ranked if "Gemini" in i.title)
        self.assertEqual(gemini.source, "Google AI Blog")
        self.assertIn("TechCrunch AI", gemini.cross_sources)
        self.assertNotIn("Google AI Blog", gemini.cross_sources)

    def test_recency_bonus_and_sorting(self):
        now = datetime.now(timezone.utc)
        fresh = NewsItem(title="Fresh agent framework", url="https://a.com/1", source="A", source_weight=20,
                         published_at=(now - timedelta(hours=2)).isoformat())
        old = NewsItem(title="Old reasoning paper", url="https://b.com/2", source="B", source_weight=20,
                       published_at=(now - timedelta(hours=60)).isoformat())
        ranked = deduplicate_and_rank([old, fresh], {"urls": {}, "titles": {}}, now)
        self.assertEqual(ranked[0].url, "https://a.com/1")


# ---------------------------------------------------------------------------
# 2. Gemini 响应解析、JSON 提取、重试与脱敏
# ---------------------------------------------------------------------------


class TestGeminiParsing(unittest.TestCase):
    def test_thought_parts_are_ignored(self):
        data = {"candidates": [{"content": {"parts": [
            {"text": "internal reasoning...", "thought": True},
            {"text": '{"a": '},
            {"text": "1}"},
        ]}}]}
        self.assertEqual(cs._extract_gemini_text(data), '{"a": 1}')

    def test_empty_candidates_raise(self):
        with self.assertRaises(cs.LLMError):
            cs._extract_gemini_text({"promptFeedback": {"blockReason": "SAFETY"}})
        with self.assertRaises(cs.LLMError):
            cs._extract_gemini_text({"candidates": [{"content": {"parts": [{"text": "x", "thought": True}]}}]})

    def test_extract_json_variants(self):
        self.assertEqual(cs._extract_json('```json\n{"k": [1, 2]}\n```'), {"k": [1, 2]})
        self.assertEqual(cs._extract_json('好的，结果如下：{"k": "v"} 以上。'), {"k": "v"})
        self.assertEqual(cs._extract_json('﻿{"k": "{嵌套}"}\n{"extra": 1}'), {"k": "{嵌套}"})
        self.assertEqual(cs._extract_json('noise {bad} then {"ok": true}'), {"ok": True})
        with self.assertRaises(ValueError):
            cs._extract_json("")
        with self.assertRaises(ValueError):
            cs._extract_json("<html>not json</html>")


class TestLLMCalls(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"GEMINI_API_KEY": FAKE_KEY}, clear=False)
        self.env.start()
        for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_MODEL", "GITHUB_MODELS_ENABLED"):
            os.environ.pop(var, None)
        self.sleep = mock.patch.object(cs, "_sleep", lambda s: None)
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()
        self.env.stop()

    def _run(self, fake_post):
        buf = io.StringIO()
        with mock.patch.object(cs.requests, "post", side_effect=fake_post), contextlib.redirect_stdout(buf):
            try:
                result = cs.curate_and_generate_script(_candidates(), "2026-12-14")
                err = None
            except Exception as exc:  # noqa: BLE001
                result, err = None, exc
        return result, err, buf.getvalue()

    def test_key_sent_in_header_not_url_and_success(self):
        import json as _json
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append((url, headers))
            return FakeResponse(200, _gemini_payload(_json.dumps(_make_episode(), ensure_ascii=False)))

        result, err, out = self._run(fake_post)
        self.assertIsNone(err)
        self.assertEqual(len(result["items"]), 10)
        self.assertEqual(result["llm_model"], "Gemini gemini-flash-latest")
        url, headers = calls[0]
        self.assertNotIn("key=", url)
        self.assertNotIn(FAKE_KEY, url)
        self.assertEqual(headers["x-goog-api-key"], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, out)

    def test_retry_on_429_then_fallback_and_logs_redacted(self):
        import json as _json
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append(url)
            if "gemini-flash-latest" in url:
                return FakeResponse(429, None, text=f"quota exceeded for key={FAKE_KEY}", content_type="text/plain")
            if "gemini-3.5-flash:" in url:
                # 非 JSON 空体（模拟 models.github.ai 退役症状）
                return FakeResponse(200, None, text="", content_type="text/html")
            return FakeResponse(200, _gemini_payload(_json.dumps(_make_episode(), ensure_ascii=False)))

        result, err, out = self._run(fake_post)
        self.assertIsNone(err)
        self.assertEqual(sum("gemini-flash-latest" in u for u in calls), 3)  # 1 次 + 重试 2 次
        self.assertEqual(result["llm_model"], "Gemini gemini-3.5-flash-lite")
        self.assertIn("HTTP 429", out)
        self.assertIn("Content-Type: text/plain", out)
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("key=***", out)

    def test_all_fail_error_message_has_no_key(self):
        def fake_post(url, headers=None, json=None, timeout=None):
            raise requests.ConnectionError(f"Max retries exceeded with url: {url}?key={FAKE_KEY}")

        result, err, out = self._run(fake_post)
        self.assertIsNone(result)
        self.assertIsInstance(err, RuntimeError)
        self.assertNotIn(FAKE_KEY, str(err))
        self.assertNotIn(FAKE_KEY, out)
        self.assertNotIn("api_key", str(err).lower())

    def test_provider_fallback_gemini_to_openai(self):
        import json as _json
        os.environ["OPENAI_API_KEY"] = "sk-faketestkey1234567890"

        def fake_post(url, headers=None, json=None, timeout=None):
            if "generativelanguage" in url:
                return FakeResponse(404, {"error": {"message": "model not found"}})
            body = {"choices": [{"message": {"content": _json.dumps(_make_episode(), ensure_ascii=False)}}]}
            return FakeResponse(200, body)

        result, err, out = self._run(fake_post)
        self.assertIsNone(err)
        self.assertTrue(result["llm_model"].startswith("OpenAI"))
        self.assertNotIn("sk-faketestkey1234567890", out)

    def test_quality_validation_rejects_empty_segments(self):
        import json as _json
        bad = _make_episode()
        for it in bad["items"]:
            it["spoken_segment"] = ""
        good = _make_episode()

        def fake_post(url, headers=None, json=None, timeout=None):
            payload = bad if "gemini-flash-latest" in url else good
            return FakeResponse(200, _gemini_payload(_json.dumps(payload, ensure_ascii=False)))

        result, err, _ = self._run(fake_post)
        self.assertIsNone(err)
        self.assertEqual(result["llm_model"], "Gemini gemini-3.5-flash")
        self.assertTrue(all(i["spoken_segment"] for i in result["items"]))

    def test_url_realigned_to_candidate_pool(self):
        cands = _candidates()
        raw = _make_episode()
        raw["items"][0]["url"] = "https://EXAMPLE.com/News/1/?utm_source=llm"
        raw["items"][1]["url"] = ""
        raw["items"][1]["title_en"] = cands[1].title
        result, valid = cs._normalize_episode(raw, cands, "2026-12-14", 10)
        self.assertEqual(valid, 10)
        self.assertEqual(result["items"][0]["url"], "https://example.com/news/1")
        self.assertEqual(result["items"][1]["url"], cands[1].url)
        self.assertEqual([i["rank"] for i in result["items"]], list(range(1, 11)))

    def test_github_token_alone_is_not_a_provider(self):
        os.environ.pop("GEMINI_API_KEY", None)
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghs_faketoken"}):
            self.assertEqual(cs.detect_providers(), [])
            with self.assertRaises(RuntimeError) as ctx:
                cs.curate_and_generate_script(_candidates(), "2026-12-14")
            self.assertIn("已退役", str(ctx.exception))

    def test_redact(self):
        text = f"url?key={FAKE_KEY}&alt=json Bearer sk-abcdefghijklmnop raw {FAKE_KEY}"
        red = cs._redact(text)
        self.assertNotIn(FAKE_KEY, red)
        self.assertNotIn("sk-abcdefghijklmnop", red)


# ---------------------------------------------------------------------------
# 3. 口播段落构建
# ---------------------------------------------------------------------------


class TestSpokenSegments(unittest.TestCase):
    def test_build_spoken_segments_complete(self):
        ep = _make_episode()
        segs = cs.build_spoken_segments(ep)
        self.assertEqual(len(segs), 12)  # 开场 + 10 条 + 结尾
        self.assertEqual(segs[0], ep["intro_spoken"])
        self.assertEqual(segs[-1], ep["outro_spoken"])
        self.assertTrue(segs[1].startswith("来看今天的第一条重磅消息。测试标题1。"))
        self.assertTrue(segs[10].startswith("来看今天的最后一条，第十条。"))
        for seg, item in zip(segs[1:11], ep["items"]):
            self.assertIn(item["spoken_segment"], seg)

    def test_clean_spoken_text(self):
        self.assertEqual(cs._clean_spoken_text("**重磅** 详见 https://x.com/a  `代码`"), "重磅 详见 代码")


# ---------------------------------------------------------------------------
# 4. Podcast RSS 合法性
# ---------------------------------------------------------------------------


class TestFeedXml(unittest.TestCase):
    def _assert_podcast_feed(self, xml_text: str, min_items: int = 1):
        root = ET.fromstring(xml_text.encode("utf-8"))
        self.assertEqual(root.tag, "rss")
        channel = root.find("channel")
        self.assertIsNotNone(channel)
        image = channel.find(f"{{{ITUNES_NS}}}image")
        self.assertIsNotNone(image, "缺少 itunes:image")
        self.assertTrue(image.get("href", "").startswith("https://"))
        items = channel.findall("item")
        self.assertGreaterEqual(len(items), min_items)
        for it in items:
            enc = it.find("enclosure")
            self.assertIsNotNone(enc, "缺少 enclosure")
            self.assertEqual(enc.get("type"), "audio/mpeg")
            self.assertTrue(enc.get("url", "").startswith("https://"), f"enclosure 必须使用绝对 HTTPS 地址: {enc.get('url')!r}")
            self.assertTrue(enc.get("url", "").endswith(".mp3"))
            self.assertTrue(int(enc.get("length", "0")) >= 0)
            dur = it.find(f"{{{ITUNES_NS}}}duration")
            self.assertIsNotNone(dur, "缺少 itunes:duration")
            self.assertRegex(dur.text or "", r"^\d+(:\d{2}){0,2}$")
            self.assertTrue((it.findtext("guid") or "").strip())

    def test_committed_feed_is_valid(self):
        feed = ROOT / "site" / "feed.xml"
        if not feed.exists():
            self.skipTest("site/feed.xml 尚未生成")
        self._assert_podcast_feed(feed.read_text(encoding="utf-8"))

    def test_generated_feed_is_valid_and_escaped(self):
        ep = {
            "date": "2026-12-14",
            "title": "AI早报 <特殊> & \"字符\"",
            "summary": "简介 & <b>",
            "published_at": "2026-12-14T06:30:00+08:00",
            "audio_file": "episodes/2026-12-14.mp3",
            "audio_bytes": 123456,
            "duration_sec": 512,
            "items": [_make_item(1, title_zh="含 ]]> 的标题")],
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_site, "SITE_DIR", Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()):
            out = build_site.build_rss_feed([ep], base_url="https://example.github.io/demo")
            self.assertEqual(out.parent, Path(tmp))
            self._assert_podcast_feed(out.read_text(encoding="utf-8"))

    def test_empty_base_url_falls_back_to_absolute_https(self):
        ep = {
            "date": "2026-12-14",
            "title": "空 SITE_BASE_URL 回退测试",
            "summary": "验证 GitHub Actions 未设 vars.SITE_BASE_URL 导出空串时仍生成绝对 HTTPS 链接",
            "published_at": "2026-12-14T06:30:00+08:00",
            "audio_file": "episodes/2026-12-14.mp3",
            "audio_bytes": 123456,
            "duration_sec": 512,
            "items": [_make_item(1)],
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_site, "SITE_DIR", Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()):
            out = build_site.build_rss_feed([ep], base_url="")
            self._assert_podcast_feed(out.read_text(encoding="utf-8"))



# ---------------------------------------------------------------------------
# 5. 社交分享缩略图、二维码与分享海报
# ---------------------------------------------------------------------------


class TestShareAssets(unittest.TestCase):
    SITE = ROOT / "site"

    def test_committed_cover_share_jpg(self):
        from PIL import Image

        path = self.SITE / "cover-share.jpg"
        self.assertTrue(path.exists(), "缺少 site/cover-share.jpg")
        self.assertLess(path.stat().st_size, 60 * 1024)
        with Image.open(path) as im:
            self.assertEqual(im.size, (400, 400))
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.mode, "RGB")

    def test_committed_qr_png(self):
        from PIL import Image

        path = self.SITE / "qr.png"
        self.assertTrue(path.exists(), "缺少 site/qr.png")
        with Image.open(path) as im:
            im.load()
            self.assertGreaterEqual(im.size[0], 200)
            self.assertGreaterEqual(im.size[1], 200)

    def test_generate_share_assets_in_tempdir(self):
        from PIL import Image

        from src import generate_audio

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            tmp_path = Path(tmp)
            cover = tmp_path / "cover.png"
            Image.new("RGB", (1400, 1400), (12, 20, 44)).save(cover)
            share = generate_audio.ensure_share_thumbnail(cover, force=True)
            qr = generate_audio.ensure_site_qr("https://example.github.io/demo/", tmp_path / "qr.png")
            with Image.open(share) as im:
                self.assertEqual(im.size, (400, 400))
            self.assertLess(share.stat().st_size, 50 * 1024)
            with Image.open(qr) as im:
                self.assertGreaterEqual(min(im.size), 300)
                self.assertLessEqual(max(im.size), 480)

    def _assert_share_html(self, page: str, base: str):
        import re

        og = re.search(r'<meta property="og:image" content="([^"]+)"', page)
        self.assertIsNotNone(og, "缺少 og:image")
        self.assertEqual(og.group(1), f"{base}/cover-share.jpg")
        self.assertTrue(og.group(1).startswith("https://"))
        self.assertIn(f'<meta itemprop="image" content="{base}/cover-share.jpg" />', page)
        self.assertIn(f'<meta name="twitter:image" content="{base}/cover-share.jpg" />', page)
        self.assertIn('<meta property="og:image:width" content="400" />', page)
        self.assertIn(f'<meta property="og:url" content="{base}/" />', page)
        self.assertIn('<meta name="twitter:card" content="summary_large_image" />', page)
        # 微信首图：离屏而非 display:none，且必须在 body 顶部
        body_start = page.index("<body>")
        wx = page.index('id="wxShareThumb"')
        self.assertLess(wx - body_start, 200)
        self.assertIn("position:fixed;left:-9999px;top:0;width:300px;height:300px;opacity:0;pointer-events:none;", page)
        # 分享海报按钮与渲染逻辑（同源图片，避免 Canvas 污染）
        self.assertIn('id="sharePosterBtn"', page)
        self.assertIn("分享海报", page)
        self.assertIn('id="posterMask"', page)
        self.assertIn("长按上方海报图片即可保存到相册，或直接发朋友圈", page)
        self.assertIn("function renderPoster", page)
        self.assertIn("const POSTER_W = 750", page)
        self.assertIn("loadPosterImage('./cover.png')", page)
        self.assertIn("loadPosterImage('./qr.png')", page)
        self.assertIn("toDataURL('image/png')", page)
        self.assertIn("navigator.canShare", page)
        self.assertIn("长按识别二维码", page)

    def test_generated_index_has_share_meta_and_poster(self):
        ep = {
            "date": "2026-12-14",
            "title": "AI早报 <测试> & \"引号\"",
            "summary": "最新一期简介",
            "published_at": "2026-12-14T06:30:00+08:00",
            "audio_file": "episodes/2026-12-14.mp3",
            "audio_bytes": 1,
            "duration_sec": 467,
            "items": [_make_item(i) for i in range(1, 11)],
        }
        base = "https://example.github.io/demo"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_site, "SITE_DIR", Path(tmp)),                 contextlib.redirect_stdout(io.StringIO()):
            out = build_site.build_web_player([ep], base_url=base + "/")
            page = out.read_text(encoding="utf-8")
        self._assert_share_html(page, base)
        self.assertIn('<meta property="og:title" content="AI早报 &lt;测试&gt; &amp; &quot;引号&quot;" />', page)
        self.assertIn('<meta property="og:description" content="最新一期简介" />', page)

    def test_empty_base_and_no_episodes_still_absolute(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_site, "SITE_DIR", Path(tmp)),                 contextlib.redirect_stdout(io.StringIO()):
            page = build_site.build_web_player([], base_url="").read_text(encoding="utf-8")
        base = build_site.SITE_BASE_URL.rstrip("/")
        self.assertTrue(base.startswith("https://"))
        self._assert_share_html(page, base)

    def test_committed_index_html(self):
        page = (self.SITE / "index.html").read_text(encoding="utf-8")
        import re

        og = re.search(r'<meta property="og:image" content="(https://[^"]+)/cover-share\.jpg"', page)
        self.assertIsNotNone(og, "site/index.html 缺少绝对 HTTPS og:image")
        self._assert_share_html(page, og.group(1))

    def test_default_author(self):
        from src import config

        if not os.getenv("PODCAST_AUTHOR"):
            self.assertEqual(config.PODCAST_AUTHOR, "Andrew777")
        feed = (self.SITE / "feed.xml").read_text(encoding="utf-8")
        self.assertIn("<itunes:author>Andrew777</itunes:author>", feed)
        self.assertNotIn("AI Trend Radar", feed)
        self.assertNotIn("AI Trend Radar", (self.SITE / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
