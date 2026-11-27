---
name: render-flow
description: Renders the scene that is open in Blender into a video with the blendercloud tools, from a snapshot of the scene to a link to the video. Use when the user asks for final frames, a final render, an animation or a video of a Blender scene, or asks about a render job, such as how far it is, how a frame of it looks, where its video is, or to stop it. Also use when a tool says that no Blender is listening on a machine where nobody can open one, such as a cloud machine, to start a Blender on Modal.
---

# Rendering the Blender scene into a video

A final render runs as a job in the background. It renders a snapshot: a packed copy of the scene that is open in Blender. Start a job only when the user asks for final frames or a video. To check your own work, look at the scene instead.

Never render final frames another way, such as a render inside Blender: it freezes Blender for the length of the render.

## Tools

The tools are on the MCP server `blendercloud`. Each one is also a `bcloud` command that prints the same JSON. `bcloud look` writes its image to a file and prints the path as `image`: open that file to see the scene. `bcloud python` takes the code after -c, from a file (`bcloud python <file>`), or from its standard input (`bcloud python -`).

| Step | Tool | Arguments | Command | Returns |
| --- | --- | --- | --- | --- |
| Look at the scene | `look` | `mode` | `bcloud look --mode <mode>` | An image |
| Change the scene | `run_python` | `code` | `bcloud python -c <code>` | `result` |
| Save a snapshot | `save_snapshot` | `project` (optional), `force` (optional) | `bcloud snapshot` | `snapshot_id`, `frame_start`, `frame_end`, `frame_step`, `frame_rate`, `resolution`, `engine`, `findings` |
| Submit the render | `submit_render` | `snapshot_id` | `bcloud submit <snapshot id>` | `job_id` |
| Follow the job | `job_status` | `job_id`, `wait_seconds` (optional) | `bcloud status <job id>` | `state`, `frames_done`, `frames_total`, `last_error`, `seconds_running`, `seconds_left`, `estimated_seconds`, `estimated_cost`, `rendered_on` |
| Look at a frame | `fetch_preview_frame` | `job_id`, `frame` (optional), `size` (optional) | `bcloud preview <job id>` | `frame`, `width`, `height` and the image |
| Fetch the video | `fetch_video` | `job_id`, `expires_in_minutes` (optional) | `bcloud video <job id>` | `link`, `size`, `duration`, `expires_at` |
| Cancel the job | `cancel_job` | `job_id` | `bcloud cancel <job id>` | `state`, `frames_done`, `frames_total`, `last_error` |
| Start a workstation | `start_workstation` | `scene` (optional), `project` (optional) | `bcloud up` | `workstation`, `state`, `dollars_per_hour`, `stop`, `watch` |
| Stop the workstation | `stop_workstation` | none | `bcloud down` | `workstation`, `state` |

The last column names the fields the steps below use. A result holds more.

- **Use the tools when the server is connected.** They run on the machine Blender runs on, also when that is another machine than yours.
- **Use the commands only in a shell on the machine Blender runs on.** An optional argument is an option there: `bcloud snapshot --project <folder> --force`, `bcloud status <job id> --wait <seconds>`, `bcloud preview <job id> --frame <frame> --size <pixels>`, `bcloud video <job id> --expires-in <minutes>`, `bcloud up --scene <file> --project <folder>`. Each command explains its options with --help.
- **Tools and commands share one storage** when they run on one machine and `BLENDERCLOUD_STORAGE` is the same for both. A job that was submitted one way can then be followed the other way.
- **Where the job renders is a setting of that machine.** With a Modal token and no storage setting it renders on Modal, also when the machine has a Blender. Otherwise it renders on the machine itself. The steps are the same.
- **With neither, stop.** Tell the user that the `blendercloud` MCP server is not connected.
- **A Modal token in your shell is not yet the server's.** A client starts the server with an environment of its own, so a token that is only in `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` of your shell may not reach the tools. The commands then use Modal while the tools keep their files and render on the machine, and neither finds the snapshots and jobs of the other. When you were given a Modal token in those two variables for the machine you work on, run `bcloud setup --store-token` once in that shell, before the first step. It stores the token in the configuration Modal keeps on that machine, where the tools and the commands both find it, and ends with a line for each part that says whether it works. It shows no token, and you never show one either. A server that is running has read that configuration already: have the client start it again. On a machine that is the user's own, ask before you run it, because it changes which token Modal uses there.
- **Only `run_python` changes the scene.** It runs the Python in `code` in Blender, with the Python API of Blender, and returns as `result` what the code put in the dict `result`. Use it for a change the user asked for, and for the short job of step 2, which leaves the scene as it was. No other step needs it. When the Blender MCP server, `blender`, is connected too, either one can make the change.

