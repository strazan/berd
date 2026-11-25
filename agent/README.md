# Agent rules

## Fast preview

An agent that edits a Blender scene through an MCP server tends to check its own work with a full render. This rule tells it to look at a preview instead: half resolution, 32 samples, denoised, capped at 10 seconds.

Nothing is installed. The rule carries the code of `render_preview()`, and the agent defines it in Blender through the run-Python tool of the MCP server it already uses. The agent must be able to open an image file on the machine Blender runs on, as Cursor and Claude Code can.

The same text ships in three forms:

| File | Use |
| --- | --- |
| `fast-preview.mdc` | Cursor rule. Copy it to `.cursor/rules/` in the project. |
| `fast-preview.md` | Paste it into the project's `AGENTS.md` or `CLAUDE.md`. |
| `fast-preview/` | Claude skill. Copy the folder to `.claude/skills/` in the project or in the home directory. |

The code in the three files is a copy of `src/blendercloud/blender_scripts/preview.py`. A test fails when the files differ from each other or from that module.

`mcp-for-blender` rejects the code when its safe mode is on: safe mode allows neither the `os` import nor a call to a function kept in `bpy.app.driver_namespace`. Safe mode is off unless `BLENDER_MCP_SAFE_MODE` is set.

### `render_preview`

```python
render_preview(path=None, *, samples=32, percent=50, time_limit=10.0)
```

Renders the open scene through its camera with Cycles and returns `{"path": ..., "seconds": ..., "device": ...}`.

- **Image.** A JPEG at `path`, by default `blendercloud-previews/latest.jpg` in the system's temporary directory. It is written under another name in the same folder and renamed into place, so the path never holds a half-written image. A failed render leaves the previous preview as it was.
- **Settings.** Everything under the scene's render settings, its Cycles settings and the Cycles preferences is the same after the call as before, also when the render fails. That includes what Blender changes on its own when the output format changes, such as color mode, color depth and the color space of an OpenEXR output. One exception: an output color space that was never set cannot be unset again and keeps the default Blender gives it.
- **Device.** A GPU that is enabled in the Cycles preferences is used as configured. When the preferences select no device, the first of OptiX, CUDA and Metal with an enabled GPU is selected for this render only. Otherwise the render runs on the CPU. `device` in the result names what was used.
- **Engine.** Always Cycles, also for a scene set to another engine.
