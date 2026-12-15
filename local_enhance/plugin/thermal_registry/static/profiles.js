/* Reusable local thermal-property profiles. Inputs use SI units and kelvin. */
const StepThermalProfiles = (() => {
  const API = "/api/plugins/thermal_registry";
  const properties = [["k", "Conductivity (W/mK)"], ["rho", "Density (kg/m³)"], ["cp", "Specific heat (J/kgK)"]];
  const json = body => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const options = [["", "Keep existing"], ["constant", "Constant"], ["table", "T, value table"], ["polynomial", "Polynomial"]];
  const signature = item => JSON.stringify([
    item?.caseName, item?.partId, item?.part, item?.cfg.materials, item?.cfg.analysis,
    item?.cfg.plugins?.thermal_registry?.profiles?.[item.partId],
  ]);

  async function review(api, item, profileId) {
    const result = await api(`${API}/profiles/${profileId}/review`, json({
      case: item.caseName, part: item.partId, config: item.cfg,
    }));
    if (result.part !== item.partId || result.assignment.profile_id !== profileId) {
      throw new Error("The selected material card did not match the requested part.");
    }
    return result;
  }

  function apply(item, result) {
    if (item.part) delete item.part.curves;
    const modules = (item.cfg.plugins ??= {});
    const plugin = (modules.thermal_registry ??= { version: 1, parts: {} });
    (plugin.profiles ??= {})[item.partId] = result.assignment;
  }

  function localSupplement(entries, source) {
    if (!source) return undefined;
    return entries.find(({ supplier }) => supplier?.registry === source.registry &&
      supplier.ref === source.ref && supplier.hash === source.hash);
  }

  function mount({ call, catalog, bindDialog }) {
    const host = document.createElement("div");
    host.className = "step-registry material-editor-host";
    document.body.append(host);
    host.innerHTML = `
      <dialog class="case-dialog registry-dialog registry-dialog-card" id="thermal-card-dialog" data-thermal-editor aria-labelledby="thermal-card-title">
        <form class="registry-dialog-form" data-thermal-form autocomplete="off">
          <header class="registry-dialog-header">
            <h2 id="thermal-card-title" data-thermal-title>Create material card</h2>
          </header>
          <div class="registry-dialog-body">
            <div class="registry-controls">
              <label>Card name<input class="input" data-thermal-name maxlength="160" required autofocus></label>
              <label>Short description<input class="input" data-thermal-description maxlength="300"></label>
            </div>
            <div class="registry-controls">
              <label>Phase<select class="select" data-thermal-kind><option value="solid">Solid</option><option value="fluid">Liquid coolant</option></select></label>
              <label>Category<input class="input" data-thermal-category maxlength="64"></label>
            </div>
            <label>Source or fit notes<input class="input" data-thermal-evidence maxlength="2000" required></label>
            <details data-thermal-editor-source hidden>
              <summary>Thereg source</summary><p class="caption"></p>
            </details>
            <div class="thermal-property-list" data-thermal-properties></div>
            <details data-thermal-advanced><summary>Additional properties</summary><div class="lib-extras" data-thermal-extra></div></details>
            <p class="caption registry-dialog-status is-error" data-thermal-editor-error role="alert"></p>
          </div>
          <footer class="case-dialog-actions registry-dialog-actions">
            <button type="button" class="act" data-dialog-dismiss>Cancel</button>
            <button type="submit" class="act primary" data-thermal-save>Save card</button>
          </footer>
        </form>
      </dialog>
      `;
    const find = key => host.querySelector(`[data-thermal-${key}]`);
    let editing, editorSource, entries = [];

    const extra = new Map();
    const fields = {kx:"X k · W/mK", ky:"Y k · W/mK", kz:"Z k · W/mK", emissivity:"Emissivity",
      R_contact:"Contact R · m²K/W", thickness_mm:"TIM thickness · mm", k_d:"Diamond k · W/mK",
      rho_d:"Diamond ρ · kg/m³", cp_d:"Diamond Cp · J/kgK", d_um:"Particle size · µm",
      R_dc:"Interface R · m²K/W", porosity_max:"Porosity", k_sample:"Sample k · W/mK",
      v_sample:"Sample fraction", viscosity_Pa_s:"Viscosity · Pa·s"};
    for (const [key, text] of Object.entries(fields)) {
      const label = document.createElement("label"), input = document.createElement("input");
      Object.assign(input, {type:"number", min:"0", step:"any", className:"input"});
      label.append(text, input);
      extra.set(key, input);
      find("extra").append(label);
    }
    function syncKind() {
      const fluid = find("kind").value === "fluid";
      for (const [key, input] of extra) {
        input.disabled = input.parentElement.hidden = fluid !== (key === "viscosity_Pa_s");
        input.required = fluid && !input.disabled;
      }
      if (fluid) find("advanced").open = true;
    }
    find("kind").onchange = syncKind;
    const editorDialog = bindDialog(find("editor"), null, {
      onOpen() {
        const supplier = editing?.supplier ?? editorSource;
        find("kind").value = editing?.kind || "solid";
        find("kind").disabled = Boolean(supplier || editing?.id);
        find("category").value = editing?.category || "";
        for (const [key, input] of extra) input.value = editing?.extra?.[key] ?? "";
        find("advanced").open = Boolean(Object.keys(editing?.extra || {}).length);
        syncKind();
        find("name").value = editing?.name ?? editorSource?.name.slice(0, 160) ?? "";
        find("description").value = editing?.description ?? "";
        find("evidence").value = editing?.evidence ?? "";
        for (const [key, editor] of editors) editor.show(editing?.properties[key]);
        const label = find("editor-source");
        label.hidden = !supplier;
        label.open = false;
        label.querySelector("p").textContent = supplier ? supplier.title + " · " + supplier.ref : "";
        find("title").textContent = editorSource ? "Add thermal properties" : "Edit material card";
        if (!supplier && !editing) find("title").textContent = "Create material card";
        find("save").textContent = editing ? "Save new version" : "Save card";
        find("editor-error").textContent = "";
      },
    });

    const editors = new Map(properties.map(([key, label]) => {
      const editor = document.createElement("fieldset");
      editor.className = "thermal-property";
      editor.innerHTML = `
        <legend>${label}</legend>
        <label>Format<select class="select" data-thermal-format>${options.map(([value, name]) =>
          `<option value="${value}">${name}</option>`).join("")}</select></label>
        <label hidden><span data-thermal-help></span><textarea class="input" rows="2" data-thermal-values></textarea></label>
        <div class="thermal-range" hidden>
          <label>Reference (K)<input class="input" type="number" step="any" data-thermal-tref></label>
          <label>Minimum (K)<input class="input" type="number" step="any" data-thermal-low></label>
          <label>Maximum (K)<input class="input" type="number" step="any" data-thermal-high></label>
        </div>`;
      const field = name => editor.querySelector(`[data-thermal-${name}]`);
      const format = field("format"), data = field("values"), temp = [field("tref"), field("low"), field("high")];
      const help = {
        constant: "Value", table: "One T (K), value pair per line",
        polynomial: "c₀, c₁, … for c₀ + c₁(T − Tref) + c₂(T − Tref)² + c₃(T − Tref)³",
      };
      function layout() {
        field("help").textContent = help[format.value] ?? "";
        data.parentElement.hidden = !format.value;
        data.required = Boolean(format.value);
        editor.querySelector(".thermal-range").hidden = format.value !== "polynomial";
        for (const field of temp) field.required = format.value === "polynomial";
      }
      format.addEventListener("change", layout);
      find("properties").append(editor);
      layout();
      return [key, {
        read() {
          if (!format.value) return null;
          if (format.value === "constant") return { kind: "constant", value: Number(data.value.trim()) };
          if (format.value === "table") {
            const points = data.value.trim().split(/\r?\n/)
              .map(row => row.split(",").map(value => value.trim() ? Number(value) : null));
            return { kind: "table", points };
          }
          return { kind: "polynomial", coefficients: data.value.split(",").map(value => value.trim() ? Number(value) : null),
            reference_K: temp[0].valueAsNumber, range_K: temp.slice(1).map(input => input.valueAsNumber) };
        },
        show(curve) {
          format.value = curve?.kind ?? "";
          data.value = curve?.kind === "table" ? curve.points.map(point => point.join(", ")).join("\n")
            : curve?.kind === "polynomial" ? curve.coefficients.join(", ") : curve?.value ?? "";
          const bounds = [curve?.reference_K, ...(curve?.range_K ?? [])];
          temp.forEach((input, i) => { input.value = bounds[i] ?? ""; });
          layout();
        },
      }];
    }));

    async function list() {
      entries = await catalog();
    }
    async function supplement(source, button) {
      const saved = localSupplement(entries, source);
      const profile = saved ? await call(`/profiles/${saved.id}`) : null;
      if (!button.isConnected) return;
      editing = profile;
      editorSource = profile ? null : source;
      editorDialog.open(button);
    }
    find("form").addEventListener("submit", async event => {
      event.preventDefault();
      if (editorDialog.pending) return;
      find("editor-error").textContent = "";
      editorDialog.setBusy(true);
      find("save").disabled = true;
      let profile;
      try {
        const input = {
          name: find("name").value, description: find("description").value, evidence: find("evidence").value,
          properties: Object.fromEntries([...editors].map(([key, editor]) => [key, editor.read()])
            .filter(([, curve]) => curve)),
          kind: find("kind").value, category: find("category").value,
          extra: Object.fromEntries([...extra].filter(([, input]) => !input.disabled && input.value !== "")
            .map(([key, input]) => [key, input.valueAsNumber])),
          based_on: editing?.id ?? null,
        };
        if (editorSource) {
          const { registry, ref, hash } = editorSource;
          input.source_revision = { registry, ref, hash };
        }
        if (!Object.keys(input.properties).length) throw new Error("Enter at least one thermal property.");
        profile = await call("/profiles", json(input));
      } catch (error) {
        find("editor-error").textContent = error.message;
      } finally {
        editorDialog.setBusy(false);
        find("save").disabled = false;
      }
      if (!profile) return;
      editorDialog.close();
      host.dispatchEvent(new CustomEvent("material-saved", { bubbles: true, detail: profile }));
    });
    return { list, supplement, edit(profile, button) {
      editing = profile;
      editorSource = null;
      editorDialog.open(button);
    }, close: editorDialog.close };
  }

  return { mount, signature, review, apply, localSupplement };
})();
