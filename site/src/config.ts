export interface Release {
  released: boolean;
  installMac: string;
  installAgent: string;
}

export const release: Release = {
  released: true,
  installMac: 'brew install strazan/tap/berd',
  installAgent: 'uv tool install --python 3.13 berd',
};

export const site = {
  title: 'berdCloud — Blender rendering on cloud GPUs',
  description:
    'Render Blender scenes on cloud GPUs with berdCloud. Run it from your terminal or give the instructions to your AI agent.',
  twin: 'llms.txt',
  splitStore: 'berd-split',
};

export const home = {
  url: 'https://berd.cloud',
  name: 'berdCloud',
  shareAlt:
    'Colorful 3D berdCloud lettering piled beneath two blue cushions stamped with berdCloud and bC.',
};
