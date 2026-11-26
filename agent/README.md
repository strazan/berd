# Agent rules

## Fast preview

An agent that edits a Blender scene through an MCP server tends to check its own work with a full render. This rule tells it to call the `look` tool instead, which returns an image of the scene within seconds.

The rule needs the `blendercloud` MCP server in the AI client. [Connecting an AI client](#connecting-an-ai-client) shows how to add it.

The same text ships in three forms:

| File | Use |
| --- | --- |
| `fast-preview.mdc` | Cursor rule. Copy it to `.cursor/rules/` in the project. |
| `fast-preview.md` | Paste it into the project's `AGENTS.md` or `CLAUDE.md`. |
| `fast-preview/` | Claude skill. Copy the folder to `.claude/skills/` in the project or in the home directory. |

A test fails when the three files differ from each other, when the rule and `look` disagree about the modes, or when the rule sends final frames to a tool the server does not have.

## `look`

`look` is a tool of `bcloud mcp`, an MCP server. It returns a JPEG of the scene that is open in the running Blender. The image comes back in the tool result, so a client that cannot open files, such as Claude Desktop, sees it too.

| Mode | Image | For |
| --- | --- | --- |
| `viewport` | The 3D viewport as Blender draws it now, scaled down to at most 1024 pixels on its longer side | Layout and geometry |
| `render` | A render through the scene camera with Cycles: half resolution, 32 samples, denoised, sampling capped at 10 seconds | Lighting and materials |

Both modes:

- **Nothing changes in the scene.** No setting differs after the call, also when it fails, and the file is not marked as changed.
- **Latest image on disk.** The image is also written to `blendercloud-previews/latest.jpg` in the temporary directory of Blender. It is written under another name in the same folder and renamed into place, so that path never holds a half-written image. A failed look leaves the previous image as it was.

Mode `viewport`:

- **Needs a window.** A Blender that runs in the background has no viewport, and `look` says so.
- **Which viewport.** The largest 3D viewport of all open windows, with the shading and overlays it shows.
- **Rendered view of Cycles.** Blender cannot draw that view outside its window, so the image shows solid shading instead. The viewport itself stays as it was.

Mode `render`:

- **Settings.** Everything under the scene's render settings, its Cycles settings and the Cycles preferences is put back, including what Blender changes on its own when the output format changes. One exception: an output color space that was never set cannot be unset again and keeps the default Blender gives it.
- **Device.** A GPU that is enabled in the Cycles preferences is used as configured. When the preferences select no device, the first of OptiX, CUDA and Metal with an enabled GPU is selected for this render only. Otherwise the render runs on the CPU.
- **Engine.** Always Cycles, also for a scene set to another engine.

### How it reaches Blender

`bcloud mcp` runs on the machine Blender runs on, as the same user. It sends its own code straight to the socket of the MCP add-on in Blender and reads the image file Blender writes. No Blender MCP server is involved, so `look` works with or without one running.

It works with both add-ons, and nothing has to be set to say which one Blender has:

| Add-on | Comes with |
| --- | --- |
| MCP, from Blender Lab | The official Blender MCP server |
| MCP for Blender | `mcp-for-blender`, the community server |

- **Finding the add-on.** Before each look, `bcloud` asks the add-on to run nothing, once in the format of each add-on, and goes on in the format that gets an answer. The code of the look is sent once, in that format.
- **No answer.** When neither request is answered within 10 seconds, `look` fails and says that Blender is busy or that what listens on the port is not a Blender MCP add-on. A port that nothing listens on is reported at once.
- **One at a time.** Blender runs one request at a time, so looks that are asked for together wait for each other inside `bcloud`.
- **Safe mode of `mcp-for-blender`.** `look` works with safe mode on and off. Safe mode is a check in the MCP server of `mcp-for-blender`, on the code a model asks that server to run. `look` does not pass through that server, and a model cannot give it code: the model chooses a mode, and `bcloud` sends code of its own.

| Setting | Value |
| --- | --- |
| Address of the add-on | `127.0.0.1`, always |
| Port | `BLENDER_MCP_PORT`, the variable the official Blender MCP server reads too. Default 9876, the default of both add-ons |
| Time for the add-on to answer at all | 10 seconds |
| Time allowed for one look | 300 seconds |

`bcloud mcp` speaks MCP over stdio only. It has no option that makes it listen on a network port.

### Connecting an AI client

Install `bcloud` from a checkout of this repository:

```bash
uv tool install .
uv tool dir --bin
```

The second command prints the folder that now holds `bcloud`. Use the full path in the configuration: an app that is not started from a shell does not search the shell's `PATH`.

Cursor (`~/.cursor/mcp.json`) and Claude Desktop (`claude_desktop_config.json`) take the same block:

```json
{
  "mcpServers": {
    "blendercloud": {
      "command": "/Users/you/.local/bin/bcloud",
      "args": ["mcp"]
    }
  }
}
```

Claude Code:

```bash
claude mcp add --scope user blendercloud -- /Users/you/.local/bin/bcloud mcp
```

Blender must be open with the MCP add-on enabled. `look` is marked as read-only, so a client can be set to run it without asking each time.

That block is for a Blender on the same machine as the AI client. For a Blender on another machine, `bcloud connect` writes the configuration.

## Render tools

`bcloud mcp` also has the tools that take the open scene to a video: `save_snapshot`, `submit_render`, `job_status`, `fetch_preview_frame`, `fetch_video` and `cancel_job`. [As MCP tools](../README.md#as-mcp-tools) describes them. The fast-preview rule names `submit_render` as the way to render final frames.

`submit_render` starts Blender and ffmpeg on the machine the server runs on. An app that is not started from a shell does not search the shell's `PATH` for them either. When `submit_render` reports that one was not found, name both in the entry of the server:

```json
{
  "mcpServers": {
    "blendercloud": {
      "command": "/Users/you/.local/bin/bcloud",
      "args": ["mcp"],
      "env": {
        "BLENDERCLOUD_BLENDER": "/Applications/Blender.app/Contents/MacOS/Blender",
        "BLENDERCLOUD_FFMPEG": "/opt/homebrew/bin/ffmpeg"
      }
    }
  }
}
```

`BLENDERCLOUD_STORAGE` in the same place names the folder for snapshots, frames and videos. Without it they go to `blendercloud` in the home directory.

## Render flow

`render-flow/` is a skill. It teaches an agent the way from the open scene to a video: look at the scene, save a snapshot, submit the render, follow the job, look at a frame of it, fetch the video, cancel. It also says what to ask the user and what to do when a step fails.

The fast-preview rule is always in the context of the agent. The skill is not: a client shows the agent its name and description, and the agent reads the rest when the user asks for final frames or a video.

Cursor, Claude Code and Claude Desktop read the same folder, with `SKILL.md` in it:

| Client | Where the folder goes |
| --- | --- |
| Cursor | `~/.cursor/skills/` for every project, or `.cursor/skills/` in one project |
| Claude Code | `~/.claude/skills/` for every project, or `.claude/skills/` in one project. Cursor reads these two folders as well, so one copy there serves both |
| Claude Desktop | A zip file of the folder, uploaded under Customize, Skills. Skills there need code execution switched on |

```bash
cp -r agent/render-flow ~/.claude/skills/
(cd agent && zip -r render-flow.zip render-flow)
```

Nothing installs the skill yet. `bcloud connect` writes the MCP configuration and no skill.

The skill names the tools of `bcloud mcp` with their arguments, the `bcloud` commands with their options, the fields it reads from their results and the states of a job. A test fails when the skill and the code disagree:

- The skill names a tool, an argument, a command, an option, a field, a state or a setting that `bcloud` does not have, or calls a required argument optional.
- A tool of the server, a command of `bcloud` other than `mcp` and `connect`, or a state of a job has no place in the skill. A new tool can make a sentence such as "no tool waits for a job" untrue, so it has to be added to the skill before the test passes.
- The command in a step does other work than the tool in that step.
- The name or the description of a skill in this folder breaks a limit of Cursor or of Claude.

## Blender on another machine

`bcloud connect` sets up the AI clients on this machine for a Blender that runs on another one, the Blender host. From then on each client starts two MCP servers on the host, over SSH:

| Server | Runs on the host | For |
| --- | --- | --- |
| `blender` | The Blender MCP server | Editing the scene |
| `blendercloud` | `bcloud mcp` | `look` and the render tools |

Both run next to Blender and speak MCP over stdio through the SSH connection. Neither listens on a network port, and SSH forwards none.

```bash
bcloud connect ws-alice
```

```text
Wrote /Users/alice/.ssh/blendercloud_config
Wrote /Users/alice/.ssh/config
Wrote /Users/alice/.cursor/mcp.json
Wrote /Users/alice/Library/Application Support/Claude/claude_desktop_config.json
Registered blender and blendercloud with Claude Code
blender answers over SSH with 26 tools
blendercloud answers over SSH with 7 tools
```

`ws-alice` is the host name or the IP address of the Blender host.

| Option | Default | Sets |
| --- | --- | --- |
| `--user` | `blender` | User to log in as |
| `--port` | 22 | SSH port of the host |
| `--identity FILE` | The keys SSH finds on its own | Private key to log in with |
| `--bcloud PATH` | `/opt/blendercloud/bin/bcloud` | `bcloud` on the host |
| `--blender-mcp PATH` | `/opt/blendercloud/bin/blender-mcp` | The Blender MCP server on the host |
| `--no-check` | | Write the configuration without connecting to the host |

The host needs:

- **An SSH login that asks nothing and needs no SSH agent.** A client app cannot answer a prompt, and a client may start its servers without the environment of the terminal, so without `SSH_AUTH_SOCK`. A key without a passphrase, given with `--identity`, works in every client, and so does a login that needs no key, such as Tailscale SSH.
- **Blender open with the MCP add-on enabled**, as for a local Blender. `BLENDER_MCP_PORT` is read on the host: SSH does not carry the variable over from this machine.
- **`bcloud` and the Blender MCP server** at the two paths. Both paths are absolute paths on the host.
- **For the render tools, Blender and ffmpeg where the server finds them**: on the `PATH` of the SSH login, or named on the host by `BLENDERCLOUD_BLENDER` and `BLENDERCLOUD_FFMPEG`. Snapshots, frames and videos are stored on the host.

### What it writes

| Where | What |
| --- | --- |
| `~/.ssh/blendercloud_config` | The SSH host `blender-ws`. Written anew on every run |
| `~/.ssh/config` | One line at the top that includes the file above |
| `~/.cursor/mcp.json` | The entries `blender` and `blendercloud` |
| `claude_desktop_config.json` of Claude Desktop | The same two entries |
| Claude Code | The same two entries for the user, through `claude mcp add-json`, when `claude` is on `PATH` |

```json
{
  "mcpServers": {
    "blender": {
      "command": "/usr/bin/ssh",
      "args": ["-T", "blender-ws", "/opt/blendercloud/bin/blender-mcp"]
    },
    "blendercloud": {
      "command": "/usr/bin/ssh",
      "args": ["-T", "blender-ws", "/opt/blendercloud/bin/bcloud", "mcp"]
    }
  }
}
```

- **Everything else stays.** Other servers and settings of a client are kept, and so is the rest of `~/.ssh/config`. An entry that is already named `blender` or `blendercloud` is replaced, which includes the `blendercloud` entry for a local Blender.
- **A second run changes no file.** A run for another address changes only `~/.ssh/blendercloud_config`.
- **Nothing is written when a client's configuration cannot be read**, for example when it is not valid JSON. The command names the file and stops.
- **New files can be read by the user only.** A file that exists keeps its mode, and a file that is a link stays a link.
- **Claude Desktop reads its configuration when it starts.** Restart it after the first run.

The SSH host is written with these settings:

| Setting | Why |
| --- | --- |
| `BatchMode yes` | SSH fails instead of waiting for an answer nobody can give |
| `StrictHostKeyChecking accept-new` | The key of the host is stored at the first connection. A host that later shows another key is refused |
| `ConnectTimeout 15`, `ServerAliveInterval 30` | A host that is off is reported within seconds, and a connection that died ends the server instead of hanging |
| `ForwardAgent no` | The host runs code that a model wrote. It gets no use of the SSH agent of this machine |
| `IdentitiesOnly yes`, with `--identity` | Only the given key is offered |

They come first in `~/.ssh/config`, so a `Host *` section there does not change them. Settings the host does not name, such as `ProxyJump` or `IdentityAgent`, still apply from that file. `ssh blender-ws` works in a terminal as well, for example to forward the port of the preview page.

### The check

After writing, `bcloud connect` starts both servers and asks each for its tools. It starts them the way a client may: with the home directory and `PATH`, and without the rest of the terminal's environment, so a login that only works through the SSH agent fails here as it would in such a client. A server that does not answer is reported with what SSH or the host said:

```text
bcloud connect: blendercloud does not answer over SSH.
bash: line 1: /opt/blendercloud/bin/bcloud: No such file or directory
The connection closed before the server answered.
```

| Exit code | Meaning |
| --- | --- |
| 0 | The configuration is written and both servers answer, or `--no-check` was given |
| 1 | The configuration could not be written, or it is written and a server does not answer |
| 2 | The command line is not understood |

`bcloud connect` is for macOS and Linux. It has not been run on Windows.
