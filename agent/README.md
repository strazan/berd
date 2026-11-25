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

A test fails when the three files differ from each other, or when the rule and `look` disagree about the modes.

## `look`

`bcloud mcp` is an MCP server with one tool, `look`. It returns a JPEG of the scene that is open in the running Blender. The image comes back in the tool result, so a client that cannot open files, such as Claude Desktop, sees it too.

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

`bcloud mcp` runs on the machine Blender runs on, as the same user. It sends its own code straight to the socket of the Blender MCP add-on (the official one, from Blender Lab) and reads the image file Blender writes. No Blender MCP server is involved, so `look` works with or without one running.

| Setting | Value |
| --- | --- |
| Address of the add-on | `127.0.0.1`, always |
| Port | `BLENDER_MCP_PORT`, the variable the Blender MCP server reads too. Default 9876 |
| Time allowed for one look | 300 seconds |

The add-on of `mcp-for-blender` speaks another protocol and is not supported: with it, `look` waits out the 300 seconds and reports that Blender did not answer.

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
