/* Progressive enhancement: native details and form checkboxes work without JS. */
(function () {
  "use strict";
  function enhance(root) {
    const families = Array.from(root.querySelectorAll("[data-sensory-family]"));
    const search = root.querySelector("[data-sensory-search]");
    const count = root.querySelector("[data-sensory-count]");
    const empty = root.querySelector("[data-sensory-empty]");
    const selected = () => Array.from(root.querySelectorAll('input[name="descriptor_ids"]:checked'));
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
    root.addEventListener("change", updateCount);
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
  }
  document.querySelectorAll("[data-sensory-wheel]").forEach(enhance);
}());
