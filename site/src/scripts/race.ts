import {
  ALL_STORED,
  BERD_TOTAL,
  CPU_TOTAL,
  FRAMES,
  cpu,
  events,
  frames,
  result,
} from '../data/race';

type CellState = 'idle' | 'called' | 'working' | 'stored';

const find = <T extends HTMLElement>(selector: string): T => {
  const element = document.querySelector<T>(selector);
  if (!element) {
    throw new Error(`The page has no ${selector}`);
  }
  return element;
};

const clock = find('[data-race-clock]');
const cpuCount = find('[data-cpu-count]');
const cpuStatus = find('[data-cpu-status]');
const cpuEta = find('[data-cpu-eta]');
const cpuLeft = find('[data-cpu-left]');
const cpuLeftLabel = find('[data-cpu-left-label]');
const berdCount = find('[data-berd-count]');
const berdStatus = find('[data-berd-status]');
const racePanel = find('[data-panel="race"]');
const resultView = find('[data-result]');
const video = find<HTMLVideoElement>('[data-video]');
const strip = find('[data-strip]');
const announce = find('[data-announce]');
const berdLane = find('.lane--berd');
const berdWall = find('[data-wall="berd"]');
const still = window.matchMedia('(prefers-reduced-motion: reduce)');
const cpuCells = [...document.querySelectorAll<HTMLElement>('[data-wall="cpu"] [data-cell]')];
const berdCells = [...document.querySelectorAll<HTMLElement>('[data-wall="berd"] [data-cell]')];

const baseTitle = document.title;
const shown = new Map<HTMLElement, string>();
const cpuStates: CellState[] = [];
const berdStates: CellState[] = [];

let origin = performance.now();
let lastFill = -1;
let lastWorking = -1;
let berdDone = false;
let cpuDone = false;
let lastSecond = -1;
let lastStrip = -1;
let lastStored = -1;
let intro = 0;

const pad = (value: number, length = 2) => String(value).padStart(length, '0');

const put = (element: HTMLElement, html: string) => {
  if (shown.get(element) !== html) {
    shown.set(element, html);
    element.innerHTML = html;
  }
};

const raceClock = (seconds: number) => {
  const tenths = Math.floor(seconds * 10);
  const hours = Math.floor(tenths / 36000);
  const minutes = Math.floor(tenths / 600) % 60;
  const rest = `${pad(Math.floor(tenths / 10) % 60)}.${tenths % 10}`;
  return hours > 0 ? `${hours}:${pad(minutes)}:${rest}` : `${pad(minutes)}:${rest}`;
};

const span = (seconds: number) => {
  const whole = Math.max(0, Math.ceil(seconds));
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor(whole / 60) % 60;
  const rest = whole % 60;
  if (hours > 0) {
    return `${hours} h ${minutes} min ${rest} s`;
  }
  return minutes > 0 ? `${minutes} min ${rest} s` : `${rest} s`;
};

const setCell = (
  cells: HTMLElement[],
  states: CellState[],
  index: number,
  state: CellState,
  fresh: boolean,
) => {
  if (states[index] === state) {
    return;
  }
  states[index] = state;
  const cell = cells[index];
  if (!cell) {
    return;
  }
  cell.dataset['state'] = state;
  cell.classList.toggle('is-new', state === 'stored' && fresh);
};

const renderCpu = (seconds: number) => {
  const done = Math.min(FRAMES, Math.floor(seconds / cpu.secondsPerFrame));
  const within = seconds - done * cpu.secondsPerFrame;
  const part = done >= FRAMES ? 1 : within / cpu.secondsPerFrame;

  put(cpuCount, String(done));
  for (let index = 0; index < FRAMES; index += 1) {
    const state: CellState = index < done ? 'stored' : index === done ? 'working' : 'idle';
    setCell(cpuCells, cpuStates, index, state, within < 2);
  }

  const fill = Math.round(part * 2000) / 2000;
  if (fill !== lastFill || done !== lastWorking) {
    lastFill = fill;
    lastWorking = done;
    cpuCount.style.setProperty('--p', String(fill));
    cpuCells[done]?.style.setProperty('--p', String(fill));
  }

  if (done >= FRAMES) {
    put(cpuStatus, `<b>${span(CPU_TOTAL)}</b> for the 48 frames`);
    put(cpuLeftLabel, 'after');
    put(cpuLeft, span(CPU_TOTAL));
    if (!cpuDone) {
      cpuDone = true;
      announce.textContent = 'The 8 CPU cores are done.';
    }
    return;
  }

  const frame = `frame ${done + 1}`;
  if (within < cpu.start) {
    put(cpuStatus, `<b>${frame}</b> · starting`);
  } else if (within < cpu.start + cpu.trace) {
    const sample = Math.min(
      cpu.samples,
      Math.floor(((within - cpu.start) / cpu.trace) * cpu.samples) + 1,
    );
    put(cpuStatus, `<b>${frame}</b> · sample <b>${pad(sample, 3)}</b> of ${cpu.samples}`);
  } else if (within < cpu.start + cpu.trace + cpu.denoise) {
    put(cpuStatus, `<b>${frame}</b> · denoising`);
  } else {
    put(cpuStatus, `<b>${frame}</b> · saving`);
  }
  put(cpuLeftLabel, 'in');
  put(cpuLeft, span(CPU_TOTAL - seconds));
};

