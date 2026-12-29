# berd: the guide

Render Blender scenes into videos on [Modal](https://modal.com), driven from an AI client. A job on Modal renders on CPU workers, or on workers with a GPU when it is submitted with [`--gpu`](#a-job-on-a-gpu), which is for a scene that renders with Cycles or EEVEE.

| Who | Reads |
| --- | --- |
| Someone who wants to see `berd` render, with no account and no scene | [Installing](#installing), then [A first render, with the sample](#a-first-render-with-the-sample) |
| An agent on a cloud machine, with a Modal token and no Blender window | [Installing](#installing), then [An agent with only a Modal token](#an-agent-with-only-a-modal-token) |
| A user at a local machine with Blender | [Installing](#installing), then [Setting up a machine](#setting-up-a-machine) |
| Someone who works on `berd` | [DEVELOPMENT.md](DEVELOPMENT.md) |

`DEVELOPMENT.md` and `agent/README.md`, which this guide links to in many places, are files of [the repository of `berd`](https://github.com/strazan/berd). The links open for someone who reads the guide there, and not in the source archive, which holds neither file.

## Installing

`berd` is on [PyPI](https://pypi.org/project/berd/). A machine with macOS or Linux installs it with [uv](https://docs.astral.sh/uv/):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv tool install --python 3.13 berd
```

- **What it does.** The first line installs uv into `~/.local/bin`. The third has uv fetch `berd` and the packages it needs from PyPI and put `berd` and `berd-worker` into `~/.local/bin`, with a Python 3.13 that uv downloads when the machine has none. It needs no checkout of the repository.
- **`--python 3.13` belongs to the line.** `berd` runs on Python 3.13 and on no other. For an install by name, uv without the option takes the newest Python of the machine and does not look at that bound, which pip does, and which uv itself does for an install from source: with Python 3.14 there, uv 0.13.10 put `berd` on 3.14, which no test of `berd` runs on.
- **What the machine needs.** `curl`.
- **`PATH`.** The second line is for the shell that runs the three. uv's installer also writes `~/.local/bin` into the profile of the shell, for the shells that start later. Where a shell reads no profile, the full path `~/.local/bin/berd` works.
- **With Homebrew on macOS,** `brew install strazan/tap/berd` installs the same `berd` with the Python it needs, once the tap `strazan/homebrew-tap` has the formula of this version. Homebrew installs neither Blender nor ffmpeg with it. [`berd setup`](#setting-up-a-machine) finds a Blender, or downloads it on a Mac with Apple silicon. ffmpeg is for a job that renders on this machine alone, and `brew install ffmpeg` brings it; a job on Modal does not use it.
- **With pip,** `pip install berd` in an environment of Python 3.13. pip refuses another Python and says that `berd` requires 3.13.
- **From the repository,** for a commit that is not released: `uv tool install git+https://github.com/strazan/berd`, or `uv tool install .` in a checkout. Installed this way, uv reads the Python bound itself and takes 3.13.

### Updating, and which `berd` is installed

```bash
uv tool upgrade berd
berd --version
berd setup
```

- **`uv tool upgrade berd`** fetches the newest release and puts it in the place of the installed `berd`, on the Python it was installed with. The install line run again does not update: it says that `berd` is already installed.
- **`berd --version`** prints one line of this form, `berd 0.1.1 (source 50ef79ca3ad780cb)`, and exits 0. It starts no Blender and asks Modal nothing.
  - The version is the one of the `berd` package, which `berd mcp` also tells a client as the version of its server.
  - The source is a fingerprint of the code this `berd` was built from, the same one [a deploy stamps the app on Modal with](DEVELOPMENT.md#the-modal-app). Two installs of one release print the same line. An install from the repository can have the version of a release and the source of another commit, so compare the whole line: two machines that print the same line run the same `berd`.
  - It is an option of `berd` itself, so it comes before a command, or without one.
- **`berd setup` after an update** brings what it installed up to date. It says `Updated` for a skill that changed and `Unchanged` for what did not.
- **An install from the repository** is updated by its install line run again: uv fetches the newest commit, builds it and puts it in the place of the installed `berd`. Tried with uv 0.13.10: the install moved to the newer commit, and with nothing new in the repository it changed nothing. In a checkout that was brought to a newer commit, `uv tool install .` did the same.

## A first render, with the sample

`berd demo` renders the sample scene that `berd` brings into a video, on this machine. It needs no account and no scene file, and it asks nothing.

```console
$ berd demo
Snapshot 55a123f39733 is the sample scene of berd, Fold: frames 1 to 48 at 640 by 800, rendered with Cycles.
Job 458ef0a5939d renders frames 1 to 48 at 640 by 800 on this machine.
4 of 48 frames, about 51 s left
8 of 48 frames, about 47 s left
…
43 of 48 frames, about 11 s left
48 of 48 frames, making the video
Job 458ef0a5939d is done: 48 frames in 57 s. `berd fetch 458ef0a5939d` brings the frames and the video into a folder, and `berd video 458ef0a5939d` prints a link to the video again.
file:///home/ada/berd/jobs/458ef0a5939d/video/render.mp4
```

- **Without an install,** with [uv](https://docs.astral.sh/uv/) on the machine: `uvx --python 3.13 berd demo`.
- **The sample** is Fold: a sheet of pleated paper that turns once, 48 frames of 640 by 800 at 24 frames a second, rendered with Cycles on the processor. It is in the package as a snapshot of 233 kB, and was made for `berd`.
- **It renders with the Blender `berd` is pinned to,** 5.2.5, and fetches it first when the machine does not have it, [as `berd render` does](#a-scene-file-to-a-video-in-one-command): 366 MB for Linux on x86-64, 330 MB for a Mac with Apple silicon. It says `This machine has no Blender 5.2.5, which renders the sample. Fetching it in the background: a download of 366 MB.`, then the lines of [`berd blender install`](#installing-blender), then `Blender 5.2.5 is in place.`, and asks nothing. A Blender 5.2.5 that `BERD_BLENDER` names, or one that is `blender` on `PATH`, is taken in its place; one of another version that `BERD_BLENDER` names is refused, and one on `PATH` is passed over. A fetch that fails ends the command before anything is stored, with `Blender 5.2.5 did not get in place, so nothing renders the sample.` and the lines of the install above it.
- **It needs no ffmpeg.** The same Blender makes the video. A job that `berd submit` or `berd render` starts on this machine still encodes with ffmpeg.
- **It renders on this machine, also on one with a Modal token.** Its files go to the folder `BERD_STORAGE` names, and to `~/berd` when that names none or a Modal Volume. Nothing goes to Modal, and nothing costs. [`berd demo --cloud`](#the-sample-on-modal) renders it on Modal.
- **What it prints is what [`berd render`](#a-scene-file-to-a-video-in-one-command) prints for a scene file,** and it waits and ends as that command does. The snapshot, the job and how far the job is go to stderr. The last line is the link to the video, and it is all that goes to stdout. Ctrl-C stops the job. A job that fails has no video: the command then ends with `berd demo: Job 458ef0a5939d has no video:` and what the job said, and exits 1.
- **The job is a job like every other.** `berd status`, `berd preview`, `berd video` and `berd fetch` take its id. On a machine with a Modal token they look in the Modal Volume unless they are told the folder: `berd fetch <job id> --storage ~/berd`.
- **How long it takes.** 57 seconds on a cloud machine with 8 cores, on 28 December 2026, with Blender in place; the first frame was stored after 2 seconds. On a local machine it is not measured.
- **For a scene of your own,** `berd render FILE` is the same in one command.

### The sample on Modal

```bash
berd demo --cloud
berd demo --cloud --gpu
```

With `--cloud` the same sample renders on Modal, in the workspace of the Modal token of the machine, which Modal bills.

```console
$ berd demo --cloud
This machine has no Modal token, and --cloud renders the sample on Modal. Signing in to Modal in the browser: the render goes on once that is done.
…what Modal's own sign-in shows…
Signed in to Modal.
Snapshot 55a123f39733 is the sample scene of berd, Fold: frames 1 to 48 at 640 by 800, rendered with Cycles.
Deploying the app berd to Modal before the job is submitted. The first deploy to a workspace takes about a minute.
Job 81576b65a29b renders frames 1 to 48 at 640 by 800 on Modal, on up to 4 workers without a GPU. It is stopped before it costs more than $1.00.
…
```

- **No Blender is fetched, and none of this machine is used.** The sample goes to Modal as the snapshot it is, and the workers there have their Blender.
- **On a machine with no Modal token it signs in first,** as [`berd render --gpu`](#a-scene-file-to-a-video-in-one-command) does, with Modal's own sign-in in the browser, and then goes on. It signs in only at a terminal. Where there is none, it starts no sign-in, stores nothing and exits 1 with one line: ``No Modal token was found: … This command needs one, because --cloud renders the sample on Modal. At a terminal, `berd demo` signs in to Modal with the browser by itself. Where there is no terminal, set MODAL_TOKEN_ID and MODAL_TOKEN_SECRET. Without --cloud and without --gpu, the sample renders on this machine, with no token.`` A machine that has a token is asked nothing.
- **It renders on workers without a GPU, unless `--gpu` is given.** `--gpu` takes the cards as [`berd submit --gpu`](#a-job-on-a-gpu) does: none for the RTX PRO 6000, or `--gpu A10`, or several in order, `--gpu RTX-PRO-6000,A10`. `--gpu` alone renders on Modal too, without `--cloud`. Workers without a GPU are the default because Modal gives a workspace a GPU only once it has a payment method: on 25 November 2026 a workspace without one ran functions without a GPU and was refused every card. What such a workspace is told by a job of `berd` is not tried.
- **Its files go to the Modal Volume `BERD_STORAGE` names,** and to the Volume `berd` when that names none or a folder.
- **The limits are those of every job on Modal:** 4 workers, or `BERD_MAX_WORKERS`, and a cost limit of 1 US dollar, or `BERD_MAX_COST`. The first job in a workspace [deploys the app](#an-agent-with-only-a-modal-token) first.
- **The last line is the link to the video on Modal,** an address that lasts an hour; `berd video <job id>` gives a new one.
- **Not run on Modal.** On 28 December 2026 the command ran with stand-ins for Modal and for its sign-in, and for real on a cloud machine without a network and without a terminal, where it ended with the line above. How long the sample takes on Modal, and what it costs there, is not measured.

## An agent with only a Modal token

The way from a bare cloud machine to a video, for an agent that was given a Modal token in `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`. It needs no Blender on the machine, no screen and no browser, and no command asks anything at the terminal. What runs on Modal is billed to the workspace of the token.

1. **Install `berd`** with the three lines of [Installing](#installing).

2. **Set the machine up, with the token.**

   ```bash
   export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
   berd setup --store-token
   ```

   It stores the token in Modal's config in the home folder, where `berd` in every shell and `berd mcp` in every AI client find it, registers the MCP server with the AI clients, and installs the skills. On a machine with no display it downloads no Blender, because nothing there starts one: see [A machine that only uses Modal](#a-machine-that-only-uses-modal). Its last line says what brings one, for a scene file that is rendered as it is. It ends with a line for each part and exits 0 when nothing is missing. Make this the first setup call on the machine, with the token in the two variables, and not a `berd setup` without it first: one run then sets up every part. [An agent with a Modal token](#an-agent-with-a-modal-token) has the details.

3. **Deploy the app that renders, once for a Modal workspace.**

   ```bash
   berd deploy
   ```

   The first deploy to a workspace builds the images on Modal and takes about a minute. Where the workspace has the images already, a first deploy is short: into a new environment of such a workspace it took 2.3 seconds on 27 November 2026, and the deploy after it 1.9. The app belongs to one environment of the workspace, so a workspace with several needs the deploy in each one that renders. Do it before the first job: a submit deploys the app by itself when it is missing, but through the tool `submit_render` a first deploy that builds the images can take longer than an AI client waits for a tool, and the call may then still start a job whose id the agent never sees. [The render-flow skill](agent/README.md#render-flow) tells an agent that has a shell the same, in its step that submits. See [the Modal app](DEVELOPMENT.md#the-modal-app).

4. **Have the tools, or use the commands.** An AI client starts its MCP servers when it starts itself.
   - **A client that starts after step 2** has the server `berd` and its ten tools. So for an agent that is to have the tools, steps 1 to 3 belong in what builds its machine, before its client starts. `berd setup` registers the server with Cursor, Claude Desktop and Claude Code. Any other client takes it as a server on stdio: the command is the full path of `berd`, and its one argument is `mcp`.
   - **A client that was running already**, such as an agent that did steps 1 to 3 itself, gets the tools only when it starts its servers again. Until then it has the commands in its shell, which do everything the tools do.

5. **From nothing to a video.** Each row is one step, with the tool or with the command.

   | Step | Tool | Command |
   | --- | --- | --- |
   | Start a Blender on Modal, here with a scene file | `start_workstation`, with `scene` | `berd up --scene FILE` |
   | See the scene, change it | `look`, `run_python` | `berd look`, `berd python -c CODE` |
   | Save a snapshot of the scene | `save_snapshot` | `berd snapshot` |
   | Stop the workstation, when the scene is finished: a job does not need it | `stop_workstation` | `berd down` |
   | Start the job, of the whole scene: with a GPU when the scene renders with Cycles or EEVEE | `submit_render`, with `gpu` for Cycles and EEVEE | `berd submit <snapshot id>`, with `--gpu` for Cycles and EEVEE |
   | Follow the job until it has ended, which is `state` `done` when it went well. Its estimate, `estimated_cost`, is there after its first frames | `job_status`, with `wait_seconds` 30 | `berd status <job id> --wait 30` |
   | Only for a job that was stopped at its estimate or at its cost limit: start a short job of the same snapshot, and follow that | `submit_render`, with `frames` and `resolution` | `berd submit <snapshot id> --frames 1-24 --resolution 50%` |
   | Look at a frame | `fetch_preview_frame` | `berd preview <job id>` |
   | Get the link to the video | `fetch_video` | `berd video <job id>` |

   - **A scene that renders with Cycles or EEVEE gets a GPU.** `engine` in the answer of the snapshot says which engine renders the scene. For `CYCLES` and `BLENDER_EEVEE`, submit with `gpu`, `berd submit <snapshot id> --gpu`: the job then renders on workers with an RTX PRO 6000. Measured on Modal on 27 November 2026, a frame at 1920 by 1080:
     - **Cycles,** 256 samples: 2.7 seconds on a GPU worker, 124 seconds on a CPU worker of 8 cores. A job of 48 such frames on four GPU workers took 100 seconds from the submit to the link of the video and cost $0.21.
     - **EEVEE,** the scene Blender starts with, 64 samples: 0.2 to 0.3 seconds on a GPU worker, 6.3 seconds on a CPU worker. A job of 48 such frames on two GPU workers had them all stored 28 seconds after its first worker began. A scene with more in it is not measured. Such a job wants few workers: see [how many](#a-job-on-a-gpu).
     - **Workbench** is submitted without it and renders on CPU workers: it is not measured on a GPU, and the submit refuses it one.

     See [a job on a GPU](#a-job-on-a-gpu).
   - **A long scene is submitted whole.** A job on Modal is stopped when it has cost $1, unless its limit is set to another amount. It need not be made short beforehand: from its first three frames the job works out what the whole scene costs, `estimated_cost` in its status, and when that is above the limit it stops itself there, for the cost of those frames. A scene so heavy that the limit would be gone before each of four workers had three frames gets them from one: when a quarter of the limit is spent and no frame is stored, the job goes on with one worker until it has its estimate. With more than four workers that share is larger, 81% for fifty, so that many workers are not stopped before a first frame can come. With $1 and an RTX PRO 6000 that reaches a frame of about 220 seconds, where it was 70; worked out, not measured on Modal. A light scene keeps all its workers all the time. The scene Blender starts with has 250 frames at 1920 by 1080 and renders with EEVEE. Measured on Modal on 27 November 2026, on one CPU worker: it rendered at 6.3 seconds a frame, and the estimate of its job for the whole scene was 40 minutes of a worker and $0.72, which on the four workers a job has is about 10 minutes and $0.68. So for a scene as simple as a new one, at 1920 by 1080 with EEVEE, each frame is about 10 seconds of a worker and $0.003, the starts of Blender counted in, and four workers take a quarter of the time. A scene with more in it takes longer for each frame. Those are CPU workers: with a GPU a frame of that scene drew in 0.2 to 0.3 seconds, and what its whole job then takes and costs is not measured yet.
   - **A job that was stopped at its estimate** is `failed`, and its `last_error` says what the whole job costs and that this is above its cost limit. [The render-flow skill](agent/README.md#render-flow) has an agent do this then:
     - **Offer the two ways on:** a higher limit, which is the user's decision, or a short job first, 24 frames at half the size. An agent with nobody to ask renders the short job, and says so.
     - **The short job is a job of the same snapshot,** with [its frames](#the-frames-of-a-job) and [its resolution](#the-resolution-of-a-job) named: `submit_render` with `frames` "1-24" and `resolution` "50%", or `berd submit <snapshot id> --frames 1-24 --resolution 50%`. That is the first 24 frames of a scene that starts at frame 1, at half its width and half its height. For another first frame the frames are `frame_start` to `frame_start` plus 23 of what the snapshot printed, and a scene of 24 frames or fewer is rendered whole, with `frames` left out. Nothing in the scene is changed, no second snapshot is saved, and nothing is packed or uploaded again. The snapshot is still the whole scene, for a job with a higher limit.
     - **The short job needs no workstation.** It renders from the snapshot, as every job does.
     - **When the short job is done,** `seconds_running` and `estimated_cost` in its status say how long it ran and about what it cost.
     - **What the short job is for:** seeing the picture, and that the scene renders through to a video. It is not a price of the whole job by multiplication: most of what a short job costs is the start of its workers and of Blender. Measured on Modal on 30 November 2026, on CPU workers: a short job of $0.035 came before a whole job of five times its frames at four times its pixels, which cost $0.20 and not $0.69. The price of the whole job is the one `last_error` of the stopped job names, which was $0.21 there.
     - **A job that reached its cost limit gets the same two ways on.** Its `last_error` says `The job reached its cost limit of …`: it was stopped by what it had cost, not by its estimate. A job of few frames ends this way, and one whose limit is gone before its first frames are stored, and one whose estimate was under the limit and proved too low. Its `frames_done` says how far the money went. Seen on Modal the same day, a job of 12 frames on four CPU workers: with limits of $0.02, $0.025 and $0.03 it reached them with 0, 2 and 6 frames stored and no estimate, and with $0.035 its estimate was $0.0342 and it reached the limit at 10 of 12 frames.
   - **The workstation is stopped once the snapshot is saved, when the scene is finished.** A job renders from its snapshot, which is in the storage, so a workstation that stays up while the job renders only costs money. Stop it when the snapshot that is to render is there, before the submit.
     - **While the scene is still worked on, the workstation stays.** What was changed in it with `run_python`, or built there with no file, is in the snapshot only, and nothing opens a snapshot in a workstation. A stop gives that up, and with it a look at the scene while the job renders and a change to it after a frame of the job was seen.
     - **`berd up --scene FILE`, or `start_workstation` with `scene`, brings a workstation back,** with the scene file as it is on this machine. What was changed in the stopped workstation is not in the file, so it is changed again, and a scene that was built with no file is built again.
   - Without a scene file, `start_workstation` and `berd up` show the scene Blender starts with, and `run_python` builds a scene from there.
   - **The frames and the video as files** are one command further, which has no tool: `berd fetch <job id> <folder>` brings them into a folder on the machine it runs on. See [the frames and the video in a folder](#the-frames-and-the-video-in-a-folder).
   - **A scene file that is rendered as it is needs no workstation.** `berd snapshot --scene FILE`, or `save_snapshot` with `scene`, saves the snapshot from the file on this machine, with no window and for no money on Modal. It stands in for the first four rows of the table: there is no workstation to stop. It needs a Blender on the machine, which the setup of step 2 did not download: `berd blender install` first, 366 MB for Linux. The last line of that setup says so. A workstation is for seeing the scene or changing it. See [A snapshot of a scene file](#a-snapshot-of-a-scene-file).
   - [The render-flow skill](agent/README.md#render-flow), which step 2 installed, says for each step what to read in the answer, what to tell the user and what to do when it fails.
   - The steps in detail: [Workstation on Modal](#workstation-on-modal), [Rendering a scene](#rendering-a-scene) and [As MCP tools](#as-mcp-tools).

6. **What it costs.**
   - A workstation costs $0.38 an hour at rest and $2.65 with every core busy; [with a GPU](#a-workstation-with-a-gpu) about $3.52 and $4.27. It ends by itself when nothing has used it for 10 minutes, and 8 hours after its start at the latest.
   - A job is stopped when it has cost $1, unless [its limit](DEVELOPMENT.md#limits-of-a-job) is set to another amount. A worker with a GPU counts at about three times a worker without one for each second, $0.0010 against $0.0003, and renders a frame of Cycles or EEVEE far faster.
   - The limit is a ceiling, so it counts what it cannot see as the most that was measured: each worker holds 15 seconds of it for the time Modal bills its container outside its chunks, and 30 where the job cannot stop the container itself. That is $0.005 for a worker and $0.015 for one with a GPU, so the four workers of a job hold $0.02 of the limit, or $0.061 with the GPU. A limit below that is refused before a worker starts.
   - The deployed app costs about a cent a day when nothing renders.
   - **Measured on Modal, on 27 November 2026,** from a shell on a new machine, with a small scene file that renders with Cycles: the commands of step 5 took 63 seconds from `berd up` to the link of the video. The job was the short one, 24 frames at 160 by 90, on CPU workers. It was done 28 seconds after its submit, and its `estimated_cost` was $0.01.
   - **Measured the same day with a GPU:** 48 frames at 1920 by 1080 with Cycles, 256 samples, on four GPU workers. 100 seconds from the submit to the link of the video; `estimated_cost` $0.21, and Modal billed $0.21. That job was started before `--gpu` existed, through the setting the option now sets.

## Setting up a machine

One command sets a machine up for `berd`, once after `berd` is [installed](#installing):

```bash
berd setup
```

```text
Signing in to Modal in the browser
Using the Modal token from Modal's config /Users/alice/.modal.toml
Installing Blender 5.2.5
Installed Blender 5.2.5: /Users/alice/.local/share/berd/blender/blender-5.2.5-macos-arm64/Blender.app/Contents/MacOS/Blender
Installed /Users/alice/Library/Application Support/Blender/5.2/extensions/user_default/berd
Backed up /Users/alice/.cursor/mcp.json as /Users/alice/.cursor/mcp.json.before-berd-20261127-151203-482911
Wrote /Users/alice/.cursor/mcp.json
Wrote /Users/alice/Library/Application Support/Claude/claude_desktop_config.json
Skipped Claude Code: no claude on PATH
Wrote /Users/alice/.cursor/skills/fast-preview/SKILL.md
...

ok         Modal           token from Modal's config /Users/alice/.modal.toml, accepted by Modal.
ok         Blender         5.2.5, /Users/alice/.local/share/berd/blender/blender-5.2.5-macos-arm64/Blender.app/Contents/MacOS/Blender
ok         Blender add-on  enabled, in /Users/alice/Library/Application Support/Blender/5.2/extensions/user_default/berd
ok         MCP server      /opt/homebrew/bin/berd mcp answers with 10 tools
ok         Cursor          berd in /Users/alice/.cursor/mcp.json
ok         Claude Desktop  berd in /Users/alice/Library/Application Support/Claude/claude_desktop_config.json
skipped    Claude Code     no claude on PATH. Once it is there: berd setup
ok         Skills          for Cursor. Claude Desktop takes them as an upload: the zip files in /Users/alice/berd-skills, under Customize, Skills
ok         ffmpeg          /opt/homebrew/bin/ffmpeg, for a render on this machine

Open Blender (open /Users/alice/.local/share/berd/blender/blender-5.2.5-macos-arm64/Blender.app) and start Cursor and Claude Desktop again. The AI client then sees and renders the scene that is open.
```

It does five things, each with a command that already exists, and goes on with the next when one fails:

| Part | What `berd setup` does | The same by hand |
| --- | --- | --- |
| Modal | Looks for a Modal token, and says where it found it: in the environment (`MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`) or in Modal's config (`~/.modal.toml`). It asks Modal whether it accepts the token, a request that starts nothing and costs nothing. Without a token, and with someone at a terminal, it starts Modal's own sign-in, which opens the browser and stores the token in Modal's config | `berd setup` in a terminal. The sign-in it starts is Modal's `modal token new`. The install puts no `modal` on `PATH`, so alone that is `"$(uv tool dir)/berd/bin/modal" token new` |
| Blender | Takes the first Blender of the pinned version among: the one `BERD_BLENDER` names, the one `berd blender install` installed, on a Mac `Blender.app` under `/Applications` and `~/Applications`, and `blender` on `PATH`. When there is none, it [installs the pinned one](#installing-blender). A Blender of another version is passed over and said so, because a job renders with the version that saved its snapshot. [A machine that only uses Modal](#a-machine-that-only-uses-modal) gets none | `berd blender install` |
| Blender add-on | Puts [the add-on of `berd`](#the-add-on-of-berd) into that Blender | `berd blender addon` |
| AI clients | Registers the MCP server `berd`, which is `berd mcp`, with Cursor (`~/.cursor/mcp.json`), with Claude Desktop (`claude_desktop_config.json`), and with Claude Code through `claude mcp` when `claude` is on `PATH` | [Connecting an AI client](agent/README.md#connecting-an-ai-client) |
| Skills | Installs [the rule and the skills](agent/README.md#installing-the-rule-and-the-skills) | `berd skills` |

- **The check at the end** has a line for each part: `ok`, `missing`, `unchecked` or `skipped`, and for what is missing the command that fixes it. For the line `MCP server`, the command starts the server it registered, the way a client starts it, and counts its tools. `unchecked` is a token that Modal could not be asked about, for example without a network. `skipped` is a part this machine does not need: Claude Code where it is not installed, ffmpeg and what Blender draws with, which only a render on this machine uses, and Blender on [a machine that only uses Modal](#a-machine-that-only-uses-modal).
- **On Linux the check has one more line, `EEVEE`.** EEVEE and Workbench draw their frames with the graphics libraries of the system; Cycles does not. A Blender that starts and tells its version can still lack them: without a display it needs `libegl1`, and without it a job of such a scene on this machine fails in its first frame. Blender's default scene renders with EEVEE. So the check starts Blender in the background, with the handful of variables an AI client passes on to its server and so without a display, and has it ask for something to draw with:

  ```text
  ok         EEVEE           Blender draws in the background, for a render with EEVEE or Workbench on this machine
  skipped    EEVEE           Blender in the background got nothing to draw with: Couldn't open libEGL.so.1: libEGL.so.1: cannot open shared object file: No such file or directory. Only a render with EEVEE or Workbench on this machine needs it. On Debian and Ubuntu, as root: apt-get install --yes --no-install-recommends libegl1 libgl1 libice6 libsm6 libx11-6 libxext6 libxfixes3 libxi6 libxkbcommon0 libxrender1. Then: berd setup
  ```

  It is `skipped` and not `missing`, as for ffmpeg: a machine that renders on Modal does not need it, since the image of the workers has the libraries. A client that passes its display on to the server draws through that; `berd submit` asks again, in the environment the job runs in.
- **A client that is not on the machine.** The entries for Cursor and Claude Desktop are written on every machine, so a client that is installed later finds its server. Where setup finds no such client, the line says so after the entry: `ok  Cursor  berd in /home/agent/.cursor/mcp.json. No Cursor was found on this machine: the entry is for one that is installed later.` Cursor is found by `cursor` or `cursor-agent` on `PATH`, by its settings folder (`~/Library/Application Support/Cursor` on a Mac, `~/.config/Cursor` on Linux), or on a Mac by `Cursor.app` under `/Applications` and `~/Applications`. Claude Desktop is found by `Claude.app` in those two folders, or by anything in the folder of its configuration that is not that configuration or a copy of it, since the app keeps its own files there. The line `Skills` follows the same rule for the zip files: with a Claude Desktop on the machine it says to upload them, and without one `No Claude Desktop was found on this machine: the zip files in /home/agent/berd-skills are for one that is installed later.`
- **The last lines** say what to do next. When a part is missing, the first names it: `Not set up yet: Modal. Its line above says what to do.` Then comes the step that follows, also when a part is missing: on a machine with a display to open Blender and start the AI client again, and on [a machine with no display](#a-workstation-from-the-tools) what the tool `start_workstation` is for, and which commands do the same from a shell: `berd up`, `berd look` and `berd python`. A machine with no display gets one more line, on [how a scene file gets to a job there](#setting-up-a-machine). Only a machine that has a display and no Blender of the pinned version gets no such step.
- **The last line names the AI clients that were found, and no other.** It says to start those again: `start Cursor again`, `start Cursor and Claude Desktop again`, `start Cursor, Claude Desktop and Claude Code again`. Cursor and Claude Desktop are found as above, Claude Code by `claude` on `PATH`. A client that was found and whose line is `missing` is named all the same; the line before says that it is not set up.
- **With no AI client found, the last line says what works from a shell.** On a machine with a display:

  ```text
  Open Blender (…). No AI client was found on this machine: one that is installed later then sees and renders the scene that is open. In a shell, `berd look`, `berd python`, `berd snapshot` and `berd submit` do the same.
  ```

  On a machine with no display it names the commands of step 5 of [An agent with only a Modal token](#an-agent-with-only-a-modal-token), in their order. Without a Modal token it starts `Once Modal has a token, in a shell,`. A test fails when the line and step 5 name other commands.

  ```text
  This machine has no display, so nobody can open Blender on it, and no AI client was found on it. In a shell, the commands of berd take a scene to a video on Modal, in this order: `berd up`, `berd look`, `berd python`, `berd snapshot`, `berd down`, `berd submit`, `berd status`, `berd preview` and `berd video`. `berd up` starts a Blender on Modal, which costs money while it runs; `berd down` stops it. The guide of berd, GUIDE.md in its source archive, has each step with what it takes, as step 5 of "An agent with only a Modal token". An AI client that is installed later does the same with the tool start_workstation; the render-flow skill says when and how.
  ```
- **A machine with no display is told one thing more: how a scene file gets to a job.** It is the last line, after the one about the Blender on Modal, with an AI client and without:

  ```text
  A scene file that is rendered as it is needs no Blender on Modal: `berd snapshot --scene FILE` saves its snapshot with a Blender of this machine, and `berd submit` with the snapshot id starts its job. The tool save_snapshot takes the file as scene.
  ```

  - **Why.** An agent on such a machine is often handed a `.blend` file to render. [A snapshot of a scene file](#a-snapshot-of-a-scene-file) needs no workstation and costs nothing on Modal, and the line about the workstation alone sent that agent to `berd up`.
  - **Where the setup downloaded no Blender,** on [a machine that only uses Modal](#a-machine-that-only-uses-modal), the line goes on with what brings one and how big the download is: ``This machine has no Blender yet: `berd blender install` brings Blender 5.2.5, a download of 366 MB, and asks nothing.`` The size is the one of the pinned archive, counted as the download counts it.
  - **The setup says it and downloads nothing more.** That machine got no Blender because nothing there starts one unless a scene file comes, and the download is 366 MB, 1.2 GB on disk. The setup asks nothing, so it cannot ask whether a scene file will come. `berd blender install` is one command that asks nothing either, and a snapshot of a scene file needs no setup after it: it takes no add-on.
  - **Where berd pins no Blender for the machine,** such as Linux on ARM, the line names no install: `This machine has no Blender yet: berd pins no Blender build for linux-aarch64. Install Blender 5.2.5 yourself and set BERD_BLENDER to its executable.` The line `Blender` of the check says the same there.
  - **Where the Blender is `missing`,** the line ends `This machine has no Blender yet: the line Blender above says what to do.`
  - **Without a Modal token** the snapshot of a file works all the same, and the line adds where its job then renders: `Without a Modal token the job renders on this machine.` [The storage decides it](#where-a-job-renders).
  - **A machine with a display is told nothing of this:** its last line says to open Blender, as before.
- **On a machine with a display, the last line promises what is set up.** It says to open Blender and start the AI clients it found again, and then what the client does. Seeing the scene needs neither a Modal token nor ffmpeg: a [look](agent/README.md#look), `run_python` and a snapshot work with the open Blender alone. A video needs a place to render, and [the storage decides which](#where-a-job-renders): Modal with a token, this machine without one, and there the job is refused without ffmpeg.

  | Modal | ffmpeg | The line ends |
  | --- | --- | --- |
  | `ok` or `unchecked` | Either | `The AI client then sees and renders the scene that is open.` |
  | `missing` | Found | `The AI client then sees the scene that is open and renders it on this machine. A render on Modal waits for Modal to be set up.` |
  | `missing` | Found, and the line `EEVEE` is `skipped` | `The AI client then sees the scene that is open and renders it on this machine when its render engine is Cycles. A scene that renders with EEVEE or Workbench waits for what the line EEVEE names, and a render on Modal for Modal to be set up.` |
  | `missing` | Not found | `The AI client then sees the scene that is open, as its viewport and as a quick preview render. It renders no video yet: on Modal that waits for Modal to be set up, and on this machine for ffmpeg.` |

  Another part that is missing changes nothing in this line: the line before it names that part. Not told apart: a machine with a token whose storage is set to a folder renders on itself, and is told that it renders also when it has no ffmpeg.
- **Exit code.** 0 when nothing is missing, otherwise 1.
- **It never prints or logs a token, and stores one only when asked.** The sign-in is Modal's program, started with the terminal as it is: what it shows comes from Modal, and Modal writes its own config. Where it can open no browser, it prints the address to open in one. `berd` reads no token out of it, and puts none into the configuration of a client. Only [`--store-token`](#an-agent-with-a-modal-token) stores a token, and it has Modal's own code write it into Modal's config.
- **It asks nothing at the terminal.** With a token on the machine it runs through. Without one it starts the sign-in only when both its input and its output are a terminal, and neither of the two variables is set. An agent, or a script, gets the line `missing` for Modal and everything else set up. An agent that was given a token takes [`--store-token`](#an-agent-with-a-modal-token).
- **With one of the two variables set, it starts no sign-in**, at a terminal or not. Modal's client takes each half of a token by itself, the variable before Modal's config, so the token a sign-in stores would be used together with the one variable, as a token that is neither. The line for Modal is `missing` and names the variable that is set, the one that is not, and the two ways on: set the other one, or unset this one and run `berd setup` in a terminal. A variable that is set and empty counts as set here: a secret that is not defined often arrives that way. Modal's client takes it as that half of the token, so it hides a token in Modal's config, and a sign-in would store one that is hidden at once. Setup starts no sign-in then either, and never calls Modal `ok`: the line names the variable as set and empty, says when it hides the token in Modal's config, and the way on, which is to give it a value or to unset it.
- **A token that is only in the environment** reaches `berd mcp` only in a client that passes its environment on to its servers. The check says so, and names the step that changes it: [`berd setup --store-token`](#an-agent-with-a-modal-token). Cursor's command line client, for one, starts servers with a handful of variables. On a local machine the sign-in stores the token in Modal's config, where every client finds it.
- **The server entry.** `command` is the full path of the `berd` that ran the setup, because an app that is not started from a shell does not search the shell's `PATH`, and `args` is `["mcp"]`. In its `env` block the setup sets two variables and removes them when they are not needed: `BERD_BLENDER`, when the Blender it found is not the one `berd` finds by itself, and `BERD_FFMPEG`, the ffmpeg on `PATH`. Other variables someone put into that block stay.
- **Nothing else in a client's configuration changes.** Other servers and settings stay as they are, and a file whose JSON says the same already is not rewritten. A configuration that is not valid JSON is left alone and named as missing.
- **Every file is backed up before it changes.** The copy lies next to the file as `<name>.before-berd-<date>-<time>`, with the same mode. It is made readable by its owner alone and gets the mode of the file once it is complete, so what a configuration holds is at no moment open to more users than the file is. That includes `~/.claude.json`, which Claude Code itself rewrites when the server is registered. A file that is created has no backup.
- **A second run changes nothing.** Every line then says `Unchanged` or `Found`, no file is written and no backup is made. After [an update of `berd`](#updating-and-which-berd-is-installed), the same command updates the skills, the add-on and the server entry.
- **A server entry of `berd connect` is replaced.** `berd connect` points the entry `berd` at a Blender on another machine; `berd setup` points it at this machine again. The backup holds the other one.
- **Still by hand:** open Blender; start the AI client again, so that it starts the server; and in Claude Desktop, upload the skills, because it reads no folder.

### A machine that only uses Modal

On a cloud machine that an agent works on with a Modal token, nothing starts a Blender: the scene is open in [a workstation](#a-workstation-from-the-tools), the snapshot is made there, and the job renders on Modal. `berd setup` then downloads no Blender, which for Linux is 366 MB and 1.2 GB on disk.

```text
Skipped Blender: this machine has no display and renders on Modal
...
skipped    Blender         not installed: this machine has no display and renders on Modal. For a snapshot of a scene file or a render on this machine: berd blender install, a download of 366 MB
...
A scene file that is rendered as it is needs no Blender on Modal: `berd snapshot --scene FILE` saves its snapshot with a Blender of this machine, and `berd submit` with the snapshot id starts its job. The tool save_snapshot takes the file as scene. This machine has no Blender yet: `berd blender install` brings Blender 5.2.5, a download of 366 MB, and asks nothing.
```

- **Only when all three hold:**
  - The machine has no display: Linux with neither `DISPLAY` nor `WAYLAND_DISPLAY`. A Mac always counts as having one, so a local machine gets its Blender as before.
  - The line for Modal is `ok`, and a server that an AI client starts finds a token. That is a token in Modal's config: one Modal's sign-in stored, or one `berd setup --store-token` stored. A token that is only in the environment of the shell does not count, because a client that does not pass it on has a server that renders on the machine.
  - No storage folder is set: neither `BERD_STORAGE` of the shell nor the one in the `env` block of the entry `berd` of Cursor, Claude Desktop or Claude Code names a folder. A `modal://` storage is no folder. A client configuration that cannot be read counts as one that may name a folder.
- **Every other machine downloads it as before:** one with a display, one without a token, one whose token Modal refused or could not be asked about, and one that keeps its files in a folder.
- **A Blender that is there is used.** One of the pinned version that `BERD_BLENDER` names, that `berd blender install` installed or that is on `PATH` is found, gets the add-on and is named in the check, as on every machine.
- **The token has to be on the machine first.** A `berd setup` without a token downloads Blender, because a machine without a token renders by itself. An agent that was given a token therefore runs [`berd setup --store-token`](#an-agent-with-a-modal-token) as its first setup, with the two variables set.
- **To get a Blender after all:** `berd blender install`, then `berd setup` for its add-on. [A snapshot of a scene file](#a-snapshot-of-a-scene-file) needs that Blender, and not the add-on, so for it the one command is enough. The line `Blender` of the check and [the last line of the setup](#setting-up-a-machine) both name the command and the size of its download.
- **Without a Blender there is no line for the add-on and none for EEVEE** in the check, and the entry of the server names no Blender.

### An agent with a Modal token

An agent, also one on a cloud machine, is given a Modal token in two variables. One command then sets the machine up so that `berd` in a shell and `berd mcp` in an AI client both use that token:

```bash
export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
berd setup --store-token
```

```text
Using the Modal token from the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET)
Stored the Modal token of the environment in /home/agent/.modal.toml
...
ok         Modal           token from the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET), accepted by Modal. Modal's config /home/agent/.modal.toml holds it too, so the MCP servers of every AI client find it.
```

- **Why it is needed.** An AI client starts `berd mcp` itself, with an environment of its own. Claude Code passes the environment it was started with on to the server. Cursor's command line client passes a handful of variables, the home folder among them and the token not. A `berd mcp` without a token keeps its files in a folder and renders on the machine, while `berd` in the shell uses Modal, and neither finds the snapshots and jobs of the other. Modal's config is in the home folder, so a server finds a token that is stored there in every client.
- **What `--store-token` adds to the setup.** It hands the token of the two variables to the code of the Modal client that stores a token, the one behind `modal token set`. That code asks Modal whether the token is good and for the name of its workspace, and writes the token into Modal's config, `~/.modal.toml`, as the profile of that name, which becomes the active one. Everything else is `berd setup` as it is.
- **Only on request.** Without the option nothing is stored, and the check says for a token that is only in the environment: "`berd setup --store-token` stores it in Modal's config, where every client finds it."
- **Where the token goes.** Into Modal's config and nowhere else: not into the configuration of a client, not onto the screen, not into a log. `berd` reads the two variables in a process of its own that gets them through its environment, so the token is on no command line either.
- **The file.** A `~/.modal.toml` that is not there yet is made readable by its owner alone; Modal's client by itself would make it with the mode the umask gives. One that is there is [copied aside](#setting-up-a-machine) first and keeps its mode. The profiles it holds stay in it, and are no longer the active one.
- **A second run changes nothing**: it says `Unchanged` for the file, writes nothing and makes no copy.
- **A token Modal refuses, or a Modal that does not answer,** stores nothing. The line for Modal is then `missing`, with the reason.
- **The check looks the way a client's server does.** It asks, in a process that has the token variables and otherwise only what a client passes on, whether Modal's config holds the same token. `MODAL_CONFIG_PATH` and `MODAL_PROFILE` make Modal keep its config elsewhere or use another profile, and a server does not get them: with one of them set, the token is stored where a server does not look, and the line is `missing` and says so.
- **A server that is running has read Modal's config already.** Start the AI client, or the server in it, again after the first `--store-token`.
- **The token then stays on the disk of the machine**, also after the shell that held the variables has ended, and in an image that is made of the disk. To take it away again, delete its profile from `~/.modal.toml`, or the file. On Modal's free plan every token can do everything in its workspace.
- **On a machine that is someone's own**, the option changes which token Modal uses there for everything. It is for a machine that an agent was given a token for.

## Rendering a scene

`berd` takes the scene that is open in Blender to a video, or [a scene file](#a-snapshot-of-a-scene-file). With a Modal token on the machine and nothing else set, the files go to [Modal](https://modal.com) and the job renders there. See [Where a job renders](#where-a-job-renders).

```bash
berd snapshot
berd submit <snapshot id>
berd status <job id>
berd preview <job id>
berd video <job id>
berd fetch <job id> <folder>
```

| Command | Does | Prints |
| --- | --- | --- |
| `berd snapshot` | Saves a packed copy of the open scene to storage, unsaved changes included. See [Snapshot](DEVELOPMENT.md#snapshot) | The manifest without its list of files: `snapshot_id`, `size`, `sha256`, frame range, `frame_rate`, `engine`, `resolution`, `findings` |
| `berd submit <snapshot id>` | Starts a job that renders the frames of the snapshot and encodes the video: every frame of the scene, or [the ones `--frames` names](#the-frames-of-a-job), at the resolution of the scene, or at [the one `--resolution` names](#the-resolution-of-a-job), with the samples of the scene, or with [the number `--samples` names](#the-samples-of-a-job). Returns at once; the job keeps running in the background | `job_id`, `snapshot_id`, `frame_start`, `frame_end`, `frame_rate`, `resolution`, `samples`, the [limits of the job](DEVELOPMENT.md#limits-of-a-job), `max_workers` and `max_cost`, and `gpu`: the GPU of [a job on a GPU](#a-job-on-a-gpu), else `null` |
| `berd status <job id>` | Shows how far the job is | `state` (`rendering`, `stitching`, `done`, `failed` or `cancelled`), `frames_done`, `frames_total`, `last_error`, `seconds_running`, `seconds_left`, `rendered_on`, `estimated_seconds`, `estimated_cost`, `estimated_from`, `gpu`, `max_cost`, `counted_cost`, `counted_at`, `counted_final`, `waiting_for_a_worker`, `workers` |
| `berd preview <job id>` | Writes one rendered frame as a JPEG, scaled down to at most 1024 pixels on its longer side | `frame`, `image` (the path of the JPEG), `width`, `height` |
| `berd video <job id>` | Gives a link to the video of a job that is `done` | `link`, `size` in bytes, `duration` in seconds, `expires_at` |
| `berd fetch <job id> <folder>` | Brings the frames and the video of a job into a folder on this machine. See [the frames and the video in a folder](#the-frames-and-the-video-in-a-folder) | Sentences, not JSON: what it fetches and how far it is on stderr, and one last line on stdout that names the folder |
| `berd cancel <job id>` | Stops a job. A job that has ended stays as it is | The same as `status` |
| `berd jobs` | Lists the jobs the storage holds, the one submitted last first. See [the jobs of a storage](#the-jobs-of-a-storage) | `storage`, `jobs`, `more`, `unreadable` |
| `berd cost` | Shows what was spent on Modal in a day, a week or a month: Modal's bill, and what the jobs counted. See [what was spent on Modal](#what-was-spent-on-modal) | `from`, `to`, `billed_by_modal`, `not_billed_why`, `counted_by_berd` |
| `berd running` | Shows what runs on Modal now, jobs and workstations, and what it costs a minute at the most. See [what runs on Modal now](#what-runs-on-modal-now) | `jobs`, `jobs_not_read`, `workstations`, `dollars_per_minute_at_most`, `nothing_runs` |
| `berd stop --all` | Cancels every job on Modal that has not ended and stops every workstation. See [stopping everything on Modal](#stopping-everything-on-modal) | `jobs_stopped`, `workstations_stopped`, `not_stopped` |
| `berd render <scene file>` | Takes a `.blend` file to its video in one command: the snapshot, the job, the wait and the link. See [a scene file to a video in one command](#a-scene-file-to-a-video-in-one-command) | Sentences, not JSON: the ids of the snapshot and the job and how far the job is on stderr, and one last line on stdout that is the link to the video |

Every command but `fetch` and `render` prints one JSON object and exits 0. When a command cannot do its work it prints `berd <command>: <reason>` on stderr and exits 1. A command line it does not understand exits 2.

A command that is stopped with Ctrl-C prints no traceback of Python. It ends by that signal, which a shell shows as the exit status 130, and a loop or a script the command ran in ends with it. `berd up` has [a line of its own](#workstation-on-modal) for it and exits 1.

| Option | Command | Default | Sets |
| --- | --- | --- | --- |
| `--storage STORAGE` | all | `BERD_STORAGE`, then the Modal Volume `berd` if the machine has a Modal token, then `~/berd` | Storage that holds snapshots, frames and videos: a folder, or `modal://<name>` for a [Modal Volume](DEVELOPMENT.md#modal-volume). It also decides [where a job renders](#where-a-job-renders) |
| `--scene FILE` | `snapshot` | none | Saves the snapshot of this `.blend` file, in place of the scene that is open in Blender. See [A snapshot of a scene file](#a-snapshot-of-a-scene-file) |
| `--project FOLDER` | `snapshot` | none | Adds a warning for each file the scene uses from outside this folder |
| `--force` | `snapshot` | off | Saves the snapshot although the pre-flight check found an error |
| `--blender PATH` | `submit` | `BERD_BLENDER`, then the Blender that [`berd blender install`](#installing-blender) installed, then `blender` on `PATH` | Blender that renders a job on this machine. Not used for a job on Modal |
| `--ffmpeg PATH` | `submit` | `BERD_FFMPEG`, then `ffmpeg` on `PATH` | ffmpeg that encodes the video of a job on this machine. Not used for a job on Modal |
| `--max-workers N` | `submit` | `BERD_MAX_WORKERS`, then 4 | Most workers that render a job on Modal at once, 50 at most. More than 10 need a cost limit that pays for their first minute: the submit says which. The frames of the job are [split to fit them](DEVELOPMENT.md#the-chunks-of-a-job), so that the workers end together. See [limits of a job](DEVELOPMENT.md#limits-of-a-job), and [how many an EEVEE job on a GPU wants](#a-job-on-a-gpu) |
| `--max-cost DOLLARS` | `submit` | `BERD_MAX_COST`, then 1 | Most a job on Modal may cost, in US dollars, before it is stopped. Each worker holds $0.005 of it for the time its container is billed outside its chunks, $0.015 with a GPU. See [limits of a job](DEVELOPMENT.md#limits-of-a-job) |
| `--gpu [CARDS]` | `submit` | off | Renders a job on Modal on workers with a GPU, for a scene that renders with Cycles or EEVEE. `CARDS` names the card, `RTX-PRO-6000`, `L40S` or `A10`, or several in the order the job is to ask for them, as `RTX-PRO-6000,L40S,A10`; `--gpu` alone is the `RTX-PRO-6000`. A name can have spaces for its hyphens, in quotes: `--gpu "RTX PRO 6000"`. See [a job on a GPU](#a-job-on-a-gpu) |
| `--keep-days DAYS` | `submit` | `BERD_KEEP_DAYS`, then 30 | Days after which Modal [removes the old jobs](DEVELOPMENT.md#expiry-of-old-jobs) of this storage |
| `--start-minutes MINUTES` | `submit` | `BERD_START_MINUTES`, then 10 | Minutes a chunk of a job on Modal may wait for a worker while no worker of the job renders, before [the job is stopped](DEVELOPMENT.md#a-chunk-that-no-worker-starts-on) |
| `--wait SECONDS` | `status` | 0 | Answers when the state of the job changes, or when its estimate is there or changes, and otherwise after this many seconds, with the frames done as they are then. 0 to 30. A job that has ended is answered at once |
| `--frames FRAMES` | `submit` | Every frame of the scene | [The frames the job renders](#the-frames-of-a-job): one frame, as `37`, or a range, as `1-24` |
| `--resolution RESOLUTION` | `submit` | The resolution of the scene | [The resolution the job renders at](#the-resolution-of-a-job): a share of the scene's, as `50%`, or a width and a height in pixels, as `1280x720` |
| `--samples N` | `submit` | The samples of the scene | [The samples the job renders each frame with](#the-samples-of-a-job), for a scene that renders with Cycles or EEVEE |
| `--limit N` | `jobs` | 20 | Most jobs to list |
| `--for PERIOD` | `cost` | `this-month` | The period: `today`, `yesterday`, `this-week`, `last-week`, `this-month`, `last-month`, or a month as `2026-12` |
| `--running` | `jobs` | off | Leaves out the jobs that have ended: `done`, `failed` or `cancelled` |
| `--frame N` | `preview` | The last frame rendered so far | Frame to show |
| `--size PIXELS` | `preview` | 1024 | Longer side of the image at most, 512 to 1024. A smaller frame is not enlarged |
| `--output FILE` | `preview` | `berd-previews/<job id>_frame_0001.jpg` in the temporary directory | Where the JPEG is written |
| `--expires-in MINUTES` | `video` | 60 | How long the link stays valid. A link into a storage folder is a `file://` address and does not expire |
| `FOLDER`, after the job id | `fetch` | `berd-<job id>` in the folder the command runs in | Folder the frames and the video go to. It is made when it is not there |

`berd snapshot` takes the Blender that `look` takes, by [one rule](#which-blender-a-tool-or-a-command-takes): a workstation that was named, else a Blender that is open on this machine with an MCP add-on enabled, on the port in `BLENDER_MCP_PORT` (default 9876), else the workstation of this machine while it runs. [`berd blender addon`](#the-add-on-of-berd) puts the add-on of `berd` into a Blender on this machine. With `--scene` it takes none of them: see [A snapshot of a scene file](#a-snapshot-of-a-scene-file). When the pre-flight check finds an error, the command prints every finding, saves nothing and exits 1.

`berd submit` refuses a job that cannot finish, before anything is written or started:

- The snapshot must be complete in storage.
- The scene must render every frame of its range. A frame step other than 1 is refused.
- With `--frames`: the frames must be among those of the scene. See [the frames of a job](#the-frames-of-a-job).
- With `--resolution`: the width and the height it comes to must be 4 to 65536 pixels each. See [the resolution of a job](#the-resolution-of-a-job).
- With `--samples`: the scene must render with Cycles or EEVEE. See [the samples of a job](#the-samples-of-a-job).
- For a job on this machine: the Blender executable must exist and be the version that saved the snapshot, and ffmpeg must exist and have the `libx264` encoder. On Linux, for a scene that renders with EEVEE or Workbench, that Blender must also get something to draw with when it runs in the background: `berd submit` starts it once to ask, which takes about a second. The refusal says what Blender said, names the libraries to install, and says that a scene set to Cycles needs none of them.
- For a job on Modal: Modal must have a worker with the Blender version that saved the snapshot. `berd submit` deploys the app that renders when it is missing or older than this `berd`. See [the Modal backend](DEVELOPMENT.md#the-modal-backend).
- With `--gpu`: the job must render on Modal, and its scene with Cycles or EEVEE. See [a job on a GPU](#a-job-on-a-gpu).

The frame rate of the video is the one of the scene. Blender keeps the base of its frame rate as a 32-bit number, so 24 over 1.001 arrives as 24 over 1.0010000467; the snapshot rounds the base to six decimals, and the video plays at exactly 24000/1001.

A job writes the image of each frame, and the video of them. It writes no render pass of the scene, such as Cryptomatte or a light group, so its workers do not render them: a scene with many passes needs less memory and less time in a job than in Blender. The image is the same. See [the worker](DEVELOPMENT.md#worker).

A preview of a frame with transparency shows it over black.

`berd status` tells the time as well, so that an agent without a clock can pass it on:

- `seconds_running` counts from the submit of the job: until now while the job is at work, and until the last thing was written for it once it has ended.
- `seconds_left` is an estimate for a job that is rendering or making its video. Once a job on Modal has its `estimated_seconds`, it is what is left of those, unless the frames say that more is left. What the frames say: the time of a frame is the time between two frames of one chunk, so what comes before the first frame of a chunk, such as the start of a worker and of Blender, does not count as rendering. The frames that are left are then laid out over the workers of the job, `max_workers` of its `job.json`: a chunk that is at work needs its own frames, and a chunk that has not started waits for the first worker that gets free. After the last frame comes the video, for which it counts 5 seconds and 0.03 seconds for each frame; while the job is `stitching` it is what is left of those, and 0 when the video takes longer. It is `null` until one chunk has two frames that were stored at different times, and for a job that has ended. A job whose chunks have one frame each is estimated from the time between its frames as they came.

Both are worked out from the times storage keeps for the objects of the job, so they need nothing from the backend that renders it. With a storage that keeps no times both are `null`.

`waiting_for_a_worker` says that a job on Modal is not stuck when no frame comes. The job process hands out chunks, and Modal starts a worker container for each; sometimes it has none to give for a while, above all one with a GPU. Then the status has:

```json
"waiting_for_a_worker": {
  "chunks": 2,
  "seconds": 164
}
```

- `chunks` is how many chunks were handed out and have no worker that started on them.
- `seconds` is how long the one of them that waits longest has waited.
- It is `null` when no chunk waits, for a job that is not `rendering`, and for a job on this machine.
- Nothing has to be done. The job goes on when Modal has a worker. A job that got only some of its workers renders on with those: a worker that ends its chunk takes one that waits, and a chunk may wait as long as another renders. The job fails, with a sentence that says so, only when a chunk waits and [for 10 minutes](DEVELOPMENT.md#a-chunk-that-no-worker-starts-on) no worker of the job has rendered. Do not submit again: a second job waits for the same workers.
- On 28 November 2026 both chunks of a job with a GPU waited 164 seconds for their containers; four minutes later the wait was 15 and 23 seconds.

`workers` says how many workers of a job on Modal render now, and how many the job asked for:

```json
"workers": {
  "rendering": 10,
  "asked": 50
}
```

- `rendering` is how many workers have started on a chunk and have frames of it left.
- `asked` is the `max_workers` of the job: `--max-workers`, 4 unless it is set, 50 at most. For a job with fewer chunks than that it is the chunks, since a worker renders a chunk: 31 for 62 frames with `--max-workers 50`.
- **Fewer render than were asked for while Modal has no more to give.** The plan of a Modal workspace says how many GPUs it gets at once, and `berd` cannot read that number. A job that asks for more gets what there is and renders on with it; the chunks without a worker wait, cost nothing, and are counted in `waiting_for_a_worker`.
- **Give a job of many workers a cost limit a fifth above what the whole job may cost,** with `--max-cost`. A job of ten workers or more, with 50 frames or more, then keeps them all to their first frames, where a worker's first frame takes up to three times as long as a later one and the chunks are those `berd submit` makes. In a job of more than one round, the first chunk a worker takes after its first must also start in under about a frame and a half; measured, it started in under a fifth of a frame. With a lower limit, a job that has no frame when [its share of the limit](DEVELOPMENT.md#test-render-and-estimate) is spent goes on with one worker until it has its estimate, having spent what the others cost until then. See [more than ten workers](DEVELOPMENT.md#more-than-ten-workers).
- **Fewer render also when the job has too few frames for its workers.** A chunk has 2 frames at the least, so a job of 62 frames that asks for 50 workers has 31 chunks, and 31 workers render it. A job gets a chunk for every one of 50 workers from 100 frames on: 124 frames are fifty chunks of 2 and 3. A job of up to eleven workers needs more than 2 frames for each: 16 frames for four workers, 22 for ten. See [the chunks of a job](DEVELOPMENT.md#the-chunks-of-a-job).
- It is `null` for a job that is not `rendering`, and for a job on this machine.

`estimated_seconds` and `estimated_cost` are what a job on Modal works out for the whole job from the first three frames of one of its chunks: see [test render and estimate](DEVELOPMENT.md#test-render-and-estimate). They are `null` until then, and for a job on this machine. A job whose chunks have fewer than three frames works them out from the one or two frames of a chunk, when that chunk has ended: a job with one chunk of 2 or 3 frames for each worker has them when most of it is rendered. Such a job shows a first figure sooner: when a worker has written its first frame, both are worked out from that one frame, and `estimated_from` in the status is `first_frame`. That figure takes the start of a worker for part of every frame, so it is too high, by one start for each further frame of a chunk, and no job is stopped at it. When a chunk has told, the estimate from its frames takes its place and `estimated_from` is `chunk`: that is the estimate a job above its cost limit is stopped at. `estimated_from` is `null` while there is no estimate. A job that reaches its cost limit says in `last_error` what the whole job costs at the rate of the frames that had told by then, and which frames those are: `The first 3 frames took 12.4 seconds each. At that rate the whole job costs about $0.04.` Its `estimated_cost` is then that figure, which is above the limit. It is a figure at that rate and not a price: where later frames take longer than the first ones, the whole job costs more. Where no frame had told, `last_error` names no figure. In a job with more chunks than workers they can change once, a chunk later, when the job has measured how a later chunk starts: they rise, or fall where a chunk has one frame. `estimated_seconds` is when the last chunk ends on the workers the job has when it is worked out: workers that were asked for and have no container yet are not counted, and `workers` in the status tells how many render. It is worked out again each time more workers render than at any time before, so it falls as workers come. In a job that names several cards it is also worked out again when the first chunk on another card has its frames, with each worker at the time a frame takes on its own card. Before that chunk has its frames, a worker's first frame already says what its card takes: the seconds are worked out again when the first worker with another card has written its first frame. Until then a worker with a card that has told nothing is taken to render as fast as the first chunk did. `estimated_cost` does not change when more workers render. It is worked out again when the first chunk on another card has its frames, with each worker at the time and the price of its own card, and a job whose cost is then above its limit is stopped, with what a frame took on each card in `last_error`.

`max_cost` is the cost limit of the job in US dollars, as `berd submit` printed it. It is `null` for a job on the local machine, which has none.

`counted_cost` is what a job on Modal has cost by its own count, in US dollars: the figure [its cost limit](DEVELOPMENT.md#limits-of-a-job) is held against. While the job runs it is what the job has cost so far, and once the job has ended, what it cost in the end. `counted_at` is when the job process last kept that count, in UTC, which it does every 5 seconds and once more when it ends. `counted_final` is `false` while the job runs and `true` once its job process has closed it.

- **It is a ceiling, and not Modal's bill.** The count is there to stop a job in time, so it takes what it cannot see at the most. A worker without a GPU counts at the 20 cores it may use until Modal has measured what it used, so for such a job the count is far above the bill. With a GPU it is close above it. Modal bills no job apart from the others, so the count is the one figure there is for a job.
- **What a job cost in the end stays in the storage,** as `costs/<job id>.json`, also after the job and its files [were removed](DEVELOPMENT.md#expiry-of-old-jobs). The job process writes it when it closes the job, whichever way the job ended.
- **`counted_final` is `false` for a job that has ended** when its job process did not close it: Modal ended the process, or the app was stopped. The figure is then the last count the process kept, up to 5 seconds before its end, and the job may have cost a little more.
- **All three are `null`** for a job on the local machine, in the first seconds of a job, for a job that ended before a worker was asked for, and for a job that ended before `berd` kept what a job cost.
- **Where it is read.** For a job that runs, from a Modal Dict of the app, `berd-counts`, where the job process keeps its count so that [a job process Modal starts again](DEVELOPMENT.md#limits-of-a-job) goes on from it. For a job that has ended, from `costs/<job id>.json`, and from that Dict when the file is not there. It is asked only of a job in a Modal Volume. The read of the Dict gets 10 seconds; when Modal does not answer in that time, refuses, or what is there is no count, the status is told without it.
- **[`berd jobs`](#the-jobs-of-a-storage) and [`berd running`](#what-runs-on-modal-now) show it too.**
- **Not run on Modal.** On 29 December 2026 the job process ran with stand-ins for its workers and wrote the file into storage folders, and the reads ran against stand-ins for the Dict and the Volume.

`berd status` also tells which devices rendered the frames, in `rendered_on`. It has one entry for each range of frames that rendered on the same devices, so a job that rendered on one machine has one entry:

```json
"rendered_on": [
  {
    "frame_start": 1,
    "frame_end": 24,
    "scene_device": "GPU",
    "devices": [{"type": "CPU", "name": "Apple M5 Max"}],
    "note": "The scene is set to GPU compute, but Cycles had no GPU to use and rendered on the CPU."
  }
]
```

- `scene_device` is what the render settings of the scene are set to: `CPU` or `GPU`, which Blender shows as GPU Compute. Only a scene that renders with Cycles has that setting, so for EEVEE and Workbench it is `null`.
- `devices` of a Cycles scene are the devices Cycles says it path traced on. They are read from the report Cycles logs after a frame, not from a setting. `type` is `CPU`, `METAL`, `OPTIX`, `CUDA`, `HIP`, `HIPRT` or `ONEAPI`, and `name` is the name Cycles gives the device.
- `devices` of a scene that renders with EEVEE or Workbench is what Blender drew the frames with, which Blender is asked after it drew one. With a GPU, `type` is the way Blender draws, `OPENGL`, `VULKAN` or `METAL`, and `name` is the card as its driver names it. Where Blender draws in software, `type` is `CPU` and `name` is that software. On Linux without a GPU, as on a CPU worker on Modal, it is Mesa's llvmpipe:

  ```json
  "rendered_on": [
    {
      "frame_start": 1,
      "frame_end": 8,
      "scene_device": null,
      "devices": [{"type": "CPU", "name": "llvmpipe (LLVM 20.1.2, 256 bits)"}],
      "note": null
    }
  ]
  ```

  On a GPU worker on Modal the device is `{"type": "OPENGL", "name": "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2"}`. Those are the two values Blender gave there when EEVEE was measured on 27 November 2026; a job with them in its status has not run yet.
- `note` is a sentence when the frames rendered on another kind of device than the scene is set to. Otherwise it is `null`. There are two: the one above, when the scene is set to GPU compute and only the CPU rendered, and "The scene is set to the CPU, and the job was given a GPU, so it rendered on the GPU." Both are about Cycles.
- A range appears once the first frame of its chunk is rendered. Frames that Cycles did not render and Blender did not draw, as with the engine of an add-on, have no entry.

The same operations are plain functions in `berd.operations`: `snapshot`, `submit`, `status`, `cancel`, `fetch_preview` and `fetch_video`. `berd` only parses the command line, calls them and prints what they return. `berd fetch` calls `fetch` in `berd.job_fetch`, and `berd jobs` calls `jobs` in `berd.job_list`.

### The frames of a job

A job renders every frame of its scene, unless the submit names fewer: one frame for a still, or a range for a short look before the whole render.

```bash
berd submit <snapshot id> --frames 37
berd submit <snapshot id> --frames 1-24
```

`submit_render` takes the same as `frames`, as the text `"37"` or `"1-24"`.

- **What it takes.** One whole number, or two with a `-` between them, the first frame first. Anything else is refused before a job is made: `Frames are one frame, as 37, or a range of frames, as 1-24, got '1-24x'.`
- **The frames are frames of the scene.** They keep the numbers they have there: frame 37 is stored and fetched as `frame_0037.png`, and renders as it does in the whole job. A frame outside the scene's range is refused, and nothing starts: `Snapshot 4f9c2a7d1e3b has the frames 1 to 124, and 120 to 130 are not among them. Ask for frames from 1 to 124, or name none, which renders them all.` The snapshot is the same for every such job, so nothing is packed or uploaded again for a still.
- **The answer names them.** `frame_start` and `frame_end` of what `berd submit` prints are the first and the last frame of the job, and `frames_total` of its status counts those.
- **A job of one frame ends as any job: with its frame and a video.** The video has that one frame and lasts one frame of the scene's frame rate. The job is `done` when the video is stored, and [`berd fetch`](#the-frames-and-the-video-in-a-folder) gives `frames/frame_0037.png` and `render.mp4`. The video of a range begins at the first frame of the range.
- **Fewer frames, fewer workers.** The frames that were asked for are split [as those of any job](DEVELOPMENT.md#limits-of-a-job): 7 frames or fewer are one chunk on one worker, and 24 frames on four workers are four chunks of 6.
- **The estimate and the cost limit.** A job with one chunk has its [estimate](DEVELOPMENT.md#test-render-and-estimate) after the first three frames of that chunk, and is stopped there when the whole job would cost more than its limit. A job of one or two frames has it when those are stored: it tells what the job has cost, with only the video still to make. The cost limit holds for every job by the count of what its workers have used: a still that costs more than `--max-cost` is stopped when the limit is reached, without a frame.
- **Not run on Modal.** A job of one frame and one of a range were rendered on a development machine and with stand-ins for the workers of Modal.

### The resolution of a job

A job renders at the resolution of its scene, unless the submit names another: a share of the scene's for a quick look, or a width and a height.

```bash
berd submit <snapshot id> --resolution 50%
berd submit <snapshot id> --resolution 1280x720
berd submit <snapshot id> --frames 1-24 --resolution 50%
```

`submit_render` takes the same as `resolution`, as the text `"50%"` or `"1280x720"`.

- **What it takes.** A whole number of percent, or a width and a height in pixels with an `x` between them. Anything else is refused before a job is made: `A resolution is a share of the scene's, as 50%, or a width and a height in pixels, as 1280x720, got '720p'.`
- **A share is of the scene's resolution as the snapshot has it:** `resolution` in what `berd snapshot` prints, which is the scene's X and Y at its own Resolution %. Each side is rounded down, as Blender rounds its own percentage: 33% of 4096 by 3072 is 1351 by 1013. More than 100% is a larger frame.
- **A frame is 4 to 65536 pixels wide and high,** which is what Blender takes. Anything else is refused before a job is made: `A frame is 4 to 65536 pixels wide and high, and 2 by 2 is not.`, and for a share `1% of the 320 by 180 of snapshot 4f9c2a7d1e3b is 3 by 1, and a frame is 4 to 65536 pixels wide and high. Ask for another share, or for a width and a height, as 1280x720.`
- **What reaches a worker is two whole numbers.** The submit turns what was asked for into a width and a height. They are `width` and `height` in the `job.json` of the job, and the worker sets them as the scene's X and Y, at 100%. The snapshot is the same for every such job, so nothing is packed or uploaded again for another resolution.
- **The answer names it.** `resolution` of what `berd submit` prints is the width and the height the job renders at, also when none was asked for.
- **It is the frame Blender renders at that resolution, not the whole frame made smaller.** A width and a height in another proportion than the scene's change what the camera frames, as they do in Blender. What a scene measures in pixels, such as a blur in the compositor, stays that many pixels at every resolution. Tried with Blender 5.2.5 on a scene with a blur of 40 pixels: half the resolution asked for this way gave the same picture, pixel for pixel, as the scene's own Resolution % at 50.
- **An odd side.** A video has even sides. So a job at 1351 by 1013 has frames of that size and a video of 1352 by 1014, as a scene of that resolution has.
- **Time and cost.** The frames take what they take at that resolution, and the [estimate](DEVELOPMENT.md#test-render-and-estimate) of the job comes from its own frames. It says nothing exact about the same scene at another resolution. On Modal the [memory](DEVELOPMENT.md#memory-of-a-job) a worker and the job process ask for follows the resolution of the job, not the scene's: a worker asks for 8,192 MiB up to 1920 by 1080 and for 400 MiB more for each million pixels above, so 12,396 MiB at 4096 by 3072 and 8,621 MiB at half of that. The price of a second moves little with it: $0.001021 against $0.001012 for a worker with an RTX PRO 6000. What a lower resolution saves is seconds.
- **The cost limit holds as for every job.** A job is stopped when it has cost `--max-cost`, whatever its resolution. A job on more than ten workers is refused when its limit does not pay for their first minute, and that minute is priced at the resolution of the job: fifty workers with an RTX PRO 6000 need $3.80 up to 1920 by 1080 and $3.83 at 4096 by 3072.
- **A resolution too large for Modal is not known before the job is made.** `berd` holds no most that Modal gives a container, and neither does Modal's client, so a resolution that Blender takes is not refused for its memory. The requests grow with the pixels: at 16384 by 16384 a worker asks for 114,737 MiB and the job process for 174,996. From 27 million pixels on the job process asks for more than a worker, and it is asked for when the job is submitted. If Modal refuses it, `berd submit` says `Modal did not start the job, so nothing renders. Modal said: …`, then `The job process was asked for with 174,996 MiB of memory, for the video of frames of 16384 by 16384.`, and the job is cancelled. If Modal took that request and refused a worker's, the job would fail in its first seconds with what Modal said as `last_error`. The same holds for a scene whose own resolution is that large. What Modal says, and whether it says it then, is not tried.
- **Not run on Modal.** Jobs at 50%, at 33% and at a width and a height of their own were rendered on a development machine, and the memory was asked of stand-ins for Modal.

### The samples of a job

A job renders each frame with the samples of its scene, unless the submit names another number: fewer for a quick look, more for a clean still.

```bash
berd submit <snapshot id> --samples 250
berd submit <snapshot id> --frames 37 --resolution 50% --samples 64
```

`submit_render` takes the same as `samples`, a whole number.

- **What it takes.** One whole number from 1 to 16777216, which is what Cycles takes. Anything else is refused before a job is made: `Samples are one whole number, as 250, got 'many'.` or `A job renders with 1 to 16777216 samples, not with 0.`
- **Cycles.** The number is the render samples of the scene. The noise threshold and the time limit of the scene stay as they are. So with a noise threshold the number is the most a pixel gets, and a pixel that is clean sooner stops sooner; with a time limit a frame stops at that time.
- **A view layer with a number of its own.** A view layer can render with other samples than its scene: its own Samples, where 0 means those of the scene. A job that names samples sets that number for each such view layer too, so every part of the frame renders with what was asked for. A view layer at 0 stays at 0.
- **EEVEE.** The number is its render samples.
- **Workbench has no such number,** and `berd` knows the samples of no other engine. The snapshot says which engine renders it, so the submit is refused and nothing starts: `Snapshot 4f9c2a7d1e3b renders with Workbench, and a job is given a number of samples for Cycles and EEVEE only: Workbench has no such number. Submit the snapshot without samples.`
- **What reaches a worker is one whole number:** `samples` in the `job.json` of the job, and `null` for a job with the samples of its scene. The snapshot is the same for every such job, so nothing is packed or uploaded again for other samples.
- **The answer names it.** `samples` of what `berd submit` prints is the number that was asked for, and `null` when none was: a snapshot does not tell the samples of its scene.
- **Time and cost.** The frames take what they take with that number, and the [estimate](DEVELOPMENT.md#test-render-and-estimate) of the job comes from its own frames. The memory a job asks for on Modal and the price of a second do not change with the samples.
- **Not run on Modal.** Jobs with other samples were rendered on this machine: with Cycles, also in a scene whose view layer has a number of its own, and with EEVEE, drawn in software.

### The frames and the video in a folder

`berd fetch <job id> <folder>` brings the files of a job to the machine it runs on: every frame as the PNG file the job stored, and the video. It reads them from the storage of the job, a Modal Volume or a storage folder, so it takes the `--storage` and the `BERD_STORAGE` of the other commands, and for a job on Modal it needs the Modal token and nothing else of Modal: no app has to be deployed.

```bash
berd fetch 5c07d2e9a1b4 box
```

```
Job 5c07d2e9a1b4 is done. Storage holds all 124 frames and the video of it, 7.08 GB.
Fetching 124 frames and the video, 7.08 GB, into /Users/me/box.
0.61 of 7.08 GB, 9 of 125 files
1.27 of 7.08 GB, 20 of 125 files
/Users/me/box has all 124 frames and the video of job 5c07d2e9a1b4.
```

- **Where the files go.** The frames to `<folder>/frames/frame_0001.png` and so on, numbered as the scene numbers them, and the video to `<folder>/render.mp4`. Without a folder it is `berd-<job id>` in the folder the command runs in. The folder is made when it is not there, and what else is in it stays.
- **What it prints.** First the state of the job and what storage holds of it, then what it fetches, how much that is and where to. While it fetches, a line with the bytes and the files that have come, every 5 seconds at the most. Those go to stderr. The last line names the folder and what it has. It alone goes to stdout. The command exits 0.
- **A file that is there already is left out.** That is a file of the same name with the size it has in storage. So the same command goes on where an earlier one ended, whether that one was stopped with Ctrl-C, lost its connection or ran while the job still rendered, and a second run of a fetch that was complete fetches nothing. What is compared is the name and the size, not the bytes: fetch one job into one folder.
- **A file is in the folder whole or not at all.** Each one is written aside first, in a folder `.fetching-` and some letters inside the folder, and moved to its name when all of it has come. That folder is removed when the command ends, also when it fails or is stopped with Ctrl-C.
- **A job that is not done.** What storage holds is fetched: the frames that are rendered so far, and no video before the job is `done`. The first and the last line say that the job is still rendering, is still making its video, failed or was cancelled, and how many of its frames the folder has: `/Users/me/box has 31 of 124 frames of job 5c07d2e9a1b4, which is still rendering. The same command fetches the rest later.` It exits 0 then as well. With no frame and no video in storage it fetches nothing, makes no folder and exits 1.
- **A time limit on every file.** A file may take as long as its bytes keep coming. When no byte of a file has come for 60 seconds, the command ends with `berd fetch: No byte of frame_0031.png came for 60 seconds, so the fetch was ended.` and exits 1; the line before says how many files came. The files that had come stay, and the same command fetches the rest. Any other failure of a file ends the command the same way, with what the storage said. The requests before the first file, which read the job and list its files, have [the 60 seconds of every request to Modal](DEVELOPMENT.md#modal-volume).
- **Stopped with Ctrl-C,** it says at once how many files came, `Ended after 35 of 125 files. What came is in /Users/me/box, and the same command fetches the rest.`, and then ends as [every command does at Ctrl-C](#rendering-a-scene), with no traceback. Between the line and the end it waits for the reads that were under way, 5 seconds at the most, and removes the folder it wrote aside in. No file is moved to its name after the line. A fetch that ends for another reason says the same line at once, and its reason when it ends.
- **Four files at once.** For a Modal Volume the Modal client also reads the blocks of one file, 8 MiB each, as many at once as the machine has cores.
- **Which job.** A job on Modal is found in the Modal environment it was submitted in. `MODAL_ENVIRONMENT` names another one than the default of the workspace, for this command as for every other.
- **Measured once from Modal, on a cloud machine.** On 30 November 2026 one fetch brought the 124 frames of a job, at 4096 by 3072 and 56 to 58 MB each, and its video, 7.07 GB together, from a Modal Volume into an empty folder on a cloud machine in 38.9 seconds. That is about 180 MB a second. Every frame had the size the Volume lists for it, and the video decoded whole, 124 frames.
  - **From a local machine it is not measured.** The line there is mostly slower than a cloud machine's, so expect it to take longer.
  - **A second run of the same command** fetched nothing and ended after 1.4 seconds.
  - **A run stopped with one Ctrl-C,** 15 seconds in, ended 0.27 seconds after the key, by the signal. The line that says how many files came, 31 of 125, was on the terminal at the key, and nothing came after it. The folder then held 31 frames, each of the size the Volume lists, and no `.fetching-` folder. The same command fetched the other 93 frames and the video, 5.28 GB, in 27.8 seconds. That is one run as well, of the same job on a cloud machine later that day.
    - **Earlier that day it took 3.9 seconds,** and the line came only at their end. Modal's client tried each block of a read that was stopped four more times, and `berd` waited for those reads before it said the line. `berd` now ends such a read at once, and says the line first.
  - **What Modal charges for a fetch** was not told apart from other reads. Modal's report for that day has $0.024 of network egress for the environment of the job, from every read of the day there, and the runs of this check read about 21 GB.
  - **Not seen on Modal:** a file that stands still, and a job that still renders. Both were tried against a storage folder.
  - **For comparison:** from a storage folder on the same disk, files of those sizes took 2.5 seconds that day, and Modal's own command, `modal volume get`, took 24 seconds for the same 124 frames on another cloud machine.
- **There is no tool for it.** See [As MCP tools](#as-mcp-tools).

### The jobs of a storage

`berd jobs` lists the jobs a storage holds, the one submitted last first: for a job id that is lost, and for what rendered lately. It reads the storage and nothing else, so it takes the `--storage` and the `BERD_STORAGE` of the other commands, and for a Modal Volume it needs the Modal token and nothing else of Modal: no app has to be deployed.

```console
$ berd jobs --limit 2
{
  "storage": "modal://berd",
  "jobs": [
    {
      "job_id": "bf19bae50247",
      "state": "rendering",
      "submitted_at": "2026-12-29T15:02:10+00:00",
      "seconds_running": 131,
      "frames_done": 10,
      "frames_total": 48,
      "gpu": "RTX-PRO-6000",
      "max_cost": 1.0,
      "estimated_cost": 0.2113,
      "counted_cost": 0.0831,
      "counted_final": false
    },
    {
      "job_id": "0a1b2c3d4e5f",
      "state": "done",
      "submitted_at": "2026-12-28T09:41:55+00:00",
      "seconds_running": 100,
      "frames_done": 48,
      "frames_total": 48,
      "gpu": "RTX-PRO-6000",
      "max_cost": 1.0,
      "estimated_cost": 0.2113,
      "counted_cost": 0.2154,
      "counted_final": true
    }
  ],
  "more": true,
  "unreadable": []
}
```

- **Each job** has its `job_id`, its `state` as [`berd status`](#rendering-a-scene) gives it, `submitted_at`, which is when its `job.json` was written, in UTC, and `seconds_running`, `frames_done` and `frames_total` as the status has them. `gpu` is the card the job was given, or `null`. `max_cost` is its cost limit and `estimated_cost` [what the job worked out for the whole job](DEVELOPMENT.md#test-render-and-estimate), both in US dollars. A job on the local machine has no limit and no estimate, so both are `null` for it.
- **`counted_cost`** is what a job on Modal has cost [by its own count](#rendering-a-scene): so far, with `counted_final` `false`, for a job that runs, and in the end, with `counted_final` `true`, for a job that has ended and kept it. Both are `null` for a job on the local machine, and for a job that ended and kept none. It is one more question to Modal for each listed job that runs there, one listing of `costs/`, and one read for each listed job that has a cost there.
- **20 jobs at the most,** or as many as `--limit` says. `more` is `true` when the storage holds more than were listed.
- **`--running` leaves out the jobs that have ended:** those that are `done`, `failed` or `cancelled`. The limit then counts among the jobs that are left.
- **The jobs of one storage.** Those of another Modal Volume or folder are listed with `--storage`.
- **A job that was removed is not listed.** Modal [removes a job with its files](DEVELOPMENT.md#expiry-of-old-jobs) after the days its storage keeps jobs, 30 unless `--keep-days` set another number.
- **A job whose `job.json` cannot be read** is under `unreadable`, with its `job_id` and the reason in `why`, and the other jobs are listed as they are.
- **A job whose process is gone** reads as `rendering` until [the sweep](DEVELOPMENT.md#the-sweep) has ended it, as in `berd status`.
- **How it reads the storage.** One listing of `jobs/` tells which jobs there are, when each was submitted and which have ended. Then the `job.json` of each job that is listed is read, its `estimate.json` where it has one, and its count or its kept cost, eight jobs at a time. A job that is not listed is not read.
- **Not run on Modal.** On 29 December 2026 it ran against storage folders and against the stand-ins of the tests for the other storages. The listing of a Modal Volume names every frame of every job in it, and how long that takes on a Volume with many jobs is not measured.
- **There is no tool for it.** See [As MCP tools](#as-mcp-tools).

### What runs on Modal now

`berd running` shows what runs on Modal now, in the workspace of the token, and what it costs a minute at the most: the jobs that have not ended, of every storage, and the workstations. It answers whether anything still costs money. It needs the Modal token, and takes no `--storage`.

```console
$ berd running
{
  "jobs": [
    {
      "job_id": "bf19bae50247",
      "storage": "modal://berd",
      "state": "rendering",
      "frames_done": 10,
      "frames_total": 48,
      "seconds_left": 61,
      "workers": {
        "rendering": 3,
        "asked": 4
      },
      "gpu": null,
      "max_cost": 1.0,
      "estimated_cost": 0.0421,
      "counted_cost": 0.0162,
      "dollars_per_minute_at_most": 0.0634
    }
  ],
  "jobs_not_read": [],
  "workstations": [
    {
      "workstation": "ws-3f9a1c0b",
      "sandbox_id": "sb-Wq1fR7nD3kYt",
      "state": "running",
      "gpu": null,
      "ends_at": "2026-12-29T22:40:00+00:00",
      "dollars_per_hour": 0.38,
      "dollars_per_hour_every_core_busy": 2.65,
      "stop": "berd down --name ws-3f9a1c0b"
    }
  ],
  "dollars_per_minute_at_most": 0.1076,
  "nothing_runs": false
}
```

- **The jobs are those Modal still has,** read from [the register of the app](DEVELOPMENT.md#the-sweep): the jobs of every storage, whichever one `BERD_STORAGE` names on the machine. Each has `job_id`, `storage`, and `state`, `frames_done`, `frames_total`, `seconds_left`, `workers`, `gpu`, `max_cost`, `estimated_cost` and `counted_cost` as [`berd status`](#rendering-a-scene) gives them.
  - **A job that has just ended can still be there,** as `done`, `failed` or `cancelled`: a job leaves the register once it is closed on Modal. A job that was cancelled and whose process Modal did not stop stays there too, and may still render.
- **`dollars_per_minute_at_most` of a job** is its job process and each worker that renders now, at the price [its cost limit counts them at](DEVELOPMENT.md#limits-of-a-job).
  - **A worker without a GPU costs far less than that.** The limit counts it at the 20 cores it may use, and Modal bills the cores it does use. A worker with a GPU counts at what Modal bills for it.
  - **A job that names several cards** counts each worker at the dearest of them.
  - **A job that makes its video** costs its job process alone, and a job in another state has `null`.
- **`jobs_not_read`** has each job Modal still has and whose files could not be read, with `job_id`, `storage` and the reason in `why`. Such a job may still render.
- **The workstations are the sandboxes of the app `berd-workstations`,** whichever machine started them. Each has its name in `workstation`, its `sandbox_id`, its `gpu`, `ends_at`, the two prices of an hour [as `berd up` prints them](#workstation-on-modal), and in `stop` the command that stops it.
  - **`state` is `starting`** for a workstation Modal lists and whose session could not be read within 20 seconds, as one that waits for its machine. Its other fields are `null`, and it adds nothing to the sum.
  - **A workstation that an earlier `berd` started** wrote no name into its session, so `workstation` and `stop` are `null` for it. `berd down` on the machine that started it stops it, and it ends by itself 8 hours after its start at the latest.
- **`dollars_per_minute_at_most` of the answer** is the jobs and the workstations together, each workstation with every core busy.
- **`nothing_runs`** is `true` when Modal has no such job and no workstation.
- **A job on the local machine is not here.** It costs nothing on Modal. [`berd jobs --running`](#the-jobs-of-a-storage) lists it, with the storage folder it is in.
- **Every question waits for Modal a bounded time:** 60 seconds for the jobs and for the list of the workstations, after which the command says `Modal did not answer within 60 seconds when the jobs that have not ended were looked for. Try again.` and exits 1.
- **Not run on Modal.** On 29 December 2026 it ran against stand-ins for Modal. Not seen there: what Modal lists as the sandboxes of the app, and the read of the session of a workstation that another machine started.
- **There is no tool for it.** See [As MCP tools](#as-mcp-tools).
- **In code.** `what_runs` in `berd.what_runs`. The start command of a workstation writes the name into its session file, beside its size and its card.

### Stopping everything on Modal

`berd stop --all` stops what [`berd running`](#what-runs-on-modal-now) shows: it cancels every job on Modal that has not ended, as `berd cancel` does, and stops every workstation, as `berd down` does. It is for the moment when something costs money and it is not clear what. It needs the Modal token, and takes no `--storage`.

```console
$ berd stop --all
{
  "jobs_stopped": [
    {
      "job_id": "bf19bae50247",
      "storage": "modal://berd",
      "state": "cancelled"
    }
  ],
  "workstations_stopped": [
    {
      "workstation": "ws-3f9a1c0b",
      "sandbox_id": "sb-Wq1fR7nD3kYt"
    }
  ],
  "not_stopped": []
}
```

- **Everything in the workspace of the token.** The jobs of every storage and the workstations of every machine. In a workspace that several people use, that is their jobs and their workstations too.
- **`--all` has to be said.** `berd stop` alone stops nothing, says `the following arguments are required: --all` and exits 2. One job is stopped with `berd cancel <job id>`, and one workstation with `berd down`.
- **A cancelled job stays cancelled.** It keeps the frames it has, and nothing renders the rest: a new job of the snapshot renders every frame again. `state` is `cancelled`, or `done` for a job that had its video by then, which stays as it is.
- **What is open in a workstation is lost,** unless a snapshot of it was saved.
- **What could not be stopped is in `not_stopped`,** with the reason in `why`: a job with its `job_id` and `storage`, a workstation with its name and its `sandbox_id`. The command then also says on stderr how many were left, as `berd stop: 1 job was not stopped and may still run and cost: not_stopped says why. Run `berd stop --all` again.`, and exits 1. The same command tries them again, and what is stopped already stays stopped.
  - **A job whose storage cannot be read** is left so. Where its files cannot be read for good, [`berd deploy --stop-jobs`](DEVELOPMENT.md#the-modal-backend) ends it by stopping the app.
- **It first asks Modal what runs, and stops nothing until it knows.** When Modal does not answer within 60 seconds, it says `Nothing was stopped. Try again.` and exits 1. After that each stop gets 60 seconds of its own.
- **A job on the local machine is not stopped.** It is not on Modal and costs nothing there: `berd cancel <job id>` stops it.
- **The app that renders stays deployed,** so the next submit starts at once. It costs about a cent a day when nothing renders.
- **Not run on Modal.** On 29 December 2026 it ran against stand-ins for Modal, and cancelled jobs in storage folders for real.
- **There is no tool for it.** See [As MCP tools](#as-mcp-tools).
- **In code.** `stop_all` in `berd.stop_all`.

### What was spent on Modal

`berd cost` shows what was spent on Modal in a period, as two figures: what Modal billed the workspace of the token, and what the jobs of the storage cost by their own count. It takes the `--storage` and the `BERD_STORAGE` of the other commands, for the jobs it counts.

```console
$ berd cost --for this-month
{
  "from": "2026-12-01T00:00:00+00:00",
  "to": "2027-01-01T00:00:00+00:00",
  "billed_by_modal": {
    "read_at": "2026-12-29T15:06:40+00:00",
    "jobs": 11.82,
    "workstations": 2.4,
    "rest_of_the_workspace": 0.39,
    "by_app": {
      "berd": 11.82,
      "berd-workstations": 2.4,
      "another-app": 0.39
    },
    "by_resource": {
      "A10": 8.7,
      "CPU": 3.51,
      "RTX-PRO-6000": 1.1,
      "Memory": 0.91
    },
    "by_day": [
      {
        "day": "2026-12-28",
        "jobs": 1.23,
        "workstations": 0.0,
        "rest_of_the_workspace": 0.0
      }
    ],
    "month": {
      "metered": 14.61,
      "adjustments": {
        "Plan credits": -14.61
      },
      "billed": 0.0
    }
  },
  "not_billed_why": null,
  "counted_by_berd": {
    "storage": "modal://berd",
    "jobs": 37,
    "cost": 13.05,
    "not_final": 1
  }
}
```

The amounts and the names under `adjustments` are an example, and `by_day` is cut to one day.

- **`--for` names the period:** `today`, `yesterday`, `this-week`, `last-week`, `this-month`, `last-month`, or a month as `2026-12`. Without it, the month that runs. Days and months begin at midnight UTC, as the days of Modal's billing do, and a week on Monday. `from` and `to` are the period; for one that still runs, `to` lies ahead. A month that has not begun is refused.
- **`billed_by_modal` is Modal's billing report for the period,** in US dollars, read with the token.
  - **`jobs`** is the app that renders, `berd`. **`workstations`** is the app `berd-workstations`. **`rest_of_the_workspace`** is everything else that ran in the workspace, which `berd` did not start.
  - **`by_app`** has every app of the workspace with what it was billed, the dearest first. **`by_resource`** is what the two apps of `berd` were billed for: each kind of GPU, `CPU` and `Memory`, as Modal names them. **`by_day`** has the three sums for each day Modal has a row for.
  - **`month`** is there for a whole month, which `this-month`, `last-month` and a named month are: what Modal metered, its adjustments, as the credits of the plan, and what it billed. For another period it is `null`: Modal sums whole months only.
  - **The figures are behind.** Modal's rows were some minutes behind when they were read on 27 November 2026, and stood still once they had settled. `read_at` says when this reading was made. A figure of the day that runs rises while things run.
- **When Modal does not give the billing,** `billed_by_modal` is `null` and `not_billed_why` says why, and the command still tells `counted_by_berd` and exits 0. By Modal's pages on the roles of a workspace, a token reads the billing when its user is an Owner or a Manager of the workspace, or has the role Billing viewer. A token Modal does not accept at all ends the command with the line about the sign-in.
- **`counted_by_berd`** is the jobs of the storage that ended in the period, by [what each kept as its cost](#rendering-a-scene) in `costs/<job id>.json`: how many, what they cost together, and how many of them are `not_final`, ended by Modal and not by their own process.
  - **It is a ceiling.** The count of a job is at or above its bill, and far above it for a job without a GPU, so `cost` here is not expected to equal `jobs` above.
  - **It leaves out** a job that still runs, which [`berd running`](#what-runs-on-modal-now) shows; a job that ended before `berd` kept what a job cost; the workstations; and the jobs of another storage, which `--storage` names. A job on the local machine costs nothing on Modal.
- **Why two figures.** Modal bills by app and by hour, and never by job. `berd` counts by job, and at the most. The bill says what was paid, and the count says which jobs it went to.
- **Not run on Modal.** On 29 December 2026 it ran against stand-ins that answer with the types of Modal's client. Not seen on Modal:
  - **What a row names its app with.** `jobs` and `workstations` are the rows whose description is the name of the app, and for the app that renders also the rows that carry its tag. `by_app` shows every row under that description, so a split that misses shows there.
  - **Whether the day that runs is in the report.** The period is asked for as Modal's own `modal billing report --for today` asks for it.
  - **Whether the storage of a Volume and the network come as rows.**
  - **Which tokens Modal refuses, and with which words.**
- **There is no tool for it.** See [As MCP tools](#as-mcp-tools).
- **In code.** `spend` in `berd.spend`.

### A scene file to a video in one command

```bash
berd render launch.blend
berd render launch.blend --gpu
```

`berd render FILE` does for a `.blend` file of this machine what `berd snapshot --scene FILE`, `berd submit`, `berd status` and `berd video` do one after another, and no id is copied from one command to the next. It is for a person at a terminal who has a scene file and wants its video. It takes every option of `berd submit`, with the same defaults, and `--force` as `berd snapshot` does.

```console
$ berd render scene.blend --frames 1-8 --resolution 1920x1080 --samples 256
Saved snapshot 453f6b2635cd of /home/ada/film/scene.blend: frames 1 to 12 at 192 by 108, rendered with Cycles.
Job d3d2e07d9896 renders frames 1 to 8 at 1920 by 1080 on this machine.
0 of 8 frames
1 of 8 frames
2 of 8 frames, about 49 s left
…
7 of 8 frames, about 5 s left
8 of 8 frames, making the video
Job d3d2e07d9896 is done: 8 frames in 1 min 6 s. `berd fetch d3d2e07d9896` brings the frames and the video into a folder, and `berd video d3d2e07d9896` prints a link to the video again.
file:///home/ada/berd/jobs/d3d2e07d9896/video/render.mp4
```

- **The last line is the link, and it is all that goes to stdout.** Every line before it goes to stderr, so `link=$(berd render scene.blend)` holds the link and nothing else. The link is the one `berd video` gives: to a file for a storage folder, and for a Modal Volume an address that lasts an hour.
- **How far the job is comes at most every 5 seconds,** and only when it differs from the line before: the frames that are done, how long a chunk has waited for a worker while none renders, about how long is left, and on Modal about what the whole job costs, from the moment the job has worked that out. The line of a job on Modal names its workers, its card and its cost limit: `Job 81576b65a29b renders frames 1 to 48 at 1920 by 1080 on Modal, on up to 4 workers with a GPU, RTX-PRO-6000. It is stopped before it costs more than $1.00.`
- **A job that fails or is cancelled has no video.** The command then ends with `berd render: Job d3d2e07d9896 has no video: it failed after 3 of 8 frames.` and what the job said, and exits 1. The snapshot stays in storage, and its id is in the first line: `berd submit` starts another job of it.
- **Ctrl-C stops the job.** The command says `Stopping job d3d2e07d9896, because Ctrl-C ended the command.`, cancels the job as `berd cancel` does, says `Job d3d2e07d9896 is cancelled.` and then ends as [every command does at Ctrl-C](#rendering-a-scene). So nothing renders on, and nothing is billed on, after the command has ended. A job that is to go on while nobody waits is started with `berd submit`, which returns at once. Tried on a cloud machine on 28 December 2026, with a job of 250 frames that rendered on that machine: within 4 seconds of the key the job was cancelled and the command had ended with the exit status 130, and no frame came after that.
- **A machine without Blender gets it by this command.** The snapshot of a scene file is saved by a Blender of this machine, the one `berd` is pinned to. When `BERD_BLENDER` names none, `berd` has installed none and `blender` on `PATH` is not that version, the command says `This machine has no Blender 5.2.5, which saves the snapshot of a scene file. Fetching it in the background: a download of 366 MB.` and runs what [`berd blender install`](#installing-blender) runs, with its lines: the source it tries, why it skips one, how far the download is. Then it says `Blender 5.2.5 is in place.` and goes on. The next render finds that Blender and fetches nothing.
  - **It comes while Modal's sign-in waits for the browser,** when the command does both: the fetch starts first, and the sign-in does not wait for it. Its lines are held back until the sign-in is done, so they do not run through Modal's, and come after `Signed in to Modal.`
  - **A render that cannot sign in fetches nothing:** where there is no terminal, the command ends with its line about the token before any download starts.
  - **A fetch that fails ends the command** before anything is saved, with the lines of the install and then `Blender 5.2.5 did not get in place, so nothing saves the snapshot of the scene file. The lines above say why. The same command tries again, and BERD_BLENDER names a Blender 5.2.5 that is on this machine already.` That is also a Blender that is in place and does not start, for which the install names the system libraries to install.
  - **Ctrl-C, or a sign-in that fails, ends the fetch too.** The archive that was half there is removed, as when `berd blender install` is stopped.
  - **A `blender` on `PATH` of another version is passed over,** as `berd setup` does: a job on Modal renders a snapshot only with the version that saved it. `berd snapshot --scene` still takes that Blender.
  - **Tried on 28 December 2026** on a cloud machine with 8 cores, ffmpeg, an empty data folder and no Blender: `berd render scene.blend --frames 1-2` took 38.6 seconds from the command to the link of a video rendered on that machine, most of it the download, which came at about 18 MB a second from the first mirror. Ctrl-C six seconds into another run ended the command with the exit status 130 within 3 seconds; the 79 MB that had come were gone and no process was left. Not tried: a Mac, and the fetch beside a real sign-in; the tests run both against stand-ins.
- **On a machine with no Modal token, `berd render --gpu` signs in to Modal by itself.** A job gets a GPU only on Modal, so the command first says `This machine has no Modal token, and a job with a GPU renders on Modal. Signing in to Modal in the browser: the render goes on once that is done.` and starts Modal's own sign-in, the one `berd setup` starts. It opens a page in the browser, or prints its address where it can open none. Once the page is done, Modal writes the token to its config, `~/.modal.toml`, the command says `Signed in to Modal.` and goes on: the snapshot goes to the Modal Volume `berd`, and the first job of a workspace [deploys the app that renders](DEVELOPMENT.md#the-modal-backend), which takes about a minute. No `berd setup`, no token command and no second run is needed, and the next render finds the token and asks nothing.
  - **The same holds for a render whose storage is a Modal Volume,** with `--storage modal://<name>` or `BERD_STORAGE`, with or without `--gpu`.
  - **Without `--gpu` and without a storage setting, nothing signs in:** the scene renders on this machine, as [the table](#where-a-job-renders) has it. With a folder as storage, `--gpu` is refused as for `berd submit`.
  - **What the sign-in shows goes to stderr,** so stdout still holds only the link.
  - **It signs in only at a terminal:** the keyboard and stderr must be one, whatever stdout is. Where there is none, as for an agent or a script, the command starts no sign-in, saves nothing and exits 1 with one line: ``No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not both set in the environment berd was started with, and Modal's config holds none. This command needs one, because a job with a GPU renders on Modal. At a terminal, `berd render` signs in to Modal with the browser by itself. Where there is no terminal, set MODAL_TOKEN_ID and MODAL_TOKEN_SECRET. Without --gpu and without a token, the scene renders on this machine.``
  - **A sign-in that does not end with a token** ends the command with `The sign-in to Modal did not end with a token, so nothing was saved and nothing renders. The same command signs in again.` That is a page that was closed, Ctrl-C while it waited, or no connection to Modal.
  - **With one of the two variables set, or one set and empty,** it starts no sign-in and names the variable, as [every command does](#where-a-job-renders): Modal's client would read the variable before the token of the sign-in.
  - **A token that Modal refuses is not replaced.** The command then ends with the line every command has for it, which names `berd setup`.
  - **Not tried on Modal.** The sign-in was run on 28 December 2026 with a stand-in for Modal's program, and once for real on a cloud machine without a network, where Modal's program said `Error: Could not connect to the Modal server.` and the command ended with the line above. What a new account sees in the browser, and what a job with a GPU says in a workspace that has no payment method, are not known.
- **A scene that is not ready is not rendered,** as for a snapshot: the command names what it found and ends with `Fix the scene, or render it as it is with --force.` Nothing is stored then.
- **There is no tool for it.** An AI client waits in steps, with `save_snapshot`, `submit_render` and `job_status`: see [As MCP tools](#as-mcp-tools).

### A snapshot of a scene file

```bash
berd snapshot --scene launch.blend
berd submit <snapshot id>
```

`berd snapshot --scene FILE`, or `scene` of the tool `save_snapshot`, saves the snapshot of a `.blend` file of this machine, where `berd snapshot` alone saves the scene that is open in a Blender. No Blender has to be open and the machine needs no display. It is for a person or an agent who has a scene file and wants it rendered as it is. From the snapshot on nothing differs: `berd submit`, `berd status`, `berd preview`, `berd video`.

```console
$ berd snapshot --scene shots/launch.blend
{
  "snapshot_id": "ea7b5f7801c2",
  "created_at": "2026-11-30T12:15:45+00:00",
  "blender_version": "5.2.5",
  "source": "/home/ada/film/shots/launch.blend",
  "scene": "Scene",
  "engine": "CYCLES",
  "frame_start": 1,
  "frame_end": 124,
  "frame_step": 1,
  "frame_rate": 24,
  "resolution": [
    4096,
    3072
  ],
  "size": 65892443,
  "sha256": "c2e77007b911a9493b52c835239e62b3502eb5ae87592cbf434a93fcd99568e6",
  "findings": []
}
```

- **What opens the file.** A Blender of this machine, started in the background for this one snapshot and gone after it: the one `BERD_BLENDER` names, then the one [`berd blender install`](#installing-blender) installed, then `blender` on `PATH`. It opens no window and needs no display. It starts with Blender's factory settings, so the preferences and the add-ons of the user play no part.
- **The scripts of the file stay off.** A scene file can carry Python that Blender runs by itself: a text that registers, a driver that runs Python, a style module of Freestyle. `berd` opens the file with its scripts off and says so itself, so none of them runs, also in a Blender that was told to run a file's scripts. The check [`scripts`](DEVELOPMENT.md#pre-flight) of the snapshot names such a scene. [How that is held](DEVELOPMENT.md#scripts-of-a-scene-file).
- **The snapshot is the one of the open scene.** The Blender in the background saves the copy of the scene that an open Blender saves, with the same code. From that copy on there is one way for both: the same packing of the files the scene uses, the same [pre-flight check](DEVELOPMENT.md#pre-flight), the same manifest. `--project` and `--force` mean what they mean without `--scene`. `source` in the answer is the path of the file.
- **It is the file as it is on disk.** Changes that are open in a Blender and not saved are not in it. The file is not changed, and nothing is written beside it.
- **The scene that renders** is the one that was in Blender's window when the file was saved, as when Blender opens the file.
- **No open Blender and no workstation is asked,** also when one is open, or `BERD_WORKSTATION` names a workstation. The storage is the one of every command: with a Modal token and nothing else set, the snapshot goes to the Modal Volume `berd`, and its job renders on Modal. See [Where a job renders](#where-a-job-renders).
- **A machine without a Blender** gets one line and nothing is stored: ``berd snapshot: Blender was not found as 'blender', and a snapshot of a scene file is made by a Blender on this machine. Run `berd blender install`, which installs the Blender berd is pinned to, or set BERD_BLENDER to a Blender executable.`` That is so on [a machine that only uses Modal](#a-machine-that-only-uses-modal), where `berd setup` downloaded none and [says in its last line](#setting-up-a-machine) what brings one. `berd blender install` is 366 MB for Linux, and 1.2 GB on disk.
- **Take the pinned Blender.** A snapshot renders with the Blender version that saved it, and a job on Modal has workers with the pinned version. A file that an older Blender saved goes into the snapshot as the Blender that opens it reads it; the file itself stays as it was.
- **Errors,** each on one line, with exit 1 and nothing stored:

  | When | The command says |
  | --- | --- |
  | The path is no file | `berd snapshot: <path> is not a file on this machine, so there is no scene to save a snapshot of.` |
  | Blender does not open the file | `berd snapshot: Blender did not open <path>. It said:` and what Blender said, such as `File format is not supported in file "<path>"` |
  | The pre-flight check finds an error | Every finding, as for the open scene. `--force` and `force` save anyway |

- **A job that was stopped at its estimate** gets its short job from the same snapshot, as [the steps](#an-agent-with-only-a-modal-token) say: `berd submit <snapshot id> --frames 1-24 --resolution 50%`. No Blender has to be open for it, and the file is not read again.
- **Measured on 30 November 2026,** on a cloud machine with 8 cores and no display, with a scene file of 66 MB that has its images packed, 124 frames at 4096 by 3072 with Cycles: `berd snapshot --scene` took 2.7 seconds to a snapshot in a folder. The same file opened in a Blender with a window on a virtual display, and saved with `berd snapshot`, took 5.1 seconds. Both snapshots name the same scene, engine, frames and size and have no finding. A frame rendered from each, at a tenth of the size, differed in 9 to 14 of 376,689 values, by one step of 255. Renders of one snapshot differed from each other in 6 to 11.
- **Not shown:** macOS. The tests run this path on Linux with the pinned Blender; on a Mac the same Blender is started the same way, and that has not run yet.
- **In code.** `operations.snapshot` with `scene`, which calls `save_snapshot_of_file` in `berd.core.snapshot`: see [Snapshot](DEVELOPMENT.md#snapshot).

### A job on a GPU

`berd submit <snapshot id> --gpu`, or `gpu` of the tool `submit_render`, gives a job on Modal workers with a GPU, an NVIDIA RTX PRO 6000. `--gpu L40S` or `--gpu A10`, or `gpu` set to that name, gives it another card: see "Which card" below. Without it a job renders on workers without a GPU: no job gets a GPU unless its submit says so.

```console
$ berd submit 81576b65a29b --gpu
{
  "job_id": "bf19bae50247",
  "snapshot_id": "81576b65a29b",
  "frame_start": 1,
  "frame_end": 48,
  "frame_rate": 24,
  "max_workers": 4,
  "max_cost": 1.0,
  "gpu": "RTX-PRO-6000"
}
```

- **When to use it: for a scene that renders with Cycles or EEVEE.** Measured on Modal on 27 November 2026, a frame at 1920 by 1080:
  - **Cycles,** 256 samples, denoised: 2.7 seconds on a GPU worker, 124 seconds on a CPU worker of 8 cores. A job of 48 such frames on four GPU workers took 100 seconds from the submit to the link of the video, and Modal billed $0.21 for it.
  - **EEVEE,** the scene Blender starts with, 64 samples: 0.20 to 0.31 seconds on a GPU worker, 6.3 seconds on a CPU worker. Blender draws there with the OpenGL of the card, not in software. The first frame of a new worker was there 8.8 seconds after Blender started.
  - **An EEVEE job,** measured on 28 November 2026: 48 such frames on two GPU workers were all stored 28 seconds after the first worker began. A worker stores the frames that came while it stored the last ones together, so the card sets the pace: a frame every 0.20 to 0.25 seconds.
  - **Not measured for EEVEE:** a scene with more in it than the one Blender starts with.
- **How many workers an EEVEE job on a GPU wants: few.** Each worker is a GPU container of its own, and the figures are of 28 November 2026, for the scene Blender starts with at 1920 by 1080, in chunks of 8 frames.
  - **A worker that has rendered** has a chunk done in about 4 seconds: two frames a second.
  - **A new worker** takes 14 to 16 seconds for its first chunk, about 11 seconds more than for a later one. Those seconds are billed at the GPU's price, about $0.01.
  - **Modal does not always have a GPU container at once.** The chunks of one job waited 15 and 23 seconds for theirs, and those of another 164 seconds. While they wait, the status of the job says so in [`waiting_for_a_worker`](#rendering-a-scene).
  - **So a further worker pays when it saves more seconds than the 11 or more it takes to start.** Worked out from these figures: the second worker from about 50 frames, the third from about 150, the fourth from about 300.

    | Frames | 1 worker | 2 workers | 4 workers, the default |
    | --- | --- | --- | --- |
    | 48 | 35 s | 23 s; 28 s were measured | 17 s, for half as much GPU time again as with 2 |
    | 250 | 136 s | 74 s | 42 s |

    The seconds are from the first worker's start to the last frame, worked out as 11 seconds for the start and half a second a frame, shared among workers that all start at once. Only the 28 seconds were measured.
  - **Set it** with `--max-workers`, as in `berd submit <snapshot id> --gpu --max-workers 1` for a short EEVEE job. `berd mcp` has no argument for it: `submit_render` takes what `BERD_MAX_WORKERS` says where the server runs, and 4 without it.
  - **A frame that takes longer makes a further worker pay sooner.** For Cycles a chunk takes 13 seconds or more on a GPU worker, and a new worker 2 to 11 seconds longer for its first, so the default of 4 fits there.
- **Which card: the RTX PRO 6000, unless the submit names the L40S or the A10.** `berd submit <snapshot id> --gpu A10`, or `gpu` of the tool set to `"A10"`. `--gpu` alone, `--gpu RTX-PRO-6000` and `gpu` set to true are the same. The name is taken in any case of its letters, and with spaces where it has hyphens: `--gpu "RTX PRO 6000"`, in quotes on the command line, and `gpu` set to `"RTX PRO 6000"` are the `RTX-PRO-6000` too. The job's `gpu` is always written `RTX-PRO-6000`. A name that is no card is refused with the three that are, before a job is made. Measured on Modal on 30 November 2026, the same frame of a Cycles scene at 2048 by 1536 on each card, and whether Modal had the card in two runs an hour apart. The price for the frame is its path tracing at the card's price on Modal's pricing page of 29 December 2026:

    | Card | Path tracing | Kernels, the first time | The card's price for the frame | Came, in the first run | In the second |
    | --- | --- | --- | --- | --- | --- |
    | `RTX-PRO-6000` | 27.6 s | 81 s | $0.026 | After 4 to 18 minutes, 7 of 10 | None in 75 seconds |
    | `L40S` | 37.9 s | 67 s | $0.021 | Within 10 seconds | After 5 minutes 50 seconds |
    | `A10` | Not measured on this frame | About 80 s | Not measured | Not asked for | Ten within 14 seconds |
    | B200 | 75.6 s | 503 s | $0.157 | Within 10 seconds | Within 57 seconds |
    | H100 | 79.4 s | 308 s | $0.095 | Within 10 seconds | Within 7 seconds |
    | H200 | 79.4 s | 327 s | $0.110 | Within 10 seconds | Within 7 seconds |

  - **The RTX PRO 6000 is the fastest.** Modal does not always have one: a job that asked for ten that day got seven, each after 4 to 18 minutes, and took 54 minutes where ten cards would have taken about 28. An hour later none came within 75 seconds.
  - **The L40S takes 1.4 times as long for a frame and costs a fifth less for it.** It came at once in the first run and after nearly six minutes in the second.
  - **The A10 is the card Modal had at once when the other two took minutes.** A job of `berd` on ten of them rendered that scene at 4096 by 3072 and 250 samples with OptiX: 102 seconds a frame, and 178 to 234 for the first frame of each worker, about 80 of them for its kernels. All 124 frames and the video were there 25 minutes 49 seconds after the submit, for $5.44. It was not measured on the frame of the table, and neither of the other two cards at 250 samples. Worked out from that job and one on the RTX PRO 6000 at other samples: it takes at least three times as long as the RTX PRO 6000 for a frame, at less than a third of the price a second, so it costs about as much for the frame or more. It has 24 GB of memory, where the L40S has 48 and the RTX PRO 6000 96; that scene took 5 GB on the card at 250 samples and up to 9.6 GB at its own.
  - **Several cards, in the order the job is to ask for them: `berd submit <snapshot id> --gpu RTX-PRO-6000,L40S,A10`,** or `gpu` of the tool set to `"RTX-PRO-6000,L40S,A10"`. Any of the three, in any order, each once. A name with spaces is taken here too, with the commas between the cards: `--gpu "RTX PRO 6000,A10"`.
    - **Each chunk is called with the first card. One that no worker has taken is called with the next as well, and stays called with the first,** and so on to the last.
      - **After 20 seconds, where more chunks wait for the card than workers have come with it:** the card is not coming, or too few of it. With all three cards named and none of the first two to be had, a chunk is called with the A10 40 seconds after its first call.
      - **After a minute, where as many workers have come as chunks wait, or more:** a few cards are late, and the workers that came take those chunks when their own are done. With the two looks at Modal's list that follow it, that is about 68 seconds.
      - **Why 20 seconds:** a card Modal had came within 20 seconds of its call in the jobs of 30 November 2026. A job of fifty workers that waited the minute for an L40S, of which seven came, took 7 minutes 2 seconds, a minute longer than on the A10 alone. Worked out for that job with this rule: about 6 minutes 11 seconds. Not run on Modal with it yet.
      - **What it costs:** a card that comes between 20 seconds and a minute finds its chunk with a slower worker and takes it over, so that slower worker was started for those seconds. And where the job has as many workers as the workspace may have GPUs at once, the slower workers fill those places about 50 seconds sooner, and a card of the first kind that comes after that is kept out until a faster worker takes a chunk over and a slower one is stopped.
    - **One worker renders a chunk: the one with the fastest card that has it.** A worker with an earlier card that comes, or one that is free, takes a chunk a later card renders; that later worker is then stopped, and the frames it has stored stay. A worker that has one frame of its chunk left keeps the chunk, and the calls for the earlier cards are ended. The order of the cards is taken for their speed, so name the faster card first.
    - **No more workers render at one time than the job asked for,** but for the seconds between the start of the faster worker on a chunk and the stop of the slower one, about two. The same when a first card joins later.
    - **A worker that is free takes its next chunk with the card it has,** so a job waits for a card once for each worker and not once for each chunk.
    - **A job may so render on several cards at once.** `gpu` in its status is what the submit named, as `"RTX-PRO-6000,L40S,A10"`. `rendered_on` names the card each range of frames rendered on, and both cards for a chunk that one worker began and a faster one ended.
    - **Each worker counts at the price of the card it has,** in the cost limit and in the estimate. A chunk that waits for a card costs nothing. The limit holds the allowance for each worker at the price of the dearest card named.
    - **The estimate takes every worker to render a frame as fast as the first chunk with three frames did,** whichever card that chunk had. With workers on a slower card the job takes longer than `estimated_seconds` says, and with workers on a faster one it is done sooner. `estimated_cost` is off by less, since the slower cards cost less a second.
    - **A first card that comes later is taken up through the whole job.** In the first round each chunk still has its call for that card. After that, while the job has chunks left and workers on a later card, it keeps a chunk called with the first card for each of them, ahead of its turn: no worker renders such a chunk, and it costs nothing.
      - **A container with the first card that comes takes such a chunk.** The job then has one worker more than it asked for, so the worker on the slowest card that started last is stopped, and its chunk waits its turn again with the frames it has stored. That costs the frame that worker had begun, once for each card that joins.
      - **A worker with the first card that has ended its chunk takes the next such chunk,** and takes none from a slower worker, once the calls of the first round are used up.
      - **A chunk that goes out where a worker on a later card ended one goes out with that card alone,** and that worker takes it at once.
      - **When no chunk is left to hand out,** the chunks that waited for the first card are called with the later cards as well, as places come free, and the last round goes as a job of one round does.
      - **The status** does not count a chunk that waits so in `waiting_for_a_worker`: no worker is asked for it that the job is short of.
      - **With three cards** a chunk waits so for the first alone.
      - **A job of one round, and a job whose first card came for every chunk, do what they did.**
      - **Worked out with stand-in workers:** ten workers, 240 frames, 24 seconds a frame on the first card and 100 on the second. Where ten of the first card come after 13 minutes, the job ends after 1,221 seconds; before, they rendered nothing and it ended after 2,486. Where three come after two minutes, it ends after 1,578 seconds, and 14 chunks are taken from a slower worker where 30 were. On Modal it has run without a GPU, with the two cards played by workers without one: a worker of the first card that came late took a chunk that waited so, and the slower worker that started last was stopped 4.3 and 5.4 seconds after that, in the two runs that were timed. Not run on Modal on real cards.
    - **The wait counts from the call of the chunk.**
    - **What it costs:** the frame a slower worker had begun is rendered again by the faster one, and that slower worker was started for the part it rendered. Both are counted, each at the price of its card.
    - **A chunk that fails on one card is left to the other cards it is called with.** A scene that needs more than the 24 GB of an A10 fails there after three tries, which the job pays for, and its chunk waits for the card with more memory. The job fails when a chunk has failed on every card it was called with, and `last_error` names each card and why.
      - **Name last a card the scene may not render on.** A chunk is called with a later card only when no worker of the cards before took it within a minute. A chunk that fails on the only card it is called with fails the job, as it does in a job that names that card alone: `--gpu A10,L40S` with such a scene fails on the A10, which comes at once.
      - **Each chunk finds out for itself.** When one card fails every chunk, each chunk that went on to it has its three tries there, and those workers hold places of the plan's GPUs meanwhile.
      - **A job whose chunk waits for a card that does not come** ends after [10 minutes](DEVELOPMENT.md#a-chunk-that-no-worker-starts-on) in which no worker of it rendered, and `last_error` then also says which card the frames had failed with and why.
      - **The status does not tell such a chunk from one that renders.** While it waits for its other card, `workers` counts it as rendering and `waiting_for_a_worker` leaves it out: the mark of the worker that failed is still in storage. The job process is not misled by it, and its log says `the call with the GPU A10 failed: …. The chunk stays called with the GPU L40S and is left to it`.
    - **Why `berd` does this itself.** Modal can take a list of cards itself, where a function is declared, for every job alike. Tried with 40 calls on RTX PRO 6000 then A10, it left 36 waiting for the first card and gave no A10. `berd` gives each job its cards, and the job process has to know the card of each worker, to count what it costs and to give it the kernels of its card. See [the next card of a chunk](DEVELOPMENT.md#the-next-card-of-a-chunk).
  - **A job that names one card waits for it,** and renders on with the workers that came. `waiting_for_a_worker` in the status says that chunks wait. A job that no worker comes for fails after [10 minutes](DEVELOPMENT.md#a-chunk-that-no-worker-starts-on). Name the A10 last, or alone, for a job that should start whatever Modal has. To change the cards of a job, cancel it and submit again; frames it has stored are not taken over.
  - **No other card is offered.** The B200, the H100 and the H200 have no ray-tracing hardware: a frame took 2.7 to 2.9 times as long as on the RTX PRO 6000 and cost 4 to 6 times as much, and they cost four to eight times as much a second as the A10. The T4 and the L4 came within seconds too, and nothing was rendered on them. The submit refuses such a name: `'H100' is not a card a job on Modal is given. Name RTX-PRO-6000, L40S or A10: those are the cards a render was measured on that have ray-tracing hardware. A GPU that is asked for without a name is the RTX-PRO-6000.`
  - **In a command the snapshot id goes before `--gpu`,** since `--gpu` takes the word after it for a card.
  - **Not measured:** a job submitted with `--gpu L40S` or `--gpu A10`. The frame of the table was rendered by a function of its own. The job on the A10 was a job of `berd` whose card a script set where `--gpu` now sets it, with chunks of 2 frames and workers that stay 20 seconds after a chunk. Nothing with EEVEE ran on either card. No job went on to a next card.
- **Not for Workbench.** It is not measured on a GPU worker, so the submit refuses it a GPU: `berd submit: The snapshot renders with Workbench, and a job is given a GPU on Modal for Cycles and EEVEE only: those two were measured there on a GPU, and no other engine was run on one yet. Submit the snapshot without a GPU, and it renders on CPU workers.` `engine` in the answer of `berd snapshot` says which engine a scene renders with.
- **Not for a job on this machine.** There the submit refuses it: `berd submit: A job is given a GPU where it renders on Modal, and this job would render on this machine, because its storage is a folder. Submit it without a GPU: on this machine a scene that is set to GPU compute renders on the GPU of the machine by itself. Or name a Modal Volume as the storage.` Nothing is written or started by either refusal.
- **The scene need not be set to GPU compute.** A job with a GPU renders a Cycles scene with OptiX on the GPU whatever the scene says, and denoises there. EEVEE has no such setting: it draws on the GPU of the worker. A scene that was set to the CPU gets a `note` in `rendered_on` that says so.
- **The status says it.** `gpu` in the answer of the submit and in `berd status` is the card the job asks for, `"RTX-PRO-6000"`, `"L40S"` or `"A10"`, or its cards in order with commas between them, and `null` for a job without one and for a job on this machine. `rendered_on` then names the device of each range of frames: `OPTIX` with the name of the card for Cycles, and `OPENGL` with the name of the card for EEVEE. `gpu` is what the job asked for, and `rendered_on` is what rendered. A job with a GPU has no `CPU` there: a frame that Cycles rendered without OptiX, or that Blender drew in software, is not stored, and the job fails with the reason in `last_error`, such as `Blender drew frame 1 in software, on CPU "llvmpipe (LLVM 19.1.7, 256 bits)", and not with the card`.
- **What it costs.** The cost limit of the job and its `estimated_cost` count a worker with an RTX PRO 6000 at $0.00101 a second, a worker with an L40S at $0.00062 and one with an A10 at $0.00035, against $0.00032 for a worker without a GPU. Those are Modal's list prices of 29 December 2026 for what a worker asks for; the one bill read for such a worker, on 27 November, was at the card's price then. So a job with a GPU reaches its limit about three times sooner in seconds, and far later in frames, by the frame times above. Without a GPU that price is for all 20 cores a worker may use. The cost limit, not `estimated_cost`, takes each minute of the workers that ended a minute ago or more at the cores Modal measured for them, down to $0.0001 where the scene keeps few cores busy, so a job of many minutes on such a scene is counted nearer its bill, and one under two minutes as before. Each worker with an RTX PRO 6000 also holds $0.015 of the limit for [the time its container is billed outside its chunks](DEVELOPMENT.md#limits-of-a-job), $0.061 for the four workers of a job; with an L40S it is $0.009 and $0.037, with an A10 $0.005 and $0.021. A job that is stopped at its estimate says in `last_error` that its frames rendered on workers with the GPU. In a job that names several cards, `estimated_cost` is worked out from the frames of the card that had frames first, and again by card when a chunk on another card has its frames. Until then it is too low where most of the job renders on a slower card: a job of 124 frames on two L40S and 48 A10 said $2.23 and was billed about $5.11; by card it would have said $4.79, when the first chunk on an A10 had ended, 280 seconds into its 419. The cost limit holds all the same.
- **Frames larger than 1920 by 1080 ask for more memory,** for the workers and for the job process that makes the video, and the cost limit and the estimate count it: a worker with a GPU at 4096 by 3072 counts 1% more for each second. See [memory of a job](DEVELOPMENT.md#memory-of-a-job).

### Where a job renders

The storage decides it, and nothing else does.

| Storage setting (`--storage` or `BERD_STORAGE`) | Modal token on the machine | Files are kept in | The job renders |
| --- | --- | --- | --- |
| None | Yes | The Modal Volume `berd` | On Modal |
| None | No | The folder `~/berd` | On this machine |
| `modal://<name>` | Needed | The Modal Volume `<name>` | On Modal |
| A folder | Either | That folder | On this machine |

- **A Modal token is the two variables `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or the token in Modal's config**, `~/.modal.toml`, where the sign-in of `berd setup`, of `berd render` or of `berd demo --cloud` and [`berd setup --store-token`](#an-agent-with-a-modal-token) put it. Both variables must be set and not empty. A variable that is set and empty is not the same as one that is not set: Modal's client reads a variable before its config, also an empty one, and then finds no token although the config holds one. `berd` reads the two variables the same way. It is the token the Modal client itself would use.
- **Without a token, every command and tool that needs Modal says the same line**, and asks Modal nothing: ``No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not both set in the environment berd was started with, and Modal's config holds none. `berd setup` in a terminal signs in to Modal with the browser. An agent sets MODAL_TOKEN_ID and MODAL_TOKEN_SECRET and runs `berd setup --store-token`, which stores the token in Modal's config; an AI client that is running then has to start its server again.`` That is `berd up`, `berd down`, `berd deploy`, every command and tool whose storage is a Modal Volume, `start_workstation` and `stop_workstation`, and `look`, `run_python` and `save_snapshot`, as tools and as the commands `berd look`, `berd python` and `berd snapshot`, when a workstation is named. With one of the two variables set, the line names the one that is missing, and the line of `berd setup` for Modal is the same: ``No Modal token was found: MODAL_TOKEN_ID is set in the environment berd was started with and MODAL_TOKEN_SECRET is not, and Modal's config holds none. Set MODAL_TOKEN_SECRET as well and run `berd setup --store-token`, or unset MODAL_TOKEN_ID and run `berd setup` in a terminal to sign in to Modal with the browser.`` With a variable that is set and empty, the line names that one: ``No Modal token was found: MODAL_TOKEN_ID is set in the environment berd was started with and is empty, which hides the token in Modal's config. Give MODAL_TOKEN_ID a value, or unset it; `berd setup` then says whether Modal is set up.`` The words about the config are there when the config holds a token, and with both variables empty the line names both. A token that Modal refuses reads `Modal refuses the Modal token berd found.`, then the same two ways to give one, then what Modal said.
- **Two commands sign in by themselves,** at a terminal: [`berd render`](#a-scene-file-to-a-video-in-one-command) with `--gpu` or with a Modal Volume as its storage, and [`berd demo`](#the-sample-on-modal) with `--cloud` or `--gpu`. Modal's sign-in then writes the token to Modal's config, and the row of a machine with a token holds from there on.
- **A machine with a Modal token and a Blender of its own renders on Modal.** `BERD_BLENDER`, `BERD_FFMPEG`, `--blender`, `--ffmpeg` and the Blender of `berd blender install` are for a job on this machine, and a job on Modal does not use them. The Blender that is open is still the one `berd snapshot` and `look` talk to.
- **To render on this machine although it has a token, name a folder:** `BERD_STORAGE=~/berd`, or `--storage ~/berd` on every command of the job.
- **A job stays where it was submitted.** `status`, `preview`, `video`, `fetch` and `cancel` find it only with the storage it was submitted with. A machine that gets a token later no longer sees the jobs in `~/berd` unless the folder is named.
- **The process that runs a job on Modal runs in Modal's region `us-east`,** in Virginia, where Modal's own servers are: every step of it goes through them, and placed in Europe or Asia it took two to four times as long, so the video came 20 seconds later. Modal charges 1.75 times its price for a container that is asked for in one region, and 3 times for one it does not end to take its machine back, which this process is, so that a job is not started over in the middle. Together that is 0.9 cents on a job of 100 seconds; the job's cost limit and `estimated_cost` count it. More in [the Modal app](DEVELOPMENT.md#the-modal-app).
- **The workers of a job without a GPU run in the United States or Europe:** they are asked for in Modal's regions `us` and `eu`. With no region, about one worker in five landed in the Middle East or Asia, where every step that stores something took several times as long: one such worker made a job of about 55 seconds take 85. Modal charges 1.15 times its price for that, and the job's cost limit and `estimated_cost` count it: a worker costs $0.00032 a second at the most, $0.002 more on that job. A chunk that no worker there took within 30 seconds is handed out again with no region, about 38 seconds after it was first handed out, so the regions cannot hold a job up. Workers with a GPU are asked for in no region: none of them has landed far away so far, and the regions would add 15 percent to every second of a GPU.
- **Rendering on Modal is billed to the Modal workspace of the token.** The first `berd submit` puts [the app that renders](DEVELOPMENT.md#the-modal-backend) into that workspace by itself, and the first `berd snapshot` makes the Volume.

### As MCP tools

`berd mcp` serves the same operations to an AI client as tools, next to [`look`](agent/README.md#look) and [`run_python`](#run_python), so a client without a shell can render too. Each tool calls the function its command calls.

| Tool | Command | Arguments | Returns |
| --- | --- | --- | --- |
| `save_snapshot` | `berd snapshot` | `scene`, `project` and `force`, all optional. With `scene`: [a snapshot of a scene file](#a-snapshot-of-a-scene-file) | The JSON object the command prints |
| `submit_render` | `berd submit` | `snapshot_id`; `frames`, optional: [the frames of a job](#the-frames-of-a-job); `resolution`, optional: [the resolution of a job](#the-resolution-of-a-job); `samples`, optional: [the samples of a job](#the-samples-of-a-job); `gpu`, optional: [a job on a GPU](#a-job-on-a-gpu) | The JSON object the command prints, at once |
| `job_status` | `berd status` | `job_id`; `wait_seconds`, optional | The JSON object the command prints |
| `fetch_preview_frame` | `berd preview` | `job_id`; `frame` and `size`, both optional | A JSON object with `job_id`, `frame`, `width` and `height`, then the JPEG as an image the model sees. No file is written |
| `fetch_video` | `berd video` | `job_id`; `expires_in_minutes`, optional | The JSON object the command prints |
| `cancel_job` | `berd cancel` | `job_id` | The JSON object the command prints |
| `start_workstation` | `berd up` | `scene`, `project` and `gpu`, all optional | The JSON object the command prints, or `"state": "starting"` while the start takes longer than a client waits. See [A workstation from the tools](#a-workstation-from-the-tools) |
| `stop_workstation` | `berd down` | none | The JSON object the command prints |

- **No tool waits for a render.** `submit_render` returns the job id, and the job goes on in the background, also after the client has closed the server. The client calls `job_status` to see how far it is.
- **`job_status` can wait, for 30 seconds at most.** With `wait_seconds` it answers when the state of the job changes, or when `estimated_seconds` and `estimated_cost` are there or change, and otherwise after that many seconds, with the frames done as they are then. So a client that follows a job on Modal has its estimate within about a second of the job. A frame that gets done does not end the wait, so a client follows a job with one call per half minute, also a client without a shell. A job that has ended is answered at once. The most is 30 seconds because an AI client gives up on a tool call that takes too long: the shortest such limit found for Cursor, Claude Desktop and Claude Code is 60 seconds, and the wait stays at half of it. A longer wait is refused. Without `wait_seconds` the tool answers at once, as before.
- **Errors.** A tool that cannot do its work returns an error with the reason its command prints, such as `Error executing tool submit_render: Blender was not found as 'blender'. Set BERD_BLENDER to the Blender executable. Without that setting, berd takes the Blender that `berd blender install` installs.` When the pre-flight check finds an error, `save_snapshot` saves nothing and returns every finding on a line of its own. Its `force` argument saves the snapshot anyway.
- **Settings.** The server takes one option, [`--workstation`](#the-blender-of-a-workstation-as-the-blender-of-berd-mcp). It reads `BERD_STORAGE`, `BERD_BLENDER`, `BERD_FFMPEG`, `BERD_MAX_WORKERS`, `BERD_MAX_COST`, `BERD_KEEP_DAYS`, `BERD_START_MINUTES`, `BLENDER_MCP_PORT` and `BERD_WORKSTATION` from its environment and falls back to the defaults of the commands. So it renders with the Blender that `berd blender install` installed when nothing names another one. With a Modal token it keeps the files on Modal and `submit_render` renders there, unless `BERD_STORAGE` names a folder; see [Where a job renders](#where-a-job-renders). An AI client starts the server with the environment its configuration gives it, which is not the one of a shell: a token that is only in the variables of a shell may not reach the server. The token in `~/.modal.toml` does, and [`berd setup --store-token`](#an-agent-with-a-modal-token) puts the token of the variables there.
- **Version.** The server tells a client the version of the `berd` package it runs from, as the version of the server `berd`. A client that shows the versions of its servers shows which `berd` answers. In a shell, [`berd --version`](#updating-and-which-berd-is-installed) prints it.
- **Where the files are.** The tools run on the machine `berd mcp` runs on. With a storage folder, the link of `fetch_video` is a `file://` address on that machine. With a Modal Volume it is an `https://` address that opens anywhere.
- **No tool fetches the frames and the video into a folder.** [`berd fetch`](#the-frames-and-the-video-in-a-folder) is a command only.
  - **A fetch takes longer than a client waits for a tool.** The frames of one job were 7 GB, and the shortest time found after which a client gives up on a call is 60 seconds. So a tool would have to start the fetch in the background, and further calls would have to follow it.
  - **A tool would put the files where the command puts them:** on the machine `berd mcp` runs on. An agent with a shell there runs the command, and sees its progress. An agent without one gives the user the command line.
  - **What an agent mostly needs it has:** the link of `fetch_video`.
  - **Every tool costs every client context.** The definitions are close to the number of characters they may take, as Size says below, and a draft of this tool's took 440.
- **No tool lists the jobs of a storage, what runs on Modal, or what was spent there.** [`berd jobs`](#the-jobs-of-a-storage), [`berd running`](#what-runs-on-modal-now) and [`berd cost`](#what-was-spent-on-modal) are commands only: an agent with a shell runs them, and `job_status` answers for a job whose id the agent has. A tool for any of them would cost every client context, as the one for a fetch would.
- **No tool stops everything.** [`berd stop --all`](#stopping-everything-on-modal) is a command only. It ends the work of everyone in the workspace, so it is for a person, or for an agent the user told to run it, and not one call away from a model. `cancel_job` and `stop_workstation` stop what the agent itself started.
- **Approval.** `job_status`, `fetch_preview_frame` and `fetch_video` are marked as read-only, like `look`. `save_snapshot` and `submit_render` are marked as changing nothing that exists, and `cancel_job`, `run_python`, `start_workstation` and `stop_workstation` as destructive: a start with a `scene` replaces what is open in the workstation, and a stop loses it.
- **Size.** The definitions of all ten tools together stay under 5,800 characters, so they cost a client little context. A test fails when they grow past that. They are at 5,769. The limit was 4,000 for the eight tools before the two of the workstation, which take about 800, 4,800 before `gpu` of `submit_render`, which takes 100, 4,900 before `gpu` of `start_workstation`, which takes 100, 5,000 before `waiting_for_a_worker` of `job_status`, which takes 73, 5,100 before `scene` of `save_snapshot`, which takes 162, 5,300 before `workers` of `job_status`, which takes 28, 5,400 with `frames` of `submit_render`, which takes 71, 20 of which came off the words of that tool, and it is 5,700 since `resolution` of `submit_render`, which takes 119. `samples` of `submit_render` takes 112 of that, and `max_cost` of `job_status` 7. It is 5,800 since `counted_cost` of `job_status`, which takes 72 with `counted_at` and `counted_final`. The schema of a tool's arguments is sent without the titles that the MCP SDK makes up from the names of the function and its arguments (`save_snapshotArguments`, `Project`): they say nothing the names do not say.
- **Order.** [The render-flow skill](agent/README.md#render-flow) teaches an agent which tool to call when, from the open scene to the video. [`berd skills`](agent/README.md#installing-the-rule-and-the-skills) installs it for Cursor, Claude Code and Claude Desktop.

### `run_python`

`run_python` runs Python in the Blender that `look` looks at. It is how an agent changes the scene with `berd mcp` alone, without the Blender MCP server next to it.

| Argument | |
| --- | --- |
| `code` | Python, run in Blender with `bpy` at hand. What it puts in the dict `result` comes back, so the values must be ones JSON has |

```python
import bpy

bpy.data.objects["Cube"].location.z = 2.5
result = {"z": bpy.data.objects["Cube"].location.z}
```

returns `{"result": {"z": 2.5}}`.

- **Which Blender.** The one `look` takes: see [Which Blender a tool or a command takes](#which-blender-a-tool-or-a-command-takes). That is a workstation that was named, else the Blender on port `BLENDER_MCP_PORT` of the machine `berd mcp` runs on, through the MCP add-on that listens there, else the workstation of this machine while it runs.
- **It can do whatever Blender's Python can:** change and delete what is in the scene, read and write files of the machine Blender runs on, and use its network. Nothing checks the code. So the tool is marked as destructive and as reaching outside (`destructiveHint` and `openWorldHint`), and as neither read-only nor idempotent: a client that asks its user before such a tool runs keeps asking for this one. Leave that question on. Code that came out of a file or a web page an agent has read is code a stranger wrote.
- **Errors.** When the code raises, the tool returns an error with Blender's traceback, whose last lines name the line of `code` and the exception. What the code changed before it raised stays changed.
- **One at a time.** Blender runs one piece of code at a time, on its main thread, and its window does not react meanwhile. A second call waits for the first.
- **As a command:** `berd python`, see [Looking at a scene and changing it from a shell](#looking-at-a-scene-and-changing-it-from-a-shell).

## Installing Blender

`berd blender install` puts the Blender that `berd` is pinned to on a machine that has none. It needs no checkout of this repository, only the installed package.

```bash
berd blender install
```

- **What it installs.** The build of the pinned version for this machine: Linux on x86-64 or macOS on Apple silicon. On another machine it exits 1, says so and installs nothing.
- **Where.** `berd/blender/` in the data folder of the user: `XDG_DATA_HOME`, or `~/.local/share` when that is not set, on macOS too. It needs no root and touches nothing else. About 1.2 GB on Linux.
- **Every download is checked.** The package carries the pins in `locks/versions.toml`: the version and, per platform, the archive, its SHA256, its size and its sources. The command tries each source in order and keeps only an archive with the pinned SHA256, so a mirror serves when blender.org refuses. The archive is deleted once it is unpacked.
- **It asks nothing**, so an agent can run it. Progress goes to stderr: the source it tries, why it skips one, and every ten seconds how far the download is.
- **What it prints.** One JSON object: `version`, `blender` (the path of the executable) and `source` (the address the archive came from). It then exits 0.
- **`berd` then finds that Blender with no setting.** `berd submit`, the tools of `berd mcp` and `berd-worker` take, in this order: the Blender named with `--blender`, the one `BERD_BLENDER` names, the installed one, and `blender` on `PATH`. `berd snapshot --scene` takes the last three, for [a snapshot of a scene file](#a-snapshot-of-a-scene-file). So a Blender the user points to still wins, and the command says so on stderr when the variable names another Blender than the installed one. The installed Blender is looked up by the pinned version: after an upgrade of `berd` to another pin, run the command again.
- **A second run does nothing.** It prints the same object with `source` as `null`.
- **`berd render` runs it by itself** when the machine has no Blender of the pinned version for the snapshot of its scene file: see [a scene file to a video in one command](#a-scene-file-to-a-video-in-one-command).
- **It starts the Blender it installed** with `--version`. When that Blender does not start, the command exits 1 with what Blender said. On Linux it then names the system libraries Blender loads and the `apt-get` line that installs them on Debian and Ubuntu. That line needs root, which the command never asks for. Blender stays installed, and a second run checks it again. The line also has `libegl1`, which Blender starts without and which EEVEE and Workbench draw with on a machine without a display; `berd setup` and `berd submit` say when Blender has nothing to draw with.
- **macOS.** The build is a disk image. The command mounts it with `hdiutil`, without showing it in Finder, copies `Blender.app` out with `ditto` and detaches it. Both tools are part of macOS. This path has not run on a Mac yet: the tests run it against stand-ins for the two tools.
- **Not installed:** ffmpeg, and a Blender for Windows.

### The add-on of `berd`

`look`, `run_python` and `berd snapshot` reach the Blender that is open through an add-on that listens on a port of the machine. `berd` brings one of its own:

```bash
berd blender addon
```

- **What it does.** It installs the add-on `berd` in Blender and switches it on, through Blender's own command for extensions (`blender --command extension install-file`). The add-on is three files of the package: a manifest and two scripts. Nothing is downloaded.
- **Which Blender.** The one `--blender` names, or else the one `berd` renders with: `BERD_BLENDER`, then the Blender that `berd blender install` installed, then `blender` on `PATH`. Blender keeps add-ons per user and per version, in its own settings folder, so every Blender of that version on the machine has it afterwards.
- **What the add-on does.** A Blender with a window listens on `127.0.0.1`, on the port in `BLENDER_MCP_PORT` (default 9876), from its start. It runs the Python that `berd` sends there and answers with the result, in the format of the MCP add-on of Blender Lab. It needs no online access in Blender's preferences, since it reaches nothing outside the machine. A Blender in the background, such as the one that renders a job, does not listen.
- **A port that is taken.** When another Blender, or another MCP add-on in the same Blender, holds the port, the add-on says so once in Blender's console and tries again every two seconds. `berd` works with whichever add-on answers on the port.
- **What it prints.** One JSON object: `blender` (the executable), `addon` (the folder the add-on is in) and `changed`. It then exits 0. When Blender does not take the add-on, the command exits 1 with what Blender said.
- **A second run does nothing**, and prints `changed` as `false`. The command starts Blender in the background to ask which add-ons it has, about a second, and installs only when the add-on is missing, switched off, or not the one this `berd` ships. So after an update of `berd`, the same command updates the add-on.
- **A Blender that is open** while the command runs has the add-on from its next start.
- **Switching it off.** In Blender, under Preferences, Add-ons, as any add-on. The port closes at once.
- **Whoever can connect to the port runs Python as the user.** That is every program of this machine, and no other machine: the port is open on `127.0.0.1` only. The MCP add-ons of Blender Lab and of `mcp-for-blender` work the same way. A request has to start with the JSON itself, which a web page cannot send: a browser puts the lines of HTTP first.
- **Licence.** Blender refuses an extension whose manifest names no licence. The manifest names GPL-3.0-or-later, the licence of Blender, whose Python API the two scripts import.

## Preview page

A local page that always shows the newest preview image, so the scene can be watched in a browser tab while the agent works on it.

```bash
"$(uv tool dir)/berd/bin/python" -m berd.preview_page <path>
```

That is the Python of a `berd` that uv installed: [the install](#installing) puts no command for the page on `PATH`. With pip it is `python -m berd.preview_page <path>` in the environment `berd` is in. In a checkout of the repository, `uv run python -m berd.preview_page <path>` starts the same page.

`<path>` is the folder preview images are written to, or one image file that is replaced in place. The command prints the address of the page, `http://127.0.0.1:8765/` unless `--port` picks another port.

The page shows the most recently modified PNG, JPEG or WebP and swaps in each new one once its file has stopped changing. It listens on `127.0.0.1` only. To watch from another machine, forward the port over SSH.

## Workstation on Modal

A workstation is a Blender with a window that runs in a [Modal](https://modal.com) sandbox, for a machine that has no Blender or no screen. Its window is seen in a browser tab.

```bash
berd up
berd down
```

`berd up` starts the workstation in the Modal workspace of [the Modal token of the machine](#where-a-job-renders), waits until Blender has opened its window, and prints:

```json
{
  "workstation": "ws-3f9a1c0b",
  "state": "running",
  "viewer": "https://<address>.w.modal.host/vnc.html?autoconnect=1&resize=scale&quality=3&_modal_connect_token=<token>#password=<password>",
  "watch": "https://<address>.w.modal.host/vnc.html?autoconnect=1&resize=scale&quality=3&view_only=1&_modal_connect_token=<token>#password=<password>",
  "ends_at": "2026-11-27T20:25:06+00:00",
  "idle_minutes": 10,
  "storage": "modal://scenes",
  "gpu": null,
  "dollars_per_hour": 0.38,
  "dollars_per_hour_every_core_busy": 2.65,
  "drawn_by": {"type": "CPU", "name": "llvmpipe (LLVM <version>, 256 bits)"},
  "renders_on": [{"type": "CPU", "name": "<name of the processor>"}],
  "note": null,
  "stop": "berd down --name ws-3f9a1c0b"
}
```

| Link | Opens |
| --- | --- |
| `viewer` | Blender's window in a browser tab, with the mouse and the keyboard |
| `watch` | The same window, to look at only. The workstation ignores input from whoever came in with this link |

`berd down` stops the workstation, waits until it has ended and prints `"state": "stopped"`, or `"state": "not running"` when there was none. What was not saved outside the workstation is lost.

| Option | Command | Default | Sets |
| --- | --- | --- | --- |
| `--name NAME` | both | `BERD_WORKSTATION`, then the name of this machine's workstation | Which workstation. Each name is a workstation of its own. 1 to 63 letters, digits, dots, dashes and underscores, with no dot first or last |
| `--gpu` | `berd up` | No GPU | Starts the workstation [with a GPU](#a-workstation-with-a-gpu) |

- **Each machine has a workstation of its own.** Without a name, `berd up` and `berd down` take the name of this machine's workstation: `ws-` and 8 random hex digits, made the first time one of them needs it and kept in the file `workstation-name` in berd's data folder (`$XDG_DATA_HOME/berd`, then `~/.local/share/berd`). So two users, or two agents on two machines with the same token, get two workstations without picking names, and `berd down` stops what `berd up` started on that machine.
  - Machines cannot be told apart by their host name: cloud machines made from one image all have the same.
  - **No name is made on a machine without a Modal token.** The commands and the two tools look for the token first, say the one line about it and write nothing, so the file is there only on a machine that could start a workstation. A name that is kept, or given with `--name` or the variable, is taken as before, and Modal is asked.
  - The file holds one line. A name written into it by hand is taken as it is. With something else in it, or when it cannot be written, the commands say so on one line and start nothing.
  - **When the file is lost,** the next command makes a new name, and the workstation of the old name can no longer be stopped without `--name`. It still ends by itself when nothing has been connected to it for 10 minutes, as every workstation does. `berd up` prints the name, and the Modal dashboard lists the sandboxes of the app `berd-workstations` by name.
- **Starting twice leaves one.** `berd up` for a name that is running starts nothing: it prints the links of the running workstation again, with the same passwords and a new token. Modal takes each name once, so of two `berd up` at the same moment one starts the sandbox and the other finds it.
- **With a GPU, while Modal has no machine with the card, the start waits and says so.** Modal does not always have a card at once. `berd up --gpu` then writes lines like these to stderr, and the JSON stays alone on stdout:

  ```console
  Modal has no machine with an RTX-PRO-6000 for workstation ws-3f9a1c0b yet. The start waits for one, which costs nothing, and gives up after 10 minutes. Ctrl-C ends it.
  Workstation ws-3f9a1c0b has waited 30 seconds for a machine with an RTX-PRO-6000.
  Workstation ws-3f9a1c0b has a machine with an RTX-PRO-6000 now.
  ```

  - **The first line comes after 10 seconds without a machine,** then one every 30 seconds, and one when the machine is there. A start that has its machine sooner says nothing.
  - **After 10 minutes without a machine the start ends itself.** It stops what it asked Modal for, so nothing can start later and be billed, exits 1 and says: `berd up: Workstation ws-3f9a1c0b never started: Modal had no machine with an RTX-PRO-6000 for it within 10 minutes, so the start was stopped. Nothing runs and nothing costs. Try again later, or start it without a GPU.`
  - **The wait costs nothing.** Modal bills no container until the workstation has its machine.
  - **Ctrl-C ends the start,** as [at any moment before its answer](#workstation-on-modal). `berd down` from another shell ends a start that waits, too; `berd up` then says that the workstation ended before Modal had a machine for it.
  - **Why 10 minutes.** On 28 November 2026 the start command of three workstations with a GPU ran 2, 32 and 59 seconds after `berd up --gpu` began, and the chunks of [jobs](#rendering-a-scene) with a GPU had their workers after 15 to 164 seconds. One start had no machine after 203 seconds, when it was stopped by hand. The start after it, begun 46 seconds later, had its machine 59 seconds on, which is 5 minutes after the first of the two began. 10 minutes is twice that, and what a chunk of a job gets for its worker.
  - **The 10 minutes count from the moment Modal is asked for the workstation.** The image is built before that. A first start, which builds it, has 15 minutes for that as before.
  - **Without a GPU no wait is told, and there is no limit of 10 minutes.** Modal's client asks for a workstation without a GPU in another way than for one with, and Modal answers that request at once: in 0.05 and 0.11 s when it was measured, before the workstation runs. So `berd up` without `--gpu` has no moment in which it knows that the workstation waits for a machine.
    - **If Modal had no machine for it,** the wait would by the client's code fall into the 3 minutes `berd up` gives Blender's window. After those it says that Modal did not answer, and stops the workstation as [every start that ends before its answer](#workstation-on-modal). That has not been seen: every start without a GPU had its start command running within 4 seconds.
  - **Not changed:** a `berd up` for a workstation that another `berd up` started and that still waits for its machine. It finds that workstation, waits up to 3 minutes for it without these lines, and then says that Modal did not answer.
  - **On Modal on 28 November 2026** `berd up` answered after 9.7 and 10.6 s and `berd up --gpu` after 8.9 s, with nothing on stderr: the times of before, where it was 11.1 to 12.3 s and 6.9 s at best. Building the image first took 0.2 to 0.3 s. In the run after it `berd up` answered after 8.2, 9.7 and 10.1 s, and once after 41.0 s, 33 s of them inside the workstation on one machine.
  - **A wait was seen on Modal later that evening:** no card came for 3 minutes. The first line came 15.6 s into `berd up --gpu`, then `has waited 35 seconds` and one every 30 seconds. A Ctrl-C at 180 s ended it with its one line; nothing was left and nothing was billed. In a second start a card came after 5 min 53 s of such lines, and the start wrote `Workstation … has a machine with an RTX-PRO-6000 now.`
  - **Not shown on Modal:** the end after 10 minutes, and what the tool answers during a wait. The tests run both with a stand-in for Modal.
- **A start that ends before its answer leaves nothing running.** `berd up` either prints its answer, or stops the workstation it was starting and says so. That holds with a GPU and without, whatever ends the start:
  - **Ctrl-C,** at any moment up to the answer but the first half second: `berd up: The start of workstation ws-3f9a1c0b was stopped at Ctrl-C. Nothing runs and nothing costs.` It exits 1.
    - **The line comes when Modal has said that the workstation ended,** not at the keypress. On Modal that was at once in a start's first second, 2.3 s after a Ctrl-C 4 s in, and 7.7 s after one 8 s in. The workstation runs and costs for those seconds, and for none after.
    - **In the first half second,** before `berd up` has looked whether the workstation runs, Ctrl-C ends `berd up` as it ends every command, with no line of its own. Nothing was asked of Modal by then. On Modal it left Python's traceback and the lines of Modal's client, 357 lines together. The traceback is no longer printed; how many of the 357 were lines of Modal's client is not known.
  - **A limit or an error,** as when Modal does not answer in time or the scene of `--scene` cannot be opened: the line says what happened and ends with `The workstation was stopped, so nothing runs and nothing costs.` An error counts as much as Ctrl-C: a workstation that had just started is stopped when its scene cannot be opened.
  - **Each of those lines is written only when Modal was not asked for the workstation, when Modal has said that it ended, or when the request for it failed and Modal has said that nothing is under its name.**
  - **When that cannot be had,** because Modal does not answer the stop, does not have the workstation under its name yet, or cannot be asked what a request that failed has made, the line ends with ``The workstation may still start or run, and then it costs: stop it with `berd down --name ws-3f9a1c0b`.``
  - **While the image still builds, nothing has been asked of Modal,** and a start that is ended then asks for nothing afterwards.
  - **With `--scene` the answer comes when the scene is open,** so a start that is ended while its files are sent is stopped too.
  - **A workstation that ran before `berd up` was called is left alone.** A `berd up` for it that is ended or fails stops nothing, and an error still says that the workstation runs and costs.
  - **A `berd up` that failed has left no workstation, so the next `berd up` starts a new one.** Do not count on a second `berd up` finding the workstation of one that failed: there is none to find. The new one has Blender's default scene, new passwords and new links, and `--scene` has to be given again. Before this, a start whose links could not be had left the workstation running, and a second `berd up` found it.
  - **Why:** on Modal on 28 November 2026 a Ctrl-C a moment after Modal had answered the request, and one 4 seconds into `berd up`, each left the workstation running with nobody to see it. With a GPU that is $3.52 an hour until its own end.
  - **On Modal on 28 November 2026, nothing was left after any of 17 starts that were ended:** 10 by Ctrl-C, 5 by `stop_workstation` and 2 in tests. Modal listed no sandbox and no container within a second of each end, nor in any look after: every 30 seconds for 7 minutes, and for the last start from 4 to 12 minutes after its end. Ctrl-C came 0.5 to 8 s into `berd up`, once while the files of `--scene` were sent, and three times with `--gpu`: 1.2 s in, after 180 s without a card, and 2.5 s after a card had come. A `berd up` of the same name right after an ended one answered in 8.2 s.
  - **A workstation with a GPU that has its machine is stopped too.** On Modal that evening, from 23:06 to 23:12 UTC, a card came after 5 min 53 s. Ctrl-C came 2.5 s later, with Xvnc up and Blender 0.6 s into its start. `berd up --gpu` wrote its one line 1.6 s after that and exited 1. Modal says that the sandbox ended, with exit status 137. Nothing was listed after it, and Modal's bill has no second of the card.
  - **Not shown on Modal:** `stop_workstation` during the start of a workstation with a GPU, and a start that a limit or an error of Modal's ends, outside two tests.
  - **Known, and seen in that run:** a [`stop_workstation`](#a-workstation-from-the-tools) sent in a start's first second took 31 to 35 s to take hold, which is Modal's time, and Ctrl-C in the first half second left a traceback, as above. The start that was stopped said in that run that Blender did not open its window within 120 seconds, which was not the cause; it now says that it was stopped.
- **It ends on its own.** A workstation ends when nothing has been connected to it for 10 minutes, 8 hours after its start at the latest (`ends_at`), when Blender quits, and with `berd down`. Connected means a browser tab that shows it, or a command that runs in it. A tab left open keeps it running until `ends_at`, unless the workstation has [a GPU](#a-workstation-with-a-gpu): that one also ends when nobody has used it for 10 minutes.
- **It costs while it runs,** and nothing after it has ended. `stop` in what `berd up` prints is the command that ends it. The app `berd-workstations`, which holds the sandboxes, stays in the workspace and costs nothing.
  - **Two figures say what an hour costs: $0.38 at rest and $2.65 with every core busy.** `dollars_per_hour` is the price while the workstation rests. `dollars_per_hour_every_core_busy` is the price while Blender keeps every core busy, as a render on the CPU does. An hour of work costs something between the two.
  - **Why two.** Modal bills a sandbox for what it asks for or what it uses, whichever is more. A workstation asks for 2 cores and 4 GiB, and Modal lets it take 16 cores more: Blender counts 18.
  - **No limit is set on the cores.** With a limit of 4 a `look` in mode `render` took three to four times as long, and a second `look` of the viewport nearly three times.
  - **How they are worked out.** Modal's price for a sandbox is $0.1419 for a core and $0.024 for a GiB of memory, each for an hour. At rest that is 2 × 0.1419 + 4 × 0.024 = $0.38, and with every core busy 18 × 0.1419 + 4 × 0.024 = $2.65. [With a GPU](#a-workstation-with-a-gpu) the card comes on top, and the cores and the memory cost a third.
  - **Measured on Modal on 28 November 2026,** with sandboxes that each asked for 2 cores and 2 GiB. One that kept 18 processes busy was billed for 17.5 cores. One that did nothing was billed for 2. Each was billed for its 2 GiB. A workstation was billed $0.76 an hour while looks ran on it.
  - **Memory above the 4 GiB costs too,** $0.024 for a GiB and hour by Modal's pages. Neither figure counts it, and it was not measured.
  - The rates are in `berd.backends.modal_prices`, as `modal billing rates` gave them (`cpu_hour_cost_sandbox` and `mem_gib_hour_cost_sandbox` on 27 November 2026, `cpu_hour_cost` and `mem_gib_hour_cost` for a sandbox with a GPU the day after). A sandbox without a GPU costs three times what a function costs for the same core. When Modal changes its rates, the numbers there are the ones to change.
  - The size is the one the workstation was made with: the start command writes it into the session file of the sandbox, and `berd up` works both figures out from there, also for a workstation that was started earlier. A workstation from before this, which does not say its size, gets `null` for both.
  - Both leave out what leaves the workstation over the network (the viewer's picture): Modal's price for that is $0.04 a GiB. Without a GPU it was 0.8 to 0.9 MB a second while Blender drew and a viewer watched, which at that price is $0.11 to $0.12 an hour, and next to nothing while nothing moved. [With a GPU](#a-workstation-with-a-gpu) it is more; that section also says what Modal has so far set against it.
- **A picture that moves comes softer than one that rests.** Both links ask noVNC, the viewer in the tab, for quality 3 on its scale of 0 to 9, where it takes 6 when a link names none. So fewer bytes leave the workstation, and Modal bills those.
  - **While the window changes,** what changed comes as JPEG of that quality. Panels and text with few colours come without loss at every quality.
  - **When it rests,** what came as JPEG comes once more in the best quality. On Modal the picture in the tab was whole in 9 of 9 stops of a playback. With a GPU it stopped changing 0.35 to 0.42 s after the last frame.
  - **Now and then it stays soft until the mouse moves in the tab or the window changes.** On a development machine that was so in 10 of 252 tabs that had just been opened, at quality 6 as at 3, and in none of 72 stops in tabs that stayed open. With the TigerVNC a workstation has, it was 1 of 80. The 9 stops on Modal were too few to meet one.
  - **For one tab the quality can be set higher:** the gear in noVNC's bar at the left edge of the tab, then Advanced, then Quality.
  - **What it saves: 20 to 37% of the bytes, and no frame.** Measured on Modal on 28 November 2026 with a GPU, against a run earlier that day whose links named no quality: 20 to 24% fewer bytes with the cube and 31 to 37% fewer with 2 million faces. The tab showed 24 of 24 frames a second and 30 of 120, as before. The bytes themselves are under [a workstation with a GPU](#a-workstation-with-a-gpu).
- **What draws it.** `drawn_by` is what Blender draws its window with in the workstation, and so what draws a `look` of the viewport and the picture in the browser tab. `renders_on` lists what Cycles renders on there, which is what a `look` in mode `render` takes.
  - `drawn_by` has the `type` `CPU` and the name of the software when Blender draws in software, as it does in a workstation without a GPU: the display is a virtual one, drawn by Mesa's llvmpipe. With a card that draws, as in [a workstation with a GPU](#a-workstation-with-a-gpu), the `type` is `OPENGL` or `VULKAN` and the `name` is the card's.
  - Both are what Blender itself says: it asks its own `gpu.platform` and the Cycles preferences when its window has opened, the way [a job](#a-job-on-a-gpu) asks for its frames, and writes the answer into the file that marks the window as open.
  - Both are `null` for a workstation that was started before this, and when Blender cannot tell.
- **Who can open a link.** Whoever has the whole link, and nobody else:
  - The address answers only to a request that carries the token: Modal turns every other request away with 401 before it reaches the workstation. The token is made by Modal for this one sandbox and this one port, and is valid for 24 hours or until the workstation ends, whichever comes first. The workstation has no other address: no port of it is open to the internet.
  - The screen then asks for the password after the `#`. It has two, made of 8 random letters and digits when the workstation starts: one that may control, one that may only watch. A browser keeps the part after `#` to itself; it is sent neither to Modal nor to the workstation's web server.
  - After five wrong passwords in a row the screen takes no new viewer for about 10 seconds, also not one with the right password, and for longer when the wrong ones go on. Who is connected stays connected.
  - Whoever holds the Modal token can run `berd up` and get both links.
  - A link cannot be withdrawn while the workstation runs. `berd down` ends every link; the next workstation has a new address and new passwords.
- **Errors.** Without a token, or when Modal refuses, the commands print `berd up: <reason>` on one line and exit 1. When Blender does not open its window within 120 seconds, `berd up` stops the workstation and says where Modal keeps its output.
  - **When the workstation ends while `berd up` waits for that window,** as when `berd down` stops it from another shell, `berd up` says so: `berd up: Workstation ws-3f9a1c0b ended before its viewer was ready. Its output is at …` It says so once Modal has said that the workstation ended. Before this, such a `berd up` could say that Blender did not open its window within 120 seconds, though nothing had taken 120 seconds.
    - **On Modal on 29 November 2026, `berd down` from another shell did that four times,** 1 s and 4 s into `berd up`. Each time `berd down` printed `stopped`, and `berd up` wrote this one line and exited 1. Modal said each time that the workstation the line names had ended.
    - **The line came when Modal had said so:** 1.5 and 3.1 s after the `berd down` at 4 s, and 31.8 and 35.9 s after the one at 1 s, which is [Modal's half minute](#a-workstation-from-the-tools).
    - **Not shown on Modal:** a window that does not open within 120 seconds. That sentence rests on the tests.
- **Every request waits for Modal a bounded time.** The Modal client sets no limit on a request, so each one `berd up` and `berd down` make gets 60 seconds: the lookup of the workstation, the read of its session, the link, the stop. The start gets 15 minutes, because the first one in a workspace builds the image, and the wait for the window the 120 seconds of Blender and 60 more. The line says what did not answer and what is left. For a workstation that this `berd up` was starting: `berd up: Modal did not answer within 60 seconds when a link to the workstation was asked for. The workstation was stopped, so nothing runs and nothing costs.` For one that ran already, whose links it was only to print again: `berd up: Modal did not answer within 60 seconds when a link to the workstation was asked for. Workstation workstation runs and costs until it ends: run `berd up --name workstation` again for its links, or `berd down --name workstation` to stop it.` Before Modal was asked for the workstation: `Nothing was started. Try again.` A `berd down` whose stop got no answer says that the workstation may still run and cost, and to run it again.
- **What runs in it.** The pinned Blender of the [worker image](DEVELOPMENT.md#the-modal-app) on a virtual display of 1920x1080, and `websockify` serving the noVNC page and the screen on port 6080. The display is [TigerVNC](https://tigervnc.org)'s Xvnc, which is the display and shows it in one program: to the machine itself only, to several viewers at once, and at most 30 pictures a second. Blender draws with the CPU. It runs `python_socket.py` of the package, which takes Python on port 9876 of the machine itself and runs it in Blender, in the wire format of the Blender Lab add-on, so `LiveBlender` talks to it inside the workstation. `berd up` returns once the window is laid out and both ports answer. The package is in the image as on a worker, and `blender-asset-tracer` next to it, which packs a snapshot. The first `berd up` builds the image on Modal: 36.3 s for the one that built the layers of the screen, and 11.1 and 12.3 s for the two starts after it.
- **A scene made in it ends with it,** unless [a snapshot](#a-snapshot-of-the-scene-in-a-workstation) was saved.

### A workstation with a GPU

`berd up --gpu`, or `gpu` of the tool `start_workstation`, starts the workstation with a GPU: an NVIDIA RTX PRO 6000, the card [a job](#a-job-on-a-gpu) gets. Without it a workstation has no GPU: nothing else gives it one, no variable and no setting.

```json
{
  "workstation": "ws-3f9a1c0b",
  "state": "running",
  "gpu": "RTX-PRO-6000",
  "dollars_per_hour": 3.52,
  "dollars_per_hour_every_core_busy": 4.27,
  "drawn_by": {"type": "OPENGL", "name": "NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2"},
  "renders_on": [{"type": "OPTIX", "name": "NVIDIA RTX PRO 6000 Blackwell Server Edition"}],
  "note": null
}
```

**Measured on Modal on 28 November 2026:** one workstation with a GPU, from `berd up --gpu` to its own end 31 minutes later, and before it one without a GPU, for scale. The scene is the one Blender starts with, its cube turning above a floor, at 1920 by 1080. The viewer was a headless Chrome on a cloud machine.

| Measurement | With the GPU | Without a GPU |
| --- | --- | --- |
| `berd up` answers, with the image built before | 8.7 s; three later starts that day 36.5, 64.4 and 6.9 s | 10.8 s |
| A `look` of the viewport, EEVEE: the first, then the second | 5.8 s, then 0.07 s | 15.4 s, then 1.1 s |
| A `look` in mode `render` | 1.25 to 1.8 s | 1.7 to 1.8 s |
| The live view as Blender draws it, EEVEE, frames a second | 24.0 of 24 asked, 120.0 of 120 | 8.6 |
| The same with 2 million faces in the scene | 24.0 of 24, 119.6 of 120 | not run |
| The live view as the browser tab showed it that day, through x11vnc, pictures a second | 17 to 22 | 8.5 with EEVEE, 13.3 with Cycles |
| The live view as the browser tab shows it through Xvnc, on a second workstation later that day, frames of Blender a second | 24 of 24 asked, 30 of 120 | 6.2 to 6.5, of the 6.1 to 6.6 Blender drew |
| An hour as Modal billed it | about $3.20 | $0.76 while looks ran, for another one that afternoon |
| The end by itself after the last use, with a viewer open | 616 to 617 s | no such rule |

- **What the card does.**
  - **Blender draws its window with it.** A `look` of the viewport and the picture in the browser tab are then drawn by the card, an EEVEE scene included, where a workstation without a GPU draws in software. The second look of the viewport took 0.07 s against 1.1 s, and the first, which compiles the shaders, 5.8 s against 15.4 s.
  - **Cycles renders with OptiX.** A `look` in mode `render` takes the card once its kernels are loaded, and renders on the CPU until then, as [on any GPU](agent/README.md#the-first-render-on-a-gpu): the Blender that loads them beside the first such look took 8.1 s, and a look after that rendered on OptiX. Of a scene as small as this one such a look is as quick on the 2 cores as on the card. The Cycles preferences of that Blender have OptiX selected, so the viewport and F12 render on the card for a scene that is set to GPU compute.
- **The live view.** An animation played in the 3D viewport, in rendered shading through the camera:
  - **Blender drew every frame asked:** 24 of 24 and 120 of 120 a second, and 24.0 and 119.6 with 2 million faces in the scene. Without a GPU it drew 8.6 a second.
  - **The browser tab showed 17 to 22 pictures a second,** whatever Blender drew, and 8.5 without a GPU. The way from the display to the browser sets that pace, not the card: at 120 frames a second the card was 18% busy with the cube and 36% with 2 million faces.
  - **That was with x11vnc showing the display, and the workstation shows it with Xvnc now.** x11vnc sends a picture only when the browser has asked for it, so every picture waits for a round trip between the two. Xvnc sends without being asked, and a workstation holds it to 30 pictures a second.
  - **Measured without Modal and without a GPU,** on one machine, with a numbered picture put on the display 60 times a second and noVNC in Chrome: through x11vnc the browser showed 35 pictures a second with no distance and 16 with a round trip of 100 ms. Through Xvnc held to 30 it showed 30 with no distance and with a round trip of 100 and of 150 ms, and a picture was no older when it arrived: 16 ms with no distance and 68 ms at 100 ms, against 35 and 68 through x11vnc.
  - **On Modal through Xvnc,** on a second workstation with a GPU later that day: the browser tab showed every frame at 24 asked, and 30 of 120, with the cube and with 2 million faces. With 100 ms of round trip more it was the same: 23 to 24 of 24, and 29 to 30 of 120. At 120 asked the tab shows every fourth frame, evenly.
  - **With the links that ask for [quality 3](#workstation-on-modal),** on two more workstations with a GPU that evening: 24 of 24 and 30 of 120 again, with the cube and with 2 million faces. With 100 ms of round trip more it was the same from the fourth second of a tab on; in its first four seconds such a tab showed 15.5 to 18 frames a second. On a development machine a tab that far away starts as slowly at quality 6 as at 3: 9 to 16 frames a second in its first two seconds at either, and the full pace after.
  - **Counted the way the 17 to 22 were counted,** by how often the picture in the tab changed, it was 26 to 31. That count is no longer Blender's frames: Xvnc sent 46 to 56 updates a second, and each changes the picture.
  - **Blender's own pace with a viewer connected:** 24.0 of 24 and 119.5 to 119.9 of 120 with the cube. With 2 million faces 24.0 of 24 and 112 to 114 of 120, where it drew 119.6 through x11vnc. In the run after that it drew 118.1 of 120 through the same Xvnc, so Xvnc is not what cost those frames.
  - **Cycles in the viewport, on GPU compute:** 18.9 of 24 frames a second drawn and 17.0 shown. Without a GPU 12.3 drawn and 13.3 shown.
- **The answer says whether it does.** `gpu` is the GPU the workstation was started with, `null` without one. `drawn_by` and `renders_on` are [what Blender itself says](#workstation-on-modal).
  - **A new workstation whose card is left idle is stopped at once.** When Blender draws in software or Cycles finds no OptiX device, `berd up --gpu` stops what it started and says so on one line: `berd up: The workstation has a GPU, RTX-PRO-6000, and Blender draws its window in software, with llvmpipe (LLVM <version>, 256 bits): it pays for a card that does not do that work. The workstation was stopped, so it costs no more. Its output is at <address of the sandbox on Modal>.`
  - **For a workstation that already runs**, the first sentence of that line is the `note` of the answer, and nothing is stopped: there may be a scene open in it.
- **What it costs: about $3.52 an hour at rest and about $4.27 with every core busy.** `dollars_per_hour` and `dollars_per_hour_every_core_busy` say so. The card's part is its price on Modal's pricing page of 29 December 2026, and the rest is read from one bill of 28 November 2026, when the card cost less. No bill has been read at the card's new price, and the second figure is not measured.
  - **Billed on 28 November 2026:** $1.67 to $1.70 for the 31 minutes of that workstation, which is $3.19 to $3.24 an hour. The card was $3.03 an hour of it, at $0.000842 a second: Modal's price for an RTX PRO 6000 then, the one the figures counted and the one the cost limit of a job counted. The cores, the memory and the network were $0.16 to $0.21 an hour.
  - **The cores and the memory of a sandbox with a GPU cost a third of what they cost without one:** $0.0473 for a core and $0.008 for a GiB, each for an hour, which are Modal's rates for a function. That is read from this one bill. 4 GiB at $0.008 for the workstation with the card, and 4 GiB at $0.024 for the one without that ran before it, come to $0.0209, and Modal billed $0.0209 for memory. Modal's pages give a reason: a sandbox with a GPU can be preempted, and only what cannot be preempted costs three times.
  - **At rest, worked out from that and the card's new price:** the card is $0.000942 a second, $3.39 an hour, so 3.39 + 2 × 0.0473 + 4 × 0.008 = $3.52. At the card's price then the same sum was $3.16; the bill was higher because Blender took more than its 2 cores for some minutes: 5.5 to 6.3 while it played at 120 frames a second.
  - **With every core busy, worked out and not measured:** 3.39 + 18 × 0.0473 + 4 × 0.008 = $4.27. No workstation with a GPU has kept its cores busy for long, so no bill shows it. The figure takes the cores above the 2 to cost what the first 2 cost.
  - **The pictures sent to a viewer come on top.** Modal's price for what leaves the workstation is $0.04 a GiB, and neither figure counts it. While a viewer watched playback, the workstation sent 2.4 to 3.1 MB a second with the cube and 3.7 to 4.3 MB with 2 million faces, which at that price is $0.33 to $0.58 for an hour of playback that is watched. That is with the links that ask for [quality 3](#workstation-on-modal). When they named none it was 3.0 to 4.0 and 5.5 to 6.8 MB, $0.41 to $0.91. So far Modal's bill has set an allowance of its own against the egress of the month, of a size that is not known, so this may or may not reach the bill. While nothing moves, next to nothing is sent. What Modal counted agreed with what Xvnc counted in both runs: 0.77 GiB for ten viewers, then 0.65 GiB.
- **It ends when nobody uses it.** It ends as every workstation does: 10 minutes after the last connection, 8 hours after its start, when Blender quits, with `berd down`. One rule is added, because a tab left open would keep a card running for 8 hours, about $28 at rest:
  - **It ends when nobody has used it for 10 minutes, also while a viewer is open.** `idle_minutes` is that time. On Modal it ended by itself 616 to 617 seconds after the last input, with a viewer tab and a watch tab open, and wrote `Nobody has used this workstation for 600 seconds: it ends.`
  - **Used means** the mouse or a key in the viewer, a `look`, `berd python` or a snapshot that reaches its Blender, or files of a scene that arrive. A tab that only shows it, and the `watch` link, send no input and do not count.
  - **Each was seen to count, but for the files.** With a `look` every few minutes and no input for more than 625 seconds it ran on, and so it did with the mouse in the viewer and no call for 635 seconds. The mouse and a key in the tab of the `watch` link changed nothing. Files that arrive as the only use were not tried on Modal.
  - **Through Xvnc the end itself was not waited out on Modal.** The idle time of the display rose to 242 seconds with nothing touched and with the mouse and a key in the watch tab, and was 1.5 seconds after the mouse in the viewer tab. That it then ends is held by tests with a real Xvnc.
  - It looks every 15 seconds, so the end comes up to 15 seconds after the 10 minutes. When it cannot tell whether it is used, it ends.
  - **What is open in it is lost**, as with every end. A workstation that was forgotten costs those 10 minutes, about $0.59 at rest.
- **A workstation that runs is not given a GPU.** `berd up --gpu` for one that runs without refuses and stops nothing: `berd up: Workstation ws-3f9a1c0b runs without a GPU, and a workstation that runs is not given one. Stop it with `berd down --name ws-3f9a1c0b` and start it again with a GPU. What is open in it is lost by that: save a snapshot first.` `berd up` without `--gpu` for a workstation that has one prints its links as always, with its `gpu` and its price.
- **What runs in it.** The same display as without a GPU: a virtual one, which the card cannot drive. Blender is started through [VirtualGL](https://virtualgl.org) (`vglrun -d egl`), which gives its OpenGL to the card and puts the finished picture on that display. On Modal it took NVIDIA's device of the two the sandbox lists, without being told which. The image of a workstation with a GPU is the other image with VirtualGL 3.1.5 and `xprintidle` on top, so the first `berd up --gpu` in a workspace builds those two layers. Built ahead of the start, they and the package took 13.5 s.
- **How long `berd up --gpu` takes is how long Modal takes to find a machine with the card.** Four starts on 28 November, each with the image built before, answered after 8.7, 36.5, 64.4 and 6.9 s.
  - **Of the last three, 32, 59.3 and 2.3 s passed before the start command ran.** From then to the answer it was 4.5 to 5.1 s each time.
  - **One more start, four minutes before the third, got no machine in 203 s** and was stopped by hand, with `berd down` from a second shell. `berd up --gpu` wrote nothing while it waited then; since then [it says that it waits](#workstation-on-modal) and ends the wait after 10 minutes.
  - **The wait costs nothing:** no container exists meanwhile. Modal billed 280 s of the card for the 288 s the two workstations of the last two starts lived.
- **Not shown:**
  - **Whether Modal ends a sandbox with a GPU on its own.** It did not in the 31 minutes, and longer was not tried. Nothing saves the scene if it does.
  - A scene with more than 2 million faces, and a browser on a local machine.
  - A first `berd up --gpu` that builds the image itself, a workstation with a GPU that runs for hours, and a snapshot from one.

### A scene file in a workstation

```bash
berd up --scene launch.blend
berd up --scene shots/launch.blend --project .
```

With `--scene FILE`, `berd up` sends that `.blend` file of this machine into the workstation, with the files it uses, and opens it there, also in a workstation that already runs. What was open there is replaced, unsaved changes included. Without the option a new workstation shows Blender's default scene.

| Option | Sets |
| --- | --- |
| `--scene FILE` | The scene file to open. The files it uses are sent from the folder it is in and the folders below that one |
| `--project FOLDER` | The folder of the project the scene belongs to: the folder the scene file is in, or one above it. The files the scene uses are then sent from this folder and the folders below it. For a project that keeps its scenes in one folder and its textures in another beside it |

The answer gets one more field. For the second command above, in a project with the folders `shots`, `textures` and `library`:

```json
"scene": {
  "file": "/root/scenes/3f9a1c0b/shots/launch.blend",
  "engine": "CYCLES",
  "frame_start": 1,
  "frame_end": 120,
  "resolution": [1920, 1080],
  "missing_files": ["/root/scenes/3f9a1c0b/shots/../../plates/sky.exr"],
  "files_sent": 14,
  "not_sent": [
    "Outside the project folder /home/ada/film, and so not sent: /root/scenes/3f9a1c0b/shots/../../plates/sky.exr. Only files in that folder, and in folders below it, are sent."
  ],
  "project": "/root/scenes/3f9a1c0b"
}
```

| Field | Says |
| --- | --- |
| `missing_files` | Every file the scene looks for in the workstation and does not find, at the path where it looks |
| `files_sent` | How many files were sent after the scene file |
| `not_sent` | A line for each reason a file that is missing was held back. Empty when nothing was |
| `project` | With `--project` only: the folder in the workstation that stands for the project folder. It is the one to name as `project` for [a snapshot](#a-snapshot-of-the-scene-in-a-workstation) |

- **The files a scene uses are sent with it,** such as textures and linked libraries, and the files those libraries use.
  - The scene is opened in the workstation, which names the files it misses. `berd` looks for each at the same place on this machine, beside the scene file or in the project folder, sends those it finds and has the scene opened again. A library that arrived names its own files then, so this repeats until the scene names nothing more that can be sent, 10 times at most.
  - Files packed into the `.blend` are in it and are not sent.
  - A snapshot of a scene that still has missing files is refused by [the pre-flight check](DEVELOPMENT.md#pre-flight), as on any machine.
- **Only from one folder: the scene's own, or the project folder that was named.** Without `--project`, a file is sent when it is in the folder the scene file is in, or in a folder below it. With `--project FOLDER`, when it is in that folder or in a folder below it. A file anywhere else stays missing, and `not_sent` says so: one the scene reaches with `..` beyond that folder, one at an absolute path, and one that is a link leading out of the folder.
  - **The folder is the caller's word, never a guess.** `berd` does not look for the root of a project by itself, and a scene file cannot widen the folder: the paths come out of the scene file, which somebody else may have made, and a scene that names `//../../.ssh/id_rsa` gets nothing from outside what was named. So name the folder of the project and no more than it. Naming a home folder lets a scene file take any file in it.
  - **Why it is needed.** Many projects keep `shots/launch.blend` beside `textures/` and `library/`, and the scene reaches them with `//../textures/wood.png`. Without `--project` those files stay missing, and `not_sent` names the option.
  - **The scene file has to be in the project folder,** and the folder has to be one. Otherwise, and for `--project` without `--scene`, no workstation is started and the command says why. Whether the scene file is in the folder is read from the two paths as they are written, with `..` taken out and links not followed.
  - A file outside the folder has to be moved into the project, or be packed into the scene (in Blender: File, External Data, Pack Resources).
- **1,000 files and 1 GiB at most.** The files sent with one scene, the scene file not counted. They are taken in the order of their paths while they fit; one that does not fit stays missing, and `not_sent` names it with the limit. The two numbers are `MAX_FILES` and `MAX_BYTES` in `berd.scene_files`.
- **The files of an image sequence go along,** those the frames of the scene use. A scene holds one path for a sequence. So the workstation works out, for every frame from the first to the last of the scene, which file each use of the sequence takes, from its number of frames, its start frame, its offset and whether it repeats, and names every such file that is not there. They are sent by the same rule as any other file: only from the folder of the scene or of the project, and within the 1,000 files and 1 GiB.
  - **A file of a sequence that is on neither machine stays in `missing_files`,** and [the pre-flight check](DEVELOPMENT.md#pre-flight) refuses a snapshot of the scene and names the files of that sequence.
  - **The frames are those of the scene as it is opened.** When the frame range is made longer in the workstation afterwards, the files of the further frames are not there. The pre-flight check of a snapshot then names them, and sending the scene file again brings them.
  - **Which uses are read:** the image texture and environment texture nodes of materials, worlds, lights, line styles and node groups, the image node of the compositor, and image textures with their nodes. A sequence in a linked library is read too. Not read, so only the one path the scene holds is sent: a frame that geometry nodes pick, a movie clip of numbered images, an image strip of the sequencer, a volume of numbered files.
  - **The file of a frame is the one Blender takes.** The last number in the file name is replaced by the frame of the sequence, with as many digits at least. A test of `berd` compares 1,944 cases of names, settings and frames with what the pinned Blender works out itself.
- **Not sent:** the further files of a tiled image, of which the scene names one path; a folder the scene names, such as a cache. They stay missing.
- **Each scene gets a folder of its own** in the workstation, `/root/scenes/<8 hex digits>/`, with the files below it as beside the scene on this machine. With `--project` that folder stands for the project folder, and the scene file is below it where it is in the project: `/root/scenes/<8 hex digits>/shots/launch.blend`. A scene opened earlier keeps its files, and a file of that scene cannot be taken for one of the next. Nothing there is deleted before the workstation ends.
- **How it gets there.** Through Modal's file copy into a sandbox (`Sandbox.filesystem.copy_from_local`), one file per request, then Blender opens the scene. A file goes to the path the scene named with the `..` taken out, so `shots/../textures/wood.png` is sent to `textures/wood.png`, and a file the scene names in two ways is sent once. The files do not pass through the storage and end with the workstation. Each round of sending is bounded at 30 minutes.
- **A file that is not there is found before anything starts.** `berd up --scene` with a path that is no file starts no workstation and says so. A file that Blender cannot open leaves open what was open, and the command prints what Blender said.
- **The scene's own scripts stay off.** A scene file can carry Python that Blender runs by itself: a text that registers, a driver that runs Python, a style module of Freestyle. berd opens the scene with the file's scripts off and says so itself, so none of them runs in the workstation, also in a Blender that was told to run a file's scripts. The Python drivers of a rig are not evaluated there, as in a render: the check [`scripts`](DEVELOPMENT.md#snapshot) of a snapshot names such a scene. [How that is held](DEVELOPMENT.md#scripts-of-a-scene-file).

### A workstation from the tools

A machine with no display has no Blender to open: a cloud machine an agent works on, or a server. There the tools `look`, `run_python` and `save_snapshot` say `No Blender is listening`, and add that the tool `start_workstation` starts one on Modal. `save_snapshot` adds that a scene file needs none: with `scene` it saves [a snapshot of a scene file](#a-snapshot-of-a-scene-file) on the machine itself. With the two tools below, an agent whose server has a Modal token goes from nothing to a video through `berd mcp` alone: from there on it needs no command in a shell, no file of its client to edit and no restart. How the token gets to the server, and the app onto Modal, is steps 1 to 4 of [An agent with only a Modal token](#an-agent-with-only-a-modal-token).

| Tool | Does |
| --- | --- |
| `start_workstation` | What `berd up` does, for the workstation of this machine: starts it, or finds it when it runs. With `scene`, what `berd up --scene` does, and with `project` beside it, what `--project` does. With `gpu`, what `berd up --gpu` does: [a workstation with a GPU](#a-workstation-with-a-gpu). From then on `look`, `run_python` and `save_snapshot` of this server use that workstation |
| `stop_workstation` | What `berd down` does for it. The three tools then use the Blender on the machine again |

- **Nothing else starts a workstation.** No tool starts one on the side, and a server that finds no Blender only says so. The definition of the tool says what an hour costs at rest and with every core busy, with and without a GPU, and so does its answer.
- **A GPU only when the user asked for one.** The definition of the tool and [the render-flow skill](agent/README.md#render-flow) tell an agent to set `gpu` only when the user asked for a GPU or for a fast or live preview, and never by itself.
- **The answer** is the one of `berd up`, with `dollars_per_hour` and `dollars_per_hour_every_core_busy`, and `stop` naming both ways to end it: the tool `stop_workstation`, or `berd down --name <name>` in a shell.
- **A start that takes long answers anyway.** A client gives up on a tool call after about a minute, and the first start in a workspace builds an image, which can take longer. The start runs in the background of the server; a call waits 45 seconds for it and then answers `"state": "starting"`, with the cost and the way to stop. The next call joins the same start.
  - **A `stop_workstation` during a start ends the start, at any moment.** It tells the start to end, stops what Modal has under the workstation's name, and answers `"state": "stopped"` once the start has ended and left nothing. A start that was told to end asks Modal for nothing more, and stops what it made.
  - **It does not always take hold at once.** On Modal, in two runs, it answered `stopped` nine times of nine, each time truly, after 0.1 to 35 s. Of 8 stops that reached a workstation in its first second, 5 took 30.8 to 34.9 s and 3 took 0.2 to 1.4 s. The workstation ran and was billed for those seconds. Sent 4 s in, a stop took 1.0 to 2.7 s. In a third run eight more stops answered `stopped`, each time truly; five of six that reached a workstation in about its first second took 30.7 to 35.9 s.
    - **The half minute is Modal's.** With every call timed, Modal took the request to stop in 0.013 s and said that the workstation had ended 30.75 s later. The workstation ran meanwhile, and Modal billed 30.5 s of its 2 cores.
    - **`stopped` comes only once Modal says that the workstation has ended,** so the answer waits that long, and is true when it comes.
    - **Nothing on berd's side tells such a stop from a quick one.** Two starts made the same calls at the same moments, within 0.05 s of each other: one was stopped in half a second, the other in 30.78 s. Why Modal differs is not known.
    - **Not known for a workstation with a GPU:** no such stop was sent to one.
  - **The start that was stopped says so.** Its call fails with `The start of workstation ws-3f9a1c0b was stopped. Nothing runs and nothing costs.` Before this, seven times of nine on Modal it failed with `Blender did not open its window in workstation … within 120 seconds, so the workstation was stopped.` Nothing had taken 120 seconds: the stop had ended it while it waited for Blender's window.
    - **On Modal on 29 November 2026 it said so nine times of nine,** and it was true each time: eight stops of the tool, 0.5 to 4 s into the start, and one in a test. Three of those starts were waiting for Blender's window when the stop came, the case that used to name Blender.
    - **When Modal does not answer the start's own stop,** the stopped start says that too, and names no window: `Modal did not answer within 60 seconds when the end of the workstation was waited for.`, followed by what is left. That is the case where Modal says that the workstation has not ended and then does not answer the stop within 60 seconds. Before this, the sentence said "because Blender did not open its window" there. Not seen on Modal inside a start: the tests show it with a stand-in for Modal.
    - **A stop that Modal does not confirm within 60 seconds was seen once on Modal,** on 29 November 2026, in a stop as `berd down` makes it. The workstation had started about 26 s after it was told to stop. The stop then said so: `Modal did not answer within 60 seconds when workstation … was to be stopped. It may still run and cost: run `berd down --name …` again.` That was true. Every other stop of these runs took 36.1 s at most.
  - **If the start has not ended within 45 seconds,** the answer is `"state": "starting"`, and `next` says that the workstation may still start or run and to call `stop_workstation` again.
  - **`stopped` is said only when nothing is left:** Modal has said that the workstation was stopped, or the start ended without one. A start can also end while its workstation may still start or run: the request for it is under way at Modal as the stop comes, and Modal does not have the workstation under its name within the 6 seconds the start then looks for it. The answer is then `"state": "starting"`, and `next` says that the workstation may still start or run, to call `stop_workstation` again in a minute, that the call stops it if it is there, and that one that starts later ends by itself after 10 minutes with nothing connected. Before this, the tool answered `stopped` there.
    - **Not shown on Modal: the answer `starting` itself.** Modal has not held a request that long: it took 0.05 to 0.19 s without a GPU in the runs, and 0.8 s with one. The answer rests on a test that holds the request back on its own side, and on the tests with a stand-in for Modal.
    - **That test passed on Modal on 29 November 2026.** The start looked under the name for 7 seconds and then said that the workstation may still start or run. The request then went out, Modal made the workstation, and the next stop stopped it.
    - **Once a stop came while the request was under way,** 0.14 s before Modal answered it. The stop found nothing under the name. The start stopped the workstation it was then given in 0.09 s, nothing ever ran, and `stopped` was true.
  - **A start that fails has stopped what it made,** as [`berd up` does](#workstation-on-modal), unless its error says that the workstation may still start or run. That is so whatever made it fail: a limit, a stop, or an error such as a scene that cannot be opened. The next `start_workstation` starts a new workstation and finds none of the failed one, so `scene` has to be passed again.
  - **While a start with `gpu` waits for its machine, the answer says so.** `waiting_for_a_machine` is then `{"seconds": 35}`, the seconds Modal has had no machine for it, and `null` otherwise. [Without `gpu` no wait is told](#workstation-on-modal), so it stays `null`. `next` says to call again, that Modal has no machine for it yet, that the wait costs nothing and that the start gives up after 10 minutes.
  - **After those 10 minutes the call fails** with [the sentence of `berd up`](#workstation-on-modal): Modal had no machine in that time, nothing runs and nothing costs. The next call starts anew.
- **How the server knows its workstation.** In memory, from the call. No file of a client changes, and `berd setup` registers the same server for every machine. After a client has started the server again, the tools find the workstation of this machine by themselves while it runs and no Blender listens on the machine: see [Which Blender a tool or a command takes](#which-blender-a-tool-or-a-command-takes). `start_workstation` is needed again only when it has ended.
- **Which workstation.** The one `--workstation` or `BERD_WORKSTATION` names, else the one of this machine, as for `berd up`. A server that was started with `--workstation` keeps that workstation after a stop.
- **On a machine with a Blender nothing changes.** Until `start_workstation` is called, the tools use the Blender that listens on the machine, as before.
- **It ends by itself** as every workstation: 10 minutes after the last tool call that used it, 8 hours after its start at the latest. When it has ended, `look` and `run_python` say so, and that `start_workstation` starts a new one with Blender's default scene.
- **Errors** of a start are one line. Without a Modal token for the server it is [the line every command and tool says there](#where-a-job-renders), which names `berd setup --store-token`.
- **`berd setup` on a machine with no display** (Linux with neither `DISPLAY` nor `WAYLAND_DISPLAY`) ends with a line that says so and names the tool, where it otherwise says to open Blender, and with [one more on a scene file](#setting-up-a-machine), which needs no workstation. Where no AI client was found it names [the commands of a shell](#setting-up-a-machine) in the place of the tool. The line also names the commands for [a shell](#looking-at-a-scene-and-changing-it-from-a-shell): `berd up`, and `berd look` and `berd python`, which [find the workstation of this machine by themselves](#which-blender-a-tool-or-a-command-takes). Without a Modal token it does so too, after the line that names Modal as not set up, and says that the tool needs the token: "Once Modal has a token, start Cursor again.", with the clients that were found.
- **In code.** `berd.workstation_tools` has `start` and `stop`. They call `workstation.started` and `workstation.down`, the functions of the two commands.

### Looking at a scene and changing it from a shell

The tools `look` and `run_python` each have a command, for an agent that has a shell and no AI client to register a server with, such as an agent on a cloud machine in the session that installed `berd`.

```bash
berd look --mode render
berd python -c 'import bpy; bpy.data.objects["Cube"].location.z = 2.5; result = {"z": bpy.data.objects["Cube"].location.z}'
```

```json
{
  "image": "/tmp/berd-looks/render-20261127-180512-482911.jpg",
  "mode": "render",
  "seconds": 0.61
}
```

```json
{
  "result": {
    "z": 2.5
  }
}
```

| Command | Does | Options |
| --- | --- | --- |
| `berd look` | What the tool [`look`](agent/README.md#look) does. Writes the JPEG to a file and prints its path as `image`: open that file to see the scene | `--mode viewport` or `render` (default `render`); `--output FILE` (default: a new file in `berd-looks/` in the temporary directory, named after the mode and the time) |
| `berd python` | What the tool [`run_python`](#run_python) does. Prints `result` | The Python once: `-c CODE`, or a file, or `-` to read it from the standard input |

- **Which Blender.** As for the tools: see [Which Blender a tool or a command takes](#which-blender-a-tool-or-a-command-takes). After `berd up` on a machine with no Blender open, the commands find that workstation by themselves.
- **Errors** are one line on stderr and exit 1, as for the other commands. Code that raises prints Blender's traceback after `berd python:`. When no Blender listens on the machine, `look`, `python` and `snapshot` add that `berd up` starts one on Modal, which costs money while it runs, and `snapshot` adds that [`berd snapshot --scene FILE`](#a-snapshot-of-a-scene-file) needs none. When the named workstation has ended, they say how to start it and that what was open in it is gone.
- **`berd python` can do whatever Blender's Python can,** like the tool. Nothing asks before it runs: whoever types the command is the one who decided.
- **Same code as the tools.** Each command calls the function its tool calls, `operations.look` and `operations.run_python`.

### Which Blender a tool or a command takes

`look`, `run_python` and `save_snapshot`, and the commands `berd look`, `berd python` and `berd snapshot`, all pick their Blender by one rule. The first that holds:

1. **The workstation that was named:** `berd mcp --workstation NAME`, the workstation a running server took with `start_workstation`, or `BERD_WORKSTATION`.
2. **A Blender that listens on this machine,** on `BLENDER_MCP_PORT`. So on a local machine with Blender open nothing changes, and no request goes to Modal.
3. **The workstation of this machine, when it runs:** the one `berd up` and `start_workstation` start without a name. Looking for it is one request to Modal, made only when no Blender listens, the machine has a Modal token, and it has named a workstation before (the file `workstation-name` is there). No name is made for the look.
4. **Else** the error that no Blender is listening, which names `berd up` or `start_workstation`.

- **It starts nothing.** Step 3 only finds what was started on this machine with a call that asked for it. A workstation still costs only from `berd up` or `start_workstation` on.
- **The whole flow from a shell** therefore needs no variable: `berd up --scene FILE`, `berd python`, `berd look`, `berd snapshot`, `berd down` once the snapshot is saved and the scene is finished, then `berd submit`, `berd status` and `berd video`.
- **A tool after its server was started again** finds the workstation the same way. Before, it looked only at the machine and said that no Blender is listening, until `start_workstation` was called again.
- **A Blender on the machine and a workstation that runs:** the tools of a server that called `start_workstation` use the workstation, by step 1. Commands in a shell, and a server that did not call it, use the Blender on the machine, by step 2. `BERD_WORKSTATION` settles it for both.
- **When Modal does not answer** the look for the workstation within 60 seconds, the tool or the command says so in one line. A token that Modal refuses counts as no workstation.
- **A snapshot of a scene file takes none of them.** `berd snapshot --scene FILE` and `save_snapshot` with `scene` start a Blender of their own in the background and ask no Blender that is open: see [A snapshot of a scene file](#a-snapshot-of-a-scene-file).
- **In code.** `chosen_blender()` in `berd.workstation_blender` is the one place that picks; `workstation_of_this_machine()` is step 3.

### The Blender of a workstation as the Blender of `berd mcp`

```bash
berd mcp --workstation ws-3f9a1c0b
```

With `--workstation NAME`, or with `BERD_WORKSTATION=NAME` in its environment, `berd mcp` talks to the Blender of that workstation instead of a Blender on its own machine. [`look`](agent/README.md#look) then shows the scene that is open in the workstation. `berd up` and `berd down` take the same variable as the default of `--name`, so one setting names the workstation for all three.

- **How it gets there.** `berd mcp` stays on the user's machine, with the Modal token. For each call it runs a command in the sandbox through Modal (`Sandbox.exec`): `python -m berd.in_workstation`, which hands the Python to Blender on port 9876 of the sandbox and prints the answer as one line of JSON. The image of a look is read back with `cat`. The sandbox opens no port for this and never gets the token.
- **It counts as use.** A command that runs in the workstation keeps it from ending as idle. The 10 minutes start again after the last call.
- **Errors.** When no workstation of that name runs, a tool returns `No workstation named <name> is running. Start it with `berd up --name <name>`.` An error of the Python in Blender comes back as on a local Blender, with Blender's traceback.
- **A call waits for Modal a bounded time.** The command in the sandbox that hands Python to Blender gets 370 seconds: the 310 a Blender has to answer, and 60 for Modal. The read of the image of a `look` gets 60. After that the tool fails with `Modal did not answer within 370 seconds when the Blender of workstation <name> was to run Python. The code may have run there, or still run: look at the scene before you run it again.` The command in the sandbox is not stopped by this. A snapshot of a workstation gets 30 minutes, since the scene is packed and written inside the workstation; its line says that no snapshot was saved, that what the workstation wrote stays under `workstations/<name>/` of the Volume, and that saving again is safe.
- **In code.** `chosen_blender()` in `berd.workstation_blender` is the one place that picks between a `WorkstationBlender` and a `LiveBlender`. Both have `run`, `script` and `read_file`, which is all `look` uses. `operations.snapshot` asks a `WorkstationBlender` to save the snapshot itself.

### A snapshot of the scene in a workstation

```bash
export BERD_STORAGE=modal://scenes
berd up
berd snapshot
```

When the Blender they take is a workstation ([which one](#which-blender-a-tool-or-a-command-takes)), `berd snapshot` and the tool `save_snapshot` save the scene that is open in the workstation, into the storage, where `berd submit` finds it like any other snapshot. The storage must be a [Modal Volume](DEVELOPMENT.md#modal-volume), and the one the workstation was started with.

- **`berd up` mounts one folder of the Volume.** When the storage is a Modal Volume, the sandbox gets the folder `workstations/<name>/` of that Volume at `/mnt/berd`, and `storage` in what `berd up` prints says which Volume. That is the Volume `BERD_STORAGE` names, and without the setting the Volume `berd`, because `berd up` runs with a Modal token; see [Where a job renders](#where-a-job-renders). The Volume is made when it does not exist. With a folder as storage nothing is mounted and `storage` is `null`.
- **The snapshot is made inside the workstation.** The side in the sandbox copies the open scene, packs it with the files it uses, checks it as [the pre-flight](DEVELOPMENT.md#pre-flight) does and writes scene, files and manifest into the mounted folder. It writes them as plain files: it builds no storage, since the storage of the command is the Volume as the user's machine sees it. Then it runs `sync` on the mounted folder, and answers only when that has come back. `berd` on the user's machine then moves them to `snapshots/<snapshot id>/` inside the Volume, the manifest last, so a snapshot that can be listed is whole.
- **What the `sync` is for.** A Volume shows a file that a container wrote by its name and size before it has its bytes, and until then the file reads as zeros from outside. A file that is moved while it reads as zeros stays zeros under its new name. The `sync` makes Modal take the bytes first. Measured on 27 Nov 2026 with a scene of 5 MB, files of 1 MB and a manifest: with the `sync`, which took 0.5 to 1.3 s, all three were whole at the first read from outside in 19 of 19 saves. Without it they were whole only 1.2 to 6.2 s after the answer in 11 of 11, and the bytes did not come in the order of the writes: in 6 of the 11 the manifest was whole while a file written before it was not. So no wait on the user's machine for the manifest could stand in for the `sync`.
- **Why a mount, and not a copy through the user's machine.** A scene with its files can be gigabytes. Through the mount they go from the workstation to the Volume inside Modal. The other way, the files would come down to the machine of the user or the agent and go up again, at the speed of that connection, and need that much free disk there.
- **What the sandbox can reach.** The folder `workstations/<name>/` of the one Volume, to read and to write. It does not get the Modal token, the other snapshots, the jobs, the frames or the videos. Code that runs in Blender there (a script of a scene file, or what `run_python` was given) can therefore spoil a snapshot of that workstation before it is moved, and nothing else in the storage.
- **`project`** names a folder in the workstation. For a scene that was sent with `--project`, that is the folder `project` in the answer of `berd up`, such as `/root/scenes/3f9a1c0b`: with it, the files of the project get no warning. The folder of the project on the user's machine is not a folder of the workstation, and naming it gets a warning for every file.
- **A scene that was sent with its files keeps them in the snapshot,** also the files from the folders beside the scene's that came with `--project`. The snapshot is packed in the workstation as on any machine: every file the scene uses there goes into it, wherever it is, and the paths in the copy of the scene are rewritten to where the files are in the snapshot. A job that renders the snapshot finds them there.
- **Errors**, each on one line:

  | When | The command says |
  | --- | --- |
  | The workstation was started without a Modal Volume as storage | That it has nowhere to save, and to stop it and start it again with `BERD_STORAGE=modal://<volume>` |
  | The workstation was started with another Volume | Both Volumes, and which one to set |
  | The storage of the command is not a Modal Volume | To set `BERD_STORAGE` to `modal://<volume>` for `berd up` and for the command |
  | The pre-flight check finds an error | Every finding, as for a local Blender. `--force` and `force` save anyway |

The tests of `berd` run `WorkstationBlender` against the pinned Blender with a window on the machine of the tests, with a stand-in for the sandbox that runs each command on that machine, and a folder in the place of the Volume. Two tests with the marker `modal` do the same against a sandbox of half a core and a Volume, which they remove afterwards: one sends a scene file in with the file beside it, opens it and saves a snapshot, the other does so for a scene with the folder of its project.

The start command of the sandbox is tested on the machine of the tests: a test runs it with a real Xvnc and the pinned Blender, with a stand-in for `websockify`, so it needs [the screen of a workstation](DEVELOPMENT.md#the-screen-of-a-workstation) on the machine and runs on Linux only. `berd up` and `berd down` are tested with stand-ins for Modal. Two tests carry the marker `modal`: each starts a sandbox of half a core in an app named `berd-test-` and 12 hex digits, for under half a minute, and stops the app afterwards.

## The menu bar

`berd menubar install` puts what runs on Modal, and what was spent there, into the menu bar. It does so through [SwiftBar](https://github.com/swiftbar/SwiftBar), a menu bar program for macOS that shows what a script prints. It is optional, and shows nothing the commands do not print: it reads [`berd running`](#what-runs-on-modal-now), [`berd cost`](#what-was-spent-on-modal) and [`berd jobs`](#the-jobs-of-a-storage).

```bash
brew install swiftbar
berd menubar install
```

Between the two lines, start SwiftBar once: at its first start it asks for the folder of its plugins, and `berd menubar install` writes into that folder.

```
berd 2 · $0.11/min
---
Running on Modal, at most $0.11 a minute
Job bf19bae50247: 10 of 48 frames, about 1 min 1 s left, $0.08 of $1.00 at most
    Cancel job bf19bae50247
Workstation ws-3f9a1c0b: $0.38 to $2.65 an hour, ends at 22:40 UTC
    Stop workstation ws-3f9a1c0b
Stop everything on Modal
    Cancel 1 job and stop 1 workstation
---
Today: $1.63 billed by Modal
This month: $14.22 billed by Modal
37 jobs ended this month, counted at $13.05 at most
Open Modal's usage page
---
Last jobs
bf19bae50247: rendering, 10 of 48 frames, $0.08 at most
0a1b2c3d4e5f: done, $0.22 at most
    Open the video
---
Refresh
```

The first line is what stands in the bar, the rest is the menu, and an indented line is in the submenu of the line above it. The amounts are an example.

- **In the bar** stands `berd` while nothing runs. While something runs, it has how many jobs and workstations run and what they cost a minute at the most. It is `berd ?` when what runs could not be read.
- **What the menu does.** It cancels a job, stops a workstation, [stops everything](#stopping-everything-on-modal), opens the video of a job that is done, opens Modal's usage page, and reads everything again. Each thing that stops something is in a submenu, so it takes two moves. The menu starts nothing and raises no limit.
- **The two sums of the bill** are the two apps of `berd`, the one that renders and the one of the workstations, for the day and the month that run, in UTC. What else the workspace ran is not in them. The third line is the jobs of the storage that ended this month, by their own count.
- **What could not be read is a line that says so,** with the reason in its submenu, and the rest of the menu stays. Without a token Modal accepts, that is the first two parts.
- **The plugin is a file of two lines,** `berd.1m.sh` in the folder of the plugins:

  ```sh
  #!/bin/sh
  BERD_STORAGE=modal://renders exec /Users/me/.local/bin/berd menubar lines
  ```

  - **It calls `berd` by its full path, and carries `BERD_STORAGE`** when the shell that installed it has one. A program that starts at login has neither the `PATH` nor the variables of a shell. A folder is written as its full path. After `berd` moved to another place, or for another storage, run `berd menubar install` again: it replaces the file.
  - **It holds no token.** The menu bar finds the Modal token in Modal's config, where [`berd setup`](#setting-up-a-machine) puts it. When the token of the shell is in its variables only, `note` in what the command prints says so, and `berd setup --store-token` stores it.
  - **`1m` in its name is how often SwiftBar runs it.** `--every 30s` and `--every 5m` write another name. Each run starts `berd` and asks Modal what runs, the bill of the month and the last jobs, which takes some seconds.
- **What `berd menubar install` prints:** `plugin`, the file it wrote; `calls`, the `berd` it calls; `every`; `storage`; `note`; and `remove`, the command that takes the file out again.
- **Where SwiftBar's folder is read from:** `defaults read com.ameba.SwiftBar PluginDirectory`. When SwiftBar has none yet, the command says how to get one and writes nothing. `--folder` names the folder instead.
- **On another system** the command asks for `--folder`. The file is a plugin as BitBar defined them, and other programs run such plugins: Argos on GNOME reads them from `~/.config/argos`, and its page lists every parameter the menu uses.
- **`berd menubar lines`** prints the menu, as the plugin does. **`berd menubar open <job id>`** opens the video of a job that is done with the program the local machine opens its link with; the menu calls it.
- **Not run in a menu bar.** On 29 December 2026 the commands ran on Linux. The plugin file was run by a shell, with a stand-in for `berd`, and the lines were held against what SwiftBar's and Argos's pages say a plugin prints. SwiftBar itself has not run it, and neither has Argos: how the menu looks, whether a click runs its command, and the read of SwiftBar's folder on a Mac are not seen.
- **In code.** `berd.menubar`: `install`, `menu`, which reads the three commands at the same time, and `lines`, which makes the menu from what they tell.

## How it works inside

[DEVELOPMENT.md](DEVELOPMENT.md), a file of [the repository of `berd`](https://github.com/strazan/berd), has what someone who works on `berd` needs: the tooling and the tests, and how snapshots, workers, the backends, the Modal app and storage work.

## Licence

Copyright (C) 2026 Sigge Labor

`berd` is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.

`berd` is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

You should have received a copy of the GNU General Public License along with `berd`: the file `LICENSE` at the top of the source archive, and `licenses/LICENSE` in the folder `berd-<version>.dist-info` of the installed package. If not, see <https://www.gnu.org/licenses/>.

The source of a release is its source archive: the `.tar.gz` file under "Download files" on the page of `berd` on PyPI.
