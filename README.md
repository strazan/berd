# blendercloud

Render Blender scenes on cloud GPUs, driven from an AI client.

## Development

Tooling is [uv](https://docs.astral.sh/uv/) 0.13.10; `pyproject.toml` rejects any other version.

```bash
curl -LsSf https://astral.sh/uv/0.13.10/install.sh | sh
uv sync
uv run python scripts/fetch_blender.py
uv run pytest
uv run ruff check
uv run ruff format
```

### Blender

`locks/versions.toml` pins the Blender version and, per platform, the archive, its SHA256 and where to download it.

`scripts/fetch_blender.py` downloads the build pinned for the current platform, tries each source in order, keeps only an archive that matches the pinned SHA256, unpacks it under `.cache/blender/` and prints the path of the executable. A second run does nothing.

Tests reach Blender through the `blender` fixture, which is the path of the executable. It is the fetched build unless `BLENDERCLOUD_BLENDER` points at another one. The `blender_version` fixture is the pinned version. Only Linux x86_64 has a pinned build; on other platforms, install the pinned version and set `BLENDERCLOUD_BLENDER`.
