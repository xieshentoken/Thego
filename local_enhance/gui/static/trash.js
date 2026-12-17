/* One confirmation for projects, cases, saved runs and old cleanup candidates. */
const TrashActions = (() => {
  const node = (tag, text, className = "") => Object.assign(document.createElement(tag), { textContent: text, className });
  const size = bytes => bytes < 1024 ? bytes + " B" : bytes < 2**20 ? (bytes/1024).toFixed(1) + " KiB"
    : bytes < 2**30 ? (bytes/2**20).toFixed(1) + " MiB" : (bytes/2**30).toFixed(2) + " GiB";
  const count = n => n.toLocaleString() + (n === 1 ? " file" : " files");
  async function request(route, payload) {
    const response = await fetch("/api/trash/" + route, payload ? { method:"POST",
      headers:{"Content-Type":"application/json"}, body: JSON.stringify(payload) } : {});
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw Error(data.detail || "Could not verify this operation. Check Storage before retrying.");
    }
    return response.json();
  }

  async function review(kind, target, onDone) {
    const dlg = node("dialog", "", "case-dialog trash-review");
    const title = node("h2", "Move to Trash");
    title.id = "trash-title";
    dlg.setAttribute("aria-labelledby", title.id);
    const summary = node("p", "Checking files…");
    const list = node("div", "", "trash-items");
    const note = node("p", "", "caption");
    const error = node("p", "", "form-error");
    error.setAttribute("role", "alert");
    const cancel = node("button", "Cancel", "act");
    const confirm = node("button", "Move to Trash", "act case-danger");
    const actions = node("div", "", "case-dialog-actions");
    actions.append(cancel, confirm);
    dlg.append(title, summary, list, note, error, actions);
    document.body.append(dlg);
    confirm.disabled = true;
    let pending = false, result;
    cancel.onclick = () => dlg.close();
    dlg.oncancel = e => { if (pending) e.preventDefault(); };
    dlg.onclose = async () => {
      dlg.remove();
      if (result) await onDone(result);
    };
    dlg.showModal();
    cancel.focus();
    const selection = {kind, target};
    try {
      const data = await request("preview", selection);
      if (!dlg.open) return;
      summary.textContent = data.label;
      let bytes = 0, files = 0;
      for (const row of data.items) {
        const line = node("div", "", "trash-row");
        line.append(node("span", row.path), node("span", size(row.bytes)));
        list.append(line);
        bytes += row.bytes;
        files += row.files;
      }
      if (kind === "project") list.prepend(node("p", data.cases.length + (data.cases.length === 1 ? " case · " : " cases · ") + (data.cases.join(", ") || "Empty project"), "caption"));
      note.textContent = count(files) + " · " + size(bytes) +
        ". Space is reclaimed when you empty Trash in Finder." +
        (kind === "project" ? " The workbench will reload. Save any edits first." : "");
      confirm.disabled = false;
      confirm.onclick = async () => {
        pending = cancel.disabled = confirm.disabled = true;
        confirm.textContent = "Moving…";
        try {
          result = await request("move", {...selection, token:data.token});
          summary.textContent = result.trash;
          list.replaceChildren();
          note.textContent = "Moved to macOS Trash. To restore, use Put Back in Finder, then Storage → Unused files → Restore.";
          confirm.textContent = "Open Trash";
          confirm.className = "act primary";
          confirm.disabled = false;
          confirm.onclick = () => request("open", {}).catch(e => { error.textContent = e.message; });
        } catch (e) {
          confirm.hidden = true;
          error.textContent = e.message;
        } finally {
          pending = cancel.disabled = false;
          cancel.textContent = "Close";
          cancel.focus();
        }
      };
    } catch (e) {
      summary.textContent = "Unable to prepare the selection.";
      error.textContent = e.message;
      confirm.hidden = true;
      cancel.textContent = "Close";
    }
  }

  async function inventory(container, run) {
    const data = await request("unused");
    container.replaceChildren();
    for (const row of [...data.returned, ...data.unused]) {
      const line = node("div", "", "trash-row");
      const name = node("span", row.label);
      const button = node("button", row.token ? "Restore" : "Move to Trash…", "act sm");
      if (row.token) {
        button.onclick = () => {
          if (confirm("Restore " + row.label + " and reload? Old cleanup items go to a visible Recovered folder. Save any edits first.")) {
            run(async () => { await request("restore", {token:row.token}); window.location.reload(); });
          }
        };
      } else {
        name.append(node("p", count(row.files) + " · " + size(row.bytes), "caption"));
        button.onclick = () => review("unused", row.target, () => run(() => inventory(container, run)));
      }
      line.append(name, button);
      container.append(line);
    }
    if (!container.childElementCount) container.append(node("p", "No unused files or returned folders.", "caption"));
  }
  return {review, inventory};
})();
