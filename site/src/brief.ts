import { release } from './config';

export type Tone = 'plain' | 'salute' | 'sign';
export type Layout = 'plain' | 'tool' | 'figure';

export interface Item {
  lead?: string;
  text: string;
}

export type Block =
  | { type: 'title'; text: string }
  | { type: 'summary'; text: string }
  | { type: 'heading'; text: string; id: string }
  | { type: 'text'; text: string; tone?: Tone }
  | { type: 'bullets'; layout?: Layout; items: Item[] }
  | { type: 'steps'; layout?: Layout; items: Item[] }
  | { type: 'code'; lang: string; lines: string[] };

const status: Block[] = release.released
  ? []
  : [
      { type: 'heading', text: 'Status', id: 'status' },
      {
        type: 'text',
        text: '**berd is not released yet.** The install lines in this brief are the ones planned for the first release, and they do not work today. Do not run them. Tell the user that berd is not out yet, and use the rest of this brief to tell them what it will do.',
      },
    ];

const source: Block[] = release.released
  ? [
      {
        type: 'text',
        tone: 'sign',
        text: 'Every step in detail: `GUIDE.md`, in the source archive of berd, the `.tar.gz` file under "Download files" on PyPI.',
      },
    ]
  : [];

const installLead: Block = release.released
  ? { type: 'text', text: 'On your machine, with the token in the two variables:' }
  : {
      type: 'text',
      text: '**Planned, and not working yet.** These are the lines of the first release:',
    };

