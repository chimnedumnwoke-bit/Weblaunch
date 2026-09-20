"""Config loader and schemas for config/*.yaml (spec §0.4, §20; CLAUDE.md "config over code").

Every file under ``config/`` is validated against a Pydantic v2 schema with ``extra="forbid"``,
so a typo or a stray key is a startup failure, not a silent no-op. :func:`load_config` aggregates
every validation error across every file before raising, so a single run reports everything wrong
at once. Nothing here has a default lenient fallback: invalid or missing config MUST abort
startup (spec §0.4, M0 acceptance criterion).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


class ConfigError(Exception):
    """Raised when one or more config files fail validation. Carries every error found."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        message = "Invalid configuration — startup aborted:\n" + "\n".join(
            f"  - {e}" for e in errors
        )
        super().__init__(message)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# config/models.yaml
# ---------------------------------------------------------------------------


class ModelRole(_Strict):
    model: str = Field(min_length=1)
    max_tokens: int = Field(gt=0)
    temperature: float = Field(ge=0.0, le=1.0)


class LLMDataPolicy(_Strict):
    confirmed: bool
    reviewed_by: str | None = None
    reviewed_at: str | None = None
    notes: str = ""


class EmbeddingsConfig(_Strict):
    provider: str
    model: str
    dim: int = Field(gt=0)


class PricingRef(_Strict):
    file: str


class ModelsConfig(_Strict):
    roles: dict[str, ModelRole]
    llm_data_policy: LLMDataPolicy
    embeddings: EmbeddingsConfig
    pricing: PricingRef

    @model_validator(mode="after")
    def verifier_must_differ_from_extractor(self) -> ModelsConfig:
        # Spec §10.3 step 4 / §20.1 comment: the verifier MUST use a different model than the
        # extractor, so independent re-extraction is not just the same model checking itself.
        extractor = self.roles.get("extractor")
        verifier = self.roles.get("verifier")
        if extractor is not None and verifier is not None and extractor.model == verifier.model:
            raise ValueError(
                "roles.verifier.model must differ from roles.extractor.model (spec §10.3)"
            )
        return self


# ---------------------------------------------------------------------------
# config/confidence.yaml
# ---------------------------------------------------------------------------


class DirectnessConfig(_Strict):
    ENTAILED: float = Field(ge=0.0, le=1.0)
    PARTIAL: float = Field(ge=0.0, le=1.0)


class VerifiedThresholds(_Strict):
    band_a_min_s: float = Field(ge=0.0, le=1.0)
    bands_bc_min_clusters: int = Field(ge=1)
    bands_bc_min_support: float = Field(ge=0.0, le=1.0)


class ConfidenceCaps(_Strict):
    bands_de_only: float = Field(ge=0.0, le=1.0)
    principal_report: float = Field(ge=0.0, le=1.0)


class ConfidenceBands(_Strict):
    HIGH: float = Field(ge=0.0, le=1.0)
    MEDIUM: float = Field(ge=0.0, le=1.0)
    LOW: float = Field(ge=0.0, le=1.0)


class AnalysisDecay(_Strict):
    assumption_decay: float = Field(ge=0.0, le=1.0)


class FreshnessConfig(_Strict):
    fresh_below_ttl_fraction: float = Field(gt=0.0, le=1.0)


class ConfidenceConfig(_Strict):
    directness: DirectnessConfig
    support_cap: float = Field(gt=0.0, le=1.0)
    contradiction_penalty: float = Field(ge=0.0, le=1.0)
    verified: VerifiedThresholds
    caps: ConfidenceCaps
    bands: ConfidenceBands
    analysis: AnalysisDecay
    conflict_open_if_contra_cluster_s_at_least: float = Field(ge=0.0, le=1.0)
    freshness: FreshnessConfig


# ---------------------------------------------------------------------------
# config/monitoring.yaml
# ---------------------------------------------------------------------------


class CadenceABC(_Strict):
    A: int = Field(gt=0)
    B: int = Field(gt=0)
    C: int = Field(gt=0)


class CadenceAll(_Strict):
    all: int = Field(gt=0)


