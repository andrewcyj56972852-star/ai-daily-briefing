"""视频号素材：新闻原文配图抓取、深空科技风兜底视觉卡、固定栏目封面（3:4 / 9:16）。

全部使用 Pillow 绘制，Windows（微软雅黑/黑体）与 Ubuntu（fonts-noto-cjk）均可正确显示中文。
抓图失败（403/超时/无图/纯文本站）一律温和降级为兜底卡片，绝不阻断主流程。
"""

from __future__ import annotations

import glob
import io
import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from src.config import BROWSER_HEADERS, PODCAST_AUTHOR
from src.video_script import COLUMN_NAME, SLOGAN, date_labels

# ---------------------------------------------------------------------------
# 配色
# ---------------------------------------------------------------------------

BG_TOP = (12, 22, 58)
BG_BOTTOM = (4, 8, 24)
CYAN = (34, 211, 238)
INDIGO = (129, 140, 248)
WHITE = (255, 255, 255)
SOFT = (203, 213, 225)
MUTED = (148, 163, 184)
CARD = (15, 23, 52)

CATEGORY_COLORS = {
    "大模型": (56, 189, 248),
    "开源生态": (52, 211, 153),
    "AI Agent": (167, 139, 250),
    "前沿论文": (251, 191, 36),
    "算力硬件": (248, 113, 113),
    "行业动态": (244, 114, 182),
}


def category_color(category: str) -> tuple[int, int, int]:
    for key, color in CATEGORY_COLORS.items():
        if key.lower() in (category or "").lower():
            return color
    return CYAN


# ---------------------------------------------------------------------------
# 字体（Windows + Linux，glob 兜底，防止方块乱码）
# ---------------------------------------------------------------------------

_WIN_BOLD = ["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc"]
_WIN_REG = ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"]
_LINUX_BOLD = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
]
_LINUX_REG = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
]


def font_candidates(bold: bool) -> list[str]:
    paths = (_WIN_BOLD + _LINUX_BOLD) if bold else (_WIN_REG + _LINUX_REG)
    weight = "Bold" if bold else "Regular"
    globbed = sorted(glob.glob(f"/usr/share/fonts/**/NotoSansCJK*{weight}*", recursive=True))
    globbed += sorted(glob.glob("/usr/share/fonts/**/NotoSansCJK*", recursive=True))
    globbed += sorted(glob.glob("/usr/share/fonts/**/*wqy*", recursive=True))
    return list(dict.fromkeys(paths + globbed))


@lru_cache(maxsize=64)
def load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for fp in font_candidates(bold):
        if not Path(fp).exists():
            continue
        # Noto CJK 合集 index 2 = 简体中文（SC）字形
        indexes = (2, 0) if "NotoSansCJK" in fp and fp.endswith(".ttc") else (0,)
        for index in indexes:
            try:
                return ImageFont.truetype(fp, size=size, index=index)
            except Exception:
                continue
    print("[video-assets][warn] 未找到中文字体，可能出现方块乱码（Linux 请安装 fonts-noto-cjk）")
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


# ---------------------------------------------------------------------------
# 绘图工具
# ---------------------------------------------------------------------------


def text_width(font: Any, text: str) -> float:
    return font.getlength(text) if hasattr(font, "getlength") else len(text) * getattr(font, "size", 10)


_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-+_/%]*|\s+|.")
_NO_LINE_START = set("，。！？、；：,.!?;:）)】」』”’%")


def wrap_text(text: str, font: Any, max_width: float, max_lines: int | None = None) -> list[str]:
    """中英混排自动换行：英文单词不拆开，行首避头标点；超出 max_lines 时末行加省略号。"""
    lines: list[str] = []
    for para in str(text or "").split("\n"):
        cur = ""
        for tok in _TOKEN_RE.findall(para):
            if not cur and tok.isspace():
                continue
            if text_width(font, cur + tok) <= max_width or not cur or tok in _NO_LINE_START:
                if not cur and text_width(font, tok) > max_width:
                    # 超长英文 token：逐字符拆开
                    for ch in tok:
                        if cur and text_width(font, cur + ch) > max_width:
                            lines.append(cur)
                            cur = ""
                        cur += ch
                    continue
                cur += tok
            else:
                lines.append(cur.rstrip())
                cur = "" if tok.isspace() else tok
        if cur.strip():
            lines.append(cur.rstrip())
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and text_width(font, last + "…") > max_width:
            last = last[:-1]
        lines[-1] = last + "…"
    return lines


