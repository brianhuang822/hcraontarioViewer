// The plain project and builder pages are only rewritten when their facts change, so the date of the data is added here.
fetch(new URL('data/asof.json', document.currentScript.src)).then(r => r.json()).then(({ date }) => {
  const at = document.getElementById('asof'), d = new Date(`${date}T12:00:00`);
  if (at && !isNaN(d)) at.textContent = `, last on ${d.toLocaleDateString('en-CA', { year: 'numeric', month: 'short', day: 'numeric' })}`;
}).catch(() => {});
