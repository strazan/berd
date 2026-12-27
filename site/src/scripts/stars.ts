// How many stars berd has on GitHub, asked for as the page opens, so the number
// is right without a new build. It is kept for the visit: GitHub answers a
// reader 60 times an hour. Without an answer the line reads "stars on GitHub".
const stars = document.querySelector<HTMLAnchorElement>('[data-stars]');

if (stars) {
  const key = 'berd-stars';

  const write = (count: number): void => {
    stars.textContent = `${count} ${count === 1 ? 'star' : 'stars'} on GitHub`;
  };

  const ask = async (): Promise<void> => {
    const answer = await fetch(`https://api.github.com/repos/${stars.dataset.stars}`);
    if (!answer.ok) {
      return;
    }
    const { stargazers_count: count } = (await answer.json()) as { stargazers_count?: unknown };
    if (typeof count === 'number') {
      write(count);
      sessionStorage.setItem(key, String(count));
    }
  };

  // The network can be gone and storage switched off: the line stays as it is.
  let kept: string | null = null;
  try {
    kept = sessionStorage.getItem(key);
  } catch {
    // Ask instead.
  }
  if (kept) {
    write(Number(kept));
  } else {
    ask().catch(() => undefined);
  }
}
