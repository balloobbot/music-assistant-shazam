"""Shazam Now Playing audio analysis provider."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import ShazamNowPlayingProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant

SUPPORTED_FEATURES: set[ProviderFeature] = set()


async def setup(
    mass: MusicAssistant,
    manifest: ProviderManifest,
    config: ProviderConfig,
) -> ShazamNowPlayingProvider:
    """Set up the Shazam Now Playing provider."""
    return ShazamNowPlayingProvider(mass, manifest, config, SUPPORTED_FEATURES)
