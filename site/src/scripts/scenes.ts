import { gpuJob, ids, longJob, workstation } from '../data/runs';
import { add, event, field, say, scroll, source, tool } from './chat';
import * as dock from './dock';
import { h, need, rich } from './dom';
import { pause, span, tween } from './replay';
import * as stage from './stage';

let installBlock: HTMLElement | null = null;

function stamp(seconds: number): string {
  return `+${seconds.toFixed(1)} s`;
}

function receipt(): HTMLElement {
  const row = (label: string, value: string, total = false) =>
    h(
      'p',
      { class: total ? 'receipt__row receipt__row--total' : 'receipt__row' },
      h('span', {}, label),
      h('span', {}, value),
    );
  return h(
    'article',
    { class: 'receipt', 'aria-label': 'The bill of the job' },
    h('p', { class: 'receipt__brand' }, 'berd'),
    h('p', { class: 'receipt__sub' }, `job ${ids.job} · ${gpuJob.date}`),
    h('hr'),
    row(`${gpuJob.frames} frames, ${gpuJob.width} × ${gpuJob.height}`, 'EEVEE'),
    row(`${gpuJob.workers} GPU workers`, gpuJob.gpuName),
    row('Submit to the video link', `${gpuJob.link} s`),
    row('GPU time billed', `${gpuJob.gpuSeconds} s`),
    h('hr'),
    row('The job’s own estimate', `$${gpuJob.estimatedCost}`),
    row('Cost limit of the job', `$${gpuJob.maxCost}`),
    row('Billed by Modal', `$${gpuJob.billed}`, true),
    h('hr'),
    h(
      'p',
      { class: 'receipt__note' },
      'A replay of a measured job. Nothing is billed to you here.',
    ),
  );
}

function spread(parent: HTMLElement, text: string, from = 0): number {
  let index = from;
  for (const piece of text.split(' ')) {
    const strong = piece.startsWith('*');
    const word = h('span', { class: 'word', style: `--i: ${index}` }, piece.replaceAll('*', ''));
    parent.append(strong ? h('b', {}, word) : word, ' ');
    index += 1;
  }
  return index;
}

export async function intro(): Promise<void> {
  const title = h('h1', { class: 'hello__title' });
  spread(title, 'This is berd,');
  const accent = h('em');
  spread(accent, 'in use.', 3);
  title.append(accent);
  const text = h('p', { class: 'hello__text' });
  spread(
    text,
    'A scene is open beside me, and I am the agent that works on it. Tell me what to do. What you will see is *a *replay *of *measured *runs: nothing is called from this page and nothing costs.',
  );
  add(h('div', { class: 'hello' }, title, text));
  await pause(1300);
}

export async function install(asked: boolean): Promise<void> {
  if (!installBlock) {
    const template = need<HTMLTemplateElement>('[data-install-template]');
    const card = template.content.firstElementChild?.cloneNode(true) as HTMLElement;
    const released = card.dataset['released'] === 'true';
    const start = asked ? 'On' : released ? 'Next:' : 'Next would be';
    const lead = released
      ? `${start} your own machine. One line installs berd, and \`berd setup\` does the rest.`
      : `${start} your own machine. berd is not released yet: these lines are the plan, and they do not work today.`;
    installBlock = h(
      'div',
      { class: 'next' },
      h('p', { class: 'msg msg--agent' }, ...rich(lead)),
      card,
    );
  }
  if (asked) {
    installBlock.toggleAttribute('data-asked', true);
  }
  add(installBlock);
  await pause(500);
}

