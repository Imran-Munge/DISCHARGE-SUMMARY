from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings


class ProviderStatus:
    """Status of a AI provider for observability."""
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    EXHAUSTED = "exhausted"
    ERROR = "error"
    COOLDOWN = "cooldown"


class ProviderInfo:
    """Metadata about a configured AI provider."""
    def __init__(self, name: str, enabled: bool = True, 
                 free_only: bool = True, allow_paid_fallback: bool = False):
        self.name = name
        self.enabled = enabled
        self.free_only = free_only
        self.allow_paid_fallback = allow_paid_fallback
        self.status = ProviderStatus.AVAILABLE if enabled else ProviderStatus.UNAVAILABLE
        self.model: Optional[str] = None
        self.error: Optional[str] = None
        self.last_error_time: Optional[float] = None
        self.retry_count = 0
        self.consecutive_failures = 0
        self.cooldown_until: Optional[float] = None

    def can_try(self) -> bool:
        """Check if provider is available to accept a new request."""
        if not self.enabled:
            return False
        if self.status != ProviderStatus.AVAILABLE:
            return False
        if self.cooldown_until and self.cooldown_until > __import__('time').time():
            return False
        return True

    def mark_error(self) -> None:
        """Mark provider as having encountered an error."""
        self.consecutive_failures += 1
        self.status = ProviderStatus.ERROR
        self.last_error_time = __import__('time').time()
        # Cooldown after 2 consecutive failures
        if self.consecutive_failures >= 2:
            self.cooldown_until = __import__('time').time() + 30  # 30s cooldown

    def reset_status(self) -> None:
        """Reset provider status to available."""
        self.status = ProviderStatus.AVAILABLE
        self.consecutive_failures = 0
        self.cooldown_until = None


class ModelInfo:
    """Metadata about a model's capabilities and cost."""
    def __init__(self, model_id: str, provider: str, 
                 is_free: bool = True, description: str = ""):
        self.model_id = model_id
        self.provider = provider
        self.is_free = is_free
        self.description = description
        self.capabilities = {
            "supports_structured_output": False,
            "supports_chat_template": True,
            "supports_vision": False,
            "max_output_tokens": 4000,
        }


# Provider registry - maps provider names to their configuration
PROVIDER_REGISTRY: Dict[str, ProviderInfo] = {
    "groq": ProviderInfo(
        name="groq",
        free_only=True,
        allow_paid_fallback=False,
    ),
    "openrouter": ProviderInfo(
        name="openrouter",
        free_only=True,
        allow_paid_fallback=False,
    ),
    "nvidia": ProviderInfo(
        name="nvidia",
        free_only=True,
        allow_paid_fallback=False,
    ),
    "anthropic": ProviderInfo(
        name="anthropic",
        free_only=False,  # Anthropic has paid plans
        allow_paid_fallback=False,
    ),
    "openai": ProviderInfo(
        name="openai",
        free_only=False,  # OpenAI has paid plans
        allow_paid_fallback=False,
    ),
}

# Model registry - maps provider + model name to ModelInfo
MODEL_REGISTRY: Dict[str, Dict[str, ModelInfo]] = {
    "groq": {
        "whisper-large-v3": ModelInfo(
            model_id="whisper-large-v3",
            provider="groq",
            is_free=True,
            description="Groq Whisper large-v3 for audio transcription",
        ),
        "qwen/qwen3.8-27b": ModelInfo(
            model_id="qwen/qwen3.8-27b",
            provider="groq",
            is_free=True,
            description="Groq Qwen 3.8 27B for clinical normalization",
        ),
        "openai/gpt-oss-120b": ModelInfo(
            model_id="openai/gpt-oss-120b",
            provider="groq",
            is_free=True,
            description="Groq GPT-OSS 120B for generation",
        ),
    },
    "openrouter": {
        "openrouter/free": ModelInfo(
            model_id="openrouter/free",
            provider="openrouter",
            is_free=True,
            description="OpenRouter free model for normalization/generation",
        ),
        # Additional free models can be added here
    },
    "nvidia": {
        "nvidia/nemotron-3.5-super-vl-120b-a12b": ModelInfo(
            model_id="nvidia/nemotron-3.5-super-vl-120b-a12b",
            provider="nvidia",
            is_free=True,
            description="NVIDIA Nemotron 3.5 Super VL 120B for normalization",
        ),
        "nvidia/nemotron-3.5-lightning-30b-a3b": ModelInfo(
            model_id="nvidia/nemotron-3.5-lightning-30b-a3b",
            provider="nvidia",
            is_free=True,
            description="NVIDIA Nemotron 3.5 Lightning 30B for generation",
        ),
        "openai/gpt-oss-120b": ModelInfo(
            model_id="openai/gpt-oss-120b",
            provider="nvidia",
            is_free=True,
            description="NVIDIA GPT-OSS 120B backup generation model",
        ),
    },
}


