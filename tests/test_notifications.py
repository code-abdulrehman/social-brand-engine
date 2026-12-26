"""Discord notification tests with a mocked webhook transport."""

import asyncio
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import notifications
from app.notifications import DiscordNotifier


class FakeResponse:
    status_code = 204

    def raise_for_status(self):
        return None


class FakeClient:
    def __init__(self, *args, **kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, json=None, **kwargs):
        self.calls.append({"url": url, "json": json})
        return FakeResponse()


def test_status_reports_missing_webhook(monkeypatch):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    notifier = DiscordNotifier()
    assert notifier.status()["configured"] is False
    assert asyncio.run(notifier.send_test()) is False
    assert "DISCORD_WEBHOOK_URL" in notifier.last_error


def test_send_test_and_dedup(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example.test/webhook")
    monkeypatch.setenv("DISCORD_ENABLED", "true")
    monkeypatch.setattr(notifications.httpx, "AsyncClient", FakeClient)

    notifier = DiscordNotifier()
    assert asyncio.run(notifier.send_test()) is True
    assert notifier.last_status == 204
    assert notifier.last_sent_at

    assert asyncio.run(notifier.send("Alert", "Body", dedup_key="same-key")) is True
    assert asyncio.run(notifier.send("Alert", "Body", dedup_key="same-key")) is False
    assert "Duplicate" in notifier.last_error

    notifier.reset_dedup()
    assert asyncio.run(notifier.send("Alert", "Body", dedup_key="same-key")) is True


def test_disabled_notifier_does_not_send(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example.test/webhook")
    monkeypatch.setenv("DISCORD_ENABLED", "false")
    notifier = DiscordNotifier()
    assert asyncio.run(notifier.send_test()) is False
    assert "disabled" in notifier.last_error.lower()
