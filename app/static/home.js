const settings = document.querySelector('#home-settings');
document.querySelector('#open-settings').addEventListener('click', () => settings.showModal());

let pressedBackdrop = false;
settings.addEventListener('pointerdown', event => {
  pressedBackdrop = event.target === settings;
});
settings.addEventListener('click', event => {
  if (pressedBackdrop && event.target === settings) settings.close();
  pressedBackdrop = false;
});

const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
document.querySelectorAll('.show-info, .show-phone').forEach(button => {
  const target = document.getElementById(button.getAttribute('aria-controls'));
  button.addEventListener('click', () => {
    target.focus({ preventScroll: true });
    target.scrollIntoView({ behavior: reduceMotion.matches ? 'instant' : 'smooth', block: 'start' });
  });
});
