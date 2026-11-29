export interface Release {
  released: boolean;
  installMac: string;
  installAgent: string;
  repoUrl: string;
}

export const release: Release = {
  released: false,
  installMac: 'brew install strazan/tap/berd',
  installAgent: 'uv tool install berd',
  repoUrl: 'https://github.com/strazan/blendercloud',
};

export const site = {
  title: 'berd: Blender scenes rendered on cloud GPUs, and a brief for your AI agent',
  description:
    'berd renders Blender scenes into videos on cloud GPUs on Modal. See one measured job replayed, then hand the page to your agent: the second half is the brief it needs.',
  twin: 'llms.txt',
};
