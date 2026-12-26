import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont

from app.database import get_db

BASE_DIR = Path(__file__).resolve().parent.parent

PRESETS = {
    "square": (1080, 1080),
    "portrait_4_5": (1080, 1350),
    "portrait_2_3": (1000, 1500),
    "story": (1080, 1920),
    "landscape": (1920, 1080),
}

TEMPLATES = [
    "question_card",
    "puzzle_card",
    "recommendation_card",
    "interesting_fact",
    "comparison_graphic",
    "checklist",
    "educational_infographic",
    "book_lesson",
    "tip_card",
    "trivia_card",
]


def _hex_to_rgb(value):
    if not value:
        return None
    text = str(value).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        return None
    try:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None


def _blend(left, right, amount):
    return tuple(int(left[i] * (1 - amount) + right[i] * amount) for i in range(3))


def _luminance(rgb):
    if not rgb:
        return 0.5
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255

TEMPLATE_THEMES = {
    "question_card": {"eyebrow": "QUESTION", "top": (30, 27, 75), "bottom": (79, 70, 229), "ink": "#FFFFFF", "muted": "#C7D2FE", "accent": "#22D3EE"},
    "interesting_fact": {"eyebrow": "DID YOU KNOW?", "top": (255, 247, 224), "bottom": (254, 235, 200), "ink": "#3F2D12", "muted": "#7C5E2A", "accent": "#D97706"},
    "puzzle_card": {"eyebrow": "PUZZLE", "top": (8, 15, 30), "bottom": (15, 23, 42), "ink": "#F8FAFC", "muted": "#94A3B8", "accent": "#38BDF8"},
    "recommendation_card": {"eyebrow": "RECOMMENDED", "top": (255, 237, 213), "bottom": (254, 215, 170), "ink": "#7C2D12", "muted": "#9A3412", "accent": "#EA580C"},
    "comparison_graphic": {"eyebrow": "COMPARISON", "top": (15, 118, 110), "bottom": (245, 158, 11), "ink": "#FFFFFF", "muted": "#ECFDF5", "accent": "#FDE68A"},
    "checklist": {"eyebrow": "CHECKLIST", "top": (240, 253, 244), "bottom": (220, 252, 231), "ink": "#14532D", "muted": "#166534", "accent": "#22C55E"},
    "educational_infographic": {"eyebrow": "EXPLAINER", "top": (8, 47, 73), "bottom": (14, 116, 144), "ink": "#F0FDFA", "muted": "#A5F3FC", "accent": "#FDE68A"},
    "book_lesson": {"eyebrow": "BOOK LESSON", "top": (245, 240, 230), "bottom": (231, 221, 201), "ink": "#3F2D12", "muted": "#6B4F2A", "accent": "#B45309"},
    "tip_card": {"eyebrow": "QUICK TIP", "top": (236, 252, 203), "bottom": (217, 249, 157), "ink": "#1A2E05", "muted": "#3F6212", "accent": "#65A30D"},
    "trivia_card": {"eyebrow": "TRIVIA", "top": (49, 16, 79), "bottom": (88, 28, 135), "ink": "#FAF5FF", "muted": "#E9D5FF", "accent": "#C084FC"},
}


