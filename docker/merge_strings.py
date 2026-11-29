# ruff: noqa: INP001, T201
"""
Merge the provider's strings.json into the server's English translation bundle.

A provider copied into the image is loaded as built-in, and Music Assistant only
reads strings.json for community providers: built-in texts are expected in the
server's own bundles. Without this step the settings page shows the raw keys
instead of labels and descriptions.

    python merge_strings.py <provider folder> <en.json> <domain>
"""

from __future__ import annotations

import json
import pathlib
import sys
from typing import Any


def flatten(node: dict[str, Any], prefix: str, out: dict[str, Any]) -> dict[str, Any]:
    """Flatten a nested strings file into dotted keys."""
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flatten(value, path, out)
        else:
            out[path] = value
    return out


def main() -> int:
    """Merge and report how many texts were added."""
    provider = pathlib.Path(sys.argv[1])
    bundle_path = pathlib.Path(sys.argv[2])
    domain = sys.argv[3]

    strings = json.loads((provider / "strings.json").read_text(encoding="utf-8"))
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    merged = flatten(strings, f"provider.{domain}", {})
    bundle.update(merged)
    bundle_path.write_text(
        json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Merged {len(merged)} texts for provider.{domain}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
