"""Application configuration.

Two kinds of configuration:
1. ``Settings``: secrets and runtime knobs, read from environment variables / ``.env``.
2. YAML files in ``config/``: domain data that is versioned in git
   (trusted sources, allergens, nutrition defaults, pricing).
"""

from __future__ import annotations

import os
from functools import cached_property
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SECRET_KEY = "dev-insecure-change-me"


class Settings(BaseSettings):
    """Runtime settings. Every field can be overridden by an env var of the same name (upper-case)."""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # "OPENAI_API_KEY=" in .env means "not set"
    )

    app_env: Literal["development", "testing", "production"] = "development"
    app_version: str = "0.1.0"
    secret_key: SecretStr = SecretStr(DEFAULT_SECRET_KEY)
    log_level: str = "INFO"

    # LLM / external APIs
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-6-luna"
    # Evals only: the AI judge that scores the advice. Claude (Anthropic), a different company from the
    # advice writer (OpenAI), so no model or company grades its own work. A "gpt-..." name also works
    # (OpenAI judge) but must differ from openai_model; evals/run.py refuses to run otherwise.
    judge_model: str = "claude-sonnet-5-5"
    anthropic_api_key: SecretStr | None = None  # only needed for a Claude judge (evals); not used by the app
    usda_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    # Privacy: the advice text can name a health condition, so it is NOT sent to Langfuse by default.
    langfuse_log_advice_text: bool = False

    # Storage
    # The food table + lookup misses: a CACHE. Losing it only costs a few repeat lookups.
    database_url: str = f"sqlite:///{BASE_DIR / 'instance' / 'nutrition_guide.db'}"
    # User corrections: KEPT. A separate database, so the cache can reset without losing feedback.
    # Unset = /home/data/feedback.db on Azure App Service (/home survives restarts and redeploys),
    # instance/feedback.db everywhere else. On Postgres, point both URLs at the same database.
    feedback_database_url: str | None = None

    # Limits and timeouts (seconds)
    max_upload_mb: int = Field(default=10, ge=1, le=50)
    image_max_side_px: int = Field(default=1024, ge=256, le=4096)  # photos are shrunk to this before the AI sees them
    analyze_rate_limit: str = "10 per minute;100 per day"  # per IP address (protects API costs)
    max_comment_chars: int = 300
    lookup_rate_limit: str = "30 per minute;300 per day"   # /api/lookup (rename/add item)
    advice_rate_limit: str = "20 per minute;300 per day"   # /api/advice (auto-refresh after edits)

    # Nutrition lookup (milestones 4 + 6)
    usda_api_base: str = "https://api.nal.usda.gov/fdc/v1"
    web_search_enabled: bool = True   # trusted-website fallback for dishes USDA lacks
    # Tavily as a SECOND web source: better cross-checking (ranges), but +$0.016 per new dish.
    # Off by default (decided 2026-11-22): most valid results came from OpenAI web search anyway.
    web_search_use_tavily: bool = False
    max_parallel_lookups: int = Field(default=6, ge=1, le=16)
    timeout_usda_s: float = 8.0  # per network stage; uncached searches took up to ~5 s under parallel load
    timeout_search_s: float = 25.0  # web search + page reading is slow
    timeout_llm_s: float = 45.0  # vision + reasoning calls can take 5–20 s

    config_dir: Path = BASE_DIR / "config"
    prompts_dir: Path = BASE_DIR / "prompts"
    instance_dir: Path = BASE_DIR / "instance"  # local runtime data (logs, later the database)

    @model_validator(mode="after")
    def _require_real_secret_in_production(self) -> "Settings":
        if self.app_env == "production" and self.secret_key.get_secret_value() == DEFAULT_SECRET_KEY:
            raise ValueError("SECRET_KEY must be set to a strong random value in production.")
        return self

    @property
    def feedback_db_url(self) -> str:
        if self.feedback_database_url:
            return self.feedback_database_url
        if os.getenv("WEBSITE_SITE_NAME"):  # set by Azure App Service on every app
            return "sqlite:////home/data/feedback.db"
        return f"sqlite:///{self.instance_dir / 'feedback.db'}"

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def max_content_length(self) -> int:
        # Image limit plus 1 MB headroom for the comment and profile form fields.
        return (self.max_upload_mb + 1) * 1024 * 1024

    def api_key_status(self) -> dict[str, bool]:
        """Which external services have credentials configured (never exposes the values)."""
        return {
            "openai": self.openai_api_key is not None,
            "usda": self.usda_api_key is not None,
            "tavily": self.tavily_api_key is not None,
            "langfuse": self.langfuse_public_key is not None and self.langfuse_secret_key is not None,
        }


# ---------------------------------------------------------------------------
# YAML domain config
# ---------------------------------------------------------------------------


class TrustedSource(BaseModel):
    name: str
    type: Literal["official", "database", "publisher"]
    domains: list[str] = Field(min_length=1)


class TrustedSources(BaseModel):
    sources: list[TrustedSource] = Field(min_length=1)

    @cached_property
    def all_domains(self) -> frozenset[str]:
        return frozenset(d.lower() for s in self.sources for d in s.domains)


