import {
  FRAMES,
  PREROLL_SECONDS,
  SPEED,
  SPRITE_COLUMNS,
  SPRITE_ROWS,
  TOTAL_SECONDS,
  briefStepAt,
  events,
  frames,
  type JobEvent,
} from '../data/job';

type TileState = 'waiting' | 'working' | 'stored';

const VIDEO_FRAME_RATE = 24;
const VIDEO_CHIP = 'berd video: 48 frames, 24 a second';
const PREROLL_TEXT = 'Before the submit: a snapshot of the scene is saved';

function pickOne<T extends Element>(root: ParentNode, selector: string): T {
  const found = root.querySelector<T>(selector);
  if (!found) {
    throw new Error(`Missing ${selector}`);
  }
  return found;
}

function tileStateAt(seconds: number, index: number): TileState {
  const frame = frames[index];
  if (!frame || seconds < frame.received) {
    return 'waiting';
  }
  return seconds >= frame.stored ? 'stored' : 'working';
}

function eventAt(seconds: number): JobEvent | undefined {
  let current: JobEvent | undefined;
  for (const event of events) {
    if (event.at <= seconds) {
      current = event;
    }
  }
  return current;
}

function startJob(root: HTMLElement): void {
  const tiles = Array.from(root.querySelectorAll<HTMLElement>('[data-frame]'));
  const clock = pickOne<HTMLElement>(root, '[data-job-clock]');
  const stateLabel = pickOne<HTMLElement>(root, '[data-job-state]');
  const count = pickOne<HTMLElement>(root, '[data-job-count]');
  const status = pickOne<HTMLElement>(root, '[data-job-status]');
  const last = pickOne<HTMLElement>(root, '[data-job-last]');
  const chip = pickOne<HTMLElement>(root, '[data-job-chip]');
  const video = pickOne<HTMLVideoElement>(root, '[data-job-video]');
  const replay = pickOne<HTMLButtonElement>(root, '[data-job-replay]');
  const sheet = pickOne<HTMLElement>(root, '[data-job-frames]');
  const pair = root.closest<HTMLElement>('[data-pair]');
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');

  const tileStates: (TileState | undefined)[] = [];
  let startedAt = 0;
  let handle = 0;
  let playing = -1;
  let picked = -1;
  let visible = false;
  let started = false;
  let done = false;

  const showFrame = (index: number): void => {
    last.style.setProperty('--x', String((index % SPRITE_COLUMNS) / (SPRITE_COLUMNS - 1)));
    last.style.setProperty('--y', String(Math.floor(index / SPRITE_COLUMNS) / (SPRITE_ROWS - 1)));
    last.dataset.shown = '';
  };

  const draw = (elapsed: number): void => {
    const seconds = Math.max(0, elapsed);
    let stored = 0;
    let newest = -1;
    let newestAt = -1;
    tiles.forEach((tile, index) => {
      const state = tileStateAt(seconds, index);
      if (state === 'stored') {
        stored += 1;
        const at = frames[index]?.stored ?? 0;
        if (at >= newestAt) {
          newestAt = at;
          newest = index;
        }
      }
      if (tileStates[index] !== state) {
        tileStates[index] = state;
        tile.dataset.state = state;
      }
    });

    const event = eventAt(seconds);
    clock.textContent = seconds.toFixed(1);
    count.textContent = String(stored);
    stateLabel.textContent = elapsed < 0 ? 'no job yet' : (event?.state ?? 'submitted');
    status.textContent = elapsed < 0 ? PREROLL_TEXT : (event?.text ?? '');
    root.style.setProperty('--t', seconds.toFixed(2));
    if (pair) {
      pair.dataset.step = String(briefStepAt(elapsed));
    }

    if (newest >= 0) {
      showFrame(newest);
      chip.textContent = `berd preview: frame ${newest + 1}, the last one stored`;
    } else {
      delete last.dataset.shown;
      chip.textContent = 'no frame stored yet';
    }
  };

  const mark = (index: number): void => {
    if (index === playing) {
      return;
    }
    if (playing >= 0) {
      delete tiles[playing]?.dataset.playing;
    }
    playing = index;
    if (index >= 0) {
      const tile = tiles[index];
      if (tile) {
        tile.dataset.playing = '';
      }
    }
  };

  const follow = (): void => {
    if (!done || video.paused) {
      return;
    }
    mark(Math.floor(video.currentTime * VIDEO_FRAME_RATE) % FRAMES);
    requestAnimationFrame(follow);
  };

  const playVideo = (): void => {
    if (!done || !visible || reduced.matches || picked >= 0) {
      return;
    }
    void video
      .play()
      .then(follow)
      .catch(() => undefined);
  };

  const unpick = (): void => {
    if (picked < 0) {
      return;
    }
    delete tiles[picked]?.dataset.picked;
    picked = -1;
    delete root.dataset.picking;
    chip.textContent = VIDEO_CHIP;
    playVideo();
  };

  const pick = (index: number): void => {
    const tile = tiles[index];
    if (!done || !tile || index === picked) {
      return;
    }
    if (picked >= 0) {
      delete tiles[picked]?.dataset.picked;
    }
    picked = index;
    video.pause();
    mark(-1);
    tile.dataset.picked = '';
    root.dataset.picking = '';
    showFrame(index);
    chip.textContent = `berd preview --frame ${index + 1}`;
  };

  const finish = (): void => {
    done = true;
    draw(TOTAL_SECONDS);
    root.dataset.done = '';
    chip.textContent = VIDEO_CHIP;
    if (reduced.matches) {
      video.controls = true;
      return;
    }
    playVideo();
  };

  const tick = (now: number): void => {
    const seconds = Math.min(TOTAL_SECONDS, ((now - startedAt) / 1000) * SPEED - PREROLL_SECONDS);
    if (seconds >= TOTAL_SECONDS) {
      finish();
      return;
    }
    draw(seconds);
    handle = requestAnimationFrame(tick);
  };

  const run = (): void => {
    cancelAnimationFrame(handle);
    unpick();
    done = false;
    started = true;
    delete root.dataset.done;
    video.pause();
    video.currentTime = 0;
    mark(-1);
    if (reduced.matches) {
      finish();
      return;
    }
    startedAt = performance.now();
    draw(-PREROLL_SECONDS);
    handle = requestAnimationFrame(tick);
  };

  root.dataset.live = '';
  video.controls = false;
  if (reduced.matches) {
    finish();
  } else {
    draw(-PREROLL_SECONDS);
  }

  replay.addEventListener('click', run);

  tiles.forEach((tile, index) => {
    tile.addEventListener('pointerenter', (event) => {
      if (event.pointerType === 'mouse') {
        pick(index);
      }
    });
    tile.addEventListener('click', () => {
      if (picked === index) {
        unpick();
      } else {
        pick(index);
      }
    });
  });
  sheet.addEventListener('pointerleave', (event) => {
    if (event.pointerType === 'mouse') {
      unpick();
    }
  });

  const observer = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        visible = entry.isIntersecting;
        if (visible && !started) {
          run();
        } else if (visible) {
          playVideo();
        } else {
          video.pause();
        }
      }
    },
    { threshold: 0.25 },
  );
  observer.observe(root);
}

const job = document.querySelector<HTMLElement>('[data-job]');
if (job) {
  startJob(job);
}
