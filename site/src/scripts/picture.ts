// The poster shows the whole pile. A reader who prefers less motion can
// choose to play the film. Scrolling away and back respects a manual pause.
const film = document.querySelector<HTMLVideoElement>('.picture video');
const toggle = document.querySelector<HTMLButtonElement>('.picture button');

if (film && toggle) {
  // WebKit needs HEVC for transparent video. Other browsers can decode
  // HEVC without its alpha channel, so give them the VP9 version.
  const webkit = 'webkitSupportsPresentationMode' in film;
  const hevc = webkit && film.canPlayType('video/mp4; codecs="hvc1"');
  film.src = `${film.dataset.film}.${hevc ? 'mp4' : 'webm'}`;

  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let wantsPlay = !motion.matches;
  let visible = false;

  const update = (): void => {
    if (wantsPlay && visible && !document.hidden) {
      void film.play().catch(() => {
        // A browser can refuse autoplay. A tap can still start the film.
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
