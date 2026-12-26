"""Validated configuration; credentials never enter the analysis fingerprint."""

import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from elliottwaver.data.router import route_symbol
from elliottwaver.data.us_index_series import validate_reference_tools
from elliottwaver.errors import InputError
from elliottwaver.schemas.classical_guidance import GuidelineId
from elliottwaver.schemas.index_plan import IndexSizingInput
from elliottwaver.schemas.market import ContinuousCalendar, USSessionMode, USSIPAccess, USSIPClock
from elliottwaver.timeframes import IntradayTimeframe, Timeframe, normalize_timeframe
from elliottwaver.util import canonical_json, digest


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


class ContinuousInstrumentConfig(Section):
    adapter: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=40)
    venue: str = Field(min_length=1)
    product: str = Field(min_length=1)
    source_id: str = ""
    quote_currency: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,15}$")
    tick_size: float = Field(gt=0)
    volume_unit: str = Field(default="unknown", min_length=1)
    name: str = ""
    calendar: ContinuousCalendar = Field(default_factory=ContinuousCalendar)
    intraday_history_days: int = Field(21, ge=1, le=90)
    options: dict[str, object] = Field(default_factory=dict)

    @property
    def uses_plugin(self) -> bool:
        return self.adapter not in {"coinbase", "csv"}

    @model_validator(mode="after")
    def plugin_source_id(self):
        if self.uses_plugin:
            if not self.source_id.strip():
                raise ValueError("third-party continuous adapters require a non-secret source_id")
            try:
                canonical_json(self.options)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "third-party continuous adapter options must be serializable"
                ) from exc
        return self


class AnalysisConfig(Section):
    timeframe: Timeframe = "1d"
    engine_profile: Literal["classic_v4", "hierarchical_v1", "classical_v1"] = "classic_v4"
    top_k: int = Field(3, ge=1, le=20)
    history_years: int = Field(5, ge=1, le=20)
    min_anchor_bars: int = Field(60, ge=6)
    max_analysis_bars: int = Field(600, ge=60, le=5000)
    max_anchors: int = Field(4, ge=1, le=8)
    anchor_mode: Literal["recent", "spread"] = "recent"
    warmup_bars: int = Field(130, ge=26)
    scales: tuple[float, ...] = (1.4, 2.4, 3.8)
    macro_scale: float = Field(4.0, gt=0)

    @field_validator("timeframe", mode="before")
    @classmethod
    def normalize_period(cls, value):
        return normalize_timeframe(value)

    @model_validator(mode="after")
    def bounds(self):
        if not self.scales or len(self.scales) > 8 or any(k <= 0 for k in self.scales):
            raise ValueError("scales must contain 1–8 positive thresholds")
        if len(set(self.scales)) != len(self.scales):
            raise ValueError("scales must be unique")
        if self.min_anchor_bars > self.max_analysis_bars:
            raise ValueError("min_anchor_bars exceeds max_analysis_bars")
        return self


CLASSICAL_STRATIFIED_ID = "root-retention-stratified-v1"


class SearchConfig(Section):
    beam_width: int = Field(128, ge=1, le=1024)
    max_expansions: int = Field(50000, ge=1, le=1000000)
    max_bridge_intervals: int = Field(5, ge=1, le=21)
    max_subwave_depth: int = Field(0, ge=0, le=2)
    classical_max_candidates: int = Field(6000, ge=1, le=50000)
    classical_max_exact_parent_links: int = Field(24000, ge=1, le=200000)
    classical_interval_cache_weight: int = Field(40000, ge=0, le=400000)
    classical_retention_policy: Literal["first_seen", "stratified_v1"] = "first_seen"

    @field_validator("max_bridge_intervals")
    @classmethod
    def odd_bridge_intervals(cls, value):
        if value % 2 == 0:
            raise ValueError("max_bridge_intervals must be odd")
        return value


ScoringProfile = Literal["ew_score_v1", "ew_score_v2"]


class ScoringConfig(Section):
    profile: ScoringProfile = "ew_score_v2"
    min_quality: float = Field(40, ge=0, le=100)
    unclear_below: float = Field(45, ge=0, le=100)
    min_coverage: float = Field(0.70, ge=0, le=1)
    temperature: float = Field(12, gt=0)


