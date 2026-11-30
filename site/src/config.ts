export interface Release {
  released: boolean;
  installMac: string;
  installAgent: string;
  repoUrl: string;
}

export const release: Release = {
  released: true,
  installMac: 'brew install strazan/tap/berd',
  installAgent: 'uv tool install berd',
  repoUrl: 'https://github.com/strazan/berd',
};

export const site = {
  title: 'berd: Blender scenes rendered into videos on Modal',
  description:
    'berd renders Blender scenes into videos on Modal. An AI agent runs it, through ten MCP tools or the same commands in a shell. The page shows what was measured, next to the brief the agent reads.',
  twin: 'llms.txt',
  splitStore: 'berd-split',
};
