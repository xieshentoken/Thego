/* Result-source and domain controls for STEP cases. CFD and optimisation fields keep separate meshes. */
const ResultLayers = (() => {
  function mount({ api, redraw, redrawSlice, getField, selectField, openRun }) {
    const el = id => document.getElementById(id);
    const controls = el("cad-result-controls");
    const source = el("result-source"), solids = el("result-solids"), plate = el("result-coldplate");
    const fluid = el("result-fluid"), flow = el("result-flow");
    const fluidLabel = el("result-fluid-label"), partsList = el("result-part-list");
    const sourceLabel = el("result-source-label"), flowLabel = el("result-flow-label");
    const status = el("result-load-status"), liveStatus = el("result-live-status");
    const layersMenu = el("result-layers"), domains = el("result-domains");
    const compact = matchMedia("(max-width: 620px)");

    function placeDomains() {
      (compact.matches ? el("result-layer-list") : el("result-quick-layers")).prepend(domains);
    }
    compact.addEventListener("change", placeDomains);
    placeDomains();

    document.addEventListener("click", event => {
      if (layersMenu.open && !layersMenu.contains(event.target)) layersMenu.open = false;
    });
    layersMenu.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !layersMenu.open) return;
      event.stopPropagation();
      layersMenu.open = false;
      layersMenu.querySelector("summary").focus();
    });
    function showStatus(text) {
      if (status.textContent === text) return;
      status.textContent = liveStatus.textContent = text;
    }

    const flowToggleLabel = el("result-flow-toggle-label"), plateLabel = el("result-coldplate-label");
    let caseId, parts, inventory = [], mode, diagnosticLabel, runs = [], manifest, savedBaseline, checkpoint, requestId = 0;
    let surfaceRequests = new Map(), loadedSurfaces = new Map(), solidModes = new Map();
    let flowData, flowRequest, surfaceKey, sectionKey, sectionData, sectionError, sectionTimer;
    let surfaceError = "", flowError = "";
    let sectionGeneration = 0;
    const baseline = () => source.value === "baseline" && Boolean(manifest);
    const currentCheckpoint = () => baseline() ? checkpoint : null;
    const isLiquid = () => manifest?.coolingMode === "liquid" ||
      (!manifest?.coolingMode && Boolean(manifest?.ports.length));
    const streamlinesLabel = () => currentCheckpoint()
      ? (isLiquid() ? "Coolant streamlines" : "Air streamlines")
      : "Baseline streamlines";
    const path = (suffix, query = new URLSearchParams()) => {
      if (checkpoint) query.set("checkpoint", checkpoint.path);
      return `/api/cht/${encodeURIComponent(caseId)}/${suffix}${query.size ? `?${query}` : ""}`;
    };

    function resetProducts() {
      ++requestId;
      ++sectionGeneration;
      clearTimeout(sectionTimer);
      surfaceRequests = new Map();
      loadedSurfaces = new Map();
      flowData = flowRequest = surfaceKey = sectionKey = sectionData = sectionError = null;
      surfaceError = flowError = "";
    }

    function clearCheckpoint() {
      if (!checkpoint) return;
      checkpoint = null;
      manifest = savedBaseline;
      resetProducts();
      source.value = "optimisation";
      fluid.checked = flow.checked = false;
      if (["p", "speed"].includes(getField())) selectField("T");
      updateSources();
    }

    function updateSources() {
      const previous = source.value;
      const designLabel = diagnosticLabel || (mode ? `Optimisation · ${mode === "problem1" ? "Problem 1" : "Problem 2"}` : "Optimisation");
      source.replaceChildren(new Option(designLabel, "optimisation"));
      for (const result of runs) {
        if (result.mode === mode) continue;
        source.add(new Option(`Open ${result.mode === "problem1" ? "Problem 1" : "Problem 2"} history`, result.path));
      }
      if (manifest) source.add(new Option(manifest.label, "baseline"));
      source.value = previous === "baseline" && manifest ? "baseline" : "optimisation";
      updateLabels();
    }

    function updateLabels() {
      const selectedField = getField();
      const readingCheckpoint = currentCheckpoint();
      const hasFluid = Boolean(manifest?.regions.some(r => r.kind === "fluid") ||
        Object.values(parts || {}).some(r => r.role === "fluid"));
      fluidLabel.hidden = !hasFluid;
      fluidLabel.title = fluidLabel.querySelector("span").textContent = manifest?.fluidLabel || "Coolant";
      fluid.disabled = !manifest || Boolean(checkpoint && !readingCheckpoint);
      const noStreamlines = manifest?.flow?.reason === "below_integrator_speed";
      flow.disabled = fluid.disabled || noStreamlines;
      if (noStreamlines) flow.checked = false;
      solids.disabled = plate.disabled = ["p", "speed"].includes(selectedField);
      flow.closest("label").title = flowToggleLabel.textContent = streamlinesLabel();
      plate.closest("label").title = plateLabel.textContent = readingCheckpoint && !isLiquid() ? "Heat sinks" : "Cold plate";
      flowLabel.textContent = noStreamlines ? "Flow is below the streamline integration speed." :
        flow.disabled ? (hasFluid ? "Streamlines unavailable for this result" : "") :
        flow.checked ? `Streamlines · ${manifest.label}` : "";

      sourceLabel.textContent = readingCheckpoint ? `${readingCheckpoint.source || "OpenFOAM"} · Study ${readingCheckpoint.study} · Step ${manifest.step} · ${RunHistory.checkpointStatus(readingCheckpoint)}` :
        baseline() ? `Field · ${manifest.label}` :
        diagnosticLabel ? `Diagnosis · ${diagnosticLabel}` :
        mode ? `Field · ${mode === "problem1" ? "Problem 1" : "Problem 2"} optimisation` : "STEP result";
      flow.closest("label").title = flowLabel.textContent || flowToggleLabel.textContent;
      source.title = sourceLabel.textContent;
      showStatus(surfaceError || flowError || (selectedField === "T" && manifest?.ports.length ? "Inlet / outlet · CHT patches" : ""));
      for (const button of document.querySelectorAll("#field-seg [data-field]")) {
        const field = button.dataset.field;
        button.hidden = baseline() ? !manifest.ranges[field] : ["p", "speed"].includes(field);
      }
    }

    function setCase(id, config, metadata) {
      if (id === caseId && config?.cad?.parts === parts) return;
      const previousCase = caseId;
      parts = config?.cad?.parts;
      inventory = (metadata?.solids || []).map(p => ({ id: p.id, name: p.name, role: parts?.[p.id]?.role }));
      caseId = id;
      controls.hidden = !parts;
      if (!parts) {
        resetProducts();
        manifest = savedBaseline = checkpoint = null;
        source.value = "optimisation";
        if (["speed", "p"].includes(getField())) selectField("T");
        updateLabels();
        return;
      }
      if (previousCase !== id) {
        layersMenu.open = false;
        mode = diagnosticLabel = null;
        runs = [];
        manifest = savedBaseline = checkpoint = null;
        source.value = "optimisation";
        solids.checked = plate.checked = true;
        fluid.checked = flow.checked = false;
        solidModes = new Map([...CadViews.covers(metadata?.solids, parts)].map(id => [id, "hidden"]));
        resetProducts();
        if (["speed", "p"].includes(getField())) selectField("T");
        const request = requestId;
        api(path("manifest", new URLSearchParams({ optional: "true" }))).then(data => {
          if (request !== requestId || caseId !== id) return;
          manifest = savedBaseline = data;
          updateSources();
          redraw();
        }).catch(error => {
          if (request !== requestId || caseId !== id) return;
          surfaceError = error.message;
          updateLabels();
        });
      }
      partsList.replaceChildren();
      for (const part of inventory.filter(part => part.role !== "heatsink" && part.role !== "fluid")) {
        const row = document.createElement("label");
        row.textContent = part.name;
        const select = document.createElement("select");
        select.className = "select";
        select.dataset.entity = part.id;
        select.setAttribute("aria-label", `${part.name} visibility`);
        for (const [key, title] of [["solid", "Solid"], ["ghost", "Translucent"], ["hidden", "Hidden"]]) {
          select.add(new Option(title, key));
        }
        select.value = solidModes.get(part.id) || "solid";
        select.addEventListener("change", () => { solidModes.set(part.id, select.value); redraw(); });
        row.append(select);
        partsList.append(row);
      }
      updateSources();
    }

    function visible(field = getField()) {
      const showFluid = baseline() && fluid.checked;
      if (baseline()) {
        return new Set(manifest.regions.filter(region => {
          if (!region.fields.includes(field)) return false;
          if (region.kind === "fluid") return showFluid;
          const id = region.entity;
          return (region.role || parts[id]?.role) === "heatsink" ? plate.checked : solids.checked && solidModes.get(id) !== "hidden";
        }).map(region => region.entity));
      }
      return new Set(inventory.filter(part => {
        if (part.role === "fluid") return showFluid;
        return part.role === "heatsink" ? plate.checked : solids.checked && solidModes.get(part.id) !== "hidden";
      }).map(part => part.id));
    }

    function opacity(id) {
      const role = parts[id]?.role;
      if (role === "fluid" || manifest?.regions.some(region => region.entity === id && region.kind === "fluid")) {
        return getField() === "p" ? 0.85 : getField() === "speed" ? 0.25 : checkpoint ? 0.18 : 0.63;
      }
      return solidModes.get(id) === "ghost" ? 0.22 : 1;
    }

    function scene(field) {
      if (!baseline()) return null;
      const ids = [...visible(field)];
      const key = ids.join();
      if (surfaceKey !== key) {
        surfaceKey = key;
        surfaceError = "";
        const token = requestId;
        const pending = ids.filter(id => !loadedSurfaces.has(id));
        if (pending.length) {
          showStatus("Loading CHT surfaces…");
          for (const id of pending) {
            if (!surfaceRequests.has(id)) surfaceRequests.set(id, api(path(`surface/${id}`)));
          }
          Promise.all(pending.map(id => surfaceRequests.get(id))).then(result => {
            if (token !== requestId) return;
            pending.forEach((id, index) => loadedSurfaces.set(id, result[index]));
            if (surfaceKey === key) {
              updateLabels();
              redraw();
            }
          }).catch(error => {
            if (token !== requestId || surfaceKey !== key) return;
            surfaceError = error.message;
            updateLabels();
          });
        } else updateLabels();
      }
      const faces = [];
      for (const id of ids) {
        const mesh = loadedSurfaces.get(id);
        if (!mesh?.fields[field]) continue;
        for (const face of CadViews.baselineFaces(mesh, field, opacity(id))) faces.push(face);
      }
      return { faces, edges: [], bbox: renderBounds() };
    }

    function renderBounds() {
      return fluid.checked ? manifest.bounds : manifest.focusBounds || manifest.bounds;
    }

    function section(plane, position, field) {
      const ids = [...visible(field)];
      const key = `${plane}:${position}:${field}:${ids.join()}`;
      if (!ids.length) return { parts: [], coordinate: null };
      if (sectionKey === key) return sectionError ? { error: sectionError } : sectionData;
      sectionKey = key;
      sectionData = sectionError = null;
      clearTimeout(sectionTimer);
      const token = ++sectionGeneration;
      const query = new URLSearchParams({ plane, position, field });
      ids.forEach(id => query.append("entity", id));
      sectionTimer = setTimeout(async () => {
        try {
          const data = await api(path("section", query));
          if (token !== sectionGeneration || !baseline()) return;
          sectionData = data;
        } catch (error) {
          if (token !== sectionGeneration || !baseline()) return;
          sectionError = error.message;
        }
        redrawSlice();
      }, 180);
      return null;
    }

    function getFlow() {
      if (!flow.checked || flow.disabled || !manifest || (checkpoint && !baseline())) return null;
      if (!flowData && !flowRequest) {
        const token = requestId;
        flowRequest = api(path("flow")).then(data => {
          if (token !== requestId) return;
          flowData = data;
          redraw();
        }).catch(error => {
          if (token !== requestId) return;
          flowError = error.message;
          updateLabels();
        });
      }
      return flowData ? { lines: flowData.lines, range: manifest.ranges.speed } : null;
    }

    source.addEventListener("change", () => {
      const key = source.value;
      surfaceKey = null;
      clearTimeout(sectionTimer);
      sectionGeneration++;
      sectionKey = sectionData = sectionError = null;
      if (key === "baseline") { fluid.checked = !checkpoint; selectField("T"); }
      else {
        if (checkpoint) flow.checked = false;
        if (["p", "speed"].includes(getField())) selectField("T");
        if (key !== "optimisation") { source.value = "optimisation"; openRun(key); }
      }
      updateLabels();
      redraw();
    });
    for (const toggle of [solids, plate, fluid, flow]) {
      toggle.addEventListener("change", () => {
      if (toggle === flow && flow.checked && !checkpoint) fluid.checked = true;
        if (toggle === fluid && !baseline()) flow.checked = fluid.checked;
      if (toggle === fluid && !fluid.checked && !checkpoint) flow.checked = false;
        updateLabels();
        redraw();
      });
    }
    return {
      setCase, visible, opacity, baseline, scene, section, getFlow, clearCheckpoint, currentCheckpoint, renderBounds,
      showCheckpoint(run, info) {
        resetProducts();
        checkpoint = run;
        manifest = info;
        updateSources();
        source.value = "baseline";
        solids.checked = plate.checked = true;
        fluid.checked = false;
        flow.checked = Boolean((info.coolingMode || info.ports.length) &&
          info.flow?.reason !== "below_integrator_speed" && info.flow?.curves > 0);
        if (flow.checked) {
          const checkParts = Object.fromEntries(info.regions.map(region => [region.entity, { role: region.role || parts?.[region.entity]?.role }]));
          const checkSolids = info.regions.map(region => ({id: region.entity, name: region.name}));
          for (const id of CadViews.covers(checkSolids, checkParts)) {
            solidModes.set(id, "ghost");
            const pick = partsList.querySelector('select[data-entity="' + id + '"]');
            if (pick) pick.value = "ghost";
          }
        }
        selectField("T");
        redraw();
      },
      setRuns(next) {
        const designs = next.filter(r => r.case === caseId && r.kind !== "checkpoint" && r.kind !== "problem1-diagnostic");
        runs = [...new Map(designs.reverse().map(r => [r.mode, r])).values()];
        updateSources();
      },
      setMode(next, label = null) {
        if (mode === next && diagnosticLabel === label) return;
        mode = next;
        diagnosticLabel = label;
        updateSources();
      },
      onField(field) {
        if (field === "speed" || field === "p") fluid.checked = true;
        updateLabels();
      },
      range(field) {
        if (currentCheckpoint() && field === "T") {
          const selected = visible(field);
          const ranges = manifest.regions.filter(region => selected.has(region.entity)).map(region => region.ranges.T);
          if (ranges.length) return [Math.min(...ranges.map(r => r[0])), Math.max(...ranges.map(r => r[1]))];
        }
        return manifest?.ranges[field];
      },
      markers: () => manifest?.ports || [], streamlinesLabel,
      bounds: () => manifest?.bounds,
      cellCount() {
        const selected = visible();
        return manifest.regions.reduce((count, region) => count + (selected.has(region.entity) ? region.cells : 0), 0);
      },
      topPosition() {
        const coolant = manifest.regions.find(r => r.kind === "fluid");
        const coldplate = manifest.regions.find(r => parts[r.entity]?.role === "heatsink");
        if (checkpoint && manifest.focusBounds) {
          const { lo, hi } = coldplate?.bounds || manifest.focusBounds;
          return Math.max(0, Math.min(1000, Math.round(1000 * ((lo[2] + hi[2]) / 2 - manifest.bounds.lo[2]) /
            (manifest.bounds.hi[2] - manifest.bounds.lo[2]))));
        }
        if (!coolant || !coldplate) return 500;
        const lo = Math.max(coolant.bounds.lo[2], coldplate.bounds.lo[2]);
        const hi = Math.min(coolant.bounds.hi[2], coldplate.bounds.hi[2]);
        if (hi <= lo) return 500;
        const { lo: lower, hi: upper } = manifest.bounds;
        return Math.round(1000 * ((lo + hi) / 2 - lower[2]) / (upper[2] - lower[2]));
      },
    };
  }

  function flowSegments(paths, color) {
    const segments = [];
    for (const line of paths) {
      const middle = Math.floor(line.length * 0.62);
      for (let i = 1; i < line.length; i++) {
        const a = line[i - 1].slice(0, 3), b = line[i].slice(0, 3);
        const tint = color((line[i - 1][3] + line[i][3]) / 2);
        segments.push([a, b, tint]);
        if (i !== middle) continue;
        const delta = b.map((v, j) => v - a[j]), length = Math.hypot(...delta);
        if (!(length > 0)) continue;
        const direction = delta.map(v => v / length);
        const side = Math.abs(direction[2]) < 0.8 ? [-direction[1], direction[0], 0] : [0, -direction[2], direction[1]];
        const width = Math.hypot(...side);
        for (const sign of [-1, 1]) {
          const wing = b.map((v, j) => v - direction[j] * 2.0 + side[j] * sign * 0.9 / width);
          segments.push([b, wing, tint]);
        }
      }
    }
    return segments;
  }

  function drawPorts(canvas, ports, renderer, camera, width, height, themeColor) {
    canvas.hidden = !ports.length || !renderer.center || width <= 0 || height <= 44;
    if (canvas.hidden) return;
    const dpr = devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const focal = Math.min(width, height - 44) * 1.425 * camera.zoom;
    const matrix = camera.matrix();
    const project = point => Preview3D.project(point, renderer, matrix, focal, width, height, camera);
    for (const port of ports) {
      const inlet = port.kind === "inlet";
      const pos = distance => project(port.point.map((value, axis) => value + port.direction[axis] * distance));
      const [sx, sy] = pos(inlet ? -21 : -2);
      const [ex, ey] = pos(inlet ? 2 : 21);
      const [px, py] = pos(0);
      const length = Math.hypot(ex - sx, ey - sy);
      const color = inlet ? "#008393" : "#bc4825";
      ctx.fillStyle = ctx.strokeStyle = color;
      ctx.lineWidth = 2.3;
      ctx.beginPath();
      if (length >= 5) {
        const ux = (ex - sx) / length, uy = (ey - sy) / length;
        ctx.moveTo(sx, sy); ctx.lineTo(ex, ey); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(ex, ey);
        ctx.lineTo(ex - ux * 8 - uy * 4, ey - uy * 8 + ux * 4);
        ctx.lineTo(ex - ux * 8 + uy * 4, ey - uy * 8 - ux * 4);
        ctx.closePath(); ctx.fill();
      } else {
        // A port pointing directly into/out of the view has no projected arrow length.
        ctx.arc(px, py, 4, 0, Math.PI * 2); ctx.fill();
      }
      const label = inlet ? "Inlet" : "Outlet";
      const x = Math.min(width - 30, Math.max(30, inlet ? sx : ex));
      const y = Math.min(height - 8, Math.max(15, (inlet ? sy : ey) - 7));
      ctx.font = "600 12px system-ui"; ctx.textAlign = "center";
      ctx.strokeStyle = themeColor; ctx.lineWidth = 3;
      ctx.strokeText(label, x, y);
      ctx.fillStyle = color; ctx.fillText(label, x, y);
    }
  }

  return { mount, flowSegments, drawPorts };
})();
