"""视频号成片索引（data/videos.json）与手机取用页（site/video.html）。

只依赖标准库与 src.config，可被 build_site.rebuild_all_site_files() 安全调用；
视频相关失败绝不影响播客 feed.xml / index.html 的生成。
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from src.config import DATA_DIR, PODCAST_AUTHOR, SITE_BASE_URL, SITE_DIR

VIDEOS_FILE = DATA_DIR / "videos.json"
VIDEO_COVERS_DIR = SITE_DIR / "video-covers"
MAX_VIDEOS = 30
VIDEO_ENTRY_MARK = 'href="./video.html"'


def load_videos(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or VIDEOS_FILE
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [v for v in data if isinstance(v, dict) and v.get("date")] if isinstance(data, list) else []
    except Exception:
        return []


def save_videos(videos: list[dict[str, Any]], path: Path | None = None) -> None:
    path = path or VIDEOS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    videos = sorted(videos, key=lambda v: v.get("date", ""), reverse=True)
    path.write_text(json.dumps(videos, ensure_ascii=False, indent=2), encoding="utf-8")


def upsert_video(
    record: dict[str, Any],
    path: Path | None = None,
    covers_dir: Path | None = None,
    max_videos: int = MAX_VIDEOS,
) -> list[dict[str, Any]]:
    """写入/覆盖当日视频记录，仅保留最近 max_videos 期，并清理过期缩略图。"""
    path = path or VIDEOS_FILE
    covers_dir = covers_dir or VIDEO_COVERS_DIR
    videos = [v for v in load_videos(path) if v.get("date") != record["date"]]
    videos.append(record)
    videos.sort(key=lambda v: v.get("date", ""), reverse=True)
    kept, expired = videos[:max_videos], videos[max_videos:]
    keep_thumbs = {Path(v.get("thumb", "")).name for v in kept if v.get("thumb")}
    if covers_dir.exists():
        for f in covers_dir.glob("*.jpg"):
            if f.name not in keep_thumbs:
                try:
                    f.unlink()
                    print(f"[video-site] 已清理过期封面缩略图: {f.name}")
                except OSError:
                    pass
    if expired:
        print(f"[video-site] 索引仅保留最近 {max_videos} 期，移除 {len(expired)} 期旧记录。")
    save_videos(kept, path)
    return kept


def _fmt_dur(sec: Any) -> str:
    try:
        sec = int(round(float(sec)))
    except (TypeError, ValueError):
        return "--:--"
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _fmt_size(size: Any) -> str:
    try:
        return f"{int(size) / 1024 / 1024:.1f} MB"
    except (TypeError, ValueError):
        return ""


def _e(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def build_video_page(
    videos: list[dict[str, Any]] | None = None,
    base_url: str = SITE_BASE_URL,
    out_path: Path | None = None,
) -> Path:
    """生成手机端视频号成片取用页 site/video.html。"""
    videos = load_videos(VIDEOS_FILE) if videos is None else videos
    videos = sorted(videos, key=lambda v: v.get("date", ""), reverse=True)[:MAX_VIDEOS]
    base = (base_url or SITE_BASE_URL).rstrip("/")
    out = out_path or (SITE_DIR / "video.html")
    latest = videos[0] if videos else None

    def card(v: dict[str, Any], idx: int, featured: bool) -> str:
        thumb = v.get("thumb") or v.get("cover_3x4_url") or ""
        meta = " · ".join(x for x in (_e(v.get("date")), _fmt_dur(v.get("duration_sec")), _fmt_size(v.get("size_bytes"))) if x)
        buttons = f"""
        <div class="btns">
          <a class="btn primary" href="{_e(v.get('mp4_url'))}" download>下载视频号成片 MP4</a>
          <a class="btn" href="{_e(v.get('cover_3x4_url'))}" download>3:4 封面图</a>
          <a class="btn" href="{_e(v.get('cover_9x16_url'))}" download>9:16 封面图</a>
          <button class="btn copy" type="button" data-idx="{idx}">复制发布文案</button>
        </div>"""
        if featured:
            return f"""
      <section class="hero">
        <a class="thumb" href="{_e(v.get('cover_3x4_url') or thumb)}"><img src="{_e(thumb)}" alt="{_e(v.get('date'))} 视频号封面" loading="eager" /></a>
        <div class="info">
          <span class="tag">今日最新</span>
          <h2>{_e(v.get('title'))}</h2>
          <p class="meta">{meta}</p>
        </div>
        {buttons}
        <details class="caption" open><summary>视频号发布文案（含标题 + 话题标签）</summary><pre>{_e(v.get('caption'))}</pre></details>
      </section>"""
        return f"""
      <article class="item">
        <a class="mini" href="{_e(v.get('cover_3x4_url') or thumb)}"><img src="{_e(thumb)}" alt="" loading="lazy" /></a>
        <div class="item-body">
          <h3>{_e(v.get('title'))}</h3>
          <p class="meta">{meta}</p>
          {buttons}
        </div>
      </article>"""

    body = card(latest, 0, True) if latest else '<p class="empty">暂无视频号成片，首期视频将在每日播客发布后自动生成。</p>'
    archive = "".join(card(v, i, False) for i, v in enumerate(videos) if i > 0)
    captions = json.dumps([v.get("caption", "") for v in videos], ensure_ascii=False).replace("</", "<\\/")

    page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>视频号成片 · AI 世界趋势观测</title>
  <meta name="description" content="AI 世界趋势观测 · 每日视频号竖屏成片、封面图与发布文案取用页" />
  <meta property="og:title" content="视频号成片 · AI 世界趋势观测" />
  <meta property="og:image" content="{_e(base)}/cover-share.jpg" />
  <style>
    :root {{
      --bg: #090d1a; --card: #111a33; --card-2: #16213f; --text: #e2e8f0; --muted: #94a3b8;
      --accent: #38bdf8; --accent-2: #818cf8; --line: rgba(148, 163, 184, .18);
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
      background: radial-gradient(circle at top center, #142244 0%, var(--bg) 52%); background-color: var(--bg);
      color: var(--text); min-height: 100vh; }}
    .wrap {{ max-width: 640px; margin: 0 auto; padding: 16px 16px 48px; }}
    .top {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 16px; }}
    .back {{ color: var(--accent); text-decoration: none; font-size: 14px; }}
    h1 {{ font-size: 20px; margin: 0; }}
    .sub {{ color: var(--muted); font-size: 13px; margin: 4px 0 16px; }}
    .hero, .item {{ background: var(--card); border: 1px solid var(--line); border-radius: 18px; padding: 14px; margin-bottom: 14px; }}
    .thumb img {{ width: 100%; border-radius: 12px; display: block; aspect-ratio: 3 / 4; object-fit: cover; background: #0b1226; }}
    .tag {{ display: inline-block; font-size: 12px; color: #06101f; background: var(--accent); border-radius: 999px; padding: 2px 10px; margin-top: 12px; }}
    h2 {{ font-size: 18px; margin: 8px 0 4px; line-height: 1.4; }}
    h3 {{ font-size: 15px; margin: 0 0 4px; line-height: 1.4; }}
    .meta {{ color: var(--muted); font-size: 12.5px; margin: 0 0 10px; }}
    .btns {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }}
    .btn {{ display: flex; align-items: center; justify-content: center; min-height: 42px; padding: 8px 10px; border-radius: 12px;
      border: 1px solid var(--line); background: var(--card-2); color: var(--text); font-size: 14px; text-decoration: none; cursor: pointer; font-family: inherit; }}
    .btn.primary {{ grid-column: 1 / -1; background: linear-gradient(135deg, var(--accent), var(--accent-2)); color: #06101f; font-weight: 700; border: 0; }}
    .btn.copy {{ color: var(--accent); }}
    .caption {{ margin-top: 12px; background: #0b1226; border-radius: 12px; padding: 10px 12px; }}
    .caption summary {{ cursor: pointer; font-size: 13px; color: var(--accent); }}
    .caption pre {{ white-space: pre-wrap; word-break: break-word; font-family: inherit; font-size: 13px; line-height: 1.6; margin: 8px 0 0; color: var(--text); }}
    .section-title {{ font-size: 15px; color: var(--muted); margin: 22px 0 10px; }}
    .item {{ display: flex; gap: 12px; }}
    .mini img {{ width: 84px; aspect-ratio: 3 / 4; object-fit: cover; border-radius: 10px; display: block; background: #0b1226; }}
    .item-body {{ flex: 1; min-width: 0; }}
    .item .btn {{ min-height: 36px; font-size: 12.5px; }}
    .empty {{ color: var(--muted); text-align: center; padding: 40px 0; }}
    .toast {{ position: fixed; left: 50%; bottom: 32px; transform: translateX(-50%); background: rgba(15, 23, 42, .96); color: #fff;
      border: 1px solid var(--accent); padding: 10px 18px; border-radius: 999px; font-size: 13px; opacity: 0; transition: opacity .2s; pointer-events: none; }}
    .toast.show {{ opacity: 1; }}
    .tip {{ color: var(--muted); font-size: 12px; line-height: 1.6; margin-top: 18px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div>
        <h1>视频号成片</h1>
        <p class="sub" style="margin:4px 0 0">AI 世界趋势观测 · {html.escape(PODCAST_AUTHOR)} · 每天掌握全球 AI 最前沿 Top 10</p>
      </div>
      <a class="back" href="./index.html">← 播客早报主页</a>
    </div>
    {body}
    {'<h2 class="section-title">往期视频归档</h2>' + archive if archive else ''}
    <p class="tip">提示：微信内点击下载若无反应，请点右上角「…」→「在浏览器打开」后再下载；成片为 1080×1920 竖屏 MP4，可直接上传微信视频号，封面请选择 3:4 封面图。</p>
  </div>
  <div class="toast" id="toast">已复制</div>
  <script>
    const CAPTIONS = {captions};
    function toast(msg) {{
      const t = document.getElementById('toast'); t.textContent = msg; t.classList.add('show');
      setTimeout(() => t.classList.remove('show'), 1800);
    }}
    function fallbackCopy(text) {{
      const ta = document.createElement('textarea'); ta.value = text; ta.setAttribute('readonly', '');
      ta.style.position = 'fixed'; ta.style.opacity = '0'; document.body.appendChild(ta); ta.select();
      try {{ document.execCommand('copy'); toast('发布文案已复制'); }} catch (e) {{ toast('复制失败，请长按文案手动复制'); }}
      document.body.removeChild(ta);
    }}
    document.querySelectorAll('.copy').forEach(btn => btn.addEventListener('click', () => {{
      const text = CAPTIONS[Number(btn.dataset.idx)] || '';
      if (navigator.clipboard && window.isSecureContext) {{
        navigator.clipboard.writeText(text).then(() => toast('发布文案已复制'), () => fallbackCopy(text));
      }} else {{ fallbackCopy(text); }}
    }}));
  </script>
</body>
</html>
"""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    print(f"[video-site] 已生成视频号取用页: {out}")
    return out


def inject_video_entry(index_path: Path | None = None) -> bool:
    """在播客首页订阅按钮区末尾追加一个低调的「视频号成片」入口（幂等，不改变播放器布局）。"""
    target = index_path or (SITE_DIR / "index.html")
    if not target.exists():
        return False
    text = target.read_text(encoding="utf-8")
    if VIDEO_ENTRY_MARK in text:
        return False
    anchor = '<button class="btn-pill share" id="sharePosterBtn" type="button">分享海报</button>'
    if anchor not in text:
        return False
    link = f'{anchor}\n        <a class="btn-pill" {VIDEO_ENTRY_MARK}>视频号成片</a>'
    target.write_text(text.replace(anchor, link, 1), encoding="utf-8")
    print("[video-site] 已在首页加入「视频号成片」入口。")
    return True


def rebuild_video_site(base_url: str = SITE_BASE_URL) -> bool:
    """若存在 data/videos.json：重建 site/video.html 并在首页加入入口。返回是否执行。"""
    if not VIDEOS_FILE.exists():
        return False
    build_video_page(base_url=base_url)
    inject_video_entry()
    return True
