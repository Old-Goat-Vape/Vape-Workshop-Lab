(() => {
  const form = document.getElementById("shareSearchForm");
  const input = form.elements.q;
  const recipient = form.elements.recipient;
  const suggestions = document.getElementById("shareSuggestions");
  const status = document.getElementById("shareSearchStatus");
  let timer;
  let request;

  function clearSuggestions() {
    clearTimeout(timer);
    request?.abort();
    suggestions.replaceChildren();
    suggestions.hidden = true;
    status.textContent = "";
  }

  async function loadSuggestions(query) {
    const pending = new AbortController();
    request = pending;
    const url = new URL(form.dataset.suggestionsUrl, location.href);
    url.searchParams.set("q", query);

    try {
      const response = await fetch(url, { signal: pending.signal });
      if (!response.ok) throw new Error("Username search failed");
      const { matches } = await response.json();
      if (pending.signal.aborted) return;
      for (const mixer of matches) {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "list-group-item list-group-item-action w-100 py-2";
        button.textContent = mixer.username;
        button.addEventListener("click", () => {
          input.value = mixer.username;
          recipient.value = mixer.id;
          recipient.disabled = false;
          form.requestSubmit();
        });
        item.append(button);
        suggestions.append(item);
      }
      suggestions.hidden = !matches.length;
      status.textContent = matches.length
        ? "Choose a mixer to review their access."
        : "No matching usernames. Try another part of the name.";
    } catch {
      if (!pending.signal.aborted) status.textContent = "Suggestions are unavailable. Use Find user to search.";
    }
  }

  input.addEventListener("input", () => {
    recipient.disabled = true;
    clearSuggestions();
    const query = input.value.trim();
    if (query.length >= 2) timer = setTimeout(() => loadSuggestions(query), 200);
  });

  form.parentElement.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || (event.target !== input && !suggestions.contains(event.target))) return;
    clearSuggestions();
    input.focus();
  });
})();
