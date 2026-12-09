import {enableOrbPlay} from '/call/static/orb-play.js';

const welcome = document.querySelector('.welcome');
if (welcome) {
  const orbButton = welcome.querySelector('.orb__button');
  enableOrbPlay(orbButton, welcome);
  orbButton.addEventListener('click', () => welcome.querySelector('.btn--call').click());
}

const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
document.querySelectorAll('.show-info, .show-phone').forEach(button => {
  const target = document.getElementById(button.getAttribute('aria-controls'));
  button.addEventListener('click', () => {
    target.focus({ preventScroll: true });
    target.scrollIntoView({ behavior: reduceMotion.matches ? 'instant' : 'smooth', block: 'start' });
  });
});
