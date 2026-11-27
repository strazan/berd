# blendercloud

Render Blender scenes on cloud GPUs, driven from an AI client.

## Setting up a machine

One command sets a machine up for `bcloud`, once after `bcloud` is installed:

```bash
bcloud setup
```

```text
Signing in to Modal in the browser
Using the Modal token from Modal's config /Users/alice/.modal.toml
Installing Blender 5.2.5
Installed Blender 5.2.5: /Users/alice/.local/share/blendercloud/blender/blender-5.2.5-macos-arm64/Blender.app/Contents/MacOS/Blender
Installed /Users/alice/Library/Application Support/Blender/5.2/extensions/user_default/blendercloud
Backed up /Users/alice/.cursor/mcp.json as /Users/alice/.cursor/mcp.json.before-bcloud-20261127-151203-482911
Wrote /Users/alice/.cursor/mcp.json
Wrote /Users/alice/Library/Application Support/Claude/claude_desktop_config.json
Skipped Claude Code: no claude on PATH
Wrote /Users/alice/.cursor/skills/fast-preview/SKILL.md
...

ok         Modal           token from Modal's config /Users/alice/.modal.toml, accepted by Modal.
ok         Blender         5.2.5, /Users/alice/.local/share/blendercloud/blender/blender-5.2.5-macos-arm64/Blender.app/Contents/MacOS/Blender
ok         Blender add-on  enabled, in /Users/alice/Library/Application Support/Blender/5.2/extensions/user_default/blendercloud
ok         MCP server      /opt/homebrew/bin/bcloud mcp answers with 10 tools
ok         Cursor          blendercloud in /Users/alice/.cursor/mcp.json
ok         Claude Desktop  blendercloud in /Users/alice/Library/Application Support/Claude/claude_desktop_config.json
skipped    Claude Code     no claude on PATH. Once it is there: bcloud setup
ok         Skills          for Cursor. Claude Desktop takes them as an upload: the zip files in /Users/alice/blendercloud-skills, under Customize, Skills
ok         ffmpeg          /opt/homebrew/bin/ffmpeg, for a render on this machine

Open Blender (open /Users/alice/.local/share/blendercloud/blender/blender-5.2.5-macos-arm64/Blender.app) and start Cursor or Claude again. The AI client then sees and renders the scene that is open.
```

It does five things, each with a command that already exists, and goes on with the next when one fails:

