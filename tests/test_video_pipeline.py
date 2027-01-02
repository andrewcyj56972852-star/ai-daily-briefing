"""视频号短视频流水线离线单元测试（不访问网络、不写入 data/ 与 site/）。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from src import curate_and_script as cs  # noqa: E402
from src import generate_video as gv  # noqa: E402
from src import video_assets as va  # noqa: E402
from src import video_script as vs  # noqa: E402
from src import video_site  # noqa: E402

FAKE_KEY = "AIzaFAKE-video-key-1234567890abcdefXYZ"


def _episode(n: int = 10, long_segments: bool = False) -> dict:
    body = "这是一条非常重要的人工智能新闻，它带来了全新的能力突破。" * (8 if long_segments else 2)
    items = []
    for i in range(1, n + 1):
        items.append(
            {
                "rank": i,
                "category": ["大模型", "开源生态", "AI Agent", "前沿论文", "算力硬件", "行业动态"][i % 6],
                "title_zh": f"测试新闻标题第{i}条重大突破",
                "title_en": f"Test headline number {i}",
                "one_liner": f"第{i}条新闻的一句话核心结论，意义重大。",
                "spoken_segment": "首先来看今天的重磅消息。" + body + "这意味着行业格局将被彻底改写。",
                "source": "Test Source",
                "url": f"https://example.com/news/{i}",
            }
        )
    return {"date": "2026-12-14", "title": "AI早报 12月14日｜GPT-6.3引爆3D建模与电网智能调度突破", "items": items}


def _quiet():
    return contextlib.redirect_stdout(io.StringIO())


class TestVideoScript(unittest.TestCase):
    def test_fallback_script_structure_and_budget(self):
        script = vs.build_fallback_script(_episode(long_segments=True))
        self.assertEqual(len(script["items"]), 10)
        self.assertEqual([it["rank"] for it in script["items"]], list(range(1, 11)))
        for it in script["items"]:
            self.assertLessEqual(len(it["spoken_short"]), vs.SPOKEN_SHORT_HARD_MAX)
            self.assertNotIn("http", it["spoken_short"])
            self.assertTrue(it["url"].startswith("https://"))
        self.assertLessEqual(vs.total_spoken_chars(script), vs.FALLBACK_TOTAL_MAX)
        self.assertLess(vs.estimate_duration_sec(script), 300)
        self.assertIn("Andrew777", script["outro_spoken"])
        self.assertIn("12月14日", script["intro_spoken"])

    def test_truncate_at_sentence(self):
        text = "第一句话说完了。第二句话也很重要。第三句话特别特别长" + "很长" * 60
        out = vs.truncate_at_sentence(text, 105)
        self.assertLessEqual(len(out), 105)
        self.assertTrue(out.endswith("。"))
        self.assertEqual(vs.truncate_at_sentence("短句。", 105), "短句。")
        hard = vs.truncate_at_sentence("没" * 200, 50)
        self.assertLessEqual(len(hard), 50)

    def test_enforce_budget_caps_total(self):
        script = vs.build_fallback_script(_episode())
        for it in script["items"]:
            it["spoken_short"] = "这是一句很长的测试口播内容。" * 12
        vs.enforce_budget(script, total_max=vs.TOTAL_SPOKEN_MAX)
        self.assertLessEqual(vs.total_spoken_chars(script), vs.TOTAL_SPOKEN_MAX)
        for it in script["items"]:
            self.assertLessEqual(len(it["spoken_short"]), vs.SPOKEN_SHORT_HARD_MAX)

    def test_caption_contains_date_items_and_tags(self):
        script = vs.build_fallback_script(_episode())
        caption = vs.build_caption(script, "2026-12-14")
        self.assertIn("2026.12.14", caption)
        self.assertIn("#AI早报", caption)
        self.assertIn("#Andrew777", caption)
        self.assertIn("10｜", caption)

    def test_no_llm_and_no_key_fall_back(self):
        with mock.patch.dict(os.environ, {}, clear=True), _quiet():
            s1 = vs.generate_video_script(_episode(), use_llm=False)
            s2 = vs.generate_video_script(_episode(), use_llm=True)
        for s in (s1, s2):
            self.assertEqual(s["llm_model"], "fallback")
            self.assertIn("caption_text", s)
            self.assertEqual(s["date"], "2026-12-14")

    def test_llm_output_normalized_and_url_preserved(self):
        raw = {
            "video_title": "12月14日 AI前沿Top10｜测试",
            "cover_headline": "GPT-6.3\\n引爆3D建模",
            "intro_spoken": "12月14日AI前沿来了，今天最炸裂的是GPT-6.3，还有电网AI，马上看！",
            "items": [
                {"rank": i, "category": "大模型", "title_zh": f"模型标题{i}",
                 "spoken_short": "核心结论先说：这是一个重大突破。" * 10, "url": "https://evil.example/x"}
                for i in range(1, 11)
            ],
            "outro_spoken": "今天AI继续狂飙，我们明天见。",
        }
        payload = {"candidates": [{"content": {"parts": [{"text": json.dumps(raw, ensure_ascii=False)}]}}]}
        resp = mock.Mock(status_code=200, headers={"Content-Type": "application/json"})
        resp.json.return_value = payload
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": FAKE_KEY}, clear=True), \
                mock.patch.object(cs.requests, "post", return_value=resp) as post, _quiet():
            script = vs.generate_video_script(_episode(), use_llm=True)
        self.assertTrue(script["llm_model"].startswith("Gemini"))
        _, kwargs = post.call_args
        self.assertEqual(kwargs["headers"]["x-goog-api-key"], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, post.call_args[0][0])
        self.assertEqual(script["cover_headline"], "GPT-6.3\n引爆3D建模")
        self.assertEqual(script["items"][0]["url"], "https://example.com/news/1")
        for it in script["items"]:
            self.assertLessEqual(len(it["spoken_short"]), vs.SPOKEN_SHORT_HARD_MAX)
        self.assertIn("Andrew777", script["outro_spoken"])
        self.assertLessEqual(vs.total_spoken_chars(script), vs.TOTAL_SPOKEN_MAX)

    def test_llm_failure_logs_redacted_and_falls_back(self):
        resp = mock.Mock(status_code=400, headers={"Content-Type": "text/plain"}, text=f"bad key {FAKE_KEY}")
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": FAKE_KEY}, clear=True), \
                mock.patch.object(cs.requests, "post", return_value=resp), contextlib.redirect_stdout(buf):
            script = vs.generate_video_script(_episode(), use_llm=True)
        self.assertEqual(script["llm_model"], "fallback")
        self.assertNotIn(FAKE_KEY, buf.getvalue())

    def test_copy_detection_and_filler_strip(self):
        original = "首先来看今天的重磅消息。OpenAI发布了全新模型。它在三维建模上表现惊人。"
        self.assertTrue(vs.is_copied("OpenAI发布了全新模型。它在三维建模上表现惊人。", original))
        self.assertFalse(vs.is_copied("OpenAI新模型三维能力大涨，设计行业要变天。", original))
        stripped = vs.strip_filler("首先来看今天最受瞩目的重磅炸弹。OpenAI新模型三维能力大涨，游戏和工业设计管线都要被重构了。")
        self.assertTrue(stripped.startswith("OpenAI"))

    def test_llm_copying_output_rejected(self):
        ep = _episode()
        raw = {"items": [{"rank": it["rank"], "spoken_short": it["spoken_segment"][12:80]} for it in ep["items"]]}
        with self.assertRaises(ValueError):
            vs.normalize_video_script(raw, ep)

    def test_load_episode_latest_and_by_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "episodes.json"
            e1, e2 = _episode(), _episode()
            e2["date"] = "2026-12-13"
            p.write_text(json.dumps([e2, e1], ensure_ascii=False), encoding="utf-8")
            self.assertEqual(vs.load_episode(None, p)["date"], "2026-12-14")
            self.assertEqual(vs.load_episode("2026-12-13", p)["date"], "2026-12-13")
            with self.assertRaises(ValueError):
                vs.load_episode("2020-01-01", p)


class TestVideoAssets(unittest.TestCase):
    def test_extract_og_and_twitter_and_relative(self):
        html = """<html><head>
          <meta property="og:image" content="/static/hero.jpg">
          <meta name="twitter:image" content="https://cdn.example.com/tw.png">
          <link rel="image_src" href="//img.example.com/src.jpg">
        </head><body><img src="/logo.png"><img src="data:image/png;base64,xx"><img src="photos/a.jpg" width="800"></body></html>"""
        urls = va.extract_image_urls(html, "https://news.example.com/2026/12/post.html")
        self.assertEqual(urls[0], "https://news.example.com/static/hero.jpg")
        self.assertEqual(urls[1], "https://cdn.example.com/tw.png")
        self.assertEqual(urls[2], "https://img.example.com/src.jpg")
        self.assertIn("https://news.example.com/2026/12/photos/a.jpg", urls)
        self.assertFalse(any("logo" in u for u in urls))

    def test_twitter_only_and_no_image(self):
        html = '<meta name="twitter:image:src" content="https://x.example/i.jpg?a=1&amp;b=2">'
        self.assertEqual(va.extract_image_urls(html, "https://a.example/"), ["https://x.example/i.jpg?a=1&b=2"])
        self.assertEqual(va.extract_image_urls("<p>纯文本</p>", "https://a.example/"), [])

    def test_image_validation_filters(self):
        def png(w, h):
            buf = io.BytesIO()
            Image.new("RGB", (w, h), (10, 20, 30)).save(buf, "PNG")
            return buf.getvalue()

        self.assertIsNotNone(va.load_valid_image(png(1200, 630)))
        self.assertIsNone(va.load_valid_image(png(64, 64)))  # favicon
        self.assertIsNone(va.load_valid_image(png(1600, 200)))  # 细长横幅
        self.assertIsNone(va.load_valid_image(png(300, 900)))  # 太窄
        self.assertIsNone(va.load_valid_image(b"<html>not image</html>"))

    def test_fetch_news_image_never_raises(self):
        with mock.patch.object(va.requests, "get", side_effect=va.requests.Timeout("t")):
            img, reason = va.fetch_news_image("https://example.com/a")
        self.assertIsNone(img)
        self.assertIn("Timeout", reason)
        self.assertEqual(va.fetch_news_image("")[0], None)

    def test_fallback_card_and_covers_sizes(self):
        ep = _episode()
        script = vs.build_fallback_script(ep)
        with tempfile.TemporaryDirectory() as tmp:
            card = va.render_fallback_card(script["items"][0], Path(tmp) / "card.png")
            with Image.open(card) as im:
                self.assertEqual(im.size, (960, 540))
            toc = va.render_intro_toc_card(script["items"], ep["date"], Path(tmp) / "toc.png")
            with Image.open(toc) as im:
                self.assertEqual(im.size, (960, 540))
            p34, p916 = va.render_video_covers(ep, script, Path(tmp))
            self.assertEqual(p34.name, "cover_3x4.png")
            with Image.open(p34) as im:
                self.assertEqual(im.size, (1080, 1440))
            with Image.open(p916) as im:
                self.assertEqual(im.size, (1080, 1920))
            thumb = va.make_thumbnail_jpg(p34, Path(tmp) / "t.jpg")
            self.assertLessEqual(thumb.stat().st_size, 60_000)

    def test_prepare_visuals_falls_back_without_network(self):
        items = vs.build_fallback_script(_episode(3))["items"]
        with tempfile.TemporaryDirectory() as tmp, _quiet():
            visuals, stats = va.prepare_item_visuals(items, Path(tmp), fetch=False)
        self.assertEqual(stats, {"web": 0, "fallback": 3})
        self.assertEqual(set(visuals), {1, 2, 3})

    def test_wrap_text_keeps_english_words(self):
        font = va.load_font(40, True)
        lines = va.wrap_text("GPT-6.3 Astra引爆3D建模与视频生成的全新时代来临", font, 300)
        self.assertGreater(len(lines), 1)
        self.assertTrue(any("Astra" in ln for ln in lines))


class TestSubtitles(unittest.TestCase):
    TEXT = "第一条，GPT-6.3 Astra引爆3D建模与视频生成。OpenAI全新多模态模型展现工业级3D与视频创造力，颠覆设计管线。"

    def _marks(self):
        words = ["第一", "条", "GPT", "6.", "3", "Astra", "引爆", "3", "D", "建模", "与", "视频", "生成",
                 "OpenAI", "全新", "多模态", "模型", "展现", "工业级", "3", "D", "与", "视频", "创造力", "颠覆", "设计", "管线"]
        marks, t = [], 0.1
        for w in words:
            marks.append({"offset": t, "duration": 0.3, "text": w})
            t += 0.42
        return marks, t + 0.2

    def test_chunks_respect_width(self):
        for s, e in gv.split_subtitle_chunks(self.TEXT, 20):
            self.assertLessEqual(gv._vis(self.TEXT[s:e].strip()), 20)

    def test_cues_with_word_boundaries(self):
        marks, dur = self._marks()
        cues = gv.build_subtitle_cues(self.TEXT, marks, dur)
        self.assertGreater(len(cues), 2)
        self.assertAlmostEqual(cues[0]["start"], 0.0)
        self.assertAlmostEqual(cues[-1]["end"], dur, places=2)
        for a, b in zip(cues, cues[1:]):
            self.assertLessEqual(a["start"], a["end"])
            self.assertAlmostEqual(a["end"], b["start"], places=3)
        joined = "".join(c["text"] for c in cues)
        self.assertEqual(joined.replace(" ", ""), self.TEXT.replace(" ", ""))
        self.assertTrue(all(c["display"] for c in cues))

    def test_cues_fallback_without_marks(self):
        cues = gv.build_subtitle_cues(self.TEXT, [], 12.0, offset=1.5)
        self.assertTrue(cues)
        self.assertAlmostEqual(cues[0]["start"], 1.5)
        self.assertAlmostEqual(cues[-1]["end"], 13.5, places=2)
        for c in cues:
            self.assertLessEqual(c["end"] - c["start"], gv.SUB_MAX_SEC + 0.6)

    def test_subtitle_png_size_and_transparency(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = gv.render_subtitle_png("OpenAI全新多模态模型展现工业级3D与视频创造力", Path(tmp) / "s.png")
            img = Image.open(p)
            img.load()
            self.assertEqual(img.size, (1080, 220))
            self.assertEqual(img.mode, "RGBA")
            self.assertEqual(img.getpixel((2, 2))[3], 0)

    def test_frame_base_and_mask(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = gv.render_frame_base("2026-12-14", "01 / 10", 1, 10, "大模型", va.CYAN, "NO.01",
                                        "GPT-6.3 Astra引爆3D建模与视频生成", "一句话结论", "来源：X", Path(tmp) / "b.png")
            with Image.open(base) as im:
                self.assertEqual(im.size, (1080, 1920))
            mask = gv.render_window_mask(base, Path(tmp) / "m.png")
            m = Image.open(mask)
            m.load()
            self.assertEqual(m.size, (960, 540))
            self.assertEqual(m.getpixel((480, 270))[3], 0)
            self.assertEqual(m.getpixel((1, 1))[3], 255)

    def test_probe_parses_ffmpeg_stderr(self):
        stderr = ("Duration: 00:03:52.46, start: 0.000000, bitrate: 1200 kb/s\n"
                  "Stream #0:0: Video: h264 (High), yuv420p(progressive), 1080x1920 [SAR 1:1 DAR 9:16], 24 fps\n"
                  "Stream #0:1: Audio: aac (LC), 44100 Hz, stereo, fltp, 128 kb/s\n")
        fake = subprocess.CompletedProcess([], 1, stdout="", stderr=stderr)
        with mock.patch.object(gv.shutil, "which", return_value=None), \
                mock.patch.object(gv.subprocess, "run", return_value=fake):
            info = gv.probe_media(Path("x.mp4"), ffmpeg="ffmpeg")
        self.assertAlmostEqual(info["duration_sec"], 232.46)
        self.assertEqual((info["width"], info["height"]), (1080, 1920))
        self.assertEqual(info["audio_codec"], "aac")
        self.assertEqual(info["audio_rate"], 44100)


class TestVideoSite(unittest.TestCase):
    def _record(self, date: str) -> dict:
        return {
            "date": date, "title": f"{date} AI前沿Top10｜<测试>", "caption": "文案\n#AI早报 </script>",
            "duration_sec": 241.5, "size_bytes": 31_000_000,
            "mp4_url": f"https://github.com/o/r/releases/download/video-{date}/{date}_video.mp4",
            "cover_3x4_url": "https://x/3x4.png", "cover_9x16_url": "https://x/9x16.png",
            "caption_url": "https://x/c.txt", "thumb": f"video-covers/{date}_3x4.jpg",
        }

    def test_upsert_keeps_30_and_cleans_thumbs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "videos.json"
            covers = Path(tmp) / "covers"
            covers.mkdir()
            for i in range(1, 33):
                date = f"2026-11-{i:02d}" if i <= 30 else f"2026-12-{i - 30:02d}"
                (covers / f"{date}_3x4.jpg").write_bytes(b"x")
                with _quiet():
                    kept = video_site.upsert_video(self._record(date), path=path, covers_dir=covers)
            self.assertEqual(len(kept), 30)
            self.assertEqual(kept[0]["date"], "2026-12-02")
            self.assertEqual(len(video_site.load_videos(path)), 30)
            self.assertFalse((covers / "2026-11-01_3x4.jpg").exists())
            self.assertTrue((covers / "2026-12-02_3x4.jpg").exists())

    def test_build_video_page_escapes_and_links(self):
        with tempfile.TemporaryDirectory() as tmp, _quiet():
            out = video_site.build_video_page(
                [self._record("2026-12-14"), self._record("2026-12-13")],
                base_url="https://o.github.io/r", out_path=Path(tmp) / "video.html",
            )
            text = out.read_text(encoding="utf-8")
        self.assertIn("./index.html", text)
        self.assertIn("2026-12-14_video.mp4", text)
        self.assertIn("复制发布文案", text)
        self.assertIn("往期视频归档", text)
        self.assertIn("&lt;测试&gt;", text)
        self.assertNotIn("#AI早报 </script>", text)

    def test_inject_entry_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            idx = Path(tmp) / "index.html"
            idx.write_text('<div><button class="btn-pill share" id="sharePosterBtn" type="button">分享海报</button></div>',
                           encoding="utf-8")
            with _quiet():
                self.assertTrue(video_site.inject_video_entry(idx))
                self.assertFalse(video_site.inject_video_entry(idx))
            self.assertEqual(idx.read_text(encoding="utf-8").count("./video.html"), 1)


class TestRegression(unittest.TestCase):
    def test_podcast_workflow_untouched(self):
        proc = subprocess.run(
            ["git", "diff", "--quiet", "HEAD", "--", ".github/workflows/daily_podcast.yml"],
            cwd=ROOT, capture_output=True,
        )
        if proc.returncode not in (0, 1):
            self.skipTest("非 git 环境")
        self.assertEqual(proc.returncode, 0, "daily_podcast.yml 不允许被修改")

    def test_video_workflow_valid(self):
        try:
            import yaml  # type: ignore
        except ImportError:
            self.skipTest("未安装 PyYAML")
        wf = yaml.safe_load((ROOT / ".github/workflows/daily_video.yml").read_text(encoding="utf-8"))
        triggers = wf.get("on") or wf.get(True)
        self.assertEqual(triggers["workflow_run"]["workflows"], ["Daily AI Briefing Podcast"])
        self.assertIn("workflow_dispatch", triggers)
        self.assertEqual(wf["permissions"], {"contents": "write", "pages": "write", "id-token": "write"})

    def test_gitignore_excludes_video_outputs(self):
        text = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pat in ("dist/", "tmp/", "*.mp4", "!site/episodes/*.mp3"):
            self.assertIn(pat, text)


if __name__ == "__main__":
    unittest.main()
