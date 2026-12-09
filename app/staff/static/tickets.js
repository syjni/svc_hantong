const rows = document.querySelector('#ticket-rows');
const summary = document.querySelector('#ticket-summary');
const visibleCount = document.querySelector('#visible-ticket-count');
const updates = document.querySelector('#ticket-updates');
const visits = document.querySelector('#today-visits');
const handoffs = document.querySelector('#handoff-list');
document.querySelector('#status').addEventListener('change', event => event.target.form.requestSubmit());
const activeBadges = new Set();
let lastSnapshot = rows.innerHTML;
let loading = false;

// Stack urgent rows under the column headings without assuming a fixed row height.
function pinUrgentRows() {
  let offset = rows.closest('table').tHead.offsetHeight;
  for (const row of rows.querySelectorAll('.tcard--urgent')) {
    // Keep the remaining work queue reachable during a surge of urgent calls.
    const height = row.offsetHeight;
    row.style.top = offset + height <= window.innerHeight * 0.45 ? offset + 'px' : 'auto';
    offset += height;
  }
}
new ResizeObserver(pinUrgentRows).observe(rows);
window.addEventListener('resize', pinUrgentRows);
pinUrgentRows();

function setHighlight(id, highlighted) {
  const row = rows.querySelector(`[data-ticket-id="${CSS.escape(id)}"]`);
  if (!row) return;
  row.classList.toggle('is-new', highlighted);
  row.querySelector('.new-ticket-badge').hidden = !highlighted;
}

async function refreshTickets() {
  if (loading || document.hidden) return;
  loading = true;
  try {
    const response = await fetch(location.href, {cache: 'no-store'});
    if (!response.ok || response.redirected) return;
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const next = page.querySelector('#ticket-rows');
    if (!next) return;
    summary.innerHTML = page.querySelector('#ticket-summary').innerHTML;
    visibleCount.textContent = page.querySelector('#visible-ticket-count').textContent;
    for (const count of page.querySelectorAll('[data-status-count]')) {
      const current = document.querySelector(`[data-status-count="${CSS.escape(count.dataset.statusCount)}"]`);
      current.textContent = count.textContent;
    }
    const nextVisits = page.querySelector('#today-visits');
    if (visits.innerHTML !== nextVisits.innerHTML && !visits.contains(document.activeElement)) {
      visits.replaceChildren(...nextVisits.childNodes);
    }
    const nextHandoffs = page.querySelector('#handoff-list');
    if (handoffs.innerHTML !== nextHandoffs.innerHTML && !handoffs.contains(document.activeElement)) {
      handoffs.replaceChildren(...nextHandoffs.childNodes);
      handoffs.hidden = nextHandoffs.hidden;
    }
    if (next.innerHTML === lastSnapshot) return;

    const priorIds = new Set([...rows.querySelectorAll('[data-ticket-id]')].map(row => row.dataset.ticketId));
    const focused = rows.contains(document.activeElement)
      ? document.activeElement.closest('[data-ticket-id]')?.dataset.ticketId : null;
    const added = [...next.querySelectorAll('[data-ticket-id]')].map(row => row.dataset.ticketId)
      .filter(id => !priorIds.has(id));
    lastSnapshot = next.innerHTML;
    rows.replaceChildren(...next.childNodes);
    pinUrgentRows();
    if (focused) rows.querySelector(`[data-ticket-id="${CSS.escape(focused)}"] a`)?.focus({preventScroll: true});
    for (const id of added) {
      activeBadges.add(id);
      setTimeout(() => {
        activeBadges.delete(id);
        setHighlight(id, false);
      }, 4800);
    }
    for (const id of activeBadges) setHighlight(id, true);
    if (added.length) updates.textContent = `새 접수 ${added.length}건이 들어왔어요.`;
  } catch {
    // Leave the latest list visible and retry on the next poll.
  } finally {
    loading = false;
  }
}

setInterval(refreshTickets, 3000);
document.addEventListener('visibilitychange', refreshTickets);
