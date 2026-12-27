// The plain project and builder pages are only rewritten when their facts change, so the date of the data is added here.
fetch(new URL('data/asof.json', document.currentScript.src)).then(r => r.json()).then(({ date }) => {
  const at = document.getElementById('asof'), d = new Date(`${date}T12:00:00`);
  if (at && !isNaN(d)) at.textContent = `, last on ${d.toLocaleDateString('en-CA', { year: 'numeric', month: 'short', day: 'numeric' })}`;
}).catch(() => {});

// The More menu closes when something else is tapped, or with Esc.
const more = document.querySelector('.more-tabs');
if (more) {
  document.addEventListener('click', e => { if (!more.contains(e.target)) more.open = false; });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && more.open) { more.open = false; more.querySelector('summary').focus(); } });
}

// Sort a table by the column whose heading is tapped: names from A, numbers from the largest, then the other way. Blanks stay last.
for (const table of document.querySelectorAll('table[data-sort]')) {
  const heads = [...table.tHead.rows[0].cells], body = table.tBodies[0];
  const value = (row, i) => i ? (row.cells[i].dataset.v === undefined ? null : +row.cells[i].dataset.v) : row.cells[0].textContent.replace(/^The /, '');
  heads.forEach((th, i) => th.querySelector('button').addEventListener('click', () => {
    const now = th.getAttribute('aria-sort'), up = now ? now === 'descending' : !i;
    heads.forEach(h => h.removeAttribute('aria-sort'));
    th.setAttribute('aria-sort', up ? 'ascending' : 'descending');
    body.append(...[...body.rows].sort((a, b) => {
      const x = value(a, i), y = value(b, i);
      if (x === null || y === null) return (x === null) - (y === null);
      return (i ? x - y : x.localeCompare(y, 'en')) * (up ? 1 : -1);
    }));
  }));
  heads[0].setAttribute('aria-sort', 'ascending');
}
