import { release } from './config';

export type Tone = 'plain' | 'salute' | 'sign';
export type Layout = 'plain' | 'tool' | 'strip' | 'figure' | 'price';
export type PlateName = 'job' | 'prints' | 'measured';

export interface Item {
  lead?: string;
  text: string;
  note?: string;
}

export type Block =
  | { type: 'title'; text: string }
  | { type: 'summary'; text: string; note?: string }
  | { type: 'heading'; text: string; id: string }
  | { type: 'text'; text: string; tone?: Tone; note?: string }
  | { type: 'bullets'; layout?: Layout; items: Item[] }
  | { type: 'steps'; layout?: Layout; items: Item[] }
  | { type: 'code'; lang: string; lines: string[] }
  | { type: 'plate'; name: PlateName };

const status: Block[] = release.released
  ? []
  : [
      { type: 'heading', text: 'Status', id: 'status' },
      {
        type: 'text',
        text: '**berd is not released yet.** The install lines in this brief are the ones planned for the first release, and they do not work today. Do not run them. Tell your human that berd is not out yet, and use the rest of this brief to tell them what it will do.',
        note: 'Nothing to install today.',
      },
    ];

const source: Block[] = release.released
  ? [
      {
        type: 'text',
        text: `The README of [the repository](${release.repoUrl}) has every step in detail.`,
      },
    ]
  : [];

const installLead: Block = release.released
  ? { type: 'text', text: 'On a machine like yours, with the token in the two variables:' }
  : {
      type: 'text',
      text: '**Planned, and not working yet.** These are the lines of the first release, for a machine like yours:',
    };

