// The film starts in an empty square, so the page has no poster: the whole pile
// would flash up before the first piece falls. The pile is shown only where the
// film does not start by itself: to a reader who prefers less motion, who can
// choose to play it, and where the browser refuses to play or load it.
// Scrolling away and back respects a manual pause.
const film = document.querySelector<HTMLVideoElement>('.picture video');
const toggle = document.querySelector<HTMLButtonElement>('.picture button');

if (film && toggle) {
  // WebKit needs HEVC for transparent video. Other browsers can decode
  // HEVC without its alpha channel, so give them the VP9 version.
  const webkit = 'webkitSupportsPresentationMode' in film;
  const hevc = webkit && film.canPlayType('video/mp4; codecs="hvc1"');
  const address = (end: string): string => `${film.dataset.film}${end}?v=${film.dataset.version}`;
  // Two sizes: 1080 pixels across is enough for a phone and most laptops.
  const across = (film.parentElement?.clientWidth ?? 0) * window.devicePixelRatio;
  film.src = address(`${across > 1200 ? '' : '-1080'}.${hevc ? 'mp4' : 'webm'}`);

  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let wantsPlay = !motion.matches;
  let visible = false;

  const showPile = (): void => {
    film.poster = address('.webp');
  };
  if (motion.matches) {
    showPile();
  } else {
    // The opening gives the film a head start. It waits for the page to load
    // first, because the name waits for that before it lands.
    const fetchFilm = (): void => {
      film.preload = 'auto';
    };
    if (document.readyState === 'complete') {
      fetchFilm();
    } else {
      window.addEventListener('load', fetchFilm, { once: true });
    }
  }

  const update = (): void => {
    if (wantsPlay && visible && !document.hidden) {
      void film.play().catch((error: unknown) => {
        // A browser can refuse autoplay. A tap can still start the film. A
        // pause before the film has loaded also ends up here, but is no refusal.
        if (error instanceof DOMException && error.name === 'NotAllowedError') {
          showPile();
        }
      });
    } else {
      film.pause();
    }
  };

  toggle.hidden = false;
  toggle.addEventListener('click', () => {
    wantsPlay = film.paused;
    update();
  });
  const label = (): void => {
    const action = film.paused ? 'Play' : 'Pause';
    toggle.setAttribute('aria-label', `${action} falling berdCloud letters`);
  };
  film.addEventListener('play', label);
  film.addEventListener('pause', label);
  film.addEventListener('error', () => {
    showPile();
    toggle.hidden = true;
  });
  motion.addEventListener('change', () => {
    wantsPlay = !motion.matches;
    update();
  });
  document.addEventListener('visibilitychange', update);
  new IntersectionObserver(([entry]) => {
    visible = Boolean(entry?.isIntersecting);
    update();
  }).observe(film);
}
