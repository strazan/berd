# berd

`berd` renders Blender scenes into videos on [Modal](https://modal.com). It takes a scene, renders its frames on cloud workers, with GPUs when you ask for them, and gives back the video.

It is a command line tool for macOS and Linux. An AI agent can drive it as well, through the MCP server `berd mcp`, whose tools do what the commands do.

## Install

```bash
uv tool install --python 3.13 berd
```

`berd` runs on Python 3.13. The option belongs to the line: without it, [uv](https://docs.astral.sh/uv/) takes the newest Python on the machine.

Other ways:

- `pip install berd`, in an environment of Python 3.13.
- `brew install strazan/tap/berd` with Homebrew on macOS, once the tap has the formula of this version.

## What it needs

- **A Modal account.** `berd setup` signs the machine in to Modal, and `berd deploy` puts the app that renders into your Modal workspace, once. Modal bills that workspace for what runs.
- **Blender 5.2.5,** to read a scene on your machine. The rendering itself happens on Modal. `berd blender install` downloads it, for Linux on x86-64 and for a Mac with Apple silicon.

```bash
berd setup
berd deploy
berd blender install
```

## One job

```bash
berd snapshot --scene scene.blend
berd submit <snapshot id> --gpu
berd status <job id>
berd video <job id>
```

1. `berd snapshot` saves a packed copy of the scene and prints its id. Without `--scene` it takes the scene that is open in Blender.
2. `berd submit` starts the job and returns at once. `--gpu` renders on workers with a GPU, for a scene that renders with Cycles or EEVEE. `--frames 1-24` renders a part of the scene, and `--resolution 50%` renders it smaller.
3. `berd status` shows how far the job is.
4. `berd video` prints a link to the finished video.

A job stops when it reaches its cost limit, which `--max-cost` sets.

## Commands

| Command | Does |
| --- | --- |
| `berd setup` | Sets the machine up: the Modal sign-in, AI clients and Blender |
| `berd deploy` | Puts the app that renders jobs into your Modal workspace |
| `berd blender install` | Downloads the Blender that `berd` is pinned to |
| `berd snapshot` | Saves a packed copy of a scene |
| `berd submit` | Starts rendering a snapshot into a video |
| `berd status` | Shows how far a job is |
| `berd preview` | Writes one rendered frame of a job as a small picture |
| `berd video` | Prints a link to the finished video of a job |
| `berd fetch` | Fetches the frames and the video of a job into a folder |
| `berd cancel` | Stops a job |
| `berd look` | Writes a picture of the scene that is open in Blender |
| `berd python` | Runs Python in the Blender that is open, to change the scene |
| `berd up` | Starts a workstation on Modal: Blender with a window, seen in a browser |
| `berd down` | Stops the workstation |
| `berd mcp` | Serves the same as tools to an AI client, as an MCP server |

`berd --help` lists every command, and `berd <command> --help` has its options.

## Guide

`GUIDE.md` has everything else: each command with its options and its output, the workstation, the limits of a job. It is in the source archive of `berd`, the `.tar.gz` file under "Download files" on PyPI, and in the repository, which is private for now.

## Licence

Copyright (C) 2026 Sigge Labor

`berd` is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.

`berd` is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

You should have received a copy of the GNU General Public License along with `berd`: the file `LICENSE` at the top of the source archive, and `licenses/LICENSE` in the folder `berd-<version>.dist-info` of the installed package. If not, see <https://www.gnu.org/licenses/>.

The source of a release is its source archive: the `.tar.gz` file under "Download files" on the page of `berd` on PyPI.
