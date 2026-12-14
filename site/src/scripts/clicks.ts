// Clicks for the /new controls and opening (scripts/intro.ts). A soft tick for each
// letter typed, a rounder one for each step of the capital, and a low one as
// the name lands. They are made here from noise and a short tone, so that
// there is no sound file to load.
//
// A browser lets a page make sound only once the reader has clicked or typed
// on the site. Until then the clicks are left out and the intro plays without
// them. A click, a tap or a key during the intro lets the landing be heard.
// Escape does not count: browsers never take it as a go-ahead.

export type Click = 'cursor' | 'key' | 'capital' | 'last' | 'land' | 'hover' | 'press';

interface Voice {
  // A band of noise: its centre in Hz, its width as a Q, and how loud it is.
  band: number;
  q: number;
  noise: number;
  // A short tone under the noise, falling from one pitch to another, and how
  // loud it is.
  tone?: [from: number, to: number, gain: number];
  // How long the click rings, in seconds.
  ring: number;
}

const VOICES: Record<Click, Voice> = {
  hover: { band: 4100, q: 1.5, noise: 0.32, tone: [2160, 1560, 0.043], ring: 0.018 },
  press: { band: 1780, q: 1.15, noise: 0.82, tone: [870, 340, 0.175], ring: 0.035 },
  cursor: { band: 3800, q: 1.6, noise: 0.55, ring: 0.012 },
  key: { band: 3300, q: 1.3, noise: 0.8, tone: [1900, 1500, 0.05], ring: 0.018 },
  capital: { band: 2300, q: 1.1, noise: 0.75, tone: [1100, 700, 0.1], ring: 0.024 },
  last: { band: 2000, q: 1.1, noise: 0.85, tone: [950, 560, 0.14], ring: 0.03 },
  land: { band: 1300, q: 0.9, noise: 0.45, tone: [420, 170, 0.3], ring: 0.05 },
};

// How loud the clicks are, all together.
const LEVEL = 0.22;

// Every click differs a little, in pitch and in level, as keys do.
const VARY = 0.06;

const NOISE_S = 0.1;

function spread(): number {
  return 1 + (Math.random() * 2 - 1) * VARY;
}

function envelope(param: AudioParam, peak: number, at: number, end: number): void {
  param.setValueAtTime(0, at);
  param.linearRampToValueAtTime(peak, at + 0.0012);
  param.exponentialRampToValueAtTime(peak / 1000, end);
}

// The clicks, made on a context: each starts at a time on its clock.
export function voices(
  ctx: BaseAudioContext,
  out: AudioNode = ctx.destination,
): (click: Click, at: number) => void {
  const length = Math.ceil(ctx.sampleRate * NOISE_S);
  const noise = ctx.createBuffer(1, length, ctx.sampleRate);
  const samples = noise.getChannelData(0);
  for (let i = 0; i < length; i++) {
    samples[i] = Math.random() * 2 - 1;
  }

  return (click, at) => {
    const voice = VOICES[click];
    const end = at + voice.ring;
    const pitch = spread();
    const level = spread();

    const source = ctx.createBufferSource();
    source.buffer = noise;
    const band = ctx.createBiquadFilter();
    band.type = 'bandpass';
    band.frequency.value = voice.band * pitch;
    band.Q.value = voice.q;
    const gain = ctx.createGain();
    envelope(gain.gain, voice.noise * level, at, end);
    source.connect(band).connect(gain).connect(out);
    // From a different place in the noise each time.
    source.start(at, Math.random() * (NOISE_S - voice.ring - 0.01));
    source.stop(end + 0.005);

    if (voice.tone) {
      const [from, to, loud] = voice.tone;
      const tone = ctx.createOscillator();
      tone.frequency.setValueAtTime(from * pitch, at);
      tone.frequency.exponentialRampToValueAtTime(to * pitch, end);
      const toneGain = ctx.createGain();
      envelope(toneGain.gain, loud * level, at, end);
      tone.connect(toneGain).connect(out);
      tone.start(at);
      tone.stop(end + 0.005);
    }
  };
}

interface Sounds {
  // Plays a click now, if the page may make sound.
  play(click: Click): void;
  // Asks again to make sound: call it from a click, a tap or a key.
  wake(): void;
}

type Policy = 'allowed' | 'allowed-muted' | 'disallowed';

function sounds(): Sounds {
  let ctx: AudioContext | null = null;
  let make: ((click: Click, at: number) => void) | null = null;

  function open(): void {
    if (typeof AudioContext !== 'function') {
      return;
    }
    if (!ctx) {
      try {
        ctx = new AudioContext({ latencyHint: 'interactive' });
      } catch {
        return;
      }
      const master = ctx.createGain();
      master.gain.value = LEVEL;
      master.connect(ctx.destination);
      make = voices(ctx, master);
    }
    if (
      ctx.state === 'suspended' &&
      (!navigator.userActivation || navigator.userActivation.isActive)
    ) {
      ctx.resume().catch(() => undefined);
    }
  }

  // Where the browser says up front that the page may not make sound, the
  // context waits for a click or a key, so that it is not refused.
  const nav = navigator as Navigator & { getAutoplayPolicy?: (type: 'audiocontext') => Policy };
  if (nav.getAutoplayPolicy?.('audiocontext') !== 'disallowed') {
    open();
  }

  return {
    play(click) {
      // A first press can arrive while resume() is still pending. Never
      // queue the opening or hover sounds to play after a later gesture.
      if (click === 'press') {
        open();
      }
      if (
        ctx &&
        make &&
        (ctx.state === 'running' || (click === 'press' && navigator.userActivation?.isActive))
      ) {
        make(click, ctx.currentTime);
      }
    },
    // Asked only in the moment of a click, a tap or a key where the browser
    // can say so, since it refuses the context at any other time.
    wake() {
      if (!navigator.userActivation || navigator.userActivation.isActive) {
        open();
      }
    },
  };
}

export const sound = sounds();