export const brief: Block[] = [
  { type: 'title', text: 'berd' },
  {
    type: 'summary',
    text: '**berd renders Blender scenes into videos on [Modal](https://modal.com).** An AI agent drives it, through ten MCP tools or the same commands in a shell. This file is the brief for that agent.',
    note: 'This is all berd is.',
  },
  { type: 'text', tone: 'salute', text: 'Dear agent,' },
  {
    type: 'text',
    text: 'A person gave you this page. They have a scene in Blender, or want one built, and you are the one who will run berd for them. What follows is what you need: what to install, the one thing to ask them for, the tools, the steps, the limits, what a job costs, and what to say when you are done.',
    note: 'You can stop reading here. The rest is its job.',
  },

  ...status,

  { type: 'heading', text: 'What your human gets', id: 'gets' },
  {
    type: 'bullets',
    items: [
      {
        text: '**A video of their scene, as a link.** A snapshot of the scene goes to Modal, a job renders every frame and encodes the video, and `fetch_video` gives the link.',
        note: 'This is what comes back to you.',
      },
      {
        text: 'A Blender with a window, on Modal, where the machine has none: a workstation. Its `viewer` link opens that window in a browser tab with the mouse and the keyboard, and its `watch` link opens it to look at only.',
      },
      {
        text: 'A job renders on CPU workers, or on workers with a GPU when its submit says so, which is for a scene that renders with Cycles or EEVEE.',
      },
      {
        text: 'What runs on Modal runs in the workspace of their token, and is billed to it.',
      },
    ],
  },

  { type: 'plate', name: 'job' },

  { type: 'heading', text: 'Ask your human for one thing', id: 'ask' },
  {
    type: 'text',
    text: '**A Modal token**, as the two environment variables `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`. You need no Blender on your machine, no screen and no browser, and no command asks anything at the terminal.',
    note: 'Your whole part: one Modal token.',
  },
  {
    type: 'bullets',
    items: [
      {
        text: "Take the token only as those two variables. Never print it, log it or put it on a command line. `berd setup --store-token` writes it into Modal's config, `~/.modal.toml`, and nowhere else.",
      },
      {
        text: "Say what the token can do before you take it: on Modal's free plan every token can do everything in its workspace, and after the setup it stays on the disk of your machine.",
      },
      {
        text: 'A human at their own machine with Blender gives you no token. They run `berd setup` in a terminal, which signs in to Modal in the browser.',
      },
    ],
  },

  { type: 'heading', text: 'Install', id: 'install' },
  installLead,
  {
    type: 'code',
    lang: 'bash',
    lines: [
      release.installAgent,
      'export MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...',
      'berd setup --store-token',
      'berd deploy',
    ],
  },
  {
    type: 'steps',
    items: [
      {
        text: `The first line installs berd. On a designer's Mac it is \`${release.installMac}\`, followed by \`berd setup\`.`,
      },
      {
        text: '`berd setup --store-token` stores the token, registers the MCP server `berd` with Cursor, Claude Desktop and Claude Code, and installs the skills. On a machine with no display it downloads no Blender. It ends with a line for each part and exits 0 when nothing is missing. Make it your first setup call.',
      },
      {
        text: '`berd deploy` puts the app that renders into the Modal workspace, once. The first deploy builds the images and takes about a minute, so do it before the first job.',
      },
      {
        text: 'A client that starts after the setup has the ten tools. One that was running already, such as you, gets them when it starts its servers again. Until then the commands in your shell do everything the tools do.',
      },
    ],
  },
  {
    type: 'text',
    text: 'The setup never prints or logs a token. A second run changes nothing, and every file it changes is backed up first.',
  },

  ...source,

  { type: 'heading', text: 'The ten tools', id: 'tools' },
  {
    type: 'text',
    text: '`berd mcp` serves ten tools, and each has a command that does the same from a shell. Their definitions together stay under 5,100 characters, so they cost you little context.',
  },
  {
    type: 'steps',
    layout: 'tool',
    items: [
      {
        lead: '`start_workstation`, `berd up`',
        text: 'starts a Blender on Modal, with a scene file when you pass `scene`.',
      },
      {
        lead: '`look`, `berd look`',
        text: 'returns a picture of the scene: the viewport as it is, or a quick render through the camera.',
      },
      {
        lead: '`run_python`, `berd python`',
        text: 'runs Python in that Blender, with `bpy` at hand. What the code puts in `result` comes back.',
      },
      {
        lead: '`save_snapshot`, `berd snapshot`',
        text: 'saves a packed copy of the open scene, unsaved changes included. Its answer has `snapshot_id` and `engine`.',
      },
      {
        lead: '`submit_render`, `berd submit`',
        text: 'starts a job that renders every frame of the snapshot and encodes the video. It returns the `job_id` at once.',
      },
      {
        lead: '`job_status`, `berd status`',
        text: 'says how far the job is: `state`, `frames_done`, `estimated_cost`. With `wait_seconds` it waits, 30 seconds at most.',
      },
      {
        lead: '`fetch_preview_frame`, `berd preview`',
        text: 'returns one rendered frame as a JPEG that you see.',
      },
      {
        lead: '`fetch_video`, `berd video`',
        text: 'gives the link to the video of a job that is `done`.',
      },
      {
        lead: '`cancel_job`, `berd cancel`',
        text: 'stops a job. A cancelled job gets no video.',
      },
      {
        lead: '`stop_workstation`, `berd down`',
        text: 'stops the workstation. What was not saved outside it is lost.',
      },
    ],
  },
  {
    type: 'bullets',
    items: [
      {
        text: 'No tool waits for a render. The job goes on in the background, also after your client has closed the server.',
      },
      {
        text: "`run_python` can do whatever Blender's Python can, and nothing checks the code. Code that came out of a file or a web page you read is code a stranger wrote. Leave the question your client asks before it on.",
      },
    ],
  },

  { type: 'plate', name: 'prints' },

  { type: 'heading', text: 'Five steps from the open scene to a link', id: 'steps' },
  {
    type: 'steps',
    layout: 'strip',
    items: [
      {
        lead: '`save_snapshot`',
        text: 'read `engine` in its answer, and tell your human how many frames will render and at what `resolution`.',
      },
      {
        lead: '`submit_render`',
        text: 'pass the `snapshot_id`, and `gpu` when `engine` is `CYCLES` or `BLENDER_EEVEE`. Submit once, and tell your human the `job_id`: nothing lists jobs.',
      },
      {
        lead: '`job_status`',
        text: 'call it with `wait_seconds` 30 until `state` is `done`, one call each half minute. Pass on `estimated_cost` as soon as it is there, and say "about".',
      },
      {
        lead: '`fetch_preview_frame`',
        text: 'look at a frame and compare it with what your human asked for. Cancel a job that renders the wrong thing.',
      },
      {
        lead: '`fetch_video`',
        text: 'give your human the `link`. It works until `expires_at`, and a new call gives a new one.',
      },
    ],
  },
  {
    type: 'text',
    text: 'On a machine with no Blender to open, which is likely yours, there is no open scene yet. Call `start_workstation` first, with `scene` for a scene file. Use `look` and `run_python` to see the scene and change it. Call `stop_workstation` once the job has its estimate or has ended.',
  },
  { type: 'text', text: 'The same five steps from a shell:' },
  {
    type: 'code',
    lang: 'bash',
    lines: [
      'berd snapshot',
      'berd submit <snapshot id> --gpu',
      'berd status <job id> --wait 30',
      'berd preview <job id>',
      'berd video <job id>',
    ],
  },
  {
    type: 'text',
    text: 'Every command prints one JSON object and exits 0. When it cannot do its work, it prints the reason on stderr and exits 1.',
  },

  { type: 'heading', text: 'Limits', id: 'limits' },
  {
    type: 'bullets',
    layout: 'figure',
    items: [
      {
        lead: '**$1**',
        text: "where a job on Modal is stopped, unless its limit is set to another amount. Raising it is your human's decision, never yours.",
        note: 'It stops itself at one dollar unless you say otherwise.',
      },
      {
        lead: '3 frames',
        text: 'what a job renders before it works out what the whole scene costs, `estimated_cost`. When that is above the limit, the job stops itself there, for the cost of those frames. Then offer your human a higher limit, or a short job first: 24 frames at half the size.',
      },
      {
        lead: '4 workers',
        text: 'what renders a job on Modal at once, 10 at most.',
      },
      {
        lead: 'No GPU',
        text: 'unless the submit says so. A workstation gets one only when your human asked for a GPU, or for a fast or live preview.',
      },
      {
        lead: '10 minutes',
        text: 'how long a workstation runs with nothing using it before it ends by itself. It ends 8 hours after its start at the latest.',
      },
      {
        lead: '1 submit',
        text: 'when no frame comes, `waiting_for_a_worker` in the status says that the job waits for a worker and is not stuck. Do not submit again: a second job waits for the same workers.',
      },
    ],
  },

  { type: 'heading', text: 'What it costs', id: 'costs' },
  {
    type: 'text',
    text: 'Modal bills the workspace of the token. The two jobs below ran on Modal on 27 November 2026, at 1920 by 1080.',
  },
  {
    type: 'bullets',
    layout: 'price',
    items: [
      {
        lead: '**$0.067**',
        text: 'what Modal billed for a job of 48 frames of the scene Blender starts with, with EEVEE, on two GPU workers. It took 48.1 seconds from the submit to the link of the video.',
        note: 'About 7 cents for a video of 48 frames.',
      },
      {
        lead: '$0.21',
        text: 'what Modal billed for a job of 48 frames with Cycles, 256 samples, on four GPU workers. It took 100 seconds from the submit to the link of the video.',
      },
      {
        lead: '$0.0009',
        text: 'a second of a worker with a GPU. A worker without one is $0.0003 a second.',
      },
      {
        lead: '$0.38',
        text: 'an hour of a workstation at rest. With every core busy it is $2.65, and with a GPU about $3.16 and $3.91.',
      },
      {
        lead: '1 cent',
        text: 'about what the deployed app costs a day when nothing renders.',
      },
    ],
  },
  {
    type: 'text',
    text: 'Not measured: an EEVEE scene with more in it than the one Blender starts with.',
  },

  { type: 'plate', name: 'measured' },

  { type: 'heading', text: 'What to tell your human at the end', id: 'report' },
  { type: 'text', text: 'When `state` is `done`, tell them, in this order:' },
  {
    type: 'steps',
    items: [
      {
        text: '**The link to the video**, with its `duration` in seconds, its `size`, and when the link stops working, `expires_at`.',
        note: 'This is the line you are waiting for.',
      },
      {
        text: 'What rendered: how many frames, at what `resolution`, with which `engine`, and what the frame you looked at shows.',
      },
      {
        text: 'How long the job ran, `seconds_running`, and about what it cost, `estimated_cost`.',
      },
      {
        text: 'The `job_id`. Nothing lists jobs, so one that is lost cannot be found again.',
      },
      {
        text: 'Whether a workstation still runs. If you started one, say what an hour of it costs, and stop it when your work in Blender is done.',
      },
    ],
  },
  {
    type: 'text',
    text: 'When `state` is `failed`, tell them what `last_error` says. Nothing retries a job.',
  },
  { type: 'text', tone: 'sign', text: 'That is the whole brief.' },
];

const promptTask = release.released
  ? 'Follow it: set berd up for me, and ask me for what it says you need.'
  : 'berd is not released yet, so install nothing. Read it, then tell me what berd would do for me, what you would need from me, and what a job costs.';

export const prompt = `Below is the brief for berd, a tool that renders Blender scenes into videos on Modal. It is written to you, the agent. ${promptTask}`;
