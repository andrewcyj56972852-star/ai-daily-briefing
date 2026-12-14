"""生成标准 Apple Podcasts RSS (feed.xml) 与手机端 H5 播客播放器 (index.html)。"""

from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from src.config import (
    EPISODES_DIR,
    EPISODES_FILE,
    MAX_EPISODES,
    PODCAST_AUTHOR,
    PODCAST_DESCRIPTION,
    PODCAST_EMAIL,
    PODCAST_LANGUAGE,
    PODCAST_SUBTITLE,
    PODCAST_TITLE,
    SITE_BASE_URL,
    SITE_DIR,
)
from src.generate_audio import format_duration


def load_episodes(path: Path = EPISODES_FILE) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def save_episodes(episodes: list[dict[str, Any]], path: Path = EPISODES_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    episodes.sort(key=lambda e: e.get("date", ""), reverse=True)
    path.write_text(
        json.dumps(episodes, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def upsert_episode(episode: dict[str, Any], max_episodes: int = MAX_EPISODES) -> list[dict[str, Any]]:
    """写入或覆盖当日节目，并自动清理超过上限的旧 MP3 文件。"""
    episodes = load_episodes()
    date_str = episode["date"]
    episodes = [e for e in episodes if e.get("date") != date_str]
    episodes.insert(0, episode)
    episodes.sort(key=lambda e: e.get("date", ""), reverse=True)

    kept = episodes[:max_episodes]
    expired = episodes[max_episodes:]
    for old in expired:
        old_file = old.get("audio_file")
        if old_file:
            mp3_path = EPISODES_DIR / Path(old_file).name
            if mp3_path.exists():
                try:
                    mp3_path.unlink()
                    print(f"[site] 已清理过期音频: {mp3_path.name}")
                except Exception:
                    pass

    save_episodes(kept)
    return kept


def _rfc2822_from_iso(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except Exception:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return format_datetime(dt)


def _render_show_notes_html(ep: dict[str, Any]) -> str:
    parts = [f"<p>{html.escape(ep.get('summary', ''))}</p>", "<h3>今日 AI 最前沿 Top 10</h3>", "<ol>"]
    for item in ep.get("items", []):
        cat = html.escape(item.get("category", ""))
        title_zh = html.escape(item.get("title_zh", ""))
        one_liner = html.escape(item.get("one_liner", ""))
        src = html.escape(item.get("source", ""))
        url = html.escape(item.get("url", ""), quote=True)
        link_html = f' — <a href="{url}">{src or "原文链接"}</a>' if url else ""
        parts.append(
            f"<li><strong>[{cat}] {title_zh}</strong>：{one_liner}{link_html}</li>"
        )
    parts.append("</ol>")
    return "\n".join(parts)


def build_rss_feed(episodes: list[dict[str, Any]], base_url: str = SITE_BASE_URL) -> Path:
    """生成符合 Apple Podcasts 规范的 site/feed.xml。"""
    base = (base_url or "").strip().rstrip("/") or SITE_BASE_URL.rstrip("/")
    feed_url = f"{base}/feed.xml"
    cover_url = f"{base}/cover.png"
    build_date = format_datetime(datetime.now(timezone.utc))

    item_blocks: list[str] = []
    for ep in episodes:
        date_str = ep["date"]
        title = xml_escape(ep.get("title", f"AI 早报 {date_str}"))
        summary = xml_escape(ep.get("summary", ""))
        audio_rel = ep.get("audio_file", f"episodes/{date_str}.mp3").lstrip("/")
        audio_url = xml_escape(f"{base}/{audio_rel}")
        size_bytes = int(ep.get("audio_bytes", 0))
        duration_sec = int(ep.get("duration_sec", 0))
        duration_str = format_duration(duration_sec)
        pub_date = _rfc2822_from_iso(ep.get("published_at", ""))
        guid = xml_escape(f"ai-trend-radar-{date_str}")
        show_notes = _render_show_notes_html(ep).replace("]]>", "]]]]><![CDATA[>")

        item_blocks.append(
            f"""    <item>
      <title>{title}</title>
      <guid isPermaLink="false">{guid}</guid>
      <pubDate>{pub_date}</pubDate>
      <description><![CDATA[{show_notes}]]></description>
      <content:encoded><![CDATA[{show_notes}]]></content:encoded>
      <itunes:summary>{summary}</itunes:summary>
      <itunes:duration>{duration_str}</itunes:duration>
      <itunes:explicit>false</itunes:explicit>
      <itunes:episodeType>full</itunes:episodeType>
      <enclosure url="{audio_url}" length="{size_bytes}" type="audio/mpeg" />
    </item>"""
        )

    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{xml_escape(PODCAST_TITLE)}</title>
    <link>{xml_escape(base)}/</link>
    <atom:link href="{xml_escape(feed_url)}" rel="self" type="application/rss+xml" />
    <language>{xml_escape(PODCAST_LANGUAGE)}</language>
    <description>{xml_escape(PODCAST_DESCRIPTION)}</description>
    <lastBuildDate>{build_date}</lastBuildDate>
    <itunes:subtitle>{xml_escape(PODCAST_SUBTITLE)}</itunes:subtitle>
    <itunes:author>{xml_escape(PODCAST_AUTHOR)}</itunes:author>
    <itunes:summary>{xml_escape(PODCAST_DESCRIPTION)}</itunes:summary>
    <itunes:explicit>false</itunes:explicit>
    <itunes:type>episodic</itunes:type>
    <itunes:owner>
      <itunes:name>{xml_escape(PODCAST_AUTHOR)}</itunes:name>
      <itunes:email>{xml_escape(PODCAST_EMAIL)}</itunes:email>
    </itunes:owner>
    <itunes:image href="{xml_escape(cover_url)}" />
    <image>
      <url>{xml_escape(cover_url)}</url>
      <title>{xml_escape(PODCAST_TITLE)}</title>
      <link>{xml_escape(base)}/</link>
    </image>
    <itunes:category text="Technology" />
{chr(10).join(item_blocks)}
  </channel>
</rss>
"""
    out = SITE_DIR / "feed.xml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rss_xml, encoding="utf-8")
    print(f"[site] 已生成播客 RSS: {out}（共 {len(episodes)} 期）")
    return out


def build_manifest(base_url: str = SITE_BASE_URL) -> Path:
    manifest = {
        "name": PODCAST_TITLE,
        "short_name": "AI早报",
        "description": PODCAST_SUBTITLE,
        "start_url": "./index.html",
        "display": "standalone",
        "background_color": "#090d1a",
        "theme_color": "#090d1a",
        "icons": [
            {
                "src": "./cover.png",
                "sizes": "1400x1400",
                "type": "image/png",
                "purpose": "any maskable",
            }
        ],
    }
    out = SITE_DIR / "manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return out



# ---------------------------------------------------------------------------
# 「分享海报」：纯前端 Canvas 渲染（普通字符串，非 f-string，避免花括号转义）
# 所有图片均为同源相对路径 ./cover.png、./qr.png，避免 Canvas 跨域污染。
# ---------------------------------------------------------------------------

SHARE_POSTER_CSS = """
    .btn-pill.share {
      background: linear-gradient(135deg, #f59e0b, #ef4444);
      border-color: transparent; color: #fff;
    }
    .poster-mask {
      position: fixed; inset: 0; z-index: 120; display: none;
      background: rgba(2, 6, 23, 0.82); backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px);
      align-items: center; justify-content: center;
      padding: calc(16px + env(safe-area-inset-top)) 16px calc(16px + env(safe-area-inset-bottom));
    }
    .poster-mask.show { display: flex; }
    .poster-panel {
      width: 100%; max-width: 420px; max-height: 100%;
      display: flex; flex-direction: column; gap: 12px;
      background: #0f172a; border: 1px solid var(--border); border-radius: 20px;
      padding: 14px; box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
    }
    .poster-scroll { overflow-y: auto; -webkit-overflow-scrolling: touch; border-radius: 14px; flex: 1; min-height: 0; }
    .poster-scroll img { display: block; width: 100%; height: auto; border-radius: 14px; -webkit-touch-callout: default; user-select: auto; }
    .poster-loading { text-align: center; color: var(--muted); font-size: 13px; padding: 60px 0; }
    .poster-tip { margin: 0; text-align: center; font-size: 12.5px; color: #fbbf24; line-height: 1.5; }
    .poster-actions { display: flex; gap: 8px; justify-content: center; flex-wrap: wrap; }
    .poster-actions .btn-pill { font-size: 13px; padding: 9px 16px; }
"""

SHARE_POSTER_HTML = """
  <div class="poster-mask" id="posterMask" role="dialog" aria-modal="true" aria-label="分享海报">
    <div class="poster-panel">
      <div class="poster-scroll">
        <div class="poster-loading" id="posterLoading">海报生成中...</div>
        <img id="posterImg" alt="AI 早报分享海报" style="display:none" />
      </div>
      <p class="poster-tip">长按上方海报图片即可保存到相册，或直接发朋友圈</p>
      <div class="poster-actions">
        <a class="btn-pill primary" id="posterSaveBtn" href="#" download="AI早报分享海报.png">保存图片</a>
        <button class="btn-pill" id="posterShareBtn" type="button" style="display:none">系统分享</button>
        <button class="btn-pill" id="posterCloseBtn" type="button">关闭</button>
      </div>
    </div>
  </div>
"""

SHARE_POSTER_JS = r"""
    // ================= 分享海报（Canvas 750 宽，高度自适应） =================
    const POSTER_W = 750;
    const POSTER_PAD = 48;
    const POSTER_FONT = '-apple-system, "PingFang SC", "Microsoft YaHei", sans-serif';
    let posterBlob = null;

    function loadPosterImage(src) {
      return new Promise(resolve => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => resolve(null);
        img.src = src;
      });
    }

    function roundRectPath(ctx, x, y, w, h, r) {
      const rr = Math.min(r, w / 2, h / 2);
      ctx.beginPath();
      ctx.moveTo(x + rr, y);
      ctx.arcTo(x + w, y, x + w, y + h, rr);
      ctx.arcTo(x + w, y + h, x, y + h, rr);
      ctx.arcTo(x, y + h, x, y, rr);
      ctx.arcTo(x, y, x + w, y, rr);
      ctx.closePath();
    }

    function setFont(ctx, size, weight) {
      ctx.font = (weight || 'normal') + ' ' + size + 'px ' + POSTER_FONT;
    }

    // 中英文混排折行：中文按字、英文/数字按整词，超长单词才逐字断开；超出 maxLines 时末行加省略号
    function wrapLines(ctx, text, maxWidth, maxLines) {
      const norm = String(text || '').replace(/\s+/g, ' ').trim();
      const tokens = norm.match(/[A-Za-z0-9.\-_+#%&'/]+|\s|[\s\S]/gu) || [];
      const lines = [];
      let line = '';
      const push = () => { if (line.trim()) lines.push(line.trim()); line = ''; };
      for (const tok of tokens) {
        if (ctx.measureText(line + tok).width <= maxWidth) { line += tok; continue; }
        if (tok === ' ') { push(); continue; }
        if (ctx.measureText(tok).width <= maxWidth) { push(); line = tok; continue; }
        for (const ch of Array.from(tok)) {
          if (ctx.measureText(line + ch).width > maxWidth && line) push();
          line += ch;
        }
      }
      push();
      if (maxLines && lines.length > maxLines) {
        const kept = lines.slice(0, maxLines);
        let last = kept[maxLines - 1];
        while (last && ctx.measureText(last + '…').width > maxWidth) last = Array.from(last).slice(0, -1).join('');
        kept[maxLines - 1] = last + '…';
        return kept;
      }
      return lines;
    }

    // 首行可用宽度与后续行不同（首行前面有分类标签）
    function wrapLinesFirst(ctx, text, firstW, restW, maxLines) {
      const first = wrapLines(ctx, text, firstW, 0);
      if (!first.length) return [];
      const head = first[0];
      const rest = Array.from(String(text || '').replace(/\s+/g, ' ').trim()).slice(Array.from(head).length).join('').trim();
      const tail = rest ? wrapLines(ctx, rest, restW, Math.max(1, (maxLines || 99) - 1)) : [];
      return [head].concat(tail);
    }

    function fitFont(ctx, text, maxWidth, size, weight, minSize) {
      let sz = size;
      setFont(ctx, sz, weight);
      while (sz > minSize && ctx.measureText(text).width > maxWidth) { sz -= 1; setFont(ctx, sz, weight); }
      return sz;
    }

    function pillWidth(ctx, text, size) {
      setFont(ctx, size, '600');
      return ctx.measureText(text).width + size * 1.2;
    }

    function pill(ctx, text, x, y, size, bg, fg) {
      setFont(ctx, size, '600');
      const w = ctx.measureText(text).width + size * 1.2;
      const h = size * 1.75;
      ctx.fillStyle = bg;
      roundRectPath(ctx, x, y, w, h, h / 2);
      ctx.fill();
      ctx.fillStyle = fg;
      ctx.textBaseline = 'middle';
      ctx.fillText(text, x + size * 0.6, y + h / 2 + 1);
      ctx.textBaseline = 'alphabetic';
      return w;
    }

    // 两遍布局：measure=true 只计算高度，measure=false 实际绘制
    function layoutPoster(ctx, ep, H, imgs, measure) {
      const W = POSTER_W, P = POSTER_PAD, inner = W - P * 2;
      const items = (ep.items || []).slice(0, 5);

      // 1. 顶部深空渐变头图区
      const headerH = 268;
      if (!measure) {
        const bg = ctx.createLinearGradient(0, 0, 0, H);
        bg.addColorStop(0, '#0b1226');
        bg.addColorStop(1, '#0a0f1f');
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, W, H);

        const hg = ctx.createLinearGradient(0, 0, W, headerH);
        hg.addColorStop(0, '#0c1f4a');
        hg.addColorStop(0.55, '#1e1b4b');
        hg.addColorStop(1, '#312e81');
        ctx.fillStyle = hg;
        ctx.fillRect(0, 0, W, headerH);
        // 装饰雷达波纹
        ctx.strokeStyle = 'rgba(56, 189, 248, 0.16)';
        ctx.lineWidth = 3;
        [90, 150, 215, 285].forEach(r => { ctx.beginPath(); ctx.arc(W - 70, 60, r, 0, Math.PI * 2); ctx.stroke(); });

        const coverSize = 156;
        const cx = P, cy = 56;
        ctx.save();
        roundRectPath(ctx, cx, cy, coverSize, coverSize, 28);
        ctx.clip();
        if (imgs.cover) ctx.drawImage(imgs.cover, cx, cy, coverSize, coverSize);
        else { ctx.fillStyle = '#1e293b'; ctx.fillRect(cx, cy, coverSize, coverSize); }
        ctx.restore();

        const tx = cx + coverSize + 30;
        const tw = W - tx - P;
        ctx.fillStyle = '#ffffff';
        fitFont(ctx, PODCAST_NAME, tw, 36, 'bold', 24);
        ctx.fillText(PODCAST_NAME, tx, cy + 42);
        ctx.fillStyle = '#93c5fd';
        const subText = '主播 ' + PODCAST_AUTHOR_NAME + ' · 每天 8 分钟听懂全球 AI';
        fitFont(ctx, subText, tw, 23, 'normal', 16);
        ctx.fillText(subText, tx, cy + 86);
        let bx = tx;
        const by = cy + coverSize - 40;
        bx += pill(ctx, '📅 ' + (ep.date || ''), bx, by, 22, 'rgba(56, 189, 248, 0.22)', '#e0f2fe') + 12;
        pill(ctx, '🎧 ' + fmt(ep.duration_sec || 0), bx, by, 22, 'rgba(129, 140, 248, 0.28)', '#e0e7ff');
      }

      // 2. 中部核心内容区
      let y = headerH + 64;
      setFont(ctx, 44, 'bold');
      const titleLines = wrapLines(ctx, ep.title || '', inner, 3);
      if (!measure) {
        ctx.fillStyle = '#f8fafc';
        titleLines.forEach((l, i) => ctx.fillText(l, P, y + i * 60));
      }
      y += (titleLines.length - 1) * 60 + 48;

      setFont(ctx, 26, 'normal');
      const sumLines = wrapLines(ctx, ep.summary || '', inner, 2);
      if (!measure) {
        ctx.fillStyle = '#cbd5e1';
        sumLines.forEach((l, i) => ctx.fillText(l, P, y + i * 40));
      }
      y += sumLines.length * 40 + 6;

      if (!measure) {
        ctx.fillStyle = 'rgba(148, 163, 184, 0.22)';
        ctx.fillRect(P, y, inner, 2);
        ctx.fillStyle = '#38bdf8';
        setFont(ctx, 26, 'bold');
        ctx.fillText('今日精选热点 TOP ' + items.length, P, y + 50);
      }
      y += 74;

      items.forEach((it, idx) => {
        const rankSize = 40;
        const textX = P + rankSize + 14;
        const cat = it.category || 'AI 动态';
        const catW = pillWidth(ctx, cat, 20);
        const titleX = textX + catW + 12;
        setFont(ctx, 29, 'bold');
        const lines = wrapLinesFirst(ctx, it.title_zh || it.title_en || '', W - P - titleX, W - P - textX, 2);
        if (!measure) {
          const rg = ctx.createLinearGradient(P, y, P + rankSize, y + rankSize);
          rg.addColorStop(0, '#38bdf8');
          rg.addColorStop(1, '#818cf8');
          ctx.fillStyle = rg;
          roundRectPath(ctx, P, y, rankSize, rankSize, 12);
          ctx.fill();
          ctx.fillStyle = '#0b1226';
          setFont(ctx, 22, 'bold');
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(String(it.rank || idx + 1), P + rankSize / 2, y + rankSize / 2 + 1);
          ctx.textAlign = 'left';
          ctx.textBaseline = 'alphabetic';
          pill(ctx, cat, textX, y + 2, 20, 'rgba(56, 189, 248, 0.14)', '#7dd3fc');
          ctx.fillStyle = '#f1f5f9';
          setFont(ctx, 29, 'bold');
          lines.forEach((l, i) => ctx.fillText(l, i === 0 ? titleX : textX, y + 31 + i * 42));
        }
        y += 31 + (lines.length - 1) * 42 + 34;
      });

      // 3. 底部二维码引导区（白底圆角卡片）
      y += 10;
      const cardH = 236;
      const cardY = measure ? y : H - cardH - 44;
      if (!measure) {
        ctx.fillStyle = '#ffffff';
        roundRectPath(ctx, P, cardY, inner, cardH, 26);
        ctx.fill();
        const qrSize = 190;
        const qx = P + 22, qy = cardY + (cardH - qrSize) / 2;
        if (imgs.qr) ctx.drawImage(imgs.qr, qx, qy, qrSize, qrSize);
        const tx = qx + qrSize + 28;
        const tw = P + inner - tx - 22;
        ctx.fillStyle = '#0f172a';
        setFont(ctx, 31, 'bold');
        const l1 = wrapLines(ctx, '长按识别二维码', tw, 1);
        ctx.fillText(l1[0], tx, cardY + 70);
        ctx.fillStyle = '#1e293b';
        setFont(ctx, 25, '600');
        const n = (ep.items || []).length || 10;
        const l2 = wrapLines(ctx, '立即收听完整 ' + n + ' 条语音早报', tw, 2);
        l2.forEach((l, i) => ctx.fillText(l, tx, cardY + 114 + i * 34));
        ctx.fillStyle = '#64748b';
        setFont(ctx, 20, 'normal');
        const l3 = wrapLines(ctx, '每天早上 7 点前自动更新 · 零广告纯干货', tw, 2);
        l3.forEach((l, i) => ctx.fillText(l, tx, cardY + 122 + l2.length * 34 + i * 28));
      }
      return y + cardH + 44;
    }

    async function renderPoster(ep) {
      const imgs = {
        cover: await loadPosterImage('./cover.png'),
        qr: await loadPosterImage('./qr.png'),
      };
      const canvas = document.createElement('canvas');
      const ctx = canvas.getContext('2d');
      const natural = layoutPoster(ctx, ep, 0, imgs, true);
      const H = Math.max(1220, Math.ceil(natural));
      canvas.width = POSTER_W;
      canvas.height = H;
      layoutPoster(ctx, ep, H, imgs, false);
      return canvas;
    }

    async function openPoster() {
      if (!EPISODES.length) { showToast('暂无节目可分享'); return; }
      const ep = EPISODES[activeIdx];
      const mask = document.getElementById('posterMask');
      const img = document.getElementById('posterImg');
      const loading = document.getElementById('posterLoading');
      const saveBtn = document.getElementById('posterSaveBtn');
      const shareBtn = document.getElementById('posterShareBtn');
      img.style.display = 'none';
      loading.style.display = 'block';
      loading.textContent = '海报生成中...';
      shareBtn.style.display = 'none';
      posterBlob = null;
      mask.classList.add('show');
      try {
        const canvas = await renderPoster(ep);
        const dataUrl = canvas.toDataURL('image/png');
        img.src = dataUrl;
        img.style.display = 'block';
        loading.style.display = 'none';
        saveBtn.href = dataUrl;
        saveBtn.setAttribute('download', (ep.date || 'today') + '_AI早报分享海报.png');
        canvas.toBlob(blob => {
          posterBlob = blob;
          if (!blob || !navigator.canShare) return;
          try {
            const file = new File([blob], (ep.date || 'today') + '_AI早报.png', { type: 'image/png' });
            if (navigator.canShare({ files: [file] })) shareBtn.style.display = 'inline-flex';
          } catch (e) { /* 不支持文件分享时降级为下载 + 长按保存 */ }
        }, 'image/png');
      } catch (err) {
        loading.textContent = '海报生成失败，请通过 https 链接打开页面后重试';
      }
    }

    function closePoster() {
      document.getElementById('posterMask').classList.remove('show');
    }

    document.getElementById('sharePosterBtn').addEventListener('click', openPoster);
    document.getElementById('posterCloseBtn').addEventListener('click', closePoster);
    document.getElementById('posterMask').addEventListener('click', e => {
      if (e.target.id === 'posterMask') closePoster();
    });
    document.getElementById('posterShareBtn').addEventListener('click', async () => {
      if (!posterBlob) return;
      const ep = EPISODES[activeIdx] || {};
      const file = new File([posterBlob], (ep.date || 'today') + '_AI早报.png', { type: 'image/png' });
      try {
        await navigator.share({ files: [file], title: ep.title || PODCAST_NAME });
      } catch (e) {
        showToast('已取消分享，可长按海报保存');
      }
    });
"""


def build_web_player(episodes: list[dict[str, Any]], base_url: str = SITE_BASE_URL) -> Path:
    """生成手机端优先的静态 H5 播客播放器（支持锁屏播放、倍速、Apple 播客一键订阅）。"""
    base = (base_url or "").strip().rstrip("/") or SITE_BASE_URL.rstrip("/")
    rss_url = f"{base}/feed.xml"
    apple_podcast_scheme = rss_url.replace("https://", "podcast://").replace("http://", "podcast://")

    # 供前端 JS 直接读取的轻量数据（避免二次 fetch 在本地 file:// 打开时跨域失败）
    safe_json = json.dumps(episodes, ensure_ascii=False).replace("</", "<\\/")

    # 社交分享卡片：使用最新一期标题与简介，图片/页面 URL 一律为绝对 HTTPS 地址
    latest = episodes[0] if episodes else {}
    share_title = html.escape((latest.get("title") or PODCAST_TITLE).strip(), quote=True)
    share_desc = html.escape((latest.get("summary") or PODCAST_SUBTITLE).strip(), quote=True)
    share_image = html.escape(f"{base}/cover-share.jpg", quote=True)
    share_url = html.escape(f"{base}/", quote=True)
    site_name = html.escape(PODCAST_TITLE, quote=True)

    page_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <title>{html.escape(PODCAST_TITLE)}</title>
  <meta name="description" content="{share_desc}" />
  <meta name="author" content="{html.escape(PODCAST_AUTHOR, quote=True)}" />
  <link rel="icon" type="image/png" href="./cover.png" />
  <link rel="shortcut icon" href="./cover.png" />
  <!-- 社交分享卡片（微信 / 朋友圈 / Safari / iMessage / 飞书）：图片均为绝对 HTTPS 地址 -->
  <meta property="og:type" content="website" />
  <meta property="og:site_name" content="{site_name}" />
  <meta property="og:title" content="{share_title}" />
  <meta property="og:description" content="{share_desc}" />
  <meta property="og:url" content="{share_url}" />
  <meta property="og:image" content="{share_image}" />
  <meta property="og:image:width" content="400" />
  <meta property="og:image:height" content="400" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{share_title}" />
  <meta name="twitter:description" content="{share_desc}" />
  <meta name="twitter:image" content="{share_image}" />
  <meta itemprop="name" content="{share_title}" />
  <meta itemprop="description" content="{share_desc}" />
  <meta itemprop="image" content="{share_image}" />
  <meta name="theme-color" content="#090d1a" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <meta name="apple-mobile-web-app-title" content="AI早报" />
  <link rel="apple-touch-icon" href="./cover.png" />
  <link rel="manifest" href="./manifest.json" />
  <link rel="alternate" type="application/rss+xml" title="{html.escape(PODCAST_TITLE)}" href="./feed.xml" />
  <style>
    :root {{
      --bg: #090d1a;
      --card: #12182b;
      --card-2: #19223c;
      --border: rgba(148, 163, 184, 0.14);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #818cf8;
      --pill-bg: rgba(56, 189, 248, 0.14);
    }}
    * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Microsoft YaHei", sans-serif;
      background: radial-gradient(circle at top center, #142244 0%, var(--bg) 52%);
      color: var(--text);
      min-height: 100vh;
      padding: env(safe-area-inset-top) 16px calc(32px + env(safe-area-inset-bottom));
    }}
    .wrap {{ max-width: 680px; margin: 0 auto; }}
    header {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; padding: 18px 0 14px;
    }}
    .brand {{ display: flex; align-items: center; gap: 12px; }}
    .brand img {{
      width: 48px; height: 48px; border-radius: 12px;
      box-shadow: 0 6px 20px rgba(56, 189, 248, 0.25);
    }}
    .brand h1 {{ margin: 0; font-size: 17px; font-weight: 700; letter-spacing: 0.2px; }}
    .brand p {{ margin: 2px 0 0; font-size: 12px; color: var(--muted); }}
    .sub-actions {{ display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }}
    .btn-pill {{
      border: 1px solid var(--border); background: rgba(255,255,255,0.06);
      color: var(--text); font-size: 12px; font-weight: 600;
      padding: 8px 12px; border-radius: 999px; cursor: pointer;
      text-decoration: none; display: inline-flex; align-items: center; gap: 5px;
      transition: transform .12s ease, background .15s ease;
    }}
    .btn-pill:active {{ transform: scale(0.96); }}
    .btn-pill.primary {{
      background: linear-gradient(135deg, #0284c7, #6366f1);
      border-color: transparent; color: #fff;
    }}

    .player-card {{
      background: linear-gradient(160deg, rgba(25, 34, 60, 0.94), rgba(15, 22, 42, 0.96));
      border: 1px solid var(--border);
      border-radius: 22px;
      padding: 20px;
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.42);
      margin-bottom: 18px;
    }}
    .ep-meta {{ display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--accent); margin-bottom: 6px; }}
    .ep-title {{ margin: 0 0 8px; font-size: 20px; line-height: 1.35; font-weight: 700; }}
    .ep-summary {{ margin: 0 0 16px; font-size: 13.5px; line-height: 1.6; color: var(--muted); }}

    .progress-row {{ display: flex; align-items: center; gap: 10px; margin-bottom: 16px; }}
    .time {{ font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; min-width: 40px; }}
    .time.right {{ text-align: right; }}
    input[type="range"] {{
      flex: 1; -webkit-appearance: none; appearance: none; height: 5px;
      border-radius: 999px; background: rgba(148, 163, 184, 0.25); outline: none;
    }}
    input[type="range"]::-webkit-slider-thumb {{
      -webkit-appearance: none; appearance: none; width: 16px; height: 16px;
      border-radius: 50%; background: var(--accent); cursor: pointer;
      box-shadow: 0 0 10px rgba(56, 189, 248, 0.6);
    }}

    .controls {{
      display: flex; align-items: center; justify-content: space-between;
      max-width: 340px; margin: 0 auto;
    }}
    .ctrl-btn {{
      background: rgba(255,255,255,0.06); border: 1px solid var(--border);
      color: var(--text); border-radius: 999px; padding: 10px 14px;
      font-size: 13px; font-weight: 600; cursor: pointer;
    }}
    .play-btn {{
      width: 62px; height: 62px; border-radius: 50%; border: none;
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      color: #fff; font-size: 24px; cursor: pointer;
      display: flex; align-items: center; justify-content: center;
      box-shadow: 0 10px 26px rgba(56, 189, 248, 0.35);
    }}
    .play-btn:active {{ transform: scale(0.95); }}

    .rss-banner {{
      background: rgba(56, 189, 248, 0.08);
      border: 1px solid rgba(56, 189, 248, 0.22);
      border-radius: 14px; padding: 12px 14px; margin-bottom: 20px;
      font-size: 12.5px; line-height: 1.55; color: #cbd5e1;
    }}
    .rss-banner strong {{ color: #fff; }}
    .rss-url-line {{
      margin-top: 6px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11.5px; color: var(--accent); word-break: break-all;
    }}

    .section-head {{
      display: flex; align-items: center; justify-content: space-between;
      margin: 22px 0 12px;
    }}
    .section-head h2 {{ margin: 0; font-size: 16px; font-weight: 700; }}
    .section-head span {{ font-size: 12px; color: var(--muted); }}

    .news-list {{ display: flex; flex-direction: column; gap: 10px; }}
    .news-card {{
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 14px 16px;
    }}
    .news-top {{ display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }}
    .rank {{
      font-size: 11px; font-weight: 800; color: #090d1a;
      background: var(--accent); width: 22px; height: 22px; border-radius: 7px;
      display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
    }}
    .cat {{
      font-size: 11px; font-weight: 600; color: var(--accent);
      background: var(--pill-bg); padding: 2px 8px; border-radius: 999px;
    }}
    .src {{ font-size: 11.5px; color: var(--muted); margin-left: auto; }}
    .news-title {{ margin: 0 0 5px; font-size: 15px; font-weight: 700; line-height: 1.4; }}
    .news-one {{ margin: 0 0 8px; font-size: 13px; color: #cbd5e1; line-height: 1.55; }}
    .news-link {{
      font-size: 12px; color: var(--accent); text-decoration: none;
      display: inline-flex; align-items: center; gap: 4px;
    }}

    details.transcript {{
      margin-top: 16px; background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 12px 16px;
    }}
    details.transcript summary {{
      cursor: pointer; font-size: 13.5px; font-weight: 600; color: #cbd5e1;
    }}
    .transcript-body {{
      margin-top: 10px; font-size: 13px; line-height: 1.75; color: var(--muted);
      white-space: pre-wrap;
    }}

    .archive-list {{ display: flex; flex-direction: column; gap: 8px; }}
    .archive-item {{
      background: var(--card); border: 1px solid var(--border);
      border-radius: 14px; padding: 12px 14px; cursor: pointer;
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      text-align: left; color: var(--text); width: 100%;
    }}
    .archive-item.active {{ border-color: var(--accent); background: var(--card-2); }}
    .archive-item .a-title {{ font-size: 13.5px; font-weight: 600; margin-bottom: 3px; }}
    .archive-item .a-meta {{ font-size: 11.5px; color: var(--muted); }}

    .toast {{
      position: fixed; bottom: 26px; left: 50%; transform: translateX(-50%);
      background: rgba(15, 23, 42, 0.96); color: #fff; border: 1px solid var(--accent);
      padding: 10px 18px; border-radius: 999px; font-size: 13px;
      opacity: 0; pointer-events: none; transition: opacity .2s ease; z-index: 99;
    }}
    .toast.show {{ opacity: 1; }}
{SHARE_POSTER_CSS}
  </style>
</head>
<body>
  <!-- 微信内置浏览器分享缩略图：取页面首张图片，不能用 display:none，改为离屏透明 -->
  <img id="wxShareThumb" src="{share_image}" alt="" aria-hidden="true" width="300" height="300"
       style="position:fixed;left:-9999px;top:0;width:300px;height:300px;opacity:0;pointer-events:none;" />
  <div class="wrap">
    <header>
      <div class="brand">
        <img src="./cover.png" alt="Cover" />
        <div>
          <h1>{html.escape(PODCAST_TITLE)}</h1>
          <p>{html.escape(PODCAST_SUBTITLE)}</p>
        </div>
      </div>
      <div class="sub-actions">
        <a class="btn-pill primary" href="{html.escape(apple_podcast_scheme)}">Apple 播客订阅</a>
        <button class="btn-pill" id="copyRssBtn" type="button">复制 RSS</button>
        <button class="btn-pill share" id="sharePosterBtn" type="button">分享海报</button>
      </div>
    </header>

    <div class="rss-banner">
      <strong>iPhone 订阅方式：</strong>打开自带「播客」App → 资料库 → 右上角「…」→「通过 URL 关注节目」→ 粘贴下方地址，每天早上自动更新到手机：
      <div class="rss-url-line" id="rssUrlText">{html.escape(rss_url)}</div>
    </div>

    <section class="player-card" id="playerCard">
      <div class="ep-meta">
        <span id="epDate">--</span>
        <span>·</span>
        <span id="epDurText">--:--</span>
      </div>
      <h2 class="ep-title" id="epTitle">加载中...</h2>
      <p class="ep-summary" id="epSummary"></p>

      <div class="progress-row">
        <span class="time" id="curTime">00:00</span>
        <input type="range" id="seekBar" min="0" max="100" value="0" step="0.1" />
        <span class="time right" id="totTime">00:00</span>
      </div>

      <div class="controls">
        <button class="ctrl-btn" id="speedBtn" type="button">1.0x</button>
        <button class="ctrl-btn" id="back15Btn" type="button">-15s</button>
        <button class="play-btn" id="playBtn" type="button" aria-label="播放或暂停">▶</button>
        <button class="ctrl-btn" id="fwd30Btn" type="button">+30s</button>
        <a class="ctrl-btn" id="dlBtn" href="#" download style="text-decoration:none;">下载</a>
      </div>
      <audio id="audio" preload="metadata"></audio>
    </section>

    <div class="section-head">
      <h2>本期 AI 最前沿 Top 10</h2>
      <span id="itemCount">10 条精选</span>
    </div>
    <div class="news-list" id="newsList"></div>

    <details class="transcript">
      <summary>展开完整中文口播文稿</summary>
      <div class="transcript-body" id="transcriptBody"></div>
    </details>

    <div class="section-head">
      <h2>往期节目归档</h2>
      <span id="archiveCount"></span>
    </div>
    <div class="archive-list" id="archiveList"></div>
  </div>

  <div class="toast" id="toast">已复制 RSS 链接</div>
{SHARE_POSTER_HTML}

  <script>
    const EPISODES = {safe_json};
    const RSS_URL = {json.dumps(rss_url)};
    const PODCAST_NAME = {json.dumps(PODCAST_TITLE, ensure_ascii=False)};
    const PODCAST_AUTHOR_NAME = {json.dumps(PODCAST_AUTHOR, ensure_ascii=False)};
    const SPEEDS = [1.0, 1.25, 1.5, 1.75, 2.0, 0.8];
    let speedIdx = 0;
    let activeIdx = 0;

    const audio = document.getElementById('audio');
    const playBtn = document.getElementById('playBtn');
    const seekBar = document.getElementById('seekBar');
    const curTime = document.getElementById('curTime');
    const totTime = document.getElementById('totTime');
    const speedBtn = document.getElementById('speedBtn');
    const dlBtn = document.getElementById('dlBtn');

    function fmt(sec) {{
      if (!isFinite(sec) || sec < 0) return '00:00';
      const s = Math.floor(sec);
      const m = Math.floor(s / 60);
      const r = s % 60;
      return String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0');
    }}

    function showToast(msg) {{
      const el = document.getElementById('toast');
      el.textContent = msg;
      el.classList.add('show');
      setTimeout(() => el.classList.remove('show'), 2200);
    }}

    function escapeHtml(s) {{
      return String(s || '')
        .replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }}

    function updateMediaSession(ep) {{
      if (!('mediaSession' in navigator)) return;
      navigator.mediaSession.metadata = new MediaMetadata({{
        title: ep.title || ('AI 早报 ' + ep.date),
        artist: {json.dumps(PODCAST_AUTHOR, ensure_ascii=False)},
        album: {json.dumps(PODCAST_TITLE, ensure_ascii=False)},
        artwork: [{{ src: './cover.png', sizes: '1400x1400', type: 'image/png' }}]
      }});
      navigator.mediaSession.setActionHandler('play', () => audio.play());
      navigator.mediaSession.setActionHandler('pause', () => audio.pause());
      navigator.mediaSession.setActionHandler('seekbackward', () => {{
        audio.currentTime = Math.max(0, audio.currentTime - 15);
      }});
      navigator.mediaSession.setActionHandler('seekforward', () => {{
        audio.currentTime = Math.min(audio.duration || 0, audio.currentTime + 30);
      }});
    }}

    function renderEpisode(idx, autoPlay = false) {{
      if (!EPISODES.length) {{
        document.getElementById('epTitle').textContent = '暂无节目，请先运行一次生成任务';
        return;
      }}
      activeIdx = idx;
      const ep = EPISODES[idx];
      document.getElementById('epDate').textContent = ep.date;
      document.getElementById('epDurText').textContent = fmt(ep.duration_sec || 0);
      document.getElementById('epTitle').textContent = ep.title;
      document.getElementById('epSummary').textContent = ep.summary || '';
      document.getElementById('totTime').textContent = fmt(ep.duration_sec || 0);
      document.getElementById('curTime').textContent = '00:00';
      seekBar.value = 0;

      const src = './' + String(ep.audio_file || '').replace(/^\\/+/, '');
      audio.src = src;
      audio.playbackRate = SPEEDS[speedIdx];
      dlBtn.href = src;
      dlBtn.setAttribute('download', ep.date + '_AI早报.mp3');

      const items = ep.items || [];
      document.getElementById('itemCount').textContent = items.length + ' 条精选';
      document.getElementById('newsList').innerHTML = items.map(it => `
        <article class="news-card">
          <div class="news-top">
            <span class="rank">${{it.rank}}</span>
            <span class="cat">${{escapeHtml(it.category)}}</span>
            <span class="src">${{escapeHtml(it.source)}}</span>
          </div>
          <h3 class="news-title">${{escapeHtml(it.title_zh)}}</h3>
          <p class="news-one">${{escapeHtml(it.one_liner)}}</p>
          ${{it.url ? `<a class="news-link" href="${{escapeHtml(it.url)}}" target="_blank" rel="noopener">阅读英文原文 ↗</a>` : ''}}
        </article>
      `).join('');

      document.getElementById('transcriptBody').textContent = ep.transcript || '';

      document.getElementById('archiveCount').textContent = '共 ' + EPISODES.length + ' 期';
      document.getElementById('archiveList').innerHTML = EPISODES.map((e, i) => `
        <button class="archive-item ${{i === activeIdx ? 'active' : ''}}" type="button" onclick="renderEpisode(${{i}}, true)">
          <div>
            <div class="a-title">${{escapeHtml(e.title)}}</div>
            <div class="a-meta">${{e.date}} · 时长 ${{fmt(e.duration_sec || 0)}}</div>
          </div>
          <span>${{i === activeIdx ? '当前' : '▶'}}</span>
        </button>
      `).join('');

      updateMediaSession(ep);
      if (autoPlay) {{
        audio.play().catch(() => {{}});
      }}
    }}

    playBtn.addEventListener('click', () => {{
      if (audio.paused) audio.play().catch(() => {{}});
      else audio.pause();
    }});
    audio.addEventListener('play', () => {{ playBtn.textContent = '⏸'; }});
    audio.addEventListener('pause', () => {{ playBtn.textContent = '▶'; }});
    audio.addEventListener('loadedmetadata', () => {{
      totTime.textContent = fmt(audio.duration);
    }});
    audio.addEventListener('timeupdate', () => {{
      curTime.textContent = fmt(audio.currentTime);
      if (audio.duration) seekBar.value = (audio.currentTime / audio.duration) * 100;
    }});
    seekBar.addEventListener('input', () => {{
      if (audio.duration) audio.currentTime = (seekBar.value / 100) * audio.duration;
    }});
    document.getElementById('back15Btn').addEventListener('click', () => {{
      audio.currentTime = Math.max(0, audio.currentTime - 15);
    }});
    document.getElementById('fwd30Btn').addEventListener('click', () => {{
      audio.currentTime = Math.min(audio.duration || 0, audio.currentTime + 30);
    }});
    speedBtn.addEventListener('click', () => {{
      speedIdx = (speedIdx + 1) % SPEEDS.length;
      audio.playbackRate = SPEEDS[speedIdx];
      speedBtn.textContent = SPEEDS[speedIdx] + 'x';
    }});
    document.getElementById('copyRssBtn').addEventListener('click', async () => {{
      try {{
        await navigator.clipboard.writeText(RSS_URL);
        showToast('RSS 链接已复制，可直接粘贴到 Apple 播客');
      }} catch {{
        showToast('请长按上方蓝色 RSS 链接手动复制');
      }}
    }});

{SHARE_POSTER_JS}
    renderEpisode(0, false);
  </script>
</body>
</html>
"""
    out = SITE_DIR / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page_html, encoding="utf-8")
    print(f"[site] 已生成手机网页播放器: {out}")
    return out


def rebuild_all_site_files(base_url: str = SITE_BASE_URL) -> None:
    resolved_base = (base_url or "").strip().rstrip("/") or SITE_BASE_URL.rstrip("/")
    episodes = load_episodes()
    build_manifest(base_url=resolved_base)
    build_rss_feed(episodes, base_url=resolved_base)
    build_web_player(episodes, base_url=resolved_base)
    # 视频号成片取用页（独立模块）：仅当 data/videos.json 存在时重建，失败绝不影响播客
    try:
        from src.video_site import rebuild_video_site

        rebuild_video_site(base_url=resolved_base)
    except Exception as exc:  # noqa: BLE001
        print(f"[site][warn] 视频号取用页重建失败（不影响播客）：{exc}")