export async function render(): Promise<void> {
  stage.enable('frame', false);
  stage.enable('video', false);
  stage.show('scene');
  dock.show('job');
  dock.job.reset();

  await say(
    'This scene renders with EEVEE, so its job gets workers with a GPU. First a snapshot: a packed copy of the open scene, unsaved changes included.',
  );
  stage.scan(true);
  const snapshot = tool('berd snapshot', 'save_snapshot');
  await snapshot.run(gpuJob.snapshotSeconds);
  stage.scan(false);
  snapshot.finish('2.2 to 2.5 s');
  snapshot.lines(
    [
      ['snapshot_id', `"${ids.snapshot}"`],
      ['engine', `"${gpuJob.engine}"`],
      ['frame_rate', String(gpuJob.frameRate)],
    ],
    'and its size, sha256, frame range, resolution and findings',
  );
  snapshot.source('measured', 'On a Mac on 26 Nov 2026, with another scene. The ids are examples.');

  await say(
    'Now the job, with your 15 cents as its limit. Two GPU workers: a scene this light wants few.',
  );
  const submit = tool(
    `berd submit ${ids.snapshot} --gpu --max-workers ${gpuJob.workers} --max-cost ${gpuJob.maxCost}`,
    'submit_render',
  );
  await submit.run(gpuJob.submitAnswers, (elapsed) => {
    dock.job.update(elapsed);
  });
  submit.finish(`${gpuJob.submitAnswers} s`);
  submit.lines([
    ['job_id', `"${ids.job}"`],
    ['frame_start', '1'],
    ['frame_end', String(gpuJob.frames)],
    ['max_workers', String(gpuJob.workers)],
    ['max_cost', String(gpuJob.maxCost)],
    ['gpu', `"${gpuJob.gpu}"`],
  ]);
  submit.source('measured', `${gpuJob.date}, on Modal: the submit answered after 3.7 s.`);

  const status = tool(`berd status ${ids.job} --wait 10`, 'job_status');
  const state = field('state', '"rendering"');
  const done = field('frames_done', '0');
  const running = field('seconds_running', gpuJob.submitAnswers.toFixed(1));
  const estimate = field('estimated_cost', 'null');
  status.body.append(state.row, done.row, running.row, estimate.row);
  const events = h('div', { class: 'events' });
  status.body.after(events);
  status.source(
    'measured',
    `${gpuJob.date}, on Modal. The stamped steps are the job’s own; what has no stamp is worked out.`,
  );

  const steps: { at: number; show(): void }[] = [
    {
      at: gpuJob.processRuns,
      show: () => events.append(event(stamp(gpuJob.processRuns), 'The job process runs on Modal.')),
    },
    {
      at: gpuJob.firstChunks,
      show: () =>
        events.append(
          event(stamp(gpuJob.firstChunks), 'Both GPU workers have their first chunk of 8 frames.'),
        ),
    },
    {
      at: gpuJob.firstFrame,
      show: () => {
        events.append(
          event(
            stamp(gpuJob.firstFrame),
            'The first frame is stored. A new worker took 11.2 and 12.4 s for it: Blender starts there.',
          ),
        );
        stage.enable('frame');
        stage.show('frame');
      },
    },
    {
      at: gpuJob.estimateAt,
      show: () => {
        estimate.set(String(gpuJob.estimatedCost));
        events.append(
          event(
            'est.',
            `After three frames the job works out its whole cost: $${gpuJob.estimatedCost}, under the limit.`,
            'worked',
          ),
        );
      },
    },
    {
      at: 28,
      show: () =>
        events.append(
          event(
            'pace',
            'A worker that has rendered has the first frame of a later chunk in 2.4 to 2.9 s.',
            'worked',
          ),
        ),
    },
    {
      at: gpuJob.allStored,
      show: () => {
        state.set('"stitching"');
        events.append(event(stamp(gpuJob.allStored), 'All 48 frames are stored.'));
      },
    },
    {
      at: gpuJob.videoStored,
      show: () => {
        state.set('"done"');
        events.append(
          event(stamp(gpuJob.videoStored), 'The video is stored, 2.8 s after the last frame.'),
        );
      },
    },
  ];
  let next = 0;
  await span(gpuJob.videoStored - gpuJob.submitAnswers, (elapsed) => {
    const at = gpuJob.submitAnswers + elapsed;
    const { newest, stored } = dock.job.update(at);
    status.time(stamp(at));
    running.set(at.toFixed(1));
    done.set(String(stored));
    while (next < steps.length && (steps[next]?.at ?? Infinity) <= at) {
      steps[next]?.show();
      next += 1;
      scroll();
    }
    if (newest !== null) {
      stage.frame(
        newest,
        `Frame ${newest}, the last one stored. The picture is from the job’s video.`,
      );
    }
  });
  status.finish(stamp(gpuJob.videoStored));
  stage.enable('video');

  const video = tool(`berd video ${ids.job}`, 'fetch_video');
  await span(gpuJob.link - gpuJob.videoStored, (elapsed) => {
    const at = gpuJob.videoStored + elapsed;
    dock.job.update(at);
    video.time(stamp(at));
  });
  video.finish(stamp(gpuJob.link));
  video.lines(
    [
      ['link', `"https://…/jobs/${ids.job}/video/render.mp4"`],
      ['duration', '2.0'],
    ],
    'and its size and expires_at: the link stays valid for 60 minutes',
  );
  video.source('measured', `The link was there ${gpuJob.link} s after the submit.`);
  stage.show('video');
  stage.flash();
  dock.job.bill();

  await say(
    `Done: ${gpuJob.link} s from the submit to the link, and the video plays in the viewport. The frames under it are the job’s own.`,
  );
  add(receipt());
  await pause(900);
  await say(
    `The job had estimated $${gpuJob.estimatedCost} for itself. Modal billed $${gpuJob.billed}: the estimate takes every later chunk to start as slowly as the first.`,
  );
}

