"""每日 AI 前沿 Top 10 语音播客一键主入口。

用法示例：
  python -m src.run_daily                    # 完整跑通：抓取 -> LLM 精排翻译 -> TTS -> 生成 RSS 与 H5
  python -m src.run_daily --date 2026-12-13  # 指定日期标签
  python -m src.run_daily --script-json x.json  # 用已有脚本 JSON 直接合成音频并建站（调试/重配音）
  python -m src.run_daily --rebuild-site-only   # 仅重新生成 feed.xml 和 index.html
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.build_site import rebuild_all_site_files, upsert_episode
from src.config import EPISODES_DIR, ROOT_DIR, SITE_BASE_URL, TTS_RATE, TTS_VOICE
from src.curate_and_script import build_spoken_segments, curate_and_generate_script
from src.fetch_news import collect_candidates, save_history
from src.generate_audio import (
    ensure_podcast_cover,
    ensure_share_thumbnail,
    ensure_site_qr,
    synthesize_podcast_audio,
)

BEIJING_TZ = timezone(timedelta(hours=8))


def load_dotenv(env_path: Path | None = None) -> None:
    """轻量读取 .env 文件，不引入额外依赖。"""
    target = env_path or (ROOT_DIR / ".env")
    if not target.exists():
        return
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ and val:
            os.environ[key] = val


def _date_arg(value: str) -> str:
    """校验 --date 参数为 YYYY-MM-DD；空字符串表示使用北京时间今天。"""
    value = (value or "").strip()
    if not value:
        return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"日期格式应为 YYYY-MM-DD，收到: {value!r}") from None


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="AI 世界趋势观测 · 每日语音早报生成器")
    parser.add_argument(
        "--date",
        type=_date_arg,
        default=os.getenv("BRIEFING_DATE", ""),
        help="节目日期（默认北京时间今天，格式 YYYY-MM-DD；也可用环境变量 BRIEFING_DATE 指定）",
    )
    parser.add_argument(
        "--voice",
        default=os.getenv("TTS_VOICE", TTS_VOICE),
        help="edge-tts 主播音色，如 zh-CN-YunxiNeural / zh-CN-XiaoxiaoNeural",
    )
    parser.add_argument(
        "--rate",
        default=os.getenv("TTS_RATE", TTS_RATE),
        help="语速调整，如 +5%% / +0%% / -5%%",
    )
    parser.add_argument(
        "--script-json",
        default="",
        help="可选：跳过抓取与 LLM，直接使用现成 JSON 口播脚本生成音频与站点",
    )
    parser.add_argument(
        "--no-history",
        action="store_true",
        help="抓取时不排除历史已播条目（调试用）",
    )
    parser.add_argument(
        "--rebuild-site-only",
        action="store_true",
        help="仅根据 data/episodes.json 重新生成 site/feed.xml、index.html、分享缩略图与二维码",
    )
    args = parser.parse_args()

    site_base_url = os.getenv("SITE_BASE_URL", "").strip() or SITE_BASE_URL

    # 封面（1400x1400）+ 社交分享缩略图（400x400 JPEG）+ 首页二维码（分享海报使用）
    cover_path = ensure_podcast_cover()
    ensure_share_thumbnail(cover_path)
    ensure_site_qr(site_base_url)

    if args.rebuild_site_only:
        rebuild_all_site_files(base_url=site_base_url)
        print("[done] 仅重建站点与 RSS 完成。")
        return

    date_str = args.date
    print(f"========== AI 世界趋势观测 · {date_str} ==========")

    if args.script_json:
        script_path = Path(args.script_json)
        print(f"[main] 使用指定脚本文件: {script_path}")
        episode_data: dict[str, Any] = json.loads(script_path.read_text(encoding="utf-8"))
    else:
        candidates = collect_candidates(use_history=not args.no_history)
        if not candidates:
            raise RuntimeError("所有信源均未抓到候选内容，请检查网络连接。")
        episode_data = curate_and_generate_script(candidates, date_str=date_str)

    segments = build_spoken_segments(episode_data)
    full_transcript = "\n\n".join(segments)

    mp3_path = EPISODES_DIR / f"{date_str}.mp3"
    duration_sec, size_bytes = synthesize_podcast_audio(
        segments=segments,
        output_mp3=mp3_path,
        voice=args.voice,
        rate=args.rate,
    )

    episode_record = {
        "date": date_str,
        "title": episode_data["episode_title"],
        "summary": episode_data["episode_summary"],
        "published_at": datetime.now(BEIJING_TZ).isoformat(),
        "audio_file": f"episodes/{date_str}.mp3",
        "audio_bytes": size_bytes,
        "duration_sec": duration_sec,
        "voice": args.voice,
        "items": episode_data["items"],
        "transcript": full_transcript,
    }

    upsert_episode(episode_record)
    save_history(episode_data["items"], date_str=date_str)
    rebuild_all_site_files(base_url=site_base_url)

    print("========== 本期早报全部生成完毕！ ==========")
    print(f"音频文件: {mp3_path}")
    print(f"播客 RSS: {ROOT_DIR / 'site' / 'feed.xml'}")
    print(f"手机网页: {ROOT_DIR / 'site' / 'index.html'}")


if __name__ == "__main__":
    main()