class ClassicalGuidanceConfig(Section):
    disabled: tuple[GuidelineId, ...] = ()
    appearance_rank_weight: float = Field(0, ge=0, le=5, exclude_if=lambda value: value == 0)

    @field_validator("disabled")
    @classmethod
    def stable_clause_order(cls, value: tuple[GuidelineId, ...]) -> tuple[GuidelineId, ...]:
        return tuple(sorted(set(value)))


DEFAULT_DELAYED_ACCESS_BUFFER_MINUTES = 20


class DataConfig(Section):
    us_feed: Literal["sip", "iex"] = "sip"
    us_equity_feed: Literal["alpaca", "yahoo"] = "alpaca"
    us_session: USSessionMode = Field("auto", exclude_if=lambda value: value == "auto")
    us_index_feed: Literal["", "massive-index", "yahoo-index"] = ""
    us_index_night_tools: dict[str, str] = Field(default_factory=dict, exclude_if=lambda v: not v)
    cn_equity_intraday_feed: Literal[
        "sina", "tushare-cn-equity", "tencent-cn-equity", "baostock"
    ] = "sina"
    cn_index_intraday_feed: Literal["", "tushare-cn-index", "tencent-cn-index"] = ""
    cn_index_daily_backup_evidence: dict[str, Path] = Field(default_factory=dict)
    request_timeout_seconds: float = Field(20, gt=0, le=60)
    max_attempts: int = Field(3, ge=1, le=5)
    total_fetch_deadline_seconds: float = Field(120, gt=0, le=600)
    max_requests_per_second: float = Field(2, gt=0, le=8)
    delayed_access_buffer_minutes: int = Field(DEFAULT_DELAYED_ACCESS_BUFFER_MINUTES, ge=15, le=120)
    us_realtime_sip_delay_minutes: int | None = Field(
        None, strict=True, ge=0, le=14, exclude_if=lambda value: value is None
    )
    cache_ttl_seconds: int = Field(21600, ge=0)
    tencent_max_pages: int = Field(20, ge=1, le=200)

    @field_validator("us_index_night_tools")
    @classmethod
    def valid_native_index_tools(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_reference_tools(value)

    def sip_clock(self, access: USSIPAccess = "DELAYED_SIP") -> USSIPClock | None:
        delay = (
            self.us_realtime_sip_delay_minutes
            if access == "REALTIME_SIP"
            else self.delayed_access_buffer_minutes
        )
        return USSIPClock(access=access, nominal_delay_minutes=delay) if delay is not None else None


class IndexGuidanceConfig(Section):
    enabled: bool = True
    short_sessions: int = Field(5, ge=2, le=5)
    swing_sessions: int = Field(20, ge=10, le=30)
    activation_sessions: int = Field(2, ge=1, le=5)
    daily_receipt_grace_minutes: int = Field(5, ge=0, le=120)
    daily_trigger: Literal["close"] = "close"
    near_atr: float = Field(0.5, ge=0)
    max_chase_atr: float = Field(0.5, gt=0)
    near_tie_score: float = Field(3.0, ge=0, le=100)
    near_tie_min_coverage: float = Field(0.7, ge=0, le=1)
    sizing: dict[str, IndexSizingInput] = Field(default_factory=dict)
    market_context: bool = True
    event_context: bool = True
    references: dict[str, str] = Field(default_factory=dict)
    context_files: dict[str, Path] = Field(default_factory=dict)
    context_sessions: int = Field(20, ge=2, le=60)
    min_volatility_windows: int = Field(20, ge=2, le=500)
    breadth_min_coverage: float = Field(0.7, ge=0, le=1)
    intraday_tracking: bool = True
    intraday_trigger_timeframe: IntradayTimeframe = "15m"
    intraday_trigger: Literal["TOUCH", "CLOSE", "RETEST"] = "CLOSE"
    equity_independent_policy: Literal[
        "OBSERVATION_ONLY", "INDEPENDENT_LONG", "INDEPENDENT_BIDIRECTIONAL"
    ] = Field("OBSERVATION_ONLY", exclude_if=lambda value: value == "OBSERVATION_ONLY")
    retest_tolerance_points: float = Field(0, ge=0)
    intraday_max_age_minutes: int = Field(45, ge=15, le=240)
    background_max_age_minutes: int = Field(180, ge=60, le=480)
    volume_history_sessions: int = Field(20, ge=3, le=60)
    min_volume_sessions: int = Field(5, ge=3, le=60)

    @model_validator(mode="after")
    def volume_window(self):
        if self.min_volume_sessions > self.volume_history_sessions:
            raise ValueError("minimum volume sessions exceeds the history window")
        return self

    @property
    def policy_hash(self) -> str:
        return self.policy_hash_for(DEFAULT_DELAYED_ACCESS_BUFFER_MINUTES)

    def policy_hash_for(self, daily_buffer_minutes: int, *, previous_pool: bool = False) -> str:
        fields = {
            "short_sessions",
            "swing_sessions",
            "activation_sessions",
            "daily_receipt_grace_minutes",
            "daily_trigger",
            "near_atr",
            "max_chase_atr",
            "near_tie_score",
            "near_tie_min_coverage",
        }
        return digest(
            [
                "single-index-daily-v2" if previous_pool else "single-index-daily-pool-v3",
                self.model_dump(include=fields),
                daily_buffer_minutes,
            ]
        )

    def competing_score(self, primary: float, candidate: float, coverage: float) -> bool:
        return coverage >= self.near_tie_min_coverage and (
            abs(Decimal(str(primary)) - Decimal(str(candidate)))
            <= Decimal(str(self.near_tie_score))
        )


class CacheConfig(Section):
    directory: Path = Path(".cache/elliottwaver")


class RetentionConfig(Section):
    enabled: bool = True


class OutputConfig(Section):
    directory: Path = Path("reports")
    formats: tuple[Literal["html", "md", "png"], ...] = ("html", "md")
    brief_charts: bool = Field(False, exclude_if=lambda value: not value)
    retention: RetentionConfig = Field(
        default_factory=RetentionConfig, exclude_if=lambda value: value.enabled
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ELLIOTTWAVER_",
        env_nested_delimiter="__",
        extra="forbid",
        allow_inf_nan=False,
        frozen=True,
    )
    schema_version: Literal[1] = 1
    default_index: str | None = None
    continuous_instruments: dict[str, ContinuousInstrumentConfig] = Field(default_factory=dict)
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    classical_guidance: ClassicalGuidanceConfig = Field(default_factory=ClassicalGuidanceConfig)
    data: DataConfig = Field(default_factory=DataConfig)
    index_guidance: IndexGuidanceConfig = Field(default_factory=IndexGuidanceConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)

    @field_validator("continuous_instruments")
    @classmethod
    def valid_continuous_symbols(cls, value):
        for code in value:
            if re.fullmatch(r"[A-Z0-9][A-Z0-9_.-]{0,39}", code) is None:
                raise ValueError(f"invalid continuous instrument code {code!r}")
            try:
                existing = route_symbol(code)
            except InputError:
                continue
            if existing.asset_type == "INDEX" or existing.market == "CN":
                raise ValueError(
                    f"continuous instrument code {code!r} conflicts with {existing.instrument_id}"
                )
        return value

    @model_validator(mode="after")
    def separate_night_tools(self):
        conflicts = (
            set(self.data.us_index_night_tools.values()) & self.continuous_instruments.keys()
        )
        if conflicts:
            raise ValueError(
                f"US reference ETFs shadowed by continuous instruments: {sorted(conflicts)}"
            )
        return self

    @property
    def index_guidance_policy_hash(self) -> str:
        return self.index_guidance.policy_hash_for(self.data.delayed_access_buffer_minutes)

    @property
    def computation_hash(self) -> str:
        top_k = (
            AnalysisConfig.model_fields["top_k"].default
            if self.analysis.engine_profile == "classical_v1"
            else self.analysis.top_k
        )
        return self.computation_hash_at_display_limit(top_k)

    def computation_hash_at_display_limit(self, top_k: int) -> str:
        """Reconstruct a pre-pool archive identity using the same analytical settings."""
        analysis = {**self.analysis.model_dump(), "top_k": top_k}
        search = self.search.model_dump()
        if self.search.classical_retention_policy == "first_seen":
            search.pop("classical_retention_policy")  # Keep existing archives comparable.
        # The classic profile must keep the exact 0.2.1 configuration identity.
        if self.analysis.engine_profile == "classic_v4":
            analysis.pop("engine_profile", None)
        if self.analysis.engine_profile != "classical_v1":
            search = {
                key: value for key, value in search.items() if not key.startswith("classical_")
            }
        return digest(
            {
                "schema_version": self.schema_version,
                "analysis": analysis,
                "search": search,
                "scoring": self.scoring,
                **(
                    {"classical_guidance": self.classical_guidance}
                    if self.analysis.engine_profile == "classical_v1"
                    else {}
                ),
            }
        )


def large_degree_settings(settings: Settings) -> Settings:
    """Search wider for counts whose endpoints are separated by many pivots."""
    search = settings.search.model_copy(
        update={
            "max_bridge_intervals": 21,
            "beam_width": 512,
            "max_expansions": 200000,
        }
    )
    return settings.model_copy(update={"search": search})


def long_term_settings(settings: Settings) -> Settings:
    """Use the full 20-year window, wider search and subwave certification."""
    analysis = settings.analysis.model_copy(
        update={
            "timeframe": "1w",
            "history_years": 20,
            "max_analysis_bars": 5000,
            "max_anchors": 8,
            "anchor_mode": "spread",
            "top_k": 8,
        }
    )
    settings = large_degree_settings(settings.model_copy(update={"analysis": analysis}))
    search = settings.search.model_copy(update={"max_subwave_depth": 1})
    return settings.model_copy(update={"search": search})


def read_settings_values(path: Path | None) -> dict:
    try:
        values = yaml.safe_load(path.read_text(encoding="utf-8")) if path else {}
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise ValueError("configuration must be a mapping")
        return values
    except (ValueError, OSError, yaml.YAMLError) as exc:
        raise InputError(f"Invalid configuration: {exc}") from exc


def settings_from_values(values: dict) -> Settings:
    try:
        # Environment takes precedence over YAML constructor values.
        defaults = Settings(**values)
        values = values.copy()
        env = Settings()
        override = {k: env.model_dump()[k] for k in env.model_fields_set}
        for key, value in override.items():
            if (
                isinstance(value, dict)
                and isinstance(values.get(key), dict)
                and key != "continuous_instruments"
            ):
                fields = getattr(env, key).model_fields_set
                value = {**values[key], **{f: value[f] for f in fields}}
            values[key] = value
        return Settings(**values) if override else defaults
    except ValueError as exc:
        raise InputError(f"Invalid configuration: {exc}") from exc


def load_settings(path: Path | None = None) -> Settings:
    settings = settings_from_values(read_settings_values(path))
    if path is None:
        return settings
    instruments = {}
    for symbol, spec in settings.continuous_instruments.items():
        if spec.adapter == "csv" and isinstance(spec.options.get("path"), str):
            spec = spec.model_copy(
                update={
                    "options": {
                        **spec.options,
                        "path": str(path.resolve().parent / spec.options["path"]),
                    }
                }
            )
        instruments[symbol] = spec
    return settings.model_copy(update={"continuous_instruments": instruments})


def alpaca_credentials() -> tuple[SecretStr, SecretStr]:
    from dotenv import dotenv_values

    local = dotenv_values(".env")
    key = os.environ.get("ALPACA_API_KEY", local.get("ALPACA_API_KEY", ""))
    secret = os.environ.get("ALPACA_API_SECRET", local.get("ALPACA_API_SECRET", ""))
    alias = os.environ.get("ALPACA_SECRET_KEY", local.get("ALPACA_SECRET_KEY", ""))
    if secret and alias and secret != alias:
        raise InputError("ALPACA_API_SECRET and ALPACA_SECRET_KEY conflict")
    if not key or not (secret or alias):
        raise InputError("Set ALPACA_API_KEY and ALPACA_API_SECRET in the environment or .env")
    return SecretStr(key), SecretStr(secret or alias)


def massive_api_key() -> str:
    from dotenv import dotenv_values

    local = dotenv_values(".env")
    token = os.environ.get("MASSIVE_API_KEY", local.get("MASSIVE_API_KEY", ""))
    if not token:
        raise InputError("Set MASSIVE_API_KEY in the environment or .env")
    return token


def tushare_token() -> str:
    from dotenv import dotenv_values

    local = dotenv_values(".env")
    token = os.environ.get("TUSHARE_TOKEN", local.get("TUSHARE_TOKEN", ""))
    if not token:
        raise InputError("Set TUSHARE_TOKEN in the environment or .env")
    return token


def alpaca_asset_endpoint() -> str:
    from dotenv import dotenv_values

    local = dotenv_values(".env")
    value = (
        os.environ.get("ALPACA_API_ENDPOINT", local.get("ALPACA_API_ENDPOINT"))
        or "https://paper-api.alpaca.markets"
    )
    value = value.rstrip("/")
    if value not in {"https://paper-api.alpaca.markets", "https://api.alpaca.markets"}:
        raise InputError("ALPACA_API_ENDPOINT must be an official paper or live Alpaca endpoint")
    return value