const renderBerd = (seconds: number) => {
  let stored = 0;
  for (const [index, frame] of frames.entries()) {
    const state: CellState =
      seconds >= frame.stored
        ? 'stored'
        : seconds >= frame.received
          ? 'working'
          : seconds >= frame.called
            ? 'called'
            : 'idle';
    if (state === 'stored') {
      stored += 1;
    }
    setCell(berdCells, berdStates, index, state, seconds - frame.stored < 1.5);
  }
  if (stored !== lastStored) {
    const live = lastStored >= 0 && stored > lastStored && seconds < BERD_TOTAL;
    lastStored = stored;
    put(berdCount, String(stored));
    berdLane.style.setProperty('--lit', String(stored / FRAMES));
    if (live && !still.matches) {
      berdCount.animate([{ fontStretch: '132%' }, { fontStretch: '150%' }], {
        duration: 320,
        easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)',
      });
    }
  }

  const done = seconds >= BERD_TOTAL;
  if (done) {
    put(berdStatus, `done in <b>1 min 39.6 s</b> · <b>${result.cost}</b> billed`);
  } else {
    let text = '';
    for (const event of events) {
      if (event.at <= seconds) {
        text = event.note
          ? `<b>${event.text}</b> · ${event.note}`
          : event.at > 0
            ? `<b>${event.text}</b> · ${event.at.toFixed(1)} s`
            : `<b>${event.text}</b>`;
      }
    }
    put(berdStatus, text);
    const phase = seconds >= ALL_STORED ? 'video' : 'frames';
    if (berdWall.dataset['phase'] !== phase) {
      berdWall.dataset['phase'] = phase;
    }
  }

  if (done !== berdDone) {
    berdDone = done;
    racePanel.classList.toggle('is-done', done);
    resultView.classList.toggle('is-on', done);
    document.documentElement.classList.toggle('is-berd-done', done);
    if (done) {
      video.play().catch(() => undefined);
      announce.textContent = `berd is done: 48 frames and the video in 1 minute 39.6 seconds, for ${result.cost}.`;
      document.dispatchEvent(new CustomEvent('race:done'));
    } else {
      video.pause();
    }
  }

  if (done) {
    const at = Math.floor(video.currentTime * result.frameRate) % FRAMES;
    if (at !== lastStrip) {
      lastStrip = at;
      strip.style.setProperty('--at', String(at));
    }
  }
};

const renderTitle = (seconds: number) => {
  const second = Math.floor(seconds);
  if (second === lastSecond) {
    return;
  }
  lastSecond = second;
  const cpuFrames = Math.min(FRAMES, Math.floor(seconds / cpu.secondsPerFrame));
  if (seconds >= CPU_TOTAL) {
    document.title = baseTitle;
  } else if (seconds >= BERD_TOTAL) {
    document.title = `CPU ${cpuFrames}/48, ${span(CPU_TOTAL - seconds)} left · berd is done`;
  } else {
    document.title = `berd ${berdCount.textContent}/48 · CPU ${cpuFrames}/48`;
  }
};

const render = () => {
  const seconds = (performance.now() - origin) / 1000;
  put(clock, raceClock(seconds));
  renderCpu(seconds);
  renderBerd(seconds);
  renderTitle(seconds);
};

const loop = () => {
  render();
  requestAnimationFrame(loop);
};

const start = () => {
  origin = performance.now();
  lastSecond = -1;
  lastStored = -1;
  const end = new Date(Date.now() + CPU_TOTAL * 1000);
  put(cpuEta, `${pad(end.getHours())}:${pad(end.getMinutes())}`);
  for (const cell of [...cpuCells, ...berdCells]) {
    cell.classList.remove('is-new');
  }
  announce.textContent = '';
  cpuDone = false;
  document.documentElement.classList.add('is-intro');
  window.clearTimeout(intro);
  intro = window.setTimeout(() => {
    document.documentElement.classList.remove('is-intro');
  }, 1500);
  document.dispatchEvent(new CustomEvent('race:start'));
  render();
};

for (const button of document.querySelectorAll<HTMLElement>('[data-restart]')) {
  button.addEventListener('click', start);
}

start();
document.documentElement.classList.add('is-racing');
requestAnimationFrame(loop);
setInterval(render, 1000);
