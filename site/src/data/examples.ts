import type { ImageMetadata } from 'astro';
import redForest from '../assets/media/examples/red-forest.jpg';
import singularity from '../assets/media/examples/singularity.jpg';
import splashFox from '../assets/media/examples/splash-fox.jpg';

export interface Licence {
  name: string;
  url: string;
  shareAlike: boolean;
}

export interface Source {
  name: string;
  url: string;
}

export interface Loop {
  video: string;
  seconds: number;
}

export interface Job {
  date: string;
  time: string;
  cost: string;
  workers: string;
}

export interface Example {
  title: string;
  author: string;
  licence: Licence;
  source: Source;
  picture: ImageMetadata;
  alt: string;
  frames: number;
  loop: Loop | null;
  job: Job | null;
}

const BY_SA_3: Licence = {
  name: 'CC BY-SA 3.0',
  url: 'https://creativecommons.org/licenses/by-sa/3.0/',
  shareAlike: true,
};

const BY: Licence = {
  name: 'CC BY',
  url: 'https://creativecommons.org/licenses/by/4.0/',
  shareAlike: false,
};

const DEMO_FILES: Source = {
  name: "Blender's demo files",
  url: 'https://www.blender.org/download/demo-files/',
};

export const splashFoxExample: Example = {
  title: 'Splash Fox',
  author: 'Daniel Bystedt',
  licence: BY_SA_3,
  source: DEMO_FILES,
  picture: splashFox,
  alt: 'A fox painted in strokes of red, yellow and blue, among glowing yellow flowers against deep blue',
  frames: 1,
  loop: null,
  job: null,
};

export const redForestExample: Example = {
  title: 'Red Autumn Forest',
  author: 'Robin Tran',
  licence: BY_SA_3,
  source: DEMO_FILES,
  picture: redForest,
  alt: 'A walker on a hill of orange grass, with red and orange trees behind and large white clouds above',
  frames: 100,
  loop: null,
  job: null,
};

export const singularityExample: Example = {
  title: 'Singularity',
  author: 'Blender Studio',
  licence: BY,
  source: { name: 'studio.blender.org', url: 'https://studio.blender.org/' },
  picture: singularity,
  alt: 'A small glowing yellow creature on a rock, among swirls of blue ice, with purple birds around it',
  frames: 1,
  loop: null,
  job: null,
};
