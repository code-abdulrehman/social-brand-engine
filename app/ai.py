import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel

from app.database import get_db


class ContentGenerationRequest(BaseModel):
    brand_id: str
    topic_id: str
    format_id: str
    language_code: str = "en"
    audience_age_min: Optional[int] = None
    audience_age_max: Optional[int] = None
    interests: List[str] = []


class GeneratedContent(BaseModel):
    topic_id: str
    brand_id: str
    format_id: str
    hook: str
    headline: str
    body_text: str
    educational_explanation: Optional[str] = None
    puzzle_answer: Optional[str] = None
    image_search_keywords: List[str] = []
    platform_captions: Dict[str, str] = {}
    source_references: List[str] = []
    content_format: str
    media_requirements: Dict[str, Any] = {}
    review_status: str = "pending"


class AIClient:
    def __init__(self):
        self.provider = "openrouter"
        self.base_url = "https://openrouter.ai/api/v1"
        self.api_key = os.getenv("OPENROUTER_API_KEY", "")
        self.primary_model = "openrouter/free"
        self.fallback_models: List[str] = []
        self.paid_fallback_enabled = False
        self.max_attempts = 2
        self.timeout_seconds = 60
        self.max_input_tokens = 4000
        self.max_output_tokens = 2000
        self.daily_request_budget = 35
        self.monthly_budget_usd = 4.0
        self.free_first = True
        self._initialized = False

    async def initialize(self):
        self._initialized = True

    async def generate_content(self, request: ContentGenerationRequest) -> GeneratedContent:
        if not self.api_key or self.api_key in ("your-openrouter-api-key", "test-key", ""):
            return self._fallback_content(request)

        prompt = self._build_prompt(request)
        models_to_try = [self.primary_model] + self.fallback_models

        last_error = None
        for model in models_to_try:
            for attempt in range(self.max_attempts):
                try:
                    result = await self._call_model(model, prompt)
                    return self._parse_result(request, result)
                except Exception as e:
                    last_error = e
                    error_str = str(e).lower()
                    if "401" in error_str or "unauthorized" in error_str:
                        # Invalid API key - don't retry, use fallback
                        return self._fallback_content(request)
                    if attempt < self.max_attempts - 1:
                        continue
                    break

        raise RuntimeError(f"AI generation failed after {self.max_attempts} attempts: {last_error}")

    async def _call_model(self, model: str, prompt: str) -> dict:
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "max_tokens": self.max_output_tokens,
                    "temperature": 0.7,
                },
            )
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            return json.loads(content)

    def _build_prompt(self, request: ContentGenerationRequest) -> str:
        return f"""Generate original social media content for brand "{request.brand_id}".
Topic: {request.topic_id}
Format: {request.format_id}
Language: {request.language_code}
Audience age: {request.audience_age_min}-{request.audience_age_max}
Interests: {", ".join(request.interests)}

Return JSON with these fields:
- hook: short attention-grabbing opening
- headline: main title
- body_text: main content (2-4 sentences)
- educational_explanation: simple explanation if educational
- puzzle_answer: answer if puzzle format
- image_search_keywords: list of keywords for image search
- platform_captions: captions per platform (facebook, instagram, linkedin, pinterest)
- source_references: list of sources used
- content_format: {request.format_id}
- media_requirements: dict describing media needs
- review_status: pending or approved

Content must be original, factual, non-misleading, and suitable for the audience age range.
Do not use fabricated statistics or false claims.
"""

    def _parse_result(self, request: ContentGenerationRequest, data: dict) -> GeneratedContent:
        return GeneratedContent(
            topic_id=request.topic_id,
            brand_id=request.brand_id,
            format_id=request.format_id,
            hook=data.get("hook", ""),
            headline=data.get("headline", ""),
            body_text=data.get("body_text", ""),
            educational_explanation=data.get("educational_explanation"),
            puzzle_answer=data.get("puzzle_answer"),
            image_search_keywords=data.get("image_search_keywords", []),
            platform_captions=data.get("platform_captions", {}),
            source_references=data.get("source_references", []),
            content_format=request.format_id,
            media_requirements=data.get("media_requirements", {}),
            review_status=data.get("review_status", "pending"),
        )

    def _fallback_content(self, request: ContentGenerationRequest) -> GeneratedContent:
        return GeneratedContent(
            topic_id=request.topic_id,
            brand_id=request.brand_id,
            format_id=request.format_id,
            hook=f"Did you know about {request.topic_id}?",
            headline=f"Understanding {request.topic_id}",
            body_text=f"Here is practical information about {request.topic_id} that can help you make better decisions.",
            educational_explanation=f"A simple overview of {request.topic_id} for everyday understanding.",
            image_search_keywords=[request.topic_id, request.brand_id],
            platform_captions={
                "facebook": f"Learn about {request.topic_id}. Follow for more practical tips.",
                "instagram": f"{request.topic_id} - practical knowledge for daily life.",
                "linkedin": f"Professional insight on {request.topic_id}.",
                "pinterest": f"Discover {request.topic_id}.",
            },
            source_references=[],
            content_format=request.format_id,
            media_requirements={},
            review_status="pending",
        )

    async def record_usage(self, model: str, input_tokens: int, output_tokens: int, estimated_cost_usd: float = 0.0):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with get_db() as conn:
            conn.execute(
                """INSERT INTO ai_usage (id, date, provider, model, request_count, input_tokens, output_tokens, estimated_cost_usd, created_at)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                (str(uuid.uuid4()), today, self.provider, model, input_tokens, output_tokens, estimated_cost_usd, datetime.now(timezone.utc).isoformat()),
            )

    async def get_daily_usage(self) -> dict:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with get_db() as conn:
            row = conn.execute(
                "SELECT SUM(request_count) as requests, SUM(input_tokens) as input_tokens, SUM(output_tokens) as output_tokens, SUM(estimated_cost_usd) as cost FROM ai_usage WHERE date = ?",
                (today,),
            ).fetchone()
        return {
            "date": today,
            "requests": row["requests"] or 0,
            "input_tokens": row["input_tokens"] or 0,
            "output_tokens": row["output_tokens"] or 0,
            "estimated_cost_usd": row["cost"] or 0.0,
            "budget_usd": self.monthly_budget_usd,
            "daily_limit": self.daily_request_budget,
        }


ai_client = AIClient()
