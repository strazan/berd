const coverVideo = document.querySelector<HTMLVideoElement>('[data-cover-video]');
const calm = window.matchMedia('(prefers-reduced-motion: reduce)');

if (coverVideo && !calm.matches) {
  const watcher = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        void coverVideo.play().catch(() => undefined);
      } else {
        coverVideo.pause();
      }
    }
  });
  watcher.observe(coverVideo);
}
