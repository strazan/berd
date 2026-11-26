---
name: fast-preview
description: Check your own work in Blender with the look tool, which returns an image in seconds, instead of a full render. Use whenever you work in Blender through MCP and need to see the scene.
---

# Fast previews in Blender

When working in Blender through MCP:

- To check layout or geometry, call `look` with mode "viewport".
- To check lighting or materials, call `look` with mode "render".
- Never run a full-resolution or full-sample render to check your own work.
- Final frames are rendered with `submit_render`, only when the user asks for them.

`look` is a tool of the `blendercloud` MCP server. It returns an image of the scene that is open in Blender and changes nothing in that scene. Mode "viewport" shows the 3D viewport and needs a Blender with a window. Mode "render" is a quick render through the scene camera.

If there is no `look` tool, tell the user that the `blendercloud` MCP server is not connected. Do not fall back to a full render.
