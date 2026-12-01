(() => {
  const cfg = window.TVW_RECIPE_BUILDER || {};
  const rowsWrap = document.getElementById("ingredientRows");
  const rowTemplate = document.getElementById("ingredientRowTemplate");
  const form = document.getElementById("recipeBuilderForm");
  const saveBtn = document.getElementById("saveRecipeBtn");
  const saveMeta = document.getElementById("saveMeta");
  const calcStatus = document.getElementById("calcStatus");
  const policyBox = document.getElementById("policyBox");
  const ratioField = document.getElementById("targetRatioField");
  const byLabel = new Map();
  const byId = new Map();
  let activeAcWrap = null;
  let searchTimer = null;
  let searchSeq = 0;
  let calcTimer = null;
  let calcSeq = 0;
  let lastHardStops = [];
  let submitting = false;

  const mkLabel = (f) => f.display_label || `${f.brand || "Unknown"} - ${f.name || `Flavor #${f.id}`} (#${f.id})`;
  const registerFlavor = (f) => {
    if (!f || !f.id) return;
    const id = Number(f.id);
    byId.set(id, f);
    byLabel.set(mkLabel(f).toLowerCase(), id);
  };
  for (const f of cfg.flavourCatalog || []) registerFlavor(f);

  const num = (v, d = 0) => {
    const x = Number(v);
    return Number.isFinite(x) ? x : d;
  };
  const fmt = (v) => num(v, 0).toFixed(2);

  const syncHiddenCalc = () => {
    document.getElementById("calcTargetMlHidden").value = document.getElementById("calcTargetMl").value;
    document.getElementById("calcTargetNicHidden").value = document.getElementById("calcTargetNic").value;
    document.getElementById("calcPgRatioHidden").value = document.getElementById("calcPgRatio").value;
    document.getElementById("calcVgRatioHidden").value = document.getElementById("calcVgRatio").value;
    document.getElementById("calcNicBaseHidden").value = document.getElementById("calcNicBase").value;
    document.getElementById("calcNicCarrierHidden").value = document.getElementById("calcNicCarrier").value;
  };

  const queueCalc = () => {
    ++calcSeq;
    saveBtn.disabled = true;
    if (calcTimer) clearTimeout(calcTimer);
    calcTimer = setTimeout(runCalc, 120);
  };

  const parseFlavorId = (raw) => {
    const txt = String(raw || "").trim();
    if (!txt) return 0;
    const m = txt.match(/\(#(\d+)\)\s*$/);
    if (m) return Number(m[1]);
    return Number(byLabel.get(txt.toLowerCase()) || 0);
  };

  const closeFlavorMenu = (wrap) => {
    if (!wrap) return;
    const menu = wrap.querySelector(".tvw-flavor-ac-menu");
    const input = wrap.querySelector(".flavor-input");
    if (menu) {
      menu.classList.add("d-none");
      menu.innerHTML = "";
    }
    if (input) input.setAttribute("aria-expanded", "false");
    if (activeAcWrap === wrap) {
      clearTimeout(searchTimer);
      searchTimer = null;
      ++searchSeq;
      activeAcWrap = null;
    }
  };

  const updateRowBrand = (row, flavour) => {
    const badge = row.querySelector(".row-brand");
    const nameEl = row.querySelector(".ingredient-name");
    const brandEl = row.querySelector(".ingredient-brand");
    const brand = flavour?.brand || "—";
    badge.textContent = brand || "—";
    if (nameEl) nameEl.value = flavour?.name || "";
    if (brandEl) brandEl.value = flavour?.brand || "";
  };

  const usageControllers = new WeakMap();
  let reviewSteepSuggestion = null;
  const updateReviewSteep = () => {
    const plan = window.TVWFlavourUsage.steepPlan([...rowsWrap.querySelectorAll('.ingredient-row')].map(row =>
      ({percentage:row.querySelector('.ingredient-pct').value, knowledge:row.reviewKnowledge})));
    const box = document.getElementById('reviewSteepGuidance');
    reviewSteepSuggestion = plan.days;
    box.hidden = reviewSteepSuggestion === null;
    if (box.hidden) return;
    document.getElementById('reviewSteepText').textContent =
      reviewSteepSuggestion + ' days as a planning suggestion. Explicit guidance covers ' + plan.covered + ' of ' + plan.total + ' selected flavours. See each flavour’s reviewer guidance for ranges and sources.';
    document.getElementById('useReviewSteep').textContent = 'Use ' + reviewSteepSuggestion + ' days';
  };
  const renderReviewKnowledge = (row, knowledge, personalContribution) => {
    const hint = row.querySelector(".row-personal-contribution");
    if (hint) {
      hint.textContent = personalContribution || "";
      hint.hidden = !personalContribution;
    }
    row.reviewKnowledge = knowledge;
    const box = row.querySelector('.row-review-knowledge');
    const content = row.querySelector('.row-review-facts');
    content.replaceChildren();
    box.hidden = !knowledge?.observation_count;
    updateReviewSteep();
    if (box.hidden) return;
    const note = document.createElement('p');
    note.textContent = knowledge.review_count + ' matched reviews by ' + knowledge.reviewer_count + ' reviewers. Test conditions are not recipe recommendations.';
    content.append(note);
    for (const group of knowledge.groups) {
      const detail = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = group.label + ' · ' + group.facts.length;
      detail.append(summary);
      for (const fact of group.facts) {
        const entry = document.createElement('div');
        entry.className = 'my-3';
        const p = document.createElement('p');
        p.style.whiteSpace = 'pre-wrap'; p.style.overflowWrap = 'anywhere';
        p.textContent = fact.reviewer + ': ' + fact.evidence;
        const link = document.createElement('a');
        link.href = fact.source_url; link.target = '_blank'; link.rel = 'noopener noreferrer';
        link.textContent = 'Original source ↗';
        entry.append(p, link);
        if (group.kind === 'mix_percent' && Number.isFinite(fact.low) && fact.low > 0 && fact.low <= 100) {
          const use = document.createElement('button');
          use.type = 'button'; use.className = 'btn btn-sm btn-outline-info ms-2';
          use.textContent = 'Use ' + fact.low + '%' + (fact.low !== fact.high ? ' (low end of range)' : '');
          use.addEventListener('click', () => {
            const input = row.querySelector('.ingredient-pct');
            input.value = fact.low;
            input.dispatchEvent(new Event('input', {bubbles:true}));
          });
          entry.append(use);
        }
        detail.append(entry);
      }
      content.append(detail);
    }
  };
  document.getElementById('useReviewSteep').addEventListener('click', () => {
    if (reviewSteepSuggestion === null) return;
    const input = document.getElementById('steepDays');
    input.value = reviewSteepSuggestion;
    input.dispatchEvent(new Event('input', {bubbles:true}));
  });
  const fetchUsage = async (id) => {
    const response = await fetch(`/api/recipes/flavour-usage/${id}`, {
      credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'},
    });
    const body = await response.json();
    if (!response.ok || body.status !== 'success') throw new Error('Usage unavailable');
    return {...body.usage, knowledge:body.knowledge, personalContribution:body.personal_contribution};
  };
  const usageFor = (row) => {
    if (!usageControllers.has(row)) usageControllers.set(row, new window.TVWFlavourUsage(row, fetchUsage, () => { queueCalc(); updateReviewSteep(); }, renderReviewKnowledge));
    return usageControllers.get(row);
  };

  const selectFlavor = (wrap, flavour) => {
    const row = wrap.closest(".ingredient-row");
    const input = wrap.querySelector(".flavor-input");
    const idEl = row.querySelector(".ingredient-id");
    registerFlavor(flavour);
    input.value = mkLabel(flavour);
    idEl.value = String(flavour.id);
    updateRowBrand(row, flavour);
    usageFor(row).select(flavour.id);
    closeFlavorMenu(wrap);
    queueCalc();
  };

  const openFlavorMenu = (wrap) => {
    wrap.querySelector(".tvw-flavor-ac-menu").classList.remove("d-none");
    wrap.querySelector(".flavor-input").setAttribute("aria-expanded", "true");
  };

  const renderFlavorMessage = (wrap, message) => {
    const notice = document.createElement("div");
    notice.className = "tvw-flavor-ac-empty";
    notice.textContent = message;
    const menu = wrap.querySelector(".tvw-flavor-ac-menu");
    menu.removeAttribute("role");
    menu.replaceChildren(notice);
    openFlavorMenu(wrap);
  };

  const renderFlavorMenu = (wrap, query, items) => {
    if (!items.length) {
      renderFlavorMessage(wrap, "No flavours found for '" + query + "'.");
      if (cfg.flavourRequestUrl) {
        const url = new URL(cfg.flavourRequestUrl, window.location.href);
        url.searchParams.set("name", query);
        const requestLink = document.createElement("a");
        requestLink.className = "d-block mt-1 link-warning";
        requestLink.href = url.href;
        requestLink.target = "_blank";
        requestLink.rel = "noopener";
        requestLink.textContent = "Request a flavour";
        wrap.querySelector(".tvw-flavor-ac-empty").appendChild(requestLink);
      }
      return;
    }
    const menu = wrap.querySelector(".tvw-flavor-ac-menu");
    menu.setAttribute("role", "listbox");
    menu.replaceChildren();
    for (const f of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tvw-flavor-ac-item";
      btn.setAttribute("role", "option");
      btn.dataset.id = String(f.id);
      btn.textContent = (f.suggestion ? "Similar spelling: " : "") + mkLabel(f);
      btn.addEventListener("mousedown", (ev) => ev.preventDefault());
      btn.addEventListener("click", () => selectFlavor(wrap, f));
      menu.appendChild(btn);
    }
    openFlavorMenu(wrap);
  };

  const scheduleFlavorSearch = (wrap, input, delay) => {
    closeFlavorMenu(activeAcWrap);
    const query = input.value.trim();
    if (!query) return;

    activeAcWrap = wrap;
    const seq = ++searchSeq;
    const stillCurrent = () =>
      seq === searchSeq && activeAcWrap === wrap && wrap.isConnected
      && wrap.contains(document.activeElement) && input.value.trim() === query;

    const search = async () => {
      if (!stillCurrent()) return;
      try {
        const res = await fetch(`/api/recipes/flavour-search?q=${encodeURIComponent(query)}&limit=100`, {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
        });
        const body = await res.json();
        if (!stillCurrent()) return;
        if (!res.ok) throw new Error(body.message || "Search failed");
        const items = body.items || [];
        for (const f of items) registerFlavor(f);
        renderFlavorMenu(wrap, query, items);
      } catch (e) {
        if (stillCurrent()) renderFlavorMessage(wrap, e.message || "Search failed");
      }
    };

    if (delay) {
      searchTimer = setTimeout(() => {
        searchTimer = null;
        search();
      }, delay);
    } else {
      search();
    }
  };

  const onFlavorInput = (wrap, input) => {
    const row = wrap.closest(".ingredient-row");
    const idEl = row.querySelector(".ingredient-id");
    const id = parseFlavorId(input.value);
    idEl.value = id > 0 ? String(id) : "";
    if (id <= 0) updateRowBrand(row, null);
    usageFor(row).select(id);
    scheduleFlavorSearch(wrap, input, 120);
    queueCalc();
  };

  const wireFlavorAutocomplete = (row) => {
    const wrap = row.querySelector(".tvw-flavor-ac");
    const input = row.querySelector(".flavor-input");
    if (!wrap || !input) return;
    input.addEventListener("input", () => onFlavorInput(wrap, input));
    input.addEventListener("focus", () => scheduleFlavorSearch(wrap, input, 0));
    wrap.addEventListener("focusout", () => {
      setTimeout(() => {
        if (!wrap.contains(document.activeElement)) closeFlavorMenu(wrap);
      }, 150);
    });
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && activeAcWrap === wrap) {
        ev.preventDefault();
        closeFlavorMenu(wrap);
        return;
      }
      const menu = wrap.querySelector(".tvw-flavor-ac-menu");
      const items = Array.from(menu.querySelectorAll(".tvw-flavor-ac-item"));
      if (!items.length) return;
      const active = menu.querySelector(".tvw-flavor-ac-item.is-active");
      let idx = active ? items.indexOf(active) : -1;
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        idx = Math.min(items.length - 1, idx + 1);
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        idx = Math.max(0, idx - 1);
      } else if (ev.key === "Enter" && idx >= 0) {
        ev.preventDefault();
        const id = Number(items[idx].dataset.id || 0);
        if (id > 0 && byId.has(id)) selectFlavor(wrap, byId.get(id));
        return;
      } else {
        return;
      }
      items.forEach((el) => el.classList.remove("is-active"));
      if (idx >= 0) items[idx].classList.add("is-active");
    });
  };

  let pgVgSyncing = false;
  const clampPct = (n) => Math.max(0, Math.min(100, Number.isFinite(n) ? n : 0));

  const setRatioFromCalcInputs = () => {
    const pg = clampPct(num(document.getElementById("calcPgRatio").value, 30));
    const vg = clampPct(num(document.getElementById("calcVgRatio").value, 70));
    // Prefer complementary pair already maintained by input handlers.
    const pgNorm = Math.round(pg * 1000) / 1000;
    const vgNorm = Math.round((100 - pgNorm) * 1000) / 1000;
    ratioField.value = `${vgNorm}/${pgNorm}`;
    syncHiddenCalc();
  };

  const wireComplementaryPgVg = () => {
    const pgEl = document.getElementById("calcPgRatio");
    const vgEl = document.getElementById("calcVgRatio");
    if (!pgEl || !vgEl) return;
    pgEl.addEventListener("input", () => {
      if (pgVgSyncing) return;
      pgVgSyncing = true;
      const pg = clampPct(num(pgEl.value, 0));
      pgEl.value = String(pg);
      vgEl.value = String(Math.round((100 - pg) * 1000) / 1000);
      pgVgSyncing = false;
      setRatioFromCalcInputs();
      queueCalc();
    });
    vgEl.addEventListener("input", () => {
      if (pgVgSyncing) return;
      pgVgSyncing = true;
      const vg = clampPct(num(vgEl.value, 0));
      vgEl.value = String(vg);
      pgEl.value = String(Math.round((100 - vg) * 1000) / 1000);
      pgVgSyncing = false;
      setRatioFromCalcInputs();
      queueCalc();
    });
  };

  const initCalcInputsFromSavedRatio = () => {
    const raw = String(cfg.savedRatio || ratioField.value || "").trim();
    const m = raw.match(/^(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)$/);
    if (!m) return;
    const vg = Math.max(0, num(m[1], 70));
    const pg = Math.max(0, num(m[2], 30));
    document.getElementById("calcPgRatio").value = String(pg);
    document.getElementById("calcVgRatio").value = String(vg);
    syncHiddenCalc();
  };

  const buildRow = ({ ingredient_id = "", percent = "", name = "", brand = "" } = {}) => {
    rowsWrap.insertAdjacentHTML("beforeend", rowTemplate.innerHTML);
    const row = rowsWrap.lastElementChild;
    const input = row.querySelector(".flavor-input");
    const idEl = row.querySelector(".ingredient-id");
    const pctEl = row.querySelector(".ingredient-pct");
    const idNum = Number(ingredient_id || 0);
    if (idNum > 0 && byId.has(idNum)) {
      const f = byId.get(idNum);
      input.value = mkLabel(f);
      idEl.value = String(idNum);
      updateRowBrand(row, f);
    } else if (name) {
      input.value = name;
      updateRowBrand(row, { name, brand });
    }
    if (percent !== "" && percent != null) pctEl.value = String(percent);
    wireFlavorAutocomplete(row);
    usageFor(row).select(idNum, {autofill: false});
    return row;
  };

  const allRows = () => Array.from(rowsWrap.querySelectorAll(".ingredient-row"));
  const collectRows = () =>
    allRows().map((row) => ({
      ingredient_id: num(row.querySelector(".ingredient-id").value, 0),
      percent: num(row.querySelector(".ingredient-pct").value, 0),
      row,
    }));

  const applyRowOutputs = (rows, lineItems) => {
    let idx = 0;
    for (const r of rows) {
      const mlEl = r.row.querySelector(".row-out-ml");
      const gEl = r.row.querySelector(".row-out-g");
      const carrierEl = r.row.querySelector(".row-carrier");
      const valid = r.ingredient_id > 0 && r.percent > 0;
      if (!valid) {
        mlEl.textContent = "0.00";
        gEl.textContent = "0.00";
        if (carrierEl) carrierEl.textContent = "—";
        continue;
      }
      const li = lineItems[idx++];
      mlEl.textContent = fmt(li?.ml);
      gEl.textContent = fmt(li?.grams);
      if (carrierEl) carrierEl.textContent = li?.carrier_label || "PG (assumed)";
    }
  };

  const setCompositionBar = (pct) => {
    const pg = Math.max(0, num(pct.pg, 0));
    const vg = Math.max(0, num(pct.vg, 0));
    const flv = Math.max(0, num(pct.flavor, 0));
    const nic = Math.max(0, num(pct.nicotine, 0));
    const barPg = document.getElementById("barPg");
    const barVg = document.getElementById("barVg");
    const barFlv = document.getElementById("barFlv");
    const barNic = document.getElementById("barNic");
    barPg.style.width = `${pg}%`;
    barVg.style.width = `${vg}%`;
    barFlv.style.width = `${flv}%`;
    barNic.style.width = `${nic}%`;
    barPg.textContent = pg >= 8 ? `PG ${fmt(pg)}%` : "PG";
    barVg.textContent = vg >= 8 ? `VG ${fmt(vg)}%` : "VG";
    barFlv.textContent = flv >= 8 ? `Flavour ${fmt(flv)}%` : "Flavour";
    barNic.textContent = nic >= 8 ? `Nicotine ${fmt(nic)}%` : "Nicotine";
  };

  const updateSaveState = (hardStops, validRows) => {
    lastHardStops = hardStops || [];
    const pg = num(document.getElementById("calcPgRatio").value, 0);
    const vg = num(document.getElementById("calcVgRatio").value, 0);
    const ratioBad = Math.abs(pg + vg - 100) > 0.01;
    const blocked = lastHardStops.length > 0 || !validRows || ratioBad;
    if (submitting) return;
    saveBtn.disabled = blocked;
    if (blocked) {
      saveBtn.setAttribute("aria-disabled", "true");
      if (lastHardStops.length) {
        saveMeta.textContent = lastHardStops[0];
      } else if (!validRows) {
        saveMeta.textContent = "Add at least one flavour with a percentage.";
      } else if (ratioBad) {
        saveMeta.textContent = "PG and VG must add up to 100%.";
      } else {
        saveMeta.textContent = "Fix validation issues before saving.";
      }
    } else {
      saveBtn.removeAttribute("aria-disabled");
      saveMeta.textContent = "Ready to save.";
    }
  };

  const setTotals = (res) => {
    const t = res?.totals || {};
    const finished = res?.finished_composition || {};
    document.getElementById("summaryTotalPct").textContent = `${fmt(t.total_flavor_percent)}%`;
    document.getElementById("summaryFlvMl").textContent = fmt(t.flavor_ml);
    document.getElementById("summaryPgMl").textContent = `${fmt(t.pg_ml)} ml`;
    document.getElementById("summaryVgMl").textContent = `${fmt(t.vg_ml)} ml`;
    document.getElementById("summaryTotalMl").textContent = `${fmt(t.total_mix_ml)} ml`;
    const finalEl = document.getElementById("summaryFinalRatio");
    if (finalEl) {
      const label = t.final_ratio_label || finished.final_ratio_label;
      if (label) {
        const warn = t.ratio_achievable === false || finished.ratio_achievable === false;
        finalEl.textContent = warn ? `${label} (target not reachable)` : label;
      } else {
        finalEl.textContent = "—";
      }
    }
    const noteWrap = document.getElementById("summaryCarrierNoteWrap");
    const noteEl = document.getElementById("summaryCarrierNote");
    const diag = res?.carrier_diagnostics || {};
    if (noteWrap && noteEl) {
      if (diag.note) {
        noteEl.textContent = diag.note;
        noteWrap.classList.remove("d-none");
      } else {
        noteEl.textContent = "—";
        noteWrap.classList.add("d-none");
      }
    }
    setCompositionBar(res?.composition_pct || {});
  };

  const runCalc = async () => {
    const rows = collectRows();
    const validRows = rows.some((r) => r.ingredient_id > 0 && r.percent > 0);
    syncHiddenCalc();
    setRatioFromCalcInputs();
    const payload = {
      target_ml: num(document.getElementById("calcTargetMl").value, 60),
      target_nic_mg_ml: num(document.getElementById("calcTargetNic").value, 3),
      nic_base_mg_ml: num(document.getElementById("calcNicBase").value, 100),
      pg_ratio: num(document.getElementById("calcPgRatio").value, 30),
      vg_ratio: num(document.getElementById("calcVgRatio").value, 70),
      nicotine_carrier: document.getElementById("calcNicCarrier").value || "PG",
      rows: rows.map((r) => ({ ingredient_id: r.ingredient_id, percent: r.percent })),
    };
    const requestSeq = ++calcSeq;
    calcStatus.textContent = "Calculating…";
    try {
      const response = await fetch("/api/recipes/live-calc", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const body = await response.json();
      if (requestSeq !== calcSeq) return;
      if (!response.ok) throw new Error(body.message || "Calculation failed");
      const result = body.result || {};
      setTotals(result);
      applyRowOutputs(rows, result.line_items || []);
      const hardStops = (result.policy || {}).hard_stops || [];
      window.PolicyFeedback.render(policyBox, result.policy || {}, {
        tone: "tvw",
        warnLead: "Review before saving:",
      });
      calcStatus.textContent = "Recipe summary updated";
      updateSaveState(hardStops, validRows);
    } catch (e) {
      if (requestSeq !== calcSeq) return;
      window.PolicyFeedback.clear(policyBox);
      calcStatus.textContent = e.message || "Calculation error";
      updateSaveState([e.message || "Calculation error"], validRows);
    }
  };

  const addFlavour = () => {
    buildRow();
    queueCalc();
  };

  document.getElementById("addFlavourBtn").addEventListener("click", addFlavour);
  document.getElementById("addFlavourBtnBottom").addEventListener("click", addFlavour);

  rowsWrap.addEventListener("click", (e) => {
    if (e.target.classList.contains("remove-row")) {
      const row = e.target.closest(".ingredient-row");
      if (row) {
        closeFlavorMenu(row.querySelector(".tvw-flavor-ac"));
        row.remove();
      }
      updateReviewSteep();
      if (!allRows().length) buildRow();
      queueCalc();
    }
  });

  rowsWrap.addEventListener("input", (e) => {
    if (e.target.classList.contains("ingredient-pct")) { queueCalc(); updateReviewSteep(); }
  });

  rowsWrap.addEventListener("blur", (e) => {
    const row = e.target.closest(".ingredient-row");
    if (!row || !e.target.classList.contains("flavor-input")) return;
    const id = parseFlavorId(e.target.value);
    row.querySelector(".ingredient-id").value = id > 0 ? String(id) : "";
    if (id > 0 && byId.has(id)) {
      const f = byId.get(id);
      e.target.value = mkLabel(f);
      updateRowBrand(row, f);
      usageFor(row).select(id);
    } else {
      usageFor(row).select(0);
    }
    queueCalc();
  }, true);

  ["calcTargetMl", "calcTargetNic", "calcNicBase", "calcNicCarrier"].forEach((id) => {
    const el = document.getElementById(id);
    el.addEventListener("input", queueCalc);
    el.addEventListener("change", queueCalc);
  });
  wireComplementaryPgVg();

  form.addEventListener("submit", (e) => {
    setRatioFromCalcInputs();
    syncHiddenCalc();
    if (saveBtn.disabled || lastHardStops.length) {
      e.preventDefault();
      return;
    }
    if (submitting) {
      e.preventDefault();
      return;
    }
    submitting = true;
    saveBtn.disabled = true;
    saveBtn.textContent = cfg.mode === "edit" ? "Saving…" : "Creating recipe…";
  });

  const initialRows = cfg.initialRows || [];
  if (initialRows.length) {
    initialRows.forEach((x) => buildRow(x));
  } else {
    buildRow();
  }
  // Prefer persisted calc_* from form_values when editing; else derive from saved VG/PG ratio.
  const hasSavedCalc =
    cfg.formValues &&
    (cfg.formValues.calc_pg_ratio != null || cfg.formValues.calc_target_ml != null);
  if (!hasSavedCalc) {
    initCalcInputsFromSavedRatio();
  }
  setRatioFromCalcInputs();
  queueCalc();

  window.TVWRestoreRecipeRows = (rows) => {
    rowsWrap.replaceChildren();
    for (const row of rows.slice(0,100)) {
      if (Number(row.ingredient_id)>0) registerFlavor({id:Number(row.ingredient_id),name:row.name,brand:row.brand});
      buildRow(row);
    }
    if (!allRows().length) buildRow();
    setRatioFromCalcInputs(); syncHiddenCalc(); queueCalc();
  };
  if (cfg.hasErrors) {
    const summary = document.getElementById("formErrorSummary");
    if (summary) summary.focus();
  }
})();
