(() => {
  const form = document.getElementById('batchMergeForm');
  const select = document.getElementById('selectBatch');
  if (!form || !select) return;
  const groups = [...form.querySelectorAll('input[name="group"]')];
  const update = () => {
    const count = groups.filter(g => g.checked).length;
    document.getElementById('batchSelection').textContent = `${count} groups selected (maximum 25).`;
    form.querySelector('button[type="submit"], button.btn-warning').disabled = count < 1 || count > 25;
  };
  select.addEventListener('click', () => { groups.forEach((g, i) => { g.checked = i < 25; }); update(); });
  document.getElementById('clearBatch').addEventListener('click', () => { groups.forEach(g => { g.checked = false; }); update(); });
  form.addEventListener('change', update);
  update();
})();
