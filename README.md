<p align="center">
  <a href="https://berd.cloud"><img src="https://berd.cloud/berdcloud-og.jpg" alt="Colorful 3D berdCloud lettering piled beneath two blue cushions stamped with berdCloud and bC." width="720"></a>
</p>

<p align="center">
  <b><a href="https://berd.cloud">berd.cloud</a> · <a href="https://github.com/strazan/berd/blob/main/GUIDE.md">Guide</a> · <a href="https://github.com/strazan/berd">Source</a> · <a href="https://pypi.org/project/berd/">PyPI</a></b>
</p>

<p align="center">
  <a href="https://pypi.org/project/berd/"><img src="https://img.shields.io/pypi/v/berd?label=PyPI&color=1a2ad6" alt="berd on PyPI"></a>
  <img src="https://img.shields.io/badge/Python-3.13-1a2ad6" alt="Python 3.13">
  <img src="https://img.shields.io/badge/licence-GPL--3.0--or--later-1a2ad6" alt="Licence: GPL-3.0-or-later">
</p>

`berd` renders Blender scenes into videos on [Modal](https://modal.com). It takes a scene, renders its frames on cloud workers, with GPUs when you ask for them, and gives back the video.

It is a command line tool for macOS and Linux. An AI agent can drive it as well, through the MCP server `berd mcp`, whose tools do what the commands do.

## Install

With [Homebrew](https://brew.sh), on macOS:

```bash
brew install strazan/tap/berd
```

With [uv](https://docs.astral.sh/uv/), on macOS and Linux:

```bash
uv tool install --python 3.13 berd
```

`berd` runs on Python 3.13, so `--python 3.13` belongs to the line: without it, uv takes the newest Python on the machine. `pip install berd` works too, in an environment of Python 3.13.

## Set up

Once, on a new machine:

```bash
berd setup
berd blender install
```

- **A Modal account.** `berd setup` signs the machine in to Modal. The first job puts the app that renders into your Modal workspace by itself, and Modal bills that workspace for what runs.
- **Blender 5.2.5,** to read a scene on your machine. The rendering itself happens on Modal. `berd blender install` downloads it, for Linux on x86-64 and for a Mac with Apple silicon.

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

A job stops when it reaches its cost limit: 1 US dollar, or what `--max-cost` sets.

## Commands

| Command | Does |
| --- | --- |
| `berd setup` | Sets the machine up: the Modal sign-in and Blender |
| `berd deploy` | Puts the app that renders jobs into your Modal workspace |
| `berd blender install` | Downloads the Blender that `berd` is pinned to |
| `berd snapshot` | Saves a packed copy of a scene |
| `berd submit` | Starts rendering a snapshot into a video |
| `berd status` | Shows how far a job is |
| `berd preview` | Writes one rendered frame of a job as a small picture |
| `berd video` | Prints a link to the finished video of a job |
| `berd fetch` | Fetches the frames and the video of a job into a folder |
| `berd cancel` | Stops a job |
| `berd jobs` | Lists the jobs of a storage, the one submitted last first |
| `berd look` | Writes a picture of the scene that is open in Blender |
| `berd python` | Runs Python in the Blender that is open, to change the scene |
| `berd up` | Starts a workstation on Modal: Blender with a window, seen in a browser |
| `berd down` | Stops the workstation |
| `berd cost` | Shows what was spent on Modal in a day, a week or a month |
| `berd running` | Shows what runs on Modal now, and what it costs a minute |
| `berd stop --all` | Cancels every job and stops every workstation on Modal |
| `berd menubar install` | Shows what runs and what was spent in the menu bar, through SwiftBar on macOS |
| `berd mcp` | Serves the same as tools to an AI client, as an MCP server |

`berd --help` lists every command, and `berd <command> --help` has its options.

## Guide

[`GUIDE.md`](https://github.com/strazan/berd/blob/main/GUIDE.md) has everything else: each command with its options and its output, the workstation, the limits of a job. It is in the repository and in the source archive of `berd`, the `.tar.gz` file under "Download files" on PyPI.

Questions and bugs go to the [issues](https://github.com/strazan/berd/issues) of the repository. [`DEVELOPMENT.md`](https://github.com/strazan/berd/blob/main/DEVELOPMENT.md) is for work on `berd` itself: the tooling, the tests and how its parts work.

## Licence

Copyright (C) 2026 Sigge Labor

`berd` is free software under the GNU General Public License, version 3 or (at your option) any later version, and comes with no warranty. The full text is the file `LICENSE` in the source archive and in the installed package. The source of a release is its source archive: the `.tar.gz` file under "Download files" on the page of `berd` on PyPI.
