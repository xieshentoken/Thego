/* Manage the selected case through the catalog API. */
const CaseActions = (() => {
  function mount({ api, onRename, onDelete, report }) {
    const find = selector => document.querySelector(selector);
    const rename = find("#case-rename"), remove = find("#case-delete");
    const dialog = find("#case-dialog"), form = find("#case-dialog-form");
    const title = find("#case-dialog-title"), identity = find("#case-dialog-id");
    const input = find("#case-dialog-name");
    const cancel = find("#case-dialog-cancel"), submit = find("#case-dialog-submit"), error = find("#case-dialog-error");
    let selected, target, pending = false;

    function update(item, busy) {
      selected = item;
      rename.disabled = remove.disabled = !item || busy;
    }

    rename.addEventListener("click", () => {
      if (!selected || pending) return;
      target = selected;
      title.textContent = "Rename case";
      identity.textContent = target.case;
      input.value = target.name;
      submit.textContent = "Save name";
      error.hidden = true;
      dialog.showModal();
      input.focus();
      input.select();
    });
    remove.addEventListener("click", () => {
      if (selected && !pending) TrashActions.review("case", selected.case, async result => {
        try { await onDelete(result.case); } catch (e) { report(e.message); }
      });
    });
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => { if (pending) event.preventDefault(); });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (pending) return;
      const name = input.value.trim();
      const showError = message => { error.textContent = message; error.hidden = false; };
      if (!name) { showError("Enter a case name."); input.focus(); return; }
      if (name === target.name) { dialog.close(); return; }
      pending = submit.disabled = cancel.disabled = input.disabled = true;
      error.hidden = true;
      let result;
      try {
        result = await api(`/api/cases/${encodeURIComponent(target.case)}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
      } catch (failure) {
        showError(failure.message);
      } finally {
        pending = submit.disabled = cancel.disabled = false;
        input.disabled = false;
      }
      if (!result) return;
      dialog.close();
      try {
        onRename(result);
        report("Case renamed.");
      } catch (failure) {
        report(failure.message);
      }
    });
    return { update };
  }

  return { mount };
})();