class NutritionDefaults(BaseModel):
    version: int = Field(ge=1)
    activity_factors: dict[str, float]
    weight_goal_calorie_pct: dict[str, float]  # e.g. -15 means 15% below TDEE
    protein_g_per_kg: dict[str, float]  # must include "default"
    fat_pct_of_calories: float = Field(gt=0, lt=100)
    fiber_g_per_1000_kcal: float
    sodium_mg: dict[str, int]  # must include "general" and "hypertension"
    source_agreement_threshold_pct: float = Field(gt=0, lt=100)

    @model_validator(mode="after")
    def _required_keys(self) -> "NutritionDefaults":
        if "default" not in self.protein_g_per_kg:
            raise ValueError("protein_g_per_kg must have a 'default' entry.")
        missing = {"general", "hypertension"} - self.sodium_mg.keys()
        if missing:
            raise ValueError(f"sodium_mg is missing: {sorted(missing)}")
        return self


class Option(BaseModel):
    id: str
    label: str
    hint: str | None = None


class ProfileOptions(BaseModel):
    """Choices shown in the profile wizard (config/profile_options.yaml)."""

    sexes: list[Option]
    activity_levels: list[Option]
    conditions: list[Option]
    allergies: list[Option]
    diets: list[Option]
    weight_goals: list[Option]
    extra_goals: list[Option]

    def ids(self, group: str) -> frozenset[str]:
        return frozenset(o.id for o in getattr(self, group))


class Allergens(BaseModel):
    allergens: dict[str, list[str]]


class ModelPrice(BaseModel):
    input_per_1m_tokens_usd: float | None = None
    cached_input_per_1m_tokens_usd: float | None = None
    output_per_1m_tokens_usd: float | None = None
    # Fee for the OpenAI hosted web-search tool, per 1,000 searches (milestone 6).
    # The pages the tool reads are billed separately as normal input tokens.
    web_search_per_1k_calls_usd: float | None = None

    def cost_usd(self, input_tokens: int, cached_tokens: int, output_tokens: int) -> float | None:
        """Cost of one call, or None if any needed price is unknown (never guess).

        Example: 1,200 input (200 cached) + 400 output tokens on gpt-6-luna
          = 1,000 x $0.10/1M + 200 x $0.01/1M + 400 x $0.50/1M = $0.000302
        """
        if self.input_per_1m_tokens_usd is None or self.output_per_1m_tokens_usd is None:
            return None
        cached_price = self.cached_input_per_1m_tokens_usd
        if cached_price is None:
            cached_price = self.input_per_1m_tokens_usd
        uncached = max(input_tokens - cached_tokens, 0)
        total = (uncached * self.input_per_1m_tokens_usd
                 + cached_tokens * cached_price
                 + output_tokens * self.output_per_1m_tokens_usd)
        return round(total / 1_000_000, 8)

    def web_search_cost_usd(self, calls: int) -> float | None:
        """Tool fee for `calls` web searches, or None if the fee is unknown.

        Example: 2 searches at $10.00 per 1,000 searches = 2 x $0.01 = $0.02
        """
        if calls <= 0:
            return 0.0
        if self.web_search_per_1k_calls_usd is None:
            return None
        return round(calls * self.web_search_per_1k_calls_usd / 1000, 8)


class Pricing(BaseModel):
    models: dict[str, ModelPrice]
    # Tavily bills in "credits": a basic search uses 1 credit, an advanced search 2.
    tavily_basic_search_usd: float | None = None
    tavily_advanced_search_usd: float | None = None


class DomainConfig(BaseModel):
    trusted_sources: TrustedSources
    nutrition_defaults: NutritionDefaults
    allergens: Allergens
    pricing: Pricing
    profile_options: ProfileOptions

    @model_validator(mode="after")
    def _files_agree_with_each_other(self) -> "DomainConfig":
        """Catch config mistakes at startup, e.g. a new activity level with no factor."""
        nd, po = self.nutrition_defaults, self.profile_options
        problems = []
        if missing := po.ids("activity_levels") - nd.activity_factors.keys():
            problems.append(f"activity levels without an activity factor: {sorted(missing)}")
        if missing := po.ids("weight_goals") - nd.weight_goal_calorie_pct.keys():
            problems.append(f"weight goals without a calorie_pct: {sorted(missing)}")
        goal_ids = po.ids("weight_goals") | po.ids("extra_goals") | {"default"}
        if unknown := nd.protein_g_per_kg.keys() - goal_ids:
            problems.append(f"protein_g_per_kg has unknown goals: {sorted(unknown)}")
        if missing := po.ids("allergies") - self.allergens.allergens.keys():
            problems.append(f"allergies without keywords in allergens.yaml: {sorted(missing)}")
        if "hypertension" not in po.ids("conditions") or "pregnancy" not in po.ids("conditions"):
            problems.append("conditions must include 'hypertension' and 'pregnancy' (used by safety rules)")
        if problems:
            raise ValueError("Config files disagree: " + "; ".join(problems))
        return self


def _load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a YAML mapping at the top level.")
    return data


def load_domain_config(config_dir: Path) -> DomainConfig:
    """Load and validate all YAML config files. Fails fast at startup if anything is invalid."""
    return DomainConfig(
        trusted_sources=TrustedSources(**_load_yaml(config_dir / "trusted_sources.yaml")),
        nutrition_defaults=NutritionDefaults(**_load_yaml(config_dir / "nutrition_defaults.yaml")),
        allergens=Allergens(**_load_yaml(config_dir / "allergens.yaml")),
        pricing=Pricing(**_load_yaml(config_dir / "pricing.yaml")),
        profile_options=ProfileOptions(**_load_yaml(config_dir / "profile_options.yaml")),
    )
