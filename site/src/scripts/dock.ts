import { chunks, gpuJob, longJob, storedAt, workstation } from '../data/runs';
import { all, need } from './dom';
import * as stage from './stage';

export type DockView = 'idle' | 'job' | 'long' | 'station';
type Kind = 'off' | 'wait' | 'work' | 'done' | 'fail';

const dock = need<HTMLElement>('.dock');
const panels = all<HTMLElement>('[data-dock-panel]', dock);

const jobState = need<HTMLElement>('[data-job-state]', dock);
const jobDone = need<HTMLElement>('[data-job-done]', dock);
const jobClock = need<HTMLElement>('[data-job-clock]', dock);
const jobFoot = need<HTMLElement>('[data-job-foot]', dock);
const film = need<HTMLElement>('[data-film]', dock);
const cells = all<HTMLButtonElement>('.film__cell', film);
const workers = all<HTMLElement>('[data-worker]', dock);
const jobFootText = jobFoot.textContent ?? '';

const longState = need<HTMLElement>('[data-long-state]', dock);
const longDone = need<HTMLElement>('[data-long-done]', dock);
const longClock = need<HTMLElement>('[data-long-clock]', dock);
const longWorker = need<HTMLElement>('[data-long-worker]', dock);
const longText = need<HTMLElement>('[data-long-text]', dock);
const longBar = need<HTMLElement>('[data-long-bar]', dock);
const gauge = need<HTMLElement>('[data-gauge]', dock);
const gaugeFill = need<HTMLElement>('[data-gauge-fill]', dock);
const gaugeValue = need<HTMLElement>('[data-gauge-value]', dock);

const stationState = need<HTMLElement>('[data-station-state]', dock);
const stationIdle = need<HTMLElement>('[data-station-idle]', dock);
const stationBar = need<HTMLElement>('[data-station-bar]', dock);
const stationText = need<HTMLElement>('[data-station-text]', dock);
const stationTextAtRest = stationText.textContent ?? '';

const order = storedAt
  .map((at, index) => ({ at, frame: index + 1 }))
  .sort((a, b) => a.at - b.at || a.frame - b.frame);

let stored = 0;

export function show(view: DockView): void {
  dock.dataset['dock'] = view;
  for (const panel of panels) {
    panel.hidden = panel.dataset['dockPanel'] !== view;
  }
}

function setState(element: HTMLElement, text: string, kind: Kind): void {
  element.textContent = text;
  element.dataset['kind'] = kind;
}

function range(firstFrame: number): string {
  return `frames ${firstFrame} to ${firstFrame + gpuJob.chunk - 1}`;
}

function describeWorker(index: number, at: number): { text: string; kind: Kind; share: number } {
  const own = chunks.filter((run) => run.worker === index);
  const total = own.length * gpuJob.chunk;
  const done = own.reduce((sum, run) => {
    const first = run.firstFrame - 1;
    const frames = storedAt.slice(first, first + gpuJob.chunk).filter((moment) => moment <= at);
    return sum + frames.length;
  }, 0);
  const share = done / total;
  if (at < gpuJob.chunksCalled) {
    return { text: 'not started', kind: 'off', share };
  }
  const run = own.findLast((candidate) => candidate.received <= at);
  if (!run) {
    return { text: 'its container starts', kind: 'wait', share };
  }
  if (at < run.firstStored) {
    const first = own[0] === run;
    return {
      text: first
        ? `Blender starts · ${range(run.firstFrame)}`
        : `next chunk · ${range(run.firstFrame)}`,
      kind: 'wait',
      share,
    };
  }
  if (at < run.done) {
    return { text: `renders ${range(run.firstFrame)}`, kind: 'work', share };
  }
  if (own.at(-1) !== run) {
    return { text: 'takes its next chunk', kind: 'wait', share };
  }
  return { text: `done · ${total} frames`, kind: 'done', share };
}

