"""The image provider protocol and registry. PRD 4.8.

A provider receiving non-empty `references` while declaring
`supports_reference_images = False` must raise `ConfigError`, never drop them:
silently ignored conditioning ships an inconsistent four-hour video with a
fully green log (`check_references`).

A call that fails is not free: a provider that raises attaches what the call
was billed, when it knows, as `ProviderError.usage` (PRD 10.5).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from mnp_core.infra.errors import ConfigError
from mnp_core.models.results import ImageResult, ImageSpec, ReferenceImage


class ImageProvider(Protocol):
    name: str
    supports_reference_images: bool
    max_reference_images: int

    def generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out_path: Path,
        references: Sequence[ReferenceImage] = (),
    ) -> ImageResult: ...


_REGISTRY: dict[str, Callable[..., ImageProvider]] = {}


def register(
    name: str,
) -> Callable[[Callable[..., ImageProvider]], Callable[..., ImageProvider]]:
    def wrap(factory: Callable[..., ImageProvider]) -> Callable[..., ImageProvider]:
        _REGISTRY[name] = factory
        return factory

    return wrap


def get_image_provider(name: str, **kwargs: object) -> ImageProvider:
    from mnp_produce.providers.image import (  # noqa: F401  (each registers itself)
        comfyui,
        fal,
        manual,
        placeholder,
        replicate,
    )

    try:
        factory = _REGISTRY[name]
    except KeyError:
        raise ConfigError(
            f"image provider {name!r} is not built; built: {', '.join(sorted(_REGISTRY))}"
        ) from None
    return factory(**kwargs)


def check_references(provider: ImageProvider, references: Sequence[ReferenceImage]) -> None:
    if references and not provider.supports_reference_images:
        raise ConfigError(
            f"{provider.name} takes no reference images, and {len(references)} were given: "
            "refused rather than dropped"
        )
    if len(references) > provider.max_reference_images:
        raise ConfigError(
            f"{provider.name} takes at most {provider.max_reference_images} reference "
            f"images, and {len(references)} were given"
        )


__all__ = ["ImageProvider", "check_references", "get_image_provider", "register"]