class CadenceHours(_Strict):
    feed: CadenceABC
    page_diff: CadenceABC
    search: CadenceABC
    staleness: CadenceAll
    internal: CadenceAll


class EntityPriority(_Strict):
    A: float = Field(gt=0.0, le=1.0)
    B: float = Field(gt=0.0, le=1.0)
    C: float = Field(gt=0.0, le=1.0)


class ChangedValueMagnitude(_Strict):
    min: float = Field(ge=0.0, le=1.0)
    max: float = Field(ge=0.0, le=1.0)


class ChangeMagnitude(_Strict):
    NEW: float = Field(ge=0.0, le=1.0)
    NEW_EVIDENCE: float = Field(ge=0.0, le=1.0)
    CONTRADICTION: float = Field(ge=0.0, le=1.0)
    CHANGED_VALUE: ChangedValueMagnitude


class MonitoringRouting(_Strict):
    alert_min: float = Field(ge=0.0, le=1.0)
    digest_min: float = Field(ge=0.0, le=1.0)


class DailyCaps(_Strict):
    fetches: int = Field(gt=0)
    cost_usd: float = Field(gt=0.0)


class MonitoringConfig(_Strict):
    cadence_hours: CadenceHours
    entity_priority: EntityPriority
    change_magnitude: ChangeMagnitude
    routing: MonitoringRouting
    alerts_per_user_per_day: int = Field(gt=0)
    dedupe_window_hours: int = Field(gt=0)
    signal_default_expiry_days: int = Field(gt=0)
    daily_caps: DailyCaps

    @model_validator(mode="after")
    def routing_thresholds_ordered(self) -> MonitoringConfig:
        if self.routing.digest_min > self.routing.alert_min:
            raise ValueError("routing.digest_min must be <= routing.alert_min (spec §14.5)")
        return self


# ---------------------------------------------------------------------------
# config/mandate_profile.yaml
# ---------------------------------------------------------------------------


class Geographies(_Strict):
    primary: list[str]
    secondary: list[str]


class MandateProfileConfig(_Strict):
    business_lines: list[str]
    sectors: list[str]
    geographies: Geographies
    indicative_size_bands_usd: Any
    excluded: Any


# ---------------------------------------------------------------------------
# config/recursion.yaml
# ---------------------------------------------------------------------------


class RecursionDefaults(_Strict):
    max_depth: int = Field(gt=0)
    hard_max_depth: int = Field(gt=0)
    max_tool_calls: int = Field(gt=0)
    max_entities: int = Field(gt=0)
    max_cost_usd: float = Field(gt=0.0)
    max_wall_minutes: int = Field(gt=0)
    max_task_calls: int = Field(gt=0)
    stop_if_new_relevant_claims_in_last_30_calls_below: int = Field(ge=0)

    @model_validator(mode="after")
    def depth_ordering(self) -> RecursionDefaults:
        if self.max_depth > self.hard_max_depth:
            raise ValueError("defaults.max_depth must be <= defaults.hard_max_depth (spec §12.3)")
        return self


class RecursionThresholds(_Strict):
    enqueue: float = Field(ge=0.0, le=1.0)
    auto_run: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def auto_run_above_enqueue(self) -> RecursionThresholds:
        if self.auto_run < self.enqueue:
            raise ValueError("thresholds.auto_run must be >= thresholds.enqueue (spec §12.3)")
        return self


class RecursionWeights(_Strict):
    link_strength: float
    deal_relevance: float
    novelty: float
    gap_fill: float
    cost: float


class RelevanceMap(_Strict):
    direct: float = Field(ge=0.0, le=1.0)
    adjacent: float = Field(ge=0.0, le=1.0)
    background: float = Field(ge=0.0, le=1.0)


class RecursionConfig(_Strict):
    defaults: RecursionDefaults
    thresholds: RecursionThresholds
    weights: RecursionWeights
    edge_type_weights: dict[str, float]
    fanout_caps_per_entity: dict[str, int]
    requires_approval: list[Any]
    relevance_map: RelevanceMap


# ---------------------------------------------------------------------------
# config/tiers.yaml
# ---------------------------------------------------------------------------


