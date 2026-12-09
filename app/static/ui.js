const root = document.documentElement;
const buttons = document.querySelectorAll('.fs-toggle button[data-fs]');
const sizes = ['0', '1', '2'];
const params = new URLSearchParams(location.search);

let storedSize;
try {
  storedSize = localStorage.getItem('hantong-fs');
} catch {
  // The setting still works on this page when browser storage is unavailable.
}

function applySize(size) {
  root.dataset.fs = size;
  buttons.forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.fs === size));
  });
}

applySize([params.get('fs'), storedSize].find(size => sizes.includes(size)) ?? '0');

buttons.forEach(button => button.addEventListener('click', () => {
  const size = button.dataset.fs;
  applySize(size);
  try {
    localStorage.setItem('hantong-fs', size);
  } catch {
    // Browser storage is optional.
  }
  if (params.has('fs')) {
    params.delete('fs');
    const url = new URL(location.href);
    url.searchParams.delete('fs');
    history.replaceState(history.state, '', url);
  }
}));

const settingsDialog = document.querySelector('#call-settings');
let pressedBackdrop = false;

document.querySelector('#open-settings').addEventListener('click', () => settingsDialog.showModal());
settingsDialog.addEventListener('pointerdown', event => {
  pressedBackdrop = event.target === settingsDialog;
});
settingsDialog.addEventListener('click', event => {
  if (pressedBackdrop && event.target === settingsDialog) settingsDialog.close();
  pressedBackdrop = false;
});