## A Blender on Modal, for a machine that has none

`look`, `run_python` and `save_snapshot` need a Blender that is open. On a machine with no display, such as a cloud machine you work on by yourself, nobody can open one. `start_workstation` starts a workstation instead: a Blender with a window that runs on Modal. From then on those three tools use it, and the steps below are the same.

- **When to start one.** Only when the work needs to see or change a scene, a tool says that no Blender is listening, and the machine is one where nobody can open Blender. On a machine where the user can open Blender, ask the user to do that. Nothing starts a workstation but this tool and its command.
- **It costs money while it runs.** `dollars_per_hour` in the answer says how much, and `stop` how to end it. Tell the user that you started a workstation and what it costs an hour. Stop it as soon as your work in Blender is done.
- **Wait until it runs.** `state` is "running" when it is ready. While it is "starting", call `start_workstation` again, until it runs or the call fails. The first start in a Modal workspace builds what the workstation runs from and can take some minutes; later ones take seconds. Every call answers within a minute.
- **Getting a scene into it.** A new workstation shows the scene Blender starts with: a cube, a light and a camera. To open a scene file, pass its path on the machine you work on as `scene`, with the first call or a later one. It replaces what is open in the workstation. The files the scene uses, such as textures and linked libraries, are sent with it when they are in the folder of the scene file or in a folder below it. Of an image sequence, the files that the frames of the scene use are sent. `files_sent` says how many went. `missing_files` names what the scene still looks for and does not have, and `not_sent` says why for the files that were held back: they are outside the folder files are sent from, or the files of the scene are more than 1,000 or more than 1 GiB together. Tell the user when `missing_files` is not empty, with what `not_sent` says: `save_snapshot` refuses a scene with missing files. Without a scene file, build the scene with `run_python`.
- **A scene whose files are in folders beside its own.** Many projects keep the scene files in one folder and the textures in another beside it. Then pass the folder of the whole project as `project`, together with `scene`: the files the scene uses are sent from that folder and the folders below it. The scene file has to be in it. Pass the folder the user named as the project, or the one that plainly is it, such as the folder of a repository the scene is in. Do not pass a folder that holds more than the project, such as a home folder: a scene file can name any file, and every file it names in the folder you pass is sent. Nothing from outside that folder is sent, and such a file stays missing until the user moves it into the project or packs it into the scene. The answer then names the folder of the project in the workstation as `project`, beside `missing_files`: when you call `save_snapshot` with `project`, pass that one.
- **Stop it when the snapshot is saved.** A job renders from its snapshot and does not need the workstation, so call `stop_workstation` before or right after you submit. What is open in a workstation is lost when it ends. A snapshot is the one thing that stays.
- **It ends by itself** when no tool has used it for 10 minutes, and 8 hours after its start at the latest. So a workstation you forgot costs little, and a pause of more than 10 minutes loses what was open: save a snapshot before a long wait.
- **The tools find it again by themselves.** When no Blender is open on the machine and the workstation of this machine runs, `look`, `run_python` and `save_snapshot` use it, also after the client has started the server again. A Blender that is open on the machine comes first. Call `start_workstation` again only when a tool says that no Blender is listening: the workstation has ended then.
- **`watch`** is a link that shows the window of that Blender in a browser. Give it to the user when they want to watch you work. Whoever has the link can watch, so give it to nobody else.
- **In a shell, without the tools,** the commands do the same and find the same workstation: `bcloud up --scene <file>`, then `bcloud python -c <code>` and `bcloud look --mode <mode>`, then `bcloud snapshot` and `bcloud down`, then the commands of the steps below. Use them when you have a shell on the machine and the `blendercloud` MCP server is not connected, for example in the session that installed `bcloud`.

## Steps