class TierSpec(_Strict):
    label: str
    band: str = Field(pattern="^[A-E]$")
    weight: float = Field(ge=0.0, le=1.0)


class TiersConfig(_Strict):
    tiers: dict[str, TierSpec]


# ---------------------------------------------------------------------------
# config/predicates.yaml
# ---------------------------------------------------------------------------


class PredicateSpec(_Strict):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    s: list[str]
    o: list[str] = Field(default_factory=list)
    value: dict[str, str] | None = None
    tv: bool = False
    ttl: int | None = Field(default=None, alias="ttl", ge=0)
    mat: float = Field(ge=0.0, le=1.0)
    tol: float | None = None
    indep: bool = False
    personal: bool = False
    internal_verifiable: bool = False
    predicate_class: str | None = Field(default=None, alias="class")


class PredicatesConfig(_Strict):
    predicates: dict[str, PredicateSpec]


# ---------------------------------------------------------------------------
# config/entity_types.yaml
# ---------------------------------------------------------------------------


class EntityTypeSpec(_Strict):
    subtypes: list[str]
    notes: str = ""


class EntityTypesConfig(_Strict):
    entity_types: dict[str, EntityTypeSpec]


# ---------------------------------------------------------------------------
# config/approvals.yaml
# ---------------------------------------------------------------------------


class ApprovalSpec(_Strict):
    trigger: str
    who_may_approve: list[str] = Field(min_length=1)
    expiry_days: int | None = None


class ApprovalsConfig(_Strict):
    approvals: dict[str, ApprovalSpec]


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

_SCHEMAS: dict[str, type[BaseModel]] = {
    "models.yaml": ModelsConfig,
    "confidence.yaml": ConfidenceConfig,
    "monitoring.yaml": MonitoringConfig,
    "mandate_profile.yaml": MandateProfileConfig,
    "recursion.yaml": RecursionConfig,
    "tiers.yaml": TiersConfig,
    "predicates.yaml": PredicatesConfig,
    "entity_types.yaml": EntityTypesConfig,
    "approvals.yaml": ApprovalsConfig,
}


class ScoutConfig(BaseModel):
    """Every validated config file, held together for the lifetime of the process."""

    models: ModelsConfig
    confidence: ConfidenceConfig
    monitoring: MonitoringConfig
    mandate_profile: MandateProfileConfig
    recursion: RecursionConfig
    tiers: TiersConfig
    predicates: PredicatesConfig
    entity_types: EntityTypesConfig
    approvals: ApprovalsConfig


_ATTR_BY_FILENAME = {
    "models.yaml": "models",
    "confidence.yaml": "confidence",
    "monitoring.yaml": "monitoring",
    "mandate_profile.yaml": "mandate_profile",
    "recursion.yaml": "recursion",
    "tiers.yaml": "tiers",
    "predicates.yaml": "predicates",
    "entity_types.yaml": "entity_types",
    "approvals.yaml": "approvals",
}


def _load_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_config(config_dir: Path | str = DEFAULT_CONFIG_DIR) -> ScoutConfig:
    """Load and validate every known file in ``config_dir``.

    Raises :class:`ConfigError` with every problem found (missing file, unparsable YAML,
    schema violation) if anything is wrong. Never returns a partially-valid config.
    """
    config_dir = Path(config_dir)
    errors: list[str] = []
    validated: dict[str, BaseModel] = {}

    for filename, schema in _SCHEMAS.items():
        path = config_dir / filename
        if not path.exists():
            errors.append(f"{filename}: file not found at {path}")
            continue
        try:
            raw = _load_yaml(path)
        except yaml.YAMLError as exc:
            errors.append(f"{filename}: could not parse YAML — {exc}")
            continue
        if raw is None:
            errors.append(f"{filename}: file is empty")
            continue
        try:
            validated[_ATTR_BY_FILENAME[filename]] = schema.model_validate(raw)
        except Exception as exc:  # pydantic.ValidationError and friends
            errors.append(f"{filename}: {exc}")

    if errors:
        raise ConfigError(errors)

    return ScoutConfig.model_validate(validated)
