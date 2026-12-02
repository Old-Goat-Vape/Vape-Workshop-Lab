const matchLines = document.getElementById("match-lines");

matchLines.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-find-match]");
  if (!button) return;
  const card = button.closest(".card-body");
  const query = card.querySelector("input[type=search]").value.trim();
  const status = card.querySelector("[role=status]");
  if (query.length < 2) {
    status.textContent = "Enter at least two characters.";
    return;
  }
  button.disabled = true;
  try {
    const response = await fetch(matchLines.dataset.searchUrl + "?" + new URLSearchParams({q: query}));
    if (!response.ok) throw new Error();
    const results = await response.json();
    const select = card.querySelector("select");
    const current = select.selectedOptions[0].cloneNode(true);
    select.replaceChildren(new Option("Choose a match", ""));
    if (current.value) select.add(current);
    for (const result of results) {
      if (String(result.id) !== current.value) select.add(new Option(result.label, result.id));
    }
    select.value = current.value;
    status.textContent = results.length ? "Choose the exact item from the list above." : "No matching catalogue items.";
  } catch {
    status.textContent = "Catalogue search failed. Try again.";
  } finally {
    button.disabled = false;
  }
});

matchLines.addEventListener("change", (event) => {
  if (event.target.matches("select")) {
    event.target.closest(".card-body").querySelector("input[type=checkbox]").checked = false;
  }
});

const confirmExact = document.getElementById("confirm-exact-matches");
if (confirmExact) {
  confirmExact.hidden = false;
  confirmExact.addEventListener("click", () => {
    let confirmed = 0;
    for (const checkbox of matchLines.querySelectorAll("[data-exact-match]:not(:disabled):not(:checked)")) {
      const select = checkbox.closest(".card-body").querySelector("select");
      if (select && select.value !== checkbox.dataset.exactMatch) continue;
      checkbox.checked = true;
      confirmed += 1;
    }
    document.getElementById("match-confirmation").textContent = confirmed
      ? `${confirmed} exact match(es) selected. Save to apply.`
      : "No additional exact matches selected.";
  });
}
