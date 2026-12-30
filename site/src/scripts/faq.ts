// Opens and closes the questions of the front page with the easing of the
// buttons (.pill in styles/new.css). Without this script, and for a reader who
// asks for less motion, they open and close at once.
const EASING = 'cubic-bezier(0.2, 0, 0, 1)';
const DURATION_MS = 320;

const calm = window.matchMedia('(prefers-reduced-motion: reduce)');

for (const question of document.querySelectorAll<HTMLDetailsElement>('.question')) {
  const summary = question.querySelector('summary');
  const answer = question.querySelector<HTMLElement>('.answer');
  if (!summary || !answer) {
    continue;
  }
  let running: Animation | null = null;

  summary.addEventListener('click', (event) => {
    if (calm.matches) {
      return;
    }
    event.preventDefault();
    const opening = !question.open || question.classList.contains('question--closing');
    // A click in the middle of a move turns it round from where it is.
    const from = question.open ? answer.getBoundingClientRect().height / scaleOf(answer) : 0;
    const seen = question.open ? getComputedStyle(answer).opacity : '0';
    running?.cancel();
    question.open = true;
    question.classList.toggle('question--closing', !opening);
    const move = answer.animate(
      [
        { height: `${String(from)}px`, opacity: seen },
        {
          height: `${String(opening ? answer.scrollHeight : 0)}px`,
          opacity: opening ? '1' : '0',
        },
      ],
      { duration: DURATION_MS, easing: EASING, fill: 'forwards' },
    );
    running = move;
    move.onfinish = () => {
      if (!opening) {
        question.open = false;
        question.classList.remove('question--closing');
      }
      move.cancel();
      running = null;
    };
  });
}

// The question grows a little under the pointer, and its answer with it.
function scaleOf(element: HTMLElement): number {
  return element.offsetWidth ? element.getBoundingClientRect().width / element.offsetWidth : 1;
}

export {};
