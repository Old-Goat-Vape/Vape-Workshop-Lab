/* Progressive enhancement: native details and form checkboxes work without JS. */
(function () {
  "use strict";
  function enhance(root) {
    const families = Array.from(root.querySelectorAll("[data-sensory-family]"));
    const search = root.querySelector("[data-sensory-search]");
    const count = root.querySelector("[data-sensory-count]");
    const empty = root.querySelector("[data-sensory-empty]");
    const selected = () => Array.from(root.querySelectorAll('input[name="descriptor_ids"]:checked'));
    const editor = root.querySelector("[data-descriptor-editor]");
    const hidden = root.querySelector("[data-descriptor-details]");
    const list = root.querySelector("[data-descriptor-editor-list]");
    const template = root.querySelector("[data-descriptor-editor-template]");
    const panels = new Map();
    let saved = {};
    if (hidden) {
      try { saved = JSON.parse(hidden.value) || {}; } catch (_) { saved = {}; }
    }
    function saveDetails() {
      if (!hidden) return;
      const data = Object.create(null);
      panels.forEach((panel, key) => {
        const intensity = panel.querySelector("[data-editor-intensity]").value;
        const modifiers = Array.from(panel.querySelectorAll("[data-editor-modifier]:checked"), el => el.value);
        const detail = {};
        if (intensity) detail.intensity = Number(intensity);
        if (modifiers.length) detail.modifier_ids = modifiers;
        if (Object.keys(detail).length) data[key] = detail;
        const title = panel.querySelector("[data-editor-title]");
        const levelLabel = panel.querySelector("[data-editor-intensity]").selectedOptions[0].textContent;
        title.textContent = panel.dataset.label + (intensity ? " · " + levelLabel : "") +
          (modifiers.length ? " · " + modifiers.length + " modifier" + (modifiers.length === 1 ? "" : "s") : "");
      });
      hidden.value = JSON.stringify(data);
    }
    function syncEditor() {
      if (!editor || !hidden || !template || !list) return;
      const inputs = selected();
      const ids = new Set(inputs.map(input => input.value));
      panels.forEach((panel, key) => {
        if (!ids.has(key)) {
          panel.remove();
          panels.delete(key);
        }
      });
      inputs.forEach(input => {
        const key = input.value;
        if (panels.has(key)) return;
        const panel = template.content.firstElementChild.cloneNode(true);
        const detail = Object.prototype.hasOwnProperty.call(saved, key) ? saved[key] : {};
        panel.dataset.label = input.dataset.descriptorLabel || key;
        const intensity = panel.querySelector("[data-editor-intensity]");
        intensity.value = detail.intensity == null ? "" : String(detail.intensity);
        const modifiers = Array.isArray(detail.modifier_ids) ? detail.modifier_ids : [];
        panel.querySelectorAll("[data-editor-modifier]").forEach(el => { el.checked = modifiers.includes(el.value); });
        panel.addEventListener("change", saveDetails);
        list.appendChild(panel);
        panels.set(key, panel);
      });
      saved = {};
      editor.hidden = false;
      editor.querySelector("[data-descriptor-editor-empty]").hidden = inputs.length > 0;
      saveDetails();
    }
    function updateCount() {
      const n = selected().length;
      count.textContent = n + (n === 1 ? " characteristic selected" : " characteristics selected");
    }
    function restoreChecked() {
      selected().forEach(input => {
        let parent = input.parentElement;
        while (parent && parent !== root) {
          if (parent.tagName === "DETAILS") parent.open = true;
          parent = parent.parentElement;
        }
      });
    }
    function filter() {
      const query = search.value.trim().toLowerCase();
      let any = false;
      families.forEach(family => {
        const familyMatches = family.dataset.sensoryLabel.toLowerCase().includes(query);
        const branches = Array.from(family.querySelectorAll("[data-sensory-branch]"));
        // Visit descendants before parents, so an ancestor stays visible if a child matches.
        branches.reverse().forEach(branch => {
          const ownMatch = branch.dataset.sensoryLabel.toLowerCase().includes(query);
          const ancestorMatches = Array.from(branches).some(other =>
            other !== branch && other.contains(branch) &&
            other.dataset.sensoryLabel.toLowerCase().includes(query));
          const childMatches = Array.from(branch.querySelectorAll("[data-sensory-branch]"))
            .some(child => !child.hidden);
          branch.hidden = !!query && !(familyMatches || ownMatch || ancestorMatches || childMatches);
          if (query && !branch.hidden) {
            const childPanel = branch.querySelector("details[data-sensory-subbranch]");
            if (childPanel) childPanel.open = true;
          }
        });
        family.hidden = !!query && !familyMatches && !branches.some(branch => !branch.hidden);
        if (!family.hidden) {
          any = true;
          if (query) family.open = true;
        }
      });
      empty.hidden = any;
    }
    root.querySelector("[data-sensory-search-wrap]").hidden = false;
    search.addEventListener("input", filter);
    root.addEventListener("change", event => {
      if (event.target.matches('input[name="descriptor_ids"]')) {
        updateCount();
        syncEditor();
      }
    });
    root.querySelectorAll("[data-sensory-sector]").forEach(link => {
      link.addEventListener("click", event => {
        const id = link.getAttribute("href").slice(1);
        const family = families.find(item => item.id === id);
        if (!family) return;
        event.preventDefault();
        search.value = "";
        filter();
        family.open = true;
        family.querySelector("summary").focus();
        family.scrollIntoView({block: "nearest"});
      });
    });
    restoreChecked();
    updateCount();
    syncEditor();
  }
  document.querySelectorAll("[data-sensory-wheel]").forEach(enhance);
}());