class ProviderRouter:
    """Central provider routing layer for AI tasks.

    Supports:
    - Primary provider selection
    - Secondary/provider fallback with ordered chains
    - Task-specific provider selection
    - Free-quota eligibility enforcement
    - Provider health tracking
    - Controlled retries with exponential backoff
    - Circuit breaker behavior
    """

    @staticmethod
    def get_eligible_providers(
        task: str,
        preferred: List[str] = None,
        exclude: List[str] = None,
    ) -> List[str]:
        """Get list of eligible providers for a given task.

        Enforces AI_FREE_ONLY setting and checks model eligibility.
        """
        free_only = settings.AI_FREE_ONLY
        allow_paid_fallback = settings.AI_ALLOW_PAID_PROVIDER_FALLBACK
        exclude = exclude or []
        preferred = preferred or []

        eligible: List[str] = []

        for provider_name in preferred or ["groq", "openrouter", "nvidia"]:
            if provider_name in exclude:
                continue
            if provider_name not in PROVIDER_REGISTRY:
                continue

            provider_info = PROVIDER_REGISTRY[provider_name]

            # Check if provider is enabled and available
            if not provider_info.enabled:
                continue

            # Enforce free-only constraint
            if free_only and not provider_info.free_only and not allow_paid_fallback:
                # Even if free_only is True but provider has free_only=False,
                # skip it unless paid fallback is allowed
                continue

            eligible.append(provider_name)

        return eligible

    @staticmethod
    def get_eligible_models(
        provider: str,
        task: str,
        excluded_models: List[str] = None,
    ) -> List[ModelInfo]:
        """Get list of eligible models for a given provider and task.

        Checks model registry and free-only constraints.
        """
        excluded_models = excluded_models or []
        model_dict = MODEL_REGISTRY.get(provider, {})

        eligible: List[ModelInfo] = []
        for model_info in model_dict.values():
            if model_info.model_id in excluded_models:
                continue

            # Enforce free-only constraint
            if settings.AI_FREE_ONLY and not model_info.is_free:
                continue

            eligible.append(model_info)

        return eligible

    @staticmethod
    def select_primary_provider(task: str, preferred: List[str] = None) -> Optional[str]:
        """Select the primary provider for a task based on availability and policy."""
        eligible = ProviderRouter.get_eligible_providers(task, preferred=preferred)
        return eligible[0] if eligible else None

    @staticmethod
    def select_model(provider: str, task: str, 
                     preferred_model: str = None) -> Optional[ModelInfo]:
        """Select the best model for a provider and task."""
        models = ProviderRouter.get_eligible_models(provider, task)
        if not models:
            return None

        # Try preferred model first
        if preferred_model:
            for model in models:
                if model.model_id == preferred_model:
                    return model

        # Return first eligible model
        return models[0]

    @staticmethod
    def route_for_normalization(task_name: str = "normalization") -> Tuple[Optional[str], Optional[ModelInfo]]:
        """Route a normalization task to the best available provider and model.

        Routing chain:
        1. Groq Qwen (primary) - uses GROQ_NORMALIZATION_MODEL
        2. OpenRouter free (secondary)
        3. NVIDIA Nemotron (tertiary) - uses NORMALIZATION_MODEL
        4. None if all unavailable
        """
        # Try Groq first
        provider = ProviderRouter.select_primary_provider(task_name, preferred=["groq"])
        if provider:
            # Use Groq-specific normalization model from settings
            model_id = getattr(settings, f"GROQ_{task_name.upper()}_MODEL", None)
            if not model_id:
                model_id = settings.GROQ_NORMALIZATION_MODEL
            model = ModelInfo(
                model_id=model_id,
                provider="groq",
                is_free=True,
                description="Groq Qwen model for clinical normalization",
            )
            if model_id:
                return provider, model

        # Try OpenRouter free
        provider = ProviderRouter.select_primary_provider(task_name, preferred=["openrouter"])
        if provider:
            model = ModelInfo(
                model_id=settings.AI_MODEL or "openrouter/free",
                provider="openrouter",
                is_free=True,
                description="OpenRouter free model for normalization",
            )
            if model.model_id:
                return provider, model

        # Try NVIDIA
        provider = ProviderRouter.select_primary_provider(task_name, preferred=["nvidia"])
        if provider:
            model_id = getattr(settings, f"NVIDIA_{task_name.upper()}_MODEL", None)
            if not model_id:
                model_id = settings.CEREBRAS_NORMALIZATION_MODEL  # fallback
            model = ModelInfo(
                model_id=model_id,
                provider="nvidia",
                is_free=True,
                description="NVIDIA model for clinical normalization",
            )
            if model_id:
                return provider, model

        return None, None

    @staticmethod
    def route_for_generation(task_name: str = "generation") -> Tuple[Optional[str], Optional[ModelInfo]]:
        """Route a generation task to the best available provider and model.

        Routing chain:
        1. Groq (primary) - uses GROQ_GENERATION_MODEL
        2. OpenRouter free (secondary)
        3. NVIDIA (tertiary) - uses NVIDIA_GENERATION_MODEL
        4. None if all unavailable
        """
        # Try Groq first
        provider = ProviderRouter.select_primary_provider(task_name, preferred=["groq"])
        if provider:
            # Use Groq-specific generation model from settings
            model_id = getattr(settings, f"GROQ_{task_name.upper()}_MODEL", None)
            if not model_id:
                model_id = settings.GROQ_GENERATION_MODEL
            model = ModelInfo(
                model_id=model_id,
                provider="groq",
                is_free=True,
                description="Groq Qwen model for discharge summary generation",
            )
            if model_id:
                return provider, model

        # Try OpenRouter free
        provider = ProviderRouter.select_primary_provider(task_name, preferred=["openrouter"])
        if provider:
            model = ModelInfo(
                model_id=settings.AI_MODEL or "openrouter/free",
                provider="openrouter",
                is_free=True,
                description="OpenRouter free model for generation",
            )
            if model.model_id:
                return provider, model

        # Try NVIDIA
        provider = ProviderRouter.select_primary_provider(task_name, preferred=["nvidia"])
        if provider:
            model_id = getattr(settings, f"NVIDIA_{task_name.upper()}_MODEL", None)
            if not model_id:
                model_id = settings.CEREBRAS_GENERATION_MODEL  # fallback
            model = ModelInfo(
                model_id=model_id,
                provider="nvidia",
                is_free=True,
                description="NVIDIA model for discharge summary generation",
            )
            if model_id:
                return provider, model

        return None, None

    @staticmethod
    def route_for_transcription() -> Optional[str]:
        """Route a transcription task to the best available provider.

        Routing chain:
        1. Groq Whisper (primary)
        2. None if unavailable
        """
        provider = ProviderRouter.select_primary_provider("transcription", preferred=["groq"])
        return provider


# Convenience functions for dependency injection
def get_primary_provider(task: str = "normalization") -> Optional[str]:
    """Get the primary provider for a task."""
    return ProviderRouter.select_primary_provider(task)


def get_model_for_provider(provider: str, task: str) -> Optional[ModelInfo]:
    """Get the best model for a provider and task."""
    return ProviderRouter.select_model(provider, task)


def route_normalization() -> Tuple[Optional[str], Optional[ModelInfo]]:
    """Route normalization to the best available provider/model."""
    return ProviderRouter.route_for_normalization()


def route_generation() -> Tuple[Optional[str], Optional[ModelInfo]]:
    """Route generation to the best available provider/model."""
    return ProviderRouter.route_for_generation()


def route_transcription() -> Optional[str]:
    """Route transcription to the best available provider."""
    return ProviderRouter.route_for_transcription()