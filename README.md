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

The tests also need `ffmpeg` and `ffprobe` on `PATH`.

The tests of `bcloud connect` run MCP sessions through an SSH server they start themselves, as the current user and on a free port of `127.0.0.1`. They need `ssh`, `sshd` and `libnss_wrapper`, which lets `ssh` take a temporary folder for the home directory (`sudo apt-get install openssh-server libnss-wrapper`). `libnss_wrapper` exists on Linux only; on other systems the tests that need it are skipped.

### Blender

`locks/versions.toml` pins the Blender version and, per platform, the archive, its SHA256 and where to download it.

`scripts/fetch_blender.py` downloads the build pinned for the current platform, tries each source in order, keeps only an archive that matches the pinned SHA256, unpacks it under `.cache/blender/` and prints the path of the executable. A second run does nothing.

Tests reach Blender through the `blender` fixture, which is the path of the executable. It is the fetched build unless `BLENDERCLOUD_BLENDER` points at another one. The `blender_version` fixture is the pinned version. Only Linux x86_64 has a pinned build; on other platforms, install the pinned version and set `BLENDERCLOUD_BLENDER`.

Tests that need a running Blender take the `live_blender` fixture, a `LiveBlender` connected to a headless Blender, or `windowed_blender`, one with a window. Both Blenders answer on a socket the way the Blender MCP add-on does. The window opens on a virtual display where `xvfb-run` is installed, which Linux without a display needs (`sudo apt-get install xvfb`).

## Worker

`bcloud-worker` does the work of one render job. The job is a `jobs/<job id>/job.json` in storage, and its scene is the `.blend` at `snapshots/<snapshot id>/scene.blend`.

```bash
bcloud-worker render-chunk --job <job id> --start 1 --end 8
bcloud-worker stitch --job <job id>
```

`render-chunk` renders the frames of the range that storage does not hold yet, in one Blender process, and stores each as `jobs/<job id>/frames/frame_0001.png` as soon as it is rendered. Running it again, or twice at once, is harmless. It refuses a Blender other than the version the job names, and it does not run scripts embedded in the scene.

`stitch` checks that every frame of the job is a complete PNG of the same size, then encodes them with ffmpeg into `jobs/<job id>/video/render.mp4` (H.264) at the frame rate of the job. If a frame is missing or bad it writes the reason to `jobs/<job id>/error.txt` and writes no video.

Both print one line of JSON and exit 0 when they succeed, exit 1 with the reason on stderr when the job cannot run, and exit 2 for a command line they do not understand.

| Setting | Option | Environment variable | Default |
| --- | --- | --- | --- |
| Storage folder | `--storage` | `BLENDERCLOUD_STORAGE` | none, one of the two is required |
| Blender executable | `--blender` | `BLENDERCLOUD_BLENDER` | `blender` on `PATH` |
| ffmpeg executable | `--ffmpeg` | | `ffmpeg` on `PATH` |

## Backends

A render backend takes a job, runs it somewhere and can be asked how far it is. `RenderBackend` in `blendercloud.backends.base` is the interface: `submit(job) -> job id`, `status(job id)` and `cancel(job id)`. The status is always computed from what storage holds for the job.

`LocalBackend` in `blendercloud.backends.local` runs a job on this machine. `submit` writes the job to storage, starts a separate process for it and returns at once; that process keeps going after the one that submitted the job exits. It renders the chunks one after another, then stitches the video.

```python
backend = LocalBackend(storage, blender="/path/to/blender")
job_id = backend.submit(spec)
backend.status(job_id)
backend.cancel(job_id)
```

- A chunk or a stitch that fails or takes too long is stopped and tried again, `attempts` times in all (default 3). After that the reason is written to `jobs/<job id>/error.txt` and the job is `failed`. The time allowed is `frame_timeout` for each frame of a chunk and `stitch_timeout` for the stitch (default one hour each).
- `cancel` takes effect at once and for good: a cancelled job never becomes `done`. The work in progress is stopped within about a second.
- Jobs do not queue. Two jobs submitted together render at the same time.

