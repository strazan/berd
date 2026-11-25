# blendercloud

Render Blender scenes on cloud GPUs, driven from an AI client.

## Preview page

A local page that always shows the newest preview image, so the scene can be watched in a browser tab while the agent works on it.

```bash
uv run python -m blendercloud.preview_page <path>
```

`<path>` is the folder preview images are written to, or one image file that is replaced in place. The command prints the address of the page, `http://127.0.0.1:8765/` unless `--port` picks another port.

The page shows the most recently modified PNG, JPEG or WebP and swaps in each new one once its file has stopped changing. It listens on `127.0.0.1` only. To watch from another machine, forward the port over SSH.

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
