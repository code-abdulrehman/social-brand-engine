import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.ai import ai_client, ContentGenerationRequest, GeneratedContent
from app.database import get_db, VALID_JOB_STATUSES
from app.media import media_renderer
from app.notifications import discord_notifier
from app.publishing import publishing_manager


FORMAT_ALIASES = {
    "warning": "scam_warning",
    "scam_alert": "scam_warning",
    "infographic": "educational_infographic",
    "educational_infographic": "educational_infographic",
    "interesting_fact": "fact",
    "tips": "practical_tip",
    "practical_tips": "practical_tip",
    "comparison_graphic": "comparison",
}

FORMAT_TEMPLATES = {
    "fact": "interesting_fact",
    "question": "question_card",
    "recommendation": "recommendation_card",
    "experience_sharing": "question_card",
    "knowledge_sharing": "question_card",
    "puzzle": "puzzle_card",
    "visual_challenge": "puzzle_card",
    "comparison": "comparison_graphic",
    "checklist": "checklist",
    "practical_tip": "tip_card",
    "book_lesson": "book_lesson",
    "educational_explanation": "educational_infographic",
    "educational_infographic": "educational_infographic",
    "scam_warning": "educational_infographic",
    "trivia": "trivia_card",
    "nostalgia": "interesting_fact",
    "news_explainer": "educational_infographic",
}


def normalize_format_id(value: Any) -> str:
    """Normalize a configured format name/alias to a canonical format id."""
    if not value:
        return ""
    key = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return FORMAT_ALIASES.get(key, key)


class WorkerState:
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"


