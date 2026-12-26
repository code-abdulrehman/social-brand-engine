import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from app.database import get_db


class ContentGenerationRequest(BaseModel):
    brand_id: str
    topic_id: str
    format_id: str
    language_code: str = "en"
    audience_age_min: Optional[int] = None
    audience_age_max: Optional[int] = None
    interests: List[str] = Field(default_factory=list)

    brand_name: Optional[str] = None
    brand_description: Optional[str] = None
    brand_voice: Optional[str] = None
    call_to_action: Optional[str] = None
    topic_title: Optional[str] = None
    topic_category: Optional[str] = None
    format_name: Optional[str] = None
    format_description: Optional[str] = None
    language_name: Optional[str] = None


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
        self.last_error: Optional[str] = None
        self.last_provider: Optional[str] = None
        self.last_model: Optional[str] = None

    async def initialize(self):
        self._initialized = True

    def _has_usable_key(self) -> bool:
        return bool(self.api_key) and self.api_key not in ("your-openrouter-api-key", "test-key")

    async def get_status(self) -> dict:
        usage = await self.get_daily_usage()
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "primary_model": self.primary_model,
            "fallback_models": self.fallback_models,
            "configured": self._has_usable_key(),
            "generation_ready": bool(self._has_usable_key() and not self.last_error),
            "api_key_hint": f"***{self.api_key[-4:]}" if self._has_usable_key() else None,
            "last_error": self.last_error,
            "last_model": self.last_model,
            "last_provider": self.last_provider,
            "usage": usage,
        }

    async def generate_content(self, request: ContentGenerationRequest) -> GeneratedContent:
        if not self._has_usable_key():
            self.last_error = "OPENROUTER_API_KEY is not configured"
            return self._fallback_content(request)

        prompt = self._build_prompt(request)
        models_to_try = [self.primary_model] + self.fallback_models

        last_error = None
        for model in models_to_try:
            self.last_model = model
            self.last_provider = self.provider
            for attempt in range(self.max_attempts):
                try:
                    result = await self._call_model(model, prompt, request)
                    self.last_error = None
                    return self._parse_result(request, result)
                except Exception as e:
                    last_error = e
                    self.last_error = str(e)
                    error_str = str(e).lower()
                    if "401" in error_str or "unauthorized" in error_str:
                        # Invalid API key - don't retry, use fallback
                        return self._fallback_content(request)
                    if "402" in error_str or "429" in error_str:
                        break
                    if attempt < self.max_attempts - 1:
                        continue
                    break

        raise RuntimeError(f"AI generation failed after {self.max_attempts} attempts: {last_error}")

    async def _call_model(self, model: str, prompt: str, request: Optional[ContentGenerationRequest] = None) -> dict:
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
            if response.status_code == 401:
                raise RuntimeError(f"401 Unauthorized: OpenRouter rejected the configured API key")
            if response.status_code == 402:
                raise RuntimeError(f"402 Payment Required: {response.text[:300]}")
            if response.status_code == 429:
                raise RuntimeError(f"429 Rate Limited: {response.text[:300]}")
            response.raise_for_status()
            data = response.json()
            usage = data.get("usage") or {}
            try:
                await self.record_usage(
                    model,
                    int(usage.get("prompt_tokens") or 0),
                    int(usage.get("completion_tokens") or 0),
                    float(usage.get("cost") or 0.0),
                )
            except Exception as e:
                print(f"Failed to record AI usage: {e}")
            content = data["choices"][0]["message"]["content"]
            if isinstance(content, dict):
                return content
            text = str(content).strip()
            if text.startswith("```"):
                text = text.strip("`")
                if text.lower().startswith("json"):
                    text = text[4:].strip()
            return json.loads(text)

    def _build_prompt(self, request: ContentGenerationRequest) -> str:
        brand_name = request.brand_name or request.brand_id.replace("_", " ").title()
        topic_title = request.topic_title or request.topic_id.replace("_", " ")
        topic_category = request.topic_category or "general"
        format_name = request.format_name or request.format_id.replace("_", " ").title()
        format_description = request.format_description or "A clear, practical social media post."
        language_name = request.language_name or request.language_code
        brand_description = request.brand_description or "Practical, trustworthy information for everyday decisions."
        brand_voice = request.brand_voice or "Clear, friendly, practical, non-sensational, and trustworthy."
        call_to_action = request.call_to_action or "Follow for more practical tips"
        age_range = (
            f"{request.audience_age_min}-{request.audience_age_max}"
            if request.audience_age_min is not None or request.audience_age_max is not None
            else "general adult audience"
        )
        interests = ", ".join(request.interests) if request.interests else "general practical knowledge"
        return f"""You are the content writer for the social media brand "{brand_name}".

BRAND CONTEXT
- Brand ID: {request.brand_id}
- Brand description: {brand_description}
- Brand voice: {brand_voice}
- Primary call to action: {call_to_action}
- Audience age: {age_range}
- Audience interests: {interests}

CONTENT BRIEF
- Topic ID: {request.topic_id}
- Topic title: {topic_title}
- Topic category: {topic_category}
- Format ID: {request.format_id}
- Format name: {format_name}
- Format description: {format_description}
- Output language: {language_name} ({request.language_code})

Write an original, useful post that fits the chosen format and brand voice. Write all human-facing text in {language_name}.
Use the actual topic title in the content; never output raw IDs such as {request.topic_id} or {request.brand_id} to the audience.
Ground advice in generally accepted knowledge. Do not invent statistics, studies, quotes, prices, dates, or news events. If a specific factual claim needs verification, keep the wording general and list an authoritative reference type in source_references instead.

Return ONLY a JSON object with these fields:
- hook: a short attention-grabbing opening sentence
- headline: a specific, compelling title (not "Understanding <id>")
- body_text: the main post body, 2-4 concrete sentences with practical value
- educational_explanation: a plain-language explanation of the key takeaway
- puzzle_answer: answer text only for puzzle formats, otherwise null
- image_search_keywords: 4-8 concrete visual search keywords
- platform_captions: object with adapted captions for facebook, instagram, linkedin, pinterest (and tiktok if relevant)
- source_references: list of authoritative source names or reference types (may be empty for pure tips)
- content_format: "{request.format_id}"
- media_requirements: object such as {{"needs_media": true, "template": "question_card", "orientation": "square"}}
- review_status: "pending" when review is needed, otherwise "approved"
"""

    def _parse_result(self, request: ContentGenerationRequest, data: dict) -> GeneratedContent:
        base = self._fallback_content(request)
        if not isinstance(data, dict):
            return base

        def text_value(key: str, default: str) -> str:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            return default

        keywords = data.get("image_search_keywords")
        if not isinstance(keywords, list) or not keywords:
            keywords = base.image_search_keywords
        keywords = [str(k) for k in keywords if str(k).strip()]

        captions = dict(base.platform_captions)
        if isinstance(data.get("platform_captions"), dict):
            for platform, caption in data["platform_captions"].items():
                if isinstance(caption, str) and caption.strip():
                    captions[str(platform)] = caption.strip()

        sources = data.get("source_references")
        if not isinstance(sources, list):
            sources = []
        sources = [str(s) for s in sources if str(s).strip()]

        review_status = text_value("review_status", "pending").lower()
        if review_status not in ("pending", "approved"):
            review_status = "pending"

        media_requirements = data.get("media_requirements")
        if not isinstance(media_requirements, dict):
            media_requirements = base.media_requirements

        return GeneratedContent(
            topic_id=request.topic_id,
            brand_id=request.brand_id,
            format_id=request.format_id,
            hook=text_value("hook", base.hook),
            headline=text_value("headline", base.headline),
            body_text=text_value("body_text", base.body_text),
            educational_explanation=text_value("educational_explanation", base.educational_explanation or ""),
            puzzle_answer=(data.get("puzzle_answer") if isinstance(data.get("puzzle_answer"), str) else None),
            image_search_keywords=keywords,
            platform_captions=captions,
            source_references=sources,
            content_format=request.format_id,
            media_requirements=media_requirements,
            review_status=review_status,
        )

    def _fallback_content(self, request: ContentGenerationRequest) -> GeneratedContent:
        topic_title = (request.topic_title or request.topic_id.replace("_", " ")).strip()
        brand_name = (request.brand_name or request.brand_id.replace("_", " ").title()).strip()
        cta = (request.call_to_action or "Follow for more practical tips").strip()
        fmt = (request.format_id or "question").lower()
        topic_key = request.topic_id.replace("_", " ")

        if fmt in ("scam_warning", "warning", "fact", "interesting_fact"):
            hook = f"Pause before you act: {topic_title}."
            body = (
                f"{topic_title} comes up often, and a few simple checks can prevent costly mistakes. "
                "Slow down, verify the source through an official channel, and never share passwords or payment codes under pressure. "
                "If something feels urgent or too good to be true, step away and confirm independently."
            )
        elif fmt == "checklist":
            hook = f"Keep this checklist handy: {topic_title}."
            body = (
                f"Use these steps for {topic_title.lower()}: 1) verify who you are dealing with, 2) check the request through an official source, "
                "3) protect your personal and payment details, and 4) report anything suspicious before acting. "
                "A short pause is often the best protection."
            )
        elif fmt in ("comparison", "comparison_graphic"):
            hook = f"Compare carefully: {topic_title}."
            body = (
                f"When weighing {topic_title.lower()}, compare the total cost, the risks, and what happens if something goes wrong. "
                "Look for clear written terms, avoid pressure to decide instantly, and choose the option you can verify."
            )
        elif fmt in ("recommendation", "practical_tip", "practical_tips"):
            hook = f"One practical habit worth building: {topic_title}."
            body = (
                f"To make {topic_title.lower()} easier to handle, keep a simple routine: check first, take a breath, and confirm before you commit. "
                "Small consistent habits make everyday decisions safer and clearer."
            )
        elif fmt in ("puzzle", "visual_challenge"):
            hook = f"Can you spot the answer? {topic_title}."
            body = (
                f"Think through {topic_title.lower()} carefully and look for the clue that does not fit. "
                "Testing your eye for details helps you notice inconsistencies in real situations too."
            )
        else:
            hook = f"Do you know the key detail about {topic_title}?"
            body = (
                f"{topic_title} is a practical topic worth understanding. "
                "Focus on the signs that matter, verify important details through official sources, and avoid acting under pressure. "
                "Knowing what to check makes it easier to respond calmly and confidently."
            )

        explanation = (
            f"{brand_name} explains {topic_title.lower()} in plain language so you can recognize the warning signs "
            "and take a practical next step without unnecessary alarm."
        )
        hashtags = f"#{request.topic_id.replace('_', '')} #{request.brand_id.replace('_', '')}"
        captions = {
            "facebook": f"{hook}\n\n{body}\n\n{cta}.",
            "instagram": f"{hook}\n\n{body[:220]}\n\n{cta}.\n\n{hashtags}",
            "linkedin": f"{topic_title}\n\n{body}\n\nKey takeaway: {explanation}\n\n{cta}.",
            "pinterest": f"{topic_title}: practical steps and warning signs to know. {cta}.",
            "tiktok": f"{hook} {cta}.",
        }
        keywords = [
            topic_key,
            request.topic_category or "practical tips",
            brand_name,
            f"{topic_key} checklist",
            f"{topic_key} warning signs",
        ]
        return GeneratedContent(
            topic_id=request.topic_id,
            brand_id=request.brand_id,
            format_id=request.format_id,
            hook=hook,
            headline=topic_title,
            body_text=body,
            educational_explanation=explanation,
            puzzle_answer=None,
            image_search_keywords=keywords,
            platform_captions=captions,
            source_references=[],
            content_format=request.format_id,
            media_requirements={"needs_media": fmt not in ("question",), "format": request.format_id},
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