class MediaRenderer:
    def __init__(self):
        self.output_dir = Path(os.getenv("GENERATED_MEDIA_PATH", str(BASE_DIR / "data" / "generated")))
        self._initialized = False
        self._default_font_path = self._find_font("Noto Sans")
        self._rtl_font_path = self._find_font("Noto Sans Arabic")

    def _find_font(self, name: str) -> str:
        candidates = [
            f"/usr/share/fonts/truetype/noto/{name.lower().replace(' ', '-')}.ttf",
            f"/usr/share/fonts/truetype/noto/{name}.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]
        for candidate in candidates:
            if os.path.exists(candidate):
                return candidate
        return "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

    async def initialize(self):
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._initialized = True

    def _get_font(self, size: int, rtl: bool = False):
        path = self._rtl_font_path if rtl else self._default_font_path
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            return ImageFont.load_default()

    def _wrap_text(self, text: str, font, max_width: int) -> List[str]:
        words = str(text or "").split()
        lines = []
        current = ""
        for word in words:
            test = f"{current} {word}".strip()
            try:
                width = font.getlength(test)
            except Exception:
                width = len(test) * 10
            if width <= max_width:
                current = test
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    def _gradient(self, draw: ImageDraw.ImageDraw, width: int, height: int, top, bottom):
        for y in range(height):
            t = y / max(height - 1, 1)
            color = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
            draw.line([(0, y), (width, y)], fill=color)

    def _draw_wrapped(
        self,
        draw: ImageDraw.ImageDraw,
        text: str,
        font,
        margin: int,
        width: int,
        start_y: int,
        fill,
        line_gap: int = 8,
        max_lines: int = 8,
        rtl: bool = False,
        align_right: bool = False,
    ) -> int:
        lines = self._wrap_text(text, font, width - 2 * margin)
        y = start_y
        for line in lines[:max_lines]:
            bbox = draw.textbbox((0, 0), line, font=font)
            line_height = bbox[3] - bbox[1]
            if rtl or align_right:
                x = width - margin - (bbox[2] - bbox[0])
            else:
                x = margin
            draw.text((x, y), line, font=font, fill=fill)
            y += line_height + line_gap
        return y

    def _save(self, img: Image.Image, brand_id: str, width: int, height: int, language_code: str) -> str:
        filename = f"{uuid.uuid4().hex}.png"
        filepath = self.output_dir / filename
        img.save(filepath, quality=92)
        with get_db() as conn:
            conn.execute(
                """INSERT INTO media_assets (id, brand_id, file_path, width, height, format, language_code, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (str(uuid.uuid4()), brand_id, str(filepath), width, height, "png", language_code, datetime.now(timezone.utc).isoformat()),
            )
        return str(filepath)

    def render(
        self,
        brand_id: str,
        template_id: str,
        content: Dict[str, Any],
        preset: str = "square",
        language_code: str = "en",
    ) -> str:
        width, height = PRESETS.get(preset, PRESETS["square"])
        is_rtl = language_code in ("ar", "ur")
        template = template_id if template_id in TEMPLATE_THEMES else "question_card"
        theme = dict(TEMPLATE_THEMES[template])
        primary = _hex_to_rgb(content.get("primary_color"))
        secondary = _hex_to_rgb(content.get("secondary_color"))
        if primary:
            if theme["ink"] == "#FFFFFF":
                theme["top"] = _blend(theme["top"], primary, 0.35)
            else:
                theme["accent"] = primary
        if secondary:
            theme["accent"] = secondary
        accent_rgb = _hex_to_rgb(theme["accent"]) if isinstance(theme["accent"], str) else theme["accent"]
        theme["accent_ink"] = "#111827" if _luminance(accent_rgb) > 0.55 else theme["ink"]

        title = str(content.get("headline") or content.get("title") or "Content")
        body = str(content.get("body_text") or "")
        footer = str(content.get("call_to_action") or "Follow for more")
        margin = 72

        img = Image.new("RGB", (width, height), color="#FFFFFF")
        draw = ImageDraw.Draw(img)
        self._gradient(draw, width, height, theme["top"], theme["bottom"])

        try:
            variant = int(content.get("variant") or 0) % 4
        except (TypeError, ValueError):
            variant = 0
        decoration = theme["accent"] if template != "puzzle_card" else (30, 41, 59)
        if variant == 0:
            draw.ellipse([width - 280, -120, width + 120, 280], fill=decoration)
            draw.ellipse([-140, height - 300, 220, height + 80], fill=(129, 140, 248) if template != "puzzle_card" else (30, 41, 59))
        elif variant == 1:
            for offset in range(-height, width, 220):
                draw.polygon([(offset, 0), (offset + 70, 0), (offset + height + 70, height), (offset + height, height)], fill=decoration)
        elif variant == 2:
            for x in range(width - 320, width + 40, 70):
                for y in range(40, 300, 70):
                    draw.ellipse([x, y, x + 18, y + 18], fill=decoration)
        else:
            draw.arc([width - 420, -220, width + 160, 360], 0, 360, fill=decoration, width=8)
            draw.arc([width - 500, -300, width + 240, 440], 0, 360, fill=decoration, width=3)

        if template == "puzzle_card":
            for x in range(0, width, 80):
                draw.line([(x, 0), (x, height)], fill=(30, 41, 59), width=1)
            for y in range(0, height, 80):
                draw.line([(0, y), (width, y)], fill=(30, 41, 59), width=1)

        if template == "comparison_graphic":
            draw.rectangle([0, 0, width // 2, height], fill=(13, 148, 136))
            draw.rectangle([width // 2, 0, width, height], fill=(217, 119, 6))
            draw.rounded_rectangle([margin - 22, margin - 22, width - margin + 22, height - margin + 22], radius=34, fill=(15, 23, 42))

        if template == "book_lesson":
            draw.rectangle([0, 0, 38, height], fill=(180, 83, 9))
            draw.rounded_rectangle([margin - 26, margin - 26, width - margin + 26, height - margin + 26], radius=26, fill=(255, 252, 245))

        if template == "checklist":
            draw.rectangle([0, 0, width, 22], fill=(34, 197, 94))
            draw.rounded_rectangle([margin - 26, margin - 26, width - margin + 26, height - margin + 26], radius=28, fill=(255, 255, 255))

        # Eyebrow
        eyebrow_font = self._get_font(28, rtl=is_rtl)
        eyebrow = theme["eyebrow"]
        eyebrow_w = draw.textbbox((0, 0), eyebrow, font=eyebrow_font)[2]
        if is_rtl:
            draw.rounded_rectangle([width - margin - eyebrow_w - 34, margin, width - margin, margin + 52], radius=26, fill=theme["accent"])
            draw.text((width - margin - eyebrow_w - 17, margin + 10), eyebrow, font=eyebrow_font, fill=theme["accent_ink"])
        else:
            draw.rounded_rectangle([margin, margin, margin + eyebrow_w + 34, margin + 52], radius=26, fill=theme["accent"])
            draw.text((margin + 17, margin + 10), eyebrow, font=eyebrow_font, fill=theme["accent_ink"])

        # Title
        title_font = self._get_font(62 if template != "book_lesson" else 54, rtl=is_rtl)
        y = margin + 92
        if template == "comparison_graphic":
            y = margin + 90
        y = self._draw_wrapped(draw, title, title_font, margin, width, y, theme["ink"], line_gap=7, max_lines=4, rtl=is_rtl)

        # Divider
        if template != "comparison_graphic":
            draw.line([(margin, y + 12), (margin + 96, y + 12)], fill=theme["accent"], width=6)
            y += 38

        # Template-specific body treatment
        if template == "checklist":
            body_font = self._get_font(32, rtl=is_rtl)
            lines = self._wrap_text(body, body_font, width - 2 * margin - 56)[:6]
            for index, line in enumerate(lines):
                cy = y + 6
                draw.ellipse([margin, cy, margin + 30, cy + 30], outline=theme["accent"], width=4)
                draw.line([(margin + 8, cy + 15), (margin + 14, cy + 21), (margin + 23, cy + 9)], fill=theme["accent"], width=4)
                draw.text((margin + 48, cy), line, font=body_font, fill=theme["ink"])
                y += 48
        elif template == "educational_infographic":
            body_font = self._get_font(31, rtl=is_rtl)
            lines = self._wrap_text(body, body_font, width - 2 * margin - 80)[:5]
            for index, line in enumerate(lines):
                row_y = y
                draw.rounded_rectangle([margin, row_y, width - margin, row_y + 64], radius=14, fill=(19, 78, 104))
                draw.text((margin + 18, row_y + 16), f"{index + 1:02d}", font=self._get_font(26, rtl=is_rtl), fill=theme["accent"])
                draw.text((margin + 74, row_y + 16), line, font=body_font, fill=theme["ink"])
                y += 78
        elif template == "book_lesson":
            body_font = self._get_font(32, rtl=is_rtl)
            y += 10
            y = self._draw_wrapped(draw, f"“{body}”", body_font, margin + 10, width - 20, y, theme["muted"], line_gap=10, max_lines=6, rtl=is_rtl)
        else:
            body_font = self._get_font(32, rtl=is_rtl)
            y = self._draw_wrapped(draw, body, body_font, margin, width, y, theme["muted"], line_gap=10, max_lines=6, rtl=is_rtl)

        # Footer
        footer_font = self._get_font(26, rtl=is_rtl)
        footer_y = height - margin - 42
        draw.line([(margin, footer_y - 22), (width - margin, footer_y - 22)], fill=theme["accent"], width=2)
        draw.text((margin, footer_y), footer, font=footer_font, fill=theme["muted"])

        return self._save(img, brand_id, width, height, language_code)

    def list_templates(self) -> List[str]:
        return TEMPLATES

    def list_presets(self) -> Dict[str, tuple]:
        return PRESETS


media_renderer = MediaRenderer()
