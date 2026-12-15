"use strict";
(() => {
  const get = (id) => document.getElementById(id);
  const dialog = get("warm-dialog"),
    source = get("warm-source"),
    action = get("warm-action");
  const materials = get("warm-materials"),
    status = get("warm-status"),
    submit = get("warm-submit");
  let rows = [],
    caseId,
    requestId,
    after,
    pending = false,
    timer,
    observed;
  async function monitor(id, initial) {
    clearTimeout(timer);
    observed = id;
    try {
      const data = initial || await api(
        "/api/cht-checkpoints/" + encodeURIComponent(caseId) + "/" + id + "/progress",
      );
      if (!dialog.open || observed !== id) return;
      const samples = data.samples,
        last = data.terminal_heat || samples.at(-1);
      get("warm-trend").hidden = false;
      status.textContent = data.state + " · Study " + id + (data.message ? " · " + data.message : "");
      const step = data.final_iteration || last?.step;
      get("warm-latest").textContent = last
        ? "Source " +
          data.source_step +
          " · segment " +
          step +
          " of " +
          data.limit +
          (data.offset ? " · cumulative " + (data.offset + step) : "") +
          (data.terminal_heat ? " · terminal field integral at step " : " · latest heat sample ") +
          last.step +
          " · input " +
          data.power +
          " W"
        : "Waiting for the first complete heat sample.";
      const ctx = get("warm-chart").getContext("2d"),
        w = ctx.canvas.width,
        h = ctx.canvas.height;
      ctx.clearRect(0, 0, w, h);
      if (samples.length) {
        const a = samples.map((s) => s.wall_conv + s.wall_rad),
          b = samples.map((s) => s.far_conv + s.far_rad);
        const lo = Math.min(0, ...a, ...b),
          hi = Math.max(data.power, ...a, ...b);
        const css = getComputedStyle(document.documentElement);
        for (const [values, color] of [
          [samples.map(() => data.power), "--ink-3"],
          [a, "--accent"],
          [b, "--success"],
        ]) {
          ctx.strokeStyle = css.getPropertyValue(color).trim() || "#53725f";
          ctx.lineWidth = 2;
          ctx.beginPath();
          values.forEach((v, i) => {
            const x = 4 + ((w - 8) * i) / Math.max(1, values.length - 1),
              y = h - 4 - ((h - 8) * (v - lo)) / Math.max(hi - lo, 1e-9);
            if (i) ctx.lineTo(x, y);
            else ctx.moveTo(x, y);
          });
          ctx.stroke();
        }
      }
      get("warm-flux").textContent = "";
      if (last) {
        const fmt = (n) => n.toFixed(3);
        get("warm-flux").textContent =
          "Wet wall " +
          fmt(last.wall_conv + last.wall_rad) +
          " W (radiation " +
          fmt(last.wall_rad) +
          " W) · far field " +
          fmt(last.far_conv + last.far_rad) +
          " W (radiation " +
          fmt(last.far_rad) +
          " W). " +
          (data.checks && data.error == null
            ? (data.window_status || "Saved checkpoint · waiting for a complete convergence window.")
            : data.checks
              ? "100-step heat error " +
                (100 * data.error).toFixed(3) +
                "% · " +
                Object.entries(data.checks)
                  .map(([k, v]) => k + " " + (v ? "pass" : "fail"))
                  .join(" · ")
              : "Awaiting window audit.");
      }
      if (!["done", "unverified", "cancelled", "error", "partial", "untracked"].includes(data.state))
        timer = setTimeout(() => monitor(id), 4000);
    } catch (error) {
      if (observed === id) status.textContent = error.message;
    }
  }
  dialog.addEventListener("close", () => {
    clearTimeout(timer);
    observed = null;
  });
  function render() {
    const current = rows[source.selectedIndex];
    submit.disabled = pending || !current;
    materials.disabled = materials.hidden = action.value !== "radiation" || !current;
    get("warm-reference").required = !materials.hidden;
    if (!current) {
      get("warm-evidence").textContent = "";
      return;
    }
    const ranks = get("warm-ranks"),
      previous = ranks.value;
    ranks.replaceChildren(new Option("1 · reconstructed mesh", "1"));
    if (current.saved_ranks > 1)
      ranks.add(
        new Option(
          current.saved_ranks + " · saved interface-matched partition",
          String(current.saved_ranks),
        ),
      );
    if ([...ranks.options].some((o) => o.value === previous)) ranks.value = previous;
    const names = get("warm-epsilon");
    names.replaceChildren();
    const exposed = current.exposed_solids || current.solids;
    get("warm-contact-note").textContent = exposed.length
      ? exposed.length +
        " air-contact regions. " +
        (current.solids.length - exposed.length) +
        " enclosed solids keep their material values."
      : "The air-to-solid interfaces could not be identified on this mesh.";
    if (!materials.hidden && !exposed.length) submit.disabled = true;
    get("warm-reference").value = current.draft?.property_source || "";
    for (const region of exposed) {
      const label = document.createElement("label"),
        input = document.createElement("input");
      label.append(region);
      input.className = "input";
      input.type = "number";
      input.step = "any";
      input.min = 0;
      input.max = 1;
      input.required = true;
      input.dataset.region = region;
      input.value = current.draft?.emissivity?.[region] ?? "";
      label.append(input);
      names.append(label);
    }
    const error = Number.isFinite(current.window_error)
      ? (100 * current.window_error).toFixed(2) + "%"
      : "not assessed";
    const radiation = (current.radiation && materials.hidden) || !materials.hidden;
    get("warm-evidence").textContent =
      current.power +
      " W input · heat-balance error " +
      error +
      (materials.hidden ? " · original physics" : " · new study, temperature and flow warm start") +
      (current.ambient_K ? " · " + current.ambient_K + " K at " + current.farfield : "") +
      (radiation
        ? materials.hidden
          ? " · restore saved fvDOM directions · symmetric Gauss–Seidel transport, ray tolerance 1e−8"
          : " · initialize grey fvDOM at the target surfaces"
        : "");
  }
  function changeSource() {
    clearTimeout(timer);
    observed = null;
    get("warm-trend").hidden = true;
    status.textContent = "";
    requestId = crypto.randomUUID();
    render();
  }
  source.addEventListener("change", changeSource);
  action.addEventListener("change", changeSource);
  get("warm-close").addEventListener("click", () => dialog.close());
  get("warm-save-draft").addEventListener("click", async () => {
    const current = rows[source.selectedIndex];
    if (!current || materials.hidden) return;
    const button = get("warm-save-draft");
    const draft = {
      study: current.study,
      checkpoint: current.checkpoint,
      source_hash: current.source_hash,
      source_step: current.iteration,
      property_source: get("warm-reference").value,
      emissivity: {},
    };
    for (const input of get("warm-epsilon").querySelectorAll("input")) {
      if (input.validity.badInput || input.validity.rangeOverflow || input.validity.rangeUnderflow) {
        input.reportValidity();
        return;
      }
      if (input.value !== "") draft.emissivity[input.dataset.region] = input.valueAsNumber;
    }
    button.disabled = true;
    try {
      await api("/api/cht-checkpoints/" + encodeURIComponent(caseId) + "/radiation-draft", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(draft),
      });
      current.draft = draft;
      status.textContent = "Material draft saved to this case.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  window.ThegoCheckpoints = {
    async open(id, study, refresh, checkpoint = "baseline") {
      if (pending) return;
      clearTimeout(timer);
      observed = null;
      get("warm-trend").hidden = true;
      caseId = id;
      after = refresh;
      requestId = crypto.randomUUID();
      const key = caseId;
      const opening = requestId;
      rows = [];
      source.replaceChildren();
      action.value = "continue";
      get("warm-reference").value = "";
      status.textContent = "Reading checkpoints…";
      render();
      dialog.showModal();
      try {
        const candidates = await api("/api/cht-checkpoints/" + encodeURIComponent(key));
        if (!dialog.open || caseId !== key || requestId !== opening) return;
        rows = candidates;
        rows.forEach((row, index) =>
          source.add(
            new Option(
              row.study +
                " · step " +
                row.iteration +
                " · radiation " +
                (row.radiation ? "on" : "off") +
                " · " +
                (row.accepted ? "accepted" : "unverified"),
              String(index),
            ),
          ),
        );
        const index = rows.findIndex((r) => r.study === study && r.checkpoint === checkpoint);
        if (study) source.selectedIndex = index;
        status.textContent = rows.length ? "" : "No native baseline checkpoints found.";
        render();
        if (
          study &&
          (rows.some((r) => r.study === study && r.lineage) || !rows.some((r) => r.study === study))
        ) {
          const progress = await fetch(
            "/api/cht-checkpoints/" +
              encodeURIComponent(key) +
              "/" +
              encodeURIComponent(study) +
              "/progress",
          );
          const data = progress.ok ? await progress.json() : null;
          if (data && dialog.open && caseId === key && requestId === opening) {
            if (index < 0 && source.selectedIndex < 0) {
              source.selectedIndex = rows.findIndex((row) =>
                row.study === data.source_study && row.source_hash === data.source_hash);
              render();
            }
            await monitor(study, data);
          }
        }
      } catch (error) {
        status.textContent = error.message;
      }
    },
  };
  get("warm-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (pending || !rows[source.selectedIndex]) return;
    const selected = rows[source.selectedIndex],
      branched = action.value === "radiation";
    const body = {
      study: selected.study,
      checkpoint: selected.checkpoint,
      source_hash: selected.source_hash,
      source_step: selected.iteration,
      request_id: requestId,
      action: action.value,
      location: get("warm-location").value,
      ranks: Number(get("warm-ranks").value || 1),
      steps: Number(get("warm-steps").value),
      save_every: Number(get("warm-save").value),
      runtime_limit_h: Number(get("warm-hours").value),
      property_source: branched ? get("warm-reference").value : "",
      emissivity: {},
    };
    if (branched)
      for (const field of get("warm-epsilon").querySelectorAll("input"))
        body.emissivity[field.dataset.region] = Number(field.value);
    pending = true;
    submit.disabled = true;
    status.textContent = "Checking mesh and fields…";
    try {
      const result = await api("/api/cht-checkpoints/" + encodeURIComponent(caseId), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      status.textContent = "Submitted · Study " + result.id;
      if (after) await after();
      await monitor(result.id);
    } catch (error) {
      status.textContent = error.message;
      submit.disabled = false;
    } finally {
      pending = false;
    }
  });
})();
