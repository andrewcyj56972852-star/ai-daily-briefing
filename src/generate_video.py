"""视频号竖屏（1080×1920, 24fps）渲染引擎：edge-tts 配音 + 词级时间戳字幕 + Ken Burns 配图 + 分段并行编码 + 无损拼接。

字幕不依赖 libass：每条字幕用 Pillow 预渲染为透明 PNG，再用 ffmpeg overlay 按时间精准叠加，
Windows / Linux 中文字形像素级一致，也没有 Windows 路径转义问题。
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from src.config import PODCAST_AUTHOR, TTS_VOICE
from src.video_assets import (
    CARD,
    CYAN,
    INDIGO,
    MUTED,
    SOFT,
    WHITE,
    add_glow,
    category_color,
    draw_grid,
    draw_lines,
    draw_radar,
    draw_radar_icon,
    fit_text,
    load_font,
    pill,
    render_fallback_card,
    text_width,
    vertical_gradient,
    wrap_text,
)
from src.video_script import COLUMN_NAME, SLOGAN, date_labels, spoken_segments

W, H = 1080, 1920
FPS = 24
VIDEO_RATE = os.getenv("VIDEO_TTS_RATE", "+8%")
INTRO_HOLD_SEC = 1.5
TAIL_PAD_SEC = 0.45
MAX_DURATION_SEC = 300

IMG_BOX = (60, 240, 960, 540)  # x, y, w, h
SUB_Y, SUB_H = 1300, 220
SUB_LINE_CHARS = 15
SUB_MIN_SEC, SUB_MAX_SEC = 1.5, 4.0
PROGRESS_Y = 1580


# ---------------------------------------------------------------------------
# FFmpeg
# ---------------------------------------------------------------------------


def resolve_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            "未找到 ffmpeg：请安装系统 ffmpeg（Ubuntu: sudo apt-get install -y ffmpeg）"
            "或 pip install imageio-ffmpeg"
        ) from exc


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 执行失败（{proc.returncode}）：{proc.stderr[-1500:]}")
    return proc


def probe_media(path: Path, ffmpeg: str | None = None) -> dict[str, Any]:
    """读取成片时长 / 分辨率 / 音视频流（优先 ffprobe，否则解析 ffmpeg -i 输出）。"""
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height,sample_rate",
             "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if proc.returncode == 0:
            data = json.loads(proc.stdout or "{}")
            streams = data.get("streams", [])
            v = next((s for s in streams if s.get("codec_type") == "video"), {})
            a = next((s for s in streams if s.get("codec_type") == "audio"), {})
            return {
                "duration_sec": float(data.get("format", {}).get("duration", 0) or 0),
                "width": v.get("width"), "height": v.get("height"), "video_codec": v.get("codec_name"),
                "audio_codec": a.get("codec_name"), "audio_rate": int(a.get("sample_rate") or 0) or None,
            }
    exe = ffmpeg or resolve_ffmpeg()
    proc = subprocess.run([exe, "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    err = proc.stderr
    info: dict[str, Any] = {"duration_sec": 0.0, "width": None, "height": None, "video_codec": None, "audio_codec": None, "audio_rate": None}
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", err)
    if m:
        info["duration_sec"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = re.search(r"Video:\s*(\w+).*?(\d{2,5})x(\d{2,5})", err)
    if m:
        info.update(video_codec=m.group(1), width=int(m.group(2)), height=int(m.group(3)))
    m = re.search(r"Audio:\s*(\w+).*?(\d{4,6}) Hz", err)
    if m:
        info.update(audio_codec=m.group(1), audio_rate=int(m.group(2)))
    return info


# ---------------------------------------------------------------------------
# TTS + 时间戳
# ---------------------------------------------------------------------------


async def _tts_one(text: str, voice: str, rate: str, retries: int = 3) -> tuple[bytes, list[dict[str, Any]]]:
    import edge_tts

    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            try:
                comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, boundary="WordBoundary")
            except TypeError:  # edge-tts < 7 默认即 WordBoundary
                comm = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            audio: list[bytes] = []
            marks: list[dict[str, Any]] = []
            async for msg in comm.stream():
                kind = msg.get("type")
                if kind == "audio":
                    audio.append(msg["data"])
                elif kind in ("WordBoundary", "SentenceBoundary"):
                    marks.append(
                        {"offset": msg["offset"] / 1e7, "duration": msg["duration"] / 1e7, "text": msg.get("text", "")}
                    )
            if audio:
                return b"".join(audio), marks
            raise RuntimeError("edge-tts 返回空音频")
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                await asyncio.sleep(1.5 * attempt)
    raise RuntimeError(f"TTS 合成失败: {last}")


def synthesize_segments(texts: list[str], out_dir: Path, voice: str, rate: str, concurrency: int = 4) -> list[dict[str, Any]]:
    """并发合成每段 MP3，返回 [{mp3, duration, marks, text}]。"""
    from mutagen.mp3 import MP3

    out_dir.mkdir(parents=True, exist_ok=True)

    async def runner() -> list[tuple[bytes, list[dict[str, Any]]]]:
        sem = asyncio.Semaphore(concurrency)

        async def one(t: str):
            async with sem:
                return await _tts_one(t, voice, rate)

        return await asyncio.gather(*(one(t) for t in texts))

    results = asyncio.run(runner())
    out = []
    for idx, (text, (audio, marks)) in enumerate(zip(texts, results)):
        mp3 = out_dir / f"seg_{idx:02d}.mp3"
        mp3.write_bytes(audio)
        try:
            dur = float(MP3(str(mp3)).info.length)
        except Exception:
            dur = len(audio) / 6000.0
        out.append({"mp3": mp3, "duration": dur, "marks": marks, "text": text})
        print(f"[video-tts] 段 {idx:02d}: {len(text)} 字 → {dur:.2f}s（时间戳 {len(marks)} 个）")
    return out


# ---------------------------------------------------------------------------
# 字幕切分与时间轴
# ---------------------------------------------------------------------------

_CLAUSE_RE = re.compile(r"[^，。！？；：、,!?;:]+[，。！？；：、,!?;:]*")
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-+_/%]*|\s+|.")
_STRIP_PUNCT = "，。、；：,;:"
_NO_CUT_BEFORE = set("了的着过地得们吗呢吧啊，。！？、；：,.!?;:")


def _vis(s: str) -> float:
    return sum(0.5 if ord(c) < 128 else 1.0 for c in s)


def split_subtitle_chunks(
    text: str, max_vis: float = 2 * SUB_LINE_CHARS, cuts: set[int] | None = None
) -> list[tuple[int, int]]:
    """把口播文本切为字幕块，返回在原文中的 [start, end) 字符区间；每块视觉宽度 ≤ max_vis。

    优先在标点处断开；超长分句按 TTS 词边界（cuts）均衡切分，避免把一个词拆到两屏。
    """
    spans: list[tuple[int, int]] = []
    for m in _CLAUSE_RE.finditer(text):
        s, e = m.start(), m.end()
        width = _vis(text[s:e].strip())
        if width <= max_vis:
            spans.append((s, e))
            continue
        allowed = sorted(c for c in (cuts or set()) if s < c < e)
        if not allowed and cuts is not None:
            allowed = [t.start() for t in _TOKEN_RE.finditer(text, s, e)
                       if t.start() > s and text[t.start()] not in _NO_CUT_BEFORE]
        if not allowed:  # 无词边界：退化为 token 边界（不拆英文单词）
            allowed = [t.start() for t in _TOKEN_RE.finditer(text, s, e) if t.start() > s]
        parts = int(math.ceil(width / max_vis))
        cur = s
        for k in range(1, parts):
            target = s + (e - s) * k / parts
            options = [c for c in allowed if c > cur and _vis(text[cur:c]) <= max_vis]
            if not options:
                break
            cut = min(options, key=lambda c: abs(c - target))
            spans.append((cur, cut))
            cur = cut
        # 剩余部分若仍超宽，贪心切分
        while _vis(text[cur:e].strip()) > max_vis:
            options = [c for c in allowed if c > cur and _vis(text[cur:c]) <= max_vis]
            cut = max(options) if options else cur + int(max_vis)
            spans.append((cur, cut))
            cur = cut
        spans.append((cur, e))
    # 合并过短的相邻分句（不跨越句号/问号/感叹号）
    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if (
            merged
            and text[merged[-1][0]:merged[-1][1]].strip()[-1:] not in "。！？!?"
            and _vis(text[merged[-1][0]:e].strip()) <= max_vis
            and _vis(text[merged[-1][0]:merged[-1][1]]) < max_vis * 0.55
        ):
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return [(s, e) for s, e in merged if text[s:e].strip()]


def build_time_anchors(text: str, marks: list[dict[str, Any]], duration: float) -> list[tuple[int, float]]:
    """把 TTS 词/句边界映射为 (字符位置, 秒) 锚点；找不到的边界忽略。"""
    anchors: list[tuple[int, float]] = [(0, 0.0)]
    cursor = 0
    for mk in marks:
        word = (mk.get("text") or "").strip()
        if not word:
            continue
        pos = text.find(word, cursor)
        if pos < 0 or pos - cursor > 40:
            continue
        start, end = mk["offset"], mk["offset"] + mk["duration"]
        if start >= anchors[-1][1] and pos >= anchors[-1][0]:
            anchors.append((pos, start))
        if end >= anchors[-1][1]:
            anchors.append((pos + len(word), min(end, duration)))
        cursor = pos + len(word)
    if anchors[-1][0] < len(text):
        anchors.append((len(text), max(duration, anchors[-1][1])))
    return anchors


def _time_at(anchors: list[tuple[int, float]], pos: int) -> float:
    for (p0, t0), (p1, t1) in zip(anchors, anchors[1:]):
        if p0 <= pos <= p1:
            return t0 if p1 == p0 else t0 + (t1 - t0) * (pos - p0) / (p1 - p0)
    return anchors[-1][1]


def build_subtitle_cues(
    text: str, marks: list[dict[str, Any]], duration: float, offset: float = 0.0
) -> list[dict[str, Any]]:
    """生成字幕时间轴 [{start, end, text}]（秒，含段内 offset）。

    有词级时间戳时精确对齐；缺失时按字符占比均匀切分实际音频时长兜底，保证字幕永不为空。
    """
    text = text.strip()
    if not text or duration <= 0:
        return []
    cps = max(2.5, len(text) / duration)
    max_vis = max(8.0, min(2 * SUB_LINE_CHARS, cps * (SUB_MAX_SEC - 0.1)))
    anchors = build_time_anchors(text, marks, duration) if marks else [(0, 0.0), (len(text), duration)]
    if len(anchors) <= 2:
        anchors = [(0, 0.0), (len(text), duration)]
    # 不在「了/的/着」等虚词前断屏
    cuts = {p for p, _ in anchors if p >= len(text) or text[p] not in _NO_CUT_BEFORE}
    spans = split_subtitle_chunks(text, max_vis, cuts=cuts)
    # 时长护栏：单屏超过 4 秒时，在最靠近中点的词边界处再一分为二
    token_cuts = {t.start() for t in _TOKEN_RE.finditer(text)}
    i = 0
    while i < len(spans):
        s, e = spans[i]
        if _time_at(anchors, e) - _time_at(anchors, s) > SUB_MAX_SEC:
            inner = [c for c in (cuts if len(anchors) > 2 else token_cuts) if s + 2 <= c <= e - 2]
            if inner:
                mid = (s + e) / 2
                cut = min(inner, key=lambda c: abs(c - mid))
                spans[i:i + 1] = [(s, cut), (cut, e)]
                continue
        i += 1

    cues: list[dict[str, Any]] = []
    for i, (s, e) in enumerate(spans):
        start = _time_at(anchors, s)
        end = _time_at(anchors, spans[i + 1][0]) if i + 1 < len(spans) else duration
        cues.append({"start": start, "end": end, "text": text[s:e].strip()})

    # 过短字幕与下一条合并（合并后仍 ≤ 4s 且 ≤ 2 行）
    out: list[dict[str, Any]] = []
    for cue in cues:
        if out and (out[-1]["end"] - out[-1]["start"] < SUB_MIN_SEC) and (cue["end"] - out[-1]["start"] <= SUB_MAX_SEC) \
                and _vis(out[-1]["text"] + cue["text"]) <= 2 * SUB_LINE_CHARS                 and out[-1]["text"][-1:] not in "。！？!?":
            out[-1] = {"start": out[-1]["start"], "end": cue["end"], "text": out[-1]["text"] + cue["text"]}
        else:
            out.append(dict(cue))
    if len(out) >= 2 and out[-1]["end"] - out[-1]["start"] < SUB_MIN_SEC * 0.7 \
            and _vis(out[-2]["text"] + out[-1]["text"]) <= 2 * SUB_LINE_CHARS:
        last = out.pop()
        out[-1] = {"start": out[-1]["start"], "end": last["end"], "text": out[-1]["text"] + last["text"]}
    for i, cue in enumerate(out):
        end = out[i + 1]["start"] if i + 1 < len(out) else cue["end"]  # 字幕首尾相接，无闪烁空档
        cue["start"] = round(cue["start"] + offset, 3)
        cue["end"] = round(end + offset, 3)
        cue["display"] = cue["text"].rstrip(_STRIP_PUNCT)
    return out


def balanced_lines(text: str, font: Any, max_width: float) -> list[str]:
    """字幕换行：一行放得下就一行；需要两行时两行等宽均衡，避免末行只剩一两个字。"""
    text = text.strip()
    if text_width(font, text) <= max_width:
        return [text]
    lines = wrap_text(text, font, max_width)
    if len(lines) != 2:
        return lines
    toks = [t.start() for t in _TOKEN_RE.finditer(text) if t.start() > 0 and text[t.start()] not in _NO_CUT_BEFORE]
    best = None
    for c in toks:
        a, b = text[:c].rstrip(), text[c:].lstrip()
        wa, wb = text_width(font, a), text_width(font, b)
        if wa <= max_width and wb <= max_width:
            score = abs(wa - wb)
            if best is None or score < best[0]:
                best = (score, [a, b])
    return best[1] if best else lines


def render_subtitle_png(text: str, out_path: Path, size: tuple[int, int] = (W, SUB_H)) -> Path:
    """透明背景 + 圆角半透明深色底 + 亮白粗体字幕（≤ 2 行，每行 ≤ 15 汉字宽）。"""
    w, h = size
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    font_size = 58
    while True:
        font = load_font(font_size, True)
        lines = balanced_lines(text, font, font_size * SUB_LINE_CHARS + 4)
        if len(lines) <= 2 or font_size <= 40:
            lines = lines[:2]
            break
        font_size -= 4
    line_h = int(font_size * 1.32)
    box_w = int(max(text_width(font, ln) for ln in lines)) + 80
    box_h = line_h * len(lines) + 40
    x0, y0 = (w - box_w) // 2, (h - box_h) // 2
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((x0, y0, x0 + box_w, y0 + box_h), radius=28, fill=(2, 6, 23, 178), outline=(34, 211, 238, 90), width=2)
    y = y0 + 20
    for ln in lines:
        lx = (w - text_width(font, ln)) / 2
        d.text((lx, y), ln, font=font, fill=(255, 255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0, 200))
        y += line_h
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return out_path


# ---------------------------------------------------------------------------
# 帧底图
# ---------------------------------------------------------------------------


def _frame_background() -> Image.Image:
    img = vertical_gradient((W, H), (12, 22, 58), (3, 6, 20)).convert("RGBA")
    add_glow(img, (980, 300), 360, (37, 99, 235), 90)
    add_glow(img, (80, 1100), 320, (8, 145, 178), 60)
    draw_grid(img, step=72, alpha=12)
    draw_radar(img, (930, 1060), 200, alpha=30)
    return img


def render_frame_base(
    date_str: str, chapter: str, progress: int, total: int, badge: str, badge_color: tuple[int, int, int],
    number: str, title: str, subline: str, footnote: str, out_path: Path,
) -> Path:
    """渲染一段画面的静态底图（顶部栏目条 + 配图视窗占位 + 标题要点区 + 进度条）。"""
    img = _frame_background()
    d = ImageDraw.Draw(img)
    labels = date_labels(date_str)

    # 顶部固定栏目条 y=70..190
    bar = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(bar).rounded_rectangle((36, 70, W - 36, 190), radius=60, fill=(15, 23, 52, 215), outline=(*CYAN, 120), width=2)
    img.alpha_composite(bar)
    d = ImageDraw.Draw(img)
    draw_radar_icon(d, 60, 100, 60)
    d.text((136, 108), f"{COLUMN_NAME} · {PODCAST_AUTHOR}", font=load_font(34, True), fill=WHITE)
    pf = load_font(30, True)
    box = pill(d, (W - 60, 104), chapter, pf, fill=(30, 41, 82), color=CYAN, pad=(20, 9), anchor_right=True, outline=CYAN)
    pill(d, (box[0] - 14, 104), labels["cn"], pf, fill=CYAN, color=(6, 12, 32), pad=(20, 9), anchor_right=True)

    # 配图视窗占位（视频中会被 Ken Burns 画面覆盖）
    x, y, w, h = IMG_BOX
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle((x - 6, y - 6, x + w + 6, y + h + 6), radius=34, fill=(*CYAN, 60))
    img.alpha_composite(glow)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((x, y, x + w, y + h), radius=28, fill=CARD)

    # 标题与要点区 y=820..1240
    ty = 830
    b = pill(d, (60, ty), badge, load_font(36, True), fill=badge_color, color=(6, 12, 32), pad=(24, 10))
    d.text((b[2] + 24, ty + 4), number, font=load_font(46, True), fill=CYAN)
    tfont, tlines = fit_text(title, W - 120, 2, 72, 50)
    yy = draw_lines(d, tlines, tfont, 60, ty + 96, WHITE, 1.2)
    if subline:
        sfont = load_font(34, False)
        sub_lines = wrap_text(subline, sfont, W - 150, 2)
        if yy + 10 + len(sub_lines) * 44 > 1200:
            sub_lines = wrap_text(subline, sfont, W - 150, 1)
        yy = draw_lines(d, sub_lines, sfont, 60, yy + 10, (186, 230, 253), 1.3)
    if footnote:
        d.text((60, min(yy + 8, 1206)), footnote, font=load_font(28, False), fill=MUTED)

    # 底部轻量进度条 y=1580
    seg_w = (W - 120 - 9 * 12) / max(1, total)
    for i in range(total):
        sx = 60 + i * (seg_w + 12)
        color = CYAN if i < progress else (51, 65, 85)
        d.rounded_rectangle((sx, PROGRESS_Y, sx + seg_w, PROGRESS_Y + 12), radius=6, fill=color)
    d.text((60, PROGRESS_Y + 28), SLOGAN, font=load_font(26, False), fill=(100, 116, 139))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path)
    return out_path


def render_window_mask(base_png: Path, out_path: Path, radius: int = 28) -> Path:
    """配图视窗圆角遮罩：取底图对应区域，内部透明，四角与边框保留底图像素 + 青色描边。"""
    x, y, w, h = IMG_BOX
    region = Image.open(base_png).convert("RGBA").crop((x, y, x + w, y + h))
    alpha = Image.new("L", (w, h), 255)
    ImageDraw.Draw(alpha).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=0)
    region.putalpha(alpha)
    ImageDraw.Draw(region).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, outline=(*CYAN, 170), width=3)
    region.save(out_path)
    return out_path


# ---------------------------------------------------------------------------
# 分段编码
# ---------------------------------------------------------------------------


def _frames(sec: float) -> int:
    return max(1, int(math.ceil(sec * FPS)))


def encode_segment(
    ffmpeg: str, out_mp4: Path, duration: float, base_png: Path, audio: Path | None,
    visual: Path | None = None, mask: Path | None = None, cues: list[dict[str, Any]] | None = None,
) -> Path:
    """编码单段统一规格中间片段（1080×1920, 24fps, yuv420p, H.264 + AAC 44.1kHz 立体声）。"""
    nframes = _frames(duration)
    dur = nframes / FPS
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
           "-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(base_png)]
    filters: list[str] = []
    last = "[0:v]"
    idx = 1
    if visual is not None:
        cmd += ["-i", str(visual)]
        filters.append(
            f"[{idx}:v]scale=2880:1620:force_original_aspect_ratio=increase,crop=2880:1620,setsar=1,"
            f"zoompan=z='1+0.08*on/{nframes}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={nframes}:s=960x540:fps={FPS}[kb]"
        )
        filters.append(f"{last}[kb]overlay={IMG_BOX[0]}:{IMG_BOX[1]}:eof_action=repeat[v{idx}]")
        last = f"[v{idx}]"
        idx += 1
        if mask is not None:
            cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(mask)]
            filters.append(f"{last}[{idx}:v]overlay={IMG_BOX[0]}:{IMG_BOX[1]}[v{idx}]")
            last = f"[v{idx}]"
            idx += 1
    for cue in cues or []:
        s, e = max(0.0, cue["start"]), min(dur, cue["end"])
        if e - s <= 0.02:
            continue
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{e - s + 0.1:.3f}", "-i", str(cue["png"])]
        filters.append(f"[{idx}:v]setpts=PTS-STARTPTS+{s:.3f}/TB[s{idx}]")
        filters.append(
            f"{last}[s{idx}]overlay=0:{SUB_Y}:eof_action=pass:enable='between(t,{s:.3f},{e:.3f})'[v{idx}]"
        )
        last = f"[v{idx}]"
        idx += 1
    filters.append(f"{last}format=yuv420p[vout]")
    if audio is not None:
        cmd += ["-i", str(audio)]
        filters.append(f"[{idx}:a]aresample=44100,aformat=sample_rates=44100:channel_layouts=stereo,apad,atrim=0:{dur:.3f}[aout]")
    else:
        cmd += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
        filters.append(f"[{idx}:a]atrim=0:{dur:.3f}[aout]")
    cmd += [
        "-filter_complex", ";".join(filters), "-map", "[vout]", "-map", "[aout]",
        "-frames:v", str(nframes), "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", "-t", f"{dur:.3f}",
        str(out_mp4),
    ]
    _run(cmd)
    return out_mp4


def concat_segments(ffmpeg: str, segments: list[Path], out_mp4: Path) -> Path:
    list_file = out_mp4.with_suffix(".concat.txt")
    lines = []
    for seg in segments:
        p = seg.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{p}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(list_file),
          "-c", "copy", "-movflags", "+faststart", str(out_mp4)])
    list_file.unlink(missing_ok=True)
    return out_mp4


# ---------------------------------------------------------------------------
# 总装
# ---------------------------------------------------------------------------


def render_video(
    script: dict[str, Any],
    visuals: dict[int, dict[str, Any]],
    cover_9x16: Path,
    out_mp4: Path,
    work_dir: Path,
    voice: str = TTS_VOICE,
    rate: str = VIDEO_RATE,
    max_workers: int | None = None,
) -> dict[str, Any]:
    """完整渲染：TTS → 字幕 → 每段帧图 → 并行编码 → 无损拼接 → 校验。返回渲染统计。"""
    ffmpeg = resolve_ffmpeg()
    work_dir.mkdir(parents=True, exist_ok=True)
    date_str = script["date"]
    segs = spoken_segments(script)
    total_items = len(script["items"])

    print(f"[video] 使用 ffmpeg: {ffmpeg}")
    print(f"[video] 合成配音 {len(segs)} 段（{voice} {rate}）...")
    tts = synthesize_segments([s["text"] for s in segs], work_dir / "audio", voice, rate)
    est_total = INTRO_HOLD_SEC + sum(t["duration"] + TAIL_PAD_SEC for t in tts)
    print(f"[video] 配音总时长约 {est_total:.1f}s")
    if est_total > MAX_DURATION_SEC:
        print(f"[video][warn] 预计成片 {est_total:.1f}s 超过 {MAX_DURATION_SEC}s，请收紧脚本字数护栏！")

    labels = date_labels(date_str)
    jobs: list[dict[str, Any]] = [
        {"name": "00_cover", "duration": INTRO_HOLD_SEC, "base": cover_9x16, "audio": None}
    ]
    all_cues = 0
    for i, (seg, t) in enumerate(zip(segs, tts)):
        name = f"{i + 1:02d}_{seg['kind']}"
        seg_dir = work_dir / name
        seg_dir.mkdir(parents=True, exist_ok=True)
        duration = t["duration"] + TAIL_PAD_SEC
        if seg["kind"] == "item":
            it = seg["item"]
            rank = int(it["rank"])
            base = render_frame_base(
                date_str, f"{rank:02d} / {total_items}", rank, total_items,
                it.get("category") or "AI 前沿", category_color(it.get("category", "")), f"NO.{rank:02d}",
                it.get("title_zh", ""), it.get("one_liner") or "", f"来源：{it.get('source') or '网络'}",
                seg_dir / "base.png",
            )
            vis = visuals.get(rank)
            visual = Path(vis["path"]) if vis else render_fallback_card(it, seg_dir / "card.png")
        elif seg["kind"] == "intro":
            base = render_frame_base(
                date_str, f"TOP {total_items}", 0, total_items, "今日看点", CYAN, labels["dot"],
                script.get("cover_headline", "").replace("\n", ""), SLOGAN, f"作者：{PODCAST_AUTHOR}",
                seg_dir / "base.png",
            )
            visual = render_fallback_card(
                {"category": "今日速览", "title_zh": script.get("cover_headline", "").replace("\n", ""),
                 "title_en": " · ".join(x["title_zh"] for x in script["items"][:3]), "source": f"{labels['cn']} · {PODCAST_AUTHOR}"},
                seg_dir / "card.png", tag=labels["cn"],
            )
        else:
            base = render_frame_base(
                date_str, "END", total_items, total_items, "明天见", INDIGO, f"关注 {PODCAST_AUTHOR}",
                f"关注 {PODCAST_AUTHOR}，每天早上准时更新", SLOGAN, COLUMN_NAME, seg_dir / "base.png",
            )
            visual = render_fallback_card(
                {"category": "每日更新", "title_zh": f"关注 {PODCAST_AUTHOR}\n每天掌握 AI 最前沿",
                 "title_en": "AI World Trend Watch · Daily Top 10", "source": COLUMN_NAME},
                seg_dir / "card.png", tag="See you tomorrow",
            )
        mask = render_window_mask(base, seg_dir / "mask.png")
        cues = build_subtitle_cues(seg["text"], t["marks"], t["duration"])
        for k, cue in enumerate(cues):
            cue["png"] = render_subtitle_png(cue["display"], seg_dir / f"sub_{k:02d}.png")
        all_cues += len(cues)
        (seg_dir / "cues.json").write_text(
            json.dumps([{k: v for k, v in c.items() if k != "png"} for c in cues], ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        jobs.append({"name": name, "duration": duration, "base": base, "audio": t["mp3"], "visual": visual,
                     "mask": mask, "cues": cues})

    workers = max_workers or min(4, os.cpu_count() or 2)
    print(f"[video] 并行编码 {len(jobs)} 段（{workers} 线程）...")

    def run_job(job: dict[str, Any]) -> Path:
        out = work_dir / f"{job['name']}.mp4"
        encode_segment(ffmpeg, out, job["duration"], Path(job["base"]), job.get("audio"),
                       job.get("visual"), job.get("mask"), job.get("cues"))
        print(f"[video] 段 {job['name']} 编码完成（{job['duration']:.2f}s）")
        return out

    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = list(pool.map(run_job, jobs))

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    concat_segments(ffmpeg, parts, out_mp4)
    info = probe_media(out_mp4, ffmpeg)
    info["size_bytes"] = out_mp4.stat().st_size
    info["subtitle_cues"] = all_cues
    info["segments"] = len(jobs)
    dur = info["duration_sec"]
    print(
        f"[video] 成片: {out_mp4.name} | {info.get('width')}x{info.get('height')} | "
        f"{int(dur) // 60}分{int(dur) % 60:02d}秒 | {info['size_bytes'] / 1024 / 1024:.1f} MB"
    )
    if dur > MAX_DURATION_SEC:
        print(f"[video][warn] 成片时长 {dur:.1f}s 超过视频号 5 分钟目标上限！")
    return info
