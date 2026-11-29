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
  title: 'berd: Blender scenes rendered on Modal, shown to you and briefed to your agent',
  description:
    'berd renders Blender scenes into videos on Modal. One page for two readers: one side shows you what happens, the other is the brief your AI agent reads.',
  twin: 'llms.txt',
};