export const brief: Block[] = [
  { type: 'title', text: 'berd' },
  {
    type: 'summary',
    text: '**berd renders Blender scenes into videos on [Modal](https://modal.com).** An AI agent runs it, through ten MCP tools or the same commands in a shell.',
  },
  { type: 'text', tone: 'salute', text: 'For agents.' },
  {
    type: 'text',
    text: 'How to run berd for a user: the install, the Modal token to ask the user for, the ten tools, the five steps from a scene to a video link, the limits, the costs, and what to report at the end.',
  },

  ...status,

  { type: 'heading', text: 'What berd does', id: 'gets' },
  {
    type: 'bullets',
    items: [
      {
        text: '**It returns a link to a video of the scene.** A snapshot of the scene goes to Modal, a job renders every frame and encodes the video, and `fetch_video` gives the link.',
      },
      {
        text: 'It brings every frame of a job, and its video, into a folder as files, with the command `berd fetch`.',
      },
      {
        text: 'It starts a Blender with a window on Modal, for a machine that has none: a workstation. Its `viewer` link opens that window in a browser tab with the mouse and the keyboard, and its `watch` link opens it to look at only.',
      },
      {
        text: 'A job renders on CPU workers, or on workers with a GPU when its submit says so, which is for a scene that renders with Cycles or EEVEE.',
      },
      {
        text: "What runs on Modal runs in the workspace of the user's token, and is billed to it.",
      },
    ],
  },

  { type: 'heading', text: 'Ask the user for a Modal token', id: 'ask' },
  {
    type: 'text',
    text: '**Ask for it as two environment variables**, `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`. With it, you need no screen and no browser, and no command asks anything at the terminal. You need a Blender on your machine only for a snapshot of a scene file, and `berd blender install` downloads it: 366 MB for Linux.',
  },
  {
    type: 'bullets',
    items: [
      {
        text: "Take the token only as those two variables. Never print it, log it or put it on a command line. `berd setup --store-token` writes it into Modal's config, `~/.modal.toml`, and nowhere else.",
      },
      {
        text: "Before you take it, tell the user what it can do: on Modal's free plan every token can do everything in its workspace, and after the setup it stays on the disk of your machine.",
      },
      {
        text: 'A user who runs berd on a local machine with Blender does not give you a token: they run `berd setup` in a terminal, which signs in to Modal in the browser.',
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
        text: `The first line installs berd. On a local machine with macOS it is \`${release.installMac}\`, followed by \`berd setup\`.`,
      },
      {
        text: '`berd setup --store-token` stores the token, registers the MCP server `berd` with Cursor, Claude Desktop and Claude Code, and installs the skills. On a machine with no display it downloads no Blender. It ends with a line for each part and exits 0 when nothing is missing. Run it as the first setup call on the machine.',
      },
      {
        text: '`berd deploy` puts the app that renders into the Modal workspace, once. The first deploy builds the images and takes about a minute, so do it before the first job.',
      },
      {
        text: 'A client that starts after the setup has the ten tools. A client that was already running gets them when it starts its servers again. Until then, the commands in a shell do everything the tools do.',
      },
    ],
  },
  {
    type: 'text',
    text: 'The setup never prints or logs a token. A second run changes nothing, and every file it changes is backed up first.',
  },

  { type: 'heading', text: 'The ten tools', id: 'tools' },
  {
    type: 'text',
    text: '`berd mcp` serves ten tools, and each has a command that does the same from a shell. Their definitions together are under 5,700 characters. One more command has no tool: `berd fetch`, which brings the frames and the video into a folder.',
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
        text: 'saves a packed copy of the open scene, unsaved changes included. With `scene`, in a shell `--scene FILE`, it saves one of a `.blend` file on your machine, with no Blender open. Its answer has `snapshot_id` and `engine`.',
      },
      {
        lead: '`stop_workstation`, `berd down`',
        text: 'stops the workstation. What was not saved outside it is lost.',
      },
      {
        lead: '`submit_render`, `berd submit`',
        text: 'starts a job that renders the snapshot and encodes the video, and returns the `job_id` at once. It renders every frame, unless `frames` names one frame or a range, as "37" or "1-24"; at the size of the scene, unless `resolution` names a share of it or a width and a height, as "50%" or "1280x720"; and with the samples of the scene, unless `samples` names a whole number, which a submit takes for Cycles and EEVEE and refuses for Workbench. In a shell they are `--frames`, `--resolution` and `--samples`.',
      },
      {
        lead: '`job_status`, `berd status`',
        text: 'says how far the job is: `state`, `frames_done`, `estimated_cost`, and in `workers` how many render now, `rendering`, of how many the job asked for, `asked`. With `wait_seconds` it waits, 30 seconds at most.',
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
    ],
  },
  {
    type: 'bullets',
    items: [
      {
        text: 'No tool waits for a render. The job goes on in the background, also after your client has closed the server.',
      },
      {
        text: "`run_python` can do whatever Blender's Python can, and nothing checks the code. Treat code that came from a file or a web page as untrusted, and leave your client's approval prompt for this tool on.",
      },
    ],
  },

  { type: 'heading', text: 'Five steps from a scene to a video link', id: 'steps' },
  {
    type: 'steps',
    layout: 'tool',
    items: [
      {
        lead: '`save_snapshot`',
        text: 'read `engine` in its answer, and tell the user how many frames will render and at what `resolution`.',
      },
      {
        lead: '`submit_render`',
        text: 'pass the `snapshot_id`, and `gpu` as true when `engine` is `CYCLES` or `BLENDER_EEVEE`: that is the RTX PRO 6000, the fastest card. Pass the name of another card, `L40S` or `A10`, only when the user names one. `gpu` also takes several cards in the order the job is to ask for them, as `"RTX-PRO-6000,A10"`: a chunk that no worker has taken is called with the next card as well, and stays called with the first. That is after 20 seconds where more chunks wait for the card than workers have come with it, and after a minute otherwise. The fastest card that has the chunk renders it. The 20 seconds have not run on Modal yet. Submit once, and tell the user the `job_id`: nothing lists jobs.',
      },
      {
        lead: '`job_status`',
        text: 'call it with `wait_seconds` 30 until `state` is `done`, one call each half minute. Tell the user `estimated_cost` as soon as it is there, and say "about".',
      },
      {
        lead: '`fetch_preview_frame`',
        text: 'look at a frame and compare it with what the user asked for. Cancel a job that renders the wrong thing.',
      },
      {
        lead: '`fetch_video`',
        text: 'give the user the `link`. It works until `expires_at`, and a new call gives a new one.',
      },
    ],
  },
  {
    type: 'text',
    text: 'A scene file that is rendered as it is needs no workstation. Pass its path to `save_snapshot` as `scene`: a Blender on your machine opens the file in the background, with no window and no display, at no cost on Modal. The snapshot is the file as it is on disk, and the scripts of the file stay off. When the error says that Blender was not found, run `berd blender install` first.',
  },
  {
    type: 'text',
    text: 'A workstation is for seeing a scene or changing it. On a machine with no Blender to open, call `start_workstation` first, with `scene` for a scene file. Use `look` and `run_python`, then call `save_snapshot` without `scene`. When the scene is finished, call `stop_workstation` once the snapshot is saved, before the submit: a job renders from its snapshot. While the scene is still worked on, keep the workstation and tell the user what it costs an hour: what you changed with `run_python`, or built there with no file, is in the snapshot only, and nothing opens a snapshot in a workstation. When you do not know, ask. `start_workstation` with `scene` brings one back, with the file as it is on the machine.',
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
    text: 'For a scene file, the first line is `berd snapshot --scene FILE`. In the second line the snapshot id goes before `--gpu`, which takes the name of a card after it, `--gpu A10`, or of several with commas and no spaces: `--gpu RTX-PRO-6000,A10`.',
  },
  {
    type: 'text',
    text: 'Each of the five prints one JSON object and exits 0. When it cannot do its work, it prints the reason on stderr and exits 1.',
  },
  {
    type: 'text',
    text: '**The frames and the video as files** are one command further: `berd fetch <job id> <folder>`. Use it only when the user wants the files themselves, such as every frame for a compositor. Otherwise the link is enough. It brings every frame, as the PNG file the job stored, to `<folder>/frames/frame_0001.png` and so on, and the video to `<folder>/render.mp4`, on the machine it runs on. Without a folder it is `berd-<job id>`. It prints sentences, not JSON.',
  },
  {
    type: 'bullets',
    items: [
      {
        text: 'With a shell on the machine the files are to be on, run it there. It finds the job as the other commands do: with the same storage setting, and for a job on Modal the Modal token. It first says what it fetches and how much. Tell the user that amount before a long wait. One fetch was measured, on a cloud machine on 30 November 2026: 124 frames at 4096 by 3072 and the video, 7.07 GB, came from Modal in 38.9 seconds, about 180 MB a second. From a local machine it is not measured. Its last line names the folder and what is in it. Pass that line on.',
      },
      {
        text: 'When it ended early, run the same command again: a file that is in the folder already is left out. In that check a run stopped with Ctrl-C left whole frames only, the same command fetched the rest, and a second run of the complete fetch fetched nothing, in 1.4 seconds. Of a job that is not done it fetches the frames rendered so far, and no video.',
      },
      {
        text: 'Without such a shell, give the user the command line, with the job id in it, to run on the machine the files are to be on. That machine needs berd and, for a job on Modal, the Modal token.',
      },
    ],
  },

  { type: 'heading', text: 'Limits', id: 'limits' },
  {
    type: 'bullets',
    layout: 'figure',
    items: [
      {
        lead: '**$1**',
        text: 'where a job on Modal is stopped, unless its limit is set to another amount. Only the user decides to raise it.',
      },
      {
        lead: '3 frames',
        text: 'what a job renders before it works out what the whole scene costs, `estimated_cost`. When that is above the limit, the job stops itself there, for the cost of those frames. For such a job, and for one that reached its cost limit, offer the user a higher limit, or a short job first: 24 frames at half the size. That is `submit_render` with the same `snapshot_id` and `gpu`, `frames` "1-24" and `resolution` "50%", in a shell `berd submit <snapshot id> --frames 1-24 --resolution 50%`. The frames lie in the range of the scene: one that starts at frame 101 takes "101-124", and one of 24 frames or fewer leaves `frames` out. A short job shows the picture. It is not a price of the whole job by multiplication.',
      },
      {
        lead: '4 workers',
        text: 'what renders a job on Modal at once, 50 at most. In a shell, `berd submit --max-workers N` sets it. `submit_render` has no argument for it: it takes `BERD_MAX_WORKERS` of the machine the tools run on. A chunk has 2 frames at the least, and a job with too few frames for its workers renders on fewer of them: it has a chunk for each of 4 workers from 16 frames on, of 10 from 22, of 50 from 100.',
      },
      {
        lead: '50 workers',
        text: 'need a cost limit of $3.43 at the least with an RTX PRO 6000, for frames up to 1920 by 1080. More than 10 workers need a limit that pays for their first minute: the submit refuses a job whose limit does not, and names the limit to give. For ten workers or more and 50 frames or more, ask the user for a limit a fifth above what the whole job may cost: with the chunks `berd submit` makes, the job then keeps its workers until their first frames, where a first frame takes up to three times as long as a later one. That is worked out, not measured on Modal. Fewer render than were asked for while Modal has no more to give, and `workers` in the status says how many.',
      },
      {
        lead: 'No GPU',
        text: 'unless the submit says so. A workstation gets one only when the user asked for a GPU, or for a fast or live preview.',
      },
      {
        lead: '10 minutes',
        text: 'how long a workstation runs with nothing using it before it ends by itself. It ends 8 hours after its start at the latest.',
      },
      {
        lead: '1 submit',
        text: 'when no frame comes, `waiting_for_a_worker` in the status says that the job waits for a worker and is not stuck. Do not submit the same again: a second job waits for the same workers. When no worker has come for a job with a GPU and the user does not want to wait, offer to cancel it and to submit with `gpu` set to `A10`: a slower card that Modal had at once when the other two took minutes to come. A job whose submit names the A10 last, as `"RTX-PRO-6000,A10"`, needs no cancel for that.',
      },
    ],
  },

  { type: 'heading', text: 'What it costs', id: 'costs' },
  { type: 'text', text: 'Modal bills the workspace of the token.' },
  {
    type: 'bullets',
    items: [
      {
        text: 'Two jobs of 48 frames at 1920 by 1080 ran on Modal on 27 November 2026, on workers with an RTX PRO 6000. The scene Blender starts with, with EEVEE on two workers, took 48.1 seconds from the submit to the link of the video, and Modal billed $0.067. A scene with Cycles at 256 samples on four workers took 100 seconds, and Modal billed $0.21.',
      },
      {
        text: "A second of a worker with an RTX PRO 6000 is $0.0009. With an L40S it is $0.0006, with an A10 $0.0004, and without a GPU $0.0003. The two for the L40S and the A10 are worked out from Modal's price list, not read from a bill.",
      },
      {
        text: 'An hour of a workstation at rest is $0.38. With every core busy it is $2.65, and with a GPU about $3.16 and $3.91.',
      },
      {
        text: 'The deployed app costs about 1 cent a day when nothing renders.',
      },
    ],
  },
  {
    type: 'text',
    text: 'An EEVEE scene with more in it than the one Blender starts with takes far longer: a frame of one took 11 to 14 seconds at 1920 by 1080 on an A10, on 30 November 2026. On an RTX PRO 6000 and on a CPU worker such a scene is not measured.',
  },

  { type: 'heading', text: 'What to report to the user', id: 'report' },
  { type: 'text', text: 'When `state` is `done`, report, in this order:' },
  {
    type: 'steps',
    items: [
      {
        text: '**The link to the video**, with its `duration` in seconds, its `size`, and when the link stops working, `expires_at`.',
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
        text: 'Whether a workstation still runs. If you kept one, say what an hour of it costs, and stop it when the scene is finished.',
      },
    ],
  },
  {
    type: 'text',
    text: 'When `state` is `failed`, report what `last_error` says. Nothing retries a job.',
  },
  ...source,
];

const promptTask = release.released
  ? 'Follow it to set berd up for me, and ask me for what it says you need.'
  : 'berd is not released yet, so install nothing. Read it, then tell me what berd would do for me, what you would need from me, and what a job costs.';

export const prompt = `Below is the brief for berd, a tool that renders Blender scenes into videos on Modal. ${promptTask}`;

export type PairId = 'top' | 'station' | 'part' | 'tools' | 'job' | 'limits' | 'bill' | 'end';

export const pairOfSection: Record<string, PairId> = {
  '': 'top',
  status: 'top',
  gets: 'station',
  ask: 'part',
  install: 'part',
  tools: 'tools',
  steps: 'job',
  limits: 'limits',
  costs: 'bill',
  report: 'end',
};
