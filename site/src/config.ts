export interface Release {
  released: boolean;
  installMac: string;
  installAgent: string;
  packagePage: string;
}

export const release: Release = {
  released: true,
  installMac: 'brew install strazan/tap/berd',
  installAgent: 'uv tool install --python 3.13 berd',
  packagePage: 'https://pypi.org/project/berd/',
};

export const site = {
  title: 'berd: Blender scenes rendered into videos on Modal',
  description:
    'berd renders Blender scenes into videos on Modal. An AI agent runs it, through ten MCP tools, and each tool is also a command you can run yourself from a shell.',
  twin: 'llms.txt',
  splitStore: 'berd-split',
};

export const home = {
  url: 'https://berd.cloud',
  name: 'berd',
  shareAlt:
    'Two halves, lime and blue. On lime: berd, Scene in. Video out. Blender scenes rendered into videos on Modal. On blue: For agents, and the commands berd snapshot, berd submit, berd status and berd video.',
};
