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
]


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
        for c in candidates:
            if os.path.exists(c):
                return c
        return "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

    async def initialize(self):
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._initialized = True

    def _get_font(self, size: int, rtl: bool = False) -> ImageFont.FreeTypeFont:
        path = self._rtl_font_path if rtl else self._default_font_path
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            return ImageFont.load_default()

    def _wrap_text(self, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> List[str]:
        words = text.split()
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
        direction = "rtl" if is_rtl else "ltr"

        img = Image.new("RGB", (width, height), color="#FFFFFF")
        draw = ImageDraw.Draw(img)

        # Background gradient
        top_color = (40, 50, 60)
        bottom_color = (10, 20, 30)
        for y in range(height):
            t = y / height
            r = int(top_color[0] * (1 - t) + bottom_color[0] * t)
            g = int(top_color[1] * (1 - t) + bottom_color[1] * t)
            b = int(top_color[2] * (1 - t) + bottom_color[2] * t)
            draw.line([(0, y), (width, y)], fill=(r, g, b))

        # Title
        title_font = self._get_font(48, rtl=is_rtl)
        title = content.get("headline", content.get("title", "Content"))
        margin = 60
        text_width = width - 2 * margin
        lines = self._wrap_text(title, title_font, text_width)

        y = margin
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=title_font)
            line_height = bbox[3] - bbox[1]
            x = width - margin - (bbox[2] - bbox[0]) if is_rtl else margin
            draw.text((x, y), line, font=title_font, fill="#FFFFFF")
            y += line_height + 10

        # Body
        body_font = self._get_font(32, rtl=is_rtl)
        body = content.get("body_text", "")
        body_lines = self._wrap_text(body, body_font, text_width)
        y += 30
        for line in body_lines[:6]:
            bbox = draw.textbbox((0, 0), line, font=body_font)
            line_height = bbox[3] - bbox[1]
            x = width - margin - (bbox[2] - bbox[0]) if is_rtl else margin
            draw.text((x, y), line, font=body_font, fill="#EEEEEE")
            y += line_height + 8

        # Footer
        footer_font = self._get_font(24, rtl=is_rtl)
        footer = content.get("call_to_action", "Follow for more")
        bbox = draw.textbbox((0, 0), footer, font=footer_font)
        x = width - margin - (bbox[2] - bbox[0]) if is_rtl else margin
        draw.text((x, height - margin - 40), footer, font=footer_font, fill="#CCCCCC")

        filename = f"{uuid.uuid4().hex}.png"
        filepath = self.output_dir / filename
        img.save(filepath, quality=90)

        # Record in database
        with get_db() as conn:
            conn.execute(
                """INSERT INTO media_assets (id, brand_id, file_path, width, height, format, language_code, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (str(uuid.uuid4()), brand_id, str(filepath), width, height, "png", language_code, datetime.now(timezone.utc).isoformat()),
            )

        return str(filepath)

    def list_templates(self) -> List[str]:
        return TEMPLATES

    def list_presets(self) -> Dict[str, tuple]:
        return PRESETS


media_renderer = MediaRenderer()
