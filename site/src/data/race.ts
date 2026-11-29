export const FRAMES = 48;
export const CHUNK = 8;

export const cpu = {
  secondsPerFrame: 123.6,
  start: 0.6,
  trace: 120.0,
  denoise: 2.7,
  save: 0.3,
  samples: 256,
};

export const CPU_TOTAL = FRAMES * cpu.secondsPerFrame;

export interface ChunkRun {
  worker: 1 | 2 | 3 | 4;
  firstFrame: number;
  called: number;
  received: number;
  firstStored: number;
  done: number;
  written: number[];
}

export const chunks: ChunkRun[] = [
  {
    worker: 1,
    firstFrame: 1,
    called: 7.1,
    received: 13.32,
    firstStored: 26.36,
    done: 44.73,
    written: [25.2, 27.2, 30.2, 33.2, 35.2, 38.2, 41.2, 43.2],
  },
  {
    worker: 2,
    firstFrame: 9,
    called: 7.49,
    received: 13.44,
    firstStored: 26.43,
    done: 45.81,
    written: [25.2, 27.2, 30.2, 33.2, 36.2, 38.2, 42.2, 44.2],
  },
  {
    worker: 3,
    firstFrame: 17,
    called: 7.62,
    received: 13.45,
    firstStored: 25.91,
    done: 44.11,
    written: [25.2, 27.2, 30.2, 32.2, 35.2, 38.2, 40.2, 43.2],
  },
  {
    worker: 4,
    firstFrame: 25,
    called: 7.74,
    received: 20.31,
    firstStored: 36.2,
    done: 53.27,
    written: [33.2, 36.2, 38.2, 41.2, 43.2, 46.2, 49.2, 52.2],
  },
  {
    worker: 3,
    firstFrame: 33,
    called: 44.88,
    received: 44.97,
    firstStored: 49.86,
    done: 68.39,
    written: [49.2, 51.2, 54.2, 56.2, 59.2, 62.2, 64.2, 67.2],
  },
  {
    worker: 1,
    firstFrame: 41,
    called: 46.2,
    received: 46.3,
    firstStored: 51.14,
    done: 69.4,
    written: [50.2, 52.2, 55.2, 58.2, 60.2, 63.2, 65.2, 68.2],
  },
];

export interface FrameRun {
  frame: number;
  worker: number;
  called: number;
  received: number;
  stored: number;
}

const WRITE_TO_STORED = 1;

export const frames: FrameRun[] = chunks
  .flatMap((run) =>
    run.written.map((written, index) => {
      const last = index === CHUNK - 1;
      const between = Math.min(
        run.done,
        Math.max(run.firstStored, Math.round((written + WRITE_TO_STORED) * 10) / 10),
      );
      return {
        frame: run.firstFrame + index,
        worker: run.worker,
        called: run.called,
        received: run.received,
        stored: index === 0 ? run.firstStored : last ? run.done : between,
      };
    }),
  )
  .sort((a, b) => a.frame - b.frame);

export const ALL_STORED = 69.4;
export const VIDEO_STORED = 92.4;
export const JOB_DONE = 97.17;
export const BERD_TOTAL = 99.59;

export interface RaceEvent {
  at: number;
  text: string;
  note?: string;
}

export const events: RaceEvent[] = [
  { at: 0, text: 'submit' },
  { at: 3.41, text: 'the submit answers' },
  { at: 5.71, text: 'the job runs on Modal' },
  { at: 7.87, text: 'four GPU workers are called' },
  { at: 13.45, text: 'three workers have their frames' },
  { at: 14.33, text: 'Blender starts on three cards' },
  { at: 20.31, text: 'the fourth worker has its frames' },
  { at: 25.91, text: 'rendering', note: '2.4 to 2.8 s a frame on each card' },
  { at: ALL_STORED, text: 'all 48 frames are stored' },
  { at: 70.8, text: 'making the video', note: 'on one core' },
  { at: VIDEO_STORED, text: 'the video is stored' },
  { at: JOB_DONE, text: 'the job reads done' },
  { at: BERD_TOTAL, text: 'done' },
];

export const result = {
  seconds: 99.6,
  cost: '$0.207',
  costLimit: '$0.35',
  videoSeconds: 2,
  frameRate: 24,
};
