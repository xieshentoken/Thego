/* Role-dependent STEP material and power inputs. */
const CadSetupTable = (() => {
  const roles = { "": "Unassigned", chip: "Chip", tim1: "TIM1", heatsink: "Design heatsink",
    fixed: "Fixed solid", fluid: "Coolant volume" };
  const columns = [
    ["design_z_max_mm", "Design Z limit", "mm", "Only tetrahedra at or below this STEP Z coordinate can contain diamond."],
    ["k", "Conductivity", "W/mK"], ["power_W", "Part power", "W"],
    ["kx", "Conductivity X", "W/mK"], ["ky", "Conductivity Y", "W/mK"], ["kz", "Conductivity Z", "W/mK"],
    ["emissivity", "Surface emissivity", ""], ["R_contact", "Contact R", "m²K/W"],
    ["thickness_mm", "TIM thickness", "mm"], ["composite_model", "Composite model", ""],
    ["k_Cu", "Matrix k", "W/mK"],
    ["k_d", "Diamond k", "W/mK", "Intrinsic diamond conductivity at the reference temperature. All models use this value for dense pure diamond at 100%."],
    ["d_um", "Particle diameter", "µm"],
    ["R_dc", "Filler interface R", "m²K/W"], ["rho_Cu", "Matrix density", "kg/m³"],
    ["rho_d", "Filler density", "kg/m³"], ["k_sample", "Sample k", "W/mK"], ["v_sample", "Sample filler fraction", ""],
    ["lfa_table", "LFA points", "v:k, …", "Enter measured v:k pairs up to the composite maximum. Pure diamond inserts use Diamond k independently."],
    ["rho", "Density", "kg/m³"], ["cp", "Specific heat", "J/kgK"],
    ["cp_Cu", "Matrix specific heat", "J/kgK"], ["cp_d", "Filler specific heat", "J/kgK"],
    ["viscosity_Pa_s", "Viscosity", "Pa·s"],
    ["porosity_max", "Ref. porosity", "", "Pore fraction at the diamond loading specified in Composite settings. Pure diamond inserts have zero porosity."],
  ];
  const canBeZero = new Set(["design_z_max_mm", "power_W", "R_contact", "thickness_mm", "R_dc", "porosity_max", "emissivity"]);
  const directional = new Set(["kx", "ky", "kz"]);
  const compositeModels = { particles: "Particle properties (HJ)", dem: "Particle properties (DEM)",
    sample: "Measured sample", lfa_table: "Measured table (LFA)" };
  const formatPairs = (rows) => (Array.isArray(rows) ? rows.map((r) => r.join(":")).join(", ") : "");
  function parsePairs(text) {
    if (!text.trim()) return null;
    const rows = text.split(/[,;\s]+/).filter(Boolean).map((item) => item.split(":").map(Number));
    return rows.every((r) => r.length === 2 && r.every(Number.isFinite) && r[0] >= 0 && r[0] <= 1 && r[1] > 0) ? rows : undefined;
  }

  function numeric(input, key, write) {
    input.addEventListener("input", () => {
      const number = input.valueAsNumber;
      const error = !canBeZero.has(key) && number === 0 ? "Enter a positive value."
        : key === "v_sample" && number >= 1 ? "Enter a fraction below 1." : "";
      input.setCustomValidity(error);
      if (input.validity.valid) write(input.value === "" ? null : number);
    });
  }

  function materialFields(part, defaults) {
    if (part.role === "fluid" && part.material?.viscosity_Pa_s != null) return part.material;
    const fields = defaults[part.role] || {};
    if (part.role !== "heatsink" || !["sample", "lfa_table"].includes(part.composite_model)) return fields;
    const particleFields = ["d_um", "R_dc"];
    const shared = Object.fromEntries(Object.entries(fields).filter(([key]) => !particleFields.includes(key)));
    return part.composite_model === "sample" ? { ...shared, k_sample: null, v_sample: null }
      : { ...shared, lfa_table: null };
  }

  function setCompositeModel(part, model) {
    part.composite_model = model;
    const unused = model === "sample" ? ["d_um", "R_dc"]
      : model === "lfa_table" ? ["d_um", "R_dc", "k_sample", "v_sample"] : ["k_sample", "v_sample"];
    for (const key of unused) delete part.material[key];
    if (model !== "lfa_table") delete part.lfa_table;
  }

  function options(select, choices) {
    select.replaceChildren(...Object.entries(choices).map(([value, text]) => new Option(text, value)));
  }

  function searchTerms(query) {
    return query.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  }

  function matchesPart(terms, name, role, profile) {
    const text = `${name} ${roles[role || ""] || ""} ${profile || ""}`.toLocaleLowerCase();
    return terms.every(term => text.includes(term));
  }

  function mount({ table, scroller, scrollControl, filter, count, empty, defaultsButton,
    onSelect, onChange, onRole, onProfile, assignment }) {
    let selected, materialDefaults;
    let profiles = [];
    const rows = new Map();
    const headers = new Map();
    const head = table.createTHead().insertRow();
    for (const [key, label, unit, description] of [["part", "STEP part"], ["role", "Role"], ["profile", "Material card"], ...columns]) {
      const cell = document.createElement("th");
      headers.set(key, cell);
      cell.scope = "col";
      cell.textContent = label;
      if (description) cell.title = description;
      if (unit) {
        const suffix = document.createElement("small");
        suffix.textContent = unit;
        cell.append(suffix);
      }
      head.append(cell);
    }
    const body = table.createTBody();

    function syncScrollPosition() {
      const position = Math.round(scroller.scrollLeft);
      const max = Number(scrollControl.max);
      scrollControl.value = position;
      scrollControl.setAttribute("aria-valuetext", `${max ? Math.round(100 * position / max) : 0}%`);
      scroller.toggleAttribute("data-scroll-x", position > 2);
      scroller.toggleAttribute("data-scroll-y", scroller.scrollTop > 2);
    }

    const observeScrollWidth = new ResizeObserver(() => {
      const max = scroller.scrollWidth - scroller.clientWidth;
      scrollControl.max = max;
      scrollControl.disabled = max === 0;
      syncScrollPosition();
    });
    observeScrollWidth.observe(scroller);
    observeScrollWidth.observe(table);
    scroller.addEventListener("scroll", syncScrollPosition, { passive: true });
    scrollControl.addEventListener("input", () => { scroller.scrollLeft = scrollControl.valueAsNumber; });

    function updateColumns() {
      for (const [key] of columns) {
        const cells = [...rows.values()].map(record => record.cells.get(key));
        const hidden = cells.every(cell => cell.classList.contains("step-unused"));
        headers.get(key).hidden = hidden;
        for (const cell of cells) cell.hidden = hidden;
      }
    }

    function updateDefaults() {
      const part = selected?.part;
      defaultsButton.disabled = !part || selected.row.hidden || !Object.entries(materialFields(part, materialDefaults))
        .some(([key, value]) => value != null && part.material[key] == null);
    }

    function filterRows() {
      const terms = searchTerms(filter.value);
      let shown = 0;
      for (const { row, solid, part, profile } of rows.values()) {
        row.hidden = !matchesPart(terms, solid.name, part.role, profile.selectedOptions[0]?.text);
        if (!row.hidden) shown++;
      }
      const label = terms.length ? `${shown} of ${rows.size} parts` : `${rows.size} ${rows.size === 1 ? "part" : "parts"}`;
      if (count.textContent !== label) count.textContent = label;
      empty.hidden = !terms.length || shown > 0;
      updateDefaults();
    }

    filter.addEventListener("input", () => {
      scroller.scrollTop = 0;
      filterRows();
    });

    function renderProfile({ solid, part, profile }) {
      const assigned = assignment(solid.id);
      const selectedID = assigned?.profile_id || assigned?.profile?.id || "";
      const label = item => [item.name, item.id.slice(0,6), item.description,
        item.varies_with_temperature ? "Temperature-dependent" : ""].filter(Boolean).join(" · ");
      profile.replaceChildren(new Option("Manual values", ""), new Option("Browse library…", "browse"),
        ...profiles.filter(p => (p.kind === "fluid") === (part.role === "fluid")).map(item => new Option(label(item), item.id)));
      if (selectedID && !profiles.some(item => item.id === selectedID)) {
        profile.add(new Option(`${assigned.name || assigned.profile?.name || "Saved card"} (unavailable)`, selectedID));
      }
      SelectLabel.fit(profile);
      profile.value = selectedID;
      profile.disabled = !part.role;
      if (part.bindings && selectedID) {
        const labels = [...new Set([...Object.values(part.bindings),...Object.values(assigned.legacy_sources||{})].map(v=>v.label))];
        profile.selectedOptions[0].text = labels.join(" + ") || "Manual values";
      }
      if (part.curves && selectedID) profile.selectedOptions[0].text += " · FEM curves";
      profile.title = selectedID ? profile.selectedOptions[0]?.text || "" :
        part.role === "heatsink" ? "Choose a card for the heatsink matrix" : "Choose a local material card";
    }

    function selectRow(id) {
      const previous = selected;
      selected = rows.get(id);
      if (previous !== selected) {
        if (previous) {
          previous.row.removeAttribute("data-selected");
          previous.name.setAttribute("aria-pressed", "false");
        }
        selected.row.dataset.selected = "";
        selected.name.setAttribute("aria-pressed", "true");
      }
      updateDefaults();
      onSelect(id);
    }

    function renderFields(record) {
      const { solid, part, cells, controls } = record;
      const fields = materialFields(part, materialDefaults);
      controls.clear();
      for (const [key, label, unit, description] of columns) {
        const cell = cells.get(key);
        const zLimit = key === "design_z_max_mm";
        const optional = (zLimit && part.role === "heatsink")
          || (key === "power_W" && ["chip", "fixed"].includes(part.role))
          || (directional.has(key) && ["chip", "tim1", "fixed"].includes(part.role))
          || (key === "emissivity" && part.role && part.role !== "fluid");
        const available = Object.hasOwn(fields, key) || optional
          || (key === "composite_model" && part.role === "heatsink");
        cell.classList.toggle("step-unused", !available);
        if (!available) {
          cell.textContent = "—";
          cell.setAttribute("aria-label", "Not applicable");
          continue;
        }
        cell.removeAttribute("aria-label");
        const fieldLabel = `${solid.name} · ${label}${unit ? ` (${unit})` : ""}`;
        if (key === "composite_model") {
          const model = document.createElement("select");
          model.className = "select";
          model.setAttribute("aria-label", fieldLabel);
          options(model, compositeModels);
          model.value = part.composite_model || "particles";
          model.addEventListener("change", () => {
            setCompositeModel(part, model.value);
            renderFields(record);
            updateColumns();
            cell.firstElementChild.focus();
            onChange();
          });
          cell.replaceChildren(model);
          continue;
        }
        if (key === "lfa_table") {
          const text = document.createElement("input");
          text.className = "input";
          text.setAttribute("aria-label", fieldLabel);
          text.title = description;
          text.placeholder = "0.3:520, 0.6:690";
          text.required = true;
          text.value = formatPairs(part.lfa_table);
          text.addEventListener("input", () => {
            const rows = parsePairs(text.value);
            text.setCustomValidity(rows === undefined ? "Enter v:k pairs, e.g. 0.3:520, 0.6:690." : "");
            if (rows === undefined) return;
            if (rows === null) delete part.lfa_table; else part.lfa_table = rows;
            updateDefaults();
          });
          cell.replaceChildren(text);
          controls.set(key, text);
          continue;
        }
        const input = document.createElement("input");
        input.className = "input num";
        input.type = "number";
        input.readOnly = part.role === "fluid" || Boolean(part.curves?.[key]);
        if (part.curves && directional.has(key)) input.disabled = true;
        input.step = "any";
        if (!zLimit) input.min = "0";
        if (["v_sample", "porosity_max", "emissivity"].includes(key)) input.max = "1";
        input.setAttribute("aria-label", fieldLabel);
        if (description) input.title = description;
        input.required = !optional && fields[key] == null;
        input.value = (zLimit || key === "power_W" ? part[key] : part.material[key]) ?? "";
        input.placeholder = zLimit ? "Whole part" : key === "power_W" ? (part.role === "chip" ? "Shared" : "0")
          : directional.has(key) ? "Use conductivity" : fields[key] ?? "";
        numeric(input, key, value => {
          if (zLimit || key === "power_W") part[key] = value;
          else {
            if (part.bindings) delete part.bindings[key];
            if (value === null) delete part.material[key];
            else part.material[key] = value;
          }
          updateDefaults();
        });
        cell.replaceChildren(input);
        controls.set(key, input);
      }
      updateDefaults();
    }

    function render(cfg, metadata) {
      body.replaceChildren();
      scroller.scrollLeft = 0;
      scroller.scrollTop = 0;
      filter.value = "";
      rows.clear();
      selected = null;
      materialDefaults = metadata?.material_defaults;
      filterRows();
      if (!metadata) return;
      for (const solid of metadata.solids) {
        const part = cfg.cad.parts[solid.id];
        part.material ??= {};
        const row = body.insertRow();
        row.dataset.entity = solid.id;
        const nameCell = document.createElement("th");
        nameCell.scope = "row";
        const name = document.createElement("button");
        name.type = "button";
        name.className = "step-part-name";
        name.textContent = solid.name;
        name.title = solid.name;
        name.setAttribute("aria-pressed", "false");
        const holder = document.createElement("div"), check = document.createElement("input");
        holder.className = "part-check";
        check.type = "checkbox";
        check.value = solid.id;
        check.setAttribute("aria-label", "Select " + solid.name);
        holder.append(check, name);
        nameCell.append(holder);
        row.append(nameCell);
        const role = document.createElement("select");
        role.className = "select";
        role.setAttribute("aria-label", `${solid.name} · Role`);
        options(role, roles);
        role.value = part.role || "";
        row.insertCell().append(role);
        const profile = document.createElement("select");
        profile.className = "select step-material-card";
        profile.setAttribute("aria-label", `${solid.name} · Material card`);
        row.insertCell().append(profile);
        const cells = new Map(columns.map(([key]) => [key, row.insertCell()]));
        const record = { row, solid, part, name, profile, cells, controls: new Map() };
        rows.set(solid.id, record);
        renderFields(record);
        renderProfile(record);
        row.addEventListener("click", () => selectRow(solid.id));
        row.addEventListener("focusin", () => selectRow(solid.id));
        role.addEventListener("change", () => {
          Object.assign(part, { role: role.value || null, material: {}, power_W: null, composite_model: "particles" });
          delete part.lfa_table;
          delete part.design_z_max_mm;
          onRole(solid.id);
          renderFields(record);
          renderProfile(record);
          updateColumns();
          filterRows();
          selectRow(solid.id);
          onChange();
        });
        profile.addEventListener("change", () => {
          selectRow(solid.id);
          onProfile(solid.id, profile.value);
        });
      }
      updateColumns();
      filterRows();
    }

    defaultsButton.addEventListener("click", () => {
      if (!selected || selected.row.hidden) return;
      const { part, controls } = selected;
      for (const [key, value] of Object.entries(materialFields(part, materialDefaults))) {
        if (value == null || part.material[key] != null) continue;
        part.material[key] = value;
        controls.get(key).value = value;
        controls.get(key).setCustomValidity("");
      }
      updateDefaults();
      onChange();
    });
    body.addEventListener("input", event => { if (event.target.matches("input")) onChange(); });
    return {
      render,
      visible(id) { return rows.has(id) && !rows.get(id).row.hidden; },
      locate(id) {
        const record = rows.get(id);
        if (!record) return;
        if (record.row.hidden) this.clearFilter();
        selectRow(id);
        record.name.scrollIntoView({block:"nearest"});
      },
      clearFilter() {
        filter.value = "";
        filterRows();
      },
      setProfiles(next) {
        profiles = next;
        rows.forEach(renderProfile);
        filterRows();
      },
      syncProfile(id) {
        const record = rows.get(id);
        if (record) renderProfile(record);
        filterRows();
      },
      needsReview(id) { return profiles.some(p=>p.id===id && (p.individual || p.varies_with_temperature)); },
      finishBatch() {
        updateColumns();
        filterRows();
      },
      updateMaterial(id, values, batch = false) {
        const record = rows.get(id);
        if (!record) return;
        record.part.material = values;
        renderFields(record);
        if (batch) renderProfile(record);
        else updateColumns();
      },
    };
  }
  return { mount, roles, options, numeric, materialFields, setCompositeModel, searchTerms, matchesPart };
})();
