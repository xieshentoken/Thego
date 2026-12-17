/* STEP import, setup workspace lifecycle and persistence. */
const CadCases = (() => {
  function mount({ api, onImport, change, report, busy, onSaved, localFractionError = () => "" }) {
    const find = selector => document.querySelector(selector);
    const page = find("#step-setup"), results = find("#results-page"), pane = results.parentElement;
    const heading = find("#step-setup-heading"), editor = find("#step-editor"), meshSize = find("#step-mesh-size");
    const partFields = find("#step-part-fields");
    const importButton = find("#step-import"), configure = find("#step-configure"), file = find("#step-file");
    const status = find("#step-import-status"), save = find("#step-save"), saveStatus = find("#step-save-status");
    const importMaterials = find("#step-import-cfd-materials"), boundMaterials = find("#step-use-bound-materials");
    const materialsFile = find("#step-cfd-materials-file");
    const invalidInput = () => editor.querySelector("#step-mesh-size:invalid") || partFields.querySelector(":invalid");
    let current, preview, previewCase, resultPosition, saving, partId;
    const leaveDialog = find("#step-leave-dialog");
    let savedStamp, failedStamp, leaveChoice;
    let editedFields = new WeakSet();
    let importing = false, locked = false, importingMaterials = false, projectId = null, pickerProject;
    const assigning = new Map();
    const assignment = id => current?.cfg.plugins?.thermal_registry?.profiles?.[id];
    const target = (id = partId) => current && { ...current, partId: id, name: current.names.get(id),
      part: current.cfg.cad.parts[id] };

    const table = CadSetupTable.mount({
      table: find("#step-parts"),
      scroller: find("#step-table-scroll"),
      scrollControl: find("#step-column-scroll"),
      filter: find("#step-part-filter"), count: find("#step-part-count"), empty: find("#step-parts-empty"),
      defaultsButton: find("#step-defaults"),
      onSelect: id => {
        partId = id;
        preview?.selectPart(id, current.names.get(id));
        registry?.sync();
      },
      onChange: materialChanged,
      onProfile: selectProfile,
      onRole: dropProfile,
      assignment,
    });
    const registry = StepMaterialRegistry.mount({
      host: find("#step-registry"), api, target, onCatalog: entries => table.setProfiles(entries),
      browse: id => id == null ? library.open() : batch.choose(id),
      detach: id => selectProfile(id, ""),
      update: id => {
        table.updateMaterial(id, current.cfg.cad.parts[id].role === "fluid" ? {} : current.cfg.cad.parts[id].material);
        table.syncProfile(id);
        materialChanged();
      },
    });
    const screening = MaterialScreening.mount({api});
    find("#screen-open").onclick = () => {
      if (current && !assigning.size && !importingMaterials) screening.open(current, partId);
      else report("Wait for STEP material changes to finish.");
    };
    const library = MaterialLibrary.mount({api,registry});
    const batch = MaterialAssignment.mount({find,api,library,table,current:() => current,target,assignment,
      editable:() => !locked && !saving && !assigning.size && !importingMaterials,changed:materialChanged,report});

    function materialChanged() {
      registry.sync();
      find("#assignment-issues").hidden = true;
      preview?.redraw(true);
      change();
    }

    function configStamp() {
      if (!current) return;
      // The case name is persisted by the separate rename action.
      const { name, ...setup } = current.cfg;
      return JSON.stringify(setup);
    }

    function syncSaveStatus() {
      if (!current) return;
      find("#step-diamond-note").hidden = current.cfg.optimization.v_max !== 1;
      const stamp = configStamp(), inFlight = saving?.item === current;
      const state = inFlight ? "saving" : invalidInput() || localFractionError() ? "invalid" : stamp === failedStamp ? "error"
        : stamp === savedStamp ? "clean" : "dirty";
      const label = {
        saving: "Saving…", invalid: "Check setup fields", error: "Save failed",
        clean: "No unsaved changes", dirty: "Unsaved changes",
      }[state];
      if (saveStatus.dataset.state !== state) {
        saveStatus.dataset.state = state;
        saveStatus.textContent = label;
      }
      save.setAttribute("aria-busy", String(inFlight));
    }

    function syncControls() {
      importButton.disabled = importing || locked || projectId === null;
      configure.disabled = importing || !current;
      editor.disabled = locked;
      partFields.disabled = locked;
      importMaterials.disabled = boundMaterials.disabled = locked || importingMaterials || Boolean(saving);
      save.disabled = !current || locked || Boolean(saving) || assigning.size > 0;
      syncSaveStatus();
    }

    function dropProfile(id) {
      delete current.cfg.cad.parts[id].curves;
      delete current.cfg.cad.parts[id].bindings;
      if (assignment(id)) delete current.cfg.plugins.thermal_registry.profiles[id];
    }

    async function loadCfdMaterials(file) {
      if (!current || importingMaterials || locked || saving || assigning.size) return;
      const item = current, stamp = configStamp(), body = new FormData();
      if (file) body.append("table", file);
      importingMaterials = true;
      syncControls();
      try {
        const result = await api(`/api/cht-workflow/${encodeURIComponent(item.caseName)}/materials/import`, {
          method: "POST", body,
        });
        if (current !== item) return;
        if (configStamp() !== stamp || assigning.size) throw new Error("STEP parts changed while importing. Try again.");
        for (const [id, part] of Object.entries(result.parts)) {
          if (part.role === "heatsink") part.design_z_max_mm = current.cfg.cad.parts[id]?.design_z_max_mm ?? null;
          current.cfg.cad.parts[id] = part;
        }
        for (const id of Object.keys(result.parts)) dropProfile(id);
        table.render(current.cfg, item.metadata);
        batch.reset();
        partId = null;
        preview?.selectPart(null, "");
        preview?.redraw();
        registry?.sync(true);
        materialChanged();
        report("Materials loaded into STEP parts. Review the rows and save setup.");
      } catch (error) {
        if (current === item) report(error.message);
      } finally {
        importingMaterials = false;
        syncControls();
      }
    }

    async function selectProfile(id, profileId) {
      if (!current || locked || saving) return table.syncProfile(id);
      if (profileId === "browse" || profileId && (assignment(id) || ["kx","ky","kz"].some(k=>k in current.cfg.cad.parts[id].material) || current.cfg.cad.parts[id].role==="heatsink" || current.cfg.cad.parts[id].curves || current.cfg.cad.parts[id].bindings || table.needsReview(profileId))) {
        table.syncProfile(id);
        return batch.choose(id, profileId === "browse" ? null : profileId);
      }
      if (!profileId) {
        const part=current.cfg.cad.parts[id];
        if ((part.bindings || part.curves) && !window.confirm("Detach all material bindings on this part? This also removes mechanical properties and temperature curves.")) return table.syncProfile(id);
        assigning.delete(id);
        dropProfile(id);
        table.updateMaterial(id, current.cfg.cad.parts[id].role === "fluid" ? {} : current.cfg.cad.parts[id].material);
        table.syncProfile(id);
        registry?.sync(true);
        syncControls();
        materialChanged();
        return;
      }
      const item = target(id), key = StepThermalProfiles.signature(item);
      const activeCase = current;
      const token = Symbol();
      assigning.set(id, token);
      syncControls();
      try {
        const result = await StepThermalProfiles.review(api, item, profileId);
        if (current !== activeCase || assigning.get(id) !== token) return;
        if (locked || key !== StepThermalProfiles.signature(target(id))) {
          return report("The part or case settings changed. Select the material card again.");
        }
        StepThermalProfiles.apply(item, result);
        table.updateMaterial(id, result.values);
        registry?.sync(true);
        materialChanged();
        report(`${result.assignment.name} applied to ${item.name}. Save setup to keep the change.`);
      } catch (error) {
        if (current === activeCase && assigning.get(id) === token) report(error.message);
      } finally {
        if (current === activeCase && assigning.get(id) === token) {
          assigning.delete(id);
          table.syncProfile(id);
          syncControls();
        }
      }
    }

    function showResults(restoreFocus = false) {
      if (page.hidden) return;
      page.hidden = true;
      results.hidden = false;
      configure.setAttribute("aria-expanded", "false");
      pane.scrollTop = resultPosition.pane;
      window.scrollTo(0, resultPosition.documentY);
      if (restoreFocus) configure.focus({ preventScroll: true });
    }

    function showSetup() {
      if (!current || importing) return;
      if (!page.hidden) return;
      resultPosition = { pane: pane.scrollTop, documentY: window.scrollY };
      results.hidden = true;
      page.hidden = false;
      configure.setAttribute("aria-expanded", "true");
      if (getComputedStyle(pane).overflowY === "auto") pane.scrollTop = 0;
      else page.scrollIntoView({ block: "start" });
      heading.focus({ preventScroll: true });
      registry?.open();
      syncSaveStatus();
      preview ??= CadSetupPreview.mount(find("#step-preview"), {
        assignment, pick(id) {
          table.locate(id);
          if (!locked) batch.choose(id);
        },
      });
      if (previewCase !== current) {
        preview.setModel(current.surface, current.cfg.cad.parts);
        previewCase = current;
      } else preview.redraw();
    }

    function render(caseName, cfg, metadata, surface) {
      showResults();
      registry?.close();
      screening.close();
      assigning.clear();
      partId = null;
      current = metadata && surface ? {
        caseName, cfg, surface, metadata, names: new Map(metadata.solids.map(solid => [solid.id, solid.name])),
      } : null;
      previewCase = null;
      preview?.setModel(null, null);
      table.render(cfg, current ? metadata : null);
      batch.reset();
      editedFields = new WeakSet();
      savedStamp = configStamp();
      failedStamp = undefined;
      meshSize.setCustomValidity("");
      importMaterials.hidden = boundMaterials.hidden = true;
      if (current) {
        const count = metadata.solids.length;
        const fileMeta = find("#step-file-meta");
        fileMeta.textContent = fileMeta.title = `${metadata.filename} · ${count} ${count === 1 ? "solid" : "solids"}`;
        meshSize.value = cfg.cad.mesh_size_mm;
        find("#step-source").href = `/api/cad/${encodeURIComponent(caseName)}/source`;
      }
      syncControls();
    }

    importButton.addEventListener("click", () => {
      pickerProject = projectId;
      file.click();
    });
    file.addEventListener("change", async () => {
      const selected = file.files[0];
      const targetProject = pickerProject ?? projectId;
      pickerProject = undefined;
      file.value = "";
      if (!selected || busy() || importing || targetProject === null) return;
      importing = true;
      syncControls();
      status.textContent = "Reading STEP…";
      try {
        const data = new FormData();
        data.append("file", selected);
        data.append("project_id", targetProject);
        const item = await api("/api/cad/import", { method: "POST", body: data });
        await onImport(item, targetProject);
        status.textContent = "";
      } catch (error) {
        status.textContent = "Import failed";
        report(error.message);
      } finally {
        importing = false;
        syncControls();
      }
    });

    configure.addEventListener("click", () => page.hidden ? showSetup() : showResults(true));
    find("#step-back").addEventListener("click", () => showResults(true));
    CadSetupTable.numeric(meshSize, "mesh_size_mm", value => { current.cfg.cad.mesh_size_mm = value; });
    meshSize.addEventListener("input", change);
    importMaterials.addEventListener("click", () => materialsFile.click());
    boundMaterials.addEventListener("click", () => loadCfdMaterials());
    materialsFile.addEventListener("change", () => {
      const [file] = materialsFile.files;
      materialsFile.value = "";
      if (file) loadCfdMaterials(file);
    });

    for (const fields of [editor, partFields]) {
      fields.addEventListener("input", event => editedFields.add(event.target));
    }

    function saveSetup() {
      if (saving) return saving.complete;
      if (!current || locked || assigning.size) return false;
      const fractionError = localFractionError();
      if (fractionError) {
        report(fractionError);
        return false;
      }
      const invalid = invalidInput();
      if (invalid) {
        showSetup();
        if (invalid.closest("tr")?.hidden) table.clearFilter();
        invalid.reportValidity();
        return false;
      }
      const item = current, stamp = configStamp();
      const body = JSON.stringify(item.cfg);
      saving = { item, complete: persistSetup(item, stamp, body) };
      syncControls();
      return saving.complete;
    }

    async function persistSetup(item, stamp, body) {
      try {
        await api(`/api/cad/${encodeURIComponent(item.caseName)}/setup`, {
          method: "PUT", headers: { "Content-Type": "application/json" }, body,
        });
        if (current !== item) return false;
        savedStamp = stamp;
        failedStamp = undefined;
        report("STEP setup saved.");
        return configStamp() === stamp && !invalidInput();
      } catch (error) {
        if (current === item) {
          failedStamp = stamp;
          report(error.message);
        }
        return false;
      } finally {
        saving = null;
        syncControls();
        if (current === item && savedStamp === stamp) onSaved();
      }
    }

    function hasDraft() {
      return configStamp() !== savedStamp || [editor, partFields].some(fields =>
        [...fields.querySelectorAll(":invalid")].some(field => editedFields.has(field)));
    }

    async function confirmLeave() {
      if (saving) await saving.complete;
      if (!current || !hasDraft()) return true;
      if (!leaveChoice) {
        leaveChoice = new Promise(resolve => {
          const events = new AbortController();
          function finish(choice) {
            events.abort();
            leaveDialog.close();
            resolve(choice);
          }
          leaveDialog.addEventListener("submit", event => {
            event.preventDefault();
            finish(event.submitter?.value || "cancel");
          }, { signal: events.signal });
          leaveDialog.addEventListener("cancel", event => {
            event.preventDefault();
            finish("cancel");
          }, { signal: events.signal });
        });
        leaveDialog.showModal();
      }
      const choice = await leaveChoice;
      leaveChoice = null;
      if (choice === "save") return saveSetup();
      return choice === "discard";
    }

    save.addEventListener("click", saveSetup);

    return {
      render, showResults, showSetup, redraw: () => preview?.redraw(),
      syncSaveStatus, confirmLeave,
      isSaved: () => Boolean(current && !saving && !invalidInput() && !localFractionError() && configStamp() === savedStamp),
      setChtBinding(state) {
        importMaterials.hidden = !state?.bound || state?.binding?.mesh_kind === "shared-tet";
        boundMaterials.hidden = !state?.binding?.materials;
        syncControls();
      },
      setProject(id) {
        if (projectId === id) return;
        projectId = id;
        syncControls();
      },
      lock(value) { locked = Boolean(value); syncControls(); },
      invalid: () => Boolean(invalidInput()),
    };
  }

  function materialCard(host, preview) {
    host.replaceChildren();
    const append = (tag, className, text) => {
      const node = document.createElement(tag);
      node.className = className;
      node.textContent = text;
      host.append(node);
      return node;
    };
    append("div", "head", "STEP material checks");
    for (const item of preview.materials) {
      const detail = !item.ok ? item.message
        : preview.v_max === 1 && Number.isFinite(item.kappa_vmax) ? `Pure diamond k ${item.kappa_vmax.toFixed(0)} W/mK at 100%`
        : Number.isFinite(item.kd_eff) ? `effective filler k ${item.kd_eff.toFixed(0)} W/mK`
        : Number.isFinite(item.kappa_vmax) ? `LFA table · κ(v_max) ${item.kappa_vmax.toFixed(0)} W/mK`
        : "Material check passed";
      const text = `Solid ${item.id} · ${detail}`;
      const row = append("p", "caption", text);
      if (!item.ok) row.style.color = "var(--critical)";
    }
    for (const issue of preview.issues) append("p", "caption", issue);
  }
  return { mount, materialCard };
})();