export const job = {
  reset(): void {
    stored = 0;
    for (const cell of cells) {
      cell.disabled = true;
      cell.classList.remove('is-stored');
    }
    jobFoot.textContent = jobFootText;
    jobFoot.removeAttribute('data-bill');
    job.update(0);
  },

  update(at: number): { newest: number | null; stored: number } {
    jobClock.textContent = at.toFixed(1);
    if (at < gpuJob.submitAnswers) {
      setState(jobState, 'submit sent', 'wait');
    } else if (at < gpuJob.allStored) {
      setState(jobState, 'rendering', 'work');
    } else if (at < gpuJob.videoStored) {
      setState(jobState, 'stitching', 'work');
    } else {
      setState(jobState, 'done', 'done');
    }
    let newest: number | null = null;
    while (stored < order.length && (order[stored]?.at ?? Infinity) <= at) {
      const entry = order[stored];
      const cell = entry ? cells[entry.frame - 1] : undefined;
      if (entry && cell) {
        cell.disabled = false;
        cell.classList.add('is-stored');
        newest = entry.frame;
      }
      stored += 1;
    }
    jobDone.textContent = String(stored);
    workers.forEach((worker, index) => {
      const { text, kind, share } = describeWorker(index, at);
      worker.dataset['kind'] = kind;
      need<HTMLElement>('[data-worker-text]', worker).textContent = text;
      need<HTMLElement>('[data-worker-bar]', worker).style.setProperty('--share', String(share));
    });
    return { newest, stored };
  },

  bill(): void {
    jobFoot.dataset['bill'] = 'true';
    jobFoot.textContent = `Modal billed $${gpuJob.billed} for this job, with ${gpuJob.gpuSeconds} s of GPU. Pick a frame to see it.`;
  },
};

export const long = {
  reset(): void {
    setState(longState, 'submit sent', 'wait');
    longDone.textContent = '0';
    longClock.textContent = '0.0';
    longWorker.dataset['kind'] = 'off';
    longText.textContent = 'not started';
    longBar.style.setProperty('--share', '0');
    gauge.dataset['tripped'] = 'false';
    gaugeFill.style.setProperty('--cost', '0');
    gaugeValue.textContent = 'none yet';
  },

  starting(): void {
    setState(longState, 'rendering', 'work');
    longWorker.dataset['kind'] = 'wait';
    longText.textContent = 'starts · not timed here';
  },

  render(seconds: number): number {
    const done = Math.min(longJob.testFrames, Math.floor(seconds / longJob.secondsAFrame));
    longClock.textContent = seconds.toFixed(1);
    longDone.textContent = String(done);
    longWorker.dataset['kind'] = 'work';
    longText.textContent =
      done < longJob.testFrames
        ? `renders frame ${done + 1} · ${longJob.secondsAFrame} s a frame`
        : 'three frames done: the job works out the rest';
    longBar.style.setProperty(
      '--share',
      String(seconds / (longJob.secondsAFrame * longJob.testFrames)),
    );
    return done;
  },

  estimate(progress: number): void {
    const cost = longJob.estimatedCost * progress;
    gaugeFill.style.setProperty('--cost', String(cost / longJob.defaultMaxCost));
    gaugeValue.textContent = `$${cost.toFixed(2)}`;
    if (cost > longJob.maxCost) {
      gauge.dataset['tripped'] = 'true';
    }
  },

  stop(): void {
    setState(longState, 'failed', 'fail');
    longWorker.dataset['kind'] = 'fail';
    longText.textContent = 'stopped by the job';
    gaugeValue.textContent = `$${longJob.estimatedCost} · ${longJob.estimatedMinutes} minutes of a worker`;
  },
};

function minutes(seconds: number): string {
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
}

export const station = {
  starting(): void {
    setState(stationState, 'starting', 'wait');
    station.idle(0);
    stationText.textContent = stationTextAtRest;
  },

  running(): void {
    setState(stationState, 'running', 'work');
  },

  idle(seconds: number): void {
    stationIdle.textContent = minutes(seconds);
    stationBar.style.setProperty('--share', String(seconds / (workstation.idleMinutes * 60)));
  },

  lapse(): void {
    stationText.textContent = 'Nothing is connected. Ten minutes pass here in three seconds.';
  },

  ended(text: string): void {
    setState(stationState, text, 'done');
  },
};

export function start(): void {
  film.addEventListener('pointerover', (event) => {
    const cell = (event.target as Element).closest<HTMLButtonElement>('.film__cell');
    if (cell && !cell.disabled && event.pointerType === 'mouse') {
      stage.peek(Number(cell.dataset['frame']));
    }
  });
  film.addEventListener('pointerleave', () => {
    stage.unpeek();
  });
  film.addEventListener('click', (event) => {
    const cell = (event.target as Element).closest<HTMLButtonElement>('.film__cell');
    if (cell && !cell.disabled) {
      stage.enable('frame');
      stage.hold(Number(cell.dataset['frame']));
    }
  });
}
