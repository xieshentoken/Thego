/* Project selection and catalog actions. */
const ProjectControls = (() => {
  function mount({ api, select, onSave, onAssign, report }) {
    const find = selector => document.querySelector(selector);
    const picker = find("#project-select"), create = find("#project-create"), rename = find("#project-rename");
    const assign = find("#case-assign"), hint = find("#project-import-hint");
    const dialog = find("#project-dialog"), form = find("#project-dialog-form"), heading = find("#project-dialog-title");
    const name = find("#project-dialog-name"), destination = find("#project-dialog-destination");
    const caseLabel = find("#project-dialog-case"), error = find("#project-dialog-error");
    const cancel = find("#project-dialog-cancel"), submit = find("#project-dialog-submit");
    let projects, showUnassigned, active, selectedCase, pending = false, action, target;

    function update(list, id, item, hasUnassigned, busy) {
      active = id;
      selectedCase = item;
      const legacy = hasUnassigned || id === null;
      if (projects !== list || showUnassigned !== legacy) {
        projects = list;
        showUnassigned = legacy;
        const options = list.map(project => new Option(project.name, project.id));
        if (legacy) options.push(new Option("Unassigned", ""));
        picker.replaceChildren(...options);
      }
      picker.value = active ?? "";
      picker.disabled = create.disabled = busy;
      rename.disabled = busy || id === null;
      assign.hidden = !item || id !== null;
      assign.disabled = busy || !projects.length;
      assign.title = projects.length ? "" : "Create a project first";
      hint.hidden = id !== null;
    }

    async function selectProject() {
      const id = picker.value || null;
      const restoreFocus = document.activeElement === picker;
      picker.value = active ?? "";
      try { await select(id); }
      catch (failure) { report(failure.message); }
      finally {
        if (restoreFocus && document.activeElement === document.body) picker.focus({ preventScroll: true });
      }
    }

    function edit(mode) {
      action = mode;
      const moving = mode === "assign";
      target = moving ? selectedCase : projects.find(project => project.id === active);
      heading.textContent = { create: "New project", rename: "Rename project", assign: "Assign to project" }[mode];
      submit.textContent = { create: "Create project", rename: "Save name", assign: "Assign case" }[mode];
      find("#project-dialog-name-field").hidden = name.disabled = moving;
      find("#project-dialog-destination-field").hidden = destination.disabled = !moving;
      caseLabel.hidden = !moving;
      caseLabel.textContent = moving ? target.name || target.case : "";
      name.value = mode === "rename" ? target.name : "";
      if (moving) destination.replaceChildren(...projects.map(project => new Option(project.name, project.id)));
      error.hidden = true;
      dialog.showModal();
      if (moving) destination.focus();
      else { name.focus(); name.select(); }
    }

    picker.addEventListener("change", selectProject);
    create.addEventListener("click", () => edit("create"));
    rename.addEventListener("click", () => edit("rename"));
    assign.addEventListener("click", () => edit("assign"));
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => { if (pending) event.preventDefault(); });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (pending) return;
      const mode = action, moving = mode === "assign";
      const path = mode === "create" ? "/api/projects"
        : `/api/projects/${encodeURIComponent(moving ? destination.value : target.id)}${moving ? "/cases" : ""}`;
      const body = moving ? { case: target.case } : { name: name.value.trim() };
      const previousLabel = submit.textContent;
      pending = cancel.disabled = submit.disabled = name.disabled = destination.disabled = true;
      error.hidden = true;
      form.setAttribute("aria-busy", "true");
      submit.textContent = moving ? "Assigning…" : "Saving…";
      let result;
      try {
        result = await api(path, { method: mode === "rename" ? "PATCH" : "POST",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      } catch (failure) {
        error.textContent = failure.message;
        error.hidden = false;
      } finally {
        pending = cancel.disabled = submit.disabled = false;
        name.disabled = moving;
        destination.disabled = !moving;
        form.removeAttribute("aria-busy");
        submit.textContent = previousLabel;
      }
      if (!result) return;
      dialog.close();
      try {
        if (moving) await onAssign(result);
        else await onSave(result, mode);
      } catch (failure) { report(failure.message); }
    });

    return { update };
  }

  return { mount };
})();
