import { gpuJob, ids } from '../data/runs';
import { all, need } from './dom';
import { replay } from './replay';

export type View = 'scene' | 'frame' | 'video' | 'station';
export type Still = 'up' | 'change';

const pane = need<HTMLElement>('.view');
const title = need<HTMLElement>('[data-view-title]', pane);
const meta = need<HTMLElement>('[data-view-meta]', pane);
const tabs = all<HTMLButtonElement>('[data-tab]', pane);
const panels = all<HTMLElement>('[data-panel]', pane);
const stageElement = need<HTMLElement>('[data-stage]', pane);
const world = need<HTMLElement>('[data-world]', pane);
const cube = need<HTMLElement>('[data-cube]', pane);
const shade = need<HTMLElement>('[data-shade]', pane);
const faces = all<HTMLElement>('[data-face]', pane);
const transport = need<HTMLElement>('[data-transport]', pane);
const playButton = need<HTMLButtonElement>('[data-play]', pane);
const scrub = need<HTMLInputElement>('[data-scrub]', pane);
const frameNow = need<HTMLElement>('[data-frame-now]', pane);
const video = need<HTMLVideoElement>('[data-video]', pane);
const reelNote = need<HTMLElement>('[data-reel-note]', pane);
const station = need<HTMLElement>('.station', pane);
const stationNote = need<HTMLElement>('[data-station-note]', pane);

const gizmo = all<SVGGElement>('[data-gizmo] [data-axis]', pane);

const sceneMeta = meta.textContent ?? '';
const axes: Record<string, [number, number, number]> = {
  x: [1, 0, 0],
  y: [0, -1, 0],
  z: [0, 0, 1],
};
const light = normal([-0.36, 0.5, 0.79]);
const normals: Record<string, [number, number, number]> = {
  top: [0, 0, 1],
  bottom: [0, 0, -1],
  east: [1, 0, 0],
  west: [-1, 0, 0],
  north: [0, -1, 0],
  south: [0, 1, 0],
};

let current: View = 'scene';
let lastFrame = 1;
let peeking: View | null = null;
let sceneFrame = 1;
let playing = !replay.reduced;
let yaw = -36;
let pitch = 63;
let lastTick = performance.now();

function normal(vector: [number, number, number]): [number, number, number] {
  const length = Math.hypot(...vector);
  return [vector[0] / length, vector[1] / length, vector[2] / length];
}

function describe(view: View): [string, string] {
  switch (view) {
    case 'scene':
      return ['Your scene', sceneMeta];
    case 'frame':
      return [`Job ${ids.job}`, `frame ${lastFrame} of ${gpuJob.frames}`];
    case 'video':
      return [
        `Job ${ids.job}`,
        `the video: ${gpuJob.frames} frames at ${gpuJob.frameRate} a second`,
      ];
    case 'station':
      return [`Workstation ${ids.workstation}`, 'Blender’s window, in a browser tab'];
    default: {
      const unknown: never = view;
      throw new Error(`Unknown view: ${String(unknown)}`);
    }
  }
}

function paint(view: View): void {
  pane.dataset['view'] = view;
  for (const panel of panels) {
    panel.hidden = !(panel.dataset['panel'] ?? '').split(' ').includes(view);
  }
  for (const tab of tabs) {
    tab.setAttribute('aria-pressed', tab.dataset['tab'] === view ? 'true' : 'false');
  }
  transport.toggleAttribute('data-off', view !== 'scene');
  const [label, detail] = describe(view);
  title.textContent = label;
  meta.textContent = detail;
}

function seek(frame: number): void {
  lastFrame = frame;
  video.pause();
  video.controls = false;
  video.currentTime = (frame - 0.5) / gpuJob.frameRate;
}

function roll(): void {
  video.controls = true;
  video.currentTime = 0;
  void video.play().catch(() => undefined);
}

export function show(view: View): void {
  current = view;
  peeking = null;
  paint(view);
  if (view === 'video') {
    reelNote.textContent = 'The video of the job, scaled down to 960 by 540 for this page.';
    roll();
  } else {
    video.pause();
  }
  if (view === 'frame') {
    seek(lastFrame);
  }
}

export function enable(view: View, on = true): void {
  const tab = tabs.find((candidate) => candidate.dataset['tab'] === view);
  if (tab) {
    tab.hidden = !on;
  }
}

export function frame(number: number, note: string): void {
  lastFrame = number;
  reelNote.textContent = note;
  if (current === 'frame' && peeking === null) {
    seek(number);
    meta.textContent = `frame ${number} of ${gpuJob.frames}`;
  }
}

export function peek(number: number): void {
  if (peeking === null) {
    peeking = current;
  }
  paint('frame');
  reelNote.textContent = `Frame ${number} of the job, from its video.`;
  seek(number);
  meta.textContent = `frame ${number} of ${gpuJob.frames}`;
}

export function unpeek(): void {
  if (peeking === null) {
    return;
  }
  const back = peeking;
  show(back);
}

export function hold(number: number): void {
  peeking = null;
  current = 'frame';
  paint('frame');
  reelNote.textContent = `Frame ${number} of the job, from its video.`;
  seek(number);
  meta.textContent = `frame ${number} of ${gpuJob.frames}`;
}

