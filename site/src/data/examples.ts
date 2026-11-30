import type { ImageMetadata } from 'astro';
import redForest from '../assets/media/examples/red-forest.jpg';
import redForestLoop from '../assets/media/examples/red-forest.mp4';
import singularity from '../assets/media/examples/singularity.jpg';
import splashFox from '../assets/media/examples/splash-fox.jpg';

export interface Licence {
  name: string;
  deed: string | null;
  shareAlike: boolean;
}

export interface Source {
  name: string;
  url: string;
}

export interface Loop {
  video: string;
  width: number;
  height: number;
  made: string;
}

export interface Job {
  frames: string;
  size: string;
  engine: string;
  date: string;
  workers: string;
  time: string;
  until: string;
  billed: string;
  beside: string | null;
}

export interface Example {
  title: string;
  author: string;
  licence: Licence;
  source: Source;
  picture: ImageMetadata;
  alt: string;
  loop: Loop | null;
  job: Job;
}

const BY_SA_3: Licence = {
  name: 'CC BY-SA 3.0',
  deed: 'https://creativecommons.org/licenses/by-sa/3.0/',
  shareAlike: true,
};

const BY: Licence = {
  name: 'CC BY',
  deed: null,
  shareAlike: false,
};

const DEMO_FILES: Source = {
  name: "Blender's demo files",
  url: 'https://www.blender.org/download/demo-files/',
};

const MEASURED_ON = '30 November 2026';

export const splashFoxExample: Example = {
  title: 'Splash Fox',
  author: 'Daniel Bystedt',
  licence: BY_SA_3,
  source: DEMO_FILES,
  picture: splashFox,
  alt: 'A fox painted in strokes of red, yellow and blue, among glowing yellow flowers against deep blue',
  loop: null,
  job: {
    frames: 'One frame',
    size: '2,560 by 1,440',
    engine: 'EEVEE at 16 samples',
    date: MEASURED_ON,
    workers: 'one worker with an A10',
    time: '100 seconds',
    until: 'the frame',
    billed: '$0.02',
    beside: null,
  },
};

export const redForestExample: Example = {
  title: 'Red Autumn Forest',
  author: 'Robin Tran',
  licence: BY_SA_3,
  source: DEMO_FILES,
  picture: redForest,
  alt: 'A walker on a hill of orange grass, with red and orange trees behind and large white clouds above, as the camera drifts',
  loop: {
    video: redForestLoop,
    width: 1280,
    height: 720,
    made: "The loop plays the job's 100 frames forward and then back, in a file put together from them afterwards.",
  },
  job: {
    frames: '100 frames',
    size: '1,920 by 1,080',
    engine: 'EEVEE at 64 samples',
    date: MEASURED_ON,
    workers: '25 workers with an A10',
    time: '1 minute 51 seconds',
    until: 'the video',
    billed: '$0.72',
    beside:
      'On four such workers the same frames took 6 minutes 36 seconds and Modal billed $0.57.',
  },
};

export const singularityExample: Example = {
  title: 'Singularity',
  author: 'Blender Studio',
  licence: BY,
  source: DEMO_FILES,
  picture: singularity,
  alt: 'A small glowing yellow creature on a rock, among swirls of blue ice, with purple birds around it',
  loop: null,
  job: {
    frames: 'One frame',
    size: '2,560 by 1,440',
    engine: 'Cycles at 150 samples',
    date: MEASURED_ON,
    workers: 'one worker with an A10',
    time: '17 minutes 46 seconds',
    until: 'the frame',
    billed: '$0.46',
    beside: null,
  },
};