class Worker:
    def __init__(self):
        self.state = WorkerState.STOPPED
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self.app_state: Dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._auth_errors_reported: set = set()

    def set_app_state(self, state: Dict[str, Any]):
        self.app_state = state
        settings = state.get("settings")
        if settings is not None:
            discord_notifier.enabled = bool(getattr(settings, "discord_enabled", True)) and discord_notifier.enabled

    def is_running(self) -> bool:
        return self.state == WorkerState.RUNNING

    def queue_size(self) -> int:
        with get_db() as conn:
            row = conn.execute(
                "SELECT COUNT(*) as c FROM publishing_jobs WHERE state IN ('generated', 'ready_to_publish', 'scheduled', 'retry_scheduled')"
            ).fetchone()
        return row["c"] if row else 0

    async def start(self):
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self.state = WorkerState.RUNNING
        self._task = asyncio.create_task(self._loop())
        # Recover stuck jobs on startup
        await self._recover_stuck_jobs()

    async def stop(self):
        self._stop_event.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=10)
            except Exception:
                self._task.cancel()
        self.state = WorkerState.STOPPED

    async def pause(self):
        self.state = WorkerState.PAUSED

    async def resume(self):
        self.state = WorkerState.RUNNING

    async def _loop(self):
        while not self._stop_event.is_set():
            try:
                if self.state == WorkerState.RUNNING:
                    await self._process_cycle()
            except Exception as e:
                print(f"Worker cycle error: {e}")
            try:
                settings = self.app_state.get("settings")
                interval = settings.queue_interval_seconds if settings and hasattr(settings, 'queue_interval_seconds') else 30
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def _process_cycle(self):
        settings = self.app_state.get("settings")
        brands = self.app_state.get("brands", [])

        if not settings or not settings.automation_enabled:
            return

        # Process pending/ready jobs (non-blocking - failures isolated per job)
        await self._process_pending_jobs()

        # Generate new content for brands that need it (independent of social auth)
        await self._generate_daily_content(brands, settings)

    async def _recover_stuck_jobs(self):
        """Recover jobs stuck in processing state after a restart."""
        with get_db() as conn:
            stuck = conn.execute(
                """SELECT * FROM publishing_jobs WHERE state = 'processing'"""
            ).fetchall()
        for job in stuck:
            job_dict = dict(job)
            with get_db() as conn:
                conn.execute(
                    "UPDATE publishing_jobs SET state = 'generated', updated_at = ? WHERE id = ?",
                    (datetime.now(timezone.utc).isoformat(), job_dict["id"]),
                )
            print(f"Recovered stuck job {job_dict['id']} back to 'generated' state")

    async def _process_pending_jobs(self):
        """Process jobs that are ready to publish. Failures are isolated per job."""
        settings = self.app_state.get("settings")
        require_approval = bool(settings and getattr(settings, "require_initial_approval", False))
        with get_db() as conn:
            now = datetime.now(timezone.utc).isoformat()
            jobs = conn.execute(
                """SELECT pj.*, mc.review_status as content_review_status
                   FROM publishing_jobs pj
                   LEFT JOIN master_content mc ON pj.master_content_id = mc.id
                   WHERE pj.state IN ('generated', 'ready_to_publish', 'retry_scheduled')
                   AND (pj.scheduled_at IS NULL OR pj.scheduled_at <= ?)
                   AND (? = 0 OR mc.review_status = 'approved')
                   ORDER BY pj.created_at ASC
                   LIMIT 20""",
                (now, 1 if require_approval else 0),
            ).fetchall()

        for job in jobs:
            await self._publish_job(dict(job))

    async def _publish_job(self, job: dict):
        async with self._lock:
            job_id = job["id"]
            brand_id = job["brand_id"]
            account_id = job["account_id"]
            platform = job["platform"]
            state = job.get("state", "generated")

            # Check account authorization before attempting publish
            auth_ok = await publishing_manager.check_account_auth(account_id, platform)

            # Check account publishing mode
            with get_db() as conn:
                account = conn.execute(
                    "SELECT publishing_mode, authorization_status FROM social_accounts WHERE id = ?",
                    (account_id,),
                ).fetchone()

            publishing_mode = account["publishing_mode"] if account else "automatic"
            auth_status = account["authorization_status"] if account else "not_configured"

            # Determine if we should attempt automatic publishing
            can_publish_auto = (
                auth_ok
                and publishing_mode == "automatic"
                and auth_status in ("configured", "authorized", "connected")
            )

            if not can_publish_auto:
                # Set appropriate status based on why we can't publish
                if publishing_mode == "manual":
                    new_state = "manual_publishing_required"
                elif auth_status in ("not_configured", "expired", "revoked") or not auth_ok:
                    new_state = "authentication_required"
                else:
                    new_state = "authentication_required"

                with get_db() as conn:
                    conn.execute(
                        "UPDATE publishing_jobs SET state = ?, updated_at = ? WHERE id = ?",
                        (new_state, datetime.now(timezone.utc).isoformat(), job_id),
                    )

                # Send deduplicated notification for auth errors (once per brand/platform)
                if new_state == "authentication_required":
                    dedup_key = f"auth_error_{brand_id}_{platform}"
                    if dedup_key not in self._auth_errors_reported:
                        self._auth_errors_reported.add(dedup_key)
                        brand = self._get_brand_name(brand_id)
                        asyncio.create_task(
                            discord_notifier.auth_error(brand, platform)
                        )
                elif new_state == "manual_publishing_required":
                    dedup_key = f"manual_required_{brand_id}_{platform}"
                    if dedup_key not in self._auth_errors_reported:
                        self._auth_errors_reported.add(dedup_key)
                        brand = self._get_brand_name(brand_id)
                        asyncio.create_task(
                            discord_notifier.manual_action_required(
                                f"{brand} · {platform}",
                                "A job needs manual publishing. Open the queue to download the package.",
                                dedup_key=dedup_key,
                            )
                        )
                return

            # Attempt publishing
            with get_db() as conn:
                conn.execute(
                    "UPDATE publishing_jobs SET state = 'processing', updated_at = ? WHERE id = ?",
                    (datetime.now(timezone.utc).isoformat(), job_id),
                )

            try:
                result = await publishing_manager.publish_job(job)

                with get_db() as conn:
                    if result.success:
                        conn.execute(
                            """UPDATE publishing_jobs
                               SET state = 'published_automatically', published_at = ?, platform_post_id = ?, platform_url = ?, updated_at = ?
                               WHERE id = ?""",
                            (
                                datetime.now(timezone.utc).isoformat(),
                                result.platform_post_id,
                                result.platform_url,
                                datetime.now(timezone.utc).isoformat(),
                                job_id,
                            ),
                        )
                        conn.execute(
                            """INSERT INTO published_posts (id, job_id, brand_id, account_id, platform, platform_post_id, platform_url, published_at, caption_snippet, publishing_mode)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'automatic')""",
                            (
                                str(uuid.uuid4()),
                                job_id,
                                brand_id,
                                account_id,
                                platform,
                                result.platform_post_id,
                                result.platform_url,
                                datetime.now(timezone.utc).isoformat(),
                                job.get("caption", "")[:100],
                            ),
                        )
                    elif result.manual_required:
                        conn.execute(
                            "UPDATE publishing_jobs SET state = 'manual_publishing_required', error_message = ?, updated_at = ? WHERE id = ?",
                            (result.error, datetime.now(timezone.utc).isoformat(), job_id),
                        )
                    else:
                        await self._handle_job_failure(conn, job, result.error)
            except Exception as e:
                with get_db() as conn:
                    await self._handle_job_failure(conn, job, str(e))

    async def _handle_job_failure(self, conn, job: dict, error: str):
        """Handle a job failure with retry logic."""
        job_id = job["id"]
        retry_count = job.get("retry_count", 0) + 1
        max_retries = job.get("max_retries", 3)

        if retry_count >= max_retries:
            conn.execute(
                "UPDATE publishing_jobs SET state = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
                (error, datetime.now(timezone.utc).isoformat(), job_id),
            )
            # Send deduplicated notification
            brand = self._get_brand_name(job["brand_id"])
            dedup_key = f"publish_fail_{job['brand_id']}_{job['platform']}"
            if dedup_key not in self._auth_errors_reported:
                self._auth_errors_reported.add(dedup_key)
                asyncio.create_task(
                    discord_notifier.publishing_error(brand, job["platform"], error)
                )
        else:
            retry_delay = min(300 * (2 ** (retry_count - 1)), 3600)
            next_retry = datetime.now(timezone.utc) + timedelta(seconds=retry_delay)
            conn.execute(
                """UPDATE publishing_jobs
                   SET state = 'retry_scheduled', retry_count = ?, error_message = ?, scheduled_at = ?, updated_at = ?
                   WHERE id = ?""",
                (retry_count, error, next_retry.isoformat(), datetime.now(timezone.utc).isoformat(), job_id),
            )

    def _get_brand_name(self, brand_id: str) -> str:
        brands = self.app_state.get("brands", [])
        for b in brands:
            if b.get("id") == brand_id:
                return b.get("name", brand_id)
        return brand_id

    async def _generate_daily_content(self, brands: List[dict], settings):
        """Generate content for brands. Independent of social auth."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        topics_data = self.app_state.get("topics", {})
        topic_groups = topics_data.get("topic_groups", {})

        for brand in brands:
            if not brand.get("enabled"):
                continue
            brand_id = brand["id"]
            with get_db() as conn:
                existing = conn.execute(
                    "SELECT COUNT(*) as c FROM content_plans WHERE schedule_date = ? AND brand_id = ?",
                    (today, brand_id),
                ).fetchone()
            if existing["c"] > 0:
                continue

            ideas_per_day = brand.get("content", {}).get("ideas_per_day", 2)
            topic_groups_for_brand = brand.get("content", {}).get("topic_groups", [])

            count = 0
            for group_name in topic_groups_for_brand:
                if count >= ideas_per_day:
                    break
                group = topic_groups.get(group_name, {})
                for topic in group.get("topics", []):
                    if count >= ideas_per_day:
                        break
                    topic_id = topic.get("topic_id", group_name)
                    await self._create_content_plan_and_job(brand_id, topic_id, today, brand)
                    count += 1

    def _find_topic_context(self, topic_id: str) -> Dict[str, Any]:
        """Find a topic and its parent group in the loaded topic configuration."""
        topic_groups = self.app_state.get("topics", {}).get("topic_groups", {})
        for group_name, group in topic_groups.items():
            for topic in group.get("topics", []) or []:
                if topic.get("topic_id", group_name) == topic_id:
                    return {"group_name": group_name, "group": group, "topic": topic}
        return {"group_name": None, "group": {}, "topic": {}}

    def _candidate_formats(self, brand: dict, context: Dict[str, Any]) -> List[str]:
        """Choose eligible formats from the intersection of brand and topic group config."""
        brand_formats = [
            normalize_format_id(f)
            for f in brand.get("content", {}).get("formats", [])
            if normalize_format_id(f)
        ]
        group_formats = [
            normalize_format_id(f)
            for f in context.get("group", {}).get("formats", [])
            if normalize_format_id(f)
        ]

        if brand_formats and group_formats:
            candidates = [f for f in brand_formats if f in group_formats]
        elif group_formats:
            candidates = list(group_formats)
        elif brand_formats:
            candidates = list(brand_formats)
        else:
            candidates = []

        if not candidates:
            if "question" in brand_formats or "question" in group_formats:
                candidates = ["question"]
            elif brand_formats:
                candidates = [brand_formats[0]]
            else:
                candidates = ["question"]

        seen = set()
        deduped = []
        for candidate in candidates:
            if candidate not in seen:
                seen.add(candidate)
                deduped.append(candidate)
        return deduped

    def _select_format(self, brand_id: str, topic_id: str, schedule_date: str, candidates: List[str]) -> str:
        """Select a format deterministically so retries reproduce the same plan."""
        if not candidates:
            return "question"
        digest = hashlib.sha256(f"{brand_id}:{topic_id}:{schedule_date}".encode("utf-8")).hexdigest()
        return candidates[int(digest, 16) % len(candidates)]

    def _format_metadata(self, format_id: str) -> Dict[str, Any]:
        formats = self.app_state.get("content_formats", {}).get("formats", []) or []
        for fmt in formats:
            if normalize_format_id(fmt.get("id")) == format_id:
                return fmt
        return {}

    def _resolve_language(self, brand: dict, override: Optional[str] = None) -> tuple:
        """Resolve a language code and its metadata, falling back to English."""
        code = override or brand.get("languages", {}).get("primary") or brand.get("primary_language") or "en"
        code = str(code).strip().lower()
        languages = self.app_state.get("languages", {}).get("supported_languages", []) or []
        meta = next((lang for lang in languages if lang.get("code") == code), None)
        if meta is None and code != "en":
            code = "en"
            meta = next((lang for lang in languages if lang.get("code") == "en"), None)
        return code, (meta or {})

    def _build_generation_request(
        self, brand: dict, topic_id: str, schedule_date: str, language_code: Optional[str] = None
    ) -> tuple:
        """Build a metadata-rich generation request for one topic."""
        context = self._find_topic_context(topic_id)
        topic = context.get("topic", {}) or {}
        group = context.get("group", {}) or {}
        candidates = self._candidate_formats(brand, context)
        format_id = self._select_format(brand["id"], topic_id, schedule_date, candidates)
        format_meta = self._format_metadata(format_id)

        resolved_code, language_meta = self._resolve_language(brand, language_code)
        audience = brand.get("audience", {}) or {}
        branding = brand.get("branding", {}) or {}
        topic_age = topic.get("age_range") or group.get("age_range") or []
        age_min = topic_age[0] if len(topic_age) > 0 else audience.get("age_min")
        age_max = topic_age[1] if len(topic_age) > 1 else audience.get("age_max")

        topic_title = topic.get("title") or topic_id.replace("_", " ").title()
        topic_category = topic.get("category") or context.get("group_name") or "general"
        interests = audience.get("interests") or brand.get("interests") or []

        request = ContentGenerationRequest(
            brand_id=brand["id"],
            topic_id=topic_id,
            format_id=format_id,
            language_code=resolved_code,
            audience_age_min=age_min,
            audience_age_max=age_max,
            interests=[str(i) for i in interests],
            brand_name=brand.get("name"),
            brand_description=brand.get("description"),
            brand_voice=brand.get("voice") or branding.get("voice"),
            call_to_action=branding.get("call_to_action"),
            topic_title=topic_title,
            topic_category=topic_category,
            format_name=format_meta.get("name"),
            format_description=format_meta.get("description"),
            language_name=language_meta.get("name"),
        )
        return request, format_id, format_meta, context, resolved_code

    def _platform_for_destination(self, dest: dict) -> str:
        """Resolve a destination platform, inferring it from the account ref when omitted."""
        explicit = dest.get("platform")
        if explicit:
            return str(explicit)
        account_ref = str(dest.get("account_ref", "")).lower()
        known = sorted(
            (
                str(p.get("id"))
                for p in self.app_state.get("platforms", {}).get("platforms", []) or []
                if p.get("id") and p.get("id") != "manual"
            ),
            key=len,
            reverse=True,
        )
        for platform in known:
            if platform in account_ref:
                return platform
        return "facebook"

    def _default_mode_for_platform(self, platform: str) -> str:
        for entry in self.app_state.get("platforms", {}).get("platforms", []) or []:
            if entry.get("id") == platform:
                return entry.get("default_mode", "automatic")
        return "automatic"

    async def _create_content_plan_and_job(self, brand_id: str, topic_id: str, schedule_date: str, brand: dict):
        """Create a content plan and publishing job. Content generated independently of auth."""
        # Check if a plan already exists for this brand/topic/date
        with get_db() as conn:
            existing_plan = conn.execute(
                "SELECT id FROM content_plans WHERE brand_id = ? AND topic_id = ? AND schedule_date = ? LIMIT 1",
                (brand_id, topic_id, schedule_date),
            ).fetchone()
            if existing_plan:
                return
            existing = conn.execute(
                """SELECT pj.id FROM publishing_jobs pj
                   JOIN master_content mc ON pj.master_content_id = mc.id
                   WHERE mc.brand_id = ? AND mc.topic_id = ? AND date(pj.created_at) = ?
                   LIMIT 1""",
                (brand_id, topic_id, schedule_date),
            ).fetchone()
            if existing:
                return  # Don't create duplicate

        request, format_id, format_meta, context, language_code = self._build_generation_request(
            brand, topic_id, schedule_date
        )
        template_id = FORMAT_TEMPLATES.get(format_id, "question_card")
        design_variant = int(hashlib.sha256(f"{brand_id}:{topic_id}:{template_id}".encode("utf-8")).hexdigest(), 16) % 4
        review_required = bool(
            context.get("group", {}).get("review_required") or format_meta.get("review_required")
        )

        # Generate AI content (independent of social auth)
        try:
            content = await ai_client.generate_content(request)
        except Exception as e:
            print(f"Content generation error for {brand_id}/{topic_id}: {e}")
            topic_title = request.topic_title or topic_id.replace("_", " ")
            content = GeneratedContent(
                topic_id=topic_id,
                brand_id=brand_id,
                format_id=format_id,
                hook=f"Learn about {topic_title.lower()}",
                headline=topic_title,
                body_text=f"Practical information about {topic_title.lower()}.",
                educational_explanation=None,
                image_search_keywords=[topic_id, brand_id],
                platform_captions={},
                source_references=[],
                content_format=format_id,
                media_requirements={
                    "needs_media": bool(format_meta.get("media_required")),
                    "template": template_id,
                    "format": format_id,
                },
                review_status="pending" if review_required else "approved",
            )

        # Keep the selected format and language even if the model returned different values.
        content.format_id = format_id
        content.content_format = format_id
        if review_required:
            content.review_status = "pending"
        elif not content.review_status:
            content.review_status = "approved"

        # Save master content
        master_id = str(uuid.uuid4())
        try:
            with get_db() as conn:
                conn.execute(
                    """INSERT INTO master_content (id, brand_id, topic_id, format_id, hook, headline, body_text,
                       educational_explanation, puzzle_answer, image_search_keywords, source_references,
                       media_requirements, review_status, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        master_id, brand_id, topic_id, format_id, content.hook, content.headline,
                        content.body_text, content.educational_explanation, content.puzzle_answer,
                        ",".join(content.image_search_keywords), ",".join(content.source_references),
                        json.dumps(content.media_requirements), content.review_status,
                        datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat(),
                    ),
                )
        except Exception as e:
            print(f"Failed to save master content: {e}")
            return

        # Create content plan
        plan_id = str(uuid.uuid4())
        try:
            with get_db() as conn:
                conn.execute(
                    """INSERT INTO content_plans (id, brand_id, topic_id, schedule_date, format_id, status, created_at)
                       VALUES (?, ?, ?, ?, ?, 'planned', ?)""",
                    (
                        plan_id, brand_id, topic_id, schedule_date, format_id,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
        except Exception as e:
            print(f"Failed to save content plan: {e}")
            return

        # Create publishing jobs for each destination account
        destinations = brand.get("destinations", [])
        for dest in destinations:
            if not dest.get("enabled", True):
                continue
            account_ref = dest.get("account_ref", "")
            languages = dest.get("languages", [language_code])
            platform = self._platform_for_destination(dest)
            publishing_mode = dest.get("mode") or self._default_mode_for_platform(platform)

            for lang in languages:
                # Find or create account for this ref
                account_id = await self._get_or_create_account(
                    brand_id, account_ref, platform, lang, publishing_mode
                )

                # Create unique key to prevent duplicates
                unique_key = f"{brand_id}:{account_ref}:{topic_id}:{lang}:{schedule_date}"
                try:
                    with get_db() as conn:
                        existing_job = conn.execute(
                            "SELECT id FROM publishing_jobs WHERE unique_key = ?", (unique_key,)
                        ).fetchone()
                        if existing_job:
                            continue

                        # Render media
                        media_path = ""
                        try:
                            media_path = media_renderer.render(
                                brand_id=brand_id,
                                template_id=template_id,
                                content={
                                    "headline": content.headline,
                                    "body_text": content.body_text,
                                    "call_to_action": brand.get("branding", {}).get("call_to_action", "Follow for more"),
                                    "primary_color": brand.get("branding", {}).get("primary_color"),
                                    "secondary_color": brand.get("branding", {}).get("secondary_color"),
                                    "variant": design_variant,
                                },
                                preset="square",
                                language_code=lang,
                            )
                        except Exception as e:
                            print(f"Media rendering error: {e}")

                        # Determine initial state based on account auth
                        initial_state = "generated"

                        job_id = str(uuid.uuid4())
                        now = datetime.now(timezone.utc).isoformat()

                        conn.execute(
                            """INSERT INTO publishing_jobs (id, brand_id, account_id, master_content_id, platform,
                               language_code, state, caption, hashtags, media_path, unique_key, created_at, updated_at)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                job_id, brand_id, account_id, master_id, platform,
                                lang, initial_state, content.platform_captions.get(platform, content.headline),
                                "", media_path, unique_key, now, now,
                            ),
                        )
                except Exception as e:
                    print(f"Failed to create publishing job for {unique_key}: {e}")
                    continue

    async def _get_or_create_account(
        self, brand_id: str, account_ref: str, platform: str, language_code: str, publishing_mode: str = "automatic"
    ) -> str:
        """Get existing account or create a placeholder for the account ref."""
        with get_db() as conn:
            existing = conn.execute(
                "SELECT id FROM social_accounts WHERE brand_id = ? AND username = ? AND platform = ?",
                (brand_id, account_ref, platform),
            ).fetchone()
            if existing:
                return existing["id"]

            account_id = str(uuid.uuid4())
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """INSERT INTO social_accounts (id, brand_id, platform, username, display_name,
                   authorization_status, publishing_mode, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'not_configured', ?, ?, ?)""",
                (account_id, brand_id, platform, account_ref, account_ref, publishing_mode, now, now),
            )
            return account_id

    async def resume_jobs_for_account(self, account_id: str):
        """Resume eligible pending jobs for an account after auth resolution."""
        with get_db() as conn:
            jobs = conn.execute(
                """SELECT * FROM publishing_jobs
                   WHERE account_id = ? AND state IN ('authentication_required', 'manual_publishing_required', 'failed')
                   ORDER BY created_at ASC""",
                (account_id,),
            ).fetchall()

        for job in jobs:
            job_dict = dict(job)
            # Reset failed jobs to generated for retry
            new_state = "generated" if job_dict["state"] == "failed" else job_dict["state"]
            with get_db() as conn:
                conn.execute(
                    "UPDATE publishing_jobs SET state = ?, retry_count = 0, error_message = NULL, updated_at = ? WHERE id = ?",
                    (new_state, datetime.now(timezone.utc).isoformat(), job_dict["id"]),
                )

    async def mark_job_manual_published(self, job_id: str, published_url: Optional[str] = None) -> bool:
        """Mark a job as manually published."""
        with get_db() as conn:
            job = conn.execute("SELECT * FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
            if not job:
                return False

            conn.execute(
                "UPDATE publishing_jobs SET state = 'published_manually', published_at = ?, platform_url = ?, updated_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), published_url, datetime.now(timezone.utc).isoformat(), job_id),
            )
            conn.execute(
                """INSERT INTO published_posts (id, job_id, brand_id, account_id, platform, platform_post_id, platform_url, published_at, caption_snippet, publishing_mode)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual')""",
                (
                    str(uuid.uuid4()),
                    job_id,
                    job["brand_id"],
                    job["account_id"],
                    job["platform"],
                    None,
                    published_url,
                    datetime.now(timezone.utc).isoformat(),
                    (job["caption"][:100] if job["caption"] else ""),
                ),
            )
        return True

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a publishing job."""
        with get_db() as conn:
            row = conn.execute(
                "UPDATE publishing_jobs SET state = 'cancelled', updated_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), job_id),
            )
        return row.rowcount > 0

    async def reschedule_job(self, job_id: str, new_scheduled_at: str) -> bool:
        """Reschedule a publishing job."""
        with get_db() as conn:
            row = conn.execute(
                "UPDATE publishing_jobs SET state = 'scheduled', scheduled_at = ?, updated_at = ? WHERE id = ?",
                (new_scheduled_at, datetime.now(timezone.utc).isoformat(), job_id),
            )
        return row.rowcount > 0

    async def get_jobs(self, filters: Optional[dict] = None) -> List[dict]:
        """Get publishing jobs with optional filters."""
        query = """SELECT pj.*, b.name as brand_name, sa.username as account_username, sa.platform as account_platform,
                          sa.authorization_status, sa.publishing_mode,
                          mc.review_status as content_review_status, mc.format_id as content_format
                   FROM publishing_jobs pj
                   JOIN brands b ON pj.brand_id = b.id
                   JOIN social_accounts sa ON pj.account_id = sa.id
                   LEFT JOIN master_content mc ON pj.master_content_id = mc.id"""
        params = []
        conditions = []

        if filters:
            if filters.get("brand_id"):
                conditions.append("pj.brand_id = ?")
                params.append(filters["brand_id"])
            if filters.get("platform"):
                conditions.append("pj.platform = ?")
                params.append(filters["platform"])
            if filters.get("account_id"):
                conditions.append("pj.account_id = ?")
                params.append(filters["account_id"])
            if filters.get("language_code"):
                conditions.append("pj.language_code = ?")
                params.append(filters["language_code"])
            if filters.get("state"):
                conditions.append("pj.state = ?")
                params.append(filters["state"])
            if filters.get("review_status"):
                conditions.append("mc.review_status = ?")
                params.append(filters["review_status"])
            if filters.get("date"):
                conditions.append("date(pj.created_at) = ?")
                params.append(filters["date"])

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " ORDER BY pj.created_at DESC"

        with get_db() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    async def update_account_publishing_mode(self, account_id: str, mode: str) -> bool:
        """Set manual or automatic publishing mode for an account."""
        with get_db() as conn:
            row = conn.execute(
                "UPDATE social_accounts SET publishing_mode = ?, updated_at = ? WHERE id = ?",
                (mode, datetime.now(timezone.utc).isoformat(), account_id),
            )
        return row.rowcount > 0

    async def generate_content_now(self, brand_id: str, topic_id: Optional[str] = None) -> Dict[str, Any]:
        """Generate content on demand for one brand, skipping duplicates for today."""
        brand = next((b for b in self.app_state.get("brands", []) if b.get("id") == brand_id), None)
        if not brand:
            raise LookupError("Brand not found")

        topic_groups = self.app_state.get("topics", {}).get("topic_groups", {})
        brand_groups = brand.get("content", {}).get("topic_groups", [])

        if topic_id:
            # Accept a topic group name as a convenience and resolve it to its first topic.
            if topic_id in topic_groups and topic_id not in {
                t.get("topic_id", group_name)
                for group_name, group in topic_groups.items()
                for t in group.get("topics", [])
            }:
                topics = topic_groups[topic_id].get("topics", [])
                if not topics:
                    raise ValueError("Topic group has no topics configured")
                selected_topic_id = topics[0].get("topic_id", topic_id)
            else:
                known_topic_ids = {
                    t.get("topic_id", group_name)
                    for group_name, group in topic_groups.items()
                    for t in group.get("topics", [])
                }
                if topic_id not in known_topic_ids and topic_id not in brand_groups:
                    raise ValueError("Topic not found for brand")
                selected_topic_id = topic_id
        else:
            selected_topic_id = None
            for group_name in brand_groups:
                group = topic_groups.get(group_name, {})
                topics = group.get("topics", [])
                if topics:
                    selected_topic_id = topics[0].get("topic_id", group_name)
                    break
            if not selected_topic_id:
                raise ValueError("No topics configured for brand")

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with get_db() as conn:
            before = conn.execute(
                "SELECT COUNT(*) as c FROM publishing_jobs WHERE brand_id = ? AND date(created_at) = ?",
                (brand_id, today),
            ).fetchone()["c"]

        await self._create_content_plan_and_job(brand_id, selected_topic_id, today, brand)

        with get_db() as conn:
            after = conn.execute(
                "SELECT COUNT(*) as c FROM publishing_jobs WHERE brand_id = ? AND date(created_at) = ?",
                (brand_id, today),
            ).fetchone()["c"]
            plan = conn.execute(
                """SELECT id, schedule_date, status FROM content_plans
                   WHERE brand_id = ? AND topic_id = ? AND schedule_date = ?
                   ORDER BY created_at DESC LIMIT 1""",
                (brand_id, selected_topic_id, today),
            ).fetchone()

        return {
            "brand_id": brand_id,
            "topic_id": selected_topic_id,
            "schedule_date": today,
            "created": after > before,
            "jobs_created": after - before,
            "plan_id": plan["id"] if plan else None,
        }


worker = Worker()