export async function preview(): Promise<void> {
  const card = tool(`berd preview ${ids.job} --frame 30`, 'fetch_preview_frame');
  await pause(500);
  card.finish('not timed');
  card.lines([
    ['frame', '30'],
    ['image', `"…/berd-previews/${ids.job}_frame_0030.jpg"`],
    ['width', '1024'],
    ['height', '576'],
  ]);
  card.source('staged', 'This call was not timed on Modal. The picture is frame 30 of the job.');
  stage.enable('frame');
  stage.hold(30);
  await say(
    'Frame 30, scaled down to 1024 pixels on its longer side. Called as a tool, the picture comes back as an image that I see myself.',
  );
}

export async function long(): Promise<void> {
  stage.show('scene');
  dock.show('long');
  dock.long.reset();

  await say(
    `Take the scene Blender starts with, as it is: ${longJob.frames} frames at 1920 by 1080, with EEVEE. One CPU worker, no GPU, and a limit of 50 cents.`,
  );
  await say('A long scene is submitted whole. It need not be made short to be safe.');
  const submit = tool(
    `berd submit ${ids.longSnapshot} --max-workers 1 --max-cost ${longJob.maxCost.toFixed(2)}`,
    'submit_render',
  );
  await submit.run(longJob.submitAnswers);
  submit.finish(`${longJob.submitAnswers} s`);
  submit.lines([
    ['job_id', `"${ids.longJob}"`],
    ['frame_start', '1'],
    ['frame_end', String(longJob.frames)],
    ['max_workers', '1'],
    ['max_cost', String(longJob.maxCost)],
    ['gpu', 'null'],
  ]);
  submit.source('measured', 'A submit with one worker and a limit took 3.2 s on 29 Nov 2026.');

  const status = tool(`berd status ${ids.longJob} --wait 30`, 'job_status');
  const state = field('state', '"rendering"');
  const done = field('frames_done', '0');
  const estimate = field('estimated_cost', 'null');
  status.body.append(state.row, done.row, estimate.row);
  status.time('rendering');
  dock.long.starting();
  await pause(900);
  await span(longJob.secondsAFrame * longJob.testFrames, (elapsed) => {
    done.set(String(dock.long.render(elapsed)));
    status.time(`${elapsed.toFixed(1)} s`);
  });
  await tween(1100, (progress) => {
    dock.long.estimate(1 - (1 - progress) ** 3);
  });
  estimate.set(String(longJob.estimatedCost));
  await pause(350);
  dock.long.stop();
  state.set('"failed"');
  status.finish('stopped', true);
  status.body.append(
    h(
      'p',
      { class: 'json__error' },
      h('span', { class: 'json__key' }, '"last_error"'),
      h('span', { class: 'json__colon' }, ': '),
      `"The first 3 frames took ${longJob.secondsAFrame} seconds each. At that rate the whole job costs about $${longJob.estimatedCost}, which is above its cost limit of $${longJob.maxCost.toFixed(2)}, so the job was stopped."`,
    ),
  );
  status.source(
    'staged',
    `Staged with measured figures. ${longJob.secondsAFrame} s a frame and the estimate of $${longJob.estimatedCost}, ${longJob.estimatedMinutes} minutes of a worker, are of ${longJob.date} on Modal. The limit of 50 cents is this page’s, and so the sentence is too.`,
  );
  await say(
    'It stopped itself after three frames, for the cost of those frames. With the default limit of $1 this job would have gone on.',
  );
  await say(
    'Two ways on. A higher limit, which is your decision. Or a short job first: 24 frames at half the size, to see what the whole scene takes.',
  );
}

