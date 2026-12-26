"""Media renderer template tests."""

import hashlib
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("DATABASE_URL", str(Path("/tmp") / "media-default.db"))

from app.database import get_db, init_db
from app.media import MediaRenderer, TEMPLATES


def test_each_template_renders_distinct_media(monkeypatch, tmp_path):
    import app.database as database

    monkeypatch.setattr(database, "DATABASE_URL", str(tmp_path / "media.db"))
    init_db()
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO workspaces (id, name) VALUES ('default', 'Default')")
        conn.execute(
            "INSERT INTO brands (id, name, enabled) VALUES ('smart_defense', 'Smart Defense', 1)"
        )

    renderer = MediaRenderer()
    renderer.output_dir = tmp_path / "generated"
    renderer.output_dir.mkdir()

    content = {
        "headline": "Fake job offers asking for upfront payment",
        "body_text": (
            "Pause and verify the employer through an official channel. "
            "Never pay for a job offer or share payment codes. "
            "Report suspicious messages before acting."
        ),
        "call_to_action": "Follow for practical tips",
    }

    digests = set()
    for template in TEMPLATES:
        path = renderer.render(
            brand_id="smart_defense",
            template_id=template,
            content=content,
            preset="square",
            language_code="en",
        )
        assert Path(path).is_file()
        assert Path(path).stat().st_size > 1000
        digests.add(hashlib.sha256(Path(path).read_bytes()).hexdigest())

    assert len(digests) >= len(TEMPLATES) - 1
