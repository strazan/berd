import type { ImageMetadata } from 'astro';
import redForest from '../assets/media/examples/red-forest.jpg';
import redForestLoop from '../assets/media/examples/red-forest.mp4';
import singularity from '../assets/media/examples/singularity.jpg';
import splashFox from '../assets/media/examples/splash-fox.jpg';
import { clock } from '../lib/spans';
import { cardFrame } from './cards';

export interface Licence {
  name: string;
  deed: string | null;
  shareAlike: boolean;
}

export interface Loop {
  video: string;
  width: number;
  height: number;
}

export interface Job {
  frames: string;
  workers: string;
  time: string;
  beside: string | null;
  date: string | null;
}

export interface Example {
  title: string;
  author: string;
  licence: Licence;
  source: string;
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

const DEMO_FILES = 'https://www.blender.org/download/demo-files/';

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
    frames: 'One EEVEE frame, 2560 × 1440',
    workers: 'one A10 worker',
    time: '100 s',
    beside: null,
    date: MEASURED_ON,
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
  },
  job: {
    frames: '100 EEVEE frames, 1920 × 1080, played forward then back',
    workers: '25 A10 workers',
    time: '1 min 51 s',
    beside: 'on four workers 6 min 36 s',
    date: MEASURED_ON,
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
    frames: 'One Cycles frame of a 670 MB film scene, 2560 × 1440',
    workers: `one ${cardFrame.fastest.card} worker`,
    time: clock(cardFrame.fastest.seconds),
    beside: null,
    date: null,
  },
};