export async function station(): Promise<void> {
  await say(
    `A workstation is a Blender with a window that runs on Modal, for a machine with no Blender or no screen: an agent’s cloud machine, say. It costs $${workstation.dollarsPerHour} an hour at rest and $${workstation.dollarsPerHourBusy} with every core busy.`,
  );
  stage.enable('station');
  stage.still('up', 'A picture of that window from 27 Nov 2026, right after its start.');
  stage.boot(true);
  stage.show('station');
  dock.show('station');
  dock.station.starting();
  const up = tool('berd up', 'start_workstation');
  await up.run(workstation.upSeconds);
  up.finish(`${workstation.upSeconds} s`);
  stage.boot(false);
  dock.station.running();
  up.lines(
    [
      ['workstation', `"${ids.workstation}"`],
      ['state', '"running"'],
      ['viewer', '"https://…"'],
      ['watch', '"https://…"'],
      ['idle_minutes', String(workstation.idleMinutes)],
      ['dollars_per_hour', String(workstation.dollarsPerHour)],
      ['stop', `"berd down --name ${ids.workstation}"`],
    ],
    'and when it ends at the latest, what draws its window and what it renders on',
  );
  up.source(
    'measured',
    `On 29 Nov 2026, on Modal, \`berd up\` answered after ${workstation.upSeconds} s. The links are not shown.`,
  );
  await say(
    'It runs, and that is its window. The `viewer` link opens it with mouse and keyboard, the `watch` link only shows it. Whoever has the whole link can open it, and nobody else.',
  );
}

export async function change(): Promise<void> {
  stage.show('station');
  const python = tool('berd python change.py', 'run_python');
  await python.run(workstation.pythonSeconds);
  python.finish(`${workstation.pythonSeconds} s`);
  python.lines([['result', '{…}']], 'what the code puts in result comes back as JSON');
  python.source(
    'measured',
    `One \`berd python\` call took ${workstation.pythonSeconds} s on 29 Nov 2026. The picture is the window after an agent’s change on 27 Nov 2026; the file name is made up.`,
  );
  stage.still(
    'change',
    'A picture of that window from 27 Nov 2026, after an agent changed the scene.',
  );
  await say(
    'Python ran in that Blender, with `bpy` at hand: the cube is smaller and painted now, and a monkey head stands beside it.',
  );
  await say('`berd look` then gives me a picture of the scene, so I see what I changed.');
}

function leave(text: string): void {
  dock.station.ended(text);
  stage.enable('station', false);
  stage.show('scene');
  dock.show('idle');
}

export async function away(): Promise<void> {
  await say('Then nothing is connected to it: no tab shows it and no command runs in it.');
  dock.station.lapse();
  await tween(3200, (progress) => {
    dock.station.idle(progress * workstation.idleMinutes * 60);
  });
  add(
    h(
      'div',
      { class: 'events events--alone' },
      event('10:00', `Workstation ${ids.workstation} ended by itself.`, 'staged'),
      source(
        'staged',
        'The ten minutes passed here in three seconds. That it ends then is berd’s rule.',
      ),
    ),
  );
  await pause(500);
  leave('ended');
  await say(
    `It ended by itself: nothing was connected to it for ${workstation.idleMinutes} minutes. Those minutes cost about 6 cents, worked out from $${workstation.dollarsPerHour} an hour. And whatever happens, a workstation ends ${workstation.endsAfterHours} hours after its start.`,
  );
  await say('A scene made in it ends with it, unless a snapshot was saved.');
}

export async function stop(): Promise<void> {
  const down = tool('berd down', 'stop_workstation');
  await down.run(workstation.downSeconds);
  down.finish(`${workstation.downSeconds} s`);
  down.lines([['state', '"stopped"']]);
  down.source(
    'measured',
    `On 29 Nov 2026, on Modal, \`berd down\` took ${workstation.downSeconds} s.`,
  );
  leave('stopped');
  await say(
    'Stopped. Nothing runs and nothing costs. What was not saved outside the workstation is lost.',
  );
}

export async function unknown(): Promise<void> {
  await say(
    'This page has no live backend, so I cannot answer that. I can replay what was measured: pick one of the prompts below.',
  );
}