| Part | What `bcloud setup` does | The same by hand |
| --- | --- | --- |
| Modal | Looks for a Modal token, and says where it found it: in the environment (`MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`) or in Modal's config (`~/.modal.toml`). It asks Modal whether it accepts the token, a request that starts nothing and costs nothing. Without a token, and with someone at a terminal, it starts Modal's own sign-in, which opens the browser and stores the token in Modal's config | `modal token new` |
| Blender | Takes the first Blender of the pinned version among: the one `BLENDERCLOUD_BLENDER` names, the one `bcloud blender install` installed, on a Mac `Blender.app` under `/Applications` and `~/Applications`, and `blender` on `PATH`. When there is none, it [installs the pinned one](#installing-blender). A Blender of another version is passed over and said so, because a job renders with the version that saved its snapshot | `bcloud blender install` |
| Blender add-on | Puts [the add-on of `bcloud`](#the-add-on-of-bcloud) into that Blender | `bcloud blender addon` |
| AI clients | Registers the MCP server `blendercloud`, which is `bcloud mcp`, with Cursor (`~/.cursor/mcp.json`), with Claude Desktop (`claude_desktop_config.json`), and with Claude Code through `claude mcp` when `claude` is on `PATH` | [Connecting an AI client](agent/README.md#connecting-an-ai-client) |
| Skills | Installs [the rule and the skills](agent/README.md#installing-the-rule-and-the-skills) | `bcloud skills` |

- **The check at the end** has a line for each part: `ok`, `missing`, `unchecked` or `skipped`, and for what is missing the command that fixes it. For the line `MCP server`, the command starts the server it registered, the way a client starts it, and counts its tools. `unchecked` is a token that Modal could not be asked about, for example without a network. `skipped` is a part this machine does not need: Claude Code where it is not installed, and ffmpeg, which only a render on this machine uses.
- **A client that is not on the machine.** The entries for Cursor and Claude Desktop are written on every machine, so a client that is installed later finds its server. Where setup finds no such client, the line says so after the entry: `ok  Cursor  blendercloud in /home/agent/.cursor/mcp.json. No Cursor was found on this machine: the entry is for one that is installed later.` Cursor is found by `cursor` or `cursor-agent` on `PATH`, by its settings folder (`~/Library/Application Support/Cursor` on a Mac, `~/.config/Cursor` on Linux), or on a Mac by `Cursor.app` under `/Applications` and `~/Applications`. Claude Desktop is found by `Claude.app` in those two folders, or by anything in the folder of its configuration that is not that configuration or a copy of it, since the app keeps its own files there.
- **The last lines** say what to do next. When a part is missing, the first names it: `Not set up yet: Modal. Its line above says what to do.` Then comes the step that follows, also when a part is missing: on a machine with a display to open Blender and start the AI client again, and on [a machine with no display](#a-workstation-from-the-tools) what the tool `start_workstation` is for. Only a machine that has a display and no Blender of the pinned version gets no such step.
- **Exit code.** 0 when nothing is missing, otherwise 1.
- **It never prints or logs a token, and stores one only when asked.** The sign-in is Modal's program, started with the terminal as it is: what it shows comes from Modal, and Modal writes its own config. `bcloud` reads no token out of it, and puts none into the configuration of a client. Only [`--store-token`](#an-agent-with-a-modal-token) stores a token, and it has Modal's own code write it into Modal's config.
- **It asks nothing at the terminal.** With a token on the machine it runs through. Without one it starts the sign-in only when both its input and its output are a terminal. An agent, or a script, gets the line `missing` for Modal and everything else set up. An agent that was given a token takes [`--store-token`](#an-agent-with-a-modal-token).
- **A token that is only in the environment** reaches `bcloud mcp` only in a client that passes its environment on to its servers. The check says so, and names the step that changes it: [`bcloud setup --store-token`](#an-agent-with-a-modal-token). Cursor's command line client, for one, starts servers with a handful of variables. On a designer's machine the sign-in stores the token in Modal's config, where every client finds it.
- **The server entry.** `command` is the full path of the `bcloud` that ran the setup, because an app that is not started from a shell does not search the shell's `PATH`, and `args` is `["mcp"]`. In its `env` block the setup sets two variables and removes them when they are not needed: `BLENDERCLOUD_BLENDER`, when the Blender it found is not the one `bcloud` finds by itself, and `BLENDERCLOUD_FFMPEG`, the ffmpeg on `PATH`. Other variables someone put into that block stay.
- **Nothing else in a client's configuration changes.** Other servers and settings stay as they are, and a file whose JSON says the same already is not rewritten. A configuration that is not valid JSON is left alone and named as missing.
- **Every file is backed up before it changes.** The copy lies next to the file as `<name>.before-bcloud-<date>-<time>`, with the same mode. It is made readable by its owner alone and gets the mode of the file once it is complete, so what a configuration holds is at no moment open to more users than the file is. That includes `~/.claude.json`, which Claude Code itself rewrites when the server is registered. A file that is created has no backup.
- **A second run changes nothing.** Every line then says `Unchanged` or `Found`, no file is written and no backup is made. After an update of `bcloud`, the same command updates the skills, the add-on and the server entry.
- **A server entry of `bcloud connect` is replaced.** `bcloud connect` points the entry `blendercloud` at a Blender on another machine; `bcloud setup` points it at this machine again. The backup holds the other one.
- **Still by hand:** open Blender; start the AI client again, so that it starts the server; and in Claude Desktop, upload the skills, because it reads no folder.

### An agent with a Modal token

An agent, also one on a cloud machine, is given a Modal token in two variables. One command then sets the machine up so that `bcloud` in a shell and `bcloud mcp` in an AI client both use that token:

```bash
export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
bcloud setup --store-token
```

```text
Using the Modal token from the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET)
Stored the Modal token of the environment in /home/agent/.modal.toml
...
ok         Modal           token from the environment (MODAL_TOKEN_ID and MODAL_TOKEN_SECRET), accepted by Modal. Modal's config /home/agent/.modal.toml holds it too, so the MCP servers of every AI client find it.
```

- **Why it is needed.** An AI client starts `bcloud mcp` itself, with an environment of its own. Claude Code passes the environment it was started with on to the server. Cursor's command line client passes a handful of variables, the home folder among them and the token not. A `bcloud mcp` without a token keeps its files in a folder and renders on the machine, while `bcloud` in the shell uses Modal, and neither finds the snapshots and jobs of the other. Modal's config is in the home folder, so a server finds a token that is stored there in every client.
- **What `--store-token` adds to the setup.** It hands the token of the two variables to the code of the Modal client that stores a token, the one behind `modal token set`. That code asks Modal whether the token is good and for the name of its workspace, and writes the token into Modal's config, `~/.modal.toml`, as the profile of that name, which becomes the active one. Everything else is `bcloud setup` as it is.
- **Only on request.** Without the option nothing is stored, and the check says for a token that is only in the environment: "`bcloud setup --store-token` stores it in Modal's config, where every client finds it."
- **Where the token goes.** Into Modal's config and nowhere else: not into the configuration of a client, not onto the screen, not into a log. `bcloud` reads the two variables in a process of its own that gets them through its environment, so the token is on no command line either.
- **The file.** A `~/.modal.toml` that is not there yet is made readable by its owner alone; Modal's client by itself would make it with the mode the umask gives. One that is there is [copied aside](#setting-up-a-machine) first and keeps its mode. The profiles it holds stay in it, and are no longer the active one.
- **A second run changes nothing**: it says `Unchanged` for the file, writes nothing and makes no copy.
- **A token Modal refuses, or a Modal that does not answer,** stores nothing. The line for Modal is then `missing`, with the reason.
- **The check looks the way a client's server does.** It asks, in a process that has the token variables and otherwise only what a client passes on, whether Modal's config holds the same token. `MODAL_CONFIG_PATH` and `MODAL_PROFILE` make Modal keep its config elsewhere or use another profile, and a server does not get them: with one of them set, the token is stored where a server does not look, and the line is `missing` and says so.
- **A server that is running has read Modal's config already.** Start the AI client, or the server in it, again after the first `--store-token`.
- **The token then stays on the disk of the machine**, also after the shell that held the variables has ended, and in an image that is made of the disk. To take it away again, delete its profile from `~/.modal.toml`, or the file. On Modal's free plan every token can do everything in its workspace.
- **On a machine that is someone's own**, the option changes which token Modal uses there for everything. It is for a machine that an agent was given a token for.

## Rendering a scene

`bcloud` takes the scene that is open in Blender to a video. With a Modal token on the machine and nothing else set, the files go to [Modal](https://modal.com) and the job renders there. See [Where a job renders](#where-a-job-renders).

```bash
bcloud snapshot
bcloud submit <snapshot id>
bcloud status <job id>
bcloud preview <job id>
bcloud video <job id>
```

| Command | Does | Prints |
| --- | --- | --- |
| `bcloud snapshot` | Saves a packed copy of the open scene to storage, unsaved changes included. See [Snapshot](#snapshot) | The manifest without its list of files: `snapshot_id`, `size`, `sha256`, frame range, `frame_rate`, `engine`, `resolution`, `findings` |
| `bcloud submit <snapshot id>` | Starts a job that renders every frame of the snapshot and encodes the video. Returns at once; the job keeps running in the background | `job_id`, `snapshot_id`, `frame_start`, `frame_end`, `frame_rate`, and the [limits of the job](#limits-of-a-job): `max_workers`, `max_cost` |
| `bcloud status <job id>` | Shows how far the job is | `state` (`rendering`, `stitching`, `done`, `failed` or `cancelled`), `frames_done`, `frames_total`, `last_error`, `seconds_running`, `seconds_left`, `rendered_on`, `estimated_seconds`, `estimated_cost` |
| `bcloud preview <job id>` | Writes one rendered frame as a JPEG, scaled down to at most 1024 pixels on its longer side | `frame`, `image` (the path of the JPEG), `width`, `height` |
| `bcloud video <job id>` | Gives a link to the video of a job that is `done` | `link`, `size` in bytes, `duration` in seconds, `expires_at` |
| `bcloud cancel <job id>` | Stops a job. A job that has ended stays as it is | The same as `status` |

Every command prints one JSON object and exits 0. When it cannot do its work it prints `bcloud <command>: <reason>` on stderr and exits 1. A command line it does not understand exits 2.

| Option | Command | Default | Sets |
| --- | --- | --- | --- |
| `--storage STORAGE` | all | `BLENDERCLOUD_STORAGE`, then the Modal Volume `blendercloud` if the machine has a Modal token, then `~/blendercloud` | Storage that holds snapshots, frames and videos: a folder, or `modal://<name>` for a [Modal Volume](#modal-volume). It also decides [where a job renders](#where-a-job-renders) |
| `--project FOLDER` | `snapshot` | none | Adds a warning for each file the scene uses from outside this folder |
| `--force` | `snapshot` | off | Saves the snapshot although the pre-flight check found an error |
| `--blender PATH` | `submit` | `BLENDERCLOUD_BLENDER`, then the Blender that [`bcloud blender install`](#installing-blender) installed, then `blender` on `PATH` | Blender that renders a job on this machine. Not used for a job on Modal |
| `--ffmpeg PATH` | `submit` | `BLENDERCLOUD_FFMPEG`, then `ffmpeg` on `PATH` | ffmpeg that encodes the video of a job on this machine. Not used for a job on Modal |
| `--max-workers N` | `submit` | `BLENDERCLOUD_MAX_WORKERS`, then 4 | Most workers that render a job on Modal at once, 10 at most. See [limits of a job](#limits-of-a-job) |
| `--max-cost DOLLARS` | `submit` | `BLENDERCLOUD_MAX_COST`, then 1 | Most a job on Modal may cost, in US dollars, before it is stopped |
| `--keep-days DAYS` | `submit` | `BLENDERCLOUD_KEEP_DAYS`, then 30 | Days after which Modal [removes the old jobs](#expiry-of-old-jobs) of this storage |
| `--start-minutes MINUTES` | `submit` | `BLENDERCLOUD_START_MINUTES`, then 10 | Minutes a chunk of a job on Modal may wait for a worker to start on it before [the job is stopped](#a-chunk-that-no-worker-starts-on) |
| `--wait SECONDS` | `status` | 0 | Answers when the state of the job changes, and otherwise after this many seconds, with the frames done as they are then. 0 to 30. A job that has ended is answered at once |
| `--frame N` | `preview` | The last frame rendered so far | Frame to show |
| `--size PIXELS` | `preview` | 1024 | Longer side of the image at most, 512 to 1024. A smaller frame is not enlarged |
| `--output FILE` | `preview` | `blendercloud-previews/<job id>_frame_0001.jpg` in the temporary directory | Where the JPEG is written |
| `--expires-in MINUTES` | `video` | 60 | How long the link stays valid. A link into a storage folder is a `file://` address and does not expire |

`bcloud snapshot` talks to the Blender that `look` talks to: it must be open with an MCP add-on enabled, on the port in `BLENDER_MCP_PORT` (default 9876). [`bcloud blender addon`](#the-add-on-of-bcloud) puts the add-on of `bcloud` into Blender. When the pre-flight check finds an error, the command prints every finding, saves nothing and exits 1.

`bcloud submit` refuses a job that cannot finish, before anything is written or started:

- The snapshot must be complete in storage.
- The scene must render every frame of its range. A frame step other than 1 is refused.
- For a job on this machine: the Blender executable must exist and be the version that saved the snapshot, and ffmpeg must exist and have the `libx264` encoder.
- For a job on Modal: Modal must have a worker with the Blender version that saved the snapshot. `bcloud submit` deploys the app that renders when it is missing or older than this `bcloud`. See [the Modal backend](#the-modal-backend).

The frame rate of the video is the one of the scene. Blender keeps the base of its frame rate as a 32-bit number, so 24 over 1.001 arrives as 24 over 1.0010000467; the snapshot rounds the base to six decimals, and the video plays at exactly 24000/1001.

A preview of a frame with transparency shows it over black.

`bcloud status` tells the time as well, so that an agent without a clock can pass it on:

- `seconds_running` counts from the submit of the job: until now while the job is at work, and until the last thing was written for it once it has ended.
- `seconds_left` is an estimate for a job that is rendering. The time of a frame is the time between two frames of one chunk, so what comes before the first frame of a chunk, such as the start of a worker and of Blender, does not count as rendering. The frames that are left are then laid out over the workers of the job, `max_workers` of its `job.json`: a chunk that is at work needs its own frames, and a chunk that has not started waits for the first worker that gets free. It is `null` until one chunk has two frames, while the video is encoded, and for a job that has ended. A job whose chunks have one frame each is estimated from the time between its frames as they came.

Both are worked out from the times storage keeps for the objects of the job, so they need nothing from the backend that renders it. With a storage that keeps no times both are `null`.

`estimated_seconds` and `estimated_cost` are what a job on Modal works out for the whole job from the first three frames of one of its chunks: see [test render and estimate](#test-render-and-estimate). They are `null` until then, and for a job on this machine.

`bcloud status` also tells which devices Cycles rendered on, in `rendered_on`. It has one entry for each range of frames that rendered on the same devices, so a job that rendered on one machine has one entry:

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

- `scene_device` is what the render settings of the scene are set to: `CPU` or `GPU`, which Blender shows as GPU Compute.
- `devices` are the devices Cycles says it path traced on. They are read from the report Cycles logs after a frame, not from a setting. `type` is `CPU`, `METAL`, `OPTIX`, `CUDA`, `HIP`, `HIPRT` or `ONEAPI`, and `name` is the name Cycles gives the device.
- `note` is a sentence when the scene is set to GPU compute and only the CPU rendered. Otherwise it is `null`.
- A range appears once the first frame of its chunk is rendered. Frames that render with another engine than Cycles have no entry.

The same operations are plain functions in `blendercloud.operations`: `snapshot`, `submit`, `status`, `cancel`, `fetch_preview` and `fetch_video`. `bcloud` only parses the command line, calls them and prints what they return.

### Where a job renders

The storage decides it, and nothing else does.

| Storage setting (`--storage` or `BLENDERCLOUD_STORAGE`) | Modal token on the machine | Files are kept in | The job renders |
| --- | --- | --- | --- |
| None | Yes | The Modal Volume `blendercloud` | On Modal |
| None | No | The folder `~/blendercloud` | On this machine |
| `modal://<name>` | Needed | The Modal Volume `<name>` | On Modal |
| A folder | Either | That folder | On this machine |

- **A Modal token is the two variables `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or the token that `modal token new` wrote** to `~/.modal.toml`. Both variables must be set and not empty. It is the token the Modal client itself would use.
- **A machine with a Modal token and a Blender of its own renders on Modal.** `BLENDERCLOUD_BLENDER`, `BLENDERCLOUD_FFMPEG`, `--blender`, `--ffmpeg` and the Blender of `bcloud blender install` are for a job on this machine, and a job on Modal does not use them. The Blender that is open is still the one `bcloud snapshot` and `look` talk to.
- **To render on this machine although it has a token, name a folder:** `BLENDERCLOUD_STORAGE=~/blendercloud`, or `--storage ~/blendercloud` on every command of the job.
- **A job stays where it was submitted.** `status`, `preview`, `video` and `cancel` find it only with the storage it was submitted with. A machine that gets a token later no longer sees the jobs in `~/blendercloud` unless the folder is named.
- **Rendering on Modal is billed to the Modal workspace of the token.** The first `bcloud submit` puts [the app that renders](#the-modal-backend) into that workspace by itself, and the first `bcloud snapshot` makes the Volume.

### As MCP tools

`bcloud mcp` serves the same operations to an AI client as tools, next to [`look`](agent/README.md#look) and [`run_python`](#run_python), so a client without a shell can render too. Each tool calls the function its command calls.

| Tool | Command | Arguments | Returns |
| --- | --- | --- | --- |
| `save_snapshot` | `bcloud snapshot` | `project` and `force`, both optional | The JSON object the command prints |
| `submit_render` | `bcloud submit` | `snapshot_id` | The JSON object the command prints, at once |
| `job_status` | `bcloud status` | `job_id`; `wait_seconds`, optional | The JSON object the command prints |
| `fetch_preview_frame` | `bcloud preview` | `job_id`; `frame` and `size`, both optional | A JSON object with `job_id`, `frame`, `width` and `height`, then the JPEG as an image the model sees. No file is written |
| `fetch_video` | `bcloud video` | `job_id`; `expires_in_minutes`, optional | The JSON object the command prints |
| `cancel_job` | `bcloud cancel` | `job_id` | The JSON object the command prints |
| `start_workstation` | `bcloud up` | `scene`, optional | The JSON object the command prints, or `"state": "starting"` while the start takes longer than a client waits. See [A workstation from the tools](#a-workstation-from-the-tools) |
| `stop_workstation` | `bcloud down` | none | The JSON object the command prints |

- **No tool waits for a render.** `submit_render` returns the job id, and the job goes on in the background, also after the client has closed the server. The client calls `job_status` to see how far it is.
- **`job_status` can wait, for 30 seconds at most.** With `wait_seconds` it answers when the state of the job changes, and otherwise after that many seconds, with the frames done as they are then. A frame that gets done does not end the wait, so a client follows a job with one call per half minute, also a client without a shell. A job that has ended is answered at once. The most is 30 seconds because an AI client gives up on a tool call that takes too long: the shortest such limit found for Cursor, Claude Desktop and Claude Code is 60 seconds, and the wait stays at half of it. A longer wait is refused. Without `wait_seconds` the tool answers at once, as before.
- **Errors.** A tool that cannot do its work returns an error with the reason its command prints, such as `Error executing tool submit_render: Blender was not found as 'blender'. Set BLENDERCLOUD_BLENDER to the Blender executable. Without that setting, bcloud takes the Blender that `bcloud blender install` installs.` When the pre-flight check finds an error, `save_snapshot` saves nothing and returns every finding on a line of its own. Its `force` argument saves the snapshot anyway.
- **Settings.** The server takes one option, [`--workstation`](#the-blender-of-a-workstation-as-the-blender-of-bcloud-mcp). It reads `BLENDERCLOUD_STORAGE`, `BLENDERCLOUD_BLENDER`, `BLENDERCLOUD_FFMPEG`, `BLENDERCLOUD_MAX_WORKERS`, `BLENDERCLOUD_MAX_COST`, `BLENDERCLOUD_KEEP_DAYS`, `BLENDERCLOUD_START_MINUTES`, `BLENDER_MCP_PORT` and `BLENDERCLOUD_WORKSTATION` from its environment and falls back to the defaults of the commands. So it renders with the Blender that `bcloud blender install` installed when nothing names another one. With a Modal token it keeps the files on Modal and `submit_render` renders there, unless `BLENDERCLOUD_STORAGE` names a folder; see [Where a job renders](#where-a-job-renders). An AI client starts the server with the environment its configuration gives it, which is not the one of a shell: a token that is only in the variables of a shell may not reach the server. The token in `~/.modal.toml` does, and [`bcloud setup --store-token`](#an-agent-with-a-modal-token) puts the token of the variables there.
- **Version.** The server tells a client the version of the `blendercloud` package it runs from, as the version of the server `blendercloud`. A client that shows the versions of its servers shows which `bcloud` answers.
- **Where the files are.** The tools run on the machine `bcloud mcp` runs on. With a storage folder, the link of `fetch_video` is a `file://` address on that machine. With a Modal Volume it is an `https://` address that opens anywhere.
- **Approval.** `job_status`, `fetch_preview_frame` and `fetch_video` are marked as read-only, like `look`. `save_snapshot` and `submit_render` are marked as changing nothing that exists, and `cancel_job`, `run_python`, `start_workstation` and `stop_workstation` as destructive: a start with a `scene` replaces what is open in the workstation, and a stop loses it.
- **Size.** The definitions of all ten tools together stay under 4,800 characters, so they cost a client little context. A test fails when they grow past that. They are at 4,793. The limit was 4,000 for the eight tools before the two of the workstation, which take about 800. The schema of a tool's arguments is sent without the titles that the MCP SDK makes up from the names of the function and its arguments (`save_snapshotArguments`, `Project`): they say nothing the names do not say.
- **Order.** [The render-flow skill](agent/README.md#render-flow) teaches an agent which tool to call when, from the open scene to the video. [`bcloud skills`](agent/README.md#installing-the-rule-and-the-skills) installs it for Cursor, Claude Code and Claude Desktop.

### `run_python`

`run_python` runs Python in the Blender that `look` looks at. It is how an agent changes the scene with `bcloud mcp` alone, without the Blender MCP server next to it.

| Argument | |
| --- | --- |
| `code` | Python, run in Blender with `bpy` at hand. What it puts in the dict `result` comes back, so the values must be ones JSON has |

```python
import bpy

bpy.data.objects["Cube"].location.z = 2.5
result = {"z": bpy.data.objects["Cube"].location.z}
```

returns `{"result": {"z": 2.5}}`.

- **Which Blender.** The one on port `BLENDER_MCP_PORT` of the machine `bcloud mcp` runs on, through the MCP add-on that listens there, or the Blender of [the workstation](#the-blender-of-a-workstation-as-the-blender-of-bcloud-mcp) that `--workstation` names.
- **It can do whatever Blender's Python can:** change and delete what is in the scene, read and write files of the machine Blender runs on, and use its network. Nothing checks the code. So the tool is marked as destructive and as reaching outside (`destructiveHint` and `openWorldHint`), and as neither read-only nor idempotent: a client that asks its user before such a tool runs keeps asking for this one. Leave that question on. Code that came out of a file or a web page an agent has read is code a stranger wrote.
- **Errors.** When the code raises, the tool returns an error with Blender's traceback, whose last lines name the line of `code` and the exception. What the code changed before it raised stays changed.
- **One at a time.** Blender runs one piece of code at a time, on its main thread, and its window does not react meanwhile. A second call waits for the first.
- **No command.** `bcloud` has no command that does the same.

## Installing Blender

`bcloud blender install` puts the Blender that `bcloud` is pinned to on a machine that has none. It needs no checkout of this repository, only the installed package.

```bash
bcloud blender install
```

- **What it installs.** The build of the pinned version for this machine: Linux on x86-64 or macOS on Apple silicon. On another machine it exits 1, says so and installs nothing.
- **Where.** `blendercloud/blender/` in the data folder of the user: `XDG_DATA_HOME`, or `~/.local/share` when that is not set, on macOS too. It needs no root and touches nothing else. About 1.2 GB on Linux.
- **Every download is checked.** The package carries the pins in `locks/versions.toml`: the version and, per platform, the archive, its SHA256 and its sources. The command tries each source in order and keeps only an archive with the pinned SHA256, so a mirror serves when blender.org refuses. The archive is deleted once it is unpacked.
- **It asks nothing**, so an agent can run it. Progress goes to stderr: the source it tries, why it skips one, and every ten seconds how far the download is.
- **What it prints.** One JSON object: `version`, `blender` (the path of the executable) and `source` (the address the archive came from). It then exits 0.
- **`bcloud` then finds that Blender with no setting.** `bcloud submit`, the tools of `bcloud mcp` and `bcloud-worker` take, in this order: the Blender named with `--blender`, the one `BLENDERCLOUD_BLENDER` names, the installed one, and `blender` on `PATH`. So a Blender the user points to still wins, and the command says so on stderr when the variable names another Blender than the installed one. The installed Blender is looked up by the pinned version: after an upgrade of `bcloud` to another pin, run the command again.
- **A second run does nothing.** It prints the same object with `source` as `null`.
- **It starts the Blender it installed** with `--version`. When that Blender does not start, the command exits 1 with what Blender said. On Linux it then names the system libraries Blender loads and the `apt-get` line that installs them on Debian and Ubuntu. That line needs root, which the command never asks for. Blender stays installed, and a second run checks it again.
- **macOS.** The build is a disk image. The command mounts it with `hdiutil`, without showing it in Finder, copies `Blender.app` out with `ditto` and detaches it. Both tools are part of macOS. This path has not run on a Mac yet: the tests run it against stand-ins for the two tools.
- **Not installed:** ffmpeg, and a Blender for Windows.

### The add-on of `bcloud`

`look`, `run_python` and `bcloud snapshot` reach the Blender that is open through an add-on that listens on a port of the machine. `bcloud` brings one of its own:

```bash
bcloud blender addon
```

- **What it does.** It installs the add-on `blendercloud` in Blender and switches it on, through Blender's own command for extensions (`blender --command extension install-file`). The add-on is three files of the package: a manifest and two scripts. Nothing is downloaded.
- **Which Blender.** The one `--blender` names, or else the one `bcloud` renders with: `BLENDERCLOUD_BLENDER`, then the Blender that `bcloud blender install` installed, then `blender` on `PATH`. Blender keeps add-ons per user and per version, in its own settings folder, so every Blender of that version on the machine has it afterwards.
- **What the add-on does.** A Blender with a window listens on `127.0.0.1`, on the port in `BLENDER_MCP_PORT` (default 9876), from its start. It runs the Python that `bcloud` sends there and answers with the result, in the format of the MCP add-on of Blender Lab. It needs no online access in Blender's preferences, since it reaches nothing outside the machine. A Blender in the background, such as the one that renders a job, does not listen.
- **A port that is taken.** When another Blender, or another MCP add-on in the same Blender, holds the port, the add-on says so once in Blender's console and tries again every two seconds. `bcloud` works with whichever add-on answers on the port.
- **What it prints.** One JSON object: `blender` (the executable), `addon` (the folder the add-on is in) and `changed`. It then exits 0. When Blender does not take the add-on, the command exits 1 with what Blender said.
- **A second run does nothing**, and prints `changed` as `false`. The command starts Blender in the background to ask which add-ons it has, about a second, and installs only when the add-on is missing, switched off, or not the one this `bcloud` ships. So after an update of `bcloud`, the same command updates the add-on.
- **A Blender that is open** while the command runs has the add-on from its next start.
- **Switching it off.** In Blender, under Preferences, Add-ons, as any add-on. The port closes at once.
- **Whoever can connect to the port runs Python as the user.** That is every program of this machine, and no other machine: the port is open on `127.0.0.1` only. The MCP add-ons of Blender Lab and of `mcp-for-blender` work the same way. A request has to start with the JSON itself, which a web page cannot send: a browser puts the lines of HTTP first.
- **Licence.** Blender refuses an extension whose manifest names no licence. The manifest names GPL-3.0-or-later, the licence of Blender, whose Python API the two scripts import.

## Preview page

A local page that always shows the newest preview image, so the scene can be watched in a browser tab while the agent works on it.

```bash
uv run python -m blendercloud.preview_page <path>
```

`<path>` is the folder preview images are written to, or one image file that is replaced in place. The command prints the address of the page, `http://127.0.0.1:8765/` unless `--port` picks another port.

The page shows the most recently modified PNG, JPEG or WebP and swaps in each new one once its file has stopped changing. It listens on `127.0.0.1` only. To watch from another machine, forward the port over SSH.

## Development

Tooling is [uv](https://docs.astral.sh/uv/) 0.13.10; `pyproject.toml` rejects any other version. Python is 3.13, the Python inside the pinned Blender; `uv sync` downloads it.

```bash
curl -LsSf https://astral.sh/uv/0.13.10/install.sh | sh
uv sync
uv run bcloud blender install
npm ci --prefix tests/azurite --ignore-scripts
uv run pytest
uv run ruff check
uv run ruff format
```

The tests also need `ffmpeg` and `ffprobe` on `PATH`.

The tests of `bcloud connect` run MCP sessions through an SSH server they start themselves, as the current user and on a free port of `127.0.0.1`. They need `ssh`, `sshd` and `libnss_wrapper`, which lets `ssh` take a temporary folder for the home directory (`sudo apt-get install openssh-server libnss-wrapper`). `libnss_wrapper` exists on Linux only; on other systems the tests that need it are skipped.

### What an install brings

`pyproject.toml` names what the package requires, and `uv.lock` pins the versions the tests run with.

- **The Modal client is required, at one exact version.** Every install then runs the version of `modal` the code was checked with, and a newer client arrives only with a change of that line in `pyproject.toml`. The [Modal Volume storage](#modal-volume) calls it, and [the Modal app](#the-modal-app) is defined with it. Importing it needs no Modal token; using either does.
- **The Azure packages are the extra `azure`.** A plain install leaves out `azure-identity`, `azure-storage-blob` and the packages only they need; see [Azure Blob](#azure-blob). `uv sync` installs them, because the `dev` group names `blendercloud[azure]`, so the tests of the Azure Blob storage run in every checkout and in CI.
- **`certifi` is required by name.** The download of `bcloud blender install` trusts the certificate authorities of `certifi` on top of those of the system, so it also works on a machine that has none, such as a bare container. The Modal client installs `certifi` anyway, so this adds no package.
- **`packaging` is required by name.** It compares the version of this `bcloud` with the one that deployed [the Modal app](#the-modal-backend). It is one small package without requirements of its own.
- **A plain install is tested.** `tests/test_install.py` installs the package from `uv.lock` into a new environment, without the `dev` group and without the extra. There it checks that no Azure package is present, that every module imports, that `bcloud` and `bcloud-worker` start, that `bcloud blender install` finds its pins and the Blender it installed, that `modal` imports, and that making an `AzureBlobStorage` says what to install. `uv` takes the packages from its cache, where `uv sync` put them.

### Blender

`src/blendercloud/locks/versions.toml` pins the Blender version and, per platform, the archive, its SHA256 and where to download it. The file is part of the package, so an installed `bcloud` has the same pins as the checkout it was built from. `blendercloud.core.blender_lock` reads it: `pinned_version()` is the Blender version, and `pinned_blenders(platform)` lists the builds pinned for a platform such as `linux-x86_64`, each with its version, archive, SHA256 and sources. A platform without a pinned build has an empty list.

[`uv run bcloud blender install`](#installing-blender) installs the build pinned for the current platform, and a second run does nothing. A checkout has no Blender of its own: the tests use the one in the data folder of the user. CI keeps that folder in its cache under the hash of the pins.

Tests reach Blender through the `blender` fixture, which is the path of the executable. It is the installed build unless `BLENDERCLOUD_BLENDER` points at another one. The `blender_version` fixture is the pinned version. On a platform without a pinned build, install the pinned version and set `BLENDERCLOUD_BLENDER`.

`tests/test_blender_executable.py` downloads from files and installs into temporary folders, so it needs no network. The disk image of macOS is tested on every platform with stand-ins for `hdiutil` and `ditto` that record how they were called. `tests/test_install.py` runs `bcloud blender install` of a plain install from another folder, which shows that the pins are in the package.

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
BLENDERCLOUD_TEST_AZURE_ACCOUNT=https://<account>.blob.core.windows.net uv run pytest tests/test_storage.py tests/test_azure_storage.py
```

Each test then also runs in a new container of that account and deletes it afterwards.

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
- **A test that needs Modal never opens the registers a workspace uses.** [The sweep](#the-sweep) and [the expiry](#expiry-of-old-jobs) keep a register each, the Dicts `blendercloud-jobs` and `blendercloud-storages`, one for an environment whatever the name of the app. In a test with the marker, whoever asks Modal for a Dict of one of those names gets one named `blendercloud-test-`, 12 hex digits and `-jobs` or `-storages` instead, so a submit in a test registers its job and its storage there. The Dicts are removed after the test, also when it failed. This holds for the process of the tests. The app a test deploys is not covered: if Modal ran its sweep on schedule, that run would open the real registers. None was seen to: a test stops its app within a minute or two, and the sweep is due every 5 minutes.
- **A test that needs Modal has a hard time limit**: 300 seconds for its setup, for its body and for its teardown each, or what the marker says, `@pytest.mark.modal(seconds=60)`. A part that takes longer is stopped and fails, and the traceback ends at what it was waiting for. The fixtures still clean up after it, so an app that a test deployed is stopped also when the test fails or runs out of time. The limit needs `SIGALRM`, so it is not there on Windows.
- **A test whose deploy meets Modal's limit on how fast apps are made does not fail on it**: the deploy [waits and tries again](#the-modal-app), for the fixtures that deploy an app and for a submit that deploys. Two of 73 tests failed on that limit in one run of 27 Nov 2026, each right after two other tests had deployed.
- **A job that a test starts on Modal ends by itself**, in about a minute at most. A test that stops before it has cancelled its job then leaves no render running for long. On 27 Nov 2026 a test with a job of 400 frames stalled before its cancel, and the job rendered for 14 minutes. The test that cancels a job while it renders needs a job that lasts some seconds, so it renders 60 frames of 1920x1080: about half a second each on eight cores.

```bash
MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=... uv run pytest -m modal
```

The tests in `tests/test_storage.py` carry the marker for the [Modal Volume storage](#modal-volume), as `[modal]`, and `tests/test_modal_storage.py` holds the tests of that storage alone.

- Each test gets a Volume named `blendercloud-test-` and 12 hex digits, and removes it and the Dict of that name afterwards. Before the first of them, a run removes such Volumes and Dicts that are older than an hour: what a run that was stopped left behind.
- Apart from the tests of links they start no container, so they cost time and no money. The tests that start render workers are in `tests/test_modal_app.py` and `tests/test_modal_backend.py`; see [the Modal app](#the-modal-app) and [the Modal backend](#the-modal-backend).
- The tests that fetch a link take the fixture `links_are_served`. It deploys the app once in a run, under a name of its own, points `link` at that app and stops it after the last test. Each fetch starts or uses a small container of the function `links`, without Blender and without a GPU: a fraction of a cent for a run.

## Snapshot

A snapshot is a copy of the scene that is open in Blender, packed with every file the scene uses. Renders run from snapshots, so the scene can be edited while it renders.

```python
from blendercloud.core.snapshot import fetch_snapshot, read_manifest, save_snapshot

manifest = save_snapshot(storage)
manifest = read_manifest(storage, manifest.snapshot_id)
scene = fetch_snapshot(storage, manifest.snapshot_id, folder)
```

`save_snapshot(storage, blender=None, *, project=None, force=False)` talks to the Blender that `look` talks to, unless it is given another `LiveBlender`. It takes three steps:

1. The running Blender saves a copy of the scene, unsaved changes included, into a temporary folder. The open scene, its file on disk and its unsaved state stay as they are.
2. A second Blender, in the background, finds the files the copy uses with [Blender Asset Tracer](https://projects.blender.org/blender/blender-asset-tracer) and makes every path relative to the scene. It also checks the scene; see pre-flight below.
3. The scene and its files go to storage. The manifest is written last, so a snapshot that has a manifest is complete.

A snapshot that fails while it is stored leaves nothing: what it had written is removed again, within a minute at most. If the storage does not answer for the removal either, files stay under `snapshots/<snapshot id>/` without a manifest, which nothing reads. Saving again is safe either way, because every snapshot gets a new id. When the storage is a Modal Volume that does not answer in time, also one that the first snapshot is about to make, the command says so: `bcloud snapshot: Modal did not answer within 60 seconds when a write looked up the Volume blendercloud. Try again. No snapshot was saved, and saving again is safe: it makes a new snapshot.` See [Modal Volume](#modal-volume) for the limits.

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
| `source` | Path of the `.blend` that was open, `null` for a scene that was never saved |
| `scene`, `engine` | Name of the scene that renders, and its render engine |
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
| `missing_file` | error | A file the scene uses is not on disk |
| `simulation` | error | Cloth, a soft body, particles, dynamic paint, rigid bodies or a fluid is not baked, or is baked to a disk cache next to the scene file. Workers render frames in any order, and a snapshot does not carry that cache |
| `engine` | error | The render engine is not Cycles, EEVEE or Workbench, so it comes from an add-on |
| `scripts` | warning | The scene has a driver that runs Python, or a script that registers itself. Workers do not run them |
| `outside_project` | warning | A file comes from outside the folder passed as `project`. It is in the snapshot all the same. Without `project` nothing is flagged |

An error stops the snapshot with `PreflightError`, which carries the findings, and nothing is stored. With `force=True` the snapshot is saved anyway and its manifest keeps the findings.

Not checked: bakes of Geometry Nodes simulation zones, and add-ons other than the render engine.

## Worker

`bcloud-worker` does the work of one render job. The job is a `jobs/<job id>/job.json` in storage, and its scene is the snapshot under `snapshots/<snapshot id>/`.

```bash
bcloud-worker render-chunk --job <job id> --start 1 --end 8
bcloud-worker stitch --job <job id>
```

`render-chunk` renders the frames of the range that storage does not hold yet, in one Blender process, and stores each as `jobs/<job id>/frames/frame_0001.png` as soon as it is rendered. Running it again, or twice at once, is harmless. It refuses a Blender other than the version the job names, and it does not run scripts embedded in the scene. It refuses a job that is cancelled, one that has `jobs/<job id>/cancelled` in storage: it starts no Blender then and exits 1. A cancel that comes while it renders does not stop it; stopping work in progress is up to the backend that started it. A backend can name more keys that end a job, `ended_by`, and a chunk of a job that has one of them is refused in the same way, with a `JobEndedError`; the worker on Modal names the claim of the job.

**A scene that is set to GPU compute renders on the GPU of the machine.** Blender lists its GPUs only when something asks, and Cycles renders on the CPU when none is listed, so `render-chunk` asks before the first frame:

- **A GPU that the Cycles preferences of the user already use stays as it is set**, with its backend and with the devices that are switched on beside it.
- **Otherwise the first backend that lists a GPU is selected, and all its GPUs are switched on:** Metal, then OptiX, then CUDA. That is Metal on a Mac, and OptiX on an NVIDIA GPU, or CUDA where OptiX lists none.
- **Without a GPU the chunk renders on the CPU**, and its record says so in `note`. It does not fail.
- **This holds for the one Blender process of the chunk.** Nothing is saved: the preferences file of the user is not written.
- **A scene that is set to the CPU lists no device** and renders on the CPU as before.
- The first render on a GPU compiles kernels, which took three minutes on an Apple M5 Max with Metal. A job waits for them inside its first frame, so `frames_done` stays 0 meanwhile. [A look](agent/README.md#the-first-render-on-a-gpu) does not wait for them.

`render-chunk` also records which devices Cycles rendered the chunk on, before it stores the first frame: `jobs/<job id>/devices/frames_0001_0008.<8 hex digits>.json`, with the `scene_device`, `devices` and `note` that [`bcloud status`](#rendering-a-scene) shows. Blender runs with `--log cycles --log-level info` for this, and the record holds the devices of the line `Path tracing on:` in the report of the first frame. The hex digits are a hash of the record, so chunks that rendered on the same devices have the same digits, and `bcloud status` reads one record for all of them.

`stitch` checks that every frame of the job is a complete PNG of the same size, then encodes them with ffmpeg into `jobs/<job id>/video/render.mp4` (H.264) at the frame rate of the job. If a frame is missing or bad it writes the reason to `jobs/<job id>/error.txt` and writes no video. It refuses a job that is cancelled, as `render-chunk` does: it starts no ffmpeg, writes nothing and exits 1, so a cancelled job gets no video from a stitch that is started after the cancel. A stitch started by hand that ends after a cancel still stores its video; the job reads `cancelled` all the same, and `bcloud video` gives no link to it.

Both print one line of JSON and exit 0 when they succeed, exit 1 with the reason on stderr when the job cannot run, and exit 2 for a command line they do not understand.

| Setting | Option | Environment variable | Default |
| --- | --- | --- | --- |
| Storage: a folder, or `modal://<name>` for a [Modal Volume](#modal-volume) | `--storage` | `BLENDERCLOUD_STORAGE` | none, one of the two is required |
| Blender executable | `--blender` | `BLENDERCLOUD_BLENDER` | The Blender that `bcloud blender install` installed, then `blender` on `PATH` |
| ffmpeg executable | `--ffmpeg` | | `ffmpeg` on `PATH` |

## Backends

A render backend takes a job, runs it somewhere and can be asked how far it is. `RenderBackend` in `blendercloud.backends.base` is the interface: `check(job)`, `submit(job) -> job id`, `status(job id)` and `cancel(job id)`. The status is always computed from what storage holds for the job, the time the job has run included. A job that has `jobs/<job id>/cancelled` in storage reads `cancelled`, also when a video is in storage.

`check` tells whether the backend can run the job as things are. If it cannot, it raises `CannotRunJobError` with a message that says what is missing and what to do about it; it writes and starts nothing. `submit` does not check.

The operations in `blendercloud.operations` take any backend and name none. `operations.submit` has the backend check the job before it submits it, and what the check refuses becomes the error of the operation with the same message, so `bcloud submit` and `submit_render` show it as it is. `operations.cancel` has the backend cancel the job and returns the status the backend gives.

`blendercloud.backends.job_process` holds what a backend does to a job in storage, wherever the job runs: `open_job` writes a new job, `cancel_job` cancels it, and `run_job` is what the process of a job calls. It runs the render and the stitch it is given, then ends the job with the video or with the reason it failed. A job ends once, as cancelled or with its result, whichever claims it first.

`LocalBackend` in `blendercloud.backends.local` runs a job on this machine. `submit` writes the job to storage, starts a separate process for it and returns at once; that process keeps going after the one that submitted the job exits. It renders the chunks one after another, then stitches the video.

Its `check` looks at the two tools of this machine: the Blender executable must exist and be the version that saved the snapshot, and ffmpeg must exist and have the `libx264` encoder. `local_backend(storage, blender, ffmpeg)` gives a `LocalBackend` with the tools it is given, else the ones `BLENDERCLOUD_BLENDER` and `BLENDERCLOUD_FFMPEG` name, else the Blender that `bcloud blender install` installed, else `blender` and `ffmpeg` on `PATH`. `chosen_blender` in `blendercloud.blender_executable` is the one place that picks the Blender. `backend_for(storage, blender, ffmpeg)` in `blendercloud.backends.backend_choice` gives the backend that renders the jobs of a storage: [the Modal backend](#the-modal-backend) for a Modal Volume, and the local backend for every other storage. `bcloud` and the tools of `bcloud mcp` get their backend from it, and it is the only place that picks one.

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

### The Modal app

`blendercloud.backends.modal_app` defines the app that runs jobs on [Modal](https://modal.com): the process of a job, and the workers that render its chunks. [The Modal backend](#the-modal-backend) submits jobs to it.

```bash
bcloud deploy
```

`bcloud deploy` puts the app, named `blendercloud`, into the Modal workspace of the token in `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, and prints what it deployed:

```json
{
  "app": "blendercloud",
  "version": "0.1.0",
  "job_process": "run_job",
  "links": "https://<workspace>--blendercloud-links.us-east.modal.run",
  "workers": {
    "5.2.5": "render_chunk_blender_5_2_5"
  }
}
```

The first deploy builds the images on Modal, which took 45 s when it was tried. After that a deploy takes about 2 s and replaces the app. A deployed app runs nothing until a job is submitted, except [the sweep](#the-sweep), a few seconds every five minutes, which costs about a cent a day, and [the expiry](#expiry-of-old-jobs) once a day. It works the same from a checkout and from an installed `bcloud`.

- **The app takes one of the scheduled functions a workspace may have.** Modal limits how many functions with a schedule a workspace has deployed, over all its apps and environments: 5 on Modal's free plan, the plan this was built on, as Modal's refusal said on 27 November 2026. The app has one, the sweep, so five apps are the most there, and fewer when the workspace has other scheduled functions. Modal refuses a deploy over the limit with `Deployment failed: reached limit of 5 scheduled functions (# already deployed => 4, # in this app => 2). Please upgrade your workspace plan and re-deploy: https://modal.com/settings/<workspace>/plans`. That refusal was seen when the app still had two scheduled functions, the sweep and the expiry.

A deploy that Modal refuses because the workspace has no room for another function with a schedule ends in one line that says so and what to do, from `bcloud deploy` and from a submit that deploys: `bcloud deploy: The Modal workspace may have 5 functions with a schedule over all its apps, and with the app blendercloud it would have more, so the app was not deployed. Stop an app that is not needed (`modal app list`, then `modal app stop <app>`), or move the workspace to a plan that allows more. Modal said: Deployment failed: reached limit of 5 scheduled functions (# already deployed => 4, # in this app => 2).` The number is the one Modal names.

`bcloud deploy` waits for Modal a bounded time: 60 seconds for the question which jobs have not ended, 60 seconds for the stop of each job with `--stop-jobs`, and 15 minutes for the deploy, as a deploy by `submit` does. After that it exits 1 with one line. For the deploy: `bcloud deploy: Modal did not answer within 900 seconds when the app blendercloud was deployed. Until a deploy has ended, the app on Modal may be the one from before. Run `bcloud deploy` again.` For the stop of a job: `bcloud deploy: Modal did not answer within 60 seconds when job 5f4e3d2c1b0a was to be stopped, so it may still render. Nothing was deployed. These jobs were stopped and stay cancelled: 0a1b2c3d4e5f. Run `bcloud deploy --stop-jobs` again.` With `--stop-jobs` both lines name the jobs that were stopped before Modal fell silent, and say to run the command with `--stop-jobs` again; a job that is stopped already is left as it is by that.

- **A deploy stamps the app** with three tags: `blendercloud-version`, the version of the package that deployed it, `blender-versions`, the Blender versions it has workers for, joined by `_`, and `blendercloud-source`, a fingerprint of what the app is built from: 16 hex digits of a hash over every `.py` and `.toml` file of the package and over the versions of the packages its images install. Two installs of the same code have the same fingerprint, whatever else lies in the folder. Anyone with the token reads them without starting anything: `modal.App.lookup("blendercloud").get_tags()`. A version such as `0.2.0+local` is stamped as `0.2.0`, because a tag takes no plus sign. An app that was deployed before the stamp existed has no tags.
- **Modal limits how fast a workspace makes apps.** A deploy that makes the app, the first one in a workspace or the one after the app was stopped, can be answered with `App create rate limit exceeded. Please wait and retry.` when other apps were made in the same seconds. The deploy then waits 10, 20 and 30 seconds and tries again each time, and says so on stderr: `Modal limits how fast a workspace makes apps: App create rate limit exceeded. Please wait and retry. Trying again in 10 seconds.` That is a minute of waiting inside the 15 minutes a deploy may take. If Modal still refuses, the command ends with Modal's sentence in one line: `bcloud deploy: App create rate limit exceeded. Please wait and retry.`, and a submit with `Modal did not take the app blendercloud, so nothing renders. Modal said: App create rate limit exceeded. Please wait and retry.` A refusal that waiting does not lift is not waited for, such as the limit on the scheduled functions of a workspace, which has a line of its own. On 27 Nov 2026 two deploys of a test run met the limit 12 seconds apart, and the next deploy, about 20 seconds later, got through.
- **A deploy ends every container of the old app.** Every deploy, by `bcloud deploy` and by a submit, uses Modal's strategy `recreate`. Measured on a small app of the same shape, where one call hands its inputs to a worker function, two at a time:
  - After the deploy every call ran the new code: the first ones too, and calls made through a handle from before the deploy. No container of the old app took a call.
  - A call that was running at the deploy was started again from its beginning on the new code, with the arguments it had.
  - Modal's default strategy, `rolling`, which the app used before, leaves the old containers up. Then a running job went on with its old workers, and for 10 to 15 seconds old workers took the calls of new jobs too. A job could so run on other code than its submitter deployed, and a later chunk of a running job could reach the new app.
  - **A deploy that no longer has the worker function of a running job fails that job**, with either strategy. That is the case when the new `bcloud` no longer pins the Blender version the job renders with.
- **So nothing deploys over the app while a job on it has not ended.** The jobs are found in the register of [the sweep](#the-sweep): every job a submit started, until the sweep has seen its end. A job counts as not ended while it is written and not closed.
  - `bcloud deploy` then refuses, deploys nothing and exits 1: `bcloud deploy: 2 jobs have not ended on the app blendercloud on Modal: 0a1b2c3d4e5f, 5f4e3d2c1b0a. A deploy stops every job on the app. Wait until they have ended, or stop them and deploy with `bcloud deploy --stop-jobs`.`
  - `bcloud deploy --stop-jobs` cancels those jobs, deploys, and prints their ids as `stopped_jobs`. The jobs read `cancelled`.
  - A submit that would deploy refuses in the same way; see [the Modal backend](#the-modal-backend).
  - With no job that has not ended, and where the workspace has no app yet, `bcloud deploy` deploys as before.
  - **A job in the register whose storage cannot be read** counts as not ended, because nobody can tell that it has: Modal refuses the read, or does not answer. The line names the job, its storage and what Modal said, so a submit and `bcloud deploy` refuse for a job the user can find. `bcloud deploy --stop-jobs` cannot cancel such a job in its storage, so it stops the app, which ends every call on it, takes the job out of the register, and deploys. The job is listed under `stopped_jobs`; in its storage it reads as it did, until someone who can write there cancels it.
  - **A job whose Volume Modal no longer has** has ended: its entry is taken out of the register and nothing is refused for it. Whether the Volume is gone is asked of Modal by its name, apart from the read that failed. [The sweep](#the-sweep) forgets such a job in the same way.
- **What this does not close.**
  - A job that another `bcloud` submits in the second or two between the look into the register and the deploy is stopped by the deploy. Modal starts its call again on the new code, where it then runs or fails.
  - A job whose process is gone and that the sweep has not ended yet keeps a deploy away until it is swept, which happens within five minutes, or cancelled.
  - The container that serves the links of videos is ended as well, so a download in progress at the moment of a deploy breaks.
  - Two builds of one version wait for each other's jobs to end.

| Function of the app | Arguments | Does |
| --- | --- | --- |
| `run_job` | `storage`, `job_id`, `gpu=None`, `start_minutes=10` | The process of one job. It hands the chunks of the job to the worker of the job's Blender version, as many at a time as the job has workers, then stitches the video and ends the job through `job_process.run_job`. It returns nothing; the job's state is in storage |
| `render_chunk_blender_<version>`, one for each Blender version the lock pins for Linux | `storage`, `job_id`, `start`, `end` | One chunk: `render_chunk` with the Blender of its image. It writes `jobs/<job id>/started/frames_0001_0008` when it has the chunk, for [the start limit](#a-chunk-that-no-worker-starts-on), and returns the frames it stored. Called with `frame_times=True`, it also writes when it stored its first three frames, for [the estimate](#test-render-and-estimate) |
| `sweep` | `register="blendercloud-jobs"`, `storages="blendercloud-storages"` | [The sweep](#the-sweep), the one function of the app that Modal runs on a schedule: every 5 minutes. It stops and ends jobs that would otherwise be left as they are, then starts `expire` when that was last started a day ago or more. It returns the ids of the jobs it left, forgot, stopped and ended |
| `expire` | `storages="blendercloud-storages"` | [The expiry](#expiry-of-old-jobs). The sweep starts it once a day; it removes the jobs that nothing was written for in the days their storage keeps them. It returns the ids of the jobs it removed, for each storage |
| `links` | A web address, not called by name | Serves one object of a [Modal Volume storage](#modal-volume) for each [link](#links-to-objects-in-a-modal-volume) that storage signed. `blendercloud.backends.modal_links` is the WSGI application behind it |

- **The storage is an argument.** The app builds no storage. Whoever starts `run_job` passes a `Storage`, and `run_job` passes it on to the workers. So the storage must pickle, and must work inside a Modal container, which holds no token of its own. The job process may use the workspace; [a worker may not](#what-a-worker-reaches), and works on the mounted folder. The [Modal Volume storage](#modal-volume) does both.
- **The Volume of the storage is mounted for the call.** No Volume is named when the app is deployed. For a job in a Modal Volume, the caller asks Modal to mount that Volume in the container of `run_job`, and `run_job` asks the same for its workers: `with_its_volume(function, storage)`, which is Modal's `with_options(volumes=...)`. A `run_job` that finds the Volume mounted works [on the mount](#modal-volume); one that does not goes through the SDK. Either way the job ends the same, so a `run_job` started without the mount still renders. Its workers always get the mount.
- **A worker is handed the Volume it mounts.** `run_job` looks the Volume up once and gives it to each chunk as an argument. The worker commits and reloads through that Volume and works on the folder alone: it looks nothing up by name, and it does not ask for the Dict of the Volume. See [a container that reaches only its mount](#modal-volume).
- **A worker is cut off from the Modal workspace.** The worker functions are deployed with Modal's `restrict_modal_access`. Blender runs in the worker, on a scene that somebody made, so whatever gets to run there has the worker's reach and no more. See [what a worker reaches](#what-a-worker-reaches).
- **A worker for each Blender version.** A job renders with the Blender that saved its snapshot. Each pinned version has its own image and its own worker function. A job for a version without a worker fails with `The job needs Blender 5.3.0, and this app has workers for Blender 5.2.5 only.` The lock pins one version today.
- **Images.** Modal builds them from what `modal_app.py` says: Debian, the libraries Blender loads, and Blender from the sources of the lock, kept only when the archive has the pinned SHA256. An archive that differs is not unpacked, and an image for which no source delivers the pinned archive does not build. The image of the job process has ffmpeg instead of Blender. Both get the package as it is installed on the machine that deploys, and `zstandard` at the version installed there. A test fails when the worker or the job process imports a package the images lack.
- **Attempts.** Modal runs a chunk that fails up to 3 times, each attempt for 2 hours at most. When a chunk has failed 3 times, the job process stops the chunks that still run and starts no further one. The stitch is tried 3 times inside the job process. After that the job is `failed`, with the same sentences as on the local backend. The job process itself may run for 24 hours, which is the longest Modal allows.
- **Workers.** At most 10 containers of a worker function run at once for the jobs of one Volume: Modal keeps the containers that mount one Volume apart from those that mount another. Each job keeps to [its own number](#limits-of-a-job). A worker may use 20 cores, which is the limit Modal sets for a function that asks for 4; `modal_app.py` writes it out because the cost of a job is counted with it. A container leaves 2 seconds after its last chunk. The job process starts each chunk as a call of its own and asks every half second which have ended (`blendercloud.backends.chunk_calls`). A call that has not ended answers with Python's `TimeoutError`, so a worker passes a `TimeoutError` of its own on as `ChunkTimedOutError`, which fails the chunk like any other error.
- **Links.** The function `links` runs on a quarter of a core without Blender or ffmpeg. At most 2 containers serve 4 requests each at once, and a container leaves 60 seconds after its last request.
- **A deploy sends Modal nothing about a git checkout.** Modal's client asks git, in the folder a deploy runs in, for the commit, the branch, the author's name and e-mail and the address of `origin`, and sends them along; an address with a token in it would go with them. For the time of the deploy `GIT_DIR` points at an empty folder, so git finds no repository and Modal's history of the app shows no commit. Starting a workstation with `bcloud up` deploys nothing, and Modal's client asks git nothing for it.
- **A job stops on the mark in storage alone.** The job process looks for the end of its job in storage before it hands out the first chunk, and every 5 seconds while chunks render. When the job was cancelled, or ended by anything else, it stops the chunks it started, publishes nothing and writes `closed`. So a job can be stopped by `cancel_job` whatever became of the process that submitted it, and it needs no call on Modal to be cancelled. The watch does not run while the video is stitched; a cancelled job gets no video all the same, because its claim is taken.
- **A worker stops when its job has ended, without the job process.** A job process that Modal cancels stops its chunks on its way out. One that dies without a word, with its container, cannot, Modal does not stop the calls of its chunks for it, and nobody else knows their ids. So a worker looks for the end of its job in storage itself: when it has read the job, before it starts Blender, and after a frame is stored, at most once in 5 seconds. The end is the claim of the job, `jobs/<job id>/claim`, which a cancel, the job process and [the sweep](#the-sweep) all write first. A worker that sees it stops Blender, writes `the job has ended, so the chunk stops after 20 frames` to the log and returns the frames it stored. Its call does not fail, so Modal does not try it again, which would start a container each time. A frame that is rendering is finished and stored first, so a worker stops within one frame, or within 5 seconds where frames are shorter. A worker that has not stored its first frame yet goes on until it has. The look is one reload of the mounted Volume; Blender renders on meanwhile.
- **The job process writes the id of its own call** to `jobs/<job id>/modal-call` when it starts, so the id is there even when the submitter never wrote it.
- **What the containers write to Modal's log.** One line at each point where a job can wait, each with the time in UTC and the job: `2026-11-27T15:19:00.123+00:00 bcloud job 5c07d2e9a1b4: frames 1 to 8: the chunk is received`. `modal app logs blendercloud` shows them.

  | Who | Lines, in order |
  | --- | --- |
  | The job process | `the job process runs, its call is <id>`, `the id of the call is written to storage`, and for each chunk `the job process starts the call of the chunk` and `the call of the chunk is started, <id>` |
  | A worker, for its chunk | `the chunk is received`, `the Volume is mounted` (or `no Volume is mounted, storage goes through requests`), `the job is read from storage`, `the scene is fetched`, `Blender starts`, `the first frame is stored`, `<n> frames are stored, the chunk is done` |

  The time between two lines says where a slow start was spent: before `the chunk is received` it is Modal bringing the container up, after it the Volume, the scene or Blender. Two slow first chunks on 27 Nov 2026 could not be explained, because the worker wrote nothing.
- **Cancel.** When Modal cancels the call of `run_job`, the job process stops the chunks it started, since Modal does not stop them by itself. It then publishes nothing and writes `closed`, as on the local backend. If nobody cancelled the job in storage, so that the call was cancelled on Modal itself or ran into its time limit, the job is `failed` and says so. A call that is cancelled before the process started, or whose container is killed, writes nothing; the Modal backend writes `closed` itself once Modal has taken the cancel, and the job is `cancelled` either way once `cancel_job` has run.

#### What a worker reaches

Tried on real Modal, from code that ran in a worker, and held by a test with the marker `modal`:

| | A worker | |
| --- | --- | --- |
| The folder its Volume is mounted at | Reads and writes | The whole Volume of the storage: every job and every snapshot in it, not only its own |
| Commit and reload of that Volume, through the Volume it was handed | Yes | Nothing else works through that Volume: listing or reading it through the SDK is refused |
| The network | Yes | A worker can fetch from, and send to, any address |
| Its own CPU, memory and GPU, until the time limit of the chunk | Yes | |
| The Dict of its Volume, which decides the claim of a job and signs links | Refused | |
| Any Volume, Dict, Queue or Secret by name, its own Volume included | Refused | |
| Another function of the app, such as the job process | Refused | It can neither find nor call one |
| A new Volume, Dict, app or sandbox | Refused | So it cannot start a container, with or without a GPU |

- **Refused means** Modal answers 401. The container signs in as itself, and Modal refused that identity every call on the workspace that was tried.
- **The Python of a scene does not run in a worker at all**: the worker opens the scene with scripts off. The cut is for what gets past that. With scripts let through in a copy of the package, the text block of a scene got 401 for the Dict, for another Volume and for the job process, wrote a file into its Volume, and reached the network. On workers that were not cut off, the same block read the Dict, read a file of another Volume and made a new Volume.
- **The job process is not cut off.** It starts the workers, cancels them, and claims the end of the job in the Dict, all of which need the workspace. So are the links function and the sweep. None of them opens a scene; the job process reads the frames the workers wrote and hands them to ffmpeg.
- **A worker that is handed a Volume it does not mount** stops with `The Volume <name> is reached here only as the folder /mnt/modal-volume-<name>, through the Volume that is handed over with the call.` It does not try the SDK.
- **A worker that fails while it starts cannot say why.** Modal refuses a cut-off container the call that reports a failed start. It was seen once, with a cut-off function whose module was missing from its image: the caller got no error and was still waiting after 110 seconds. The workers' image has their module. An error while a chunk renders comes back as before, and is tried again as before. A job whose worker fails in that way is ended by [the start limit](#a-chunk-that-no-worker-starts-on).

**The GPU is a setting of each job.** The workers are deployed without a GPU. `run_job(storage, job_id, gpu="RTX-PRO-6000")` runs the chunks of that one job on containers with that GPU, and `gpu=None`, the default, on CPU containers. Nothing is deployed again to switch.

- **A GPU given to a job is a GPU that is billed**, on whatever account the token belongs to. The default is none, and no test passes one.
- **Blender takes the GPU when the scene is set to GPU compute**, as [the worker](#worker) does everywhere: OptiX, or CUDA where OptiX lists no GPU. This has not run on a GPU yet. A scene that is set to the CPU renders on the CPU also in a GPU container.
- **Not built yet: a chunk that fails when OptiX is missing.** A GPU container whose Blender finds no GPU renders on the CPU, and `rendered_on` in the status of the job says so. Failing instead waits for the first measurement on a GPU.
- **The kernel cache has a place and nothing in it.** The first render on a GPU compiles the OptiX kernels, which can take minutes, and every new container would compile them again. The worker image tells the NVIDIA driver to keep them under `/var/cache/blendercloud/kernels` (`OPTIX_CACHE_PATH`). Nothing fills that folder and no Volume is mounted there. The first GPU run has to show whether the driver uses the folder, how long a cold start is, and whether the cache belongs in the image or on a Volume.

The tests in `tests/test_modal_app.py` run the job process with stand-ins for the workers, so they need no Modal. Eight tests carry the marker `modal`. Each deploys the app under a name of its own, `blendercloud-test-` and 12 hex digits, and stops it afterwards. One checks that the functions are there. One deploys from a git checkout and looks at every request the client sends for the commit, branch, author and remote address of that checkout. The third gives the app a job of four small frames on a [Modal Volume storage](#modal-volume) and expects the video and the mark of each chunk that a worker started on it; it starts `run_job` without the mount, so the job process goes through the SDK and the workers work on the mount. It starts three containers for a few seconds, without a GPU, which costs a fraction of a cent. The fourth starts two jobs as a submitter would that stopped before it wrote their calls, one of them with the Volume mounted, cancels them in storage and nowhere else, one before its first frame and one while it renders, and expects both to end as `cancelled` and the frames to stop. Its jobs have a cost limit of $0.008, so they end by themselves whatever happens. The fifth has a worker render two frames with the Volume mounted, cancels the job from outside, and expects that worker to refuse the next chunk. The sixth runs a job of 2,000 frames with a cost limit of $0.02 and expects it to be stopped with its estimate soon after its first three frames, and a job of 8 frames to go on to its video with an estimate below its limit. The seventh hands a worker a stand-in for the storage whose first read runs in the worker and tries [what a worker reaches](#what-a-worker-reaches); it starts one container for a few seconds. The eighth deploys an app of its own with one cut-off function whose image lacks the package, so that its container fails while it starts, runs the job process's handing out of chunks against it with a [start limit](#a-chunk-that-no-worker-starts-on) of half a minute, and expects the job to fail after 30 to 60 seconds with the sentence that names the chunk.

### The Modal backend

`ModalBackend` in `blendercloud.backends.modal_backend` runs a job on [the Modal app](#the-modal-app). A job whose storage is a [Modal Volume](#modal-volume) gets it, from `bcloud` and from the tools of `bcloud mcp`. With a Modal token and no storage setting that is every job:

```bash
export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
bcloud snapshot
bcloud submit <snapshot id>
bcloud status <job id>
```

The machine that submits needs neither Blender nor ffmpeg: `--blender`, `--ffmpeg` and their two variables are not used.

**`bcloud submit` deploys the app when it has to.** Before it submits, it reads the [stamp](#the-modal-app) of the app:

| The app on Modal | `bcloud submit` |
| --- | --- |
| Is not there | Deploys it, then submits. The first deploy to a workspace builds the images and takes about a minute; after that a deploy takes a second or two |
| Was built from other source than this `bcloud`, and is of the same version or an older one, or has no stamp | Deploys over it, then submits, if no job on the app is left that has not ended |
| As the row above, and a job on the app has not ended | Refuses, and deploys nothing: a deploy [ends every container of the app](#the-modal-app), and so every job on it. The line names the jobs and says to wait for their end, or to stop them and replace the app with `bcloud deploy --stop-jobs` |
| As the second row, and the app has a worker with a Blender version that this `bcloud` has none for | Refuses, and deploys nothing: a deploy would take that worker away and fail the jobs that render on it. Run `bcloud deploy` when no job is rendering |
| Was built from other source, and is of a newer version | Refuses, and deploys nothing: an older `bcloud` does not replace a newer app, and a job from it may not fit that app. The line says to upgrade `bcloud`. `bcloud deploy` from the older one would replace the app for everyone on the workspace, so the line does not name it |
| Was built from the same source as this `bcloud` | Submits to it as it is |

- While it deploys, the command writes one line to stderr that says so. The JSON on stdout is the same.
- Through `submit_render` the first deploy to a workspace can take longer than an AI client waits for a tool. `bcloud deploy` once from a shell avoids that.
- The source decides, not the version alone. An app and a `bcloud` of the same version can differ: a build between two releases, an install from git, a checkout. Before the fingerprint, such an app was left as it was, and when the two no longer fitted, every job failed with `job.json does not match the job spec`. Now a submit deploys over it, or says to run `bcloud deploy`.
- Two people whose `bcloud` is built from different source do not share an app. With the same version, a submit of one deploys over the app of the other once no job on it is left that has not ended, and is refused until then. With different versions, the older `bcloud` is refused until it is upgraded.
- A job runs on the code its submitter deployed: a deploy ends every container of the old app, and no deploy comes while the job has not ended. What that leaves open is listed under [the Modal app](#the-modal-app).

- **`check`** reads the stamp of the app, which starts no container, and deploys nothing. Where `submit` will deploy, the job can run if this `bcloud` pins the Blender version of the job. Otherwise `check` asks Modal whether the app has the job process and a worker with that version. What it refuses says what to do: for a snapshot of a Blender that Modal has no worker for, `Modal has no worker with Blender 4.5.0, which saved the snapshot. A snapshot renders with the version that saved it. Save the snapshot from a Blender that Modal renders with: 5.2.5.`
- **`submit`** deploys the app if the table above says so, writes the job to storage, puts it into the register of [the sweep](#the-sweep), starts `run_job` of the app with the storage and the job id, with the Volume mounted, and returns at once: 2 to 3 seconds when it was tried, without a deploy. If the deploy fails, no job is written. It keeps the id of that call as `jobs/<job id>/modal-call`, and so does the job process when it starts, so a submit that stops between the two leaves a job that can still be cancelled. If Modal does not start the call, the job is cancelled and the command says that nothing renders.
- **`check` and `submit` wait for Modal a bounded time.** Each request they make gets 60 seconds, a deploy 15 minutes. The Modal client itself sets no limit on a request, so without this a request that Modal never answers kept `bcloud submit` waiting for good: on 27 Nov 2026 a submit started its job and then never returned, the id of the call was never written, and the job could not be stopped. What happens now when a request gets no answer in time:

  | The request | `bcloud submit` |
  | --- | --- |
  | A lookup of the app or of a function, or the deploy | Says so in one line and exits 1. Nothing was written or started |
  | Writing the job | Says that nothing was started. If the job arrives in storage later, it is cancelled there |
  | Putting the job into the register of the sweep, and starting the call | Cancels the job in storage, so a job process that did start stops on that mark and its chunks refuse to render, and names the job. If Modal answers later with a call, that call is stopped |
  | Writing the id of the call | Stops the call, cancels the job, and names the job |

  If the job can then not be cancelled in time either, the line says so and gives the command: `bcloud cancel <job id>`. When the job is started and the storage then does not answer for the read that fills the answer of `submit`, the line names the job and says that it renders and not to submit again. The request that got no answer goes on in a thread of its own, which ends with the command.
- **`status`** is computed from storage, as for every backend, so `bcloud status` asks nothing of the app.
- **`cancel`** marks the job cancelled in storage, which is final, then has Modal cancel the call, which stops its workers too, then writes `closed`. Frames that a worker was rendering can still arrive for a few seconds: when it was tried, the last one came 2 seconds later. A job that has its result is left alone. If Modal cannot be reached, the job is cancelled all the same, and the command says that the call may still render and to cancel again; the job process sees the mark in storage within 5 seconds and stops by itself. A job without a recorded call, whose process has not started yet, is marked and nothing more: the process stops at its start.
- **`cancel` waits for Modal a bounded time.** The stop of the call gets 60 seconds, and what `cancel` reads and writes in storage is bounded by [the storage](#modal-volume). When the stop gets no answer: `bcloud cancel: Job 5c07d2e9a1b4 is cancelled, and its call fc-01 on Modal was not stopped, so it may still render. Cancel the job again. Modal did not answer within 60 seconds.` A cancel that stopped anywhere on its way is completed by the same cancel again.
- **`cancel` asks little.** It lists the objects of the job once and takes from that listing whether the job is there, was opened, has its video, is marked and is closed. Then it writes the claim, writes the mark, reads the id of the call, has Modal cancel the call and writes `closed`: five requests to the storage and one to Modal's call, in that order. With the real Modal client against a stand-in for Modal's API that is 9 requests to Modal, 11 for the first cancel in a Volume, where it was 20 and 22 before, and the cancel of the call is request 8 where it was request 19. The claim comes first because the job process fails a job whose call was cancelled on Modal and that nobody claimed as cancelled. The mark comes before the cancel of the call so that a job that is stopped on Modal reads `cancelled`, also when the cancel command stops between the two. A cancel of a job that is closed, or that has its result, asks twice: the listing and the claim.
- **No GPU.** The backend has a `gpu` setting that it hands to `run_job`, and nothing sets it: `backend_for` gives a backend without one, so every job of `bcloud` renders on CPU containers. A GPU would be counted against the cost limit at its list price. See [the Modal app](#the-modal-app) on what a GPU needs first.
- **The app has a fixed name**, `blendercloud`. `ModalBackend(storage, app=...)` names another, which the tests use. `MODAL_ENVIRONMENT` picks another environment of the workspace, for the app and for the Volume together.
- **Errors.** `ModalBackendError` is an `OSError`. Whatever else the Modal client raises in a command is printed as one line as well: `bcloud submit: Could not connect to the Modal server.` A request that got no answer reads `bcloud submit: Modal did not answer within 60 seconds when job 5c07d2e9a1b4 was to be started. The job is cancelled, so nothing renders. Submit the snapshot again.`
- **How long a job takes.** A scene of 48 small frames (480x270, Cycles, 16 samples) on six CPU workers: the first frame was stored 11 to 13 seconds after the submit, the last after 25 to 29, and the video was there after 29 to 31. Before the containers worked on the mounted Volume the same job took 60 seconds: a worker then spent about as long storing a frame as rendering it, and the stitch fetched each frame with a request.
- **Times in the status.** `seconds_left` leaves out the start of the containers, which takes 11 to 13 seconds without a GPU. When it still counted that as time spent on frames, those 48 frames were said to need 517 seconds after the first frame, when 16 were left.

Five tests in `tests/test_modal_backend.py` carry the marker `modal`. Each has an app under a name of its own and stops it afterwards. One submits four small frames where no app is deployed, and expects the app, the video, and that the containers worked on the mounted Volume. One cancels a job of 60 large frames while it renders and expects the frames to stop; left alone, that job is done in under a minute. One stamps the app as built from other source, submits a job of 20 small frames, expects a new deploy, and cancels the job before its process has started. One gives a job one worker, a cost limit of $0.006 and chunks of two frames, which are too short for [an estimate](#test-render-and-estimate), and expects the count of the cost to stop it there; the stop at the estimate is held by a test in `tests/test_modal_app.py`. They start CPU containers for a few seconds each, which together cost about a cent and a half. The fifth stamps the app with a worker this `bcloud` has none for, expects a refusal and starts nothing. The other tests of the file use a stand-in for Modal.

## Workstation on Modal

A workstation is a Blender with a window that runs in a [Modal](https://modal.com) sandbox, for a machine that has no Blender or no screen. Its window is seen in a browser tab.

```bash
bcloud up
bcloud down
```

`bcloud up` starts the workstation in the Modal workspace of the token in `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, waits until Blender has opened its window, and prints:

```json
{
  "workstation": "ws-3f9a1c0b",
  "state": "running",
  "viewer": "https://<address>.w.modal.host/vnc.html?autoconnect=1&resize=scale&_modal_connect_token=<token>#password=<password>",
  "watch": "https://<address>.w.modal.host/vnc.html?autoconnect=1&resize=scale&view_only=1&_modal_connect_token=<token>#password=<password>",
  "ends_at": "2026-11-27T20:25:06+00:00",
  "idle_minutes": 10,
  "storage": "modal://scenes",
  "dollars_per_hour": 0.38,
  "stop": "bcloud down --name ws-3f9a1c0b"
}
```

| Link | Opens |
| --- | --- |
| `viewer` | Blender's window in a browser tab, with the mouse and the keyboard |
| `watch` | The same window, to look at only. The workstation ignores input from whoever came in with this link |

`bcloud down` stops the workstation, waits until it has ended and prints `"state": "stopped"`, or `"state": "not running"` when there was none. What was not saved outside the workstation is lost.

| Option | Command | Default | Sets |
| --- | --- | --- | --- |
| `--name NAME` | both | `BLENDERCLOUD_WORKSTATION`, then the name of this machine's workstation | Which workstation. Each name is a workstation of its own. 1 to 63 letters, digits, dots, dashes and underscores, with no dot first or last |

- **Each machine has a workstation of its own.** Without a name, `bcloud up` and `bcloud down` take the name of this machine's workstation: `ws-` and 8 random hex digits, made the first time one of them needs it and kept in the file `workstation-name` in bcloud's data folder (`$XDG_DATA_HOME/blendercloud`, then `~/.local/share/blendercloud`). So two designers, or two agents on two machines with the same token, get two workstations without picking names, and `bcloud down` stops what `bcloud up` started on that machine.
  - Machines cannot be told apart by their host name: cloud machines made from one image all have the same.
  - The file holds one line. A name written into it by hand is taken as it is. With something else in it, or when it cannot be written, the commands say so on one line and start nothing.
  - **When the file is lost,** the next command makes a new name, and the workstation of the old name can no longer be stopped without `--name`. It still ends by itself when nothing has been connected to it for 10 minutes, as every workstation does. `bcloud up` prints the name, and the Modal dashboard lists the sandboxes of the app `blendercloud-workstations` by name.
- **Starting twice leaves one.** `bcloud up` for a name that is running starts nothing: it prints the links of the running workstation again, with the same passwords and a new token. Modal takes each name once, so of two `bcloud up` at the same moment one starts the sandbox and the other finds it.
- **It ends on its own.** A workstation ends when nothing has been connected to it for 10 minutes, 8 hours after its start at the latest (`ends_at`), when Blender quits, and with `bcloud down`. Connected means a browser tab that shows it, or a command that runs in it. A tab left open keeps it running until `ends_at`.
- **It costs while it runs,** and nothing after it has ended. `dollars_per_hour` in what `bcloud up` prints says how much, and `stop` is the command that ends it. The app `blendercloud-workstations`, which holds the sandboxes, stays in the workspace and costs nothing.
  - The figure is Modal's price for a sandbox of that size: $0.1419 for a core and $0.024 for a GiB of memory, each for an hour. A workstation has 2 cores and 4 GiB and no GPU, which makes 2 × 0.1419 + 4 × 0.024 = $0.38 an hour.
  - The two rates are in `blendercloud.backends.modal_prices`, as `modal billing rates` gave them on 27 November 2026 (`cpu_hour_cost_sandbox` and `mem_gib_hour_cost_sandbox`). A sandbox costs three times what a function costs for the same core. When Modal changes its rates, the two numbers there are the ones to change.
  - The size is the one the workstation was made with: the start command writes it into the session file of the sandbox, and `bcloud up` works the figure out from there, also for a workstation that was started earlier. A workstation from before this, which does not say its size, gets `null`.
  - It leaves out what leaves the workstation over the network (the viewer's picture): Modal bills that per GiB.
- **Who can open a link.** Whoever has the whole link, and nobody else:
  - The address answers only to a request that carries the token: Modal turns every other request away with 401 before it reaches the workstation. The token is made by Modal for this one sandbox and this one port, and is valid for 24 hours or until the workstation ends, whichever comes first. The workstation has no other address: no port of it is open to the internet.
  - The screen then asks for the password after the `#`. It has two, made of 8 random letters and digits when the workstation starts: one that may control, one that may only watch. A browser keeps the part after `#` to itself; it is sent neither to Modal nor to the workstation's web server.
  - Whoever holds the Modal token can run `bcloud up` and get both links.
  - A link cannot be withdrawn while the workstation runs. `bcloud down` ends every link; the next workstation has a new address and new passwords.
- **Errors.** Without a token, or when Modal refuses, the commands print `bcloud up: <reason>` on one line and exit 1. When Blender does not open its window within 120 seconds, `bcloud up` stops the workstation and says where Modal keeps its output.
- **Every request waits for Modal a bounded time.** The Modal client sets no limit on a request, so each one `bcloud up` and `bcloud down` make gets 60 seconds: the lookup of the workstation, the read of its session, the link, the stop. The start gets 15 minutes, because the first one in a workspace builds the image, and the wait for the window the 120 seconds of Blender and 60 more. The line says what did not answer and what runs: `bcloud up: Modal did not answer within 60 seconds when a link to the workstation was asked for. Workstation workstation runs and costs until it ends: run `bcloud up --name workstation` again for its links, or `bcloud down --name workstation` to stop it.` Before the start: `Nothing was started. Try again.` A `bcloud down` whose stop got no answer says that the workstation may still run and cost, and to run it again.
- **What runs in it.** The pinned Blender of the [worker image](#the-modal-app) on a virtual display of 1920x1080 (Xvfb), `x11vnc` showing that display to the machine itself, and `websockify` serving the noVNC page and the screen on port 6080. Blender draws with the CPU. It runs `python_socket.py` of the package, which takes Python on port 9876 of the machine itself and runs it in Blender, in the wire format of the Blender Lab add-on, so `LiveBlender` talks to it inside the workstation. `bcloud up` returns once the window is laid out and both ports answer. The package is in the image as on a worker, and `blender-asset-tracer` next to it, which packs a snapshot. The first `bcloud up` builds the image on Modal; with the worker image already built that took 34 s, and a start after that 9 s.
- **Not there yet:** a GPU. A scene made in it ends with it, unless [a snapshot](#a-snapshot-of-the-scene-in-a-workstation) was saved.

### A scene file in a workstation

```bash
bcloud up --scene shots/launch.blend
```

With `--scene FILE`, `bcloud up` sends that `.blend` file of this machine into the workstation, with the files it uses from beside it, and opens it there, also in a workstation that already runs. What was open there is replaced, unsaved changes included. Without the option a new workstation shows Blender's default scene. The answer gets one more field:

```json
"scene": {
  "file": "/root/scenes/3f9a1c0b/launch.blend",
  "engine": "CYCLES",
  "frame_start": 1,
  "frame_end": 120,
  "resolution": [1920, 1080],
  "missing_files": ["/root/scenes/3f9a1c0b/../plates/sky.exr"],
  "files_sent": 14,
  "not_sent": [
    "Outside the folder of the scene, and so not sent: /root/scenes/3f9a1c0b/../plates/sky.exr. Only files in the folder the scene is in, and in folders below it, are sent."
  ]
}
```

| Field | Says |
| --- | --- |
| `missing_files` | Every file the scene looks for in the workstation and does not find, at the path where it looks |
| `files_sent` | How many files were sent after the scene file |
| `not_sent` | A line for each reason a file that is missing was held back. Empty when nothing was |

- **The files a scene uses are sent with it,** such as textures and linked libraries, and the files those libraries use.
  - The scene is opened in the workstation, which names the files it misses. `bcloud` looks for each at the same place beside the scene file on this machine, sends those it finds and has the scene opened again. A library that arrived names its own files then, so this repeats until the scene names nothing more that can be sent, 10 times at most.
  - Files packed into the `.blend` are in it and are not sent.
  - A snapshot of a scene that still has missing files is refused by [the pre-flight check](#pre-flight), as on any machine.
- **Only from the folder of the scene.** A file is sent when it is in the folder the scene file is in, or in a folder below it. A file anywhere else stays missing, and `not_sent` says so: one the scene reaches with `..`, one at an absolute path, and one that is a link leading out of the folder. So a scene file cannot make `bcloud` send a file of the machine that does not belong to it. A scene that keeps its textures in a folder beside its own has to be moved with them, or have them packed into it (in Blender: File, External Data, Pack Resources).
- **1,000 files and 1 GiB at most.** The files sent with one scene, the scene file not counted. They are taken in the order of their paths while they fit; one that does not fit stays missing, and `not_sent` names it with the limit. The two numbers are `MAX_FILES` and `MAX_BYTES` in `blendercloud.scene_files`.
- **Not sent:** the further files of an image sequence or of a tiled image, of which the scene names one path; a folder the scene names, such as a cache. They stay missing.
- **Each scene gets a folder of its own** in the workstation, `/root/scenes/<8 hex digits>/`, with the files below it as beside the scene on this machine. A scene opened earlier keeps its files, and a file of that scene cannot be taken for one of the next. Nothing there is deleted before the workstation ends.
- **How it gets there.** Through Modal's file copy into a sandbox (`Sandbox.filesystem.copy_from_local`), one file per request, then Blender opens the scene. The files do not pass through the storage and end with the workstation. Each round of sending is bounded at 30 minutes.
- **A file that is not there is found before anything starts.** `bcloud up --scene` with a path that is no file starts no workstation and says so. A file that Blender cannot open leaves open what was open, and the command prints what Blender said.

### A workstation from the tools

A machine with no display has no Blender to open: a cloud machine an agent works on, or a server. There the tools `look`, `run_python` and `save_snapshot` say `No Blender is listening`, and add that the tool `start_workstation` starts one on Modal. With the two tools below an agent that has only a Modal token goes from nothing to a video through `bcloud mcp` alone: no command in a shell, no file of its client to edit, no restart.

| Tool | Does |
| --- | --- |
| `start_workstation` | What `bcloud up` does, for the workstation of this machine: starts it, or finds it when it runs. With `scene`, what `bcloud up --scene` does. From then on `look`, `run_python` and `save_snapshot` of this server use that workstation |
| `stop_workstation` | What `bcloud down` does for it. The three tools then use the Blender on the machine again |

- **Nothing else starts a workstation.** No tool starts one on the side, and a server that finds no Blender only says so. The definition of the tool says what an hour costs, and so does its answer.
- **The answer** is the one of `bcloud up`, with `dollars_per_hour`, and `stop` naming both ways to end it: the tool `stop_workstation`, or `bcloud down --name <name>` in a shell.
- **A start that takes long answers anyway.** A client gives up on a tool call after about a minute, and the first start in a workspace builds an image, which can take longer. The start runs in the background of the server; a call waits 45 seconds for it and then answers `"state": "starting"`, with the cost and the way to stop. The next call joins the same start. A `stop_workstation` during a start waits for it in the same way and then stops what started, so a start cannot be lost track of.
- **How the server knows its workstation.** In memory, from the call. No file of a client changes, and `bcloud setup` registers the same server for every machine. After a client has started the server again, the tools look for a Blender on the machine once more; `start_workstation` finds the workstation that runs and takes it again.
- **Which workstation.** The one `--workstation` or `BLENDERCLOUD_WORKSTATION` names, else the one of this machine, as for `bcloud up`. A server that was started with `--workstation` keeps that workstation after a stop.
- **On a machine with a Blender nothing changes.** Until `start_workstation` is called, the tools use the Blender that listens on the machine, as before.
- **It ends by itself** as every workstation: 10 minutes after the last tool call that used it, 8 hours after its start at the latest. When it has ended, `look` and `run_python` say so, and that `start_workstation` starts a new one with Blender's default scene.
- **Errors** of a start are one line. Without a Modal token for the server: `No Modal token reaches the tools on this machine, so they cannot use a workstation.` and how `bcloud setup --store-token` gives them one.
- **`bcloud setup` on a machine with no display** (Linux with neither `DISPLAY` nor `WAYLAND_DISPLAY`) ends with a line that says so and names the tool, where it otherwise says to open Blender. Without a Modal token it does so too, after the line that names Modal as not set up, and says that the tool needs the token: "Once Modal has a token, start Cursor or Claude again."
- **In code.** `blendercloud.workstation_tools` has `start` and `stop`. They call `workstation.started` and `workstation.down`, the functions of the two commands.

### The Blender of a workstation as the Blender of `bcloud mcp`

```bash
bcloud mcp --workstation ws-3f9a1c0b
```

With `--workstation NAME`, or with `BLENDERCLOUD_WORKSTATION=NAME` in its environment, `bcloud mcp` talks to the Blender of that workstation instead of a Blender on its own machine. [`look`](agent/README.md#look) then shows the scene that is open in the workstation. `bcloud up` and `bcloud down` take the same variable as the default of `--name`, so one setting names the workstation for all three.

- **How it gets there.** `bcloud mcp` stays on the user's machine, with the Modal token. For each call it runs a command in the sandbox through Modal (`Sandbox.exec`): `python -m blendercloud.in_workstation`, which hands the Python to Blender on port 9876 of the sandbox and prints the answer as one line of JSON. The image of a look is read back with `cat`. The sandbox opens no port for this and never gets the token.
- **It counts as use.** A command that runs in the workstation keeps it from ending as idle. The 10 minutes start again after the last call.
- **Errors.** When no workstation of that name runs, a tool returns `No workstation named <name> is running. Start it with `bcloud up --name <name>`.` An error of the Python in Blender comes back as on a local Blender, with Blender's traceback.
- **A call waits for Modal a bounded time.** The command in the sandbox that hands Python to Blender gets 370 seconds: the 310 a Blender has to answer, and 60 for Modal. The read of the image of a `look` gets 60. After that the tool fails with `Modal did not answer within 370 seconds when the Blender of workstation <name> was to run Python. The code may have run there, or still run: look at the scene before you run it again.` The command in the sandbox is not stopped by this. A snapshot of a workstation gets 30 minutes, since the scene is packed and written inside the workstation; its line says that no snapshot was saved, that what the workstation wrote stays under `workstations/<name>/` of the Volume, and that saving again is safe.
- **In code.** `chosen_blender()` in `blendercloud.workstation_blender` is the one place that picks between a `WorkstationBlender` and a `LiveBlender`. Both have `run`, `script` and `read_file`, which is all `look` uses. `operations.snapshot` asks a `WorkstationBlender` to save the snapshot itself.

### A snapshot of the scene in a workstation

```bash
export BLENDERCLOUD_STORAGE=modal://scenes
export BLENDERCLOUD_WORKSTATION=studio
bcloud up
bcloud snapshot
```

With the workstation named, `bcloud snapshot` and the tool `save_snapshot` save the scene that is open in the workstation, into the storage, where `bcloud submit` finds it like any other snapshot. The storage must be a [Modal Volume](#modal-volume), and the one the workstation was started with.

- **`bcloud up` mounts one folder of the Volume.** When the storage is a Modal Volume, the sandbox gets the folder `workstations/<name>/` of that Volume at `/mnt/blendercloud`, and `storage` in what `bcloud up` prints says which Volume. That is the Volume `BLENDERCLOUD_STORAGE` names, and without the setting the Volume `blendercloud`, because `bcloud up` runs with a Modal token; see [Where a job renders](#where-a-job-renders). The Volume is made when it does not exist. With a folder as storage nothing is mounted and `storage` is `null`.
- **The snapshot is made inside the workstation.** The side in the sandbox copies the open scene, packs it with the files it uses, checks it as [the pre-flight](#pre-flight) does and writes scene, files and manifest into the mounted folder. It writes them as plain files: it builds no storage, since the storage of the command is the Volume as the user's machine sees it. `bcloud` on the user's machine then moves them to `snapshots/<snapshot id>/` inside the Volume, the manifest last, so a snapshot that can be listed is whole.
- **Why a mount, and not a copy through the user's machine.** A scene with its files can be gigabytes. Through the mount they go from the workstation to the Volume inside Modal. The other way, the files would come down to the machine of the user or the agent and go up again, at the speed of that connection, and need that much free disk there.
- **What the sandbox can reach.** The folder `workstations/<name>/` of the one Volume, to read and to write. It does not get the Modal token, the other snapshots, the jobs, the frames or the videos. Code that runs in Blender there (a script of a scene file, or what `run_python` was given) can therefore spoil a snapshot of that workstation before it is moved, and nothing else in the storage.
- **`project`** names a folder in the workstation.
- **Errors**, each on one line:

  | When | The command says |
  | --- | --- |
  | The workstation was started without a Modal Volume as storage | That it has nowhere to save, and to stop it and start it again with `BLENDERCLOUD_STORAGE=modal://<volume>` |
  | The workstation was started with another Volume | Both Volumes, and which one to set |
  | The storage of the command is not a Modal Volume | To set `BLENDERCLOUD_STORAGE` to `modal://<volume>` for `bcloud up` and for the command |
  | The pre-flight check finds an error | Every finding, as for a local Blender. `--force` and `force` save anyway |

`tests/test_workstation_blender.py` runs `WorkstationBlender` against the pinned Blender with a window on the machine of the tests, with a stand-in for the sandbox that runs each command on that machine, and a folder in the place of the Volume. One test with the marker `modal` does the same against a sandbox of half a core and a Volume, which it removes afterwards; it also sends a scene file in and opens it.

The start command of the sandbox is tested on the machine of the tests: `tests/test_workstation.py` runs it with a real Xvfb and the pinned Blender, with stand-ins for `x11vnc` and `websockify`, so it needs `Xvfb` on `PATH` (`sudo apt-get install xvfb`) and runs on Linux only. `bcloud up` and `bcloud down` are tested with stand-ins for Modal. Two tests carry the marker `modal`: each starts a sandbox of half a core in an app named `blendercloud-test-` and 12 hex digits, for under half a minute, and stops the app afterwards.

#### The sweep

A job on Modal could be left in a wrong state for good in two ways: its call ends without a word, so that it reads `rendering` for ever, or it is cancelled in storage while no process is there to close it. The function `sweep` of the app puts both right. Modal runs it every 5 minutes.

`ModalBackend.submit` puts every job into a register: a Modal Dict named `blendercloud-jobs`, from job id to the storage of the job. The sweep goes through it (`blendercloud.backends.modal_sweep`):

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
- **The workers of a job the sweep ended stop too.** The process that would have stopped them is gone, so [each worker looks for the end of its job itself](#the-modal-backend) after a frame. The job reads `failed` with the sentence above, and the frames stored until then stay.
- **The register is one for an environment of the workspace**, whatever the name of the app, and the sweep of any app may sweep any job in it: what it does to a job is right whoever does it. The tests pass a register of their own.
- **A stopped app sweeps nothing.** Its jobs are ended by the first sweep after the next `bcloud deploy`. Modal drops an entry of the register 7 days after it was last read.
- **What it costs.** A sweep with an empty register took 0.3 s. Six of them in one container of 50 seconds cost $0.00012. Modal starts a container for each scheduled run, which stays for some seconds, so a day of 288 sweeps costs about a cent.

The sweep is tested in `tests/test_modal_sweep.py` with stand-ins for the calls. One test there carries the marker `modal`: it submits a job of 400 frames and cancels it through the backend. It writes a second job with no process: the job is registered, its call is the cancelled one, which Modal no longer runs, and a worker is called for its one chunk directly, so nothing but the worker itself can stop it. After the first frame it runs the sweep, with a register of the storages of its own in which an expiry was just started, so that the sweep starts none, and expects the second job to be `failed` with the sentence above, both to be closed, the register to be empty, and the call of the worker to return by itself with the frames it stored, far fewer than 400, and none coming later. Stopping the test's app ends the worker in any case.

#### Expiry of old jobs

A Volume has no rule that lets old files go, so the app has one: the function `expire`, which runs once a day.

- **When it runs.** Modal runs [the sweep](#the-sweep) every 5 minutes, and the sweep's function starts `expire` as a call of its own when the last start was 24 hours ago or more. The time of the last start is kept in the register of the storages, under the key `the expiry was last started`. So a job goes at most a day and a few minutes after the days its storage keeps it.
- **A day that was missed is made up for.** After a time without the app, or without an expiry, the first sweep starts one, and the next comes a day after that one.
- **The two do not stop each other.** The sweep runs first and to its end, and the expiry is started also when the sweep failed. An expiry that could not be started is tried again by the next sweep. One that started and failed is not: the next comes a day later and removes what was left. Each has its own container and its own time limit, 4 minutes for the sweep and 6 hours for the expiry.

- **What goes.** Every object of a job that nothing was written for in the days its storage keeps jobs: its frames, its video, its `job.json` and the rest of `jobs/<job id>/`. After that the job is unknown: `bcloud status` says `There is no job <job id>.`
- **What stays.** Snapshots, and every job that had a write within those days, whatever its state. A job that is rendering writes frames, so it stays.
- **How many days.** 30, unless `bcloud submit --keep-days` or `BLENDERCLOUD_KEEP_DAYS` says otherwise. `ModalBackend.submit` writes the storage of the job and the days into a register, a Modal Dict named `blendercloud-storages`, and the expiry goes through that register. The days are those of the last submit to the storage, and they hold for all its jobs.
- **The job goes unknown first.** `job.json` is removed before the other objects, so a job that is half removed never reads as one that renders. What an expiry that stopped midway left is removed by the next.
- **It removes object by object** through the storage (`blendercloud.backends.expiry`), which on a Modal Volume is about three requests for each. A job of 240 frames takes over a minute. The function may run for 6 hours.
- **Only Modal runs it.** Nothing expires the jobs in a folder or in Azure Blob; `expire(storage, keep)` works on any storage that tells when an object was written.
- **Copy a video you want to keep.** A delete in a Volume is final.

`tests/test_expiry.py` tests the expiry on folders, and when it is started with a register that is a plain dictionary. Two tests carry the marker `modal`. One writes a job into a Volume, registers the Volume with 0 days, calls `expire` and expects the job gone and the snapshot kept. The other calls the app's `sweep` twice with registers of its own: the first call starts the expiry, which removes the job of a Volume registered with 0 days, and the second, a moment later, starts none, so a job written in between stays. Neither renders.
#### Test render and estimate

A job on Modal works out what the whole job takes and costs from its first frames, while all its chunks render, and stops itself when that is more than it may cost.

- **Where the times come from.** Every chunk is handed out at the start, as many at a time as the job has workers. Each of those first chunks writes, once it has stored its third frame, after how many seconds it stored each of the three, to `jobs/<job id>/frame-times/`. The job process looks there every 2 seconds and takes the first it finds. A job whose chunks have fewer than three frames to render writes none and has no estimate.
- **The estimate.** The time between the three frames is the time of a frame; what came before the first is the start of Blender with the scene. The rest of the job is the frames that are left at that time, taking every worker to have done its first three, plus a start of Blender for each chunk that has not started, shared among the workers. The cost is that time at the [price of a worker](#limits-of-a-job), plus the job process, plus what the job has cost so far.
- **Where it shows.** The job process writes it to `jobs/<job id>/estimate.json`, and `bcloud status` and `job_status` show it from then on as `estimated_seconds`, counted from the start of the job process, and `estimated_cost` in US dollars. `bcloud submit` returns before any frame is rendered, so it cannot show it.
- **The job goes on by itself** when the estimate is within its `max_cost`. To stop it, cancel it.
- **A job whose estimate is above its `max_cost` is stopped there**, and is `failed` with `The first 3 frames took 12.4 seconds each. At that rate the whole job costs about $4.20, which is above its cost limit of $1.00, so the job was stopped.` and how to raise the limit. To go on, submit the snapshot again with a higher limit; the new job starts at the first frame.
- **What such a stop costs.** Every worker of the job has started and rendered about three frames by then, not one worker as when the three frames were rendered alone first. Without a GPU that is about $0.004 for each worker; with a GPU that compiles its kernels before its first frame, about $0.20 for each. It never is more than the `max_cost` of the job, which the count of the cost holds whatever the estimate says.
- **To see what a job would cost and render little**, submit it with a small limit, such as `--max-cost 0.01`.
- **The estimate adds no time to a job.** When the first three frames were rendered alone before the other workers started, a job of 12 small frames had all its frames after 27 seconds; with every chunk handed out at once it has them after about 21.
- **The first frames are frames of one chunk**, not a sample across the range, so a job whose later frames are heavier costs more than the estimate says. The cost limit holds all the same.
- **The price is on the high side**, as in the count for the limit: a worker is priced as if it used all 20 cores.

#### Limits of a job

A job on Modal has two limits. Both are written into its `job.json`, and `bcloud submit` prints them.

| Limit | Default | Option of `bcloud submit` | Variable | Does |
| --- | --- | --- | --- | --- |
| `max_workers` | 4 | `--max-workers` | `BLENDERCLOUD_MAX_WORKERS` | The job process has at most this many chunks rendering at once. More than 10, which is all the app runs, is refused |
| `max_cost` | 1 US dollar | `--max-cost` | `BLENDERCLOUD_MAX_COST` | The job is stopped when it has cost this much |

The option wins over the variable. The tools of `bcloud mcp` have no argument for a limit: they read the variables of the server, so a model cannot raise what a job may cost.

- **How the cost is counted.** Modal tells no price while a job runs, so the job process counts it: every half second, the time since the last count, times the price of its own container plus the price of a worker for each chunk that is out and that a worker has started on. A worker is priced at the most it can use, 20 cores and its 8 GiB of memory, plus its GPU if the job has one: $0.00028 a second without a GPU, about $1 an hour. The prices are Modal's list prices in `blendercloud.backends.modal_prices`, read on 27 November 2026.
- **When the limit is reached** the job process stops the chunks that render, starts no more, and the job is `failed` with `The job reached its cost limit of $1.00, and its workers were stopped.` and how to raise the limit. The frames it rendered stay. A new job starts at the first frame.
- **The count is on the high side.** A worker that uses fewer than 20 cores is counted as if it used all, so a job can be stopped before Modal has billed its limit.
- **A chunk that waits for a worker costs nothing in the count.** A worker is counted from the moment it wrote that it [started on its chunk](#a-chunk-that-no-worker-starts-on). The job process sees that up to 2 seconds later, and then adds the seconds since the worker wrote it, also for a chunk that has ended by then, so a job of many short chunks is counted in full. A job whose chunks wait in line behind other jobs so keeps its whole limit for rendering. The seconds a container takes to start are not counted either.
- **What the count leaves out.** Memory a worker uses above 8 GiB, the cores ffmpeg uses for the stitch, storage and network. The frame a worker is on when it is stopped is not finished, and the last half second is not counted.
- **A GPU without a price is refused.** `check` refuses a GPU that `modal_prices` does not list, because a job on it could not be limited.
- **The local backend has no limits.** Its jobs are written with `max_workers` 1 and `max_cost` null: it renders one chunk at a time, on this machine.

#### A chunk that no worker starts on

A worker that cannot start cannot say so: Modal refuses a cut-off container the call that reports a failed start, so the call of its chunk looks like one that still runs. Such a job would wait until its cost limit stopped it. Instead the job process stops it after the start limit, 10 minutes unless `bcloud submit --start-minutes` or `BLENDERCLOUD_START_MINUTES` says otherwise.

- **A worker says that it started.** As the first thing it does with a chunk, before it reads the job, it writes an empty object `jobs/<job id>/started/frames_0001_0008`. That took 0.1 to 0.25 seconds when it was measured.
- **The job process looks for those objects** every 2 seconds while a chunk it handed out has none. A chunk that has none when the limit is over, counted from the call of that chunk, fails the job. The other chunks are stopped and the job is `failed` with `The worker for frames 9 to 16 never started: no worker took the chunk within 10 minutes of its call, so the job was stopped. Submit the snapshot again. If other jobs filled the workers, let a chunk wait longer: `bcloud submit --start-minutes`, or BLENDERCLOUD_START_MINUTES.`
- **What the limit has to cover** is only the time until a worker has the chunk: a container that starts, an image that Modal pulls to a machine for the first time, a GPU that is not free at once, and a wait in line. It ends before the scene is fetched and before Blender starts, so a large scene, a GPU that compiles its kernels for minutes and a slow first frame do not count against it.
- **A wait in line counts.** The app runs 10 workers for all jobs together. A chunk that waits behind the chunks of other jobs for longer than the limit fails its job in the same way, although nothing is broken. It has cost nothing by then. Submit again, or give the job a longer limit.
- **What it does not catch.** A worker that started and then stops storing frames: its job goes on until the worker's time limit of 2 hours or the cost limit ends it.
- **The option wins over the variable**, as for the limits above, and the tools of `bcloud mcp` read the variable of the server. The limit is not written into `job.json`: `ModalBackend.submit` hands it to the job process with the call.

## Storage

Snapshots, frames and videos are objects in a storage, each under a key such as `jobs/<job id>/frames/frame_0001.png`. `Storage` in `blendercloud.core.storage` is the interface; snapshots, workers and backends reach their files through it only.

| Operation | Does |
| --- | --- |
| `put(key, data)`, `put_file(key, file)` | Writes an object and replaces the one that is there |
| `create(key, data)` | Writes an object only where there is none, and raises `ObjectExistsError` otherwise. Of several calls for one key at the same time, one succeeds |
| `get(key)`, `get_file(key, file)` | Reads an object |
| `rename(source, destination)` | Moves an object and replaces the one at the destination |
| `delete(key)` | Removes an object. The key can be written and created again afterwards |
| `link(key, expires_in)` | Gives an address that serves this one object |
| `list(prefix)` | Lists the objects whose keys start with the prefix, in key order, each with its size and the time it was written |

A write is all or nothing: a reader gets the object as it was or as it is now. A key that has no object raises `ObjectNotFoundError`, and a string that is not a key raises `InvalidKeyError`.

`LocalFolderStorage(folder)` in `blendercloud.core.local_storage` keeps every object as a file under one folder. Its links are `file://` addresses and do not expire. `bcloud` uses it unless [the setting](#which-storage-a-command-uses) names another storage.

### Azure Blob

`AzureBlobStorage` in `blendercloud.core.azure_storage` keeps every object as a blob in one container of an Azure storage account.

```python
storage = AzureBlobStorage("https://<account>.blob.core.windows.net/<container>")
```

- **Install.** The Azure packages are not part of a plain install. They come with the extra `azure`: install `blendercloud[azure]` in place of `blendercloud`, from a checkout with `uv tool install '.[azure]'` in place of `uv tool install .`. Without the extra the module still imports, and making an `AzureBlobStorage`, also by unpickling one, raises `AzurePackagesMissingError`, whose message names the extra and that line.
- **Signing in.** The storage signs in as the identity the Azure SDK finds on the machine, in the order of its `DefaultAzureCredential`: a service principal in `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET`, a managed identity, or the account of `az login`. It signs in when it is first used. The identity needs the role Storage Blob Data Contributor on the container, and to make links also Storage Blob Delegator on the storage account.
- **No account key.** Nothing above uses the key of the storage account, so the account can have its keys turned off. `AzureBlobStorage(container_url, account_key)` signs in with an account key instead. That is how the tests reach the storage emulator. An account key opens every container of the account and does not expire, so it does not belong on a designer's machine.
- **Links.** A link is the address of the blob with a permission (a shared access signature) to read that one blob until the lifetime is over. It cannot write, delete or list, and a link to an `https://` address works over https only. Signed in as an identity, the storage asks Azure for a key that is valid as long as the link and signs the permission with it (a user delegation key). The longest lifetime is 24 hours; a longer one raises `ValueError`.
- **The container must exist.** The storage creates no container. A container that is missing shows as the SDK's `ResourceNotFoundError`, not as a missing object.
- **`rename` copies, then deletes.** Azure copies the object inside the storage account and replaces the destination in one step; then the storage deletes the source. In between, both keys hold the object, and two renames of one object at the same time can both succeed. Where only one of two may win, use `create`. An object above 5,000 MiB cannot be renamed.
- **Kind of file.** A blob is stored with the content type of its extension, so the link to an `.mp4` plays in a browser instead of downloading.
- **Other processes.** A storage is its address and, if given, the account key, and nothing else. It can be pickled and handed to another process, which signs in for itself.
- **Errors.** What Azure refuses, and a network that fails, arrive as the exceptions of `azure.core.exceptions`.

### Modal Volume

`ModalVolumeStorage` in `blendercloud.core.modal_storage` keeps every object as a file in one [Volume](https://modal.com/docs/guide/volumes) of a Modal workspace. The setting `modal://<name>` picks it:

```bash
export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
bcloud snapshot --storage modal://renders
BLENDERCLOUD_STORAGE=modal://renders bcloud submit <snapshot id>
```

A job whose storage is a Modal Volume renders on Modal as well: see [the Modal backend](#the-modal-backend). Without the setting, a machine that has a Modal token uses the Volume named `blendercloud`, and a machine without one uses the folder and renders on itself: see [Where a job renders](#where-a-job-renders). `bcloud video` gives a link to the video of such a job; see [Links](#links-to-objects-in-a-modal-volume).

- **The name** is that of the Volume: 1 to 64 letters, digits, dots, dashes and underscores. Anything else is refused when the storage is made.
- **Token.** Every call goes through the Modal client, which signs in with `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or with the token `modal token new` wrote. `MODAL_ENVIRONMENT` picks another environment of the workspace than its default. Inside a Modal container the client signs in as the container, with no token in the environment.
- **The first write makes the Volume**, as a Volume of version 2. Reading from a Volume that does not exist finds no object and makes nothing. A Volume of version 1 is refused for writing: it allows about five writers at once and 500,000 files.
- **`create` is decided by a Dict.** A Volume cannot write a file only where there is none: of several writers at the same moment, several succeed. So a Modal Dict with the name of the Volume takes each created key with a write that only one caller wins, and keeps the data. The winner then writes the file. `get` and `get_file` read the file, and where there is none yet, what the Dict keeps, so an object is there for every reader from the moment `create` is decided, also when its creator stops before the file is written. The first `create` makes the Dict.
- **What the Dict costs.** A created object is held twice, and Modal keeps a Dict entry for 7 days after its last read or write, so `create` is for small objects such as the claim of a job. `list` shows a created object once its file is written. `rename` takes the key out of the Dict, and the key can then be created again. `delete` removes the file and takes the key out of the Dict. An object that was created and is deleted in the Volume by other means stays readable until its entry expires.
- **`rename` copies, then removes.** In between, both keys hold the object, and two renames of one object at the same time can both succeed. Where only one of two may win, use `create`.
- **Links come from the Modal app.** Modal has no address that serves one file of a Volume, so a function of [the Modal app](#the-modal-app) serves them, and `bcloud deploy` has to have run once in the workspace. `link` finds the address of that function by the name of the app. Without the app it raises `NoLinkError`, an `OSError` that says to deploy. See [Links](#links-to-objects-in-a-modal-volume).
- **A key cannot be both an object and the start of other keys**, as in a folder. Writing one raises `ModalStorageError`.
- **Other processes.** A storage is the name of its Volume and nothing else. It can be pickled and handed to another process or to a Modal function, which signs in for itself. The key that signs its links is not part of it.
- **Errors.** `ModalStorageError` is an `OSError`, so `bcloud` and `bcloud-worker` print it as one line: a token that is missing or refused, a name that is not one, a Volume of version 1. Whatever else Modal refuses, and a network that fails, arrive as the exceptions of `modal.exception`; `bcloud` prints those as one line too, with what Modal said.
- **Every request waits for Modal a bounded time.** The Modal client sets no limit on a request, so the storage gives each of its requests 60 seconds: a lookup of the Volume, a listing, a copy, a removal, a read or a write of the Dict, the address of the links. A read or a write of an object takes as long as its bytes keep moving, and fails 60 seconds after the last of them moved. An upload gets one second more for each whole MiB of the object: Modal reads a file once before its first byte goes up, and counts a byte when it is handed to the connection, not when it has arrived. What gets no answer raises `NoAnswerError`, a `ModalStorageError`: `bcloud status: Modal did not answer within 60 seconds when 'jobs/5c07d2e9a1b4/job.json' was read from the Volume blendercloud. Try again.` Nothing is left half done by it: a write of an object is all or nothing, `create` is decided by the Dict before the file is written, and a `rename` that stopped between its copy and its removal is completed by the same `rename` again, and so is a `delete` that stopped halfway. The request that got no answer goes on in a thread of its own, which ends with the command; in `bcloud mcp`, which lives on, a write that Modal takes late still arrives. An operation that its caller runs under a limit already, as `submit` of [the Modal backend](#the-modal-backend) does, is left to that limit. Not bounded: `pieces`, `size` and `opens`, which only the function that serves the links calls, and the commit and the reload of a mounted Volume in a container.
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
- **`list` reloads first.** So does a `get`, a `get_file` or a `rename` of an object the container does not have, and every `create`.
- **An object the container has is read as it was at its last reload.** One that another container replaced or renamed away since then reads as the old one until the next `list`. A worker and the process of a job list the frames before they read them, and nothing replaces the snapshot or the job.
- **`create` is decided by the same Dict**, so one caller wins, on a mount or outside Modal. An object that only the Dict holds yet is read from there, as by `ModalVolumeStorage`.
- **`link` is the one `ModalVolumeStorage` gives.**
- **Which folder.** `volumes_to_mount(storage)` names the Volume of a `ModalVolumeStorage` and the folder it belongs at, `/mnt/modal-volume-<name>`, in the form Modal's `with_options(volumes=...)` takes. `on_its_mount(storage)` in `blendercloud.core.storage_setting` gives the `MountedVolumeStorage` when that folder is there, and the storage as it is when not.
- **Cost.** A file written on the mount is not billed as network egress. An upload through the SDK from inside a container is.
- **One thread at a time.** What a reload does to a write that another thread of the container has under way was not tried.

**A container that reaches only its mount** uses `MountOnlyStorage`: the folder, and the Volume it was handed as an argument, of which it asks two things, to commit and to reload. A worker that renders a chunk needs no more. Its `delete` removes the file and cannot take the key out of the Dict, so a key that was created stays taken there.

- **Same as above:** every write commits, `list` reloads first, and so does a `get`, a `get_file` or a `rename` of an object the container does not have.
- **No Dict.** `create` raises `ModalStorageError` and `link` raises `NoLinkError`: both are decided with the Dict of the Volume. An object that only the Dict holds yet is not found.
- **Which Volume.** `volume_to_hand_on(storage)` looks the Volume of a `ModalVolumeStorage` up, so that it can be an argument of a call to a Modal function. `on_its_mount_alone(storage, volume)` in `blendercloud.core.storage_setting` gives the `MountOnlyStorage` where the folder is there and a Volume was handed over, and raises `ModalStorageError` when either is missing. A storage that is not a Modal Volume comes back as it is.
- **An empty folder `.staging`** appears at the top of the Volume: files are written there first and then moved to their keys.

#### Links to objects in a Modal Volume

```
https://<workspace>--blendercloud-links.us-east.modal.run/<volume>/<key>?expires=<time>&signature=<signature>
```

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

One setting picks the storage: the `--storage` option of a command, or `BLENDERCLOUD_STORAGE`. Without it, a Modal token on the machine picks the Modal Volume `blendercloud`. `blendercloud.core.storage_setting` is the one module that turns the setting into a storage. Nothing else in the package builds a storage, and a test fails when another module does.

| Function | Gives |
| --- | --- |
| `storage_named(setting)` | The storage a setting names. A setting that starts with `modal://` names a [Modal Volume](#modal-volume) by what follows. Every other setting names a folder, and a `~` at its start is the home directory |
| `chosen_storage(setting=None)` | The storage the setting names. Without a setting, the one `BLENDERCLOUD_STORAGE` names. Without that, the Modal Volume `blendercloud` where `modal_token_found()` says the Modal client has a token, and else the folder `blendercloud` in the home directory |
| `on_its_mount(storage)` | In a Modal container that has the Volume of a `ModalVolumeStorage` mounted: the [storage on that folder](#modal-volume). A Volume that is not mounted there, and every other storage, comes back as it is |
| `on_its_mount_alone(storage, volume)` | In such a container that was handed the Volume as `volume`: the [storage that reaches only the mount](#modal-volume). A `ModalVolumeStorage` whose Volume is not mounted there, or was not handed over, raises `ModalStorageError`. Every other storage comes back as it is |

- `bcloud` and the tools of `bcloud mcp` call `chosen_storage`, the commands with their `--storage` option.
- `bcloud-worker` has no default. It takes its `--storage` option, or else the variable, to `storage_named`.
- A backend builds no storage. `LocalBackend` works on the one it is given and hands that one to the process of the job.