def fit_text(
    text: str, max_width: float, max_lines: int, start_size: int, min_size: int, bold: bool = True
) -> tuple[Any, list[str]]:
    """从 start_size 逐步缩小字号，直到文字在 max_lines 行内完整放下。"""
    size = start_size
    while size > min_size:
        font = load_font(size, bold)
        lines = wrap_text(text, font, max_width)
        if len(lines) <= max_lines:
            return font, lines
        size -= 4
    font = load_font(min_size, bold)
    return font, wrap_text(text, font, max_width, max_lines)


def vertical_gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    w, h = size
    mask = Image.linear_gradient("L").resize((w, h))
    return Image.composite(Image.new("RGB", (w, h), bottom), Image.new("RGB", (w, h), top), mask)


def add_glow(img: Image.Image, center: tuple[int, int], radius: int, color: tuple[int, int, int], alpha: int = 90) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = center
    d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(*color, alpha))
    layer = layer.filter(ImageFilter.GaussianBlur(radius // 2))
    _merge(img, layer)


def draw_grid(img: Image.Image, step: int = 60, alpha: int = 16, box: tuple[int, int, int, int] | None = None) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    x0, y0, x1, y1 = box or (0, 0, img.width, img.height)
    for x in range(x0, x1 + 1, step):
        d.line((x, y0, x, y1), fill=(148, 197, 255, alpha), width=1)
    for y in range(y0, y1 + 1, step):
        d.line((x0, y, x1, y), fill=(148, 197, 255, alpha), width=1)
    _merge(img, layer)


def draw_radar(img: Image.Image, center: tuple[int, int], radius: int, alpha: int = 60) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = center
    for i in range(1, 5):
        r = radius * i // 4
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(*CYAN, alpha), width=2)
    d.line((cx - radius, cy, cx + radius, cy), fill=(*CYAN, alpha // 2), width=1)
    d.line((cx, cy - radius, cx, cy + radius), fill=(*CYAN, alpha // 2), width=1)
    d.pieslice((cx - radius, cy - radius, cx + radius, cy + radius), 300, 345, fill=(*CYAN, alpha // 2))
    for dx, dy in ((0.42, -0.31), (-0.28, 0.5), (0.6, 0.18)):
        px, py = int(cx + dx * radius), int(cy + dy * radius)
        d.ellipse((px - 6, py - 6, px + 6, py + 6), fill=(*CYAN, min(255, alpha * 3)))
    _merge(img, layer)


def draw_radar_icon(d: ImageDraw.ImageDraw, x: int, y: int, size: int) -> None:
    """小雷达 Logo（栏目标识）。"""
    r = size // 2
    cx, cy = x + r, y + r
    d.ellipse((x, y, x + size, y + size), fill=(8, 47, 73), outline=CYAN, width=max(2, size // 16))
    rr = int(r * 0.55)
    d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=CYAN, width=max(1, size // 24))
    d.pieslice((x + 3, y + 3, x + size - 3, y + size - 3), 290, 340, fill=CYAN)
    dot = max(3, size // 10)
    d.ellipse((cx - dot, cy - dot, cx + dot, cy + dot), fill=WHITE)


def _merge(img: Image.Image, layer: Image.Image) -> None:
    if img.mode == "RGBA":
        img.alpha_composite(layer)
    else:
        img.paste(Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB"))


def pill(
    d: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: Any,
    fill: tuple[int, ...],
    color: tuple[int, ...] = WHITE,
    pad: tuple[int, int] = (22, 10),
    anchor_right: bool = False,
    outline: tuple[int, ...] | None = None,
) -> tuple[int, int, int, int]:
    """绘制圆角胶囊标签，返回其外框。"""
    tw = int(text_width(font, text))
    asc, desc = font.getmetrics() if hasattr(font, "getmetrics") else (font.size, 0)
    th = asc + desc
    w, h = tw + pad[0] * 2, th + pad[1] * 2
    x, y = xy
    if anchor_right:
        x -= w
    d.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=fill, outline=outline, width=2 if outline else 0)
    d.text((x + pad[0], y + pad[1]), text, font=font, fill=color)
    return x, y, x + w, y + h


def draw_lines(
    d: ImageDraw.ImageDraw, lines: list[str], font: Any, x: int, y: int, fill: tuple[int, ...], spacing: float = 1.25,
    center_width: int | None = None,
) -> int:
    """逐行绘制，返回下一行起始 y。"""
    line_h = int(getattr(font, "size", 20) * spacing)
    for line in lines:
        lx = x
        if center_width is not None:
            lx = x + int((center_width - text_width(font, line)) / 2)
        d.text((lx, y), line, font=font, fill=fill)
        y += line_h
    return y


# ---------------------------------------------------------------------------
# 原文配图抓取
# ---------------------------------------------------------------------------

_SKIP_IMG = re.compile(r"(logo|icon|avatar|sprite|favicon|badge|pixel|spacer|emoji|gravatar|button)", re.I)
META_KEYS = ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src")


class _ImageMetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.link_image: str = ""
        self.imgs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "").strip() for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key in META_KEYS and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"]
        elif tag == "link" and "image_src" in a.get("rel", "").lower() and a.get("href"):
            self.link_image = self.link_image or a["href"]
        elif tag == "img" and len(self.imgs) < 8:
            src = a.get("src") or a.get("data-src") or a.get("data-original") or ""
            if not src and a.get("srcset"):
                src = a["srcset"].split(",")[0].strip().split(" ")[0]
            if not src or src.startswith("data:") or src.lower().endswith(".svg"):
                return
            if _SKIP_IMG.search(src) or _SKIP_IMG.search(a.get("alt", "")) or _SKIP_IMG.search(a.get("class", "")):
                return
            for dim in ("width", "height"):
                if a.get(dim, "").isdigit() and int(a[dim]) < 120:
                    return
            self.imgs.append(src)


def extract_image_urls(html_text: str, base_url: str) -> list[str]:
    """按优先级提取候选配图 URL（og:image > twitter:image > image_src > 正文首图），相对路径补全为绝对路径。"""
    parser = _ImageMetaParser()
    try:
        parser.feed(html_text or "")
    except Exception:
        pass
    ordered = [parser.meta[k] for k in META_KEYS if k in parser.meta]
    if parser.link_image:
        ordered.append(parser.link_image)
    ordered += parser.imgs[:3]
    out: list[str] = []
    for raw in ordered:
        absolute = urljoin(base_url, raw.replace("&amp;", "&"))
        if absolute.startswith(("http://", "https://")) and absolute not in out:
            out.append(absolute)
    return out


def validate_image(img: Image.Image, min_w: int = 360, min_h: int = 200, ratio: tuple[float, float] = (0.4, 3.2)) -> bool:
    w, h = img.size
    if w < min_w or h < min_h:
        return False
    return ratio[0] <= w / h <= ratio[1]


def load_valid_image(data: bytes) -> Image.Image | None:
    """确认为 Pillow 可打开、尺寸与宽高比合规的图片；否则返回 None。"""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return None
    if getattr(img, "is_animated", False):
        img.seek(0)
    if not validate_image(img):
        return None
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


_HTML_HEADERS = {**BROWSER_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"}
_IMG_HEADERS = {**BROWSER_HEADERS, "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8"}
MAX_IMAGE_BYTES = 12 * 1024 * 1024


def fetch_news_image(url: str, timeout: float = 9.0) -> tuple[Image.Image | None, str]:
    """抓取单条新闻页面配图，返回 (图片, 图片 URL 或失败原因)。永不抛异常。"""
    if not url or not url.startswith(("http://", "https://")):
        return None, "无效链接"
    try:
        resp = requests.get(url, headers=_HTML_HEADERS, timeout=timeout)
        if resp.status_code >= 400:
            return None, f"页面 HTTP {resp.status_code}"
        ctype = resp.headers.get("Content-Type", "")
        if ctype.startswith("image/"):
            img = load_valid_image(resp.content)
            return (img, url) if img else (None, "图片不合规")
        candidates = extract_image_urls(resp.text[:600_000], resp.url or url)
    except Exception as exc:  # noqa: BLE001
        return None, f"页面抓取失败 {type(exc).__name__}"
    if not candidates:
        return None, "页面无配图"
    for img_url in candidates[:4]:
        try:
            r = requests.get(img_url, headers={**_IMG_HEADERS, "Referer": url}, timeout=timeout, stream=True)
            if r.status_code >= 400:
                continue
            data = r.raw.read(MAX_IMAGE_BYTES + 1, decode_content=True)
            if len(data) > MAX_IMAGE_BYTES:
                continue
            img = load_valid_image(data)
            if img is not None:
                return img, img_url
        except Exception:  # noqa: BLE001
            continue
    return None, "配图下载失败或不合规"


def crop_16x9(img: Image.Image, size: tuple[int, int] = (1080, 608)) -> Image.Image:
    """按 16:9 居中裁切并放大到 1080×608（供 Ken Burns 推进动效使用）。"""
    return ImageOps.fit(img.convert("RGB"), size, method=Image.LANCZOS, centering=(0.5, 0.42))


def prepare_item_visuals(
    items: list[dict[str, Any]], out_dir: Path, fetch: bool = True, max_workers: int = 6
) -> tuple[dict[int, dict[str, Any]], dict[str, int]]:
    """为每条新闻准备配图：抓到真图 → 1080×608；否则 → 960×540 兜底视觉卡。返回 (rank→信息, 统计)。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[int, tuple[Image.Image | None, str]] = {}
    if fetch:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {int(it["rank"]): pool.submit(fetch_news_image, it.get("url", "")) for it in items}
            for rank, fut in futures.items():
                try:
                    results[rank] = fut.result()
                except Exception as exc:  # noqa: BLE001
                    results[rank] = (None, f"异常 {type(exc).__name__}")
    visuals: dict[int, dict[str, Any]] = {}
    stats = {"web": 0, "fallback": 0}
    for it in items:
        rank = int(it["rank"])
        img, info = results.get(rank, (None, "未抓取"))
        if img is not None:
            path = out_dir / f"item_{rank:02d}_web.jpg"
            crop_16x9(img).save(path, quality=92)
            visuals[rank] = {"path": str(path), "kind": "web", "image_url": info}
            stats["web"] += 1
            print(f"[video-assets] #{rank:02d} 抓到原文配图 {img.size[0]}x{img.size[1]}")
        else:
            path = out_dir / f"item_{rank:02d}_card.png"
            render_fallback_card(it, path)
            visuals[rank] = {"path": str(path), "kind": "fallback", "reason": info}
            stats["fallback"] += 1
            print(f"[video-assets] #{rank:02d} 使用兜底视觉卡（{info}）")
    return visuals, stats


# ---------------------------------------------------------------------------
# 兜底视觉卡片 960×540
# ---------------------------------------------------------------------------


def render_fallback_card(
    item: dict[str, Any], out_path: Path, size: tuple[int, int] = (960, 540), tag: str | None = None
) -> Path:
    w, h = size
    color = category_color(item.get("category", ""))
    img = vertical_gradient(size, (20, 32, 86), (6, 10, 30)).convert("RGBA")
    add_glow(img, (int(w * 0.85), int(h * 0.2)), 260, color, 70)
    add_glow(img, (int(w * 0.1), int(h * 0.95)), 220, INDIGO, 60)
    draw_grid(img, step=48, alpha=18)
    draw_radar(img, (w - 150, h - 215), 150, alpha=55)
    d = ImageDraw.Draw(img)

    badge_font = load_font(34, True)
    box = pill(d, (48, 44), item.get("category") or "AI 前沿", badge_font, fill=(*color, 255), color=(8, 12, 30))
    rank_font = load_font(34, True)
    tag = tag if tag is not None else f"TOP {int(item.get('rank', 0)):02d}"
    d.text((box[2] + 22, 50), tag, font=rank_font, fill=(*SOFT, 255))

    title_font, lines = fit_text(item.get("title_zh", ""), w - 110, 3, 62, 40)
    y = 150
    for line in lines:
        d.rectangle((48, y + 8, 56, y + int(title_font.size * 1.05)), fill=(*CYAN, 255))
        d.text((74, y), line, font=title_font, fill=(*WHITE, 255))
        y += int(title_font.size * 1.3)

    en = item.get("title_en") or item.get("one_liner") or ""
    if en:
        en_font = load_font(24, False)
        y = draw_lines(d, wrap_text(en, en_font, w - 140, 2), en_font, 74, y + 10, (*MUTED, 255), 1.3)

    src_font = load_font(24, False)
    d.text((48, h - 62), f"来源 · {item.get('source') or '网络'}", font=src_font, fill=(*SOFT, 255))
    brand = f"{COLUMN_NAME}"
    d.text((w - 48 - int(text_width(src_font, brand)), h - 62), brand, font=src_font, fill=(*CYAN, 255))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path)
    return out_path


def render_intro_toc_card(
    items: list[dict[str, Any]], date_str: str, out_path: Path, size: tuple[int, int] = (960, 540)
) -> Path:
    """开场口播配图卡（960×540）：双栏完整列出今日 01–10 全部 10 条目录，强化第一屏速览与收藏。"""
    w, h = size
    labels = date_labels(date_str)
    img = vertical_gradient(size, (18, 30, 80), (6, 10, 30)).convert("RGBA")
    add_glow(img, (int(w * 0.85), int(h * 0.15)), 240, CYAN, 55)
    add_glow(img, (int(w * 0.12), int(h * 0.9)), 200, INDIGO, 50)
    draw_grid(img, step=48, alpha=16)
    d = ImageDraw.Draw(img)

    # 顶部标题条
    b = pill(d, (28, 22), f"今日 Top {len(items)} 目录", load_font(26, True), fill=(*CYAN, 255), color=(6, 12, 32), pad=(18, 7))
    d.text((b[2] + 18, 28), f"{labels['cn']} · {labels['weekday']}", font=load_font(24, True), fill=(*WHITE, 255))
    right_txt = f"{COLUMN_NAME}"
    rf = load_font(22, False)
    d.text((w - 28 - int(text_width(rf, right_txt)), 30), right_txt, font=rf, fill=(*SOFT, 255))

    # 双栏 5×2 目录（左 01–05，右 06–10）
    rows = items[:10]
    col_w = (w - 28 * 2 - 18) // 2
    row_h = 74
    gap = 12
    start_y = 84
    num_font = load_font(22, True)
    for idx, it in enumerate(rows):
        col = 0 if idx < 5 else 1
        row = idx if idx < 5 else idx - 5
        rx = 28 + col * (col_w + 18)
        ry = start_y + row * (row_h + gap)
        color = category_color(it.get("category", ""))
        d.rounded_rectangle((rx, ry, rx + col_w, ry + row_h), radius=16, fill=(*CARD, 235), outline=(*color, 210), width=2)
        d.rounded_rectangle((rx + 10, ry + 16, rx + 54, ry + row_h - 16), radius=10, fill=(*color, 255))
        num = f"{int(it.get('rank', idx + 1)):02d}"
        d.text((rx + 32, ry + row_h // 2), num, font=num_font, fill=(6, 12, 32), anchor="mm")
        title_txt = str(it.get("title_zh") or "").strip()
        tf, lines = fit_text(title_txt, col_w - 76, 2, 24, 18, bold=True)
        line_h = int(tf.size * 1.2)
        ty = ry + (row_h - line_h * len(lines)) // 2
        for ln in lines:
            d.text((rx + 64, ty), ln, font=tf, fill=(*WHITE, 255))
            ty += line_h

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path)
    return out_path


# ---------------------------------------------------------------------------
# 固定栏目封面：3:4（1080×1440）与 9:16（1080×1920）
# ---------------------------------------------------------------------------


def _draw_cover_content(img: Image.Image, episode: dict[str, Any], script: dict[str, Any], y0: int) -> None:
    """在 [y0, y0+1420] 区域内绘制封面与视频第一页核心内容：顶部主题 + 完整 01–10 全部 10 条速览目录。"""
    d = ImageDraw.Draw(img)
    labels = date_labels(episode["date"])
    W = img.width
    pad = 52

    # 顶栏：左侧栏目标识 + 右侧醒目日期胶囊（紧凑单行，为 10 条完整目录腾出充足版面）
    draw_radar_icon(d, pad, y0 + 28, 52)
    d.text((pad + 68, y0 + 36), f"{COLUMN_NAME} · {PODCAST_AUTHOR}", font=load_font(32, True), fill=WHITE)
    date_font = load_font(34, True)
    dbox = pill(d, (W - pad, y0 + 24), labels["cn"], date_font, fill=CYAN, color=(6, 12, 32), pad=(22, 8), anchor_right=True)
    sub_date = f"{labels['dot']} · {labels['weekday']}"
    sd_font = load_font(24, False)
    d.text((dbox[0] - 16 - int(text_width(sd_font, sub_date)), y0 + 40), sub_date, font=sd_font, fill=SOFT)

    # Slogan 导语条
    sy = y0 + 104
    d.rectangle((pad, sy + 5, pad + 8, sy + 41), fill=INDIGO)
    d.text((pad + 22, sy), SLOGAN, font=load_font(34, True), fill=(186, 230, 253))

    # 主标题卡片（高对比度 2 行精炼大字，y0+160 .. y0+326）
    headline = str(script.get("cover_headline") or episode.get("title") or "").replace("\n", " ").strip()
    hfont, hlines = fit_text(headline, W - pad * 2 - 48, 2, 64, 42, bold=True)
    hy = y0 + 162
    line_h = int(hfont.size * 1.18)
    panel_h = max(136, line_h * len(hlines) + 38)
    panel = Image.new("RGBA", img.size, (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle(
        (pad, hy, W - pad, hy + panel_h), radius=28, fill=(30, 64, 175, 78), outline=(*CYAN, 155), width=3
    )
    _merge(img, panel)
    d = ImageDraw.Draw(img)
    cy_mid = hy + panel_h // 2
    for i, line in enumerate(hlines):
        ly = cy_mid + int((i - (len(hlines) - 1) / 2) * line_h)
        d.text((pad + 26 + 2, ly + 3), line, font=hfont, fill=(2, 6, 23), anchor="lm")
        d.text((pad + 26, ly), line, font=hfont, fill=WHITE if i % 2 == 0 else (103, 232, 249), anchor="lm")

    # 今日 01–10 全部 10 条完整速览目录（每行清晰独立编号胶囊，文字右界严格避开抖音右侧图标区）
    items = script.get("items", [])[:10]
    list_top = hy + panel_h + 22
    foot_y = y0 + 1368
    avail_h = max(400, foot_y - 24 - list_top)
    n_items = max(1, len(items))
    gap = 12 if n_items >= 9 else 18
    row_h = min(92, max(64, (avail_h - gap * (n_items - 1)) // n_items))
    total_list_h = row_h * n_items + gap * (n_items - 1)
    cy = list_top + max(0, (avail_h - total_list_h) // 2)

    badge_w = 60
    badge_h = max(44, row_h - 24)
    num_font = load_font(30 if row_h >= 78 else 26, True)
    # 卡片左右对称（pad=52 → 1028），文字宽度限定在 764px 内（右沿约 x=902 < 915），兼顾微信视频号对称美感与抖音右侧按钮安全区
    max_title_w = min(W - pad * 2 - badge_w - 46, 764)

    for idx, it in enumerate(items):
        color = category_color(it.get("category", ""))
        d.rounded_rectangle((pad, cy, W - pad, cy + row_h), radius=20, fill=CARD, outline=color, width=2)
        bx0 = pad + 14
        by0 = cy + (row_h - badge_h) // 2
        d.rounded_rectangle((bx0, by0, bx0 + badge_w, by0 + badge_h), radius=14, fill=color)
        num = f"{int(it.get('rank', idx + 1)):02d}"
        d.text((bx0 + badge_w // 2, cy + row_h // 2), num, font=num_font, fill=(6, 12, 32), anchor="mm")

        title_raw = str(it.get("title_zh") or "").strip()
        start_sz = 34 if row_h >= 78 else 30
        tfont, tlines = fit_text(title_raw, max_title_w, 1, start_sz, 24, bold=True)
        d.text((bx0 + badge_w + 18, cy + row_h // 2), tlines[0], font=tfont, fill=WHITE, anchor="lm")
        cy += row_h + gap

    # 底部装饰条
    foot = load_font(30, False)
    msg = f"今日 {len(items)} 条一屏速览 · 每日早间更新"
    tw = text_width(foot, msg)
    d.line((pad, foot_y + 18, (W - tw) / 2 - 20, foot_y + 18), fill=(*CYAN,), width=2)
    d.line(((W + tw) / 2 + 20, foot_y + 18, W - pad, foot_y + 18), fill=(*CYAN,), width=2)
    d.text(((W - tw) / 2, foot_y), msg, font=foot, fill=SOFT)


def _cover_background(size: tuple[int, int]) -> Image.Image:
    w, h = size
    img = vertical_gradient(size, BG_TOP, BG_BOTTOM).convert("RGBA")
    add_glow(img, (int(w * 0.88), int(h * 0.12)), 380, (37, 99, 235), 110)
    add_glow(img, (int(w * 0.05), int(h * 0.7)), 340, (8, 145, 178), 80)
    draw_grid(img, step=72, alpha=14)
    draw_radar(img, (w - 170, int(h * 0.12) + 120), 230, alpha=45)
    return img


def render_cover_3x4(episode: dict[str, Any], script: dict[str, Any], out_path: Path) -> Path:
    img = _cover_background((1080, 1440))
    _draw_cover_content(img, episode, script, 0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, optimize=True)
    return out_path


def render_cover_9x16(episode: dict[str, Any], script: dict[str, Any], out_path: Path) -> Path:
    img = _cover_background((1080, 1920))
    d = ImageDraw.Draw(img)
    # 顶部/底部装饰带（安全区外仅放装饰，不放核心文字；核心内容严格落在 y=150..1570，兼顾视频号与抖音上下安全区）
    d.rectangle((0, 0, 1080, 10), fill=CYAN)
    d.rectangle((0, 1910, 1080, 1920), fill=INDIGO)
    for i in range(12):
        x = 72 + i * 82
        d.rounded_rectangle((x, 1760, x + 56, 1768), radius=4, fill=(*CYAN,) if i < 10 else (51, 65, 85))
    _draw_cover_content(img, episode, script, 150)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, optimize=True)
    return out_path


def render_video_covers(episode: dict[str, Any], video_script: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """生成 cover_3x4.png（1080×1440）与 cover_9x16.png（1080×1920）。"""
    out_dir = Path(out_dir)
    p34 = render_cover_3x4(episode, video_script, out_dir / "cover_3x4.png")
    p916 = render_cover_9x16(episode, video_script, out_dir / "cover_9x16.png")
    return p34, p916


def make_thumbnail_jpg(src: Path, dst: Path, width: int = 360, max_bytes: int = 60_000) -> Path:
    """封面缩略图（供 video.html 秒开预览，约 50KB 内）。"""
    img = Image.open(src).convert("RGB")
    img = img.resize((width, int(img.height * width / img.width)), Image.LANCZOS)
    dst.parent.mkdir(parents=True, exist_ok=True)
    for quality in (82, 74, 66, 58, 50):
        img.save(dst, "JPEG", quality=quality, optimize=True, progressive=True)
        if dst.stat().st_size <= max_bytes:
            break
    return dst
