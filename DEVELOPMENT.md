# Developing berd

The tooling and the tests of `berd`, and how its parts work inside. [README.md](README.md) says how to set it up and use it.

## Development

Tooling is [uv](https://docs.astral.sh/uv/) 0.13.10; `pyproject.toml` rejects any other version. Python is 3.13, the Python inside the pinned Blender; `uv sync` downloads it.

```bash
curl -LsSf https://astral.sh/uv/0.13.10/install.sh | sh
uv sync
uv run berd blender install
npm ci --prefix tests/azurite --ignore-scripts
uv run pytest
uv run ruff check
uv run ruff format
```

The tests also need `ffmpeg` and `ffprobe` on `PATH`.

The tests of `berd connect` run MCP sessions through an SSH server they start themselves, as the current user and on a free port of `127.0.0.1`. They need `ssh`, `sshd` and `libnss_wrapper`, which lets `ssh` take a temporary folder for the home directory (`sudo apt-get install openssh-server libnss-wrapper`). `libnss_wrapper` exists on Linux only; on other systems the tests that need it are skipped.

### What an install brings

`pyproject.toml` names what the package requires, and `uv.lock` pins the versions the tests run with.

- **The Modal client is required, at one exact version.** Every install then runs the version of `modal` the code was checked with, and a newer client arrives only with a change of that line in `pyproject.toml`. The [Modal Volume storage](#modal-volume) calls it, and [the Modal app](#the-modal-app) is defined with it. Importing it needs no Modal token; using either does.
- **The Azure packages are the extra `azure`.** A plain install leaves out `azure-identity`, `azure-storage-blob` and the packages only they need; see [Azure Blob](#azure-blob). `uv sync` installs them, because the `dev` group names `berd[azure]`, so the tests of the Azure Blob storage run in every checkout and in CI.
- **`certifi` is required by name.** The download of `berd blender install` trusts the certificate authorities of `certifi` on top of those of the system, so it also works on a machine that has none, such as a bare container. The Modal client installs `certifi` anyway, so this adds no package.
- **`packaging` is required by name.** It compares the version of this `berd` with the one that deployed [the Modal app](#the-modal-backend). It is one small package without requirements of its own.
- **A plain install is tested.** `tests/test_install.py` installs the package from `uv.lock` into a new environment, without the `dev` group and without the extra. There it checks that no Azure package is present, that every module imports, that `berd` and `berd-worker` start, that `berd --version` prints the version and the source of the checkout, that `berd blender install` finds its pins and the Blender it installed, that `modal` imports, and that making an `AzureBlobStorage` says what to install. `uv` takes the packages from its cache, where `uv sync` put them.

### Blender

`src/berd/locks/versions.toml` pins the Blender version and, per platform, the archive, its SHA256, its size in bytes and where to download it. The file is part of the package, so an installed `berd` has the same pins as the checkout it was built from. `berd.core.blender_lock` reads it: `pinned_version()` is the Blender version, and `pinned_blenders(platform)` lists the builds pinned for a platform such as `linux-x86_64`, each with its version, archive, SHA256, size and sources. A platform without a pinned build has an empty list.

[`uv run berd blender install`](README.md#installing-blender) installs the build pinned for the current platform, and a second run does nothing. A checkout has no Blender of its own: the tests use the one in the data folder of the user. CI keeps that folder in its cache under the hash of the pins.

Tests reach Blender through the `blender` fixture, which is the path of the executable. It is the installed build unless `BERD_BLENDER` points at another one. The `blender_version` fixture is the pinned version. On a platform without a pinned build, install the pinned version and set `BERD_BLENDER`.

`tests/test_blender_executable.py` downloads from files and installs into temporary folders, so it needs no network. The disk image of macOS is tested on every platform with stand-ins for `hdiutil` and `ditto` that record how they were called. `tests/test_install.py` runs `berd blender install` of a plain install from another folder, which shows that the pins are in the package.

Whether Blender can draw in the background depends on the machine: with a display it draws through that, and without one it needs `libegl1`. One test in `tests/test_blender_executable.py` asks the pinned Blender without a display, then renders a frame with EEVEE the same way, and expects both to say the same. So it holds on a machine with the library, where the frame renders with Mesa's software OpenGL in about ten seconds, and on one without, where both fail at once. CI installs `libegl1`. The other tests of the check use stand-ins for Blender.

Tests that need a running Blender take the `live_blender` fixture, a `LiveBlender` connected to a headless Blender, or `windowed_blender`, one with a window. A test that opens its own scene file takes `scratch_blender`, a second Blender with a window that no other fixture shares. All three answer on a socket the way the Blender MCP add-on does. `community_blender` is a headless Blender that answers the way the add-on of `mcp-for-blender` does. The window opens on a virtual display where `xvfb-run` is installed, which Linux without a display needs (`sudo apt-get install xvfb`).

Each of these Blenders starts with Blender's default scene at 640x360 instead of 1920x1080, which keeps the preview renders in the tests short on a slow machine. The `startup_scene_size` fixture is that size, and `preview_size` is half of it, the size of a preview render.

The tests of [the first render on a GPU](agent/README.md#the-first-render-on-a-gpu) need no GPU. In a Blender of their own they add a GPU to the device list of the Cycles preferences and switch every real one off, so Cycles renders on the CPU and compiles nothing. `XDG_CACHE_HOME` points that Blender at a temporary folder for the state of the warm-up. Which kernels a scene needs is read from Cycles itself: the tests start Blender with `--log-level info --log "cycles.*"` and compare the features Cycles logs for a render with the features `look` found in the file.

The tests of [a job on a GPU](#worker) need none either. `tests/blender_scripts/faked_devices` is a startup script for Blender that replaces the list of devices Cycles gives to Blender's Python with the GPUs a test names, such as one for Metal, or one that OptiX and CUDA both list. The job's own Blender then lists and enables them, and the script writes down what the preferences hold just before each render. Cycles itself finds no such GPU and renders on the CPU, so nothing compiles, also on a machine that has a GPU. Each of these Blenders keeps its settings in a temporary folder.

### Storage emulator

The tests of the Azure Blob storage run against [Azurite](https://github.com/Azure/Azurite), Microsoft's emulator of Azure Storage. `tests/azurite/package-lock.json` pins Azurite and every package it needs, and `npm ci --prefix tests/azurite --ignore-scripts` installs exactly those into `tests/azurite/node_modules/`. Azurite needs Node.js 22 or newer.

The tests start two emulators themselves, on free ports of `127.0.0.1`, with their data in memory and their telemetry off:

- one that takes the account key every Azurite has, a public value that is no secret;
- one that takes a signed-in identity, over https. The tests make its certificate with `openssl` and sign in with a token they write themselves, which Azurite accepts.

The tests in `tests/test_storage.py` run against a storage folder and against an Azure Blob storage on each of the two emulators. Each test gets a container of its own. With a Modal token they also run against a Modal Volume; see [Tests that need Modal](#tests-that-need-modal).

No test signs in to Azure, and a test that tries fails. To run the same tests against a storage account in Azure as well, sign in with `az login` as someone who may create containers in that account and make links (the roles Storage Blob Data Contributor and Storage Blob Delegator on the account), and name the account:

```bash
BERD_TEST_AZURE_ACCOUNT=https://<account>.blob.core.windows.net uv run pytest tests/test_storage.py tests/test_azure_storage.py
```

Each test then also runs in a new container of that account and deletes it afterwards.

### The screen of a workstation

A workstation shows Blender's window with [TigerVNC](https://tigervnc.org)'s Xvnc: one program that is the X display and serves it to VNC viewers. `tests/test_workstation.py` runs the start command of a workstation on the machine of the tests, with that Xvnc for real. So on Linux the tests need what the image of a workstation has:

```bash
sudo apt-get install tigervnc-standalone-server tigervnc-tools xprintidle libglu1-mesa libxtst6 libxv1
uv run python -c "from berd.workstation import fetch_virtualgl; print(fetch_virtualgl())" | sudo sh
```

- **`Xtigervnc` and `tigervncpasswd`** are the screen and the tool that writes its password file. Every test that runs the start command starts a screen of its own, on a free display and a free port.
- **`xprintidle`** says how long a display has had no input. The tests of a workstation with a GPU that ends when nobody uses it read the real one, after a viewer has moved the mouse.
- **VirtualGL** is not in Debian or Ubuntu. The second line fetches the release the image of a workstation with a GPU installs, checks its SHA256 and installs it: it is the command of that image. One test runs Blender through it on Mesa's software EGL, so it needs no GPU. The three libraries of the first line are the ones VirtualGL needs.
- **A test that misses one of them fails and names it.** On macOS and Windows these tests are skipped: the start command runs on Linux.

What they hold to, each with the real programs:

- **Two passwords from one file.** The start command gives `tigervncpasswd -f` the password that controls and the one that watches. A viewer gets in with either and with no other.
- **Who watches cannot use it.** The mouse and a key of a viewer who came with the password that controls are input on the display, which `xprintidle` shows. Those of one who came with the password that watches are not, also when that viewer sends them.
- **A workstation with a GPU runs on while who controls it moves the mouse**, and ends although who watches it does.
- **Blender opens its window on the screen**, by itself and under VirtualGL.
- **The screen is for the machine itself only**, asks a password, and shows two viewers at once.

The tests speak to the screen as a VNC viewer does. The password check of VNC is DES, which they take from `cryptography`, a package of the development environment.

### Tests that need Modal

Modal has no emulator, so a test that needs Modal runs against the real service, with the token in `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`. Such a test carries the marker `modal`:

```python
@pytest.mark.modal
def test_job_renders_on_modal() -> None: ...
```

- **Without both variables the test is skipped, and the run says so.** After the results comes a section `NOT RUN: 3 tests that need Modal` that lists them, so a run that passed is not taken for a run that checked Modal. A variable that is set but empty counts as not set.
- **With both variables the test runs**, and a token that Modal refuses fails it.
- **CI passes the repository's secrets `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` to the tests.** While the repository has no such secrets the variables are empty there: the tests are skipped, CI stays green, and the run carries a warning with the same title as the section. Once the secrets exist the tests run, with no change to the workflow.
- **A test without the marker never sees a token.** Both variables are taken out of its environment, and Modal's token file is not read (`MODAL_CONFIG_PATH` names a file that is not there), so it does the same on a machine with a token as in CI without one. A test that needs Modal and lacks the marker fails everywhere.
- **A test that needs Modal makes what it needs under a name of its own and removes it afterwards**: apps, Volumes, Dicts. Runs then do not meet each other, and nothing is left running.
- **A test that needs Modal never opens the registers a workspace uses.** [The sweep](#the-sweep) and [the expiry](#expiry-of-old-jobs) keep a register each, the Dicts `berd-jobs` and `berd-storages`, one for an environment whatever the name of the app. In a test with the marker, whoever asks Modal for a Dict of one of those names gets one named `berd-test-`, 12 hex digits and `-jobs` or `-storages` instead, so a submit in a test registers its job and its storage there. The Dicts are removed after the test, also when it failed. This holds for the process of the tests. The app a test deploys [has registers of its own](#the-sweep), named after it, so its sweep on schedule opens those and not the real ones; the fixture that stops the app removes them.
- **A test that needs Modal has a hard time limit**: 300 seconds for its setup, for its body and for its teardown each, or what the marker says, `@pytest.mark.modal(seconds=60)`. A part that takes longer is stopped and fails, and the traceback ends at what it was waiting for. The fixtures still clean up after it, so an app that a test deployed is stopped also when the test fails or runs out of time. The limit needs `SIGALRM`, so it is not there on Windows.
- **A test whose deploy meets Modal's limit on how fast apps are made does not fail on it**: the deploy [waits and tries again](#the-modal-app), for the fixtures that deploy an app and for a submit that deploys. Two of 73 tests failed on that limit in one run of 27 Nov 2026, each right after two other tests had deployed.
- **A job that a test starts on Modal ends by itself**, in about two minutes at most. A test that stops before it has cancelled its job then leaves no render running for long. On 27 Nov 2026 a test with a job of 400 frames stalled before its cancel, and the job rendered for 14 minutes.
- **A test that stops a job while it renders gives it one chunk of 40 frames of the slow scene** (the fixtures `slow_scene_file` and `slow_scene_frames`): 1920x1080, rendered on one thread. A frame took 2.7 to 2.8 seconds on Modal, so the chunk lasts about 110 seconds, and the worker is billed for the 4 cores it asks for and no more. The stop came 1 to 8 seconds after the first frame in five runs of 28 Nov 2026, with 1 to 3 of the 40 frames stored. Three such tests used 400 frames of the small test scene before. Since frames that waited go to storage together, a worker stores those within 5 to 17 seconds of the first, and two of the tests failed that day with every frame stored.
- **A test that needs a job without a frame gives it the heavy scene** (the fixture `heavy_scene_file`): the slow scene with 1,024 samples in place of 4 and every one of them rendered, on one thread. A frame of it was not done after 100 seconds on a development machine, where a frame of the slow scene takes 3.3.

```bash
MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=... uv run pytest -m modal
```

The tests in `tests/test_storage.py` carry the marker for the [Modal Volume storage](#modal-volume), as `[modal]`, and `tests/test_modal_storage.py` holds the tests of that storage alone.

- Each test gets a Volume named `berd-test-` and 12 hex digits, and removes it and the Dict of that name afterwards. Before the first of them, a run removes such Volumes and Dicts that are older than an hour: what a run that was stopped left behind.
- Apart from the tests of links they start no container, so they cost time and no money. The tests that start render workers are in `tests/test_modal_app.py` and `tests/test_modal_backend.py`; see [the Modal app](#the-modal-app) and [the Modal backend](#the-modal-backend).
- The tests that fetch a link take the fixture `links_are_served`. It deploys the app once in a run, under a name of its own, points `link` at that app and stops it after the last test. Each fetch starts or uses a small container of the function `links`, without Blender and without a GPU: a fraction of a cent for a run.

## Snapshot

A snapshot is a copy of the scene that is open in Blender, packed with every file the scene uses. Renders run from snapshots, so the scene can be edited while it renders.

```python
from berd.core.snapshot import fetch_snapshot, read_manifest, save_snapshot

manifest = save_snapshot(storage)
manifest = read_manifest(storage, manifest.snapshot_id)
scene = fetch_snapshot(storage, manifest.snapshot_id, folder)
```

`save_snapshot(storage, blender=None, *, project=None, force=False)` talks to the Blender that `look` talks to, unless it is given another `LiveBlender`. It takes three steps:

1. The running Blender saves a copy of the scene, unsaved changes included, into a temporary folder. The open scene, its file on disk and its unsaved state stay as they are.
2. A second Blender, in the background, finds the files the copy uses with [Blender Asset Tracer](https://projects.blender.org/blender/blender-asset-tracer) and makes every path relative to the scene. It also checks the scene; see pre-flight below.
3. The scene and its files go to storage. The manifest is written last, so a snapshot that has a manifest is complete.

`save_snapshot_of_file(storage, scene, blender, *, project=None, force=False)` saves the snapshot of a `.blend` file, for [`berd snapshot --scene`](README.md#a-snapshot-of-a-scene-file). It talks to no Blender that is open. Only step 1 differs:

- **The Blender `blender` is started in the background for the copy.** It opens the file with the file's scripts off, in `blender_scripts/copy_scene_file.py`, and saves the copy with `save_copy.py`, the code the running Blender is sent. It starts with the factory settings and needs no display.
- **Steps 2 and 3 are the same code,** so the packing, the pre-flight check and the manifest are those of the open scene. `source` is the path of the file.
- **A path that is no file is refused before Blender starts.** A file that Blender does not open is refused with what Blender said. Nothing is stored for either.
- **`tests/test_snapshot.py` saves one scene both ways** and compares the two manifests: all is the same but the id, the time and the bytes of the copy. It also renders the snapshot of a file beside the file itself, and the frames are the same.

A snapshot that fails while it is stored leaves nothing: what it had written is removed again, within a minute at most. If the storage does not answer for the removal either, files stay under `snapshots/<snapshot id>/` without a manifest, which nothing reads. Saving again is safe either way, because every snapshot gets a new id. When the storage is a Modal Volume that does not answer in time, also one that the first snapshot is about to make, the command says so: `berd snapshot: Modal did not answer within 60 seconds when a write looked up the Volume berd. Try again. No snapshot was saved, and saving again is safe: it makes a new snapshot.` See [Modal Volume](#modal-volume) for the limits.

| Object | Holds |
| --- | --- |
| `snapshots/<snapshot id>/scene.blend` | The scene |
| `snapshots/<snapshot id>/files.tar.zst` | Every other file: linked libraries, textures, all images of an image sequence. A tar archive compressed with Zstandard that unpacks into `files/` beside the scene. Left out when the scene uses no files |
| `snapshots/<snapshot id>/manifest.json` | The manifest |

`fetch_snapshot` creates the folder, puts the scene and its files into it and returns the path of the scene. The worker gets its scene this way. It refuses an archive with an entry that would land outside the folder.

### Manifest

| Field | Holds |
| --- | --- |
| `snapshot_id` | 12 hex characters |
| `created_at` | Time of the snapshot in UTC, ISO 8601 |
| `blender_version` | Version of the Blender that saved the scene, such as `5.2.5` |
| `source` | Path of the `.blend` that was open, or of the scene file the snapshot was made of. `null` for a scene that was never saved |
| `scene`, `engine` | Name of the scene that renders, and its render engine as the scene file names it |
| `frame_start`, `frame_end`, `frame_step` | Frame range of the scene |
| `frame_rate` | Frames per second, as the job spec takes it |
| `resolution` | Width and height in pixels, after the resolution percentage |
| `files` | Path, size and SHA256 of every file, `scene.blend` first |
| `size` | Bytes of all files together, before compression |
| `sha256` | One hash for the whole snapshot: the SHA256 of the lines `<sha256>  <path>`, one per file, sorted by path |
| `findings` | What the pre-flight check found: `severity`, `check` and `message` |

### Pre-flight

| Check | Severity | Found when |
| --- | --- | --- |
| `missing_file` | error | A file the scene uses is not on disk. For an image sequence also: a file that a frame from the first to the last of the scene uses is not on disk. Each such sequence gets a finding of its own, which names the first ten files and says how many more there are |
| `simulation` | error | Cloth, a soft body, particles, dynamic paint, rigid bodies or a fluid is not baked, or is baked to a disk cache next to the scene file. Workers render frames in any order, and a snapshot does not carry that cache |
| `engine` | error | The render engine is not Cycles, EEVEE or Workbench, so it comes from an add-on. The engine is the one the copy of the scene names, read from that file |
| `scripts` | warning | The scene has a driver that runs Python, or a script that registers itself. Workers do not run them |
| `outside_project` | warning | A file comes from outside the folder passed as `project`. It is in the snapshot all the same. Without `project` nothing is flagged |

An error stops the snapshot with `PreflightError`, which carries the findings, and nothing is stored. With `force=True` the snapshot is saved anyway and its manifest keeps the findings.

Not checked: bakes of Geometry Nodes simulation zones, and add-ons other than the render engine.

- **The engine is read from the file, not asked of Blender.** A Blender that does not have the add-on of an engine names EEVEE as the engine of such a scene, and renders it with EEVEE. So a Blender without the add-on, as a worker is, would say nothing and render other frames than the scene's. The second Blender therefore reads the name out of the copy with Blender Asset Tracer's reader of `.blend` files, for the scene that renders. A scene that renders from a linked library is not in the copy; its engine is asked of Blender, as before. The copy is written by the Blender that saves the snapshot, so an engine that was renamed has its new name there: a scene from Blender 4.5 names `BLENDER_EEVEE_NEXT`, and its copy from Blender 5.2.5 names `BLENDER_EEVEE`. Reading it took 0.2 seconds for a scene file of 66 MB.
- **Which files of an image sequence count.** Those the frames of the scene use, worked out as Blender does from the frames, the start frame, the offset and the repeat of each use of the image. A file of the sequence that no frame of the scene uses may be missing. The uses that are read are the image texture and environment texture nodes of materials, worlds, lights, line styles and node groups, the image node of the compositor, and image textures with their nodes. A sequence that is used only otherwise is checked for the one path the scene holds: a frame that geometry nodes pick, a movie clip of numbered images, an image strip of the sequencer, a volume of numbered files.
- **What goes into the snapshot of a sequence** is unchanged: every file of it that is on disk, also those no frame uses.
- The rules for the frame and its file are in `blender_scripts/sequence_files.py`, which the workstation uses too when it [sends a scene's files](README.md#a-scene-file-in-a-workstation). `tests/test_open_scene.py` compares them with what the pinned Blender works out.

## Worker

`berd-worker` does the work of one render job. The job is a `jobs/<job id>/job.json` in storage, and its scene is the snapshot under `snapshots/<snapshot id>/`.

```bash
berd-worker render-chunk --job <job id> --start 1 --end 8
berd-worker stitch --job <job id>
```

`render-chunk` renders the frames of the range that storage does not hold yet, in one Blender process, and stores each as `jobs/<job id>/frames/frame_0001.png` as soon as it is rendered. Running it again, or twice at once, is harmless. It refuses a Blender other than the version the job names, and it does not run scripts embedded in the scene. It refuses a job that is cancelled, one that has `jobs/<job id>/cancelled` in storage: it starts no Blender then and exits 1. A cancel that comes while it renders does not stop it; stopping work in progress is up to the backend that started it, which can pass `on_clock`: `render_chunk` calls it every `every` seconds (5) while Blender runs, and an error it raises stops Blender. A backend can name more keys that end a job, `ended_by`, and a chunk of a job that has one of them is refused in the same way, with a `JobEndedError`; the worker on Modal names the claim of the job.

**A scene that is set to GPU compute renders on the GPU of the machine.** Blender lists its GPUs only when something asks, and Cycles renders on the CPU when none is listed, so `render-chunk` asks before the first frame:

- **A GPU that the Cycles preferences of the user already use stays as it is set**, with its backend and with the devices that are switched on beside it.
- **Otherwise the first backend that lists a GPU is selected, and all its GPUs are switched on:** Metal, then OptiX, then CUDA. That is Metal on a Mac, and OptiX on an NVIDIA GPU, or CUDA where OptiX lists none.
- **Without a GPU the chunk renders on the CPU**, and its record says so in `note`. It does not fail. A chunk of [a job that was given a GPU on Modal](#the-modal-app) does: see there.
- **This holds for the one Blender process of the chunk.** Nothing is saved: the preferences file of the user is not written.
- **A scene that is set to the CPU lists no device** and renders on the CPU as before.
- The first render on a GPU compiles kernels, which took three minutes on an Apple M5 Max with Metal, and 6 to 7 seconds in a new container with an RTX PRO 6000 and OptiX on Modal. A job waits for them inside its first frame, so `frames_done` stays 0 meanwhile. [A look](agent/README.md#the-first-render-on-a-gpu) does not wait for them.

**A chunk renders the image of a frame, and not the passes the scene has on.** A job writes each frame as a PNG of the image, and nothing of a job reads a pass. So before its first frame `render-chunk` switches off, in every view layer of the scene: Cryptomatte, the light groups, the AOVs, the stored denoising passes, and the data and light passes.

- **What it saves.** Measured on 30 November 2026 with a scene of 4096 by 3072 that has Cryptomatte, seven light groups and stored denoising passes on, 17 passes in all, on a CPU of 8 cores with the denoiser on the CPU: the Blender of a chunk held 5.9 GiB at its peak, where it held 11.8 GiB, and a frame at one sample took 33 seconds, where it took 40.
- **The image stays the same, pixel for pixel.** Three passes stay as the scene has them, because Cycles renders another image once they are off: Vector, in a scene without motion blur; Environment, in a scene with a transparent film or a shadow catcher; Shadow Catcher, in a scene with a shadow catcher.
- **A scene whose frame goes through its compositor or its sequencer keeps every pass.** Its compositor may read them. That is a scene with compositing on and a compositing node group, or with the sequencer on and a strip in it.
- **A setting that is off is not written,** so a scene without passes is rendered as it is.
- **Nothing is saved:** the snapshot keeps its passes.

**Storing a frame does not hold up the next one.** Blender renders on while a frame is stored, and `render-chunk` stores the frames that came in the meantime together, with one `put_all` of the [storage](#storage).

- **One at a time while storing is faster than rendering.** A frame that comes while nothing else waits is stored at once, so the frames of a slow render reach storage one by one, as before.
- **Together when rendering is faster.** On a mounted Modal Volume a write takes two commits, however many frames it holds. So a render that writes a frame in less time than two commits take gets ahead of the storing by no more than one write.
- **Each frame is whole in storage or not there.** A frame goes to its key directly; it is no longer put aside under `incoming/` and renamed, since every storage writes an object whole or not at all.
- **A frame that is refused stops the chunk there.** The frames before it in the same write are stored; it and the ones after it are not. That is a frame whose image is missing or not a whole PNG, and in a job with a GPU a Cycles frame that OptiX did not render.
- **The backend hears of each frame once it is stored**, with the time at which Blender had written it: `on_frame(frame, rendered_at)`. Frames of one write are told one after the other.
- **What the backend wants stored beside the frames goes with them.** `beside_the_frames` gives such objects, and each is taken once. They go into the next write of frames when frames wait for one, so they cost no write of their own. When no frame waits they get a write of their own at once, while Blender renders on, and what is left at the end of the chunk is stored then. The worker on Modal stores its frame times this way.
- **The last line a chunk tells** says where the time went: "Blender wrote the 8 frames in 3.47 seconds, and they went to storage in 6 writes, the last one 0.66 seconds after it was written". The first number is Blender's pace alone, from its start to its last frame.

`render-chunk` also records which devices rendered the chunk, in the write of its first frame: `jobs/<job id>/devices/frames_0001_0008.<8 hex digits>.json`, with the `scene_device`, `devices` and `note` that [`berd status`](README.md#rendering-a-scene) shows. The hex digits are a hash of the record, so chunks that rendered on the same devices have the same digits, and `berd status` reads one record for all of them. Where the devices come from depends on the engine:

- **Cycles:** Blender runs with `--log cycles --log-level info`, and the record holds the devices of the line `Path tracing on:` in the report of the first frame.
- **EEVEE and Workbench**, which Blender draws: after each frame the render script asks Blender what it drew with (`gpu.platform`) and prints it as a line `berd-device {"type": "OPENGL", "name": "…"}`. The type is `CPU` when Blender says it draws in software (`device_type_get()` is `SOFTWARE`, as with Mesa's llvmpipe), and else the backend it draws with. The name is the renderer. The record has `scene_device` `null`, since such a scene has no device setting, and no note.
- **Blender answers only once it drew.** Before that, and after a render that drew nothing, `gpu.platform` raises `SystemError`; the script then prints no device, and the chunk gets no record.
- **A Cycles scene is not asked what drew.** Its compositor can run on the GPU, and then Blender did draw, but the record is to name what Cycles path traced on.

`stitch` fetches the frames of the job, 8 at a time, checks that every one is a complete PNG of the same size, then encodes them with ffmpeg into `jobs/<job id>/video/render.mp4` (H.264) at the frame rate of the job. If a frame is missing or bad it writes the reason to `jobs/<job id>/error.txt` and writes no video. It refuses a job that is cancelled, as `render-chunk` does: it starts no ffmpeg, writes nothing and exits 1, so a cancelled job gets no video from a stitch that is started after the cancel. A stitch started by hand that ends after a cancel still stores its video; the job reads `cancelled` all the same, and `berd video` gives no link to it.

Both print one line of JSON and exit 0 when they succeed, exit 1 with the reason on stderr when the job cannot run, and exit 2 for a command line they do not understand.

| Setting | Option | Environment variable | Default |
| --- | --- | --- | --- |
| Storage: a folder, or `modal://<name>` for a [Modal Volume](#modal-volume) | `--storage` | `BERD_STORAGE` | none, one of the two is required |
| Blender executable | `--blender` | `BERD_BLENDER` | The Blender that `berd blender install` installed, then `blender` on `PATH` |
| ffmpeg executable | `--ffmpeg` | | `ffmpeg` on `PATH` |

## Scripts of a scene file

A scene file can carry Python that Blender runs by itself: a text that registers, a driver that runs Python, a style module of Freestyle. A scene may be hostile, so berd opens every scene file with the file's scripts off and says so in the call: `bpy.ops.wm.open_mainfile(filepath=…, use_scripts=False)`. It does not lean on Blender's default, which is off, nor on how the Blender it runs in was started.

| Where | The script that opens it | What it opens |
| --- | --- | --- |
| The workstation | `blender_scripts/open_scene.py` | The scene of `berd up --scene` and of `start_workstation` with `scene` |
| A snapshot | `blender_scripts/pack_scene.py` | The copy of the scene that is packed |
| A snapshot of a scene file | `blender_scripts/copy_scene_file.py` | The file of `berd snapshot --scene` and of `save_snapshot` with `scene` |
| A render worker | `blender_scripts/render_frames.py` | The scene of the snapshot |

- **Nothing else opens one.** The scripts of a look, `preview.py` and `viewport.py`, show what is open in the Blender they run in, and `save_copy.py` saves it. No command line passes a scene file to Blender itself: the worker, the packing and the snapshot of a scene file give it to their script after `--`, and the workstation's Blender starts without a file. `blender-asset-tracer` reads the blocks of a file and runs none of it.
- **The call wins over the Blender it runs in.** With the pinned Blender started with `--enable-autoexec`, which tells it to run a file's scripts: the scene of `tests/blender_scripts/build_scene_with_scripts.py` runs all three kinds when Blender opens it by itself and renders a frame, and none of them when it is opened with `use_scripts=False`, also not in a render after it.
- **Until 30 Nov 2026 the workstation did not say it.** `open_scene.py` called `open_mainfile(filepath=path)`, which takes what the Blender is set to. That is off by Blender's default, so no script ran; in a Blender told to run a file's scripts, all three kinds ran. The worker and the packing said it already.
- **`tests/test_scene_scripts.py` holds it in two ways.**
  - **By reading the source of the package:** every call of `open_mainfile` has `use_scripts=False`; nothing reads a scene file another way (`revert_mainfile`, `recover_last_session`, `recover_auto_save`, `read_homefile`, `append`, `link`, `libraries.load`); and no command line has `--enable-autoexec` or `-y`.
  - **With the real Blender told to run a file's scripts:** the render worker renders the scene with scripts, the packing packs it and a snapshot is saved of it as a scene file, and none of the three kinds runs. The same for a scene opened in the workstation, in `tests/test_workstation_blender.py`, followed by a render in that Blender. One more test shows that the scene's scripts do run when Blender is left to run them, so the scene proves something.
  - **Each of the four places, made to stop saying it, fails both.**

## Backends

A render backend takes a job, runs it somewhere and can be asked how far it is. `RenderBackend` in `berd.backends.base` is the interface: `check(job)`, `submit(job) -> job id`, `status(job id)` and `cancel(job id)`. The status is always computed from what storage holds for the job, the time the job has run included. A job that has `jobs/<job id>/cancelled` in storage reads `cancelled`, also when a video is in storage.

`check` tells whether the backend can run the job as things are. If it cannot, it raises `CannotRunJobError` with a message that says what is missing and what to do about it; it writes and starts nothing. `submit` does not check.

The operations in `berd.operations` take any backend and name none. `operations.submit` has the backend check the job before it submits it, and what the check refuses becomes the error of the operation with the same message, so `berd submit` and `submit_render` show it as it is. `operations.cancel` has the backend cancel the job and returns the status the backend gives.

`berd.backends.job_process` holds what a backend does to a job in storage, wherever the job runs: `open_job` writes a new job, `cancel_job` cancels it, and `run_job` is what the process of a job calls. It runs the render and the stitch it is given, then ends the job with the video or with the reason it failed. A job ends once, as cancelled or with its result, whichever claims it first.

`LocalBackend` in `berd.backends.local` runs a job on this machine. `submit` writes the job to storage, starts a separate process for it and returns at once; that process keeps going after the one that submitted the job exits. It renders the chunks one after another, then stitches the video.

Its `check` looks at the two tools of this machine: the Blender executable must exist and be the version that saved the snapshot, and ffmpeg must exist and have the `libx264` encoder. On Linux, for a snapshot whose manifest names EEVEE or Workbench as the engine, it also starts that Blender in the background and has it make a drawing context (`why_it_cannot_draw` in `berd.blender_executable`, which runs `gpu.init()`), in the environment the process of the job inherits, and refuses with what Blender said when it gets none. A snapshot without a manifest, and one that renders with Cycles, is not asked about, and neither is a machine with macOS, where the check has not run. `local_backend(storage, blender, ffmpeg)` gives a `LocalBackend` with the tools it is given, else the ones `BERD_BLENDER` and `BERD_FFMPEG` name, else the Blender that `berd blender install` installed, else `blender` and `ffmpeg` on `PATH`. `chosen_blender` in `berd.blender_executable` is the one place that picks the Blender. `backend_for(storage, blender, ffmpeg)` in `berd.backends.backend_choice` gives the backend that renders the jobs of a storage: [the Modal backend](#the-modal-backend) for a Modal Volume, and the local backend for every other storage. `berd` and the tools of `berd mcp` get their backend from it, and it is the only place that picks one.

```python
backend = LocalBackend(storage, blender="/path/to/blender")
backend.check(spec)
job_id = backend.submit(spec)
backend.status(job_id)
backend.cancel(job_id)
```

- A chunk or a stitch that fails or takes too long is stopped and tried again, `attempts` times in all (default 3). After that the reason is written to `jobs/<job id>/error.txt` and the job is `failed`. The time allowed is `frame_timeout` for each frame of a chunk and `stitch_timeout` for the stitch (default one hour each).
- `cancel` takes effect at once and for good: a cancelled job never becomes `done`. A job that is `done` stays `done`: a cancel of a job that has its video writes nothing, and its answer shows the job as `done`. The work in progress is stopped within about a second, and a chunk that starts after the cancel renders nothing.
- Jobs do not queue. Two jobs submitted together render at the same time.

### The chunks of a job

A job renders its frames in chunks. One Blender process renders the frames of a chunk, one after another, and a chunk is what a worker is handed. `JobSpec.chunks()` gives the chunks, and the backends, the workers and the status take them from there, so `job.json` alone settles them.

- **A job that `berd submit` or `submit_render` starts names no chunk size.** Its `job.json` says `"chunk_size": null`, and its frames are split to fit its workers, by `in_whole_rounds` in `berd.core.job`. No option or variable sets a size.
  - **Every round has a chunk for each worker.** The number of chunks is a multiple of `max_workers`, and the chunks are of one size, give or take a frame, the longer ones first. Workers that start together and are alike so end within a frame of each other. 48 frames on 4 workers are 8 chunks of 6. 124 frames on 10 workers are 20 chunks, four of 7 frames and sixteen of 6.
  - **A chunk has 8 frames at the most,** and the job has the fewest rounds which that allows: 80 frames on 10 workers are one round of 8 frames each, and 81 frames are two rounds, one chunk of 5 frames and nineteen of 4. Chunks stay that small for three reasons. A chunk may take [2 hours](#the-modal-app) and no more. A worker that comes late or is slower than the others holds 8 frames at the most, and the others take the chunks that wait. And a job that got only some of its workers [renders on with those](#a-chunk-that-no-worker-starts-on), chunk by chunk.
  - **A job has a chunk for each of its workers when it has the frames for it,** and for the most workers it has the frames for when not (`workers_with_a_chunk`). 124 frames on 50 workers are 50 chunks, twenty-four of 3 frames and twenty-six of 2. Two things say how many frames that takes, and tests hold both against the code of the estimate and of the look:
    - **A chunk has 2 frames at the least.** From two frames a chunk tells the time of a frame apart from its start, which [the estimate](#test-render-and-estimate) goes by. A chunk of one frame cannot: an estimate from one stops no job. So 62 frames on 50 workers are 31 chunks of 2.
    - **A job whose workers have no frame at [the look for a first frame](#test-render-and-estimate) costs more than its limit.** The job then goes on with one worker, which must slow no job that fits. Each worker at work has had its part of the share of the limit that is spent by then, and a frame costs as much or more, so the job has as many frames as there are such parts in the limit: 4 for each of up to four workers, where the share is a quarter, and 12 more than it has workers from there on. 8 frames on 4 workers are 2 chunks of 4 as before, 16 frames on 10 workers are 4 chunks of 4, 17 are 5 chunks, and 22 are 10: two of 3 frames and eight of 2.
    - **So a job has a chunk for each worker** from 4 frames a worker on up to four workers, from 17 frames on five, 22 on ten, 24 on twelve, and from 2 frames a worker beyond that: 100 on fifty. A job of 7 frames or fewer is one chunk.
    - **What the look gives up for it.** The frames are just enough where a worker's first frame takes no longer than a later one. Where it takes longer, a job that fits its limit can have no frame at the look, and goes on with one worker until its estimate. Worked out with stand-ins for the workers, at 102 seconds a frame on A10 cards: a job with the fewest frames for its workers keeps them all when its limit is above its cost times this, where a first frame takes twice and three times as long as a later one: 1.7 and 2.1 on four workers with 16 frames, as before; 1.5 and 1.6 on ten with 22; 1.4 and 1.5 on twelve with 24; 1.1 and 1.2 on twenty with 40; and any limit above its cost on 31 with 62 and on fifty with 100 or 124. Before, ten workers had 40 frames or more, and kept them with any limit above the cost and with 1.1 times it. With a limit a fifth above its cost and a first frame of three times a later one, every job of ten workers or more that was tried keeps them from 44 frames on.
    - **Why one round of 2 and 3 frames, and not shorter chunks in more rounds.** Frames are whole: 124 frames on 50 workers leave some worker 3, however they are split, so the job takes a start and three frames at the least, and one round takes that: every worker starts Blender once and no chunk is handed over. In chunks of one frame a worker's second and third frame would each come after a hand-over of 1 to 2 seconds and a start of Blender, which the owner's scene of 30 November 2026 took up to 13 seconds for against 101 for a frame, and the job would pay 124 starts where it pays 50.
    - **What the estimate gives up for it.** A chunk tells its frame times after three frames, or after all it has. A job of one round of 2 and 3 frames so has its estimate when its chunks of two end, which is when most of it is rendered, where a round of 4 frames had it after three of four. A job that costs more than its limit is stopped at its estimate only where the limit pays until then. With a lower limit it ends at its cost limit, with the frames it has and no estimate, unless it had no frame at the look and went on with one worker. Worked out with stand-ins for the workers, 124 frames of 102 seconds whose Blender starts in 10: on fifty workers the job is stopped at its estimate with a limit of 0.9 times its cost, having 100 frames, ends at its limit with no estimate at 0.6 to 0.8 times, having 50, and goes on with one worker below that. On 31 workers it is the estimate at 0.8 and 0.9 times, the limit at 0.5 to 0.7. And `estimated_seconds` takes the mean of the workers, where the job ends with its longest chunk: for 124 frames of 101 seconds on fifty workers it said 277 seconds and the job took 344, where on 31 workers it said 430 and the job took 452.
  - **On this machine** a job has one worker, so its chunks are of one size, give or take a frame: 20 frames are chunks of 7, 7 and 6.
- **Before, a chunk had 4 frames at the least on any number of workers,** so a job with fewer than 4 frames for each worker left workers out: 124 frames on 50 workers were 31 chunks of 4, and 19 workers that were asked for rendered nothing. The four were for the estimate, which took three frames of one chunk and now [takes two](#test-render-and-estimate), and for the look, which then came at a quarter of the limit for any number of workers.
  - **What the 19 workers give, worked out for that job** from 102 seconds a frame on an A10 at 4096 by 3072 and the count's price of such a worker, $0.000385 a second: the longest chunk has 3 frames where it had 4, so the frames are there 102 seconds sooner. With [the kernels `berd` compiled](#a-job-on-a-gpu), where a worker takes some 9 seconds before its first frame begins, that is 315 seconds from a worker's start to the last frame where it was 417, for 19 starts more, $0.07. Without them, where a start is about 150 seconds, it is 456 where it was 558, for $1.10 more on workers that cost $6.66 before.
  - **Not measured on Modal.**
- **Before that, every chunk but the last had 8 frames, whatever the workers,** and the last round could have fewer chunks than the job had workers. 48 frames on 4 workers were 6 chunks: two workers rendered the last two, and two had nothing left for the time of a whole chunk. On 30 November 2026 a job of 124 frames on ten GPU workers, in 62 chunks of 2 frames that were set by hand, had two chunks in its seventh round. Eight cards had nothing left 2.3 to 3.3 minutes before the job had its last frame, 25.5 minutes after the submit.
- **What this split gives up.**
  - **The end is even to a chunk, not to a frame, when the workers are not alike.** The split is made before any worker has started. A worker that comes late, or is slower, leaves the last round uneven as before, by up to 8 frames. Smaller chunks would even that out sooner, and would cost a start of Blender and a hand-over for each.
  - **One chunk for each worker would save the hand-over between rounds:** a worker took its next chunk 1.3 seconds after its last in that job, 2.5 at the most. Only a job of up to 8 frames for each worker has one round.
  - **A job with few frames starts more workers than before:** 16 frames on 4 workers are 4 chunks of 4, where they were 2 chunks of 8 on 2 workers. It ends sooner, costs the start of two more containers, and its cost limit holds [what is held for each](#limits-of-a-job).
  - **The chunks of a job depend on its `max_workers`,** so two jobs of one snapshot with different workers have different chunks. Nothing reads the chunks of one job for another.
  - **A `berd` from before this cannot read such a job:** it refuses a `job.json` whose `chunk_size` is `null`. The app on Modal is deployed from the `berd` that submits, so only a status asked by an older `berd` meets that.
- **A job that names a size has chunks of that size and a last one with the rest.** `chunk_size` is an integer in a `JobSpec` built in Python, as the tests build theirs, and 8 where it names none. A `job.json` without the field is read as 8.
- **Not built:** chunks sized by what a frame of the job takes, which is known once the job has its estimate. The chunks would then have to be written to storage, since a status works them out from `job.json`.

### The Modal app

`berd.backends.modal_app` defines the app that runs jobs on [Modal](https://modal.com): the process of a job, and the workers that render its chunks. [The Modal backend](#the-modal-backend) submits jobs to it.

```bash
berd deploy
```

`berd deploy` puts the app, named `berd`, into the Modal workspace of [the Modal token of the machine](README.md#where-a-job-renders), and prints what it deployed:

```json
{
  "app": "berd",
  "version": "0.1.0",
  "job_process": "run_job",
  "links": "https://<workspace>--berd-links.us-east.modal.run",
  "workers": {
    "5.2.5": "render_chunk_blender_5_2_5"
  }
}
```

`links` is the address Modal gives the function that serves [the links](#links-to-objects-in-a-modal-volume). In the default environment of a workspace it starts with the name of the workspace. In another environment the name of the environment follows it: `https://<workspace>-<environment>--berd-links.us-east.modal.run`, as a deploy into an environment named `owed-bf0d` printed on 27 Nov 2026.

The first deploy builds the images on Modal, which took 45 s when it was tried. After that a deploy takes about 2 s and replaces the app. A deployed app runs nothing until a job is submitted, except [the sweep](#the-sweep), a few seconds every five minutes, which costs about a cent a day, and [the expiry](#expiry-of-old-jobs) once a day. It works the same from a checkout and from an installed `berd`.

- **The app takes one of the scheduled functions a workspace may have.** Modal limits how many functions with a schedule a workspace has deployed, over all its apps and environments: 5 on Modal's free plan, the plan this was built on, as Modal's refusal said on 27 November 2026. The app has one, the sweep, so five apps are the most there, and fewer when the workspace has other scheduled functions. Modal refuses a deploy over the limit with `Deployment failed: reached limit of 5 scheduled functions (# already deployed => 4, # in this app => 2). Please upgrade your workspace plan and re-deploy: https://modal.com/settings/<workspace>/plans`. That refusal was seen when the app still had two scheduled functions, the sweep and the expiry.

A deploy that Modal refuses because the workspace has no room for another function with a schedule ends in one line that says so and what to do, from `berd deploy` and from a submit that deploys: `berd deploy: The Modal workspace may have 5 functions with a schedule over all its apps, and with the app berd it would have more, so the app was not deployed. Stop an app that is not needed (`modal app list`, then `modal app stop <app>`), or move the workspace to a plan that allows more. Modal said: Deployment failed: reached limit of 5 scheduled functions (# already deployed => 4, # in this app => 2).` The number is the one Modal names.

`berd deploy` waits for Modal a bounded time: 60 seconds for the question which jobs have not ended, 60 seconds for the stop of each job with `--stop-jobs`, and 15 minutes for the deploy, as a deploy by `submit` does. After that it exits 1 with one line. For the deploy: `berd deploy: Modal did not answer within 900 seconds when the app berd was deployed. Until a deploy has ended, the app on Modal may be the one from before. Run `berd deploy` again.` For the stop of a job: `berd deploy: Modal did not answer within 60 seconds when job 5f4e3d2c1b0a was to be stopped, so it may still render. Nothing was deployed. These jobs were stopped and stay cancelled: 0a1b2c3d4e5f. Run `berd deploy --stop-jobs` again.` With `--stop-jobs` both lines name the jobs that were stopped before Modal fell silent, and say to run the command with `--stop-jobs` again; a job that is stopped already is left as it is by that.

- **A deploy stamps the app** with four tags: `berd-app`, the name it was deployed under, by which the app finds [its own registers](#the-sweep), `berd-version`, the version of the package that deployed it, `blender-versions`, the Blender versions it has workers for, joined by `_`, and `berd-source`, a fingerprint of what the app is built from: 16 hex digits of a hash over every `.py` and `.toml` file of the package and over the versions of the packages its images install. Two installs of the same code have the same fingerprint, whatever else lies in the folder. Anyone with the token reads them without starting anything: `modal.App.lookup("berd").get_tags()`. A version such as `0.2.0+local` is stamped as `0.2.0`, because a tag takes no plus sign. An app that was deployed before the stamp existed has no tags.
- **Modal limits how fast a workspace makes apps.** A deploy that makes the app, the first one in a workspace or the one after the app was stopped, can be answered with `App create rate limit exceeded. Please wait and retry.` when other apps were made in the same seconds. The deploy then waits 10, 20 and 30 seconds and tries again each time, and says so on stderr: `Modal limits how fast a workspace makes apps: App create rate limit exceeded. Please wait and retry. Trying again in 10 seconds.` That is a minute of waiting inside the 15 minutes a deploy may take. If Modal still refuses, the command ends with Modal's sentence in one line: `berd deploy: App create rate limit exceeded. Please wait and retry.`, and a submit with `Modal did not take the app berd, so nothing renders. Modal said: App create rate limit exceeded. Please wait and retry.` A refusal that waiting does not lift is not waited for, such as the limit on the scheduled functions of a workspace, which has a line of its own. On 27 Nov 2026 two deploys of a test run met the limit 12 seconds apart, and the next deploy, about 20 seconds later, got through. `berd up` and the tool `start_workstation` make the app `berd-workstations` the first time in a workspace, and wait and try again in the same way, inside the 15 minutes a start may take: on 27 Nov 2026 a `berd up` two seconds after a `berd deploy` in a new Modal environment was refused, and one 34 seconds later got through. If Modal still refuses, `berd up` ends with `berd up: App create rate limit exceeded. Please wait and retry.`, and the tool with the same sentence. Before Modal's client gives that answer it waits and tries by itself, for some ten to twenty seconds. Its own warning about that (`Warning: Received Status.RESOURCE_EXHAUSTED ... Retrying...`, three lines, and a second time where a log handler is set up) is not shown: `berd` writes one line for it, `Modal limits how fast a workspace makes apps. Waiting until it takes this one.`, for a deploy as for a workstation.
- **A deploy ends every container of the old app.** Every deploy, by `berd deploy` and by a submit, uses Modal's strategy `recreate`. Measured on a small app of the same shape, where one call hands its inputs to a worker function, two at a time:
  - After the deploy every call ran the new code: the first ones too, and calls made through a handle from before the deploy. No container of the old app took a call.
  - A call that was running at the deploy was started again from its beginning on the new code, with the arguments it had.
  - Modal's default strategy, `rolling`, which the app used before, leaves the old containers up. Then a running job went on with its old workers, and for 10 to 15 seconds old workers took the calls of new jobs too. A job could so run on other code than its submitter deployed, and a later chunk of a running job could reach the new app.
  - **A deploy that no longer has the worker function of a running job fails that job**, with either strategy. That is the case when the new `berd` no longer pins the Blender version the job renders with.
- **So nothing deploys over the app while a job on it has not ended.** The jobs are found in the register of [the sweep](#the-sweep): every job a submit started, until the sweep has seen its end. A job counts as not ended while it is written and not closed.
  - `berd deploy` then refuses, deploys nothing and exits 1: `berd deploy: 2 jobs have not ended on the app berd on Modal: 0a1b2c3d4e5f, 5f4e3d2c1b0a. A deploy stops every job on the app. Wait until they have ended, or stop them and deploy with `berd deploy --stop-jobs`.`
  - `berd deploy --stop-jobs` cancels those jobs, deploys, and prints their ids as `stopped_jobs`. The jobs read `cancelled`.
  - A submit that would deploy refuses in the same way; see [the Modal backend](#the-modal-backend).
  - With no job that has not ended, and where the workspace has no app yet, `berd deploy` deploys as before.
  - **A job in the register whose storage cannot be read** counts as not ended, because nobody can tell that it has: Modal refuses the read, or does not answer. The line names the job, its storage and what Modal said, so a submit and `berd deploy` refuse for a job the user can find. `berd deploy --stop-jobs` cannot cancel such a job in its storage, so it stops the app, which ends every call on it, takes the job out of the register, and deploys. The job is listed under `stopped_jobs`. Nobody outside can write into its storage that it was stopped, so what it reads there afterwards is what its own job process still wrote:
    - **`failed`, when the job process saw its workers end before it was ended itself.** Both were seen on real Modal on 27 November 2026. In the runs where it read `failed`, the containers of the stopped app were gone 4 to 7 seconds after the command returned, and in that time the job process wrote the job as failed. The reason says what happened: `Modal ended the worker for frames 9 to 16 before it had rendered them. That happens when the app is stopped while a job renders, or the call is cancelled there. Submit the snapshot again.` It is `failed` and not `cancelled`, because `cancelled` is what `berd cancel` writes into the storage of a job, and here nobody who can write there asked for it; a job whose process is stopped on Modal reads `failed` in the same way.
    - **As it did, `rendering`, when the job process was ended first.** It stays so until someone who can write there runs `berd cancel`, which marks it `cancelled`. The job is out of the register, so the sweep does not end it.
  - **A job whose Volume Modal no longer has** has ended: its entry is taken out of the register and nothing is refused for it. Whether the Volume is gone is asked of Modal by its name, apart from the read that failed. [The sweep](#the-sweep) forgets such a job in the same way.
- **What this does not close.**
  - A job that another `berd` submits in the second or two between the look into the register and the deploy is stopped by the deploy. Modal starts its call again on the new code, where it then runs or fails.
  - A job whose process is gone and that the sweep has not ended yet keeps a deploy away until it is swept, which happens within five minutes, or cancelled.
  - The container that serves the links of videos is ended as well, so a download in progress at the moment of a deploy breaks.
  - Two builds of one version wait for each other's jobs to end.

| Function of the app | Arguments | Does |
| --- | --- | --- |
| `run_job` | `storage`, `job_id`, `gpu=None`, `start_minutes=10` | The process of one job. It hands the chunks of the job to the worker of the job's Blender version, as many at a time as the job has workers, then stitches the video and ends the job through `job_process.run_job`. It returns nothing; the job's state is in storage |
| `render_chunk_blender_<version>`, one for each Blender version the lock pins for Linux | `storage`, `job_id`, `start`, `end` | One chunk: `render_chunk` with the Blender of its image. It writes `jobs/<job id>/started/frames_0001_0008` when it has the chunk, for [the start limit](#a-chunk-that-no-worker-starts-on), and returns the frames it stored. Called with `frame_times=True`, it also writes when it stored its first three frames, for [the estimate](#test-render-and-estimate) |
| `sweep` | `register=None`, `storages=None` | [The sweep](#the-sweep), the one function of the app that Modal runs on a schedule: every 5 minutes. Without a register, as the schedule calls it, it takes the one of its own app. It stops and ends jobs that would otherwise be left as they are, then starts `expire` when that was last started a day ago or more. It returns the ids of the jobs it left, forgot, stopped and ended |
| `expire` | `storages=None` | [The expiry](#expiry-of-old-jobs). The sweep starts it once a day, with the register of the storages the sweep used; it removes the jobs that nothing was written for in the days their storage keeps them. It returns the ids of the jobs it removed, for each storage |
| `links` | A web address, not called by name | Serves one object of a [Modal Volume storage](#modal-volume) for each [link](#links-to-objects-in-a-modal-volume) that storage signed. `berd.backends.modal_links` is the WSGI application behind it |

- **The storage is an argument.** The app builds no storage. Whoever starts `run_job` passes a `Storage`, and `run_job` passes it on to the workers. So the storage must pickle, and must work inside a Modal container, which holds no token of its own. The job process may use the workspace; [a worker may not](#what-a-worker-reaches), and works on the mounted folder. The [Modal Volume storage](#modal-volume) does both.
- **The Volume of the storage is mounted for the call.** No Volume is named when the app is deployed. For a job in a Modal Volume, the caller asks Modal to mount that Volume in the container of `run_job`, and `run_job` asks the same for its workers: `with_its_volume(function, storage)`, which is Modal's `with_options(volumes=...)`. A `run_job` that finds the Volume mounted works [on the mount](#modal-volume); one that does not goes through the SDK. Either way the job ends the same, so a `run_job` started without the mount still renders. Its workers always get the mount.
- **A worker is handed the Volume it mounts.** `run_job` looks the Volume up once and gives it to each chunk as an argument. The worker commits and reloads through that Volume and works on the folder alone: it looks nothing up by name, and it does not ask for the Dict of the Volume. See [a container that reaches only its mount](#modal-volume).
- **A worker is cut off from the Modal workspace.** The worker functions are deployed with Modal's `restrict_modal_access`. Blender runs in the worker, on a scene that somebody made, so whatever gets to run there has the worker's reach and no more. See [what a worker reaches](#what-a-worker-reaches).
- **A worker for each Blender version.** A job renders with the Blender that saved its snapshot. Each pinned version has its own image and its own worker function. A job for a version without a worker fails with `The job needs Blender 5.3.0, and this app has workers for Blender 5.2.5 only.` The lock pins one version today.
- **Images.** Modal builds them from what `modal_app.py` says: Debian, the libraries Blender loads, and Blender from the sources of the lock, kept only when the archive has the pinned SHA256. An archive that differs is not unpacked, and an image for which no source delivers the pinned archive does not build. The image of the job process has ffmpeg instead of Blender. Both get the package as it is installed on the machine that deploys, and `zstandard` at the version installed there. A test fails when the worker or the job process imports a package the images lack, and when a library that `berd` names for a machine of the user is missing from the libraries of the worker image.
- **EEVEE on a worker.** EEVEE and Workbench draw their frames. On a worker without a GPU Blender draws them with Mesa's software OpenGL (llvmpipe), which `libegl1` and `libgl1-mesa-dri` of the image bring. Tried without Modal, in a container built the way the Modal client builds the image (`python:3.13-slim`, `apt-get update`, `apt-get install -y` with the same packages), on Debian bookworm and on trixie, since the image builder version of a workspace picks the Debian: the worker's own Blender command rendered an EEVEE snapshot in both. Blender's default scene at 1920x1080 took 24 s a frame on bookworm and 14 s on trixie, on 4 cores, after a first frame of about 30 s that compiles the shaders. On Modal it is faster, since a worker there may use 20 cores. Measured on 27 Nov 2026 with that scene on one CPU worker, in an image of Debian trixie with Mesa 25.0.7: the frames render, at 6.3 s a frame, and the first frame of a chunk comes about 26 s after Blender starts, 32 s for the first chunk. A chunk of 8 frames is so about 50 s of frames and 26 s before them, and the scene has 32 chunks. The estimate of the job for all 250 frames was 40 minutes of a worker and $0.72, and for the four workers a job has by default about 10 minutes and $0.68. So that scene stays under the default cost limit of a job, $1. The whole scene was not rendered: the job had a limit of $0.05, and its estimate stopped it.
  - **On a worker with a GPU Blender draws with the card,** and the image needs nothing for it: Modal puts NVIDIA's own EGL, GLX and Vulkan libraries into a GPU container, with the files that name them, and `libegl1` of the image finds NVIDIA's before Mesa's.
  - **Measured on 27 Nov 2026** in one GPU container (RTX PRO 6000, driver 620.70.06), with the worker's own command on Blender's default scene at 1920x1080 with 64 samples: 0.20 to 0.31 s a frame, drawn by "OpenGL 4.6.0 NVIDIA 620.70.06". The first frame of a new container was rendered 8.8 s after Blender started, 8.4 s of it the first render; a second Blender in the same container had its first frame after 1.0 s.
  - **The status of a job tells the two apart:** `rendered_on` names `CPU` with llvmpipe for frames drawn in software, and `OPENGL` with the card for frames the card drew. See [the device record](#worker). A job that was given a GPU [stores no frame that software drew](#the-modal-app).
  - **Not measured:** an EEVEE job on GPU workers, and a scene heavier than that one. Storing a frame took up to 0.7 s in the Cycles job, more than such a frame takes to draw, so in a job the storing may set the pace.
- **Attempts.** Modal runs a chunk that fails up to 3 times, each attempt for 2 hours at most. When a chunk has failed 3 times, the job process stops the chunks that still run and starts no further one. The stitch is tried 3 times inside the job process. After that the job is `failed`, with the same sentences as on the local backend. The job process itself may run for 24 hours, which is the longest Modal allows.
- **Workers.** At most 50 containers of a worker function run at once for one job: the workers of a job mount that job's folder, and Modal keeps the containers of one mount apart from those of another. Nothing caps the workers of all jobs of a Volume together. What bounds them is each job's [own number](#limits-of-a-job), 4 unless it is set and [50 at most](#limits-of-a-job), each job's cost limit, and the limits Modal sets for the workspace. A worker may use 20 cores, which is the limit Modal sets for a function that asks for 4; `modal_app.py` writes it out because the cost of a job is counted with it. A container leaves 2 seconds after its last chunk. The job process starts each chunk as a call of its own. In each of its rounds it asks which have ended, [all the calls that are out at the same time](#the-rounds-of-the-job-process), and then waits half a second (`berd.backends.chunk_calls`). A call that has not ended answers with Python's `TimeoutError`, so a worker passes a `TimeoutError` of its own on as `ChunkTimedOutError`, which fails the chunk like any other error.
- **Links.** The function `links` runs on a quarter of a core without Blender or ffmpeg. At most 2 containers serve 4 requests each at once, and a container leaves 60 seconds after its last request.
- **A deploy sends Modal nothing about a git checkout.** Modal's client asks git, in the folder a deploy runs in, for the commit, the branch, the author's name and e-mail and the address of `origin`, and sends them along; an address with a token in it would go with them. For the time of the deploy `GIT_DIR` points at an empty folder, so git finds no repository and Modal's history of the app shows no commit. Starting a workstation with `berd up` deploys nothing, and Modal's client asks git nothing for it.
- **A job stops on the mark in storage alone.** The job process looks for the end of its job in storage before it hands out the first chunk, and every 5 seconds while chunks render. When the job was cancelled, or ended by anything else, it stops the chunks it started, publishes nothing and writes `closed`. So a job can be stopped by `cancel_job` whatever became of the process that submitted it, and it needs no call on Modal to be cancelled. The watch does not run while the video is stitched; a cancelled job gets no video all the same, because its claim is taken.
- **A worker stops when its job has ended, without the job process.** A job process that Modal cancels stops its chunks on its way out. One that dies without a word, with its container, cannot, Modal does not stop the calls of its chunks for it, and nobody else knows their ids. So a worker looks for the end of its job in storage itself: when it has read the job, before it starts Blender, and then every 5 seconds for as long as Blender runs, whether a frame comes or not. The end is the claim of the job, `jobs/<job id>/claim`, which a cancel, the job process and [the sweep](#the-sweep) all write first. A worker that sees it stops Blender, writes `the job has ended, so the chunk stops after 20 frames` to the log and returns the frames it stored. Its call does not fail, so Modal does not try it again, which would start a container each time. Blender is stopped in the middle of a frame, so a worker stops within 5 seconds and the time of a look, also one that has stored no frame yet, such as a GPU worker that compiles its kernels, and one whose Blender hangs. Before, such a worker of a job without its process ran to the worker's time limit of 2 hours. A look is one reload of the mounted Volume and the read of one small file; it runs between two lines of Blender's output, while another thread goes on reading that output, so Blender renders on meanwhile and a frame that finishes during a look is stored right after it. The worker writes how long its first look took to the log: `the first look for the end of the job took 0.50 seconds`. On real Modal, on 27 November 2026, a look took 0.4 to 0.8 seconds, and a job that looked every second, through the start of Blender and the render, stored its first frame as fast as one that did not look: 5.4 seconds after Blender started.
- **The job process writes the id of its own call** to `jobs/<job id>/modal-call` when it starts, so the id is there even when the submitter never wrote it.
- **The video waits for the last few frames only.** Reading 48 frames of 1920x1080, 135 MB that were stored moments before, took the job process 10 to 18 seconds through its mounted Volume, however many it read at once, and that was most of the video step: ffmpeg itself needed about a second. So the job process fetches the frames while its chunks render: every 2 seconds it lists the frames in storage and fetches the new ones, 8 at a time, through Modal's client, which is not bound to the speed of the mount. When the last chunk is done, only the frames of the last seconds are left to fetch. Measured on real Modal on 27 November 2026, with 48 such frames arriving over 40 seconds as from four workers: from the last frame to the stored video 14.6 and 18.7 seconds before, 4.1 and 3.2 seconds after. A look that fails is tried again 2 seconds later, and what was not fetched by then is fetched by the stitch, which says what is wrong with a frame as before.
- **The job process runs in Modal's region `us-east`.** `ModalBackend` starts it with that region (`JOB_REGION` in `berd.backends.modal_regions`, the one place that names a region).
  - **Why.** Every step of the job process goes through Modal's servers, which are in Virginia: a commit or a reload of the Volume, the copy of the snapshot, the start of a chunk's call, the question whether it has ended. With no region asked Modal places a container anywhere in the world. Of 40 containers of the job process's size, started with no region on 28 November 2026, 15 ran in `us-east`, 13 in `eu-west`, 4 in `us-west`, 2 in `us-central`, 5 in Asia and 1 in Canada.
  - **Measured on real Modal on 28 November 2026,** with a stand-in that has the job process's image, cores, memory and mount and runs the job process's own code for each step around its chunks, on 16 frames of 3.7 MB whose bytes Modal had never stored:

    | Where it ran | Runs | All steps | The id of the call | The snapshot | Fetching the frames | Storing the video | Start of the container |
    | --- | --- | --- | --- | --- | --- | --- | --- |
    | `us-east` | 12 | 5.7 to 8.5 s | 0.20 to 0.51 s | 0.65 to 0.99 s | 1.7 to 2.7 s | 0.21 to 0.53 s | 3.5 to 5.4 s |
    | `us-central` | 1 | 8.9 s | 0.54 s | 0.98 s | 2.5 s | 0.51 s | 3.8 s |
    | `us-west` | 6 | 10.5 to 14.4 s | 0.53 to 1.40 s | 0.96 to 1.16 s | 2.9 to 4.3 s | 0.58 to 1.86 s | 5.2 to 6.3 s |
    | `eu-west` | 2 | 10.7 and 14.0 s | 0.56 and 0.62 s | 1.08 and 1.12 s | 3.2 and 3.5 s | 0.51 and 1.30 s | 5.2 and 5.5 s |
    | `ap-south`, `ap-southeast` | 2 | 23.2 and 22.8 s | 1.94 and 0.96 s | 1.63 and 1.90 s | 5.9 and 6.8 s | 1.35 and 1.19 s | 8.6 and 9.0 s |

    The CPU work was the same in every one of them, so it is the distance and nothing else. Two of the first five GPU jobs had a job process that was slow at every step, and their videos came 20 to 30 seconds later than the others'. Started the way `ModalBackend` starts it, the stand-in ran in `us-east` five times of five, and so did the job process of a real job.
  - **What it costs.** Modal charges 1.75 times its price for a container that is asked for in one region (1.15 times for all of `us`, which still reaches `us-west`). The job process is one core and, for frames up to 1920 by 1080, 2 GiB: $0.0000307 a second instead of $0.0000175, a tenth of a cent more on a job of 100 seconds. [The estimate and the cost limit](#limits-of-a-job) count it at that price (`NARROW_REGION_TIMES` in `modal_prices.py`, read from Modal's page on region selection).
  - **The workers of a job without a GPU are asked for in `us` and `eu`; workers with a GPU in no region.** Both are in `berd.backends.modal_regions`, as `WORKER_REGIONS` and `regions_of_workers`.
    - **Why.** A worker's storage steps go through Virginia too. Of 16 CPU worker containers started with no region on 28 November 2026, 3 ran in the Middle East or Asia. One of them took 45.7 s for a chunk that took 7 to 10 s from `us-west`: 21 s before Blender started and 12 s for one write of 8 frames. With the default of 4 workers about every second job drew such a worker. `eu-west` measured as far from Modal's servers as `us-west`, so leaving Europe out would buy nothing and halve the machines to take.
    - **What it costs.** Modal charges 1.15 times its price for a container asked for in broad regions. [The estimate and the cost limit](#limits-of-a-job) count a worker without a GPU at that: $0.00032 a second at the most, from $0.00028.
    - **A chunk that no worker has taken after 30 seconds is called again with no region** (`SECOND_TRY_SECONDS`), so the regions cannot hold a job up for long. Whether a container has taken a call is what Modal lists for the call, the same list the job process [stops free containers by](#limits-of-a-job); what a worker wrote can only keep a chunk from being called again, below. The first call is cancelled, and the log says `no worker took the chunk within 30 seconds in us or eu, so it is called again with no region`. When Modal does not answer with its list, nothing is called again. A later chunk is called where the chunk before it ended, so a worker that came from the second try keeps getting chunks and no later chunk waits 30 seconds again. The [start limit](#a-chunk-that-no-worker-starts-on) of 10 minutes stays as the last bound, counted from the second call.
    - **A chunk a worker took within the 30 seconds is not called again, and neither is one whose result is there.** Modal's list is [1 to 6 seconds behind](#the-modal-backend), so one listing that names no container at 30 seconds does not say that none took the call by then. The job process calls a chunk again only when a second listing, read at least 8 seconds after the first (`LIST_CATCHES_UP_SECONDS`), names no container either. So a chunk that nobody takes is called again about 38 seconds after its first call. Right before it calls a chunk again, it asks the first call for its result once more, and leaves a call alone that has one.
      - **Why.** On 30 November 2026 a job's two chunks waited for one container that came after 21.5 seconds. It took the second chunk 27.9 seconds after its call and had it done 3.5 seconds later. Half a second after that the job process called that chunk again: the one listing had not named the container yet, and the round asked for second tries before it asked the calls for their results. A worker in `eu-south` came 24 seconds later and found the frames stored. The video came 27 seconds late.
    - **While workers still come to the job, no chunk is called again.** The 30 seconds count from the call, and from when a new worker last came to the job: the last time a container that had held no chunk of the job wrote that it [started on one](#a-chunk-that-no-worker-starts-on). The fifty workers of a job do not come at once: 10 by 15 seconds, 25 by 37 and 40 by 74 in a job of 30 November 2026. While they come, the regions are not holding the job up, and a chunk that waits is about to be taken by the next of them. A worker that takes its next chunk is not a worker that came. A listing from before a worker came counts for nothing, so a chunk is called again about 38 seconds after the last worker came, when none has taken it.
      - **Why.** In that job the 19 chunks that still waited were called again 46 to 48 seconds after their calls. Workers had taken 9 of them 0.9 to 3.6 seconds before, which Modal's list did not show yet, and were cut off. The other 10 were taken while the job process was withdrawing the calls one by one, by the containers it had just cut off: a container took a chunk, lost it a few tenths of a second later, and took the next. Each of the 19 then waited 8 to 50 seconds for a container of the other kind, since a call with no region is another function to Modal and the containers that were there cannot take it. The job's estimate said 84 seconds; after 147 it had 197 of 200 frames. Asking the calls [together](#the-rounds-of-the-job-process) does not change this: a job of that day with it had 22 of its 50 chunks called again.
      - **Why 46 seconds and not 38.** The job process looks for second tries once a [round](#the-rounds-of-the-job-process), and a round took about 3.5 seconds with fifty workers then: the first listing came up to a round after the 30 seconds, the second counted only once 8 seconds had passed, and its answer was read a round later.
    - **A chunk a worker has started on by then is not called again either.** Right before it withdraws the calls, the job process reads once which chunks a worker wrote that it started on, and leaves such a chunk with its worker. The log says `a worker has started on the chunk by now, so it is not called again with no region`. Modal's list can be 6 seconds behind; a worker writes its start 0.3 to 1.3 seconds after it took the chunk. When that cannot be read, nothing is called again and the chunks wait their seconds once more; the log says `the job process could not read which chunks have started, so it calls none again for now:` and why.
      - **What a worker can do with that.** Whether no container has a call still comes from Modal's list alone. What workers wrote can only keep a chunk from being called again: a worker that writes starts it does not have, or as a container that it is not, keeps chunks of its own job waiting for a worker in the regions, where the workers of the job take them as they get free. It reaches no other job, since a worker [mounts the folder of its job](#what-a-worker-reaches) and nothing else.
      - **The calls are all withdrawn before one is made again,** so that a worker has as little time as can be to take one in between.
      - **What is left.** A chunk a worker takes in the second before the calls are withdrawn, before it has written its start, is still called again and its worker cut off: with what Modal offers, nothing shows that moment. And a container Modal starts in place of one it ended counts as a worker that came, so chunks that wait beside such a job are called again later than 38 seconds.
    - **On Modal on 30 November 2026,** without a GPU, with workers that were made to come slowly: a scratch build let a job have few containers at first and one more every few seconds. Seconds are from the start of the job process.

      | | Fifty workers, before | Fifty workers, now, two jobs | Ten workers, before | Ten workers, now |
      | --- | --- | --- | --- | --- |
      | Chunks, and frames in each | 50 of 4 | 50 of 4 | 10 of 12 | 10 of 12 |
      | Chunks a worker first took after 38 seconds | 13, the last at 50 | 32 and 29, the last at 61 and 58 | 4 | 3, the last at 49 |
      | Chunks called again with no region | 7, at 49 to 50 | none | 4, at 46 | none |
      | Of those, a worker had the chunk | 6, for 2.2 to 5.0 seconds | | none | |
      | The last chunk was done after | 92.5 | 86.4 and 84.5 | 148.2 | 105.7 |

      In the job of ten workers before, no worker had come for 18 seconds when its four chunks were called again, and containers in the regions took the withdrawn calls 11 to 14 seconds later all the same: a call that is withdrawn before a container has it can still reach one. Without that build, the workers of three jobs of fifty workers that day came later than 38 seconds by themselves, of eleven such jobs looked at, and 19, 22 and 39 of their chunks were called again; all three ran before this rule. **Not seen on Modal with the rule:** chunks called again after 30 seconds without a new worker, the line about a chunk that has started by then, and a job whose workers come slowly by themselves.
    - **Why not `us-east` alone, and why none for a GPU.** `us-east` costs 1.75 times, and only 2 of those 16 workers landed there by themselves. Of 21 containers with an RTX PRO 6000 in the first eight GPU jobs, none was far away by its storage steps, and a region would add 15 percent to every second of a GPU.
    - **Measured on real Modal on 28 November 2026,** without a GPU. Eight containers of a worker's size started at once in the regions: 4 in `eu-west`, 3 in `us-west`, 1 in `us-east`, each 4.0 to 5.4 s after its call. Eight with no region: one of them in `ap-south`, each 2.4 to 4.1 s after its call. A job of 64 Workbench frames at 1920x1080 on 2 workers had one in `us-east` and one in `us-west` and ran 75 s. A job whose chunks waited 1 second instead of 30 had both called again; workers in `eu-west` and `ap-northeast` rendered them, and all 16 frames were stored.
    - **Not known:** how often the regions make a chunk wait, and whether Modal's bill shows exactly 1.15. Two containers that slept the same 240 s cost 1.20 times as much in the regions, and 16 short ones 1.18 times; a container in the regions that is billed a few seconds longer explains both, and neither fits 1.75. A container that took a call just before it was cancelled is not stopped by the job process; Modal lets it go after some seconds.
    - A worker's region sets how long its frames take to store: a frame of 3.7 MB took 0.5 to 0.6 s from `us-east`, 1.0 s from `us-west` and 1.2 to 1.6 s from `eu-south`.
  - **Both write where they run** to Modal's log: `the job process is in us-east`, and for each chunk `the worker is in eu-west`. The region is the one Modal names in the container's `MODAL_REGION`; without it the line says `a region Modal does not name`.
  - **Not known:** whether `us-east` alone ever makes the job process wait for a machine, and what a job does then. Its 12 starts there were the fastest. Nothing in `berd` limits that wait: the limit on [a chunk that no worker starts on](#a-chunk-that-no-worker-starts-on) is counted by the job process, so it does not cover the job process itself.
- **The cores of the video.** The job process asks for one core and may use 17: Modal lets a container use 16 cores more than it asks for, and ffmpeg takes them by itself. Encoding the 48 frames used 4.5 seconds of cores in about a second. Modal bills the cores for the seconds they are used.
- **What the containers write to Modal's log.** One line at each point where a job can wait, each with the time in UTC and the job: `2026-11-27T15:19:00.123+00:00 berd job 5c07d2e9a1b4: frames 1 to 8: the chunk is received`. `modal app logs berd` shows them. The video has four: `the video starts`, `the frames are fetched`, `the video is encoded`, `the video is stored`.

  | Who | Lines, in order |
  | --- | --- |
  | The job process | `the job process runs, its call is <id>`, `the job process is in <region>`, `the id of the call is written to storage`, `the snapshot is copied into the folder of the job`, and for each chunk `the job process starts the call of the chunk` and `the call of the chunk is started, <id>`; when no worker took the chunk in its regions, about 38 seconds after its call, `no worker took the chunk within 30 seconds in us or eu, so it is called again with no region` and the two lines again |
  | A worker, for its chunk | `the chunk is received`, `the worker is in <region>`, `the Volume is mounted` (or `no Volume is mounted, storage goes through requests`), `the job is read from storage`, `the scene is fetched`, `Blender starts`, `the first frame is stored`, `Blender wrote the <n> frames in … seconds, and they went to storage in <m> writes, the last one … seconds after it was written`, `<n> frames are stored, the chunk is done` |

  The time between two lines says where a slow start was spent: before `the chunk is received` it is Modal bringing the container up, after it the Volume, the scene or Blender. Two slow first chunks on 27 Nov 2026 could not be explained, because the worker wrote nothing.
- **Cancel.** When Modal cancels the call of `run_job`, the job process stops the chunks it started, since Modal does not stop them by itself. It then publishes nothing and writes `closed`, as on the local backend. If nobody cancelled the job in storage, so that the call was cancelled on Modal itself or ran into its time limit, the job is `failed` and says so. A call that is cancelled before the process started, or whose container is killed, writes nothing; the Modal backend writes `closed` itself once Modal has taken the cancel, and the job is `cancelled` either way once `cancel_job` has run.

#### What a worker reaches

Tried on real Modal, from code that ran in a worker, and held by a test with the marker `modal`:

| | A worker | |
| --- | --- | --- |
| The folder of its job, `jobs/<job id>/` of its Volume | Reads and writes | It is the one folder of the Volume in the container. The job's snapshot is there as a copy |
| Another job of its Volume, or a snapshot where the snapshots lie | No | Not in the container |
| Commit and reload of that Volume, through the Volume it was handed | Yes | Nothing else works through that Volume: listing or reading it through the SDK is refused |
| The network | No | No name is looked up and no address is reached. Commit and reload of its Volume need none |
| Its own CPU, memory and GPU, until the time limit of the chunk | Yes | |
| The Dict of its Volume, which decides the claim of a job and signs links | Refused | |
| Any Volume, Dict, Queue or Secret by name, its own Volume included | Refused | |
| Another function of the app, such as the job process | Refused | It can neither find nor call one |
| A new Volume, Dict, app or sandbox | Refused | So it cannot start a container, with or without a GPU |

- **Refused means** Modal answers 401. The container signs in as itself, and Modal refused that identity every call on the workspace that was tried.
- **The Python of a scene does not run in a worker at all**: the worker opens the scene with scripts off. The cut is for what gets past that. With scripts let through in a copy of the package, the text block of a scene got 401 for the Dict, for another Volume and for the job process, wrote a file into its Volume, and reached the network, which a worker still had then. On workers that were not cut off, the same block read the Dict, read a file of another Volume and made a new Volume.
- **The job process is not cut off.** It starts the workers, cancels them, and claims the end of the job in the Dict, all of which need the workspace. So are the links function and the sweep. None of them opens a scene; the job process reads the frames the workers wrote and hands them to ffmpeg.
- **A worker mounts the folder of its job and nothing else.** Before it starts the first worker, the job process copies the job's snapshot to `jobs/<job id>/snapshots/<snapshot id>/`, inside the Volume. Modal makes the copy, and no byte passes through the job process: a file took 0.25 to 0.55 s whether it had 1, 20 or 200 MB. In the worker, `snapshots` beside the mount is a link to that copy, so the key of a snapshot reads the same there as everywhere.
  - **Why a copy, and not a second mount that cannot be written.** Modal mounts a Volume once in a container: two folders of one Volume are refused before the function starts.
  - **A worker can change its job's copy of the snapshot,** since the folder of the job is its to write. That spoils its own job and no other. The storage of the worker refuses a write to any key outside `jobs/<job id>/`.
  - **The copy is listed with the job** and goes when [the job expires](#expiry-of-old-jobs).
  - **A worker stages its writes in `jobs/<job id>/.staging`,** not at the top of the Volume, because a file can only be moved inside the mount.
  - **What a stopped worker leaves there is removed.** A worker that is stopped between the two commits of a write leaves its file in `jobs/<job id>/.staging`, where no listing shows it. The job process removes that folder once it has closed the job, and so does the sweep when it closes one. A worker that is still being stopped can write there a moment later, so the expiry removes the folder again, before it removes the objects of the job. A removal at the close that fails is said in the log and stops nothing.
- **A worker has no network** (`block_network`). Its storage is the mounted folder, and Blender is in its image, so a render needs none. A storage that is reached over the network cannot be used from a worker; no command of `berd` starts such a job on Modal, since the Modal backend is chosen only for a Modal Volume.
- **A worker that is handed a Volume it does not mount** stops with `The Volume <name> is reached here only as the folder /mnt/modal-volume-<name>, through the Volume that is handed over with the call.` It does not try the SDK.
- **A worker that fails while it starts cannot say why.** Modal refuses a cut-off container the call that reports a failed start. It was seen once, with a cut-off function whose module was missing from its image: the caller got no error and was still waiting after 110 seconds. The workers' image has their module. An error while a chunk renders comes back as before, and is tried again as before. A job whose worker fails in that way is ended by [the start limit](#a-chunk-that-no-worker-starts-on).

**The GPU is a setting of each job.** The workers are deployed without a GPU. A job whose `job.json` says `"gpu": "RTX-PRO-6000"` has its chunks run on containers with that GPU, and one that says `null`, the default, on CPU containers. Nothing is deployed again to switch. [The Modal backend](#the-modal-backend) writes the field when a job is submitted with `--gpu`: the card the submit names, or `"RTX-PRO-6000"` when it names none. `run_job(storage, job_id, gpu="RTX-PRO-6000")` gives a GPU to a job whose `job.json` has none, for a call by hand; the status of such a job does not say it.

- **A GPU given to a job is a GPU that is billed**, on whatever account the token belongs to. The default is none, and no test starts one: the tests of the option run against stand-ins for Modal.
- **A job that is given a GPU renders with OptiX, or not at all.** The job process tells each chunk so, and the worker passes it to Blender (`render_chunk(..., gpu_backend="OPTIX")`, `--gpu-backend OPTIX` for `render_frames.py`). On an RTX PRO 6000, a 1080p frame of the test scene took 2.7 to 2.9 s with OptiX and 3.3 to 3.5 s with CUDA, against 124 s on a CPU of 8 cores, so a chunk on the CPU of a GPU container pays for a GPU it does not use.
  - **Blender is asked for the OptiX devices, takes all of them and renders with them**, whatever the Cycles preferences select.
  - **A scene that is set to the CPU renders on the GPU.** A new scene of Blender is set to the CPU, and a job that is given a GPU is one that is to use it. The snapshot is not changed. The record of the chunk keeps `scene_device` `CPU`, names the OptiX device and says in `note`: "The scene is set to the CPU, and the job was given a GPU, so it rendered on the GPU."
  - **Where Blender finds no OptiX device, the chunk fails before a frame is rendered.** Blender ends with "The job renders on a GPU with OPTIX, and Blender finds no OPTIX device on this worker, so it renders nothing here.", followed by what the other backends list, such as `CUDA lists "NVIDIA RTX PRO 6000"`. The error of the chunk is that line after the last lines Blender printed, which hold what Cycles said about the driver.
  - **A frame that Cycles did not render with OptiX is not stored.** The worker reads the device of every frame from Cycles' report, as for the record, and fails the chunk with "The job renders on a GPU with OPTIX, and Cycles rendered frame 1 on CPU "…". The frame is not stored." So a GPU that Blender lists and Cycles cannot use does not go unseen.
  - **A frame that Blender drew in software is not stored either.** That is for a scene Blender draws, with EEVEE or Workbench. The worker reads what drew every frame, as for the record, and fails the chunk with "The job was given a GPU, and Blender drew frame 1 in software, on CPU "llvmpipe (…)", and not with the card. The frame is not stored." Software draws such a frame about 25 times slower than the card, at the price of the card. On a GPU worker the card answers `OPENGL` with "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2": that is how `rendered_on` of an EEVEE job read on 28 Nov 2026. A frame for which Blender names nothing that drew it is stored.
  - **A failed chunk is tried again as any other**, 3 times in all, and then the job is `failed` with that reason in `last_error`.
  - **It denoises on the GPU.** A scene of Blender denoises on the CPU unless its render settings say "Use GPU" for the denoiser, also when a GPU renders it, so the worker switches that on for the render: `denoising_use_gpu`. On an RTX PRO 6000 the denoiser took 0.05 s of a 1080p frame on the GPU and 1.0 s on the CPU, a frame of 2.7 s against one of 3.7 s. The kind of denoiser stays as the scene has it, and a scene that does not denoise is not denoised. Where no GPU can run the denoiser, Cycles runs it on the CPU by itself. A job without a GPU denoises where its scene says.
  - **A scene that renders with another engine than Cycles** is not asked for a device and not checked.
  - A job without a GPU, and every job on the machine of the user, renders as [the worker](#worker) says: with what the scene and the preferences name, and on the CPU where there is no GPU.
- **A new container loads its kernels for 6 to 7 seconds, unless it starts with kernels that are compiled already:** those `berd` compiled itself for its card, or those a worker of the same job kept. The NVIDIA driver compiles kernels the first time a container renders, and every new container does it again.
  - **Measured on 27 Nov 2026** on an RTX PRO 6000 (driver 620.70.06), three containers, with the test scene of the measurements: 17 meshes, 3 lights, 21 shaders, 1920x1080, 256 samples, denoised, and none of volumes, hair, point clouds, motion blur, subsurface scattering or ray tracing in a shader.
  - **The first frame of a new container took 9.0 and 9.7 s, of which 6.3 and 6.9 s loaded the kernels.** A later Blender in the same container loaded them in 0.16 s, and a frame took 2.7 to 2.9 s.
  - **Not measured:** a scene with one of those features, which needs other kernels, and another GPU or driver. Minutes, which this text expected before the measurement, were not seen.
  - **The driver keeps what it compiled in two places.** `OPTIX_CACHE_PATH`, which the image sets to `/var/cache/berd/kernels/optix`, got 1 MB. `~/.nv/ComputeCache`, outside the folder the image reserves, got 29.7 MB. Neither exists when a container starts.
  - **With both copied in from another container, on another machine, before the first Blender, the kernels loaded in 0.2 s.** Which of the two does it is not separated.
  - **A worker packs both as one tar archive,** the two folders as `optix/` and `compute/`, without the driver's lock file: 30.8 MB for the test scene.
  - **Run on a GPU on 27 Nov 2026,** two jobs of 48 frames on four GPU workers, the second with the caches of the first, which a job handed to the next then: a new container that fetched them stored its first frame 5.3 to 6.7 s after Blender started, against 11.8 to 12.6 s in a container that compiled. A fetch took 0.39 to 1.14 s, a keep 0.75 to 1.58 s, and the copy into the folder of the job 1.0 s. Three workers kept at once, and what they left unpacked.
  - **Only for a scene that renders with Cycles.** EEVEE and Workbench compile no kernels, so a job with a GPU for such a scene fetches and keeps nothing and has no set compiled. The job process and each worker read the engine from the manifest of the snapshot, on their mount. In the EEVEE job of 28 Nov 2026, before this, the copy took 0.44 s and the fetch 0.90 s, for caches the job could not use. When the engine cannot be read, the job goes on as for Cycles and its log says "the render engine of the scene was not read, so the job goes on as for Cycles: …".
  - **The job process copies no kernel caches into a job.** What a worker starts with is in the Volume of the sets, below, or was kept by a worker of its own job. A worker mounts the folder of its job and that Volume, and nothing else.
  - **A worker whose two folders are empty unpacks what it finds before Blender starts:** first what a worker of its own job kept, which holds what that worker was given and what it compiled besides; then the set `berd` compiled for its card and driver. A container that rendered before has its caches and fetches nothing.
  - **A worker whose render changed the caches keeps them** as `jobs/<job id>/kernels-kept-OPTIX.tar`: what it started with and what its driver added. That is the case where `berd` has no set for the card yet, and for a scene that needs kernels the set does not have. A worker of the same job that starts later takes that archive first. **It serves that job alone:** once the job is closed the job process removes it, after the video, on its mount.
  - **Changed means other kernels, not other bytes.** The driver's `optix7cache.db` is an SQLite database with a row for each kernel, and the driver writes the time into the column `timestamp` of that row at every render. In the run above every one of 12 chunks kept the archive again for those 3 bytes. So the caches are compared by the rows of that database without that column, and by the bytes of every other file. A database that cannot be read is compared by its bytes.
  - **No kernel cache goes from one job to the next through a render worker.** A render worker opens a scene a user gave, so what it writes reaches no other job. Until 30 November 2026 the job process moved what a worker kept to `kernels/OPTIX.tar` for the next job, and copied that into each job. Both are gone. A Volume that still has `kernels/OPTIX.tar` keeps it and nothing reads it; `modal volume rm <volume> kernels/OPTIX.tar` removes it.
  - **A cache never fails a chunk or a job.** An archive that cannot be read, a storage that does not answer and a set that cannot be unpacked are written to the log, and the driver compiles, which costs those 6 to 7 seconds. An archive puts files below the two folders only.
  - **The log of the job says what each step did**, for each chunk: "the kernel caches are fetched from storage: 30.8 MB in 0.40 seconds", "no worker of the job has kept kernel caches, the driver compiles its kernels", "berd has compiled no kernels for the A10 with the driver 620.70.06, the driver compiles its kernels", "this container holds kernel caches already, none is fetched", "the kernel caches are kept in storage: …", "the kernel caches did not change, none is kept".
  - **Why what a worker keeps lies in the folder of its job:** a worker writes nowhere else. The first job on a card that has no set compiles in its first containers, and the workers that start after them take what those kept. [The expiry](#expiry-of-old-jobs) leaves a `kernels/` folder of before as it is.
  - **`~/.nv/ComputeCache` stays where the driver puts it.** `CUDA_CACHE_PATH` would move it into the folder the image reserves, by NVIDIA's documentation; that is not tried, and the measurement was made with the default.
  - **Run again on 28 Nov 2026 with those two changes,** when a job still handed its caches to the next, two jobs on 2 GPU workers: a new container that fetched the caches had its first frame 3.8 and 3.9 s after Blender started, against 10.7 and 11.6 s in the job before it, and its chunk of 8 frames took 15.0 and 15.4 s against 24.1 and 26.2 s. No chunk of the second job kept anything, the take-over of the first came 2.3 s after its video was stored, and no step of the caches stood between a last chunk and a video. In the first run, before the two changes, the keeps and the take-over cost more than the fetch saved, and the video came 3 to 8 s later.
  - **Not seen in either run:** the second chunk of a container that compiled its kernels in the same job, with the comparison as it is now.
- **`berd` compiles kernels itself, one set for a card and a driver, where no render worker can write.** A render worker opens a scene a user gave, so what it writes should reach no other job. The sets are in a Volume of their own, `berd-kernel-sets`, which a deploy makes.
  - **A function of the app makes a set, and it opens no file of a user.** `compile_kernels_blender_<version>` starts Blender with its factory settings, lets `kernel_features.py` put what a kernel feature needs into Blender's start scene, and renders each of four scenes once at 64 by 64 with one sample: with and without motion blur, with and without a ray-tracing shader. It packs the driver's two cache folders as `OPTIX/<Blender>/<card>/<driver>.tar`. It is cut off from Modal and from the network as a render worker is, and it is the only function that mounts the Volume to write.
  - **A render worker with a GPU mounts the Volume read-only**, at `/var/lib/berd/kernel-sets`, beside the folder of its job. Only a job on a Modal Volume has the sets, which is every job on Modal. A write there is refused by Modal: `test_worker_on_modal_reads_the_kernels_berd_compiled_and_can_write_none_of_them` writes over a set, beside it, removes it and renames it from inside a worker, and each ends with "Read-only file system".
  - **A worker takes what a worker of its own job kept first, then the set of its card and driver, and nothing else.** With no set for its driver it compiles as before and leaves an empty mark, `jobs/<job id>/kernel-set-missing`.
  - **The job process has a set compiled beside the job, and waits for nothing.** At the start of a job with a GPU when the Volume lists no set for the card; at the end when a worker left the mark, which is how a new driver gets its set. The job renders meanwhile. The log says "berd compiles the kernels of the A10 beside this job, for the jobs after it".
  - **The mark is written by a render worker, so it is taken for one thing only: that it is there.** What it holds is never read, and neither is anything else in the folder of the job, where a worker can write every file, `job.json` too. The card and the Blender of the call are those the job process asked its workers with, read before a worker ran. A job asks for the function once at the most, at its start or at its end. The function names the set by the driver of its own machine, and ends when that set is there. So a worker can bring about one start of the function on the card of its own job, and no more.
  - **What the function costs is outside the count of the job against its cost limit.** It is for the jobs after this one, and the job does not wait for it. Four scenes took 160 s on an A10, about $0.06, once for a card and a driver in a workspace; the function has 10 minutes at the most. A call that finds its set answers 3 s after it was asked for, and its container is gone 3 s later: the function is declared with `single_use_containers`, without which Modal kept the container and its GPU for 37 s. So such a call is about 6 s of a card, $0.002 on an A10.
  - **Measured on Modal on 30 November 2026, on A10 cards with the driver 620.70.06:**
    - A set made from Blender's own scene serves a user's scene: a scene with motion blur and a ray-tracing shader rendered its first frame in 8.6 s with the set and in 149 s on a card without one.
    - In a job of `berd`: the first frame of a worker came 123 s after its chunk without a set, and 17 s after it with one. "the kernels berd compiled for the A10 with the driver 620.70.06 are unpacked: 23.7 MB in 0.61 seconds".
    - The four scenes took 160 s on one card and the set is 24 MB. Only a ray-tracing shader costs time, 75 to 85 s a set; a set without one takes about a second.
    - All 64 combinations of the six features took 12 minutes on one card and 136 MB: eight of them have a ray-tracing shader and differ in motion blur and the two kinds of hair, at about 80 s each; eight with caustics took 8 s each. So hair beside a ray-tracing shader, and caustics, are left to the worker that meets them, which compiles as before.
    - A set made on one machine served another of the same card, also in another region, and one made on an A10 served an A10G. A set of another card did no harm and did not serve.
  - **Not measured:** an L40S and an RTX PRO 6000 with a set of `berd`'s own scene; a driver other than 620.70.06.

The tests in `tests/test_modal_app.py` run the job process with stand-ins for the workers, so they need no Modal. Nine tests carry the marker `modal`. Each deploys the app under a name of its own, `berd-test-` and 12 hex digits, and stops it afterwards. One checks that the functions are there. One deploys from a git checkout and looks at every request the client sends for the commit, branch, author and remote address of that checkout. The third gives the app a job of four small frames on a [Modal Volume storage](#modal-volume) and expects the video and the mark of each chunk that a worker started on it; it starts `run_job` without the mount, so the job process goes through the SDK and the workers work on the mount. It starts three containers for a few seconds, without a GPU, which costs a fraction of a cent. The fourth starts two jobs as a submitter would that stopped before it wrote their calls, one of them with the Volume mounted, cancels them in storage and nowhere else, one before its first frame and one while it renders, and expects both to end as `cancelled` and the frames to stop. Its jobs have a cost limit of $0.008, so they end by themselves whatever happens. The fifth has a worker render two frames with the Volume mounted, cancels the job from outside, and expects that worker to refuse the next chunk. The sixth runs a job of 2,000 frames with a cost limit of $0.02 and expects it to be stopped with its estimate soon after its first three frames, and a job of 8 frames to go on to its video with an estimate below its limit. The seventh hands a worker a stand-in for the storage whose first read runs in the worker and tries [what a worker reaches](#what-a-worker-reaches); it starts one container for a few seconds. The eighth deploys an app of its own with one cut-off function whose image lacks the package, so that its container fails while it starts, runs the job process's handing out of chunks against it with a [start limit](#a-chunk-that-no-worker-starts-on) of half a minute, and expects the job to fail after 30 to 60 seconds with the sentence that names the chunk. The ninth hands a worker without a GPU a chunk that is to render with OptiX, as the job process does for a job with a GPU, and expects the chunk to fail with Blender's sentence about OptiX and no frame in storage; it starts one container for a few seconds, without a GPU. Before that it puts an object that is no archive where the kernel caches of the storage are kept and has it copied into the folder of the job, so the copy inside the Volume is seen and the worker meets an archive it cannot read on its way to that sentence. One more gives the app a job of two chunks of the heavy scene on two workers with a cost limit of $0.08, and expects it to [go on with one worker](#test-render-and-estimate): both chunks are marked as handed out, then one of them alone, with the start mark of that one and no frame, and the job ends at its limit about a minute later. It starts two containers without a GPU for about a minute and keeps one for a minute more. Another holds the worker function of the app to two containers, whatever is asked of it, and runs the job process's handing out of chunks against it from the test: four chunks of 20 frames of the slow scene for four workers, with a [start limit](#a-chunk-that-no-worker-starts-on) of half a minute and no second call with no region. It expects all 80 frames, two chunks that waited over 40 seconds for a worker, and two containers in the start marks of the four chunks: [a job that Modal has too few containers for](#a-chunk-that-no-worker-starts-on). A chunk lasts about a minute, so the two that wait are past the limit while the first two render. It runs two containers without a GPU for two to three minutes.

### The Modal backend

`ModalBackend` in `berd.backends.modal_backend` runs a job on [the Modal app](#the-modal-app). A job whose storage is a [Modal Volume](#modal-volume) gets it, from `berd` and from the tools of `berd mcp`. With a Modal token and no storage setting that is every job:

```bash
export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
berd snapshot
berd submit <snapshot id>
berd status <job id>
```

The machine that submits needs neither Blender nor ffmpeg: `--blender`, `--ffmpeg` and their two variables are not used.

**`berd submit` deploys the app when it has to.** Before it submits, it reads the [stamp](#the-modal-app) of the app:

| The app on Modal | `berd submit` |
| --- | --- |
| Is not there | Deploys it, then submits. The first deploy to a workspace builds the images and takes about a minute; after that a deploy takes a second or two |
| Was built from other source than this `berd`, and is of the same version or an older one, or has no stamp | Deploys over it, then submits, if no job on the app is left that has not ended |
| As the row above, and a job on the app has not ended | Refuses, and deploys nothing: a deploy [ends every container of the app](#the-modal-app), and so every job on it. The line names the jobs and says to wait for their end, or to stop them and replace the app with `berd deploy --stop-jobs` |
| As the second row, and the app has a worker with a Blender version that this `berd` has none for | Refuses, and deploys nothing: a deploy would take that worker away and fail the jobs that render on it. Run `berd deploy` when no job is rendering |
| Was built from other source, and is of a newer version | Refuses, and deploys nothing: an older `berd` does not replace a newer app, and a job from it may not fit that app. The line says to upgrade `berd`. `berd deploy` from the older one would replace the app for everyone on the workspace, so the line does not name it |
| Was built from the same source as this `berd` | Submits to it as it is |

- While it deploys, the command writes one line to stderr that says so. The JSON on stdout is the same.
- Through `submit_render` the first deploy to a workspace can take longer than an AI client waits for a tool. `berd deploy` once from a shell avoids that.
- The source decides, not the version alone. An app and a `berd` of the same version can differ: a build between two releases, an install from git, a checkout. Before the fingerprint, such an app was left as it was, and when the two no longer fitted, every job failed with `job.json does not match the job spec`. Now a submit deploys over it, or says to run `berd deploy`.
- Two people whose `berd` is built from different source do not share an app. With the same version, a submit of one deploys over the app of the other once no job on it is left that has not ended, and is refused until then. With different versions, the older `berd` is refused until it is upgraded.
- A job runs on the code its submitter deployed: a deploy ends every container of the old app, and no deploy comes while the job has not ended. What that leaves open is listed under [the Modal app](#the-modal-app).

- **`check`** reads the stamp of the app, which starts no container, and deploys nothing. Where `submit` will deploy, the job can run if this `berd` pins the Blender version of the job. Otherwise `check` asks Modal whether the app has the job process and a worker with that version. What it refuses says what to do: for a snapshot of a Blender that Modal has no worker for, `Modal has no worker with Blender 4.5.0, which saved the snapshot. A snapshot renders with the version that saved it. Save the snapshot from a Blender that Modal renders with: 5.2.5.`
- **`submit`** deploys the app if the table above says so, writes the job to storage, puts it into the register of [the sweep](#the-sweep), starts `run_job` of the app with the storage and the job id, with the Volume mounted, and returns at once: 2 to 3 seconds when it was tried, without a deploy. If the deploy fails, no job is written. It keeps the id of that call as `jobs/<job id>/modal-call`, and so does the job process when it starts, so a submit that stops between the two leaves a job that can still be cancelled. If Modal does not start the call, the job is cancelled and the command says that nothing renders.
- **`check` and `submit` wait for Modal a bounded time.** Each request they make gets 60 seconds, a deploy 15 minutes. The Modal client itself sets no limit on a request, so without this a request that Modal never answers kept `berd submit` waiting for good: on 27 Nov 2026 a submit started its job and then never returned, the id of the call was never written, and the job could not be stopped. What happens now when a request gets no answer in time:

  | The request | `berd submit` |
  | --- | --- |
  | A lookup of the app or of a function, or the deploy | Says so in one line and exits 1. Nothing was written or started |
  | Writing the job | Says that nothing was started. If the job arrives in storage later, it is cancelled there |
  | Putting the job into the register of the sweep, and starting the call | Cancels the job in storage, so a job process that did start stops on that mark and its chunks refuse to render, and names the job. If Modal answers later with a call, that call is stopped |
  | Writing the id of the call | Stops the call, cancels the job, and names the job |

  If the job can then not be cancelled in time either, the line says so and gives the command: `berd cancel <job id>`. When the job is started and the storage then does not answer for the read that fills the answer of `submit`, the line names the job and says that it renders and not to submit again. The request that got no answer goes on in a thread of its own, which ends with the command.
- **`status`** is computed from storage, as for every backend, so `berd status` asks nothing of the app.
- **`cancel`** marks the job cancelled in storage, which is final, then has Modal cancel the call, which stops its workers too, then writes `closed`. Frames that a worker was rendering can still arrive for a few seconds: when it was tried, the last one came 2 seconds later. A job that has its result is left alone. If Modal cannot be reached, the job is cancelled all the same, and the command says that the call may still render and to cancel again; the job process sees the mark in storage within 5 seconds and stops by itself. A job without a recorded call, whose process has not started yet, is marked and nothing more: the process stops at its start.
- **`cancel` waits for Modal a bounded time.** The stop of the call gets 60 seconds, and what `cancel` reads and writes in storage is bounded by [the storage](#modal-volume). When the stop gets no answer: `berd cancel: Job 5c07d2e9a1b4 is cancelled, and its call fc-01 on Modal was not stopped, so it may still render. Cancel the job again. Modal did not answer within 60 seconds.` A cancel that stopped anywhere on its way is completed by the same cancel again.
- **`cancel` asks little.** It lists the objects of the job once and takes from that listing whether the job is there, was opened, has its video, is marked and is closed. Then it writes the claim, writes the mark, reads the id of the call, has Modal cancel the call and writes `closed`: five requests to the storage and one to Modal's call, in that order. With the real Modal client against a stand-in for Modal's API that is 9 requests to Modal, 11 for the first cancel in a Volume, where it was 20 and 22 before, and the cancel of the call is request 8 where it was request 19. The claim comes first because the job process fails a job whose call was cancelled on Modal and that nobody claimed as cancelled. The mark comes before the cancel of the call so that a job that is stopped on Modal reads `cancelled`, also when the cancel command stops between the two. A cancel of a job that is closed, or that has its result, asks twice: the listing and the claim.
- **A GPU, when the submit asks for one.** `berd submit --gpu` and `gpu` of the tool `submit_render` reach `backend_for(storage, ..., gpu=True)`, which gives a Modal backend with `gpu` set to `DEFAULT_GPU`, `"RTX-PRO-6000"`. Without it the backend has none, so no job gets a GPU that did not ask.
- **The card, when the submit names one.** `berd submit --gpu A10` and `gpu` of the tool set to `"A10"` reach `backend_for(storage, ..., gpu="A10")`. `job_gpu` in `berd.backends.job_gpus` turns what was asked into the card of the job: none, the one named, in any case of its letters, or the default. It refuses a name that is not in `OFFERED_GPUS`, the RTX PRO 6000, the L40S and the A10; the module says why those three, with what was measured of six cards. On the command line `--gpu` takes the word after it for the card, so a snapshot id after `--gpu` is refused with the same sentence and "The snapshot id goes before --gpu." Every other part of a job takes the card from `gpu` of its `job.json` as before: the price of a worker is `worker_second(gpu)`, and every card renders with OptiX.
  - **The backend writes it into `job.json`**, as `gpu`, beside the two limits. The answer of the submit and the status read it from there, and so does the job process.
  - **`check` refuses a snapshot that renders with neither Cycles nor EEVEE**, before anything is written: it reads the engine from the manifest. Those two were measured on a GPU worker, and Workbench was not run on one yet. A job for a folder storage is refused a GPU by the local backend the same way, in its `check`.
  - **It counts at its price.** The cost limit and the estimate take a worker at `worker_second(gpu)`: with a GPU, the list price of the GPU and the 4 cores and 8 GiB the worker asks for (for frames up to 1920 by 1080; [more for larger ones](#memory-of-a-job)), $0.00091 a second for the RTX PRO 6000 against $0.00032 without one, where the worker is taken at 20 cores and at the price of its regions. The first job that ran with a GPU, 48 frames at 1080p on four GPU workers on 27 Nov 2026, was estimated at $0.2146 and billed $0.207, with the worker still priced at 20 cores; [what the count leaves out](#limits-of-a-job) made up for the price that was too high. A job stopped at its estimate names the GPU in its `last_error`.
  - See [the Modal app](#the-modal-app) on what a job with a GPU does in a worker: for Cycles OptiX or nothing, the denoiser on the GPU and the kernels, and for EEVEE what draws the frames.
- **The app has a fixed name**, `berd`. `ModalBackend(storage, app=...)` names another, which the tests use. `MODAL_ENVIRONMENT` picks another environment of the workspace, for the app and for the Volume together.
- **Errors.** `ModalBackendError` is an `OSError`. Whatever else the Modal client raises in a command is printed as one line as well: `berd submit: Could not connect to the Modal server.` A request that got no answer reads `berd submit: Modal did not answer within 60 seconds when job 5c07d2e9a1b4 was to be started. The job is cancelled, so nothing renders. Submit the snapshot again.`
- **How long a job takes.** A scene of 48 small frames (480x270, Cycles, 16 samples) on six CPU workers: the first frame was stored 11 to 13 seconds after the submit, the last after 25 to 29, and the video was there after 29 to 31. Before the containers worked on the mounted Volume the same job took 60 seconds: a worker then spent about as long storing a frame as rendering it, and the stitch fetched each frame with a request.
- **Times in the status.** `seconds_left` leaves out the start of the containers, which takes 11 to 13 seconds without a GPU. When it still counted that as time spent on frames, those 48 frames were said to need 517 seconds after the first frame, when 16 were left.
- **`seconds_left` counts the video.** A job does not end at its last frame: the video is made and the job is closed, 3 to 4 seconds to the stored video in the jobs of 28 November 2026 and about 3 more to the closed job. `seconds_left` adds what the [estimate](#test-render-and-estimate) takes for that, 5 seconds and 0.03 seconds for each frame, and while the job is `stitching` it is what is left of them since the last frame was stored. A video that takes longer, as the 25 seconds of one job whose job process was slow at everything, reads 0 until it is there. The figure is the same for a job on this machine, where the video is usually quicker.
- **`seconds_left` is the longer of two.** What the frames say counts the frames that are left at the time between two frames, and leaves out what each chunk takes before its first frame and after its last. For chunks of a few quick frames that is most of a chunk. The estimate counts both, so once a job on Modal has its estimate, `seconds_left` is what the estimate leaves, or what the frames leave when that is more: a job that is slower than its estimate says so by its frames. A job without an estimate, and a job whose estimate was written by an app that does not say what was left, has what the frames say.
- **Frames that were stored together tell no time between them.** A worker stores the frames that waited in one write, and they then carry one time. `seconds_left` takes the time of a frame from the first to the last stored frame of a chunk, so a chunk with several writes averages right, and a chunk whose frames so far all came in one write is passed over: it would count as frames that took no time. On a worker far from the Volume, where a whole chunk can go in one write, `seconds_left` so stays `null` until a chunk has frames of two writes.

Five tests in `tests/test_modal_backend.py` carry the marker `modal`. Each has an app under a name of its own and stops it afterwards. One submits eight small frames with no chunk size, as `berd submit` does, where no app is deployed, and expects the app, [two chunks of four frames](#the-chunks-of-a-job), the video, and that the containers worked on the mounted Volume. One cancels a job of 60 large frames while it renders and expects the frames to stop; left alone, that job is done in under a minute. One stamps the app as built from other source, submits a job of 20 small frames, expects a new deploy, and cancels the job before its process has started. One gives a job one worker, a cost limit of $0.018 and a scene of which no frame is done within minutes, so that it has no [estimate](#test-render-and-estimate), and expects the count of the cost to stop it before it has a frame; the stop at the estimate is held by a test in `tests/test_modal_app.py`. They start CPU containers for a few seconds each, which together cost about a cent and a half. The fifth stamps the app with a worker this `berd` has none for, expects a refusal and starts nothing. The other tests of the file use a stand-in for Modal.

#### The sweep

A job on Modal could be left in a wrong state for good in two ways: its call ends without a word, so that it reads `rendering` for ever, or it is cancelled in storage while no process is there to close it. The function `sweep` of the app puts both right. Modal runs it every 5 minutes.

`ModalBackend.submit` puts every job into a register: a Modal Dict named `berd-jobs`, from job id to the storage of the job. The sweep goes through it (`berd.backends.modal_sweep`):

| The job | The sweep |
| --- | --- |
| Is closed, or its storage no longer holds it | Forgets it: takes it out of the register |
| Cannot be read, and Modal no longer has the Volume of its storage | Forgets it. A job in a Volume that was deleted has ended |
| Is cancelled in storage and not closed | Has Modal cancel its call, writes `closed`, forgets it. If Modal does not take the cancel, the job stays for the next sweep |
| Is not ended, and its call runs | Leaves it |
| Is not ended, and its call is gone: cancelled on Modal, its app stopped, at its time limit, or failed | Ends it as `failed` with `The process of the job on Modal stopped before the job had ended: it was cancelled there, its app was stopped, or it ran into its time limit. Submit the snapshot again.`, writes `closed`, forgets it |
| Has no call 5 minutes after it was written | Ends it as `failed`: no call for it was started |

- **A call is gone** when Modal answers for it with anything but "not ended yet". When Modal cannot be asked, the job is left for the next sweep, so a network that fails ends no job.
- **A cancel still wins.** The sweep ends a job with the same claim as the job process, so a job that was cancelled in the same moment is `cancelled`, not `failed`.
- **A job process that is alive needs no sweep to stop**: it looks at storage itself every 5 seconds. The sweep is for the jobs whose process is gone or never came.
- **The workers of a job the sweep ended stop too.** The process that would have stopped them is gone, so [each worker looks for the end of its job itself](#the-modal-backend) every 5 seconds. The job reads `failed` with the sentence above, and the frames stored until then stay.
- **An app has registers of its own, by its name.** The app `berd` has `berd-jobs` and `berd-storages`, one pair for an environment of the workspace. An app deployed under another name, as the tests deploy theirs, has `<name>-jobs` and `<name>-storages` (`berd.backends.modal_registers`). `ModalBackend` writes a job and its storage into the registers of the app it submits to, and the sweep that Modal runs on schedule opens the registers of its own app and no others. So the sweep of a test's app, which is the code under test, never ends a job of a user and never starts an expiry of a user's storages.
- **How the sweep knows its app.** A deploy stamps the app with its name, the tag `berd-app`, and the sweep reads the tags of the app it runs in. An app whose stamp does not name it opens no register: that run fails with `This app on Modal has no stamp that names it, so it cannot tell which registers are its own, and it left every register alone. Deploy the app again: berd deploy`. A sweep or an expiry that is called with registers uses those and asks nothing.
- **A stopped app sweeps nothing.** Its jobs are ended by the first sweep after the next `berd deploy`. Modal drops an entry of the register 7 days after it was last read.
- **What it costs.** A sweep with an empty register took 0.3 s. Six of them in one container of 50 seconds cost $0.00012. Modal starts a container for each scheduled run, which stays for some seconds, so a day of 288 sweeps costs about a cent.

The sweep is tested in `tests/test_modal_sweep.py` with stand-ins for the calls. One test there carries the marker `modal`: it submits a job of 400 frames and cancels it through the backend. It writes a second job with no process: the job is registered, its call is the cancelled one, which Modal no longer runs, and a worker is called for its one chunk directly, so nothing but the worker itself can stop it. After the first frame it runs the sweep, with a register of the storages of its own in which an expiry was just started, so that the sweep starts none, and expects the second job to be `failed` with the sentence above, both to be closed, the register to be empty, and the call of the worker to return by itself with the frames it stored, far fewer than 400, and none coming later. Stopping the test's app ends the worker in any case.

#### Expiry of old jobs

A Volume has no rule that lets old files go, so the app has one: the function `expire`, which runs once a day.

- **When it runs.** Modal runs [the sweep](#the-sweep) every 5 minutes, and the sweep's function starts `expire` as a call of its own when the last start was 24 hours ago or more. The time of the last start is kept in the register of the storages, under the key `the expiry was last started`. So a job goes at most a day and a few minutes after the days its storage keeps it.
- **A day that was missed is made up for.** After a time without the app, or without an expiry, the first sweep starts one, and the next comes a day after that one.
- **The two do not stop each other.** The sweep runs first and to its end, and the expiry is started also when the sweep failed. An expiry that could not be started is tried again by the next sweep. One that started and failed is not: the next comes a day later and removes what was left. Each has its own container and its own time limit, 4 minutes for the sweep and 6 hours for the expiry.

- **What goes.** Every object of a job that nothing was written for in the days its storage keeps jobs: its frames, its video, its `job.json` and the rest of `jobs/<job id>/`. In a Modal Volume also what its workers left aside in `jobs/<job id>/.staging`, which goes first: if that cannot be removed, the job keeps its objects and the next expiry tries again. After that the job is unknown: `berd status` says `There is no job <job id>.`
- **What stays.** Snapshots, and every job that had a write within those days, whatever its state. A job that is rendering writes frames, so it stays.
- **How many days.** 30, unless `berd submit --keep-days` or `BERD_KEEP_DAYS` says otherwise. `ModalBackend.submit` writes the storage of the job and the days into a register, a Modal Dict named `berd-storages`, and the expiry goes through that register. The days are those of the last submit to the storage, and they hold for all its jobs.
- **The job goes unknown first.** `job.json` is removed before the other objects, so a job that is half removed never reads as one that renders. What an expiry that stopped midway left is removed by the next.
- **It removes object by object** through the storage (`berd.backends.expiry`), which on a Modal Volume is about three requests for each. A job of 240 frames takes over a minute. The function may run for 6 hours.
- **Only Modal runs it.** Nothing expires the jobs in a folder or in Azure Blob; `expire(storage, keep)` works on any storage that tells when an object was written.
- **Copy a video you want to keep.** A delete in a Volume is final.

`tests/test_expiry.py` tests the expiry on folders, and when it is started with a register that is a plain dictionary. Two tests carry the marker `modal`. One writes a job into a Volume, registers the Volume with 0 days, calls `expire` and expects the job gone and the snapshot kept. The other calls the app's `sweep` twice with registers of its own: the first call starts the expiry, which removes the job of a Volume registered with 0 days, and the second, a moment later, starts none, so a job written in between stays. Neither renders.
#### Test render and estimate

A job on Modal works out what the whole job takes and costs from its first frames, while all its chunks render, and stops itself when that is more than it may cost.

- **Where the times come from.** Every chunk is handed out at the start, as many at a time as the job has workers. Each of those first chunks writes, once it has stored its third frame, after how many seconds Blender had written each of the three, to `jobs/<job id>/frame-times/`. That is the time of the render: frames that were stored together have their own times. The object goes to storage with the next write of frames when frames wait for one, and in a write of its own as soon as none does; a render that is slower than the storing so has its estimate no later than before. With them it writes the longest that one of the three waited from when Blender wrote it until it was stored. The job process looks there every 2 seconds and takes the first it finds. It looks once more when its last chunk has ended, if the job has no estimate by then: the chunks of a short job can all end between two looks, since the frame times of a chunk of few frames come with the write that ends it. Nothing is left to render then, so that estimate is what the job has cost and its video, and it stops no job. On 30 November 2026 a job of 8 small frames on Modal ended `done` with its video and no estimate: its two chunks were done 0.06 seconds apart, between two looks. A chunk of one or two frames writes its times when it has stored its last, so a job with short chunks has its estimate too, from fewer frames, below. In a job with more chunks than workers, the chunks that follow write theirs too, until the estimate has the start of a later chunk, below.
- **The estimate.** The time between the three frames is the time of a frame. The rest of the job is the whole of it less what its workers have done, plus the start of each chunk that has not started, plus the write that ends each chunk, shared among the workers, and then the video: 5 seconds and 0.03 seconds for each frame, which is what the video and the closing of a job took for 48 frames of 1920x1080 once [the frames are fetched while the job renders](#the-modal-backend). The cost is the rendering at the [price of a worker](#limits-of-a-job), plus the job process until the job has ended, plus what the job has cost so far, plus [what is held for the start and the stay](#limits-of-a-job) of each worker the count has not seen start yet.
- **Where it shows.** The job process writes it to `jobs/<job id>/estimate.json`, and `berd status` and `job_status` show it from then on as `estimated_seconds`, counted from the start of the job process, and `estimated_cost` in US dollars. `berd submit` returns before any frame is rendered, so it cannot show it. A status cannot see when the job process started, so the estimate also says how many of its seconds were left when it was written, `left`, and a status counts on from the time `estimate.json` carries in storage.
- **What the workers have done is what the count has seen:** the seconds workers were at work on chunks, the same seconds the [cost limit](#limits-of-a-job) counts. The whole job is every frame at the time of a frame, and for each of the first chunks what that chunk took before its first frame.
  - **A worker that waits for a container has done nothing, and one that started late has done less.** Before, every worker was taken to have stored three frames when the first had. For workers that start within seconds of each other that is the same figure. It was too little when Modal had fewer containers than the job asked for: on 30 November 2026 a job that asked for ten RTX PRO 6000 had six by the time of its estimate, which said $12.53; Modal billed $14.12. The four that waited had rendered none of the twelve frames the estimate gave them, and had four starts to come.
  - **Worked out with a stand-in for Modal that has only the containers it is given,** 124 frames of 120 seconds on ten workers asked: with six containers and a seventh after 22 minutes the estimate was 14% below what the count ended at and is 0.4% below now; with two containers 20% and now 0.9%. With all ten at once it is 0.8% below, as before.
  - **A count that saw too little work makes no estimate too low:** what the count did not see as done is then in what is left to render, and not in what the job has cost so far.
  - **The seconds are still for the job on all the workers it asked for.** A job that waits for containers ends later than `estimated_seconds` says: the job of 30 November said 27 minutes and took 53.
- **The job goes on by itself** when the estimate is within its `max_cost`. To stop it, cancel it.
- **A job whose estimate is above its `max_cost` is stopped there**, and is `failed` with `The first 3 frames took 12.4 seconds each. At that rate the whole job costs about $4.20, which is above its cost limit of $1.00, so the job was stopped.` and how to raise the limit. To go on, submit the snapshot again with a higher limit; the new job starts at the first frame.
- **What such a stop costs.** Every worker of the job has started and rendered about three frames by then, not one worker as when the three frames were rendered alone first; a job that went on with one worker, below, has the frames of that one. Without a GPU that is about $0.004 for each worker, and by the count $0.008 with what is held for its container; with a GPU about $0.014 for each, by the count $0.027: some 15 seconds of a worker with an RTX PRO 6000, which is the first frame of a new container at 9 to 10 seconds, 6 to 7 of them for its kernels, and two more at 2.7, as measured for a 1080p frame of the test scene on 27 Nov 2026. It never is more than the `max_cost` of the job, which the count of the cost holds whatever the estimate says.
- **A job too heavy for all its workers gets its estimate from one.** All workers of a job render until one chunk has three frames, and at the defaults four workers with an RTX PRO 6000 spend the $1 in 4 minutes. A scene whose frame takes over 80 seconds there had no estimate: its job ended at its limit with a few frames and nothing that said what the scene costs. So the job process looks for a first frame, once, when a quarter of the limit is spent and the worker that started first has been at work for a minute.
  - **A frame of a chunk that is out is stored:** nothing changes. The second and the third frame take no longer than the first with its start, so the three are there within three quarters of the limit.
  - **No frame is stored:** the chunk whose worker started first renders on, and the calls of the other chunks are cancelled. Until the estimate is there, one chunk is out at a time. The log says `frames 1 to 8: a quarter of the cost limit is spent and no worker has stored a frame, so this chunk renders on and the other workers are stopped until the job has its estimate`. With the estimate the job is stopped if it is above its limit. If it is not, the chunks that were taken back are handed out first, then the rest, on all workers again.
  - **How far that reaches, at the defaults.** With an RTX PRO 6000 the three frames may take nearly 14 minutes from the start of the worker, a frame of about 270 seconds, where it was 4 minutes and a frame of 80. Without a GPU it is 38 minutes and 760 seconds, where it was 12 minutes and 240. Worked out with stand-ins for the workers on a set clock, which start in 5 seconds and take 12 more before their first frame; not measured on Modal. One worker from the start, `--max-workers 1`, reaches 17 minutes with the GPU: the minute of four workers is what the difference pays for.
  - **Why a quarter.** A job that has no frame by then costs more than its limit in nearly every case, so no job that fits is slowed: on four workers each has had a sixteenth of the limit and has no frame, and a job on four workers has at least 16 frames; on two it is an eighth and 8 frames. That is for [the chunks that `berd submit` makes](#the-chunks-of-a-job), which give a job on up to four workers 4 frames or more for each. The exception is a scene whose Blender takes most of that time before its first frame and whose frames then come fast: it goes on with one worker until its third frame and with all of them after. A smaller share would reach heavier scenes and would stop workers of jobs that fit.
  - **With more than four workers the share is more than a quarter.** It is the share at which what is left of the limit is twelve times what each worker at work has had, which for four workers is the quarter: 5 of 17 for five workers, 45% for ten, 81% for fifty. The workers counted are those a container has taken a chunk for. The log then says `frames 1 to 2: 81% of the cost limit is spent and no worker has stored a frame, so …`.
    - **Fewer frames in a chunk then say the same.** Workers that have no frame at the look have each had that share of the limit divided by their number, and where the start before a first frame is short against a frame, every frame costs at least that. So the job costs more than its limit when it has 12 frames more than workers, or more: (workers + 12) / workers for each, which is 4 on four workers, 3 from six, 2 from twelve. [A job has a chunk for each worker](#the-chunks-of-a-job) only when it has those frames.
    - **Why.** Fifty workers spend a quarter of a limit twelve times as fast as four, and the first frame of a worker comes no sooner for that. On 30 November 2026 a card's first frame with its kernels came after 178 to 234 seconds. Fifty A10 at 4096 by 3072 spend a quarter of a $12 limit in 140 seconds, before a first frame, on a job that costs $5.52: the job would have gone on with one worker, although it fits its limit twice. The 31 workers that 124 frames get would have needed a limit of $9.70 to $12.20 for it.
    - **What it keeps.** The one worker that goes on has as much of the limit for its frames, measured in what each worker had spent by then, as it has with four workers: twelve times. So a scene that is too heavy for its limit is stopped at its estimate on fifty workers as on four.
    - **What it costs.** A job that is above its limit has spent more of it by the time it goes on with one worker: up to 81% on fifty workers, where it was a quarter. And a job on many workers that has a frame at the look is no longer sure to have its estimate within the limit; it has then rendered most of what each worker was given. A job whose limit is just above what it costs, and whose workers have no frame at the look, can now be stopped at its estimate where it ended before, slowly, after going on with one worker: worked out for 20 frames on five workers whose first frame takes two frames' time, with a limit 1.3 times its cost. From 1.5 times its cost it keeps its five workers, where it went on with one before.
    - **Worked out with stand-ins for the workers,** 124 frames in chunks of two on fifty A10, a first frame after 217 seconds and 102 seconds a frame: with a limit of $12 the job keeps all fifty workers and ends with every frame, where it went on with one worker before; with a limit of $3 it goes on with one worker after 118 seconds and is stopped at its estimate. The same frames in chunks of four on 31 workers count $6.23; with a limit a fifth above that the job keeps all 31 and ends with every frame, where it was stopped at its estimate before, after going on with one worker. With limits a tenth above their cost, jobs of 10, 20 and 50 workers with four frames each and a first frame of two frames' time keep all their workers too.
    - **A limit that the workers spend in their first minute is not helped by this.** For more than ten workers such a limit [is refused at the submit](#more-than-ten-workers), so their job reaches the look.
  - **Why a minute.** A low limit has spent its quarter before any worker can have a frame: four workers hold $0.019 of it from their start, $0.055 with a GPU. A worker of a light scene had its first frame 9 to 32 seconds after its start in every measurement so far, so the look waits for 60.
  - **The containers of the cancelled calls are stopped.** A cancelled call ends its Blender within about a second, and its container would stay as long as Modal keeps it: 18 to 20 and 30 to 32 seconds in two jobs of 30 November 2026. No chunk goes out until the estimate, which is minutes away, so the job process [stops those containers](#the-worker-containers-of-a-job) once their calls are cancelled, and they count 15 seconds like every container it stops. A container it cannot stop counts 30: one that Modal's list does not name for its call at that moment, where a worker had started on the chunk, and every container of the job when Modal gives no list or refuses a stop. A call that was cancelled before any worker had it has no container and counts nothing: it is the call of a chunk that still waited for a card. Before, each such call counted 15 seconds more, for a container that never was: a job that asked for ten RTX PRO 6000 and had two went on with one worker and then counted $0.11 for the eight calls that waited. With the estimate the chunks that go out again start in new containers, which is what the estimate takes them to do.
  - **What else the count takes for it.** The marks of the chunks that were taken back, [`started/`](#a-chunk-that-no-worker-starts-on) and `called/`, are removed: a status shows them as waiting again, and their minutes to start count from their next call. The estimate leaves out what the workers of those chunks had done, and takes each of them to start again as the chunk that was kept did, in a new container.
  - **Who keeps all workers.** A job with no cost limit and a job with one chunk out. When the look for the frame fails, the job goes on with one worker and the log says `the job process could not look for the first frame:` and why.
  - **A scene heavier than that** still ends with `The job reached its cost limit`, now with the one or two frames of one worker, where it was none to four of four workers. When each was stored tells what a frame takes.
  - **On Modal** a test with the marker `modal` has a job of the [heavy scene](#tests-that-need-modal) go on with one of its two workers and end at its limit, and expects that no worker starts again on the chunk that was taken back. A job run by hand on 30 November 2026, on two workers without a GPU with a limit of $0.20, went on with one worker 60 seconds after the first start, stored three frames of 134 seconds each and was stopped at its estimate of $0.77. In a run of the test that day the container of the cancelled call was stopped half a second after the job went on with one worker and was off Modal's list within 6 seconds; Modal started no container in its place. **Not seen there:** chunks handed out again after an estimate that fits, and any of this with a GPU.
- **To see what a job would cost and render little**, submit it with one worker and a small limit: `--max-workers 1 --max-cost 0.02`, or `--max-cost 0.05` with an RTX PRO 6000. A smaller limit is used up by what is held for the worker's container, and the job has no estimate. The estimate is then for one worker; more workers cost about the same and what is held for each of them.
- **The estimate adds no time to a job.** When the first three frames were rendered alone before the other workers started, a job of 12 small frames had all its frames after 27 seconds; with every chunk handed out at once it has them after about 21.
- **The slow start of a new container is counted once for each worker.** What a chunk takes before its first frame is long in a new container, where Blender comes off a cold disk and a GPU loads its kernels, and short in a container that has rendered: 11 to 12 seconds against 2 to 3 for the first frame of an EEVEE chunk on a GPU, 12 to 13 against 5 for Cycles on a GPU, 4 to 7 against 2 to 5 for a small Cycles scene without one. The first chunks cannot tell how much of their start belongs to the container, so the estimate comes in two steps:
  1. **From the first three frames** it takes every later chunk to start at once. The slow starts of the first chunks are in what the job has cost so far. A job is stopped here only if it is above its limit even so.
  2. **When the first chunk in a container that has rendered stores its third frame,** the estimate takes what that chunk took before its first frame, beyond the time of a frame, as the start of every later chunk. `estimate.json` is written again, so `estimated_seconds` and `estimated_cost` can rise once, or fall once where the chunks have one frame, and a job that is above its limit now is stopped now. The job process knows such a chunk by the container its [start mark](#a-chunk-that-no-worker-starts-on) names.
  - A job with no more chunks than workers has no later chunk and one step. So has a job whose later chunks all start in new containers, or whose workers name no container; its estimate then leaves the starts of its later chunks out.
  - For the EEVEE job of 48 frames on two GPU workers of 27 November 2026, whose count at its end was $0.134: $0.170 when every chunk was taken to start as slowly as the first, and now $0.126 at the first step and $0.133 to $0.135 at the second, worked out from the frame times that job wrote.
- **The write that ends a chunk.** A chunk is done when its last frame is stored, one write after Blender wrote it, or two when the frame came just after a write began. The frame times are Blender's, so that write is in none of them. The estimate takes for it the longest wait from written to stored that any chunk of the job has told, and counts it once for every chunk. For a frame of some seconds it is little; where the frames come faster than they are stored, or where the worker is far from the Volume, it is a large part of a chunk. Measured on 28 November 2026 in a job of 64 frames on two CPU workers, with a frame every 0.2 to 0.6 seconds: the last frame of a chunk was stored 1.5 to 5.8 seconds after Blender wrote it on a worker in `us-west`, in chunks of 7 to 12 seconds, and 13.5 seconds after on a worker in `me`. That job's estimate, made without the write, said 39 seconds, and the job ran 85. The estimate cannot know a far worker before it has told: it takes the longest wait told so far. Frame times of a worker that tells no wait count none.
- **An estimate from one or two frames.** A chunk tells its frame times after three frames, or after all it has when those are fewer.
  - **Two frames tell what three do:** the time between them is the time of a frame, and what came before the first beyond that is the start. The sentence of a stop then says `The first 2 frames took 102 seconds each`.
  - **One frame cannot tell its start from its frame.** Its one time is taken for the frame, start and all, so the estimate from it takes every frame of the job to cost what the first did in a new container. That is too much for the chunks that follow in a container that has rendered. So that estimate shows in the status and stops no job. When the first chunk in a container that has rendered tells its time, the estimate takes that time for every chunk still to start, is written again, lower as a rule, and stops a job that is above its limit: `The first frame took 207 seconds`.
  - **A job with no more chunks than workers** has no later chunk. Its estimate from one frame is every worker's one frame, and it is the last.
  - **A job that [goes on with one worker](#test-render-and-estimate) and has chunks of one frame** stays with that worker for one chunk more, until that chunk has told, and only then goes on with all its workers or is stopped.
  - **Before this** a job whose chunks had fewer than three frames had no estimate and no cost in its status, and was never stopped at an estimate. On 30 November 2026 a job of 124 frames in chunks of two ran so on ten cards.
  - **Not seen on Modal with a GPU,** where the start of a new container is longest.
- **The first frames are frames of one chunk**, not a sample across the range, so a job whose later frames are heavier costs more than the estimate says. The cost limit holds all the same.
- **The price is the one of the count for the limit:** a worker without a GPU is priced as if it used all 20 cores, a worker with a GPU at what Modal bills it.
- **What the estimate leaves out** is what the count leaves out, below, and the minute or so a first deploy takes before the job process starts. It takes the job to start as many worker containers as it has workers, or chunks if those are fewer.

#### Limits of a job

A job on Modal has two limits. Both are written into its `job.json`, and `berd submit` prints them.

| Limit | Default | Option of `berd submit` | Variable | Does |
| --- | --- | --- | --- | --- |
| `max_workers` | 4 | `--max-workers` | `BERD_MAX_WORKERS` | The job process has at most this many chunks rendering at once, and the frames of the job are [split to fit that many](#the-chunks-of-a-job). More than 50 is refused, and more than 10 with a cost limit that does not pay for their first minute: see [more than ten workers](#more-than-ten-workers) |
| `max_cost` | 1 US dollar | `--max-cost` | `BERD_MAX_COST` | The job is stopped when it has cost this much |

The option wins over the variable. The tools of `berd mcp` have no argument for a limit: they read the variables of the server, so a model cannot raise what a job may cost.

- **How the cost is counted.** Modal tells no price while a job runs, so the job process counts it: once in each of [its rounds](#the-rounds-of-the-job-process), the time since the last count, times the price of its own container plus the price of a worker for each chunk that is out and that a worker has started on. Its own container is one core and 2 GiB at 1.75 times Modal's price, $0.00003 a second, because [it is asked for in one region](#the-modal-app). A worker without a GPU is priced at the most it can use, 20 cores and its 8 GiB of memory, at 1.15 times because [it is asked for in regions](#the-modal-app): $0.00032 a second, about $1.16 an hour. A worker with a GPU is priced at what Modal bills it: the GPU, the 4 cores and the 8 GiB it asks for, $0.00091 a second with an RTX PRO 6000. In the first whole GPU job, of 27 November 2026, Modal billed $0.00092 a second for such a container: the render is on the GPU, and the cores above the four stayed unused. These are the figures of a job whose frames are 1920 by 1080 or smaller; a job with larger frames [asks for more memory](#memory-of-a-job), and each container is counted at the memory it asks for. The prices are Modal's list prices in `berd.backends.modal_prices`, read on 27 November 2026.
- **The limit holds an allowance for each worker container,** for the time Modal bills it and it renders nothing: 15 seconds at the price of a worker, which is $0.0048 without a GPU and $0.014 with an RTX PRO 6000. So the four workers of a job hold $0.019 of its limit, or $0.055 with the GPU, however short the job is. A container that a [second try](#the-modal-app) brings is one more.
  - **Why.** Modal bills a container before its worker writes that it started and after its last chunk, until the container is gone, and the job process sees neither.
  - **15 seconds where the job process stops the container, 30 where it cannot.** The job process [stops a worker's container](#the-modal-backend) once no chunk is left for it; a container so stopped was gone 3 to 12 seconds after its last chunk. Where Modal gives it no list of the containers, or refuses a stop, a container stays as long as Modal keeps it, up to 30 seconds. The job process learns that when it first asks for the list, which is when every chunk has gone out. From then on it counts every container of the job at 30 seconds, also those it had counted at 15.
  - **No part of its own for the start.** A container's start shows in no bill: in the three jobs with the stop, Modal billed a container 0.9 seconds, 3.3 seconds and nothing beyond its chunks, although each took 2 to 3 seconds to start.
  - **When it is counted.** A worker writes into the start of its chunk which container it is. The first time the job process sees a container, it adds the whole allowance. A container that renders one chunk after another is counted once. A start that names no container is counted as a container of its own.
  - **A limit that the allowances of the job's workers use up is refused** before a worker starts, and the job is `failed` with `The cost limit of $0.01 is not above what is held of it for the start and the stay of the job's 4 workers, $0.0193, so no worker was started.` and that a higher limit or fewer workers help.
  - **Against Modal's bills.** The count is at or above every bill there is of a whole job, of 27 and 28 November 2026. The last column is what the bill needs for a container: the seconds Modal billed beyond the chunks, for each container the job process would have counted.

    | Job | Modal's bill | The count without an allowance | The count | Needed for a container |
    | --- | --- | --- | --- | --- |
    | 48 frames at 1080p on four RTX PRO 6000 workers, the first GPU job. Nothing stopped its containers | $0.207 | $0.161 | $0.215 | 12.9 s |
    | The same job twice more, for the kernel caches. A script stopped the containers 1 to 4 seconds after the last chunk; in the second job a fifth container came that got no chunk and stayed 25 seconds | $0.207 and $0.201 | about $0.170 and $0.150 | about $0.225 and $0.204 | 10.1 and 14.2 s |
    | 48 frames of EEVEE and 16 of Cycles, each on two RTX PRO 6000 workers. A script stopped the containers 3 to 6 seconds after the last chunk | $0.067 and $0.049 | $0.056 and $0.043 | $0.083 and $0.070 | 6.0 and 3.7 s |
    | Three jobs on one and two RTX PRO 6000 workers whose containers the job process stopped | $0.049, $0.047 and $0.025 | $0.047, $0.041 and $0.025 | $0.074, $0.068 and $0.039 | 0.9 s, 3.3 s and none |
    | 12 frames at 320x180 on two CPU workers, twice. Nothing stopped the containers | $0.0045 each | $0.0063 and $0.0077 | $0.015 and $0.016 | none |
    | Nine jobs of six chunks whose frames were all there, so that their CPU workers started and rendered nothing. Nothing stopped the containers | $0.084 together | $0.014 together | at least $0.098 together | 12.5 s at the most: the logs show 20 containers at the least, 54 at the most |
    | 32 frames at 320x180 on one CPU worker, whose container the job process stopped | $0.0052 | $0.017 | $0.022 | none |
    | 64 frames of Workbench at 1080p on two CPU workers, whose containers the job process stopped. A third container came that got no chunk and was listed 19 seconds | $0.013 | $0.034 | $0.043 | none |

    The counts are worked out from the logs of the jobs at today's prices; no job was run again. Without an allowance the count of nearly every job with a GPU is below its bill.
  - **Where the 15 come from.** Four bills from before the job process stopped containers need 10 to 14.2 seconds for a container. The three jobs since need 3.3 at the most, on five containers. One figure for both keeps the count above every bill there is: the closest are the second job for the kernel caches, by 2%, and the first GPU job, by 4%. A job on GPU workers whose containers the job process stops now counts at 1.4 to 1.6 times its bill, where it was 2.6 times.
  - **What it would take to go lower.** More jobs with a GPU whose containers the job process stops, and the reason why one container of the five was stopped only 8 seconds after its last chunk, in the middle of its job. With 10 seconds the three jobs since the stop would still be covered, and four bills from before it would not.
  - **Without a GPU the allowance is well above the bill:** it takes a container at 20 cores, and one that does not render is billed fewer.
- **When the limit is reached** the job process stops the chunks that render, starts no more, and the job is `failed` with `The job reached its cost limit of $1.00, and its workers were stopped.` and how to raise the limit. The frames it rendered stay. A new job starts at the first frame. A job that ends so without an estimate has a scene too heavy for [the estimate](#test-render-and-estimate) at this limit: three frames of one chunk did not fit into it.
- **Without a GPU the count is on the high side.** A worker that uses fewer than 20 cores is counted as if it used all, so a job can be stopped before Modal has billed its limit.
- **A chunk that waits for a worker costs nothing in the count.** A worker is counted from the moment it wrote that it [started on its chunk](#a-chunk-that-no-worker-starts-on). The job process sees that up to 2 seconds later, and then adds the seconds since the worker wrote it, also for a chunk that has ended by then, so a job of many short chunks is counted in full. A job whose chunks wait in line behind other jobs so keeps its limit for rendering: a wait costs nothing, and the allowance for a container is the same however long its chunk waited.
- **What the count leaves out.** A container that Modal starts and gives no chunk, which nobody can stop: one in eight jobs with a GPU, which stayed 25 seconds, $0.023. A start or a stay longer than the allowance: one container with a GPU started 32.5 seconds after its call and was billed 26 seconds more than it ran. Containers that stay because Modal refuses the list only when the job process asks at the end of the rendering: the count is over by then. The containers of a job whose job process was killed. A second container for a chunk that Modal tries again after its worker died. The moment between the call of a chunk and the worker's mark that it started, 0.1 to 0.3 seconds for a chunk that goes to a container that is there. Cores a worker with a GPU uses above its four, memory a container uses above what it asks for, the cores ffmpeg uses for the video, storage and network. The frame a worker is on when it is stopped is not finished, and the last half second is not counted.
- **A GPU without a price is refused.** `check` refuses a GPU that `modal_prices` does not list, because a job on it could not be limited.
- **The local backend has no limits.** Its jobs are written with `max_workers` 1 and `max_cost` null: it renders one chunk at a time, on this machine.

#### The rounds of the job process

The job process works in rounds. In a round it hands out the chunks there is room for, counts the cost, looks for the estimate and for the end of the job, asks every call that is out whether it has ended, and then waits half a second. How long a round takes decides two things: how long a worker that has ended its chunk waits for its next one, and how far past its cost limit a job can run, since the cost is counted once a round.

- **The calls are asked together.** Modal answers for one call in 0.03 to 0.05 seconds. Asked one after the other, the calls of fifty workers took 1.7 to 2.2 seconds a round, and a round took about 3.5 seconds. So each call is asked on a thread of its own, up to 64 at a time (`Together` in `berd.backends.chunk_calls`), and the look at fifty calls takes about a tenth of a second.
  - **What comes of the answers is as before.** They are taken in the order the chunks went out. The first failure in that order ends the hand-out, and the calls after it are stopped. What differs: when one call has failed, the calls after it were asked in the same look, where they were not asked at all before.
  - **One call alone** is asked on the thread of the job process.
  - **The function on Modal switches it on.** `render_on_workers` and `run_job_on_workers` ask and start their calls in turn, on one thread, unless they are told otherwise, which is what their tests with stand-ins rely on. `run_job`, the function of the app, runs the job with `together=True`; the threads are closed when the job has ended.
- **Measured on Modal on 30 November 2026,** without a GPU, in jobs of chunks of two frames of the slow scene. Seconds:

  | | Ten workers, in turn | Ten workers, together | Fifty workers, in turn | Fifty workers, together |
  | --- | --- | --- | --- | --- |
  | Jobs | 1 | 3 | 3 | 3 |
  | A look at all calls, median of a job | 0.37 | 0.05 to 0.06 | 1.70 to 2.17 | 0.09 to 0.10 |
  | The longest look | 0.81 | 0.15 to 0.38 | 2.14 to 2.52 | 0.17 to 0.39 |
  | A round without its half second, median | 0.61 | 0.24 to 0.46 | 2.47 to 3.17 | 0.26 to 0.90 |
  | From a chunk done to the call of the next, median | 1.2 | 1.0 to 1.1 | 3.7 to 5.5 | 1.3 to 2.2 |
  | The same, at the most | 2.0 | 1.5 to 2.0 | 5.3 to 6.6 | 1.8 to 3.5 |

  The job of fifty A10 cards of that day, which asked in turn, had 3.7 seconds from a chunk done to the next one received, at the median.
- **How far past its limit a job can run.** The cost is counted once a round, so a job is stopped up to one round of all its workers after it reached its limit. With fifty workers a round with its half second took 3.0 to 3.7 seconds and now takes 0.8 to 1.4: for fifty workers with an RTX PRO 6000 that is up to $0.17 against up to $0.06, worked out at $0.00091 a second for each. With ten workers it is 1.1 seconds against 0.7 to 1.0, a cent either way.
- **The calls a round hands out are started together,** on the same threads. Modal starts a call in 0.06 to 0.07 seconds. One after the other, the fifty calls of a first round took 3.1 to 4.0 seconds, and a round in which 8 chunks had ended spent half a second starting their next calls before it did anything else. Together, the fifty take 0.2 seconds and 13 calls 0.09 (two jobs each way on fifty workers without a GPU, 30 November 2026).
  - **What the job process notes for a call is under one lock,** and the request to Modal is outside it: which way the chunk goes, the function of that way, the marks to write, the second try. So the notes are as they were, but for the order of the chunks of one round among themselves.
  - **When a call cannot be started,** the others of the round are stopped once each has started or failed, and the failure of the first such chunk is raised. The job ends on it as before.
  - **A line to Modal's log is written whole.** `say` writes a line and its end in one piece. With `print`, which writes the two apart, two threads put two lines on one: in a job of 150 chunks 39 lines of started calls were lost to a reader that way.
  - **What a round still waits for:** the marks of the chunks that were handed out, one write to storage in that round.
- **Workers were still lost between two chunks.** A worker [leaves 2 seconds after its chunk](#the-worker-containers-of-a-job). With the calls asked together, of the 100 later chunks of a job on fifty workers 1 and 20 came to a container more than 2 seconds after their call, and 1 and 11 with the calls asked in turn. On ten workers it was 1 or 2 of 50 together and 0 to 4 in turn. So asking together does not by itself keep every worker for its next chunk.
- **Not seen:** a GPU, and more than fifty workers.

#### Memory of a job

**The containers of a job ask for memory by the size of its frames,** the `resolution` in the manifest of its snapshot. The rule is in `berd.backends.modal_memory`.

| Frame | A worker asks for | The job process asks for |
| --- | --- | --- |
| 1920 by 1080 or smaller | 8 GiB | 2 GiB |
| 2560 by 1440 | 8.6 GiB | 2.8 GiB |
| 3840 by 2160 | 10.4 GiB | 5.8 GiB |
| 4096 by 3072 | 12.1 GiB | 8.5 GiB |

- **A job with frames of 1920 by 1080 or smaller asks for what every job asked for before,** and its functions are asked for with the same options. `memory` is passed to Modal only when it is more than the function has by itself.
- **A worker: 8 GiB, and 400 MiB more for each million pixels above 1920 by 1080.** Measured on 30 November 2026 on a CPU of 8 cores, with a scene whose own data is 1.7 GiB and whose passes are [left out](#worker), the denoiser on the CPU:

  | Frame | Blender held | With the scene's 15 passes kept |
  | --- | --- | --- |
  | 1024 by 768 | 2.1 GiB | 2.4 GiB |
  | 1679 by 1259 | 3.2 GiB | |
  | 2048 by 1536 | 3.9 GiB | |
  | 3072 by 2304 | 5.1 GiB | |
  | 4096 by 3072 | 5.9 GiB | 11.8 GiB |

  Without the denoiser Blender held 1.7 GiB up to 2048 by 1536 and 2.3 GiB at 4096 by 3072. So what grows with the frame is the denoiser on the CPU and the passes a scene keeps, which is a scene that composites. The request at 4096 by 3072, 12.1 GiB, is what that scene took there with every pass kept. At each size measured it leaves at least 6.2 GiB for the scene itself, where 8 GiB leave 6.5 at 1679 by 1259.
- **The job process: 512 MiB for itself and 650 MiB for each million pixels, and 2 GiB at the least.** That is more than 2 GiB from 2.36 million pixels on. The memory is ffmpeg's, for the video. It holds the frames its threads work on and takes one and a half threads for each core it sees. Measured the same day with ffmpeg 6.1.1 and 124 frames:

  | Frame | 8 threads | 26 to 32 threads | 64 threads |
  | --- | --- | --- | --- |
  | 1920 by 1080 | 0.8 GiB | 1.2 GiB | 1.7 GiB |
  | 2048 by 1536 | 1.2 GiB | 1.9 GiB | 2.8 GiB |
  | 3072 by 2304 | 2.5 GiB | 3.8 GiB | 5.6 GiB |
  | 4096 by 3072 | 4.1 GiB | 6.4 GiB | 9.4 GiB |

  The rule takes 26 to 32 threads, 520 to 610 MiB for each million pixels: a container on Modal that asked for 2 or 4 cores was seen to have 17 or 18. What the job process has, which asks for 1, was not looked at. Where ffmpeg sees more cores it takes more threads, and more memory than the job process asks for. Nothing sets its threads.
- **Who asks.** `berd submit` reads the manifest and starts the job process with its memory. The job process reads it again for its workers, and says what it asks for in its log: "for frames of 4096 by 3072 a worker asks for 12396 MiB, and the job process is counted at 8691 MiB".
- **The cost limit and the estimate count the memory asked for:** `worker_second(gpu, memory_mib)` and `job_second(memory_mib)`. At 4096 by 3072 a worker with a GPU counts at $0.000921 a second where a small frame's counts at $0.000912, a worker without one at $0.000332 against $0.000322, and the job process at $0.000056 against $0.000031.
- **A job whose frame size cannot be read** goes on with the memory of a small frame, and its log says so.
- **No limit is set.** A container that needs more than it asked for takes it, as before, and Modal bills what it uses; the count does not see that.
- **Not measured on Modal or on a GPU:** what a worker with a GPU holds, where the card denoises, and how many threads ffmpeg takes in the job process there.

#### More than ten workers

**A job may ask for up to 50 workers** (`MAX_WORKERS` in `modal_app.py`), where it was 10. The default stays 4, so no job gets more unless its submit says so.

- **Why 50.** It is the most GPUs a workspace on Modal's Team plan gets at once, which is the plan of the owner's workspace since 30 November 2026, and it is the most workers a job was run on: that day a job of 124 frames, one frame a chunk, had all fifty A10 it asked for at work 3 to 7 seconds after the job process asked, and its frames and video 6 minutes 38 seconds after the submit, where ten cards had taken 25 minutes 49 seconds. That job ran from a copy of `berd` with the limit changed by hand. The 10 before was the Starter plan's: ten cards came within 7 seconds and the eleventh the second one of them was let go.
- **`berd` cannot read what the plan gives.** Modal's client (1.6.4) has requests for a workspace's billing and settings and none for its limits. So `berd` does not check a job against the plan.
- **A job that asks for more than the plan gives gets what there is.** Modal leaves the calls of the other chunks waiting. They cost nothing, a worker that ends its chunk takes one of them, and [the job fails only when nothing of it renders for the start limit](#a-chunk-that-no-worker-starts-on). The status says it: `workers` has how many render and how many were asked for, and `waiting_for_a_worker` how many chunks have no worker.
- **More workers than chunks do nothing.** The job process hands out chunks, one to a worker, and [a chunk has 2 frames at the least](#the-chunks-of-a-job). A job of 124 frames that asks for 50 workers has 50 chunks of 2 and 3 frames; a job of 62 frames has 31 chunks and renders on 31. From 100 frames on a job has a chunk for each of 50. The status says the workers a job has chunks for: `asked` in `workers` is 31 for that job, where it said 50.
- **What 50 workers cost,** by the prices the count uses, for frames up to 1920 by 1080:

  | Workers with | A second of 50 | An hour of 50 | Held before a frame | Least limit |
  | --- | --- | --- | --- | --- |
  | an RTX PRO 6000 | $0.046 | $164 | $0.68 | $3.43 |
  | an L40S | $0.031 | $110 | $0.46 | $2.30 |
  | an A10 | $0.019 | $68 | $0.28 | $1.42 |
  | no GPU | $0.016 | $58 | $0.24 | $1.21 |

- **More than ten workers must bring a cost limit that pays for their first minute.** `ModalBackend.check` refuses the submit otherwise, before anything is written: `The cost limit of $1.00 does not pay for the first minute of the job's 50 workers. They hold $0.68 of it for their start and stay, and a minute of them costs $2.74, so the job would reach its limit before it has a frame. Give it a limit of $3.43 or more, or 10 workers or fewer: …`
  - **Why.** Each worker holds 15 seconds of its price of the limit from the start, and a minute after the first worker started the job process looks whether the job has a frame and goes on with one worker when it has none ([test render and estimate](#test-render-and-estimate)). With the default limit of $1, 50 workers with an RTX PRO 6000 hold $0.68 and use up the rest in 7 seconds: the job would end at its limit with nothing, before that look. With the least limit of the table it reaches the look.
  - **Why from eleven.** Ten workers with the dearest card pay for that minute at the default limit, $0.68 of $1. So up to ten the limit stays what it was, a matter of the job process alone, and no job that ran before is refused now.
  - **The workers counted** are the workers asked for, and no more than the job has chunks. The price is that of the job's card and of the memory its frames ask for.
  - **The least limit is not what the job costs.** That is told by its estimate, after three frames of one chunk, and a job is stopped there when the whole of it would cost more than its limit.
  - **Nor does it keep all the workers at work.** A job whose workers have no frame at the look goes on with one of them, and what the others cost until then is spent: a minute of them at the least, $2.74 for fifty with an RTX PRO 6000, of a limit of $4 say. The look comes once a share of the limit is spent that [grows with the workers](#test-render-and-estimate): a quarter for up to four, 45% for ten, 81% for fifty. So a scene whose first frame takes longer than a minute keeps its workers when its limit is more than what they cost until that frame multiplied by (workers + 12) / workers: by 1.24 for fifty workers, 1.39 for 31, 2.2 for ten. A limit a fifth above what the whole job costs is above that for ten workers or more, with [the chunks that `berd submit` makes](#the-chunks-of-a-job), where the job has 50 frames or more and a worker's first frame takes up to three times as long as a later one. A job with fewer frames has [2 or 3 for each worker](#the-chunks-of-a-job) and needs more: 1.6 times its cost for 22 frames on ten workers.
- **The job process is slower with many workers.** In a round it asks each call that is out for its result, one after the other, and it counts and hands out once a round. In the job on fifty cards a worker had its next chunk 3.7 seconds after its last, 12.9 at the most, where it was 1.3 with ten.
  - **The limit is passed by more.** A job is stopped up to a round of all its workers past its limit. Worked out from those seconds, not measured: $0.17 with 50 RTX PRO 6000 for a round of 3.7 seconds.
  - **A worker waits longer for its next chunk than its container stays.** A container leaves 2 seconds after its last chunk. In that job the workers stayed 20 seconds, changed by hand, so what the 2 seconds cost was not seen: a chunk in a new container takes about 10 seconds more on a GPU, and the count takes each new container with its allowance.
  - Asking the calls together would take both away. It is not built.
- **The list of calls grows with the workers:** 4 calls for each worker, 200 for 50 (`calls_to_list`). In the job on fifty cards the job process stopped every worker that had nothing left, 26 of them while 24 rendered on, so Modal listed the 124 calls of that job. A list of 200 was not seen.
- **Not shown on Modal:** this change itself. The job on fifty cards ran before it, with the limit changed by hand and a cost limit of $11.50. No job was refused for its limit there, and no status with `workers` was read.

#### The worker containers of a job

- **A job has no more worker containers at once than it has workers.** The job process has at most `max_workers` chunks out at a time, but Modal decides how many containers it starts for them, and it started more: for a job of 4 workers, 6 containers at once in one run of 27 November 2026 and 8 in another, two of which were never given a chunk. No chunk was called twice and none was tried again. So the job process sets the most containers of the job's worker to the job's workers. It can, because each job has a worker function of its own: the one that mounts the folder of the job.
- **Measured on Modal**, a job of 96 small frames in 12 chunks on 4 workers, without a GPU, before and after:

  | | Before | After |
  | --- | --- | --- |
  | Worker containers at once, at most | 6 | 4 |
  | Worker containers in all | 8 | 5 |
  | Of those, never given a chunk | 2, for 46 seconds | none |

- **A worker container is stopped when no chunk is left for it.** Modal keeps a container after its last call: 8 to 30 seconds were measured, although the worker function says 2, and a small function with nothing of `berd` in it stays 12 to 18 seconds too. Modal bills that time: a GPU job of 27 November 2026 was billed 48 seconds more than its chunks took, a fifth of it. Only the job process knows that no call will come. When every chunk is out and a container has taken each, it asks Modal to stop every container of its workers that holds no chunk that still renders, then each other one as its chunk ends, and what is left when the job ends, fails or is cancelled. It writes a line to the log for each: `the worker container ta-… has no chunk left and is stopped`.
- **A container whose chunk the job process took back is stopped then,** although chunks wait: when a job [goes on with one worker](#test-render-and-estimate), the calls of its other chunks are cancelled, and no chunk goes out until the estimate. The job process asks Modal once which container held each of those calls and stops them, after the cancel, so that Modal has nothing of theirs to give to another container. The line in the log is the same. A call that Modal names no container for at that moment stops nothing; if its container is listed when the job ends, it is stopped then.
- **Which containers are a job's is taken from Modal alone.** The job process asks Modal for the last calls of its job's worker function and the container of each (`FunctionCallFetch`), and takes from that list only the calls it made itself. Nothing a worker wrote is read for it: a worker runs a scene that may be hostile and can write in the folder of its job, so a mark could name the container of another job or of the job process. A worker cannot ask to leave by itself either: Modal refuses that request (401) in a container that is shut in.
- **The stop is the request `modal container stop` makes**, not the graceful one: Modal cancels what such a container runs and gives it to another container, so a stop that came a moment too soon costs time and no frame. Modal's client has no public function for either request; `berd.backends.modal_containers` makes them as Modal's own command line does, and tests hold the requests as they are.
- **The stops do not stand in the way of the chunks or the video.** The job process asks Modal for the list and stops containers on a thread of their own, beside the one that hands out chunks and makes the video, and it stops the containers of one look all at the same time. When they were made one after the other on the way to the video, the video started 0.9 to 1.4 seconds after the last chunk (1.36 with one stop there, in a job of 28 November 2026); now it started 0.74 seconds after it with three stops there, which is the time the job process takes to see the last chunk at all. Before the job process ends it waits for the stops that are under way, 30 seconds at most; the job is closed by then.
- **Modal's list is behind, and that is how long a free worker waits for its stop.** The list names the container of a call 1 to 6 seconds after the container began it (six calls in a probe of 28 November 2026: 0.95 to 5.58 seconds). Until it has named one for every call that renders, the job process cannot tell which of its containers are free, and it does not guess: in one GPU job a worker was stopped 8 seconds after its chunk, because the last call had just gone out to the other worker. So the job process asks twice a second while the list is behind, every 2 seconds once that has lasted 8 seconds, and once the list has named every container, only when a call has ended. A worker whose own chunk was the last thing to happen is stopped within a second.
- **What it does not reach.** A container that never took a call is on no list, so it stays as long as Modal keeps it. So does one that took its call in the seconds before the call was cancelled, while the list was behind. The container of the job process stays some 15 seconds after the job. And when Modal does not give the list, nothing is stopped and the log says so once.
- **Measured on Modal**, the same job as above:

  | | Before | With the cap | With the cap and the stop |
  | --- | --- | --- | --- |
  | Seconds of worker containers | 315 | 300 | 198 |
  | Of those, seconds in which the container had no chunk | 149 | 92 | 71 |
  | A worker stayed after its last chunk | 0 to 28 s | 8 to 30 s | 5 to 9 s |

  The chunks themselves took 127 to 208 seconds in the three runs, on workers of different speed, so the second row says more than the first.

  The stop itself takes some seconds: 3 to 8 on these workers.
- **Modal still ends a worker between two chunks and starts another.** In the run with the stop a worker that had been free for 3 seconds was ended by Modal while a chunk was called, and the container Modal started for that chunk was never given it: one container without a chunk, for 17 seconds.
- **A longer wait of the workers was tried and dropped.** With `scaledown_window` at 15 seconds no worker was ended between two chunks and no chunk waited for a container. But Modal then holds the number of containers: when the job process stopped a free worker while others rendered, Modal started another, which no call ever reached and which stayed 41 seconds. And when the job process stopped the workers only once nothing rendered, three of them stood free for over 30 seconds beside one slow chunk. Seconds in which a worker container had no chunk, same job: 110 and 162, against 71 with the 2 seconds. On a GPU a chunk in a new container takes about 10 seconds longer than in one that has rendered, so this is worth another try if Modal ever lists the containers of a function that took no call.

#### A chunk that no worker starts on

A worker that cannot start cannot say so: Modal refuses a cut-off container the call that reports a failed start, so the call of its chunk looks like one that still runs. Such a job would wait until its cost limit stopped it. Instead the job process stops a job that has a chunk waiting for a worker and has had no worker rendering for the start limit, 10 minutes unless `berd submit --start-minutes` or `BERD_START_MINUTES` says otherwise.

- **A worker says that it started.** As the first thing it does with a chunk, before it reads the job, it writes an empty object `jobs/<job id>/started/frames_0001_0008`. That took 0.1 to 0.25 seconds when it was measured.
- **The job process says which chunks it handed out.** For each it writes an empty object `jobs/<job id>/called/frames_0001_0008`, those it called in one round in one write, a moment after the calls, so that no call waits for it. A chunk that is called again with no region keeps the mark of its first call. When the marks cannot be written, the job goes on: its log says "the chunks that were handed out were not marked for the status of the job: …", and the status tells of no wait for those chunks.
- **A status reads the two.** A chunk with a `called` mark and no `started` mark waits for a worker, since the time its `called` mark was written. `berd status` and `job_status` tell how many there are and how long the longest has waited, as `waiting_for_a_worker`, while the job is `rendering`. It is what the status of a job with a GPU lacked on 28 Nov 2026, when Modal had no GPU container for 164 seconds and the status said `rendering` with no frame and nothing else.
- **The job process looks for those objects** every 2 seconds while a chunk it handed out has none. A chunk that has none when the limit is over fails the job. The limit counts from the call of that chunk, and begins again whenever a look finds a worker of the job rendering: a chunk that is handed out and that a worker has started on. So it is over only when nothing of the job has rendered for that long. The other chunks are stopped and the job is `failed` with `The worker for frames 9 to 16 never started: no worker took the chunk within 10 minutes of its call, so the job was stopped. Submit the snapshot again. If other jobs filled the workers, let a chunk wait longer: `berd submit --start-minutes`, or BERD_START_MINUTES.`
- **What the limit has to cover** is only the time until a worker has the chunk: a container that starts, an image that Modal pulls to a machine for the first time, a GPU that is not free at once, and a wait in line. It ends before the scene is fetched and before Blender starts, so a large scene, a GPU that loads its kernels (6 to 7 seconds for the test scene on an RTX PRO 6000) and a slow first frame do not count against it.
- **A job that Modal has too few containers for renders on with those it has.** Modal does not always have the containers a job asks for, above all with a GPU. On 30 November 2026 a job asked for ten RTX PRO 6000: six came within four minutes and a seventh after 22, and four chunks waited 22 to 29 minutes for a worker. While a worker of the job renders, a chunk that waits is no failure, however long it waits.
  - **A worker that ends its chunk takes a chunk that waits.** The calls of the waiting chunks are out already, and Modal gives one to a container of the job as soon as it is free: within 3 seconds of the end of the chunk before it in that job, and within 0.2 seconds in a test on Modal with two containers for four chunks. The job process stops no free container while a call of the job has none. So the job ends with every frame, later than with all its workers.
  - **A container that comes late takes a waiting chunk too,** whenever it comes.
  - **The wait costs nothing in the [count](#limits-of-a-job)** but the job process, $0.11 an hour.
  - **When the workers the job had have ended and the chunks that are left still get none,** the limit runs from the last look that found a worker rendering. The job is then `failed` with `The worker for frames 17 to 24 never started: no worker took the chunk, and for 10 minutes no worker of the job rendered, so the job was stopped.` and the same advice.
  - **Before this,** the limit counted from the call of each chunk whatever the rest of the job did. The job of 30 November got through because it was submitted with 90 minutes; with the 10 it would have failed after 10 minutes with 18 frames, while six workers rendered.
  - **A status shows the wait** as `waiting_for_a_worker`, as before.
  - **Not covered:** a chunk without a GPU that was [called again with no region](#the-modal-app) waits for a container of its own kind, and a free container that is asked for in the regions does not take it.
- **A wait in line counts when the whole job waits.** The app runs 50 workers for all jobs together. A job all of whose chunks wait behind the chunks of other jobs for longer than the limit fails in the same way, although nothing is broken. It has cost nothing by then. Submit again, or give the job a longer limit.
- **What it does not catch.** A worker that started and then stops storing frames: its job goes on until the worker's time limit of 2 hours or the cost limit ends it. While such a worker's chunk is out, it also counts as rendering, so chunks that wait beside it do not fail the job.
- **The option wins over the variable**, as for the limits above, and the tools of `berd mcp` read the variable of the server. The limit is not written into `job.json`: `ModalBackend.submit` hands it to the job process with the call.

## Workstation with a GPU

`berd.workstation` starts a workstation; [the README](README.md#a-workstation-with-a-gpu) says what one with a GPU is for its user, with what was measured. This is how it is built, and what one workstation with a GPU on Modal showed.

- **No GPU unless it is asked for.** `up(..., gpu=None)` gives `modal.Sandbox.create` no `gpu` at all; `berd up --gpu` and `gpu` of `start_workstation` pass `GPU`, which is the GPU of a job, `"RTX-PRO-6000"`. `test_up_asks_for_no_gpu_and_opens_no_port_of_the_sandbox` holds the options of a start without one.
- **The image.** `workstation_image(blender, gpu)` is the image without a GPU with two more layers before the package: `GPU_PACKAGES` (`xprintidle`, and three libraries VirtualGL needs) and VirtualGL 3.1.5.
  - VirtualGL is not in Debian. It is fetched from its release on GitHub and installed with `dpkg -i` only when its SHA256 is `VIRTUALGL_SHA256`, the way the Blender archive is checked.
  - The layers come after those of the image without a GPU, so that image is the same as before.
- **Why VirtualGL.** The display of a workstation is Xvnc, which no card drives. Blender's window on it uses GLX and gets Mesa's software drawing, with or without a card in the machine. VirtualGL is preloaded into Blender, runs its GLX on the EGL of a card (`vglrun -d egl`, the first EGL device) and copies each finished picture into the window.
  - On Modal a GPU container has NVIDIA's EGL, and Blender's window was drawn by the card through it: see the table below.
  - Run on a machine without a GPU, with Mesa's software EGL device as the device: Blender 5.2.5 under `vglrun -d egl` opens its window with `libvglfaker.so` and `libEGL_mesa.so` loaded where `libGLX_mesa.so` was. That is a test now, on Xvnc. On Xvfb, the display before Xvnc, a look of the viewport took 0.16 s and 0.17 s in two runs, and the second Blender of a render look started from it and ended `ready`.
- **The start command.** `blender_lines` ends it. Without a GPU it is `exec blender ...`, as before. With one:
  - Blender runs in the background under `vglrun -d egl`, with `use_optix.py` before the two other scripts.
  - A loop ends it when it is unused, see below.
  - `wait` returns Blender's status, so the sandbox ends when Blender ends, as without a GPU.
- **`use_optix.py`** selects OptiX in the Cycles preferences of that Blender and switches its devices on, when it finds any. `announce_window.py`, which runs after it, then writes what Cycles renders on.
- **The end when unused** is `lines_that_end_it_unused`. Every `UNUSED_CHECK_SECONDS` it takes the smaller of two times and ends Blender when that reaches the idle time:
  - **The seconds since the last input on the display**, from `xprintidle`. Xvnc takes the mouse and the keys of a viewer who came with the password that controls as input of the display, and nothing from one who came with the password that watches. Tests hold both, with the real Xvnc and the real `xprintidle`: see [The screen of a workstation](#the-screen-of-a-workstation).
  - **The seconds since the file `used` in the session folder was touched.** `in_workstation` touches it when a command starts and every 30 seconds while it runs; its path comes in `BERD_WORKSTATION_USED`. The loop touches it too when something below the folder of the scenes has changed, which is how files that arrive count.
  - A reading that fails counts as unused, so a workstation that cannot tell ends.
  - Run for real with an idle time of 24 seconds: the mouse, calls through `in_workstation` and files that arrived each kept it running for 64 seconds; with nothing it ended after 32 seconds, with status 143 and the line "Nobody has used this workstation for 24 seconds: it ends."
- **`up`** reads `gpu` from the session file of the sandbox. `card_left_idle` makes the sentence for a workstation with a GPU whose window is drawn in software or whose Cycles lists no OptiX device. For a workstation this call started it is the error, after a stop; for one that ran already it is the `note`.
- **The price** is two figures of `modal_prices`, because Modal bills a sandbox for what it asks for or what it uses, whichever is more:
  - `sandbox_hour(cpu, memory, gpu)` is an hour at rest: the cores and the memory the sandbox asks for, and `gpu_second(gpu)` for an hour. Without a GPU the cores and the memory count at the sandbox rates, with one at a third of them (`GPU_SANDBOX_CPU_CORE_HOUR`, `GPU_SANDBOX_MEMORY_GIB_HOUR`).
  - `sandbox_hour_every_core_busy` is the same hour with `CORES_ABOVE_THE_REQUEST` more cores: the 16 that Modal lets a container take above what it asks for.
  - No limit is set on the cores. With `cpu=(2, 4)` a render look of a workstation without a GPU took three to four times as long.
- **The tests give Modal no GPU and start no card.** Modal is a stand-in. The start command itself runs for real, with Xvnc. `vglrun` and `xprintidle` are stand-ins in most tests and the real ones in those that are about them.

**What a workstation with a GPU on Modal showed.** One, on 28 November 2026, from `berd up --gpu` to its own end 31 minutes later; the figures for its user are in [the README](README.md#a-workstation-with-a-gpu). Its display was Xvfb, shown by x11vnc: that is what the rows of the live view and of the end by itself were read with.

| Question | Seen |
| --- | --- |
| Does the image build | Yes. The two layers and the package built in 13.5 s, ahead of the start, through the same `workstation_image(blender, GPU)`: `xprintidle` 0.3.0 with the three libraries, and VirtualGL 3.1.5 with its SHA256 confirmed |
| Does the sandbox start with the card | Yes. `berd up --gpu` answered in 8.7 s. `nvidia-smi` in it names the RTX PRO 6000 Blackwell Server Edition, driver 620.70.06 |
| Does VirtualGL load in a sandbox | Yes. Blender's window was open when `berd up` answered, with `libvglfaker.so`, `libdlfaker.so` and `libEGL_nvidia.so` loaded and no `libGLX_mesa` |
| Is the window drawn by the card | Yes. `drawn_by`: `OPENGL`, "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2". `eglinfo -e` lists two EGL devices there, and `-d egl` took NVIDIA's without being told which |
| Does Cycles find OptiX there | Yes. `renders_on`: `OPTIX` with the card's name; the preferences have the card switched on and the CPU off |
| Does the second Blender of a render look work with VirtualGL preloaded on NVIDIA's EGL | Yes. The state file under `berd/gpu-warm-up` said `ready` after 8.14 s, and the next render look rendered on OptiX |
| The frames a second of the live view | Blender drew 24 of 24 and 120 of 120, also with 2 million faces; the browser tab showed 17 to 22 pictures a second. The card was 18 to 36% busy at 120, so the way to the browser sets the pace: x11vnc with the browser. Blender took 5.5 to 6.3 cores while it played at 120, of the 18 the sandbox sees; x11vnc 0.2 to 0.3 and Xvfb 0.3 to 0.4 |
| Does it end by itself | Yes: 616 to 617 s after the last input, with a viewer tab and a watch tab open, status 143. Calls alone kept it running, and so did the mouse in the viewer alone; input in the watch tab did not |
| What an hour costs | About $3.20 billed. The card is billed at the $0.000842 a second the code counts. The cores and the memory of a sandbox with a GPU are billed at a third of the sandbox rates: the memory row of that bill is 4 GiB at $0.008 an hour. From that an hour is $3.16 at rest and $3.91 with every core busy; no bill shows the second |
| The four tests marked `modal` of the workstation, which pass no GPU | All four passed |

Not shown: whether Modal ends a sandbox with a GPU on its own. It did not in those 31 minutes, and longer was not tried.

**With Xvnc, on a second workstation with a GPU later that day,** in 5 minutes:

- **VirtualGL on NVIDIA's EGL under Xvnc works:** `drawn_by` said `OPENGL` with the card's name, and `renders_on` `OPTIX`. The image is Debian 13.7 with TigerVNC 1.15.0.
- **The browser tab showed every frame at 24 asked and 30 of 120,** also with 100 ms of round trip more. noVNC said in every tab that the server sends without being asked.
- **Xvnc took 0.40 to 0.47 of a core** while Blender played at 120, where x11vnc and Xvfb together took 0.5 to 0.7. Blender took 4.6 to 5.0.
- **It sent 46 to 56 updates a second, more than the 30 it is held to,** and 3.0 to 6.8 MB a second. The links named no quality then, so noVNC asked for its own, 6. Each viewer's bytes are in its lines of the sandbox's output: `EncodeManager: Framebuffer updates:` and the line under `Total:`. Modal's egress row agreed with their sum.
- **The four tests marked `modal` of the workstation passed** on the new image.
- Not shown: the end after 10 minutes without input, which the tests with a real Xvnc hold. The one `berd up --gpu` took 36.5 s, 32 s of it before the start command ran; the run with quality 3, below, says what that time is.

**What a viewer is sent, and the quality the links ask for.** `QUALITY_IN_MOTION` is 3, and `viewer_link` puts it in both links as `quality=3`: noVNC reads its settings from the query of the page and asks Xvnc for that level. Measured on a development machine on 28 November 2026, and on Modal after that, which is further down:

- **How.** Blender 5.2.5 played the two scenes of the run above, the cube and the 2 million faces, in EEVEE through the camera, and 250 frames of its window were recorded one by one. A small program put them on Xvnc at exactly 24 and at 120 a second, each as one whole window, as VirtualGL does. noVNC 1.6.0 in Chrome showed them through websockify, opened as the viewer link opens it. The bytes are Xvnc's own count for that viewer, the frames are counted in the tab.
- **It gives what Modal gave** when the links name no quality: 3.3 and 4.0 MB a second with the cube at 24 and at 120, 5.7 and 6.7 with the faces, where Modal had 3.0 to 4.0 and 5.5 to 6.8. A third of the cube's bytes were not JPEG, as on Modal. The tab showed 24 of 24 frames and 30 of 120.
- **Why more updates leave than the hold allows.** `-FrameRate` holds the updates that bring a change. Between two of them Xvnc sends an update of another kind: what it sent as JPEG and what has stopped changing since, once more at the best quality. With 24 frames a second the tab got 24 updates with a new frame and 16 to 20 without one, and those were 0.4 to 0.6% of the bytes. A viewer that asked for quality 9 is sent nothing that needs sending again, and got 24 updates a second and no more. It is not several viewers, since Xvnc counts each on its own, and not the cursor, which did not move.
- **Why one frame is so many bytes.** The noise in EEVEE's picture is new in every frame of a playback. With the cube, 2.2% of the pixels differ from one frame to the next, half of them by one level of 255: the cube that turns, the edge of its shadow, and single pixels scattered over the whole lit floor. Xvnc compares in blocks of 64 by 64 pixels and sends, of each block with a change, the rectangle around what changed. That is 0.74 megapixels a frame, as on Modal, in ragged pieces: 181 small ones a frame that go without loss, 380 pixels and 259 bytes each, and 48 as JPEG, 2.0 kB each. A piece goes without loss when it has 96 colours at most. No setting of Xvnc or of noVNC changes what is compared or how it is cut up.
- **What each quality gives,** in MB a second. 6 is what noVNC asks for by itself:

  | Quality | 6 | 5 | 4 | 3 | 2 | 1 |
  | --- | --- | --- | --- | --- | --- | --- |
  | Cube, 24 frames a second | 3.33 | 3.06 | 2.80 | 2.64 | 2.63 | 2.54 |
  | Cube, 120 | 4.03 | 3.69 | 3.34 | 3.14 | 3.13 | 3.01 |
  | 2 million faces, 24 | 5.70 | 5.32 | 4.50 | 3.96 | 3.97 | 3.65 |
  | 2 million faces, 120 | 6.67 | 6.06 | 5.02 | 4.33 | 4.31 | 3.88 |

  - **3 is where it stops paying:** 21 to 35% fewer bytes than 6, and 2 gives nothing more. With TigerVNC 1.15.0, the one of the image, the four figures at 3 were 2.63, 3.16, 3.92 and 4.34.
  - **No frame is lost:** 24 of 24 and 30 of 120 in the tab at every quality. Xvnc took 0.19 to 0.29 of a core at 3, and 0.21 to 0.33 at 6.
  - **The pieces without loss do not shrink.** They are 1.1 MB a second with the cube at every quality, 42% of the bytes at 3.
- **What 3 costs.** In TigerVNC it is JPEG quality 42 with colour at half the width; 6 is JPEG quality 79 with colour in full. One and the same frame in the tab, set against what Blender drew, was 45.5 dB (PSNR) at 6 and 40.7 at 3 with the cube, 40.0 and 36.2 with the faces. Text and panels with few colours go without loss at every quality.
- **At rest the picture is whole again.** A quarter of a second after the film stopped, the tab's picture was at 60 dB, at 6 as at 3: in each of 72 stops, 12 one after the other in each of 6 tabs.
  - **Not every time.** Of 252 tabs that were opened anew and whose film stopped 4 seconds later, 10 kept the picture as soft as it had moved. With TigerVNC 1.13.1 that was 6 of 108 at quality 3, 2 of 48 at 6, 1 of 8 at 4 and none of 8 at 1; with 1.15.0, 1 of 80 at 3. So it is not new with 3, but what stays is softer: 36 dB with the faces at 3, 41 at 6.
  - **It stays so until the viewer sends something or the window changes.** The 8 that were followed were still soft after 10 seconds. 6 were whole half a second after the mouse moved in the tab, and the other 2 a second after the window had changed again. Who came through the `watch` link sends no input, so there it waits for the window. TigerVNC's source has a place that fits: an update held back because the line counts as congested, with no time set to try again (`isCongested` in `VNCSConnectionST.cxx`).
  - **A viewer can set the quality for one tab.** The slider in noVNC's settings is free also when the link names a quality, and noVNC asks Xvnc for the new level at once.
- **Weighed and not taken:**
  - **noVNC's `compression`,** which is 2 when not asked. 3 to 6 took 1 to 2% off. 9 took 4% off with the cube, and with the faces the tab showed 20.5 of 24 frames. 0 and 1 are worse: Xvnc reads them as a wish to spare the processor and stops comparing, so whole windows went out, 6.2 MB a second with the cube.
  - **A lower hold.** It saves bytes only by frames: at 25 the tab showed 25 of 120 and Xvnc sent 17% less, at 20 it showed 20 of 24.
  - **Xvnc without comparing** (`-CompareFB 0`), at quality 3: 3.5 MB a second with the cube, and the panels go as JPEG too.
  - **Comparing with noVNC's `compression` at 1** (`-CompareFB 1`): 3.9 MB a second with the cube. More of the small pieces then go as JPEG.

**On Modal with the links that ask for 3,** on 28 November 2026 from 20:07 to 20:25 UTC: two workstations with a GPU, one after the other, and one without. The viewer was a headless Chrome on a cloud machine, one tab at a time. Each row is one viewer, by Xvnc's own count, beside the run before with the same scene, pace and round trip:

| Scene, frames a second asked | Round trip | MB a second at quality 3 | The run before, at 6 | Fewer |
| --- | --- | --- | --- | --- |
| The cube, 24 | 11 ms | 2.62 | 3.30 | 21% |
| The cube, 24 | 129 ms | 2.43 | 3.03 | 20% |
| The cube, 120 | 12 ms | 3.08 | 3.97 | 22% |
| The cube, 120 | 127 ms | 2.85 | 3.74 | 24% |
| 2 million faces, 24 | 11 ms | 4.02 | 5.84 | 31% |
| 2 million faces, 24 | 126 ms | 3.68 | 5.46 | 33% |
| 2 million faces, 120 | 13 ms | 4.33 | 6.79 | 36% |
| 2 million faces, 120 | 128 ms | 4.00 | 6.30 | 37% |

- **The figures of the development machine held to within 3%.** With TigerVNC 1.15.0 it had 2.63, 3.16, 3.92 and 4.34; Modal gave 2.62, 3.08, 4.02 and 4.33 without the delay.
- **Modal's egress row agreed with Xvnc's count:** 0.648 GiB billed, 0.649 counted over the two workstations with a GPU.
- **What does not go as JPEG** was 38 to 42% of the bytes with the cube, where it was a third, and 14 to 24% with the faces.
- **The updates:** 46 to 47 a second at 24 asked. At 120 asked, 30 and 33 without the delay and 44 and 51 with it, where the run before had 49 to 56.
- **Xvnc took 0.34 of a core** with the faces at 120, where it took 0.40.
- **The tab showed 24 of 24 frames and 30 of 120,** and with 100 ms of round trip more the same from the fourth second of a tab on. noVNC had asked for 3 in every tab, on both links (`UI.rfb.qualityLevel`).
  - **With the delay, a tab's first four seconds showed 15.5 to 18 frames a second.** The run before did not count a tab's first seconds, so Modal does not say whether that is new with 3. On the development machine it is not. With 100 ms of round trip a new tab showed, in its first two seconds, 13.5 to 15.5 frames a second at quality 6 and 15.5 to 16 at 3 with the cube at 24, and 9 to 11.5 at 6 and 9.5 to 13.5 at 3 with the faces at 120. From the third second on it showed the full pace at either, and without the delay from the first.
  - **The count itself read 23.3 to 23.7 of 24.** It counts the moves of the timeline's playhead, and at quality 3 the playhead comes a little blurred and sharp a moment later, so two moves count as one now and then. Blender drew 24.0.
- **At rest the picture was whole in 9 of 9 stops,** each in a tab opened anew whose playback stopped 4 seconds later, 7 with a GPU and 2 without.
  - Set beside a tab opened after the stop with quality 9, it read 55.7 to 56.4 dB. The same picture as JPEG of quality 42 with colour at half the width reads 35.7 dB.
  - With a GPU it stopped changing 350 to 417 ms after the last frame.
  - None stayed soft. At 1 in 80, nine stops could not be expected to meet one.
- **Without a GPU:** 0.82 and 0.90 MB a second while Blender drew 7.2 frames a second. The run before had 1.0 to 1.3 with 6.1 to 6.6 drawn.
- **Blender drew 118.1 of 120 with the faces,** through the same Xvnc that had 112 to 114 in the run before.
- **The starts with a GPU,** each with the image built before: `berd up --gpu` answered after 64.4 s and after 6.9 s. A start four minutes before the first of them got no machine in 203 s and was stopped by hand; `berd up` wrote nothing while it waited.
  - **The time is Modal finding a machine with the card.** 59.3 and 2.3 s passed before the start command ran, and 32 of the 36.5 s in the run before. From the start command to the answer it was 4.5 to 5.1 s each time.
  - **No container is billed while it waits:** Modal's row has 279.9 s of the card for the 288 s the two workstations lived.
- Not shown on Modal: a picture that stays soft and the mouse that makes it whole, noVNC's slider, two viewers at once, a narrow link, a user's own browser.

### A start that waits for a machine

Modal does not always have a machine with a GPU at once. For a sandbox with a GPU, `modal.Sandbox.create` then does not return: the client asks Modal every half second whether the sandbox has a container, for up to 21 minutes, and no container exists or is billed meanwhile. Until 28 Nov 2026 `berd up` said nothing in that time and had one limit of 15 minutes for the whole start. Now, in `berd.workstation`:

- **This is for a start with a GPU.** Modal's client 1.6.4 makes a sandbox in one of two ways: `impl_class_for_create_args` in `modal/sandbox/_sandbox.py` takes `SandboxImplV1` for one with a GPU, and `SandboxImplV2` for one without, since `sandbox_v2` is on unless a setting turns it off.
  - **V1, with a GPU:** `create` asks for the sandbox and then waits until it has a container. What follows below rests on that.
  - **V2, without a GPU:** `create` is one request and returns with its answer, which took 0.05 and 0.11 s on Modal, before the start command ran. So `given_a_machine` has returned by its first look, tells nothing and gives nothing up.
  - **Where a start without a GPU would wait for a machine:** in `wait_until_ready`, by the client's code. It first waits for the container, without a limit, and then for the probe. `up` gives the two together 3 minutes and then says that Modal did not answer, as before. No such wait has been seen.
  - **So the code holds the wait to a start with a GPU:** `given_a_machine` looks for the sandbox under its name, tells of a wait and counts the 10 minutes only when a GPU was asked for. Without one the whole start has the 15 minutes it had.
- **The image is built first.** `start` calls `built_image`, which is `workstation_image(...).build(app)`, and then tells its caller that the image is built. So what follows, `Sandbox.create`, is only the request and the wait for a machine. Building an image that is built took under a second on Modal; the first start in a workspace builds it there, as it did inside `Sandbox.create` before.
- **`given_a_machine` runs `start` in the background and looks at it every 5 seconds** (`MACHINE_CHECK_SECONDS`).
  - **Before the image is built** the limit is `START_SECONDS`, 15 minutes, with the sentence it had: Modal did not answer when the workstation was to be started.
  - **From then on the limit is `MACHINE_MINUTES`, 10 minutes,** counted from the moment the image was built.
  - **It looks the workstation up by its name** (`looked_for`) until Modal has it. Modal has a sandbox under its name before the sandbox has a machine. A lookup that Modal does not answer within 5 seconds, or refuses, counts as not found, and the next look asks again.
  - **Once Modal has it and `Sandbox.create` has still not returned, the workstation waits for a machine.** `without_a_machine` is called with the seconds since the image was built, at every look, and with `None` when the machine is there.
- **At the limit it raises `NoMachineError`,** and what follows is [the end of every start that does not reach its answer](#a-start-that-ends-before-its-answer): the sandbox it found is stopped, and the sentence says that the workstation never started.
- **A workstation that ends while it waits,** as when `berd down` or `stop_workstation` stops it, makes `Sandbox.create` raise Modal's `ConflictError`; `up` says that the workstation ended before Modal had a machine for it, with Modal's words.
- **What tells of the wait.** `up` takes `without_a_machine`. Left out, it is `ToldOfTheWait`, which writes to stderr: a first line when the wait is 10 seconds old (`FIRST_WORD_SECONDS`), one every 30 seconds (`NEXT_WORD_SECONDS`), one when the machine is there, and nothing for a wait under 10 seconds. The tools pass their own, `note_the_wait`, which keeps the seconds for the answer `starting`.
- **The tools.** `still_starting` puts `waiting_for_a_machine` into the answer, and the sentence of the first line into `next`. Both are for a start with `gpu`: without one no wait is told, so the field stays null.
- **Why 10 minutes** is in [the README](README.md#workstation-on-modal), with the waits seen on 28 Nov 2026. It is the value of `DEFAULT_START_MINUTES`, which a chunk of a job gets for its worker, and a test holds the two equal. A job has an option and a variable for it; a workstation has neither, since no start has needed more.
- **Why the wait is not read off `Sandbox.create` alone.** A start whose image builds would count as waiting for a machine. And a workstation of the same name that another call started in that time would be found under the name and stopped at the limit, though it runs. With the image built first, a sandbox found under the name while `Sandbox.create` has not returned is the one this call asked for: Modal refuses a second sandbox of a name at once.
- **Not changed.** An `up` that finds a workstation another `up` started, while that one still waits for its machine: `wait_until_ready` of the client waits for the machine without a limit and then for the window, so that `up` cannot tell the two apart. It gives the workstation 3 minutes and then says that Modal did not answer.
- **In the tests** Modal is a stand-in whose `create` puts the sandbox under its name and returns when the workspace has a machine, or raises `Sandbox was cancelled by user` when the sandbox was stopped.

**On Modal, on 28 Nov 2026 from 21:28 to 21:43 UTC,** with `berd` from the head of the change: nine starts, three of them with a GPU, and the five tests marked `modal` that start a workstation.

| Start | Answered after | Before the start command ran | `Image.build` | `Sandbox.create` |
| --- | --- | --- | --- | --- |
| `berd up`, first in a new environment | 10.6 s | 2.3 s | | |
| `berd up` | 9.7 s | 1.6 s | | |
| `up` from Python, no GPU | 10.0 s | 1.1 s | 0.21 s | 0.11 s |
| `berd up --gpu` | 8.9 s | 3.2 s | | |
| `up` from Python with a GPU | 7.5 s | 2.5 s | 0.28 s | 0.79 s |

- **Every start answered as before:** the same day it was 11.1 to 12.3 s without a GPU and 6.9 s at best with one. stderr was empty each time. The image built first and the sandbox asked for in the background took 0.3 s together without a GPU and 1.1 s with one.
- **The five tests passed,** the new one in 9.7 s. It held the answer of `Sandbox.create` back and gave the start 3 seconds: the start found its sandbox under the name, stopped it, and Modal listed no sandbox and no container after. That test is gone since a start without a GPU has no limit for its machine.
- **Ctrl-C while `create` waited, 1.05 s into `berd up --gpu`:** the one line, exit 1, nothing left then or in the six minutes after, and no second of the card on the bill. After the line came 300 lines of Modal's client: `unhandled exception during asyncio.run() shutdown`, twice.
- **Ctrl-C 0.89 s into `berd up` without a GPU:** the one line alone, exit 1, nothing left.
- **Ctrl-C after `create` had returned, twice, both without a GPU:** 0.75 s into `up` from Python and 4.0 s into `berd up`. Each left Python's traceback and the sandbox, which was stopped by hand.
- **Not shown in that run:** a wait of more than 10 seconds with its lines, the end after 10 minutes, Ctrl-C in a long wait, and the tools during a wait. Modal had a card every time: the one `berd up --gpu` had its machine after 3 s, and a start with a GPU that was given 5 seconds for its machine had it after 0.79 s. A wait cannot be ordered from Modal.
- **A wait came by itself an hour later,** in the run of [the change after this one](#a-start-that-ends-before-its-answer): no card for 3 minutes. The first line came 15.6 s into `berd up --gpu`, then `has waited 35 seconds` and one every 30 seconds, and Ctrl-C at 180 s ended it with its one line. In a second start, from 23:06 UTC, a card came after 5 min 53 s: the first line, 11 lines of the seconds waited, and then `Workstation … has a machine with an RTX-PRO-6000 now.`, seen on Modal for the first time. The end after 10 minutes and the tools during a wait are still not shown.
- Also not shown: a build of a layer that Modal has not built, and a start without a GPU that Modal has no machine for.

### A start that ends before its answer

`up` either returns its answer or leaves nothing at Modal of what it was starting. On 28 Nov 2026 a Ctrl-C after `Sandbox.create` had returned left the workstation running, twice of twice on Modal: the stop of a start was only in the wait for a machine.

- **`started_now` is the whole of a start that makes a workstation,** from the request to the answer: `given_a_machine`, `answer_of`, and what `before_the_answer` still does, which for `--scene` is the opening of the scene. One `try` is around all of it.
- **`Begun` is what the start has asked Modal for so far:** when the image was built and Modal was asked (`asked_modal_at`), the start that runs in the background, the sandbox once it is known, and `ended`, an event that says the start is to end.
- **Whatever ends it goes through `ended_before_its_answer`:** Ctrl-C, an error, a limit of `asked`, `NoMachineError`, or `ended` set from outside. It calls `left_at_modal` and puts what is left into the sentence.
- **`left_at_modal` ends the start and says what is left:**
  - It sets `ended`. The start in the background looks at it right before `Sandbox.create` (`Begun.asks_modal`) and asks for nothing when it is set.
  - **Nothing was asked yet:** `NOTHING_MADE`.
  - **The sandbox is known:** it is stopped with `terminate`, waited for up to a minute. Then `STOPPED`.
  - **Modal was asked and `create` has not returned** (`made_by`): it gives the request one second, then looks the sandbox up by its name for up to 5 seconds, and stops what it finds. A `create` that failed because the name was taken leaves the other call's workstation alone. After any other failure of `create` Modal is asked once what is under the name: only its own "not found" counts as nothing made.
  - **Modal does not answer the stop, the sandbox is not under its name in that time, or Modal does not say what a `create` that failed has made:** `MAY_RUN`.
- **The sentences:**

  | What ended it | Stopped, or nothing was made | May still run |
  | --- | --- | --- |
  | Ctrl-C | `The start of workstation <name> was stopped at Ctrl-C. Nothing runs and nothing costs.` | `… was stopped at Ctrl-C. The workstation may still start or run, and then it costs: stop it with `berd down --name <name>`.` |
  | `ended` from outside | `The start of workstation <name> was stopped. Nothing runs and nothing costs.` | The same ending |
  | No machine in 10 minutes | The sentence of [the wait](#a-start-that-waits-for-a-machine) | `Workstation <name> never started: Modal had no machine … within 10 minutes.` and the same ending |
  | An error or a limit, once Modal was asked | The error, then `The workstation was stopped, so nothing runs and nothing costs.` | The error, then the same ending |
  | A limit before Modal was asked | The error, then `Nothing was started. Try again.` | |
  | An error before Modal was asked | The error as it is | |

- **A start that ends with `MAY_RUN` fails with a `MayStillRunError`,** whatever ended it, so that a caller can tell it from a start that left nothing without reading the sentence.
- **Errors that already say that nothing is left pass through as they are** (`NothingLeftError`): the workstation ended before its viewer was ready, Blender did not open its window and the workstation was stopped, the card was left idle and the workstation was stopped.
  - **Not when the start was told to end.** A stop from outside ends the workstation under a start that waits for Blender's window, and that wait then fails as if the window had not opened. So with `ended` set, such an error goes through `ended_before_its_answer` like the stop itself, and the sentence is `The start of workstation <name> was stopped. Nothing runs and nothing costs.`
- **The sentence about Blender's window is for a wait that ran out, and for no other.** `answer_of` waits for the window with `wait_until_ready`, and Modal's client fails that wait in two ways:
  - **With a timeout, when the 120 seconds are over.** The workstation still runs, so it is stopped, and the sentence is `Blender did not open its window in workstation <name> within 120 seconds, so the workstation was stopped.`
  - **With `ConflictError`, when the sandbox was stopped under the wait.** On Modal on 29 Nov 2026 that error, "Sandbox has already terminated", came the moment a request to stop went out, and `poll` said 0.002 s later that the sandbox had not ended. `answer_of` used to take that for a window that did not open. Now it waits for Modal's word that the sandbox ended and says `Workstation <name> ended before its viewer was ready.`, as it does when `poll` already says so. That is what a `berd down` from another shell does to a `berd up` that waits.
  - **If Modal does not give that word within a minute,** the line says that Modal did not answer when the end of the workstation was waited for, and what is left, as for every request. That holds for a start that was told to end, too: it used to say "because Blender did not open its window" there.
- **A workstation that `up` found running is outside of this.** Its `asked` calls keep the sentence that the workstation runs and costs, and nothing is stopped. So is one that another call made at the same moment: `start` no longer catches `AlreadyExistsError`; `up` does, and takes that workstation as found.
- **`in_the_background` and the lines of Modal's client.** A start that is ended while `Sandbox.create` still waits leaves that call behind. At the end of the process asyncio then logs `unhandled exception during asyncio.run() shutdown` with a traceback, 300 lines on Modal on 28 Nov. `left_at_modal` puts the filter of `core/time_limit.py` on that log, the one `within` puts there when it leaves work behind.
- **The tools.** `start` gives each start its own `ended` event. `stop` sets it, calls `down`, and waits up to 45 seconds for the start to end (`end_of`):
  - **`down` stopped something, or the start was stopped and left nothing (`StartEndedError`):** `stopped`.
  - **The start ended and its workstation may still start or run (`MayStillRunError`):** `starting`, as `may_still_start` writes it. `next` says to call again in a minute, that the call stops the workstation if it is there, and that one that starts later ends by itself after 10 minutes with nothing connected.
  - **The start ended with a workstation all the same:** `down` once more.
  - **The start failed by itself:** what `down` said.
  - **The start has not ended:** `starting`, with `next` saying that the workstation may still start or run.
- **In the tests** the stand-in's sandbox gives up its name once it is stopped, as Modal's does, so a start after a stopped one makes a new sandbox.

**On Modal, on 28 Nov 2026 from 22:43 to 23:03 UTC,** with `berd` from the head of the change: 13 starts of `berd up`, two of them with `--gpu`, five of the tool, and the six tests marked `modal` that start a workstation. One more start with `--gpu` followed from 23:06 to 23:12 UTC, with the same `berd`, because the first run had no card within 3 minutes.

- **Nothing was left after any of the 17 starts that were ended:** 10 by Ctrl-C, 5 by `stop_workstation`, 2 in the two new tests. Modal listed no sandbox and no container within a second of each end. Of the first 16, none in 135 looks over the 7 minutes after. Of the last, none in 17 looks from 4 to 12 minutes after its end; between the first second and the fourth minute nobody looked. Every "Nothing runs and nothing costs" was true.
- **Ctrl-C, by SIGINT to the process group of `berd up`:**

  | Ctrl-C after | The moment | stderr | The line came |
  | --- | --- | --- | --- |
  | 0.5 s | Before `berd up` had looked whether the workstation runs | Python's traceback and Modal's client, 357 lines | |
  | 0.7 and 0.9 s | As the request goes out | The one line | At once, and 0.1 s later |
  | 1.1 s | When Modal had the sandbox under the name | The one line | At once |
  | 4.0 s | Blender starts | The one line | 2.3 s later |
  | 8.0 s | Just before the answer | The one line | 7.7 s later |
  | 16.7 s, `--scene` | One of three files of 300 MB had arrived | The one line | 3.6 s later |
  | 1.2 s, `--gpu` | When Modal had the sandbox | The one line | 1.1 s later |
  | 180 s, `--gpu` | Still no card | Six lines of the wait, then the one line | 0.1 s later |
  | 355.9 s, `--gpu` | 2.5 s after the card came: Xvnc up, Blender 0.6 s into its start | 13 lines of the wait, then the one line | 1.6 s later |

- **With a GPU the one line stood alone,** all three times: the 300 lines of Modal's client did not come. None of the three starts has a second of the card on the bill.
- **The workstation with a GPU that had its machine was stopped:** Modal says that its sandbox ended, with exit status 137, after about 4 seconds of life.
- **A `berd up` of the same name right after an ended one** started anew and answered in 8.2 s. The other starts answered in 9.7 and 10.1 s, and one in 41.0 s, 33 s of them inside the workstation on one machine.
- **The six tests passed,** the two new ones in 9.2 and 10.9 s.
- **The tool, `stop_workstation` sent while `start_workstation` was under way,** five times: it answered `stopped` each time, truly, and a start after it started anew.

  | Stop sent after the start | `stop_workstation` answered after | The start that was stopped said |
  | --- | --- | --- |
  | 1.0 s | 0.1 s | The start was stopped; nothing runs and nothing costs |
  | 4.0 s | 2.7 s | Blender did not open its window within 120 seconds |
  | 0.5 s, and 1.0 s twice | 31 to 35 s | Blender did not open its window within 120 seconds |

- **Known, and not changed by this change:**
  - **A stop sent in the start's first second took 31 to 35 s,** three times of four. Modal listed the workstation as running from the first second until then, and billed it. Which call waited was not known then: the run of 29 Nov, below, shows it. A Ctrl-C at the same moment took hold at once.
  - **The stopped start named the wrong cause,** four times of five. Its sentence was the one `answer_of` writes when `wait_until_ready` fails and `poll()` says the sandbox has not ended: the start was already waiting for Blender's window when the stop came, and took the failed wait for a window that did not open. Changed since: a start that was told to end says that it was stopped.
  - **Ctrl-C in the first half second** leaves the traceback of the first row. Nothing was asked of Modal by then.
  - **Found after the run, by reading, and changed since: `stop_workstation` answered `stopped` for a start that said its workstation may still start.** `end_of` in `berd.workstation_tools` took every `StartEndedError` for a start that left nothing, also the one whose sentence ended with "may still start or run". It took two things: the lookup of the stop found nothing under the name, and the start gave up on its request after 6 seconds. With the tests' stand-in for Modal holding the request back, the stop answered `stopped`, the start had ended with "may still start or run", and the sandbox was made when the request was let go. Not seen on Modal, where the request took 0.05 to 0.11 s. Such a start now fails with a `MayStillRunError`, and the tool passes that on.
  - **Found while that was changed: at Ctrl-C a start could say that nothing runs when Modal had not said so.** A `create` that failed after Modal had made the sandbox was followed by one lookup under the name, and a lookup that Modal did not answer, or refused, counted as nothing made. Not seen on Modal. Now it counts as `MAY_RUN`.
- **Not shown on Modal:** `stop_workstation` during the start of a workstation with a GPU, and a start that a limit or an error of Modal's ends, outside the two tests.

**On Modal, on 29 Nov 2026 from 00:02 to 00:16 UTC,** with `berd` from the head of the change that has the tool pass on "may still start or run": the seven tests marked `modal` that start a workstation, four stops of the tool over stdio, four starts of the tool with a stop and every call timed, and two starts of `berd up`. No GPU.

- **Nothing was left after any of the 12 starts that were ended.** Modal listed no sandbox and no container within a second or two of each end, and none in 105 looks over the 7 minutes after. Every `stopped` and every "Nothing runs and nothing costs" was true.
- **The seven tests passed** in 128 s. The new one took 42.2 s: the 7 seconds the start looks under the name before it says that the workstation may still start or run, and a half minute for the `down` that stops what Modal then made.
- **The tool over stdio, `stop_workstation` sent while `start_workstation` was under way:** `stopped` four times of four, each time truly. The answer that the workstation may still start did not come: Modal had the workstation under its name each time the stop looked, but for the first, which came before the request.

  | Stop sent after the start | `stop_workstation` answered after | Modal listed the workstation as running |
  | --- | --- | --- |
  | 0.5 s | 0.1 s | Never |
  | 1.0 s | 33.9 s | From 1 s to 34 s |
  | 1.0 s | 1.4 s | From 1 s to 2 s |
  | 4.0 s | 1.2 s | From 1 s to 4 s |

- **Where the half minute goes.** Four more starts with a stop, the two tools called in one process and one row written for every request of berd's and every call of Modal's client under it:

  | Stop sent | `stop_workstation` took | The request to stop, `terminate` | Modal's word that it ended, `wait` | Billed |
  | --- | --- | --- | --- | --- |
  | 0.5 s in | 0.23 s | Nothing was under the name yet | | Nothing |
  | 1.0 s in | 0.54 s | 0.021 s | 0.503 s | 0.4 core-seconds |
  | 1.0 s in | 30.78 s | 0.013 s | 30.754 s | 60.9 core-seconds |
  | 4.0 s in | 1.03 s | 0.019 s | 0.983 s | 6.1 core-seconds |

  - **The half minute is Modal's `wait`,** on both sides: the stop's took 30.754 s and the start's own 30.715 s. Both requests to stop came back in under 0.02 s. No call of berd's waited for anything else.
  - **The workstation ran meanwhile.** Its sandbox wrote Xvnc's first line, and Blender's 4.8 s into its own start. The 60.9 core-seconds are 30.5 s of its 2 cores.
  - **The second and the third start made the same calls at the same moments,** within 0.05 s of each other. `create` came back at 0.59 and 0.54 s, and the request to stop went out at 1.02 and 1.015 s. One had Modal's word after half a second, the other after half a minute. Nothing on berd's side tells them apart, and why Modal differs is not known.
  - **Not known for a workstation with a GPU:** no stop was sent to one in its first second.
  - **Over this run and the one before:** of 8 stops that reached a sandbox in its first second, 5 took 30.8 to 34.9 s and 3 took 0.2 to 1.4 s.
  - **Where the sentence about Blender's window came from, in the same rows:** `wait_until_ready` failed with `ConflictError: Sandbox has already terminated` the moment the request to stop went out, and `poll` said 0.002 s later that the sandbox had not ended.
  - **In the first of the four the stop came while `create` was under way,** 0.14 s before Modal answered it. The stop found nothing under the name; the start stopped the sandbox it was then given in 0.09 s, and nothing ever ran.
- **`berd up`** answered in 7.3 s with nothing on stderr. With a Ctrl-C at 4 s it wrote its one line and exited 1, and nothing was listed.
- **Not shown on Modal:** the tool's answer that the workstation may still start, since Modal held no request that long: `create` took 0.13 and 0.19 s in the two starts whose rows say so. It rests on the new test, where the request is held back on this side, and on the tests with the stand-in. Nor a request that fails after Modal made the workstation, with a lookup that gets no answer.

**On Modal, on 29 Nov 2026 from 00:45 to 01:01 UTC,** with `berd` from the head of the change that has a start that was told to end say that it was stopped: the eight tests marked `modal` that start a workstation, eight starts of the tool with a stop, and one start of `berd up`. No GPU.

- **Every start that was stopped said that it was stopped,** nine of nine: "The start of workstation … was stopped. Nothing runs and nothing costs." It was true each time: the first look after each sentence listed no sandbox. None named Blender's window or the viewer.
- **The eight starts of the tool,** four with every call timed and four over stdio. `stop_workstation` answered `stopped` each time, truly:

  | Stop sent | `stop_workstation` took, timed | Over stdio |
  | --- | --- | --- |
  | 0.5 s in | 0.23 s | 0.13 s |
  | 1.0 s in | 31.18 s | 34.15 s |
  | 1.0 s in | 35.93 s | 0.72 s |
  | 4.0 s in | 3.11 s | 1.16 s |

  - **The three timed starts at 1.0 and 4.0 s were in the case that used to name Blender's window:** each was waiting for the window, the wait failed with "Sandbox has already terminated", and Modal then said that the sandbox had not ended.
  - **The two at 0.5 s came before Modal had the workstation.** Such a start said this sentence before.
- **The eight tests passed** in 184 s. The new one took 31.3 s, 30.74 s of them its stop: Modal's half minute.
- **Over the whole run,** five of six stops that reached a workstation in about its first second took 30.7 to 35.9 s. Two of them were billed 31 and 30 s of the 2 cores.
- **`berd up`** answered in 11.0 s with nothing on stderr.
- **Nothing was left after any of the 12 starts that were ended,** at once and in 105 looks over the 7 minutes after.
- **Known, found in that run with the tests' stand-in and not on Modal:** a start that was told to end still names Blender's window in one case. Modal says that the sandbox has not ended, `answer_of` stops it under its own limit of 60 seconds, and Modal does not answer that stop in time. That is a `NoAnswerError`, and `started_now` gives the sentence of a stopped start only to a `NothingLeftError`. The start fails with "Modal did not answer within 60 seconds when the workstation was to be stopped, because Blender did not open its window.", followed by what is left, which is true. The longest stop on Modal had taken 35.9 s by then. Changed since: the words about Blender's window are for a wait that ran out, so this start says that Modal did not answer when the end of the workstation was waited for.
- **Not shown on Modal:** a stop that Modal does not answer; the tool's answer that the workstation may still start; and `berd down` from another shell while `berd up` waits for Blender's window, which this change does not touch.

**On Modal, on 29 Nov 2026 from 01:28 to 01:48 UTC,** with `berd` from the head of the change that keeps the sentence about Blender's window for a wait that ran out: the nine tests marked `modal` that start a workstation, four starts of `berd up` with a `berd down` from another shell, four starts of the tool with a stop, and one start of `berd up`. No GPU.

- **`berd down` from another shell, 1 s and 4 s into `berd up`, each twice.** The two ran as two processes, each in a session of its own. `berd down` printed `stopped` four times of four, and `berd up` wrote one line and exited 1: `berd up: Workstation d1a-132f ended before its viewer was ready. Its output is at https://modal.com/id/sb-….` None named Blender's window.

  | `berd down` sent | It printed `stopped` after | The line of `berd up` came, after the `berd down` was sent |
  | --- | --- | --- |
  | 1 s in | 31.90 s | 31.78 s |
  | 1 s in | 36.07 s | 35.94 s |
  | 4 s in | 1.62 s | 1.50 s |
  | 4 s in | 3.20 s | 3.08 s |

  - **"Ended" was true each time.** Asked 0.4 s after the line, Modal said that the sandbox the line names had ended, with status 137, and no look after the line listed it.
  - **The line and the `stopped` came together:** the line was 0.11 to 0.13 s ahead of the end of the `berd down` process.
  - **Both stops at 1 s took Modal's half minute,** and were billed 30 and 31 s of the 2 cores.
  - **No `berd down` said `not running`:** Modal had the workstation under its name by 1.2 s into each `berd up`.
- **The tool, `stop_workstation` 1.0 s and 4.0 s into `start_workstation`,** timed and over stdio, four pairs: `stopped` each time, after 0.71, 4.19, 31.06 and 5.43 s, and the stopped start said that it was stopped, four of four. In the timed rows the start waited under "the end of the workstation was waited for", where the run before read "the workstation was to be stopped, because Blender did not open its window".
- **The new test passed** in 31.1 s, 30.57 s of them its stop.
- **`berd up`** answered in 11.5 s with nothing on stderr.
- **Nothing was left after any of the 15 starts that ended before an answer,** at once and in 150 looks over the 7 minutes after.
- **Two of the nine tests failed at the first run and passed at a second try.** Neither is in what the change touches, and what each said was true. Modal started both workstations late, in the run's first three minutes; why is not known. A start usually has its screen up 2 to 3 s after it is asked for.
  - **`test_start_on_modal_that_is_ended_before_modal_has_its_workstation_may_still_run`** failed in the `down` at its end, after 60.02 s: "Modal did not answer within 60 seconds when workstation bert was to be stopped. It may still run and cost: run `berd down --name bert` again." The workstation's screen wrote its first line about 26 s after the `down` began: it started after it was told to stop, and Modal had not said that it ended 60 s after the request. It is the first stop of these runs that Modal did not confirm within 60 s. The same stop took 30.52 s at the second try.
  - **`test_workstation_on_modal_that_nobody_can_name_any_more_ends_on_its_own`** failed in its `up`: "Workstation ws-11e61940 ended before its viewer was ready." The screen wrote its first line 19 s after the test began, Blender wrote nothing in the 20 s after that, and Modal ended the sandbox with status 0. That fits the test's own limit of 20 seconds without use running out before Blender had its window. A start slower than 20 s cannot pass this test, on this change or before it.
- **Not shown on Modal:** a window that does not open within 120 seconds; a wait for the end that Modal does not answer, inside a start; and a `berd down` that comes before Modal has the workstation and says `not running`.

## Storage

Snapshots, frames and videos are objects in a storage, each under a key such as `jobs/<job id>/frames/frame_0001.png`. `Storage` in `berd.core.storage` is the interface; snapshots, workers and backends reach their files through it only.

| Operation | Does |
| --- | --- |
| `put(key, data)`, `put_file(key, file)` | Writes an object and replaces the one that is there |
| `put_all(objects)` | Writes several objects, each as `put` does. When one of the keys is not a key, none is written. On a mounted Modal Volume all of them take two commits together; elsewhere it is one `put` after the other |
| `create(key, data)` | Writes an object only where there is none, and raises `ObjectExistsError` otherwise. Of several calls for one key at the same time, one succeeds |
| `get(key)`, `get_file(key, file)` | Reads an object. `get_file(key, file, arrived)` calls `arrived` while the bytes come, each time with how many have come since its last call: a caller can count them, and see when a read stands still. An error that `arrived` raises ends the read |
| `rename(source, destination)` | Moves an object and replaces the one at the destination |
| `delete(key)` | Removes an object. The key can be written and created again afterwards |
| `link(key, expires_in)` | Gives an address that serves this one object |
| `list(prefix)` | Lists the objects whose keys start with the prefix, in key order, each with its size and the time it was written |

A write is all or nothing: a reader gets the object as it was or as it is now. A key that has no object raises `ObjectNotFoundError`, and a string that is not a key raises `InvalidKeyError`.

`LocalFolderStorage(folder)` in `berd.core.local_storage` keeps every object as a file under one folder. Its links are `file://` addresses and do not expire. `berd` uses it unless [the setting](#which-storage-a-command-uses) names another storage.

### Azure Blob

`AzureBlobStorage` in `berd.core.azure_storage` keeps every object as a blob in one container of an Azure storage account.

```python
storage = AzureBlobStorage("https://<account>.blob.core.windows.net/<container>")
```

- **Install.** The Azure packages are not part of a plain install. They come with the extra `azure`: install `berd[azure]` in place of `berd`, from a checkout with `uv tool install '.[azure]'` in place of `uv tool install .`. Without the extra the module still imports, and making an `AzureBlobStorage`, also by unpickling one, raises `AzurePackagesMissingError`, whose message names the extra and that line.
- **Signing in.** The storage signs in as the identity the Azure SDK finds on the machine, in the order of its `DefaultAzureCredential`: a service principal in `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET`, a managed identity, or the account of `az login`. It signs in when it is first used. The identity needs the role Storage Blob Data Contributor on the container, and to make links also Storage Blob Delegator on the storage account.
- **No account key.** Nothing above uses the key of the storage account, so the account can have its keys turned off. `AzureBlobStorage(container_url, account_key)` signs in with an account key instead. That is how the tests reach the storage emulator. An account key opens every container of the account and does not expire, so it does not belong on a local machine.
- **Links.** A link is the address of the blob with a permission (a shared access signature) to read that one blob until the lifetime is over. It cannot write, delete or list, and a link to an `https://` address works over https only. Signed in as an identity, the storage asks Azure for a key that is valid as long as the link and signs the permission with it (a user delegation key). The longest lifetime is 24 hours; a longer one raises `ValueError`.
- **The container must exist.** The storage creates no container. A container that is missing shows as the SDK's `ResourceNotFoundError`, not as a missing object.
- **`rename` copies, then deletes.** Azure copies the object inside the storage account and replaces the destination in one step; then the storage deletes the source. In between, both keys hold the object, and two renames of one object at the same time can both succeed. Where only one of two may win, use `create`. An object above 5,000 MiB cannot be renamed.
- **Kind of file.** A blob is stored with the content type of its extension, so the link to an `.mp4` plays in a browser instead of downloading.
- **Other processes.** A storage is its address and, if given, the account key, and nothing else. It can be pickled and handed to another process, which signs in for itself.
- **Errors.** What Azure refuses, and a network that fails, arrive as the exceptions of `azure.core.exceptions`.

### Modal Volume

`ModalVolumeStorage` in `berd.core.modal_storage` keeps every object as a file in one [Volume](https://modal.com/docs/guide/volumes) of a Modal workspace. The setting `modal://<name>` picks it:

```bash
export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
berd snapshot --storage modal://renders
BERD_STORAGE=modal://renders berd submit <snapshot id>
```

A job whose storage is a Modal Volume renders on Modal as well: see [the Modal backend](#the-modal-backend). Without the setting, a machine that has a Modal token uses the Volume named `berd`, and a machine without one uses the folder and renders on itself: see [Where a job renders](README.md#where-a-job-renders). `berd video` gives a link to the video of such a job; see [Links](#links-to-objects-in-a-modal-volume).

- **The name** is that of the Volume: 1 to 64 letters, digits, dots, dashes and underscores. Anything else is refused when the storage is made.
- **Token.** Every call goes through the Modal client, which signs in with `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or with the token in Modal's config. `MODAL_ENVIRONMENT` picks another environment of the workspace than its default. Inside a Modal container the client signs in as the container, with no token in the environment.
- **The first write makes the Volume**, as a Volume of version 2. Reading from a Volume that does not exist finds no object and makes nothing. A Volume of version 1 is refused for writing: it allows about five writers at once and 500,000 files.
- **`create` is decided by a Dict.** A Volume cannot write a file only where there is none: of several writers at the same moment, several succeed. So a Modal Dict with the name of the Volume takes each created key with a write that only one caller wins, and keeps the data. The winner then writes the file. `get` and `get_file` read the file, and where there is none yet, what the Dict keeps, so an object is there for every reader from the moment `create` is decided, also when its creator stops before the file is written. The first `create` makes the Dict.
- **What the Dict costs.** A created object is held twice, and Modal keeps a Dict entry for 7 days after its last read or write, so `create` is for small objects such as the claim of a job. `list` shows a created object once its file is written. `rename` takes the key out of the Dict, and the key can then be created again. `delete` removes the file and takes the key out of the Dict. An object that was created and is deleted in the Volume by other means stays readable until its entry expires.
- **`rename` copies, then removes.** In between, both keys hold the object, and two renames of one object at the same time can both succeed. Where only one of two may win, use `create`.
- **Links come from the Modal app.** Modal has no address that serves one file of a Volume, so a function of [the Modal app](#the-modal-app) serves them, and `berd deploy` has to have run once in the workspace. `link` finds the address of that function by the name of the app. Without the app it raises `NoLinkError`, an `OSError` that says to deploy. See [Links](#links-to-objects-in-a-modal-volume).
- **A key cannot be both an object and the start of other keys**, as in a folder. Writing one raises `ModalStorageError`.
- **Other processes.** A storage is the name of its Volume and nothing else. It can be pickled and handed to another process or to a Modal function, which signs in for itself. The key that signs its links is not part of it.
- **Errors.** `ModalStorageError` is an `OSError`, so `berd` and `berd-worker` print it as one line: a token that is missing or refused, a name that is not one, a Volume of version 1. Whatever else Modal refuses, and a network that fails, arrive as the exceptions of `modal.exception`; `berd` prints those as one line too, with what Modal said.
- **Every request waits for Modal a bounded time.** The Modal client sets no limit on a request, so the storage gives each of its requests 60 seconds: a lookup of the Volume, a listing, a copy, a removal, a read or a write of the Dict, the address of the links. A read or a write of an object takes as long as its bytes keep moving, and fails 60 seconds after the last of them moved. An upload gets one second more for each whole MiB of the object: Modal reads a file once before its first byte goes up, and counts a byte when it is handed to the connection, not when it has arrived. What gets no answer raises `NoAnswerError`, a `ModalStorageError`: `berd status: Modal did not answer within 60 seconds when 'jobs/5c07d2e9a1b4/job.json' was read from the Volume berd. Try again.` Nothing is left half done by it: a write of an object is all or nothing, `create` is decided by the Dict before the file is written, and a `rename` that stopped between its copy and its removal is completed by the same `rename` again, and so is a `delete` that stopped halfway. The request that got no answer goes on in a thread of its own, which ends with the command; in `berd mcp`, which lives on, a write that Modal takes late still arrives. An operation that its caller runs under a limit already, as `submit` of [the Modal backend](#the-modal-backend) does, is left to that limit. Not bounded: `pieces`, `size` and `opens`, which only the function that serves the links calls, and the commit and the reload of a mounted Volume in a container.
- **A read that its caller ends, ends at once.** When the `arrived` of `get_file` raises, the read ends with that error, and no block of the file is asked for again.
  - **The Modal client (1.6.4) does otherwise with an error that is an `Exception`.** It tries each block of a file five times before it passes the error on, with 1.5 s of pauses between the tries, and reads the block again each time as far as it had come. What is no `Exception` it passes on at once.
  - **So the storage hands the client the error inside `EndedByItsCaller`,** which is no `Exception`, and raises the error itself when the read has ended. The caller gets the error it raised.
  - **Shown with the client itself,** in `tests/test_modal_client_read.py`. There a server on the machine stands in for Modal's servers: the Modal client asks it for the files of a Volume and for the addresses of the blocks of a file, and reads the blocks from it over HTTP, so what the client does with a read is its own code. Without `EndedByItsCaller` a read that was stopped asked for its block five times and took 1.5 s there, and a fetch that ended early 2.5 s. With it each block is asked for once, and the fetch ends after 0.2 s.
  - **On Modal, on 30 Nov 2026, one run each:** the test of such a read took 2.90 s before this and 0.75 s with it, which is what the test beside it takes to read an object of that size to its end. A real fetch ended 3.9 s after Ctrl-C before, and 0.27 s after it with this.
  - **Those tests name parts of the client that are not its public interface:** `Volume._new_hydrated`, `BLOCK_SIZE` and the messages of `modal_proto`. A new version of the client may need them changed, and they then tell whether that client still tries a block again.
- **An upload that stands still is sent a second time, once.** When no byte of an upload has moved for 10 seconds, plus the second for each whole MiB, the storage starts the same upload again beside it, through a new client that signs in with the token of this machine. The one that comes back first ends the write. If neither does, the 60 seconds and their line apply as before, counted from the last byte that moved in either.
  - **Why.** On 27 Nov 2026, 6 of about 1,500 uploads of small objects got no answer, in bursts: 3 of 122 within seven minutes, none of about 600 in the quarter of an hour before. In the three that were looked at, the silent request was the one that sends the bytes of a block to the address Modal hands out for it. It stayed silent for over two minutes, and the Modal client (1.6.4) gives that request no time limit. Other requests through the same client were answered at once, the next upload through that client was silent again, and the same upload through a new client came back in 0.5 to 0.7 seconds each time.
  - **Which one wins, and why that is safe.** Both tries carry the same bytes to the same key, and a write is all or nothing, so whichever comes back first leaves the object as it should be. The other is stopped the next time it reports that bytes moved, before it commits; if Modal answers it only later, it stores nothing. A second try that fails does not end a first one that is only slow, and a first try that moves again stops the second.
  - **What is not sent twice.** Modal takes each block of 8 MiB once: an upload first names its blocks, and only those Modal does not have are sent. So a second try sends what the first had not finished.
  - **A slow line.** Modal reports bytes in steps of 256 kB, so on a line slower than about 26 kB/s an upload looks still for 10 seconds and gets a second try it did not need. What is not stored yet then goes up twice until the first try reports its next step, which stops the second. The upload still ends, and no third try follows.
  - **In a Modal container**, which has no token, the second try goes through the client the container has. The process of a job and its workers write on the mounted Volume and do not upload.
- **Where the data is.** Modal keeps Volumes and Dicts in the United States.

**In a Modal container that has the Volume mounted**, `MountedVolumeStorage` is the same storage on the folder the Volume is mounted at. It reads and writes files where `ModalVolumeStorage` makes a request for each. Measured inside a container with one core, with files of 200 kB:

| | On the mount | Through the SDK |
| --- | --- | --- |
| Store a frame: `put`, then `rename` | 0.9 s | 1.8 s |
| Read 48 frames | 0.02 s | 26 to 32 s |
| `list` of 48 frames | 0.2 s, the reload | 0.16 s |

- **A container works on its own view of the Volume.** What it writes reaches the others when it commits, and what the others wrote reaches it when it reloads. A reload took 0.2 s.
- **Every write commits before it returns.** So an object is there for every other reader, also one outside Modal, as soon as the write has returned.
- **An object appears whole or not at all.** Modal shows the name and the size of a file that a container wrote to readers outside by itself, one to three seconds after the write, and the bytes only once a commit has taken them. In between, a reader outside gets zeros of the full length. That is how `berd status` once read the device record of a job as 146 zero bytes and failed, when a worker's commit was slow. So `put`, `put_file` and `create` write the bytes aside in `.staging`, commit, move the file to its key, and commit again: the object is not under its key before Modal has its bytes, and a file whose bytes Modal has is whole outside from the moment it is moved. An object without bytes is committed once. The second commit took about 0.1 s when it was tried.
- **`put_all` shares the two commits among its objects.** It writes all of them aside, commits, moves each to its key, and commits again. So every object of it is whole outside or not there, as with `put`, and ten objects cost what one costs in commits. Objects without bytes take one commit together. A worker stores its frames with it: the frames that came while it stored the last ones, and with the first frame the device record of the chunk.
- **`list` reloads first.** So does a `get`, a `get_file` or a `rename` of an object the container does not have, and every `create`.
- **An object the container has is read as it was at its last reload.** One that another container replaced or renamed away since then reads as the old one until the next `list`. A worker and the process of a job list the frames before they read them, and nothing replaces the snapshot or the job.
- **`create` is decided by the same Dict**, so one caller wins, on a mount or outside Modal. An object that only the Dict holds yet is read from there, as by `ModalVolumeStorage`.
- **`link` is the one `ModalVolumeStorage` gives.**
- **Which folder.** `volumes_to_mount(storage)` names the Volume of a `ModalVolumeStorage` and the folder it belongs at, `/mnt/modal-volume-<name>`, in the form Modal's `with_options(volumes=...)` takes. `on_its_mount(storage)` in `berd.core.storage_setting` gives the `MountedVolumeStorage` when that folder is there, and the storage as it is when not.
- **Cost.** A file written on the mount is not billed as network egress. An upload through the SDK from inside a container is.
- **One thread at a time.** What a reload does to a write that another thread of the container has under way was not tried.

**A container that reaches only its mount** uses `MountOnlyStorage`: the folder, and the Volume it was handed as an argument, of which it asks two things, to commit and to reload. A worker that renders a chunk needs no more. Its `delete` removes the file and cannot take the key out of the Dict, so a key that was created stays taken there.

- **Same as above:** every write commits, an object appears whole or not at all, `list` reloads first, and so does a `get`, a `get_file` or a `rename` of an object the container does not have.
- **No Dict.** `create` raises `ModalStorageError` and `link` raises `NoLinkError`: both are decided with the Dict of the Volume. An object that only the Dict holds yet is not found.
- **Which Volume.** `volume_to_hand_on(storage)` looks the Volume of a `ModalVolumeStorage` up, so that it can be an argument of a call to a Modal function. `on_its_mount_alone(storage, volume)` in `berd.core.storage_setting` gives the `MountOnlyStorage` where the folder is there and a Volume was handed over, and raises `ModalStorageError` when either is missing. A storage that is not a Modal Volume comes back as it is.
- **An empty folder `.staging`** appears at the top of the Volume, and one in the folder of each job that rendered on Modal: files are written there first and then moved to their keys. A container that is stopped between the two commits of a write leaves its file there, and nothing lists or reads it. What is left in the folder of a job is removed [when the job closes and when it expires](#what-a-worker-reaches). What is left at the top of the Volume is removed by nothing.

#### Links to objects in a Modal Volume

```
https://<workspace>--berd-links.us-east.modal.run/<volume>/<key>?expires=<time>&signature=<signature>
```

That is the address in the default environment of a workspace. In another environment the link starts with `https://<workspace>-<environment>--berd-links.us-east.modal.run`. Nothing in `berd` builds the address: `link` asks Modal for the address of the function, so a link is right in either.

| What a link does | How |
| --- | --- |
| Opens without a Modal login | The function is a public web address of the app. Whoever has the link has the object, until the link expires |
| Stops after its lifetime | `expires` is the time, in seconds since 1970, from which the function answers 410. It is at least the lifetime that was asked for and less than a second more. The longest lifetime is 24 hours; a longer one raises `LinkLifetimeError`, a `ValueError` and an `OSError` |
| Cannot be changed to reach another object, another Volume or a later time | `signature` is an HMAC-SHA256 over the name of the Volume, the key and `expires`. The function works it out again and answers 403 when it differs |
| Only reads | `GET` and `HEAD`. Anything else is answered 405. There is no listing |
| Plays in a browser | The answer carries the content type of the extension (`video/mp4` for the video) and takes a `Range` of bytes, which a browser needs to seek |

- **The signing key** is 32 random bytes, made by the first `link` of a Volume and kept in the Dict of that Volume, under a name that cannot be a storage key. It is in no file, no setting and no link, and it never leaves Modal except to the process that signs. Whoever has the token of the workspace can read it, as they can read every object.
- **Each Volume has its own key**, so a link signed for one Volume opens nothing in another. Deleting the Dict entry `.key-that-signs-links` ends every link of that Volume at once; the next `link` makes a new key. Modal drops a Dict entry 7 days after its last use, which is longer than any link lives.
- **The function finds everything from the address**: the Volume and its Dict by the name in the path. It serves any Volume of the workspace that has a signing key, and it holds no state.
- **A part is read from the start.** Modal's client reads a file from its beginning only, so for a `Range` the function reads up to the first byte asked for and throws that away. Seeking far into a large video is slow.
- **An object that only the Dict holds**, because its creator stopped before the file was written, is served like any other.
- **Time.** The first request after a minute without one starts a container: 3 to 6 s until the first byte when it was tried. A request right after takes 0.5 to 2 s for a small file, most of it the function asking Modal for the signing key and the file. Making a link takes 0.2 to 0.4 s. The container costs nothing once it has left.
- **Modal's log of the app** has one line for each request: the method, the path, which names the Volume and the key, and the status. It leaves out the query, so no signature is logged, and the function writes nothing of its own.

### Which storage a command uses

One setting picks the storage: the `--storage` option of a command, or `BERD_STORAGE`. Without it, a Modal token on the machine picks the Modal Volume `berd`. `berd.core.storage_setting` is the one module that turns the setting into a storage. Nothing else in the package builds a storage, and a test fails when another module does.

| Function | Gives |
| --- | --- |
| `storage_named(setting)` | The storage a setting names. A setting that starts with `modal://` names a [Modal Volume](#modal-volume) by what follows. Every other setting names a folder, and a `~` at its start is the home directory |
| `chosen_storage(setting=None)` | The storage the setting names. Without a setting, the one `BERD_STORAGE` names. Without that, the Modal Volume `berd` where `modal_token_found()` says the Modal client has a token, and else the folder `berd` in the home directory |
| `on_its_mount(storage)` | In a Modal container that has the Volume of a `ModalVolumeStorage` mounted: the [storage on that folder](#modal-volume). A Volume that is not mounted there, and every other storage, comes back as it is |
| `on_its_mount_alone(storage, volume)` | In such a container that was handed the Volume as `volume`: the [storage that reaches only the mount](#modal-volume). A `ModalVolumeStorage` whose Volume is not mounted there, or was not handed over, raises `ModalStorageError`. Every other storage comes back as it is |

- `berd` and the tools of `berd mcp` call `chosen_storage`, the commands with their `--storage` option.
- `berd-worker` has no default. It takes its `--storage` option, or else the variable, to `storage_named`.
- A backend builds no storage. `LocalBackend` works on the one it is given and hands that one to the process of the job.

### The files of a job in a folder

`fetch(storage, job_id, folder, say)` in `berd.job_fetch` is what [`berd fetch`](README.md#the-frames-and-the-video-in-a-folder) calls. It brings the frames and the video of a job into a folder, tells `say` what it does, one line at a time, and returns the line that ends the command.

- **It reaches the files through `Storage` only:** one `get` of `job.json`, one `list` of `jobs/<job id>/`, and a `get_file` for each file. So it works on every storage, and a test runs it against each of them.
- **What it fetches comes from that one listing:** the frames of the job's range that are stored, with their sizes, and the video when it is stored. The state it tells is the one `status_from_keys` gives for the same listing, so the two cannot disagree.
- **A file that is there is one with the name and the size of the listing.** No byte is compared and nothing is hashed: a listing has no checksum.
- **Each file is written aside and then moved.** A folder `.fetching-` and some letters, made inside the destination folder so that the move is a rename, takes the files while they come, and is removed when `fetch` returns or raises. A storage writes straight to the path it is given, and a folder or Azure Blob would otherwise leave half a file under its name when it fails.
- **Four files at once,** `FETCHED_AT_ONCE`, each on a thread of its own.
- **The time limit is the fetch's own, for every storage.** Each `get_file` runs under `within` of `berd.core.time_limit` with `SILENT_SECONDS`, 60, and the `arrived` of `get_file` tells it that bytes moved. For a Modal Volume the storage's own 60 seconds then do not apply: an operation that its caller runs under a limit is [left to that limit](#modal-volume). A read that got no bytes goes on in a thread that ends with the command.
- **A fetch that ends early says so at once, and then stops the files that are coming.** It tells `say` how many files came. No file is moved to its name after that line: one whose last bytes arrive later is dropped with the folder it was written aside in, so the count holds. `arrived` raises for the files that are coming the next time bytes of them arrive, which ends their read. The fetch waits up to 5 seconds, `STOP_SECONDS`, for those reads, removes the folder it wrote aside in, and raises what ended it: what the first file raised, or the `KeyboardInterrupt` of Ctrl-C, for which `berd` prints no traceback.
  - **Why at once.** The line came after the wait before. On Modal the wait was 3.9 s with nothing on the screen, which asks for a second Ctrl-C. A second one lands in the wait and cuts it short: tried by hand against a storage folder whose reads end late, the command ended at once, and the folder it wrote aside in was removed all the same.
- **Tried on Modal on 30 Nov 2026,** by workers with a token, with the code as #236 and #239 left it.
  - **The four tests marked `modal` passed:** `tests/test_job_fetch.py::test_fetch_brings_the_files_of_a_job_from_every_storage[modal]`, and the three `[modal]` tests of `get_file` in `tests/test_storage.py`.
  - **One fetch of a real job.** 124 frames of 56 to 58 MB and the video, 7.07 GB, came from a Volume into an empty folder on a cloud machine in 38.9 s, about 180 MB a second. Each frame had the size the Volume lists for it. A second run fetched nothing, in 1.4 s. The README has [the rest](README.md#the-frames-and-the-video-in-a-folder).
  - **A read that was stopped ended late.** In the test, a read of a small object that `arrived` ends with an error took 2.9 s, where the read to its end took 0.7 s. The fetch that was stopped with Ctrl-C ended 3.9 s after the key, where it ended after 0.2 s on a storage folder. It left 35 whole frames and no folder `.fetching-`, and the same command fetched the rest.
  - **Why, and what changed.** The Modal client tried each block of such a read four more times. [The storage now ends such a read at once](#modal-volume). Seen on Modal since, later that day, in one run each: the six tests marked `modal` of the read and of the fetch passed, `test_get_file_after_one_that_was_ended_brings_the_object_whole[modal]` among them, and the read that is stopped took 0.75 s. A fetch of the same job that Ctrl-C stopped 15 s in ended 0.27 s after the key, by the signal. The line of how many files came, 31 of 125, was on the terminal at the key, and nothing after it. The folder held 31 frames of the sizes the Volume lists and no folder `.fetching-`, and the same command fetched the other 93 frames and the video.
  - **Not seen on Modal:** a file that stands still on a Volume, a job that still renders, a fetch from a machine that is not a cloud machine, a Ctrl-C at another moment than while frames arrive, and a second Ctrl-C.