export function scan(on: boolean): void {
  stageElement.toggleAttribute('data-scanning', on);
}

export function still(which: Still, note: string): void {
  station.dataset['still'] = which;
  stationNote.textContent = note;
}

export function boot(on: boolean): void {
  station.toggleAttribute('data-booting', on);
}

function pose(): void {
  const angle = ((sceneFrame - 1) / gpuJob.frames) * 90;
  const radians = (angle * Math.PI) / 180;
  const cos = Math.cos(radians);
  const sin = Math.sin(radians);
  cube.style.transform = `translateZ(var(--lift)) rotateZ(${angle.toFixed(2)}deg)`;
  shade.style.transform = `rotateZ(${angle.toFixed(2)}deg)`;
  for (const face of faces) {
    const [x, y, z] = normals[face.dataset['face'] ?? 'top'] ?? [0, 0, 1];
    const turned: [number, number, number] = [x * cos - y * sin, x * sin + y * cos, z];
    const lit = Math.max(0, turned[0] * light[0] + turned[1] * light[1] + turned[2] * light[2]);
    face.style.setProperty('--l', `${(15 + 44 * lit).toFixed(1)}%`);
  }
  const shown = Math.floor(sceneFrame);
  frameNow.textContent = String(shown);
  scrub.value = String(shown);
  scrub.style.setProperty('--at', `${((sceneFrame - 1) / (gpuJob.frames - 1)) * 100}%`);
}

function orient(): void {
  world.style.setProperty('--yaw', `${yaw.toFixed(1)}deg`);
  world.style.setProperty('--pitch', `${pitch.toFixed(1)}deg`);
  const turn = (yaw * Math.PI) / 180;
  const tilt = (pitch * Math.PI) / 180;
  const drawn = gizmo.map((group) => {
    const [x, y, z] = axes[group.dataset['axis'] ?? 'x'] ?? [1, 0, 0];
    const across = x * Math.cos(turn) - y * Math.sin(turn);
    const along = x * Math.sin(turn) + y * Math.cos(turn);
    return {
      group,
      x: across * 21,
      y: (along * Math.cos(tilt) - z * Math.sin(tilt)) * 21,
      depth: along * Math.sin(tilt) + z * Math.cos(tilt),
    };
  });
  for (const { group, x, y } of drawn.sort((a, b) => a.depth - b.depth)) {
    group.querySelector('line')?.setAttribute('x2', x.toFixed(1));
    group.querySelector('line')?.setAttribute('y2', y.toFixed(1));
    group
      .querySelector('circle')
      ?.setAttribute('transform', `translate(${x.toFixed(1)} ${y.toFixed(1)})`);
    group
      .querySelector('text')
      ?.setAttribute('transform', `translate(${x.toFixed(1)} ${y.toFixed(1)})`);
    group.parentElement?.append(group);
  }
}

export function flash(): void {
  pane.removeAttribute('data-flash');
  void pane.offsetWidth;
  pane.toggleAttribute('data-flash', true);
}

function setPlaying(on: boolean): void {
  playing = on;
  playButton.dataset['playing'] = on ? 'true' : 'false';
  playButton.setAttribute('aria-label', on ? 'Pause the scene' : 'Play the scene');
}

function tick(now: number): void {
  const delta = Math.min(0.1, (now - lastTick) / 1000);
  lastTick = now;
  if (playing && pane.dataset['view'] === 'scene') {
    sceneFrame += delta * gpuJob.frameRate;
    if (sceneFrame >= gpuJob.frames + 1) {
      sceneFrame -= gpuJob.frames;
    }
    pose();
  }
  requestAnimationFrame(tick);
}

function watchOrbit(): void {
  let from: { x: number; y: number; yaw: number; pitch: number } | null = null;
  stageElement.addEventListener('pointerdown', (event) => {
    from = { x: event.clientX, y: event.clientY, yaw, pitch };
    stageElement.setPointerCapture(event.pointerId);
    stageElement.toggleAttribute('data-dragging', true);
  });
  stageElement.addEventListener('pointermove', (event) => {
    if (!from) {
      return;
    }
    yaw = from.yaw + (event.clientX - from.x) * 0.35;
    pitch = Math.min(80, Math.max(42, from.pitch - (event.clientY - from.y) * 0.25));
    orient();
  });
  const end = () => {
    from = null;
    stageElement.toggleAttribute('data-dragging', false);
  };
  stageElement.addEventListener('pointerup', end);
  stageElement.addEventListener('pointercancel', end);
}

export function start(): void {
  setPlaying(playing);
  orient();
  pose();
  watchOrbit();
  playButton.addEventListener('click', () => {
    setPlaying(!playing);
  });
  scrub.addEventListener('input', () => {
    setPlaying(false);
    sceneFrame = Number(scrub.value);
    pose();
  });
  for (const tab of tabs) {
    tab.addEventListener('click', () => {
      const view = tab.dataset['tab'];
      if (view === 'scene' || view === 'frame' || view === 'video' || view === 'station') {
        show(view);
      }
    });
  }
  requestAnimationFrame(tick);
}
