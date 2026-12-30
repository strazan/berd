// How many stars berd has on GitHub, asked for while the page is in sight, so
// the number is right without a new build. When it grows, a notice flies across
// the page. The site asks GitHub for all its readers (public/_worker.js): GitHub
// answers one address only 60 times an hour, and an office shares one address.
// Without an answer the line keeps the number of the build.
const stars = document.querySelector<HTMLAnchorElement>('[data-stars]');

if (stars) {
  const key = 'berd-stars';
  const pause = 90_000;
  const still = window.matchMedia('(prefers-reduced-motion: reduce)');

  // The number is kept for the visit, so the next page starts with it.
  let count: number | null = null;
  let asked = 0;
  try {
    const kept = /^(\d+) (\d+)$/.exec(sessionStorage.getItem(key) ?? '');
    if (kept) {
      count = Number(kept[1]);
      asked = Number(kept[2]);
    }
  } catch {
    // Storage is switched off: ask instead.
  }

  const write = (): void => {
    if (count !== null) {
      stars.textContent = `${count} ${count === 1 ? 'star' : 'stars'} on GitHub`;
    }
  };

  const fly = (more: number): void => {
    const notice = document.createElement('p');
    notice.className = 'new-star';
    notice.setAttribute('role', 'status');
    notice.innerHTML =
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 1.8l3.1 6.6 7.2.9-5.3 5 1.4 7.1L12 17.9l-6.4 3.5 1.4-7.1-5.3-5 7.200-.9z"/></svg>';
    const words = document.createElement('span');
    notice.append(words);
    document.body.append(notice);
    // A screen reader speaks a status whose words change, not one that arrives.
    words.textContent = more === 1 ? 'new star on GitHub' : `${more} new stars on GitHub`;

    // In fast from the left, slow across the middle to be read, out fast.
    const away = (window.innerWidth + notice.offsetWidth) / 2 + 24;
    const at = (x: number, y: number, turn: number): string =>
      `translate(calc(-50% + ${x}px), ${y}px) rotate(${turn}deg)`;
    const flight = still.matches
      ? notice.animate({ opacity: [0, 1, 1, 0], offset: [0, 0.08, 0.92, 1] }, 4000)
      : notice.animate(
          [
            { transform: at(-away, 40, -7), easing: 'cubic-bezier(0.12, 0.75, 0.3, 1)' },
            { transform: at(-22, 0, -1.5), offset: 0.26, easing: 'linear' },
            {
              transform: at(22, -4, 1.5),
              offset: 0.76,
              easing: 'cubic-bezier(0.7, 0, 0.88, 0.25)',
            },
            { transform: at(away, -56, -7) },
          ],
          4200,
        );
    flight.onfinish = () => {
      notice.remove();
    };
  };

  const ask = async (): Promise<void> => {
    asked = Date.now();
    const answer = await fetch(`${import.meta.env.BASE_URL}stars.json`);
    if (!answer.ok) {
      return;
    }
    const { stars: now } = (await answer.json()) as { stars?: unknown };
    if (typeof now !== 'number') {
      return;
    }
    const more = count === null ? 0 : now - count;
    count = now;
    write();
    if (more > 0) {
      fly(more);
    }
    sessionStorage.setItem(key, `${count} ${asked}`);
  };

  // A page out of sight does not ask. It does at once when it is back.
  let timer = 0;
  const next = (): void => {
    window.clearTimeout(timer);
    if (document.hidden) {
      return;
    }
    const wait = asked + pause - Date.now();
    if (wait > 0) {
      timer = window.setTimeout(next, wait);
    } else {
      // The network can be gone: the line stays as it is until the next time.
      ask()
        .catch(() => undefined)
        .finally(next);
    }
  };

  write();
  next();
  document.addEventListener('visibilitychange', next);
}
