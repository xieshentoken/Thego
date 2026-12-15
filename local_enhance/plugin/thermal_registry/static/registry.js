/* STEP material summary and connection editor. Browsing belongs to MaterialLibrary. */
const StepMaterialRegistry = (() => {
  const API = "/api/plugins/thermal_registry";
  const id = "thermal_registry";
  const json = (method, body) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

  function bindDialog(dialog, trigger, { onOpen, onClose } = {}) {
    const dismiss = [...dialog.querySelectorAll("[data-dialog-dismiss]")];
    let pending = false, opener = trigger;
    function close() {
      if (dialog.open) dialog.close();
    }
    function open(button = trigger) {
      if (dialog.open || pending) return;
      opener = button;
      dialog.showModal();
      onOpen?.(button);
    }
    trigger?.addEventListener("click", () => open());
    dismiss.forEach(button => button.addEventListener("click", close));
    dialog.addEventListener("cancel", event => { if (pending) event.preventDefault(); });
    dialog.addEventListener("close", () => {
      onClose?.();
      if (opener?.getClientRects().length) opener.focus({ preventScroll: true });
    });
    return {
      open, close,
      get pending() { return pending; },
      setBusy(value) {
        pending = value;
        dismiss.forEach(button => { button.disabled = value; });
      },
    };
  }

  function mount({ host, api, target, update, onCatalog, browse, detach }) {
    host.innerHTML = `
      <header class="part-material-title"><h3>Material</h3>
        <button class="act sm" data-browse type="button" aria-haspopup="dialog" aria-controls="material-library">Open library</button>
      </header>
      <p data-empty class="caption">Select a part to assign material.</p>
      <dl data-info hidden>
        <dt>Part</dt><dd data-part></dd>
        <dt>Role</dt><dd data-role></dd>
        <dt>Material</dt><dd data-name></dd>
        <dt>Source</dt><dd data-source></dd>
      </dl>
      <button class="act sm" data-detach type="button" hidden>Unlink local profile</button>
      <button data-unlink class="act sm" type="button" hidden>Unlink legacy Thereg card</button>
      <p class="caption" data-status role="status"></p>
        <dialog class="case-dialog registry-dialog" data-settings id="thereg-connection-dialog" aria-labelledby="thereg-connection-title">
          <form class="registry-dialog-form" data-connection>
            <header class="registry-dialog-header">
              <h2 id="thereg-connection-title">Thereg connection</h2>
            </header>
            <div class="registry-dialog-body">
              <label>Thereg URL<input data-url class="input" type="url" placeholder="http://127.0.0.1:8737" required autofocus></label>
              <label>Viewer token<input data-token class="input" type="password" autocomplete="off" maxlength="500" aria-describedby="thereg-token-hint"></label>
              <p id="thereg-token-hint" class="caption" data-token-hint></p>
              <div class="registry-connection-tools">
                <button class="act" data-test type="button">Test connection</button>
                <button class="act" data-clear type="button" title="Remove the token saved in Thego">Clear token</button>
              </div>
              <p class="caption registry-dialog-status" data-connection-status role="status"></p>
            </div>
            <footer class="case-dialog-actions registry-dialog-actions">
              <button class="act" type="button" data-dialog-dismiss>Close</button>
              <button class="act primary" data-save type="submit">Save connection</button>
            </footer>
          </form>
        </dialog>
      `;
    const controls = new Map();
    const find = key => {
      if (!controls.has(key)) controls.set(key, host.querySelector(`[data-${key}]`));
      return controls.get(key);
    };
    const call = (path, options) => api(API + path, options);
    const status = message => { find("status").textContent = message; };
    let connection;
    async function refreshCatalog() {
      const { profiles } = await call("/profiles");
      onCatalog(profiles);
      return profiles;
    }
    const profiles = StepThermalProfiles.mount({ call, catalog: refreshCatalog, bindDialog });
    const linked = item => item?.cfg.plugins?.[id]?.parts?.[item.partId];
    function sync() {
      const item = target();
      const selected = Boolean(item?.part);
      const legacy = linked(item);
      const card = item?.cfg.plugins?.[id]?.profiles?.[item.partId];
      find("empty").hidden = selected;
      find("info").hidden = !selected;
      find("browse").textContent = selected ? "Choose material" : "Open library";
      find("unlink").hidden = !legacy;
      find("detach").hidden = !card;
      if (!selected) return;
      find("part").textContent = item.name;
      find("role").textContent = CadSetupTable.roles[item.part.role] || "Unassigned";
      find("name").textContent = card?.name || card?.profile?.name || legacy?.card || "Manual values";
      find("source").textContent = card ? "Local card" : legacy ? "Thereg" : "STEP setup";
    }
    find("browse").onclick = () => browse(target()?.partId);
    find("detach").onclick = () => detach(target()?.partId);

    const connectionDialog = bindDialog(find("settings"), null, {
      async onOpen() {
        connection = null;
        find("url").value = "";
        find("token").value = "";
        find("token-hint").textContent = "";
        connectionFeedback("Loading connection settings…");
        await connectionAction(async () => {
          showSettings(await call("/settings"));
          connectionFeedback("");
        });
        if (find("settings").open && !find("url").disabled) find("url").focus({ preventScroll: true });
      },
      onClose() { find("token").value = ""; },
    });

    function connectionFeedback(message, error = false) {
      const field = find("connection-status");
      field.textContent = message;
      field.classList.toggle("is-error", error);
    }

    function syncSettings() {
      const busy = connectionDialog.pending;
      const editable = Boolean(connection && !connection.managed && !busy);
      const changed = Boolean(connection && (find("url").value.trim() !== connection.url || find("token").value.trim()));
      find("url").disabled = find("token").disabled = !editable;
      find("save").disabled = !editable || !changed;
      find("test").disabled = busy || !connection?.token_set || changed;
      find("clear").disabled = !editable || !connection.token_set || changed;
    }

    function showSettings(result) {
      connection = result;
      find("url").value = result.url;
      find("token").placeholder = result.token_set ? "Viewer token saved" : "Paste Viewer token";
      find("token").value = "";
      find("token-hint").textContent = result.managed ? "Connection is managed by the Thego environment."
        : result.token_set ? "A Viewer token is saved for this address."
        : "Create a Viewer token under Accounts and tokens in Thereg.";
    }

    async function connectionAction(action) {
      if (connectionDialog.pending) return;
      connectionDialog.setBusy(true);
      syncSettings();
      try {
        await action();
      } catch (error) {
        connectionFeedback(error.message, true);
      } finally {
        connectionDialog.setBusy(false);
        syncSettings();
      }
    }

    function close() {
      host.hidden = true;
      connectionDialog.close();
      profiles.close();
    }
    function open() {
      if (!host.hidden) return;
      host.hidden = false;
      sync();
      status("");
      profiles.list().catch(error => status(error.message));
    }
    find("connection").addEventListener("input", () => {
      syncSettings();
      connectionFeedback("");
    });
    find("connection").addEventListener("submit", event => {
      event.preventDefault();
      if (find("save").disabled) return;
      connectionFeedback("Saving connection…");
      connectionAction(async () => {
        showSettings(await call("/settings", json("PUT", { url: find("url").value, token: find("token").value })));
        connectionFeedback(connection.token_set ? "Connection saved. Select Test connection to verify access."
          : "Enter a Viewer token for this address.");
      });
    });
    find("clear").addEventListener("click", () => connectionAction(async () => {
      showSettings(await call("/settings", json("PUT", { url: connection.url, clear_token: true })));
      connectionFeedback("Viewer token removed from Thego.");
    }));
    find("test").addEventListener("click", () => connectionAction(async () => {
      connectionFeedback("Testing Thereg…");
      await call("/connection");
      connectionFeedback("Connected to Thereg with a Viewer token.");
    }));

    find("unlink").addEventListener("click", () => {
      const item = target();
      if (!linked(item)) return;
      delete item.cfg.plugins[id].parts[item.partId];
      update(item.partId);
      sync();
      status("Material card unlinked. The part values are kept.");
    });
    for (const key of ["settings", "url", "token", "token-hint", "test", "save", "clear", "connection-status"]) find(key);
    document.body.append(find("settings"));
    return { open, close, sync, profiles, connect: button => connectionDialog.open(button) };
  }

  return { mount, bindDialog };
})();
