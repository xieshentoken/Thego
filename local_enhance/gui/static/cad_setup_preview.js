/* Camera controls and solid highlighting for the STEP setup workspace. */
const CadSetupPreview = (() => {
  const colors = Object.fromEntries(Object.entries({
    "": [157, 163, 174], chip: [66, 99, 157], tim1: [81, 150, 115], heatsink: [181, 116, 72],
    fixed: [128, 132, 149], fluid: [80, 153, 194], selected: [247, 170, 43],
  }).map(([key, rgb]) => [key, rgb.map(component => component / 255)]));

  function mount(panel, {assignment, pick}) {
    const tint = panel.querySelector("#material-colors");
    const legend = document.createElement("div");
    legend.id = "material-legend";
    panel.querySelector(".step-preview-tools").append(legend);
    const palette = [[45,103,157],[184,112,47],[43,133,108],[145,92,151],[176,67,84],[80,142,165],[137,126,48]];
    let visibleFaces = [], pickTimer;
    function byMaterial() {
      legend.replaceChildren();
      const tints = new Map(), labels = new Map();
      if (tint.checked) for (const [id,part] of Object.entries(parts)) {
        const card = assignment(id);
        const key = card?.profile_id || JSON.stringify(Object.entries(part.material || {}).sort());
        if (!labels.has(key)) {
          const index = labels.size, rgb = palette[index % palette.length];
          labels.set(key,rgb.map(x => x/255));
          const tag = document.createElement("span");
          tag.style.borderColor = "rgb("+rgb.join(",")+")";
          tag.textContent = card?.name || (part.role ? "Manual " + (index+1) : "Unassigned");
          legend.append(tag);
        }
        tints.set(Number(id),labels.get(key));
      }
      return tints;
    }
    const find = selector => panel.querySelector(selector);
    const viewer = find(".viewer");
    const canvas = find("#step-model");
    const axes = find("#step-axes");
    const opacity = find("#step-opacity");
    const filter = find("#step-role-filter");
    const caption = find("#step-selection");
    const projections = panel.querySelectorAll("[data-step-projection]");
    const camera = new Preview3D.Camera();
    const renderer = new Preview3D.Renderer(canvas);
    CadSetupTable.options(filter, { all: "All roles", ...CadSetupTable.roles });
    filter.value = "all";

    let surface, parts, selected, selectedRole, drag, frame;
    let mode = "orbit", sceneDirty = false;

    function request(rebuild = false) {
      sceneDirty ||= rebuild;
      if (!frame) frame = requestAnimationFrame(draw);
    }
    function draw() {
      frame = 0;
      if (!surface || !viewer.clientWidth) return;
      if (sceneDirty) {
        const tints = byMaterial();
        const scene = CadViews.configurationSurface(surface, parts, {
          selected: tint.checked ? null : selected, roleFilter: filter.value, opacity: Number(opacity.value) / 100,
        });
        const edgeColor = scene.faces.some(face => face.color === "selected")
          ? [0.44, 0.28, 0.1, 0.52] : [0.24, 0.29, 0.35, 0.52];
        visibleFaces = scene.faces;
        renderer.setScene(scene.faces, scene.edges, scene.bbox, face => [...(tints.get(face.entity) || colors[face.color]), face.alpha], edgeColor);
        sceneDirty = false;
      }
      renderer.draw(camera, viewer.clientWidth, viewer.clientHeight, true);
      Preview3D.drawAxes(axes, camera.matrix(), getComputedStyle(panel).getPropertyValue("--ink-3").trim());
    }

    function setModel(mesh, assignments) {
      clearTimeout(pickTimer);
      visibleFaces = [];
      surface = mesh;
      parts = assignments;
      selected = selectedRole = undefined;
      caption.textContent = "";
      filter.value = "all";
      opacity.value = "100";
      resetView();
      setMode("orbit");
      request(true);
    }

    function selectPart(id, name) {
      const role = parts[id]?.role || "";
      const filteredOut = filter.value !== "all" && filter.value !== role;
      if (id === selected && role === selectedRole && !filteredOut) return;
      selected = id;
      selectedRole = role;
      if (filteredOut) filter.value = "all";
      caption.textContent = name;
      request(true);
    }

    function setMode(value) {
      mode = value;
      viewer.dataset.mode = mode;
      for (const button of panel.querySelectorAll("[data-step-mode]")) {
        button.setAttribute("aria-pressed", String(button.dataset.stepMode === mode));
      }
    }

    function syncProjection() {
      const active = camera.orthographic ? "orthographic" : "perspective";
      for (const button of projections) {
        button.setAttribute("aria-pressed", String(button.dataset.stepProjection === active));
      }
    }

    function resetView() {
      camera.reset();
      // Show more of the part at the starting view in this smaller setup viewport.
      camera.zoom = 1.32;
      syncProjection();
      request();
    }

    function zoom(factor) {
      camera.zoom = Math.min(5, Math.max(0.35, camera.zoom * factor));
      request();
    }

    function move(dx, dy, roll) {
      if (mode === "pan") camera.pan(dx, dy);
      else camera.orbit(roll ? dx || dy : dx, dy, Math.min(viewer.clientWidth, viewer.clientHeight), roll);
      request();
    }

    panel.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      if (button.dataset.stepMode) setMode(button.dataset.stepMode);
      if (button.dataset.stepZoom) zoom(Number(button.dataset.stepZoom));
      if (button.dataset.stepView) {
        camera.setView(button.dataset.stepView);
        syncProjection();
        request();
      }
      if (button.dataset.stepProjection) {
        camera.setProjection(button.dataset.stepProjection);
        syncProjection();
        request();
      }
      if (button.matches("#step-reset-view")) resetView();
    });
    tint.onchange = () => request(true);
    opacity.addEventListener("input", () => request(true));
    filter.addEventListener("change", () => request(true));
    canvas.addEventListener("pointerdown", event => {
      if (drag || event.button !== 0) return;
      canvas.focus({ preventScroll: true });
      clearTimeout(pickTimer);
      drag = { moved:0, id: event.pointerId, x: event.clientX, y: event.clientY };
      canvas.setPointerCapture(event.pointerId);
      viewer.classList.add("drag");
    });
    canvas.addEventListener("pointermove", event => {
      if (drag?.id !== event.pointerId) return;
      drag.moved += Math.hypot(event.clientX - drag.x,event.clientY - drag.y);
      move(event.clientX - drag.x, event.clientY - drag.y, event.shiftKey);
      drag.x = event.clientX;
      drag.y = event.clientY;
    });
    canvas.addEventListener("pointerup", event => {
      if (drag?.id !== event.pointerId || drag.moved > 4 || event.detail > 1) return;
      const box = canvas.getBoundingClientRect();
      const id = renderer.pick(visibleFaces,camera,viewer.clientWidth,viewer.clientHeight,
        event.clientX-box.left,event.clientY-box.top);
      if (id != null) pickTimer = setTimeout(() => {
        if (canvas.getClientRects().length) pick(id);
      }, 280);
    });
    canvas.addEventListener("lostpointercapture", () => {
      drag = undefined;
      viewer.classList.remove("drag");
    });
    canvas.addEventListener("wheel", event => {
      if (event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      zoom(Math.exp(-event.deltaY * 0.0012));
    }, { passive: false });
    canvas.addEventListener("dblclick", () => { clearTimeout(pickTimer); resetView(); });
    canvas.addEventListener("keydown", event => {
      const step = { ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16] }[event.key];
      if (step) move(...step, event.shiftKey);
      else if (event.key === "Home") resetView();
      else if (event.key === "+" || event.key === "=") zoom(1.25);
      else if (event.key === "-") zoom(0.8);
      else return;
      event.preventDefault();
    });
    new ResizeObserver(() => request()).observe(viewer);

    return { setModel, selectPart, redraw: (rebuild = false) => request(rebuild) };
  }

  return { mount };
})();
