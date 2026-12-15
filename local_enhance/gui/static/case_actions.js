/* Manage the selected case through the catalog API. */
const CaseActions = (() => {
  function mount({ api, onRename, onDelete, report }) {
    const find = selector => document.querySelector(selector);
    const rename = find("#case-rename"), remove = find("#case-delete");
    const dialog = find("#case-dialog"), form = find("#case-dialog-form");
    const title = find("#case-dialog-title"), identity = find("#case-dialog-id");
    const nameField = find("#case-dialog-name-field"), input = find("#case-dialog-name");
    const deleteText = find("#case-dialog-delete-text"), deleteName = find("#case-dialog-delete-name");
    const cancel = find("#case-dialog-cancel"), submit = find("#case-dialog-submit"), error = find("#case-dialog-error");
    let selected, action, target, pending = false;

    function update(item, busy) {
      selected = item;
      rename.disabled = remove.disabled = !item || busy;
    }

    function open(mode) {
      if (!selected || pending) return;
      action = mode;
      target = selected;
      const deleting = mode === "delete";
      title.textContent = deleting ? "Delete case?" : "Rename case";
      identity.textContent = target.case;
      nameField.hidden = deleting;
      input.disabled = deleting;
      input.value = target.name;
      deleteText.hidden = !deleting;
      deleteName.textContent = target.name;
      submit.textContent = deleting ? "Delete case" : "Save name";
      submit.className = deleting ? "act case-danger" : "act primary";
      error.hidden = true;
      dialog.showModal();
      if (deleting) cancel.focus();
      else { input.focus(); input.select(); }
    }

    rename.addEventListener("click", () => open("rename"));
    remove.addEventListener("click", () => open("delete"));
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => { if (pending) event.preventDefault(); });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (pending) return;
      const deleting = action === "delete";
      const name = input.value.trim();
      const showError = message => { error.textContent = message; error.hidden = false; };
      if (!deleting && !name) { showError("Enter a case name."); input.focus(); return; }
      if (!deleting && name === target.name) { dialog.close(); return; }
      pending = submit.disabled = cancel.disabled = input.disabled = true;
      error.hidden = true;
      let result;
      try {
        result = await api(`/api/cases/${encodeURIComponent(target.case)}`, deleting
          ? { method: "DELETE" }
          : { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
      } catch (failure) {
        showError(failure.message);
      } finally {
        pending = submit.disabled = cancel.disabled = false;
        input.disabled = deleting;
      }
      if (!result) return;
      dialog.close();
      try {
        if (deleting) await onDelete(result.case);
        else onRename(result);
        report(deleting ? "Case moved to the case trash." : "Case renamed.");
      } catch (failure) {
        report(failure.message);
      }
    });
    return { update };
  }

  return { mount };
})();
