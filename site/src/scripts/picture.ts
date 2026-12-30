// The film fills the window: a wide one, and a tall one for a window that is
// higher than it is wide. It starts and ends in an empty frame, so that the name
// and the line behind it can be read before the letters bury them, and again
// once the floor has opened. A still of the first letters is shown only where the
// film does not start by itself: to a reader who prefers less motion, who can
// choose to play it, and where the browser refuses to play or load it. The line
// stays readable behind it. Scrolling away and back respects a manual pause.
const film = document.querySelector<HTMLVideoElement>('.hero video');
const toggle = document.querySelector<HTMLButtonElement>('.hero > button');

if (film && toggle) {
  // WebKit needs HEVC for transparent video. Other browsers can decode
  // HEVC without its alpha channel, so give them the VP9 version.
  const webkit = 'webkitSupportsPresentationMode' in film;
  const hevc = webkit && film.canPlayType('video/mp4; codecs="hvc1"');
  const upright = window.matchMedia('(max-aspect-ratio: 1/1)');
  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const address = (end: string): string =>
    `${film.dataset.film}-${upright.matches ? 'tall' : 'wide'}${end}?v=${film.dataset.version}`;
  let wantsPlay = !motion.matches;
  let visible = false;
  let still = false;

  const showStill = (): void => {
    still = true;
    film.poster = address('.webp');
  };
  const choose = (): void => {
    // The wide film has two sizes: 1600 pixels across is enough for a laptop
    // without a fine screen, and for a phone on its side.
    const across = film.clientWidth || window.innerWidth;
    const small = !upright.matches && across * window.devicePixelRatio <= 1760;
    film.src = address(`${small ? '-1600' : ''}.${hevc ? 'mp4' : 'webm'}`);
    if (still) {
      showStill();
    }
  };
  choose();

  if (motion.matches) {
    showStill();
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
          showStill();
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
    showStill();
    toggle.hidden = true;
  });
  motion.addEventListener('change', () => {
    wantsPlay = !motion.matches;
    update();
  });
  // A phone that is turned, or a window pulled past square, gets the other film.
  upright.addEventListener('change', () => {
    toggle.hidden = false;
    choose();
    update();
  });
  document.addEventListener('visibilitychange', update);
  new IntersectionObserver(([entry]) => {
    visible = Boolean(entry?.isIntersecting);
    update();
  }).observe(film);
}
