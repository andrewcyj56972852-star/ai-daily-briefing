"""AI 世界趋势观测 · 视频号每日竖屏短视频独立入口（与播客流水线完全解耦）。

用法：
  python -m src.run_video                         # 最新一期 → dist/video
  python -m src.run_video --date 2026-12-14 --no-llm
  python -m src.run_video --covers-only           # 仅封面 + 文案
  python -m src.run_video --register-release-url https://github.com/<owner>/<repo>/releases/download/video-2026-12-14
      # 仅登记模式：读取 --output-dir 中已生成的 meta，写入 data/videos.json 并重建 site/video.html
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.config import ROOT_DIR, SITE_BASE_URL, TTS_VOICE

BEIJING_TZ = timezone(timedelta(hours=8))
DEFAULT_RATE = "+8%"


def release_names(date_str: str) -> dict[str, str]:
    """GitHub Release 资产名（纯 ASCII，避免中文文件名被 GitHub 改写导致坏链）。"""
    return {
        "mp4": f"{date_str}_video.mp4",
        "cover_3x4": f"{date_str}_cover_3x4.png",
        "cover_9x16": f"{date_str}_cover_9x16.png",
        "caption": f"{date_str}_caption.txt",
    }


def output_names(date_str: str) -> dict[str, str]:
    return {
        "mp4": f"{date_str}_AI早报_视频号.mp4",
        "cover_3x4": f"{date_str}_cover_3x4.png",
        "cover_9x16": f"{date_str}_cover_9x16.png",
        "caption": f"{date_str}_caption.txt",
        "meta": f"{date_str}_meta.json",
        "script": f"{date_str}_script.json",
    }


def _date_arg(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"日期格式应为 YYYY-MM-DD，收到: {value!r}") from None


def _env_true(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _gh_output(**kwargs: Any) -> None:
    path = os.getenv("GITHUB_OUTPUT", "")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for k, v in kwargs.items():
            fh.write(f"{k}={v}\n")


def generate(args: argparse.Namespace) -> dict[str, Any]:
    from src.video_assets import prepare_item_visuals, render_video_covers
    from src.video_script import generate_video_script, load_episode

    episode = load_episode(args.date or None)
    date_str = episode["date"]
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    names = output_names(date_str)
    work = out_dir / f"_work_{date_str}"
    work.mkdir(parents=True, exist_ok=True)
    print(f"========== 视频号成片 · {date_str} ==========")

    script = generate_video_script(episode, use_llm=not args.no_llm)
    print(f"[video] 脚本来源: {script['llm_model']} | 口播 {script['total_chars']} 字 | 预估 {script['estimated_sec']}s")
    (out_dir / names["script"]).write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / names["caption"]).write_text(script["caption_text"] + "\n", encoding="utf-8")

    p34, p916 = render_video_covers(episode, script, work)
    shutil.copyfile(p34, out_dir / names["cover_3x4"])
    shutil.copyfile(p916, out_dir / names["cover_9x16"])
    print(f"[video] 封面: {out_dir / names['cover_3x4']} | {out_dir / names['cover_9x16']}")

    meta: dict[str, Any] = {
        "date": date_str,
        "video_title": script["video_title"],
        "cover_headline": script["cover_headline"],
        "llm_model": script["llm_model"],
        "total_chars": script["total_chars"],
        "estimated_sec": script["estimated_sec"],
        "caption": script["caption_text"],
        "files": {k: names[k] for k in ("cover_3x4", "cover_9x16", "caption", "script")},
        "generated_at": datetime.now(BEIJING_TZ).isoformat(timespec="seconds"),
    }

    if not args.covers_only:
        from src.generate_video import render_video

        visuals, stats = prepare_item_visuals(script["items"], work / "visuals", fetch=not args.no_fetch_images)
        print(f"[video] 配图: 原文真图 {stats['web']} 张 / 兜底视觉卡 {stats['fallback']} 张")
        mp4 = out_dir / names["mp4"]
        info = render_video(script, visuals, p916, mp4, work / "render", voice=args.voice, rate=args.rate)
        meta.update(
            duration_sec=round(info["duration_sec"], 2),
            size_bytes=info["size_bytes"],
            width=info.get("width"),
            height=info.get("height"),
            video_codec=info.get("video_codec"),
            audio_codec=info.get("audio_codec"),
            audio_rate=info.get("audio_rate"),
            subtitle_cues=info.get("subtitle_cues"),
            images={"web": stats["web"], "fallback": stats["fallback"]},
            image_details={
                str(k): {kk: vv for kk, vv in v.items() if kk != "path"} for k, v in sorted(visuals.items())
            },
            voice=args.voice,
            rate=args.rate,
        )
        meta["files"]["mp4"] = names["mp4"]

        # Release 上传用 ASCII 文件名副本
        rel = out_dir / "release"
        rel.mkdir(exist_ok=True)
        rnames = release_names(date_str)
        for key in ("mp4", "cover_3x4", "cover_9x16", "caption"):
            shutil.copyfile(out_dir / names[key], rel / rnames[key])
        meta["release_files"] = rnames
        if not args.keep_work:
            shutil.rmtree(work, ignore_errors=True)

    (out_dir / names["meta"]).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _gh_output(date=date_str, mp4=str(out_dir / names.get("mp4", "")), release_dir=str(out_dir / "release"))
    print(f"[video] 元数据: {out_dir / names['meta']}")
    print("========== 视频号成片生成完毕 ==========")
    return meta


def register(args: argparse.Namespace) -> dict[str, Any]:
    """CI 上传 Release 后：写入 data/videos.json、封面缩略图与 site/video.html。"""
    from src.video_assets import make_thumbnail_jpg
    from src.video_script import load_episode
    from src.video_site import VIDEO_COVERS_DIR, rebuild_video_site, upsert_video

    date_str = args.date or load_episode(None)["date"]
    out_dir = Path(args.output_dir)
    names = output_names(date_str)
    meta_path = out_dir / names["meta"]
    if not meta_path.exists():
        raise FileNotFoundError(f"未找到 {meta_path}，请先运行生成步骤。")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    base = args.register_release_url.rstrip("/")
    rnames = release_names(date_str)
    thumb = make_thumbnail_jpg(out_dir / names["cover_3x4"], VIDEO_COVERS_DIR / f"{date_str}_3x4.jpg")
    record = {
        "date": date_str,
        "title": meta.get("video_title", ""),
        "caption": meta.get("caption", ""),
        "duration_sec": meta.get("duration_sec"),
        "size_bytes": meta.get("size_bytes"),
        "mp4_url": f"{base}/{rnames['mp4']}",
        "cover_3x4_url": f"{base}/{rnames['cover_3x4']}",
        "cover_9x16_url": f"{base}/{rnames['cover_9x16']}",
        "caption_url": f"{base}/{rnames['caption']}",
        "thumb": f"video-covers/{thumb.name}",
        "published_at": datetime.now(BEIJING_TZ).isoformat(timespec="seconds"),
    }
    upsert_video(record)
    site_base = os.getenv("SITE_BASE_URL", "").strip() or SITE_BASE_URL
    rebuild_video_site(base_url=site_base)
    print(f"[video] 已登记 {date_str} 视频号成片（缩略图 {thumb.stat().st_size // 1024} KB）。")
    return record


def main() -> None:
    from src.run_daily import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description="AI 世界趋势观测 · 视频号每日竖屏短视频生成器")
    parser.add_argument("--date", type=_date_arg, default=os.getenv("VIDEO_DATE", ""),
                        help="节目日期 YYYY-MM-DD（默认 data/episodes.json 最新一期；也可用 VIDEO_DATE）")
    parser.add_argument("--voice", default=os.getenv("VIDEO_TTS_VOICE", "").strip() or os.getenv("TTS_VOICE", "").strip() or TTS_VOICE)
    parser.add_argument("--rate", default=os.getenv("VIDEO_TTS_RATE", "").strip() or DEFAULT_RATE, help="语速，默认 +8%%")
    parser.add_argument("--output-dir", default=str(ROOT_DIR / "dist" / "video"))
    parser.add_argument("--no-llm", action="store_true", default=_env_true("VIDEO_NO_LLM"),
                        help="跳过 LLM 浓缩，直接使用兜底精华版脚本")
    parser.add_argument("--covers-only", action="store_true", help="仅生成封面与发布文案，不渲染 MP4")
    parser.add_argument("--no-fetch-images", action="store_true", help="不抓取原文配图，全部使用兜底视觉卡（离线调试）")
    parser.add_argument("--keep-work", action="store_true", help="保留中间素材目录（调试用）")
    parser.add_argument("--register-release-url", default="",
                        help="仅登记模式：Release 下载地址前缀，写入 data/videos.json 并生成 site/video.html")
    parser.add_argument("--skip-if-registered", action="store_true",
                        help="若该日期已在 data/videos.json 中登记则跳过（CI 防重复渲染）")
    args = parser.parse_args()

    if args.register_release_url:
        register(args)
        return

    if args.skip_if_registered:
        from src.video_script import load_episode
        from src.video_site import load_videos

        date_str = args.date or load_episode(None)["date"]
        if any(v.get("date") == date_str for v in load_videos()):
            print(f"[video] {date_str} 已登记视频号成片，跳过重复渲染。")
            _gh_output(date=date_str, skip="true")
            return
    generate(args)
    _gh_output(skip="false")


if __name__ == "__main__":
    main()
