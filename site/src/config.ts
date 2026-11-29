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
  title: 'berd: a Blender scene rendered on cloud GPUs while 8 CPU cores are still at it',
  description:
    'One render job, started twice when the page opens: on 8 CPU cores, and on GPU workers on Modal through berd. berd is done in 1 minute 39.6 seconds. The CPU needs 1 hour 38 minutes 53 seconds.',
};
