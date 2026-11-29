export const SPEED = 6;
export const FRAMES = 48;
export const CHUNK = 8;
export const TOTAL_SECONDS = 48.1;
export const SPRITE_COLUMNS = 8;
export const SPRITE_ROWS = 6;

export type JobState = 'submitted' | 'rendering' | 'stitching' | 'done';

export interface JobEvent {
  at: number;
  state: JobState;
  text: string;
}

export const events: JobEvent[] = [
  { at: 0, state: 'submitted', text: 'The submit is sent' },
  { at: 3.7, state: 'submitted', text: 'The submit answers with the job id' },
  { at: 5.0, state: 'rendering', text: 'The job process runs on Modal' },
  { at: 8.7, state: 'rendering', text: 'Two GPU workers have their first chunks' },
  { at: 19.9, state: 'rendering', text: 'Blender has started: the first frame is stored' },
  { at: 41.2, state: 'stitching', text: 'All 48 frames are stored' },
  { at: 44.0, state: 'done', text: 'The video is stored' },
  { at: 48.1, state: 'done', text: 'From the submit to the link of the video' },
];

export interface ChunkRun {
  worker: 0 | 1;
  firstFrame: number;
  received: number;
  firstStored: number;
  done: number;
}

export const chunks: ChunkRun[] = [
  { worker: 0, firstFrame: 1, received: 8.7, firstStored: 19.9, done: 24.8 },
  { worker: 1, firstFrame: 9, received: 8.7, firstStored: 21.1, done: 25.8 },
  { worker: 0, firstFrame: 17, received: 25.5, firstStored: 28.0, done: 32.1 },
  { worker: 1, firstFrame: 25, received: 26.5, firstStored: 29.2, done: 33.5 },
  { worker: 0, firstFrame: 33, received: 32.8, firstStored: 35.3, done: 39.4 },
  { worker: 1, firstFrame: 41, received: 34.2, firstStored: 36.9, done: 41.2 },
];

export interface FrameRun {
  frame: number;
  chunk: number;
  received: number;
  stored: number;
}

export const frames: FrameRun[] = chunks.flatMap((run, chunk) =>
  Array.from({ length: CHUNK }, (_, index) => ({
    frame: run.firstFrame + index,
    chunk,
    received: run.received,
    stored: run.firstStored + ((run.done - run.firstStored) * index) / (CHUNK - 1),
  })),
);

export interface Segment {
  lane: 'job' | 'gpu 1' | 'gpu 2';
  from: number;
  to: number;
  kind: 'start' | 'render' | 'video' | 'link';
  label: string;
}

const workerLane = (worker: 0 | 1): Segment['lane'] => (worker === 0 ? 'gpu 1' : 'gpu 2');

export const segments: Segment[] = [
  { lane: 'job', from: 0, to: 8.7, kind: 'start', label: 'submit' },
  { lane: 'job', from: 41.2, to: 44.0, kind: 'video', label: 'video' },
  { lane: 'job', from: 44.0, to: 48.1, kind: 'link', label: 'link' },
  ...chunks.flatMap((run, index): Segment[] => {
    const lane = workerLane(run.worker);
    const first = run.firstFrame;
    const last = run.firstFrame + CHUNK - 1;
    const render: Segment = {
      lane,
      from: run.firstStored,
      to: run.done,
      kind: 'render',
      label: `${first}–${last}`,
    };
    if (index > 1) {
      return [render];
    }
    return [
      { lane, from: run.received, to: run.firstStored, kind: 'start', label: 'Blender starts' },
      render,
    ];
  }),
];

export const lanes: Segment['lane'][] = ['job', 'gpu 1', 'gpu 2'];

export const PREROLL_SECONDS = 4;

export function briefStepAt(seconds: number): number {
  if (seconds < 0) {
    return 1;
  }
  if (seconds < 3.7) {
    return 2;
  }
  if (seconds < 19.9) {
    return 3;
  }
  if (seconds < 25.8) {
    return 4;
  }
  if (seconds < 44.0) {
    return 3;
  }
  return 5;
}
