// The stars of the repository when the site is built: what the page says before
// its script has asked (src/scripts/stars.ts), and what the site answers when
// GitHub does not (public/_worker.js, which asks the same two in the same order).
export const repository = 'strazan/berd';

const sources: [address: string, field: string][] = [
  [`https://api.github.com/repos/${repository}`, 'stargazers_count'],
  [`https://img.shields.io/github/stars/${repository}.json`, 'value'],
];

async function ask(): Promise<number | null> {
  for (const [address, field] of sources) {
    try {
      const answer = await fetch(address, {
        headers: { 'User-Agent': 'berd.cloud' },
        signal: AbortSignal.timeout(4000),
      });
      const value = String(((await answer.json()) as Record<string, unknown>)[field]);
      if (answer.ok && /^\d+$/.test(value)) {
        return Number(value);
      }
    } catch {
      // No network, or no answer in time: ask the next.
    }
  }
  return null;
}

let asked: Promise<number | null> | undefined;

export function countStars(): Promise<number | null> {
  return (asked ??= ask());
}
