export const ids = {
  snapshot: '81576b65a29b',
  job: 'bf19bae50247',
  longSnapshot: '5c3fa90e12b7',
  longJob: 'e41d7c20a968',
  workstation: 'ws-3f9a1c0b',
};

export const gpuJob = {
  date: '27 Nov 2026',
  frames: 48,
  chunk: 8,
  width: 1920,
  height: 1080,
  frameRate: 24,
  engine: 'BLENDER_EEVEE',
  gpu: 'RTX-PRO-6000',
  gpuName: 'RTX PRO 6000',
  workers: 2,
  maxCost: 0.15,
  snapshotSeconds: 2.5,
  submitAnswers: 3.7,
  processRuns: 5.0,
  chunksCalled: 6.1,
  firstChunks: 8.7,
  firstFrame: 19.9,
  estimateAt: 21.1,
  allStored: 41.2,
  videoStored: 44.0,
  link: 48.1,
  estimatedCost: 0.112,
  billed: 0.067,
  gpuSeconds: 72,
  columns: 8,
  rows: 6,
};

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

export const storedAt: number[] = chunks
  .flatMap((run) =>
    Array.from({ length: gpuJob.chunk }, (_, index) => ({
      frame: run.firstFrame + index,
      at: run.firstStored + ((run.done - run.firstStored) * index) / (gpuJob.chunk - 1),
    })),
  )
  .sort((a, b) => a.frame - b.frame)
  .map((entry) => entry.at);

export const longJob = {
  date: '27 Nov 2026',
  frames: 250,
  workers: 1,
  maxCost: 0.5,
  defaultMaxCost: 1,
  submitAnswers: 3.2,
  secondsAFrame: 6.3,
  testFrames: 3,
  estimatedCost: 0.72,
  estimatedMinutes: 40,
};

export const workstation = {
  upSeconds: 10.3,
  pythonSeconds: 0.9,
  downSeconds: 1.6,
  idleMinutes: 10,
  endsAfterHours: 8,
  dollarsPerHour: 0.38,
  dollarsPerHourBusy: 2.65,
  idleCost: 0.06,
};
