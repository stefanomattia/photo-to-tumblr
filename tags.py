"""Shared Tumblr tag configuration for Flickr and Instagram uploaders.

Reads tags.toml from the project directory. Supports Python 3.9+ with
`tomli` on Python < 3.11, or the standard-library `tomllib` on 3.11+.
"""
from __future__ import annotations

from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "TOML support is missing. On Python < 3.11 run: pip install tomli"
        ) from exc

DEFAULT_TAG = "uploaded with photo-to-tumblr"
CONFIG_PATH = Path(__file__).resolve().parent / "tags.toml"
VALID_PLATFORMS = frozenset({"flickr", "instagram"})


class TagConfigError(ValueError):
    """Raised when the tags configuration is invalid."""


def _read_section(config: dict, section: str) -> list[str]:
    value = config.get(section, {})
    if not isinstance(value, dict):
        raise TagConfigError(f"[{section}] must be a TOML table")
    tags = value.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise TagConfigError(f"[{section}].tags must be a list of quoted strings")
    return tags


def load_tags(platform: str, config_path: str | Path | None = None) -> list[str]:
    """Return ordered, deduplicated common + platform tags.

    A missing config uses the default tag. A present config is authoritative:
    users may remove the default tag. Leading '#' is optional and stripped.
    Invalid TOML or structure raises TagConfigError instead of silently posting.
    """
    platform = platform.lower().strip()
    if platform not in VALID_PLATFORMS:
        raise ValueError(f"Unsupported platform: {platform!r}")

    path = Path(config_path) if config_path is not None else CONFIG_PATH
    if not path.is_file():
        return [DEFAULT_TAG]
    try:
        with path.open("rb") as handle:
            config = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise TagConfigError(f"Cannot read tag configuration {path}: {exc}") from exc

    common = _read_section(config, "common")
    specific = _read_section(config, platform)
    result: list[str] = []
    seen: set[str] = set()
    for raw in common + specific:
        tag = raw.strip().lstrip("#").strip()
        if not tag:
            continue
        key = tag.casefold()
        if key not in seen:
            seen.add(key)
            result.append(tag)
    return result
