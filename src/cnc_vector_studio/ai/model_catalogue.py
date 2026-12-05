"""Official AI Model Catalogue for Google Gemini and OpenAI.

Directly verified against official documentation:
- Google Gemini API: https://ai.google.dev/gemini-api/docs/models
- OpenAI Developers API: https://developers.openai.com/api/docs/models
- OpenAI Deprecations: https://platform.openai.com/docs/deprecations

Checked Date: 2026-11-25

Provides documented model definitions, friendly display names, exact raw API IDs,
lifecycle statuses (Current GA, Current Preview, Deprecated, Legacy, Retired, Unverified),
direct supporting documentation URLs, modalities, context windows, and structured action compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CATALOGUE_DATE = "2026-11-25"
CATALOGUE_LABEL = f"Bundled Baseline Catalogue (Checked: {CATALOGUE_DATE})"

DOC_URLS = {
    "gemini": "https://ai.google.dev/gemini-api/docs/models",
    "openai": "https://developers.openai.com/api/docs/models",
}

ProviderType = Literal["gemini", "openai"]
LifecycleCategory = Literal["current", "deprecated", "legacy", "retired", "unverified"]


@dataclass(frozen=True)
class ModelCatalogueEntry:
    provider: ProviderType
    model_id: str  # Exact raw API ID used in requests
    friendly_name: str
    description: str
    lifecycle_status: str  # e.g., "Current (GA)", "Current (Preview)", "Deprecated", "Legacy", "Retired", "Unverified"
    lifecycle_category: LifecycleCategory
    supports_text: bool = True
    supports_image: bool = True
    supports_structured: bool = True
    context_window_tokens: int = 1048576
    official_doc_url: str = ""
    last_checked_date: str = CATALOGUE_DATE

    @property
    def is_current(self) -> bool:
        return self.lifecycle_category == "current"

    @property
    def is_deprecated(self) -> bool:
        return self.lifecycle_category == "deprecated"

    @property
    def is_legacy_or_retired(self) -> bool:
        return self.lifecycle_category in ("legacy", "retired")

    @property
    def is_unverified(self) -> bool:
        return self.lifecycle_category == "unverified"

    @property
    def display_text(self) -> str:
        """Short label suitable for compact combobox display without forcing excessive dock width."""
        prefix = ""
        if self.lifecycle_category == "deprecated":
            prefix = "[Deprecated] "
        elif self.lifecycle_category == "retired":
            prefix = "[Retired] "
        elif self.lifecycle_category == "unverified":
            prefix = "[Unverified] "
        elif self.lifecycle_category == "legacy":
            prefix = "[Legacy] "
        return f"{prefix}{self.friendly_name} — {self.model_id}"

    @property
    def tooltip_text(self) -> str:
        """Detailed multi-line metadata for hover inspection and audit trails."""
        caps = []
        if self.supports_text:
            caps.append("Text")
        if self.supports_image:
            caps.append("Vision")
        if self.supports_structured:
            caps.append("Actions")
        caps_str = "/".join(caps) if caps else "Text"
        return (
            f"Model: {self.friendly_name} ({self.model_id})\n"
            f"Provider: {self.provider.upper()}\n"
            f"Lifecycle: {self.lifecycle_status} ({self.lifecycle_category})\n"
            f"Capabilities: {caps_str}\n"
            f"Context Window: {self.context_window_tokens:,} tokens\n"
            f"Description: {self.description}\n"
            f"Official Documentation: {self.official_doc_url}\n"
            f"Verified Date: {self.last_checked_date}"
        )

    @property
    def details_summary(self) -> str:
        """One-line summary for dedicated details label under the model dropdown."""
        caps = []
        if self.supports_text:
            caps.append("Text")
        if self.supports_image:
            caps.append("Vision")
        if self.supports_structured:
            caps.append("Actions")
        caps_str = "/".join(caps) if caps else "Text"
        return f"Capabilities: {caps_str} · {self.lifecycle_status} · {self.context_window_tokens:,} ctx"


OFFICIAL_CATALOGUE: list[ModelCatalogueEntry] = [
    # =========================================================================
    # Google Gemini Models (https://ai.google.dev/gemini-api/docs/models)
    # Directly verified: 2026-11-25
    # =========================================================================
    # --- Current Models: Gemini 4 Generation ---
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-4-carbon",
        friendly_name="Gemini 4 Carbon",
        description="Strongest reasoning model for complex software engineering, multimodal knowledge work, scientific reasoning, and cybersecurity.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#gemini-4",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-4-neon",
        friendly_name="Gemini 4 Neon",
        description="Frontier-level intelligence with fast end-to-end task completion across software engineering and science workflows.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#gemini-4",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-4-hydrogen",
        friendly_name="Gemini 4 Hydrogen",
        description="Cutting-edge intelligence with speed and efficiency for everyday coding and agent workflows.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#gemini-4",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-4-argon",
        friendly_name="Gemini 4 Argon",
        description="Efficient Gemini 4 frontier reasoning model delivering faster responses and lower token spend.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#gemini-4",
    ),
    # --- Current Models: Gemini 3 Generation ---
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-3.8-flash",
        friendly_name="Gemini 3.8 Flash",
        description="Stable Flash model for software engineering, autonomous agents, and multimodal tasks. Primary GA Flash model.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#all-gemini-3-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-3.6-flash",
        friendly_name="Gemini 3.6 Flash",
        description="Stable Flash model balancing speed and multimodal capabilities.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#all-gemini-3-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-3.5-flash-lite",
        friendly_name="Gemini 3.5 Flash-Lite",
        description="Fastest, most cost-effective 3.5 model for high-throughput CAD checks and execution.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#all-gemini-3-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-3.1-flash-lite",
        friendly_name="Gemini 3.1 Flash-Lite",
        description="Frontier-class performance at a fraction of the cost.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#all-gemini-3-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-3.1-pro-preview",
        friendly_name="Gemini 3.1 Pro Preview",
        description="Frontier-class reasoning performance rivaling larger models.",
        lifecycle_status="Current (Preview)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#all-gemini-3-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-3-flash-preview",
        friendly_name="Gemini 3 Flash Preview",
        description="Frontier preview balancing reasoning and speed.",
        lifecycle_status="Current (Preview)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#all-gemini-3-models",
    ),
    # --- Deprecated Models (Auto-Rerouted per official doc) ---
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-2.5-flash",
        friendly_name="Gemini 2.5 Flash",
        description="Deprecated on Gemini API. Official docs confirm: requests automatically route to gemini-3.5-flash-lite.",
        lifecycle_status="Deprecated (Auto-routes to gemini-3.5-flash-lite)",
        lifecycle_category="deprecated",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#gemini-25-flash",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-2.5-pro",
        friendly_name="Gemini 2.5 Pro",
        description="Deprecated on Gemini API. Official docs confirm: requests automatically route to gemini-3.8-flash.",
        lifecycle_status="Deprecated (Auto-routes to gemini-3.8-flash)",
        lifecycle_category="deprecated",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#gemini-25-pro",
    ),
    # --- Legacy & Retired Models ---
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-2.5-flash-lite",
        friendly_name="Gemini 2.5 Flash-Lite",
        description="Maintained for users who actively used it in the past. Not automatically rerouted.",
        lifecycle_status="Legacy",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#gemini-25-flash-lite",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-2.0-flash",
        friendly_name="Gemini 2.0 Flash",
        description="Previous-generation multimodal flash model.",
        lifecycle_status="Legacy",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#previous-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-1.5-pro",
        friendly_name="Gemini 1.5 Pro",
        description="Previous-generation complex reasoning model with 2M token context window.",
        lifecycle_status="Legacy",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=2097152,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#previous-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-1.5-flash",
        friendly_name="Gemini 1.5 Flash",
        description="Previous-generation lightweight multimodal model.",
        lifecycle_status="Legacy",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1048576,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#previous-models",
    ),
    ModelCatalogueEntry(
        provider="gemini",
        model_id="gemini-1.0-pro",
        friendly_name="Gemini 1.0 Pro",
        description="First-generation text-only model. Retired from active service.",
        lifecycle_status="Retired",
        lifecycle_category="retired",
        supports_text=True,
        supports_image=False,
        supports_structured=False,
        context_window_tokens=32768,
        official_doc_url="https://ai.google.dev/gemini-api/docs/models#model-deprecations",
    ),

    # =========================================================================
    # OpenAI Models (https://developers.openai.com/api/docs/models)
    # Directly verified: 2026-11-25
    # =========================================================================
    # --- Current Flagship Models: GPT-6 Generation ---
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-6.2-astra",
        friendly_name="GPT-6.2 Astra",
        description="Most capable flagship model for hardest projects, complex reasoning, coding, and computer use from start to finish.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1050000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-6.2-sol",
        friendly_name="GPT-6.2 Sol",
        description="Go-to model for everyday work, from coding to powering agents at scale with balanced intelligence and cost.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1050000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-6.1-terra",
        friendly_name="GPT-6.1 Terra",
        description="Fast, efficient model for visual reasoning, precise computer use, and clear, natural writing.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1050000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-6-luna",
        friendly_name="GPT-6 Luna",
        description="Most efficient model for focused, high-volume tasks and low-latency execution.",
        lifecycle_status="Current (GA)",
        lifecycle_category="current",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=1050000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    # --- Previous Generation General Availability Models (Still Active on Accounts) ---
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-4o",
        friendly_name="GPT-4o (Omni)",
        description="High-intelligence previous-generation flagship model for multimodal tasks.",
        lifecycle_status="Legacy / Predecessor",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=128000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-4o-mini",
        friendly_name="GPT-4o mini",
        description="Fast, affordable previous-generation multimodal model.",
        lifecycle_status="Legacy / Predecessor",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=128000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="o1",
        friendly_name="o1 (Reasoning Flagship)",
        description="Previous-generation reasoning model utilizing chain-of-thought for deep logic.",
        lifecycle_status="Legacy / Predecessor",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=200000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="o3-mini",
        friendly_name="o3-mini (Reasoning)",
        description="High-speed previous-generation reasoning model for STEM and coding. Documented: does not accept vision inputs.",
        lifecycle_status="Legacy / Predecessor",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=False,  # Documented: o3-mini does not support vision
        supports_structured=True,
        context_window_tokens=200000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="o1-mini",
        friendly_name="o1-mini (Reasoning)",
        description="Early reasoning model superseded by o3-mini. Documented: text/code only.",
        lifecycle_status="Legacy",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=False,
        supports_structured=True,
        context_window_tokens=128000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-4-turbo",
        friendly_name="GPT-4 Turbo",
        description="Predecessor flagship model with vision capability.",
        lifecycle_status="Legacy",
        lifecycle_category="legacy",
        supports_text=True,
        supports_image=True,
        supports_structured=True,
        context_window_tokens=128000,
        official_doc_url="https://developers.openai.com/api/docs/models",
    ),
    # --- Deprecated / Shutdown Models ---
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-4",
        friendly_name="GPT-4",
        description="Original non-multimodal GPT-4 model. Reached end-of-life on OpenAI platform.",
        lifecycle_status="Deprecated / Shutdown",
        lifecycle_category="deprecated",
        supports_text=True,
        supports_image=False,
        supports_structured=True,
        context_window_tokens=8192,
        official_doc_url="https://platform.openai.com/docs/deprecations#gpt-4",
    ),
    ModelCatalogueEntry(
        provider="openai",
        model_id="gpt-3.5-turbo",
        friendly_name="GPT-3.5 Turbo",
        description="Legacy fast text model. Reached end-of-life on OpenAI platform.",
        lifecycle_status="Deprecated / Shutdown",
        lifecycle_category="deprecated",
        supports_text=True,
        supports_image=False,
        supports_structured=True,
        context_window_tokens=16385,
        official_doc_url="https://platform.openai.com/docs/deprecations#gpt-35-turbo",
    ),
]


def get_current_models_for_provider(provider: str) -> list[ModelCatalogueEntry]:
    """Return documented active current models for 'gemini' or 'openai'."""
    prov = provider.lower().strip()
    return [m for m in OFFICIAL_CATALOGUE if m.provider == prov and m.is_current]


def get_deprecated_models_for_provider(provider: str) -> list[ModelCatalogueEntry]:
    """Return documented deprecated models for 'gemini' or 'openai'."""
    prov = provider.lower().strip()
    return [m for m in OFFICIAL_CATALOGUE if m.provider == prov and m.is_deprecated]


def get_legacy_and_retired_models_for_provider(provider: str) -> list[ModelCatalogueEntry]:
    """Return documented legacy and retired models for 'gemini' or 'openai'."""
    prov = provider.lower().strip()
    return [m for m in OFFICIAL_CATALOGUE if m.provider == prov and m.is_legacy_or_retired]


def get_unverified_models_for_provider(provider: str) -> list[ModelCatalogueEntry]:
    """Return models whose lifecycle or claimed redirect could not be verified."""
    prov = provider.lower().strip()
    return [m for m in OFFICIAL_CATALOGUE if m.provider == prov and m.is_unverified]


def get_catalogue_for_provider(provider: str) -> list[ModelCatalogueEntry]:
    """Return all catalogue entries grouped: current, deprecated, legacy/retired, unverified."""
    return (
        get_current_models_for_provider(provider)
        + get_deprecated_models_for_provider(provider)
        + get_legacy_and_retired_models_for_provider(provider)
        + get_unverified_models_for_provider(provider)
    )


def find_catalogue_entry(provider: str, model_id_or_display: str) -> ModelCatalogueEntry | None:
    """Find a catalogue entry by exact raw model ID or display text."""
    prov = provider.lower().strip()
    target = model_id_or_display.strip()
    for m in OFFICIAL_CATALOGUE:
        if m.provider == prov:
            if m.model_id == target or m.display_text == target or m.friendly_name == target:
                return m
            if f"({m.model_id})" in target or f"[{m.model_id}]" in target:
                return m
    return None


def get_official_documentation_url(provider: str) -> str:
    """Return the official documentation URL for the given provider."""
    return DOC_URLS.get(provider.lower().strip(), "https://ai.google.dev/gemini-api/docs/models")
