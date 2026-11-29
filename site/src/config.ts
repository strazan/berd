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
  title: 'berd: a letter to your AI agent, with plates',
  description:
    'berd renders Blender scenes into videos on Modal. An AI agent installs it and drives it, so this page is a letter to the agent, illustrated with one measured job: give it to yours.',
  twin: 'llms.txt',
};