1. **Look at the scene.** Call `look` with `mode` "render". The image is a quick preview of the current frame through the scene camera, the camera a job renders through. It is there to catch what is plainly wrong before a render, such as a black image, an empty frame or the wrong camera. Otherwise go on. Without the tool, go on to the next step.

2. **Save a snapshot.** Call `save_snapshot`. The open scene stays as it is, and its unsaved changes are in the snapshot. Read the result before you go on:
   - **What will render.** Every frame from `frame_start` to `frame_end`, at `resolution`, with `engine`. Tell the user the number of frames, how long they play at `frame_rate` frames per second, and the `resolution`. A new Blender scene has 250 frames at 1920 by 1080. If the user asked for other numbers, do not submit: ask which are right. Frames and a size the user named are rendered as they are.
   - **A long scene in the cloud gets a short job first.** When the job renders in the cloud, the user named no frames and no size, and the snapshot has more than 48 frames, do not submit it yet. A job renders in the cloud when the Blender is a workstation; when you cannot tell, take it that it does. The reason: a job in the cloud renders on CPUs, and it is stopped when it has cost $1, unless the user set another limit. Measured on Modal: the scene a new Blender starts with, 250 frames at 1920 by 1080 with EEVEE, rendered at 6.3 seconds a frame on a CPU worker, and the estimate of its job for the whole scene was 40 minutes of a worker and $0.72, which on the four workers a job has is about 10 minutes and $0.68. That scene stays under the limit. A scene with more in it takes longer for each frame, and can pass it. So:
     - **Say what the scene as it is comes to.** For a scene as simple as a new one, at 1920 by 1080 with EEVEE, each frame is about 10 seconds of a worker and $0.003, the starts of Blender counted in, and four workers take a quarter of the time. Give both as a first figure, and say that this scene may take more.
     - **Offer a short job first:** 24 frames at half the size, which shows what a frame of this scene takes. If the user wants the whole scene at once, submit the snapshot you have.
     - **With nobody to ask, render the short job first,** and say in what you report that it is a short job and why. Render the whole scene after it only when your task asks for the whole video.
     - **How.** Call `run_python` with the first code below, call `save_snapshot` again, then call `run_python` with the second code, in which 250 and 100 stand for the two values the first call returned. The scene is then as it was, and you have two snapshots. Submit the second, the short one. The first is the whole scene: submit it when the user asks for the whole video, if the scene has not changed since.

           import bpy

           scene = bpy.context.scene
           render = scene.render
           result = {"frame_end": scene.frame_end, "percentage": render.resolution_percentage}
           scene.frame_end = scene.frame_start + 23
           render.resolution_percentage = max(1, render.resolution_percentage // 2)

           import bpy

           scene = bpy.context.scene
           scene.frame_end = 250
           scene.render.resolution_percentage = 100

     - **When the short job is done,** tell the user how long it ran and about what it cost, `seconds_running` and `estimated_cost`, and that the whole scene has so many times its frames, at four times the pixels.
   - **Warnings.** `findings` that are warnings do not stop a render. Pass them on to the user.
   - **A scene that is not ready.** Nothing is saved, and the error lists what was found, one finding per line. Tell the user what was found and ask what to do. Change the scene, or set `force`, only when the user says so. `force` renders the scene as it is, and what was found then shows in the frames or fails the job.
   - **Frame step.** `frame_step` must be 1, because a job renders every frame of the range. If it is not, tell the user and ask before you change it.
   - **Project folder.** When the user names the folder of the project, pass it as `project`. Files the scene takes from outside it then come back as warnings. They are in the snapshot all the same.

   A snapshot does not change afterwards. After a change to the scene, look again and save a new snapshot.

3. **Submit the render.** Call `submit_render` with the `snapshot_id`. It returns a `job_id` at once, and the job renders in the background. Always tell the user the job id: nothing lists jobs, so a job id that is lost cannot be found again. Submit once. A second call starts a second job, and both render at the same time.
   - **Before the first job in a new Modal workspace, deploy.** When you have a shell on the machine the tools run on and the job renders in the cloud, run `bcloud deploy` there once, before you submit. The first job in a workspace puts the app that renders there, which can take longer than a client waits for `submit_render`; the command does that beforehand. A workspace is new when you set the machine up with its token yourself and no job was submitted there yet. Where the app is there already, do not deploy.

4. **Follow the job.** Call `job_status` with the `job_id` and `wait_seconds` 30, and call it again until `state` is `done`, `failed` or `cancelled`, or until the job turns out to be a long one. Before a job ends its state is `rendering`, then `stitching` while the video is encoded. `frames_done` of `frames_total` is the progress.
   - **The call does the waiting.** With `wait_seconds` it answers when `state` changes, and otherwise after that many seconds, with `frames_done` as it is then. A job that has ended answers at once. The most is `wait_seconds` 30. Do not wait another way between the calls. Other calls, such as the one in step 5, can go in between.
   - **One look.** Without `wait_seconds` the call answers at once. Use that when the user only asks how far a job is. If the rest then takes five minutes or less, follow the job to its end. If it takes longer, tell the user what "When you stop" lists.
   - **How long it has run.** `seconds_running` counts from the submit: until now for a job that is at work, until its end for a job that has ended. Tell the user in minutes, or in seconds when it is under two minutes.
   - **How long the rest takes.** `seconds_left` is an estimate for a job that is `rendering`: the frames that are left, at the time a frame has taken so far, shared among the workers of the job. The time a worker takes to start is left out. Tell the user the same way, and say "about". Give the time that is left, not a time of day. It is worked out when a frame gets done, so it can be too long by the time of one frame, and it is rougher while few frames are done. The video is encoded after the last frame, which the estimate leaves out: a job that is `stitching` is nearly done, so call again.
   - **Where not to guess.** `seconds_left` is null when there is nothing to work it out from: until one worker has done two frames, while the job is `stitching`, and when it has ended. Then give no time for the rest and do not work one out yourself. Say how long the job has run and how many frames are done.
   - **What the whole job takes and costs.** A job that renders in the cloud works out from its first three frames how long the whole job takes and what it costs: `estimated_seconds`, counted from the start of the job, and `estimated_cost` in US dollars. Both are null until those frames are done, and for a job that renders on the machine itself. Tell the user both as soon as they are there, and say "about". The job goes on by itself. Cancel it only if the user says it is too long or too much.
   - **A long job.** A long job is handed back to the user instead of holding the chat until it ends. When `seconds_left` is above 300, which is five minutes, stop following. Stop as well when no frame is done and `seconds_running` is above 120.
   - **When you stop.** If a frame is done, look at it first, as step 5 says. Then tell the user the job id, how far the job is, how long it has run, about how long the rest takes if `seconds_left` tells, that the job goes on without you, and that nothing will tell them when it ends: when they ask, you take one look.
   - **What it renders on.** `rendered_on` lists the devices that rendered each range of frames: the CPU, or a GPU with Metal, OptiX or CUDA. When an entry has a note, pass it on to the user: the frames rendered on another kind of device than the scene is set to. A scene set to a GPU that rendered on the CPU is slower.
   - **Blender stays free.** The user can go on working in the scene while the job renders, and so can you.

5. **Look at a frame.** As soon as `frames_done` is above 0, call `fetch_preview_frame` with the `job_id`. It returns the last frame rendered so far, and `frame` says which one that is. Pass `frame` to see another one. Compare the image with the scene as you saw it and with what the user asked for, and tell the user what it shows. If the job renders the wrong thing, cancel it instead of letting it finish. `bcloud preview <job id>` writes the frame to a JPEG file and prints the path as `image`: open that file to see the frame, and give the user the path.

6. **Fetch the video.** When `state` is `done`, call `fetch_video` with the `job_id`. Give the user the `link`, with the `duration` in seconds and the `size` in bytes.
   - **A link that starts with file://** is a file on the machine the tools run on. It keeps working, whatever `expires_at` says. Tell the user when that is not their machine.
   - **Any other link** works until `expires_at`. The video stays: call `fetch_video` again for a new link.

7. **Cancel the job.** Call `cancel_job` with the `job_id` when the user wants the job stopped, or when a frame shows that it renders the wrong thing. This is final: a cancelled job gets no video. The frames it rendered stay, and `fetch_preview_frame` still shows them. To render the video after all, submit the snapshot again: the new job starts at the first frame.

## When something goes wrong

An error says what is wrong. What to do about it:

| What happened | Do this |
| --- | --- |
| `state` is `failed` | `last_error` holds the reason. Tell the user. Nothing retries a job: when the cause is gone, submit the snapshot again |
| Blender or ffmpeg was not found, or Blender is another version than the snapshot | This is a setting of the machine the tools run on, and you cannot change it through the tools. Tell the user to set the variable the error names, `BLENDERCLOUD_BLENDER` or `BLENDERCLOUD_FFMPEG`, in the env block of the `blendercloud` server in the MCP configuration of their client, and to restart the client. When Blender runs on another machine, the variable is set on that machine instead. The path of the open Blender is bpy.app.binary_path, which the `blender` server can read. Afterwards, submit the snapshot again. In a shell, `bcloud submit <snapshot id> --blender <path> --ffmpeg <path>` sets them for one job. When the machine has no Blender at all, `bcloud blender install` in a shell on it downloads the Blender version `bcloud` is pinned to, and the tools then find it without a setting. It is a download of several hundred megabytes, so ask the user first. It helps only when the snapshot was saved with that version, because a snapshot renders with the version that saved it |
| The scene renders with EEVEE or Workbench, and Blender got nothing to draw with | The machine the tools run on lacks the graphics libraries those two engines draw with. Tell the user what the error says: the line that installs them, for a shell on that machine as root, or Cycles as the render engine, which needs none of them. Another engine changes how the frames look, so change it only when the user says so. Then save a new snapshot and submit that |
| The error is about Modal: no worker with the Blender of the snapshot, an app to deploy, a token | You cannot change these through the tools. Tell the user what the error says to do. `bcloud deploy` is a command for a shell on the machine the tools run on. A snapshot renders with the Blender version that saved it: when Modal has no worker with it, the user opens the scene in a version the error lists, and you save a new snapshot |
| The client gives up on `submit_render` before it answers | The first job in a Modal workspace puts the app that renders there, which can take a minute. Do not submit again at once: the call may still start its job, and you have no id for it. Tell the user so, and to run `bcloud deploy` once in a shell on the machine the tools run on, or run it yourself when you have that shell. Then submit again |
| `last_error` says the job reached its cost limit, or that its estimate is above it | A job that renders in the cloud is stopped when it has cost what one job may, and soon after its first three frames when the whole job would cost more than that. Tell the user, with how many frames are done. Raising the limit is the user's decision, never yours: it is `BLENDERCLOUD_MAX_COST`, in dollars, in the env block of the `blendercloud` server in the MCP configuration of their client, and in a shell `bcloud submit <snapshot id> --max-cost <dollars>` sets it for one job. A new job starts at the first frame |
| `last_error` says the worker for some frames never started | No worker in the cloud took a part of the job in time, and the job was stopped before it cost anything for that part. Tell the user, and submit the snapshot again once. When it happens again, do not go on submitting: tell the user what the error says. How long a part may wait is `BLENDERCLOUD_START_MINUTES`, in minutes, in the env block of the `blendercloud` server in the MCP configuration of their client |
| No Blender is listening | Blender is not open on the machine the tools run on, or it has no add-on that listens for the tools. On a machine where nobody can open Blender, start a workstation, as "A Blender on Modal" above says. Otherwise ask the user to open Blender. When Blender is open and the error stays, the add-on is missing. `bcloud setup` in a shell on that machine sets the machine up for `bcloud`, the add-on included, asks nothing, and ends with a line for each part that says whether it works. On a machine that is the user's, say so and ask first: it also registers the server with their AI clients, and it downloads Blender when the machine has none of the version `bcloud` is pinned to. A Blender that was open meanwhile has the add-on after its next start, so ask the user to quit Blender and open it again |
| No workstation of that name is running | The workstation has ended: it was stopped, or idle for 10 minutes, or 8 hours old. What was open in it is gone; snapshots stay. Call `start_workstation` again for a new one, pass the scene file again or build the scene again, and tell the user what was lost |
| Blender did not answer in time | Blender is busy. Call again |
| Modal did not answer in time | The call gave up instead of waiting for good. Do what the error says, which is mostly to call again. If it happens three times in a row, tell the user |
| There is no such snapshot or job | Check the id. If you do not have the right one, ask the user |
| A frame is not rendered yet, or the job has no video yet | Follow the job and try again later |
| The client gives up on a call to `job_status` before it answers | The client allows one call less time than you asked the call to wait. Call again with a smaller `wait_seconds`. The job is not touched by this |
