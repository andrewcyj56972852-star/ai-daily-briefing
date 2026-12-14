"""语音合成（edge-tts）与 Apple Podcasts 合规封面图（1400x1400）生成模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import edge_tts
from mutagen.mp3 import MP3
from PIL import Image, ImageDraw, ImageFont

from src.config import SITE_DIR, TTS_RATE, TTS_VOICE

# 1 帧标准 24kHz 48kbps 单声道静音 MP3（MPEG-2 Layer III, 24ms / 144 bytes）
# 用于段与段之间插入自然呼吸停顿，兼容全平台播客客户端
_SILENT_MP3_FRAME = bytes([0xFF, 0xF3, 0x64, 0xC4]) + bytes(140)


def _silence_bytes(ms: int = 550) -> bytes:
    frames = max(1, int(round(ms / 24.0)))
    return _SILENT_MP3_FRAME * frames


async def _synthesize_segment(
    text: str, voice: str, rate: str, retries: int = 3
) -> bytes:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            chunks: list[bytes] = []
            async for message in communicate.stream():
                if message.get("type") == "audio":
                    chunks.append(message["data"])
            if chunks:
                return b"".join(chunks)
            raise RuntimeError("edge-tts 返回空音频流")
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                await asyncio.sleep(1.5 * attempt)
    raise RuntimeError(f"TTS 分段合成失败: {last_err}")


async def _synthesize_all_async(
    segments: list[str],
    output_mp3: Path,
    voice: str,
    rate: str,
) -> None:
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    pause_short = _silence_bytes(480)
    pause_long = _silence_bytes(720)

    audio_parts: list[bytes] = []
    total = len(segments)
    for idx, seg in enumerate(segments, start=1):
        seg = seg.strip()
        if not seg:
            continue
        print(f"[tts] 正在合成第 {idx}/{total} 段（{len(seg)} 字）...")
        seg_bytes = await _synthesize_segment(seg, voice=voice, rate=rate)
        audio_parts.append(seg_bytes)
        if idx < total:
            audio_parts.append(pause_long if idx == 1 else pause_short)

    output_mp3.write_bytes(b"".join(audio_parts))


def synthesize_podcast_audio(
    segments: list[str],
    output_mp3: Path,
    voice: str = TTS_VOICE,
    rate: str = TTS_RATE,
) -> tuple[int, int]:
    """合成完整 MP3 并返回 (时长秒数, 文件字节数)。"""
    asyncio.run(_synthesize_all_async(segments, output_mp3, voice=voice, rate=rate))
    size_bytes = output_mp3.stat().st_size
    try:
        info = MP3(str(output_mp3)).info
        duration_sec = max(1, int(round(info.length)))
    except Exception:
        # 48kbps 兜底估算
        duration_sec = max(1, int(round(size_bytes / 6000.0)))
    print(
        f"[tts] 音频生成完成: {output_mp3.name} "
        f"({duration_sec // 60}分{duration_sec % 60:02d}秒, {size_bytes / 1024 / 1024:.2f} MB)"
    )
    return duration_sec, size_bytes


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "C:/Windows/Fonts/msyhbd.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def ensure_podcast_cover(cover_path: Path | None = None, force: bool = False) -> Path:
    """生成 1400x1400 Apple Podcasts 合规极简科技风封面图。"""
    target = cover_path or (SITE_DIR / "cover.png")
    if target.exists() and not force:
        ensure_share_thumbnail(target)
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    size = 1400
    img = Image.new("RGB", (size, size), (10, 15, 30))
    draw = ImageDraw.Draw(img)

    # 深空渐变背景（靛蓝 -> 午夜蓝）
    for y in range(size):
        t = y / (size - 1)
        r = int(10 + 18 * t)
        g = int(16 + 24 * t)
        b = int(38 + 44 * (1 - abs(t - 0.5) * 1.6))
        draw.line([(0, y), (size, y)], fill=(r, g, b))

    # 柔和同心雷达波纹（契合“AI 世界趋势观测”与“声音播客”）
    cx, cy = 700, 520
    for idx, radius in enumerate([130, 220, 320, 430, 550]):
        alpha_factor = max(0.12, 0.55 - idx * 0.1)
        col = (
            int(20 + 45 * alpha_factor),
            int(120 + 110 * alpha_factor),
            int(190 + 60 * alpha_factor),
        )
        draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            outline=col,
            width=4 if idx < 2 else 3,
        )

    # 中央音频波形柱
    bar_heights = [55, 110, 185, 250, 175, 290, 210, 145, 95, 165, 235, 130, 70]
    bar_w = 24
    gap = 18
    total_w = len(bar_heights) * bar_w + (len(bar_heights) - 1) * gap
    start_x = cx - total_w // 2
    for i, bh in enumerate(bar_heights):
        x0 = start_x + i * (bar_w + gap)
        y0 = cy - bh // 2
        x1 = x0 + bar_w
        y1 = cy + bh // 2
        ratio = abs(i - len(bar_heights) / 2) / (len(bar_heights) / 2)
        bar_col = (
            int(56 + 60 * ratio),
            int(220 - 40 * ratio),
            255,
        )
        draw.rounded_rectangle([x0, y0, x1, y1], radius=12, fill=bar_col)

    # 底部文字排版（判断是否有中文字体，避免乱码方块）
    font_tag = _load_font(44, bold=True)
    font_title = _load_font(112, bold=True)
    font_sub = _load_font(48, bold=False)

    has_cjk_font = any(
        Path(p).exists()
        for p in (
            "C:/Windows/Fonts/msyhbd.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        )
    )

    tag_text = "AI DAILY BRIEFING"
    main_text = "AI 世界趋势观测" if has_cjk_font else "AI TREND RADAR"
    sub_text = "每天 8 分钟 · 全球前沿 Top 10" if has_cjk_font else "DAILY TOP 10 AUDIO PODCAST"

    def draw_centered(text: str, y_pos: int, font: Any, fill: tuple[int, int, int]) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        draw.text(((size - tw) / 2, y_pos), text, font=font, fill=fill)

    # 顶部小胶囊标签
    draw.rounded_rectangle([460, 120, 940, 195], radius=36, fill=(24, 52, 92), outline=(56, 189, 248), width=3)
    draw_centered(tag_text, 134, font_tag, (125, 211, 252))

    # 主副标题
    draw_centered(main_text, 980, font_title, (248, 250, 252))
    draw_centered(sub_text, 1145, font_sub, (148, 163, 184))

    # 底部装饰微光条
    draw.rounded_rectangle([540, 1260, 860, 1272], radius=6, fill=(56, 189, 248))

    img.save(target, format="PNG", optimize=True)
    print(f"[cover] 已生成播客封面图: {target} (1400x1400)")
    ensure_share_thumbnail(target, force=True)
    return target


SHARE_THUMB_SIZE = 400
SHARE_THUMB_MAX_BYTES = 50 * 1024


def ensure_share_thumbnail(
    cover_path: Path | None = None,
    share_path: Path | None = None,
    force: bool = False,
) -> Path:
    """由 1400x1400 封面生成 400x400 轻量社交分享缩略图 cover-share.jpg（目标 < 50KB）。

    微信 / iMessage / 飞书等抓取 og:image 时对大图容易超时，因此单独输出小体积 JPEG。
    """
    cover = cover_path or (SITE_DIR / "cover.png")
    target = share_path or (cover.parent / "cover-share.jpg")
    if (
        target.exists()
        and not force
        and target.stat().st_mtime >= cover.stat().st_mtime
    ):
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(cover) as src:
        thumb = src.convert("RGB").resize(
            (SHARE_THUMB_SIZE, SHARE_THUMB_SIZE), Image.Resampling.LANCZOS
        )
    # 先按 quality=85 输出；若极端情况下超出体积上限，则逐步降低质量
    for quality in (85, 80, 75, 70, 60):
        thumb.save(target, format="JPEG", quality=quality, optimize=True, progressive=True)
        if target.stat().st_size < SHARE_THUMB_MAX_BYTES:
            break
    print(
        f"[cover] 已生成分享缩略图: {target} "
        f"({SHARE_THUMB_SIZE}x{SHARE_THUMB_SIZE}, {target.stat().st_size} bytes)"
    )
    return target


def ensure_site_qr(base_url: str, qr_path: Path | None = None) -> Path:
    """用 segno 为站点首页生成高对比度二维码 site/qr.png（约 360px，含 quiet zone）。"""
    import segno  # 延迟导入：仅建站时需要

    url = f"{(base_url or '').strip().rstrip('/')}/"
    target = qr_path or (SITE_DIR / "qr.png")
    target.parent.mkdir(parents=True, exist_ok=True)

    qr = segno.make(url, error="m", micro=False)
    border = 4  # 标准 quiet zone：4 个模块
    modules = qr.symbol_size(scale=1, border=border)[0]
    scale = max(4, round(360 / modules))
    qr.save(target, kind="png", scale=scale, border=border, dark="#0b1220", light="#ffffff")
    with Image.open(target) as im:
        w, h = im.size
    print(f"[qr] 已生成站点二维码: {target} ({w}x{h}) -> {url}")
    return target
