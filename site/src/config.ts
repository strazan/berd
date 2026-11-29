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
  name: 'berd',
  title: 'berd: Blender scenes rendered on cloud GPUs, from a CLI or over MCP',
  description:
    'berd renders Blender scenes on cloud GPUs on Modal and gives you a cloud workstation with a live view of the scene. One install, driven from a CLI or over MCP, with one Modal key.',
};
