"""Application settings loaded from `.env` and environment variables.

All quality gates, LLM provider options, search keys and CMS credentials live
here so that agents never read `os.environ` directly.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

LLMProvider = Literal["openai", "openrouter", "gemini", "custom"]
SearchProvider = Literal["auto", "tavily", "serper"]
CMSBackend = Literal["none", "woocommerce", "wordpress", "webhook"]

# OpenAI-compatible base URLs for providers that are not OpenAI itself.
PROVIDER_BASE_URLS: dict[str, Optional[str]] = {
    "openai": None,
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "custom": None,
}

# Environment variables checked when LLM_API_KEY is empty.
PROVIDER_KEY_ENV: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "custom": "LLM_API_KEY",
}


class Settings(BaseSettings):
    """Typed, validated settings for the whole system."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ LLM
    llm_provider: LLMProvider = "openai"
    llm_model: str = "gpt-4.1-mini"
    llm_api_key: SecretStr = SecretStr("")
    llm_base_url: Optional[str] = None
    llm_temperature_research: float = 0.2
    llm_temperature_writer: float = 0.7
    llm_temperature_tech: float = 0.1
    llm_temperature_critic: float = 0.0
    llm_timeout_seconds: float = 120.0
    llm_max_retries: int = 2

    # -------------------------------------------------------------- Search
    search_provider: SearchProvider = "auto"
    tavily_api_key: SecretStr = SecretStr("")
    serper_api_key: SecretStr = SecretStr("")
    firecrawl_api_key: SecretStr = SecretStr("")
    serp_results_per_query: int = 5
    max_competitors: int = 3
    scraper_timeout_seconds: float = 25.0
    scraper_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    )

    # --------------------------------------------------------------- Brand
    site_name: str = "فشن پوش"
    site_brand_en: str = "FashionPoosh"
    site_domain: str = "fashionpoosh.ir"

    # ----------------------------------------------------------------- CMS
    cms_backend: CMSBackend = "none"
    cms_base_url: str = ""
    woo_consumer_key: SecretStr = SecretStr("")
    woo_consumer_secret: SecretStr = SecretStr("")
    wp_username: str = ""
    wp_app_password: SecretStr = SecretStr("")
    cms_webhook_url: str = ""
    cms_webhook_token: SecretStr = SecretStr("")
    cms_timeout_seconds: float = 30.0
    store_currency: str = "IRR"
    dry_run: bool = True

    # ------------------------------------------------------- Quality gates
    pass_score: int = 88
    max_revisions: int = 3
    meta_title_max_chars: int = 60
    meta_description_max_chars: int = 155
    min_keyword_density: float = 0.3
    max_keyword_density: float = 3.5
    min_faq_items: int = 3
    min_internal_links: int = 2
    completeness_min_ratio: float = 0.6
    max_image_alt_chars: int = 125

    # ------------------------------------------------------------- Outputs
    outputs_dir: Path = PROJECT_ROOT / "outputs"
    data_dir: Path = PROJECT_ROOT / "data"
    reports_dir: Path = PROJECT_ROOT / "reports"

    # ------------------------------------------------- Off-page / Digital PR
    offpage_results_per_query: int = 8
    offpage_max_prospects: int = 20
    offpage_lookup_enabled: bool = True
    offpage_max_lookups: int = 10
    offpage_lookup_delay_seconds: float = 0.5
    offpage_seed_keywords: str = "خرید لباس زنانه,خرید مانتو کتی زنانه"
    offpage_competitor_domains: str = ""
    offpage_competitor_brands: str = ""
    offpage_max_competitor_domains: int = 2
    offpage_max_drafts: int = 15
    offpage_max_assets: int = 6
    offpage_pinterest_pins: int = 4
    offpage_schedule_weekday: Literal["sat", "sun", "mon", "tue", "wed", "thu", "fri"] = "sat"
    offpage_schedule_time: str = "09:00"
    scheduler_poll_seconds: int = 300
    daily_schedule_time: str = "03:00"
    autopilot_interval_days: int = 3
    autopilot_schedule_time: str = "04:00"

    # ------------------------------------------- Google Search Console / GSC
    gsc_credentials_path: str = ""
    gsc_site_url: str = ""
    gsc_lookback_days: int = 28
    gsc_auto_limit: int = 5
    gsc_decay_threshold_percent: float = 20.0
    gsc_min_impressions: int = 80
    gsc_low_ctr_percent: float = 2.5
    gsc_low_ctr_max_position: float = 5.0
    gsc_low_ctr_min_impressions: int = 30

    # ------------------------------------------------- Auto-pilot & titles
    auto_pilot_batch_size: int = 5
    auto_pilot_delay_seconds: float = 5.0
    enable_title_optimization: bool = True
    marketplace_title_max_chars: int = 120

    # ---------------------------------------------------------- Validators
    @model_validator(mode="after")
    def _resolve_defaults(self) -> "Settings":
        # Fall back to provider-specific environment keys (e.g. OPENAI_API_KEY).
        if not self.llm_api_key.get_secret_value():
            fallback = os.getenv(PROVIDER_KEY_ENV[self.llm_provider], "").strip()
            if fallback:
                self.llm_api_key = SecretStr(fallback)

        base = (self.llm_base_url or "").strip().rstrip("/")
        if not base:
            base = PROVIDER_BASE_URLS[self.llm_provider] or ""
        self.llm_base_url = base or None

        self.cms_base_url = self.cms_base_url.strip().rstrip("/")
        self.site_domain = self.site_domain.strip().replace("https://", "").replace("http://", "").rstrip("/")

        if not self.outputs_dir.is_absolute():
            self.outputs_dir = PROJECT_ROOT / self.outputs_dir
        if not self.data_dir.is_absolute():
            self.data_dir = PROJECT_ROOT / self.data_dir
        if not self.reports_dir.is_absolute():
            self.reports_dir = PROJECT_ROOT / self.reports_dir

        for field, env_name in (
            ("offpage_schedule_time", "OFFPAGE_SCHEDULE_TIME"),
            ("daily_schedule_time", "DAILY_SCHEDULE_TIME"),
            ("autopilot_schedule_time", "AUTOPILOT_SCHEDULE_TIME"),
        ):
            schedule = (getattr(self, field) or "09:00").strip()
            if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", schedule):
                raise ValueError(f"{env_name} باید به قالب HH:MM باشد (مثلاً 09:00).")
            hours, minutes = schedule.split(":")
            setattr(self, field, f"{int(hours):02d}:{minutes}")

        self.auto_pilot_batch_size = max(1, int(self.auto_pilot_batch_size))
        self.autopilot_interval_days = max(1, int(self.autopilot_interval_days))
        self.gsc_lookback_days = max(7, min(180, int(self.gsc_lookback_days)))
        self.gsc_auto_limit = max(1, int(self.gsc_auto_limit))
        self.gsc_min_impressions = max(1, int(self.gsc_min_impressions))
        self.gsc_low_ctr_min_impressions = max(1, int(self.gsc_low_ctr_min_impressions))
        self.marketplace_title_max_chars = max(40, int(self.marketplace_title_max_chars))
        return self

    # ------------------------------------------------------------ Helpers
    def resolved_llm_key(self) -> str:
        return self.llm_api_key.get_secret_value().strip()

    @property
    def llm_ready(self) -> bool:
        return bool(self.resolved_llm_key())

    def active_search_provider(self) -> Literal["tavily", "serper", "none"]:
        has_tavily = bool(self.tavily_api_key.get_secret_value().strip())
        has_serper = bool(self.serper_api_key.get_secret_value().strip())
        if self.search_provider == "tavily":
            return "tavily" if has_tavily else "none"
        if self.search_provider == "serper":
            return "serper" if has_serper else "none"
        if has_tavily:
            return "tavily"
        if has_serper:
            return "serper"
        return "none"

    @property
    def site_root(self) -> str:
        return f"https://{self.site_domain}"

    def ensure_outputs_dir(self) -> Path:
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        return self.outputs_dir

    def ensure_data_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir

    def ensure_reports_dir(self) -> Path:
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        return self.reports_dir

    def seed_keywords(self) -> list[str]:
        """Seed keywords used to discover competitor domains for gap analysis."""
        return [item.strip() for item in self.offpage_seed_keywords.split(",") if item.strip()]

    def competitor_domains(self) -> list[str]:
        """Manually configured competitor domains (optional)."""
        return [
            item.strip().lower().replace("https://", "").replace("http://", "").strip("/")
            for item in self.offpage_competitor_domains.split(",")
            if item.strip()
        ]

    def competitor_brands(self) -> list[str]:
        """Manual competitor brand names aligned by index with competitor_domains()."""
        return [item.strip() for item in self.offpage_competitor_brands.split(",") if item.strip()]

    def schedule_time_parts(self) -> tuple[int, int]:
        hours, minutes = self.offpage_schedule_time.split(":")
        return int(hours), int(minutes)

    def daily_time_parts(self) -> tuple[int, int]:
        hours, minutes = self.daily_schedule_time.split(":")
        return int(hours), int(minutes)

    def autopilot_time_parts(self) -> tuple[int, int]:
        hours, minutes = self.autopilot_schedule_time.split(":")
        return int(hours), int(minutes)

    @property
    def feeds_dir(self) -> Path:
        """Directory for Torob / Emalls marketplace feed files."""
        return self.outputs_dir / "feeds"

    def gsc_credentials_file(self) -> Optional[Path]:
        """Resolved service-account JSON path, or None when not configured."""
        raw = (self.gsc_credentials_path or "").strip()
        if not raw:
            return None
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    @property
    def gsc_ready(self) -> bool:
        credentials = self.gsc_credentials_file()
        return bool(self.gsc_site_url.strip()) and credentials is not None and credentials.exists()

    def public_summary(self) -> dict[str, str]:
        """Safe summary for console display. Never includes secrets."""
        return {
            "LLM provider": self.llm_provider,
            "LLM model": self.llm_model,
            "LLM base URL": self.llm_base_url or "default (OpenAI)",
            "LLM key": "configured" if self.llm_ready else "MISSING",
            "SERP provider": self.active_search_provider(),
            "CMS backend": self.cms_backend,
            "CMS base URL": self.cms_base_url or "(not set)",
            "DRY_RUN": "true (no CMS writes)" if self.dry_run else "false (LIVE writes)",
            "Pass score": str(self.pass_score),
            "Max revisions": str(self.max_revisions),
            "Outputs dir": str(self.outputs_dir),
            "Data dir (CRM)": str(self.data_dir),
            "Reports dir": str(self.reports_dir),
            "GSC": "configured" if self.gsc_ready else "not configured (optional)",
            "Auto-pilot batch size": str(self.auto_pilot_batch_size),
            "Title optimization": "on" if self.enable_title_optimization else "off",
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once per process."""
    return Settings()
