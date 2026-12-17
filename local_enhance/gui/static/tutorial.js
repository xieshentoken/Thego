/* Conductivity Workbench — onboarding for newcomers.
   1) HELP: plain-language help behind every ⓘ icon
   2) Coach: spotlight tour engine (guided tour, hands-on first run, results walkthrough)
   3) Learn: tutorial centre with lessons, actions and a searchable glossary
   Uses globals from app.js (S, $, $$, tip, toast, selectCase, renderModeFields, renderSections, refreshPreview, …). */
"use strict";

// =================================================================== 1. contextual help
// t = title, d = what it is / why it matters, typ = typical value, eff = what happens when you change it
window.HELP = {
  // geometry
  "geometry.base.size.0": { t: "Base width (x)", d: "Width of the copper base plate, measured across the fins.", typ: "20–80 mm", eff: "Wider base → more fins and more surface for the air, lower temperatures." },
  "geometry.base.size.1": { t: "Base depth (y)", d: "Length of the base along the airflow. The fins run in this direction.", typ: "20–80 mm" },
  "geometry.base.thickness": { t: "Base thickness", d: "Thickness of the solid copper plate between the chip and the fins. This is where the diamond usually ends up: it spreads heat sideways before it reaches the fins.", typ: "2–6 mm", eff: "Thicker → better spreading, but heavier." },
  "geometry.fins.count": { t: "Number of fins", d: "Plate fins standing on the base, evenly spaced; the outer two sit flush with the edges. Use 0 for a flat plate.", typ: "4–20" },
  "geometry.fins.thickness": { t: "Fin thickness", d: "Thickness of one fin.", typ: "0.8–2 mm", eff: "Thin fins leave more room for air but conduct less heat to their tips." },
  "geometry.fins.height": { t: "Fin height", d: "How far the fins rise above the base.", typ: "10–40 mm" },
  "geometry.chip.size.0": { t: "Chip width", d: "Footprint of the heat-producing die (x).", typ: "3–20 mm", eff: "Smaller chip at the same power → higher heat flux → diamond helps more." },
  "geometry.chip.size.1": { t: "Chip depth", d: "Footprint of the heat-producing die (y).", typ: "3–20 mm" },
  "geometry.chip.thickness": { t: "Chip thickness", d: "Thickness of the silicon die. The heat is generated inside it.", typ: "0.1–0.8 mm" },
  "geometry.chip.offset.0": { t: "Chip offset x", d: "Moves the chip away from the centre of the base.", typ: "0 mm" },
  "geometry.chip.offset.1": { t: "Chip offset y", d: "Moves the chip upstream (negative) or downstream (positive) along the airflow.", typ: "0 mm" },
  "geometry.tim1.thickness": { t: "TIM1 thickness", d: "Thermal interface material between the chip and the heat sink (paste, solder, …). It has the same footprint as the chip.", typ: "0.02–0.1 mm" },
  // mesh
  "mesh.cell_size": { t: "Lateral cell size", d: "Size of the computational cells in x and y. Every cell gets its own diamond fraction, so this is also the resolution of the design.", typ: "1 mm for results, 2 mm for a quick look", eff: "Halving it ≈ 4× more cells and a much slower run. The demo at 1 mm has ~15 600 cells (~2 s per iteration)." },
  "mesh.cells_z.chip": { t: "Layers in the chip", d: "Number of cell layers through the chip thickness.", typ: "1–2" },
  "mesh.cells_z.tim1": { t: "Layers in TIM1", d: "Number of cell layers through the interface material.", typ: "1" },
  "mesh.cells_z.base": { t: "Layers in the base", d: "Vertical resolution of the base, where the spreading core forms.", typ: "4–8" },
  "mesh.cells_z.fins": { t: "Layers in the fins", d: "Vertical resolution of the fins.", typ: "4–10" },
  // power
  "power.Q_chip": { t: "Chip power", d: "Total heat produced by the chip, in watts. Everything that follows is driven by this number.", typ: "5–200 W", eff: "Temperatures above ambient scale roughly linearly with power." },
  "power.hotspots": { t: "Hotspots", d: "Parts of the die that run hotter. Each hotspot takes a share of the chip power (fraction) inside a rectangle given by its centre (x, y) and size (w, h) in mm. The rest is spread evenly.", typ: "0–2 hotspots, fraction 0.2–0.5" },
  // materials
  "materials.k_Cu": { t: "Copper conductivity", d: "Thermal conductivity of the copper matrix.", typ: "380–400 W/mK" },
  "materials.k_d": { t: "Diamond conductivity", d: "Intrinsic diamond conductivity at the reference temperature. At 100% loading all four models use this value for dense pure diamond, with zero porosity.", typ: "1000–2000 W/mK (synthetic diamond)" },
  "materials.d_um": { t: "Particle diameter", d: "Diamond grit size. Each particle has an interface resistance with the copper, and small particles have a lot of interface per volume.", typ: "50–300 µm", eff: "Below the critical diameter d_crit, diamond makes the copper WORSE — the material check turns red." },
  "materials.R_dc": { t: "Diamond/Cu interface resistance", d: "Thermal resistance of the boundary between a diamond particle and copper. Carbide-forming coatings (Cr, Ti, B, W) lower it a lot.", typ: "1e-8 m²K/W coated · 1e-7 uncoated", eff: "Higher → lower effective diamond conductivity and a larger critical diameter." },
  "materials.k_chip": { t: "Chip conductivity", d: "Conductivity of the die material.", typ: "Si ≈ 150 · SiC ≈ 370 · GaN ≈ 130 W/mK" },
  "materials.tim1.k": { t: "TIM1 conductivity", d: "Bulk conductivity of the interface material.", typ: "paste 3–8 · solder 30–60 W/mK" },
  "materials.composite_model": { t: "Composite model", d: "How the conductivity of the Diamond/Cu mixture depends on the diamond fraction v. hj = Hasselman-Johnson (dilute spheres with interface resistance); dem = differential effective medium (better at high fractions); sample = fit the particle conductivity to ONE measured composite; lfa_table = use your measured (v, k) points directly.", typ: "hj for a first look · sample or lfa_table when you have measurements", eff: "Changes κ(v) and therefore how much diamond is worth where." },
  "materials.sample_model": { t: "Model used for the fit", d: "Mixing law that is calibrated to the single measurement (closed-form fit).", typ: "hj, or dem above ~40 % diamond" },
  "materials.k_sample": { t: "Measured composite conductivity", d: "Conductivity of a Diamond/Cu sample you measured (e.g. by laser flash, LFA).", typ: "500–750 W/mK" },
  "materials.v_sample": { t: "Diamond fraction of the sample", d: "Diamond volume fraction of the measured sample (0–1).", typ: "0.4–0.65" },
  "materials.lfa_table": { t: "Measured conductivity table", d: "Enter measured v:k pairs with fractions between 0 and 1. Cover the highest allowed composite loading. Enabling inserts adds no measurement requirement. Pure diamond uses k_d. Legacy ranges extending to 100% use the point at 1 for the composite limit.", typ: "3–6 points" },
  "materials.porosity_max": { t: "Composite porosity", d: "Pore volume fraction measured at the reference diamond loading. Pores reduce conductivity and density. A fully diamond voxel at 100% has zero porosity.", typ: "0 (dense) – 0.05", eff: "Higher → less benefit from the top composite levels." },
  "materials.porosity_reference_fraction": { t: "Reference diamond fraction", d: "The diamond percentage at which the reference porosity was measured. It stays fixed when you change the composite maximum or enable inserts. Older cases start at their original maximum.", typ: "80% for new cases" },
  "materials.porosity_exponent": { t: "Porosity growth exponent", d: "Porosity scales with the diamond fraction divided by the reference diamond fraction, raised to this power. A value of 2 keeps low fractions nearly dense.", typ: "1–3" },
  "materials.rho_Cu": { t: "Copper density", d: "Used for mass, heat capacity and reports.", typ: "8960 kg/m³" },
  "materials.rho_d": { t: "Diamond density", d: "Used for mass, heat capacity and reports.", typ: "3510 kg/m³" },
  "materials.cp_Cu": { t: "Copper specific heat", d: "One number, or polynomial coefficients a, b, c for c_p(T) = a + b (T − T_ref) + c (T − T_ref)². Matters only for transient analyses.", typ: "385 J/kgK" },
  "materials.cp_d": { t: "Diamond specific heat", d: "One number or a, b, c (see copper). Diamond's c_p rises strongly with temperature.", typ: "510 J/kgK at 25 °C (≈ 510, 1.5 for a temperature slope)", eff: "Per volume, diamond stores less heat than copper: under short pulses more diamond can run hotter." },
  "materials.cte_Cu_ppm": { t: "Copper thermal expansion", d: "Coefficient of thermal expansion, reported per cell (Turner mixing) for stress checks. Not used by the thermal optimisation.", typ: "16.5 ppm/K" },
  "materials.cte_d_ppm": { t: "Diamond thermal expansion", d: "Coefficient of thermal expansion of diamond (reported only).", typ: "1.0–1.2 ppm/K" },
  "materials.kd_T_exponent": { t: "Diamond k(T) exponent", d: "k_d,eff(T) = k_d,eff(T_ref) (T_ref/T)^n. 0 switches temperature dependence off. Needs the Python backend.", typ: "0 · about 1–1.3 for synthetic diamond", eff: "Hotter regions conduct less; the solver handles this with Newton iterations." },
  "materials.kCu_T_coeff": { t: "Copper k(T) slope", d: "k_Cu(T) = k_Cu (1 + slope (T − T_ref)). 0 switches it off.", typ: "−1e-4 1/K" },
  "materials.rho_chip": { t: "Chip density", d: "Density of the die (transient heat capacity only).", typ: "Si 2330 · SiC 3210 kg/m³" },
  "materials.cp_chip": { t: "Chip specific heat", d: "Specific heat of the die (transient only).", typ: "Si 700 · SiC 690 J/kgK" },
  // analysis
  "analysis.type": { t: "Steady or transient", d: "steady: the chip runs at constant power forever. transient: the power follows a waveform in time and the optimiser minimises the smoothed peak over chip AND time.", typ: "steady first; transient for pulsed loads", eff: "A transient run solves one system per time step — expect it to be many times slower." },
  "analysis.t_end": { t: "End time", d: "Length of the simulated time window.", typ: "a few pulse lengths" },
  "analysis.dt": { t: "Time step", d: "Implicit (Backward Euler) step: always stable, but accuracy needs several steps per pulse.", typ: "pulse length / 10 or smaller" },
  "analysis.initial_condition": { t: "Start state", d: "uniform: everything starts at one temperature. steady: start from the steady state at the baseline power (a chip that has been idling).", typ: "steady for repeated loads" },
  "analysis.baseline_power_scale": { t: "Baseline power", d: "Power before t = 0 as a multiple of the chip power, used for the steady start.", typ: "0–0.5" },
  "analysis.T_init": { t: "Start temperature", d: "Uniform starting temperature. Leave empty to use the ambient temperature.", typ: "empty" },
  "analysis.ks_time_scale": { t: "KS time scale τ", d: "Each time step enters the smoothed peak with weight Δt/τ, so refining the time step does not change the result. Leave empty for t_end/100.", typ: "empty, or the shortest event to resolve" },
  "analysis.ks_window_start": { t: "Peak window start", d: "Only times from here on count for the peak — e.g. to ignore a start-up transient.", typ: "0 s" },
  "power.waveform.type": { t: "Power waveform", d: "constant: full power throughout. pulse: one pulse from t_on to t_off. periodic_pulse: repeats with the given period.", typ: "pulse" },
  "power.waveform.t_on": { t: "Pulse start", d: "Time when the pulse switches on.", typ: "0 s" },
  "power.waveform.t_off": { t: "Pulse end", d: "Time when the pulse switches off.", typ: "ms – s" },
  "power.waveform.period": { t: "Period", d: "Repetition period of the pulse train (must exceed the pulse length).", typ: "2–10 × pulse length" },
  "power.waveform.peak_scale": { t: "Peak power", d: "Power during the pulse as a multiple of the chip power.", typ: "1–3" },
  "power.waveform.base_scale": { t: "Power between pulses", d: "Power outside the pulses as a multiple of the chip power.", typ: "0–0.3" },
  // manufacturing
  "manufacturing.design_voxel_size_mm": { t: "Design voxel size", d: "Size of the blocks that can be given different diamond fractions in production. One design value per voxel, independent of the simulation mesh. A single number (cube) or dx, dy, dz in the config. Leave empty to design every mesh cell.", typ: "1–3 mm for graded Diamond/Cu parts", eff: "Coarser → fewer design variables and a manufacturable layout; finer → more freedom." },
  "manufacturing.min_voxel_fill": { t: "Merge small voxels", d: "Voxels cut by the part outline that hold less than this share of a full voxel are merged into their largest neighbour.", typ: "0.3" },
  "manufacturing.voxel_filter": { t: "Voxel filter", d: "voxel: smooth the design on the voxel lattice (filter radius applies). none: no smoothing between voxels.", typ: "voxel" },
  "manufacturing.min_rve_diameter_ratio": { t: "RVE size requirement", d: "A composite only behaves like its averaged conductivity over many particles. The smallest design element should be at least this many particle diameters across.", typ: "5–10", eff: "The check warns (or stops) when voxels or cells are too small for the particle size." },
  "manufacturing.rve_policy": { t: "RVE check", d: "warn: report and continue. error: stop before solving. off: skip the check.", typ: "warn" },
  "manufacturing.min_mesh_size_mm": { t: "Minimum mesh size", d: "Lower bound for local mesh refinement of thin chip/TIM layers in STEP models. Leave empty for automatic.", typ: "empty, or ~1/3 of the layer thickness" },
  "chart.transient": { t: "Transient trace", d: "Peak chip temperature T_max and the smoothed per-step KS value of the final design over time, with the chip power below (mean power of each time step). The optimiser minimised (or constrained) the smooth peak over all chip cells AND all time steps.", typ: "The peak usually sits at the end of the hottest pulse." },
  "optimization.ks_beta_max": { t: "KS β cap", d: "Limit automatic KS tightening in Problem 1. A blank field uses the existing steady policy or a transient cap of at least 50 1/K. If the limit is still inside the KS margin, the damped shift can take over.", typ: "Optional" },
  "materials.K_Cu_GPa": { t: "Copper bulk modulus", d: "Used to weight copper in the composite thermal expansion model.", typ: "140 GPa" },
  "materials.K_d_GPa": { t: "Diamond bulk modulus", d: "Used to weight diamond in the composite thermal expansion model.", typ: "443 GPa" },
  "materials.T_ref": { t: "Material reference temperature", d: "Reference for the conductivity and heat-capacity models.", typ: "298.15 K" },
  "analysis.time_steps": { t: "Explicit step end times", d: "Enter increasing times in seconds. Leave empty to use End time and Time step.", typ: "0.01, 0.02, 0.05" },
  "manufacturing.voxel_origin_mm": { t: "Voxel lattice origin", d: "Enter the origin in STEP or model coordinates. Leave empty to anchor the grid to the design region.", typ: "0, 0, 0 mm" },
  "power.waveform.points": { t: "Piecewise-linear waveform", d: "Enter increasing time and power scale pairs. Scale is relative to the nominal chip power.", typ: "0:0.3, 0.1:3, 0.2:0.3" },
  "materials.tim1.R_contact": { t: "TIM1 contact resistance", d: "Extra resistance of the two contact surfaces of the TIM, added to its bulk resistance.", typ: "1e-6 – 1e-5 m²K/W" },
  // exterior
  "exterior.model": { t: "Air-side model", d: "How the cooling by air is described. It is computed once and then kept fixed (“frozen”) during the optimisation. “correlation” estimates it from the air speed; “uniform” uses one heat-transfer coefficient everywhere; “csv” imports values from your own CFD simulation.", typ: "correlation" },
  "exterior.U_air": { t: "Air speed", d: "Speed of the forced airflow through the fins.", typ: "1–15 m/s", eff: "Faster air → better cooling everywhere; the share of the problem diamond can fix becomes larger." },
  "exterior.flow_axis": { t: "Flow direction", d: "Axis the air flows along. With y the air flows along the fin channels (normal for plate fins).", typ: "y" },
  "exterior.h_uniform": { t: "Uniform h", d: "Heat-transfer coefficient used on every outer surface.", typ: "natural convection 5–10 · forced air 20–150 W/m²K" },
  "exterior.csv": { t: "CFD import file", d: "CSV with columns x,y,z,h,Tref (SI units), e.g. sampled from a baseline OpenFOAM run. Each surface face takes the nearest point.", typ: "" },
  "exterior.T_in": { t: "Air inlet temperature", d: "Temperature of the incoming air. It warms up as it flows through the fins.", typ: "298 K (25 °C)" },
  "exterior.T_amb": { t: "Ambient temperature", d: "Temperature of the surroundings, used for radiation.", typ: "298 K" },
  "exterior.h_bottom": { t: "h underside", d: "Cooling of the underside of the base and the chip sides — usually weak, still air.", typ: "2–10 W/m²K" },
  "exterior.h_chip_bottom": { t: "h chip bottom", d: "Heat leaving through the board side of the chip. 0 = insulated (all heat goes into the heat sink).", typ: "0" },
  "exterior.emissivity": { t: "Emissivity ε", d: "How well the surface radiates heat (0–1).", typ: "polished Cu 0.03 · oxidised 0.6 · black anodised/coated 0.85" },
  "exterior.radiation": { t: "Radiation", d: "Include heat lost by thermal radiation from the outer surfaces.", typ: "on" },
  // optimiser
  "optimization.v_min": { t: "Minimum local diamond fraction", d: "The minimum diamond volume fraction in eligible design cells. Apply it to all eligible cells or to diamond-filled cells only. Diamond-filled-only allows cells to stay pure copper at 0%.", typ: "0% for new cases" },
  "optimization.v_max": { t: "Composite maximum", d: "Set the highest diamond percentage that your copper composite can contain. Enter a value below 100%. Enable the separate insert option to add pure diamond.", typ: "80% for new cases" },
  "optimization.allow_pure_diamond": { t: "Pure diamond inserts", d: "Allow a cell or voxel to contain exactly 100% dense diamond. Its conductivity uses k_d and its porosity is zero. An 80% composite maximum still excludes every intermediate fraction above 80% and below 100%.", typ: "Off for new cases" },
  "optimization.filter_radius": { t: "Filter radius", d: "Length scale for smoothing the design. Check actual block sizes and connectivity separately.", typ: "1–2 × the cell size", eff: "Larger → smoother, blobbier design; too small → noisy patterns." },
  "optimization.ks_beta": { t: "KS sharpness β", d: "The peak chip temperature is replaced by a smooth “soft maximum” T_KS so it can be differentiated. The steady sum form bounds the peak from above. For transient or mean aggregation, check the actual peak directly. β controls how tight that bound is.", typ: "3–10 1/K", eff: "Higher → T_KS closer to T_max (less conservative), but a harder optimisation." },
  "exterior.radiation_view_factor": { t: "Radiation view factor", d: "How much of the sky each surface sees. “channel” accounts for fins facing each other: inside a fin channel a wall sees the open air only through the gap (view factor ≈ 0.1–0.3), so it radiates far less than an exposed surface. “one” treats every surface as fully exposed (older, optimistic behaviour).", typ: "channel", eff: "“one” overestimates radiation cooling inside the channels by roughly 10–25 % of the convective h." },
  "optimization.mma.move": { t: "MMA move limit", d: "How much any cell’s diamond fraction may change in one iteration, as a share of v_max.", typ: "0.1–0.3", eff: "Smaller → steadier but slower convergence." },
  "backend": { t: "Solver backend", d: "“python” runs everywhere. “openfoam” uses the custom OpenFOAM solver gradThermalOptFoam (OpenFOAM must be installed and the solver compiled).", typ: "python" },
  // problems
  "p1.kj_kind": { t: "How K_j is given", d: "Relative: as a position between the two Stage 0 bounds, so you do not need to know temperatures in advance. Absolute: a temperature in kelvin.", typ: "Relative" },
  "p1.kj": { t: "Temperature limit K_j", d: "The peak junction temperature T_max the design must meet. Relative 0 uses the coolest allowed uniform design. Relative 1 uses the uniform design with the lowest allowed diamond loading.", typ: "relative 0.3–0.7", eff: "A lower temperature limit generally requires more diamond." },
  "optimization.problem1.max_iter": { t: "Max iterations", d: "Upper limit for the number of optimisation steps. The run usually stops earlier when the design stops changing.", typ: "50–100" },
  "p2.vb": { t: "Diamond budget", d: "The maximum diamond volume as a percentage of the selected Design parts' net solid volume. A Z limit restricts where diamond can be placed.", typ: "10% of Design parts", eff: "The budget stops limiting loading when it reaches the capacity at v_max." },
  "p1.levels": { t: "Default material recipes", d: "Enter the percentages available for the first manufacturing layout. After a continuous design is saved, you can analyse another set from Results. With inserts enabled, enter only 100 for an all-diamond design.", typ: "0, 40, 80" },
  "p2.levels": { t: "Discrete levels", d: "List percentages in ascending order. Start at the local minimum, or at 0 for the diamond-filled scope. With explicit composite limits, grades may stop below the cap. Only include 100% when pure inserts are enabled. Legacy cases may require both endpoints. With inserts on, enter only 100 for an all-diamond design.", typ: "0, 40, 80 or 0, 40, 80, 100", eff: "Changing limits keeps interior levels that still fit." },
  "p2.betas": { t: "β continuation", d: "After the continuous phase the design is pushed towards the levels in steps of increasing sharpness β. More steps → cleaner levels, longer run.", typ: "2, 4, 8, 16" },
  "optimization.problem2.continuous_iter": { t: "Continuous iterations", d: "Iterations without level snapping, used to find a good overall layout first.", typ: "20–40" },
  "optimization.problem2.iter_per_beta": { t: "Iterations per β", d: "Iterations spent at each sharpness step.", typ: "10–20" },
  // KPIs & panels
  "kpi.T": { t: "Junction temperature", d: "The big number is the true peak chip temperature T_max — the one to report. T_KS is the smooth optimisation metric. Its steady sum form is an upper bound. The bar shows how much of the possible improvement you have: left end = pure copper, right end = best uniform loading. The thin tick marks the limit K_j.", typ: "" },
  "kpi.V": { t: "Diamond volume", d: "Total diamond volume, its share of the selected Design parts' net solid volume, and its mass. The tick marks the budget against full-loading capacity in Problem 2.", typ: "" },
  "kpi.C": { t: "Constraint", d: "Whether the rule of the problem is met. Problem 1 checks T_max against K_j with a 0.01 K tolerance. Problem 2: the share of the diamond budget used must be ≤ 100 %.", typ: "" },
  "kpi.P": { t: "Progress", d: "Current iteration, the optimisation phase and the greyness (0 = every cell sits exactly on a level, 1 = everything in between).", typ: "" },
  "panel.temp": { t: "Temperature history", d: "One point per iteration. The dotted lines are the Stage 0 bounds (pure copper and the best uniform recipe); the dashed line is the limit K_j. Shaded bands mark the projection stages β.", typ: "" },
  "panel.vol": { t: "Diamond history", d: "Diamond use per iteration as a percentage of the selected Design parts' total solid volume. The dashed line is the Problem 2 budget.", typ: "" },
  "panel.3d": { t: "3D result view", d: "Show the diamond fraction, solid temperature or a prepared CHT field. Use Solid visibility to reveal the interior. Baseline streamlines include their own speed legend. Drag to rotate and scroll to zoom.", typ: "" },
  "panel.slice": { t: "Field slice", d: "A cut through the part. Choose the field (v_d diamond fraction, T temperature, κ conductivity) and the cut (Top, Front, Side), then move the slider. Hover a cell to read its values.", typ: "" },
  "card.material": { t: "Material check", d: "The curve shows the composite conductivity. A separate point at 100% represents a pure diamond insert with intrinsic conductivity k_d. The ratio compares the highest available recipe with copper.", typ: "k̃ ≈ 1.5–2.5 for Diamond/Cu" },
};

function helpHTML(k) {
  const h = HELP[k]; if (!h) return "";
  return `<div class="t-head">${h.t}</div><div class="t-help">${h.d}</div>${h.typ ? `<div class="t-meta"><b>Typical</b> ${h.typ}</div>` : ""}${h.eff ? `<div class="t-meta"><b>Effect</b> ${h.eff}</div>` : ""}`;
}
function bindHelp() {
  const show = (el) => {
    tip.node.classList.add("help");  // before measuring: narrower layout
    tip.showAt(helpHTML(el.dataset.help), el.getBoundingClientRect(), "bottom");
  };
  const hide = () => { tip.hide(); tip.node.classList.remove("help"); };
  document.addEventListener("mouseover", (e) => { const el = e.target.closest(".info"); if (el) show(el); });
  document.addEventListener("mouseout", (e) => { if (e.target.closest(".info")) hide(); });
  document.addEventListener("focusin", (e) => { if (e.target.matches(".info")) show(e.target); });
  document.addEventListener("focusout", (e) => { if (e.target.matches(".info")) hide(); });
  document.addEventListener("click", (e) => { if (e.target.closest(".info")) { e.preventDefault(); e.stopPropagation(); } }, true);
}

// =================================================================== 2. spotlight coach
const Coach = {
  steps: [], i: 0, el: null, waiting: null,
  build() {
    if (this.el) return;
    const d = document.createElement("div");
    d.className = "coach"; d.hidden = true;
    d.innerHTML = `<div class="coach-hole"></div><div class="coach-card" role="dialog" aria-modal="false" aria-live="polite"><div class="coach-inner">
      <div class="coach-step"></div><h4></h4><div class="coach-body"></div>
      <div class="coach-foot"><button class="coach-skip"></button><span style="flex:1"></span><button class="coach-prev">Back</button><button class="coach-next">Next</button></div></div></div>`;
    document.body.appendChild(d);
    this.el = d;
    $(".coach-skip", d).onclick = () => this.end(true);
    $(".coach-prev", d).onclick = () => this.go(this.i - 1);
    $(".coach-next", d).onclick = () => this.go(this.i + 1);
    addEventListener("resize", () => this.place());
    document.addEventListener("scroll", () => this.place(), true);
    addEventListener("keydown", (e) => {
      if (this.el.hidden) return;
      if (e.key === "Escape") this.end(true);
      else if (e.key === "ArrowRight" && !this.steps[this.i].wait) this.go(this.i + 1);
      else if (e.key === "ArrowLeft") this.go(this.i - 1);
    });
  },
  start(steps, { name = "tour", onEnd } = {}) {
    this.build(); Learn.close(); tip.hide();
    this.steps = steps; this.name = name; this.onEnd = onEnd; this.el.hidden = false; this.started = false;
    this.go(0);
  },
  go(i) {
    if (i < 0) return;
    if (i >= this.steps.length) return this.end(false);
    const dir = this.started ? Math.sign(i - this.i) : 0;
    this.started = true;
    this.i = i;
    const st = this.steps[i];
    if (st.before) st.before();
    const c = $(".coach-card", this.el);
    $(".coach-step", c).textContent = this.steps.length > 1 ? `${i + 1} / ${this.steps.length}` : "";
    $("h4", c).innerHTML = st.title;
    $(".coach-body", c).innerHTML = st.body;
    $(".coach-prev", c).style.visibility = i > 0 && !st.noBack ? "visible" : "hidden";
    const next = $(".coach-next", c);
    next.hidden = !!st.wait || !!st.hideNext;
    next.textContent = st.nextLabel || (i === this.steps.length - 1 ? "Finish" : "Next");
    $(".coach-skip", c).textContent = st.skipLabel || (this.steps.length > 1 ? "Skip" : "Close");
    this.waiting = st.wait || null;
    $$(".coach-body [data-coach-act]", c).forEach((b) => (b.onclick = () => Learn.act(b.dataset.coachAct)));
    const t = st.el && $(st.el);
    if (t?.closest("#results-page")?.hidden) cadControls.showResults();
    if (t) t.scrollIntoView({ block: "center", inline: "nearest", behavior: "smooth" });
    this.target = t;
    c.classList.remove("in", "fwd", "back", "first"); void c.offsetWidth;
    c.classList.add("in", dir > 0 ? "fwd" : dir < 0 ? "back" : "first");
    this.place(); setTimeout(() => this.place(), 380);
    next.focus({ preventScroll: true });
  },
  place() {
    if (!this.el || this.el.hidden) return;
    const hole = $(".coach-hole", this.el), card = $(".coach-card", this.el);
    const W = innerWidth, H = innerHeight, cw = card.offsetWidth, ch = card.offsetHeight, gap = 16;
    if (!this.target) {
      hole.style.cssText = `left:${W / 2}px;top:${H / 2}px;width:0;height:0`;
      card.style.left = `${(W - cw) / 2}px`; card.style.top = `${(H - ch) / 2}px`; return;
    }
    const r = this.target.getBoundingClientRect(), p = 8;
    const x = Math.max(4, r.left - p), y = Math.max(4, r.top - p), w = Math.min(W - 8, r.width + 2 * p), h = Math.min(H - 8, r.height + 2 * p);
    hole.style.cssText = `left:${x}px;top:${y}px;width:${w}px;height:${h}px`;
    let left, top;
    if (x + w + gap + cw < W) { left = x + w + gap; top = y + h / 2 - ch / 2; }
    else if (y + h + gap + ch < H) { left = x + w / 2 - cw / 2; top = y + h + gap; }
    else if (y - gap - ch > 0) { left = x + w / 2 - cw / 2; top = y - gap - ch; }
    else if (x - gap - cw > 0) { left = x - gap - cw; top = y + h / 2 - ch / 2; }
    else { left = W - cw - 20; top = H - ch - 20; }
    card.style.left = `${Math.round(Math.min(Math.max(12, left), W - cw - 12))}px`;
    card.style.top = `${Math.round(Math.min(Math.max(72, top), H - ch - 12))}px`;
  },
  end(skipped) {
    if (!this.el || this.el.hidden) return;
    this.el.hidden = true; this.waiting = null;
    if (this.onEnd) this.onEnd(skipped);
  },
  signal(evt) { if (this.waiting === evt && !this.el.hidden) this.go(this.i + 1); },
};

// =================================================================== tours
const TOURS = {
  main: () => [
    { title: "From project to layout", body: "Thego places diamond in a copper part to reduce peak junction temperature or save material. Use the arrow keys to explore, <kbd>Esc</kbd> to exit and <b>Learn</b> to return." },
    { el: "#case-select", title: "Choose a project and case", body: "Select the <b>Project</b> first. Each <b>Case</b> holds geometry, materials, heat sources and boundary conditions. Use <b>Import STEP</b> for an assembly." },
    { el: "#mode-seg", title: "Choose the constraint", body: "<b>Problem 1</b> minimises diamond use under a temperature limit.<br><b>Problem 2</b> minimises temperature under a diamond budget." },
    { el: "#material-card", title: "Check the material", body: "Inspect the conductivity curve and local limits. Small particles or high interface resistance can reduce conductivity below that of copper." },
    { el: "#sections", title: "Review the inputs", body: "Expand the sections to check power, materials, cooling and manufacturing limits. Hover over ⓘ for help." },
    { el: "#run-btn", title: "Choose where to run", body: "<b>Run</b> starts a local solve. <b>Run on Colab</b> uploads the inputs for the selected cloud task. Check the case and runtime before submitting." },
    { el: "#kpis", title: "Read the indicators", body: "Check the peak temperature, diamond volume, constraint and progress. During a run, these refer to the current iteration." },
    { el: "#chart-temp", title: "Inspect the trend", body: "Hover to inspect individual iterations. Use the stopping reason, constraint and design changes to assess convergence." },
    { el: "#v3d", title: "Explore the layout", body: "Drag to rotate and scroll to zoom. Raise the display threshold to highlight diamond-rich regions. This leaves the material volume unchanged." },
    { el: "#panel-3d .expand-btn", title: "Expand a panel", body: "Click the expand button on a chart or view for a closer look. Press <kbd>Esc</kbd> to return." },
    { el: "#slice", title: "Look inside the part", body: "Switch between diamond fraction, temperature and conductivity. Move the slice to see where heat spreads from each chip." },
    { el: ".tabs", title: "Check the final solve", body: "Read the solver <b>Log</b>, review <b>Iterations</b> and open <b>Summary &amp; BOM</b> for the final check and bill of materials." },
    { el: "#runs-btn", title: "Revisit a run", body: "Find earlier results in <b>Runs</b>. Match geometry, monitor regions and cooling conditions before comparing designs." },
    { el: "#learn-btn", title: "Keep learning", body: `<p>Try the guided demo in Quick Start or explore the equations and the forced-air worked example in Detailed Guide.</p><button class="act primary" data-coach-act="lesson-open">Open Learn</button>`, nextLabel: "Finish" },
  ],
  first: () => [
    { el: "#mode-seg", title: "Problem 2 demo loaded", noBack: true, body: "The demo budgets 25% of the maximum allowed diamond volume. The form expresses the same amount as a share of the design part." },
    { el: "#sections details[data-id=mesh]", before: () => openSection("mesh"), title: "Inspect the demo mesh", body: "A coarse 2 mm mesh and short iteration schedule keep this exercise quick." },
    { el: "#material-card", title: "Check the material", body: "Compare the particle and critical diameters. Review warnings and the conductivity curve before running." },
    { el: "#run-btn", title: "Start the demo", body: "Click <b>Run</b> at the bottom left to solve locally. The tour will continue when the run starts.", wait: "run-started" },
    { el: "#chart-temp", title: "Watch the iterations", noBack: true, body: "Each point represents an iteration. The optimiser first finds a continuous field, then projects it towards material grades. The results tour starts when the run finishes.", nextLabel: "Got it" },
  ],
  results: () => [
    { el: "#kpis", title: "Peak and volume", body: "Use T<sub>max</sub> for the peak junction temperature. T<sub>KS</sub> is a smooth indicator. Check <b>Diamond volume</b> and <b>Constraint</b> together." },
    { el: "#chart-temp", title: "Inspect the last iteration", body: "Compare the trend with copper and the best uniform reference. Check the constraint and stopping reason even if the curve is flat." },
    { el: "#v3d", title: "Find the diamond", body: "Rotate the part and vary the threshold to see how diamond-rich regions connect to the hot spots." },
    { el: "#slice", before: () => clickIf("#field-seg [data-field=T]"), title: "Trace heat flow", body: "Move the temperature slice in different directions to inspect gradients around each chip." },
    { el: ".tabs", before: () => clickIf("[data-tab=summary]"), title: "Read the final result", body: "In <b>Verified design</b>, check the final layout’s temperature, constraint and bill of materials. Record whether the solver held the air side fixed or solved the full coupled problem." },
    { el: "#runs-btn", title: "Compare recipes", body: "Open a saved run in <b>Runs</b>. If the continuous design is available, use <b>Material recipe comparison</b> to evaluate another set of grades." },
  ],
};
function clickIf(sel) { const b = $(sel); if (b) b.click(); }
function openSection(id) { const d = $(`#sections details[data-id=${id}]`); if (d) d.open = true; }

// =================================================================== 3. tutorial centre
const DONE_KEY = "cw-lessons-done";
function doneSet() {
  try {
    const ids = JSON.parse(localStorage.getItem(DONE_KEY) || "[]");
    return new Set(Array.isArray(ids) ? ids : []);
  } catch (error) {
    console.warn("Learn could not read saved progress", error.name);
    return new Set();
  }
}
const markDone = (id) => { const s = doneSet(); s.add(id); localStorage.setItem(DONE_KEY, JSON.stringify([...s])); };

const STACK_SVG = `<svg class="diagram" viewBox="0 0 520 230" role="img" aria-label="Heat flows from a chip through TIM1 and the base to the cooling fins">
  <defs><marker id="ah" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10z" fill="var(--s2)"/></marker>
  <marker id="ab" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10z" fill="var(--s1)"/></marker></defs>
  ${[0, 1, 2, 3, 4, 5].map((i) => `<rect x="${92 + i * 58}" y="40" width="14" height="92" rx="2" fill="#c27a45"/>`).join("")}
  <rect x="92" y="128" width="304" height="40" rx="4" fill="#c27a45"/>
  <ellipse cx="244" cy="150" rx="70" ry="16" fill="var(--s1)" opacity=".85"/>
  ${[[214, 146], [232, 156], [250, 143], [268, 153], [228, 140], [258, 160], [282, 146], [204, 156]].map(([x, y]) => `<path d="M${x},${y - 4} l4,4 -4,4 -4,-4z" fill="#fff" opacity=".85"/>`).join("")}
  <rect x="214" y="168" width="60" height="5" fill="#c9a24a"/><rect x="214" y="173" width="60" height="14" rx="2" fill="#41464d"/>
  <path d="M244 190 v-14" stroke="var(--s2)" stroke-width="2" marker-end="url(#ah)"/>
  <path d="M244 140 C 200 125, 150 120, 113 92" fill="none" stroke="var(--s2)" stroke-width="2" stroke-dasharray="4 3" marker-end="url(#ah)"/>
  <path d="M244 140 C 290 125, 340 120, 380 92" fill="none" stroke="var(--s2)" stroke-width="2" stroke-dasharray="4 3" marker-end="url(#ah)"/>
  <path d="M30 70 h46" stroke="var(--s1)" stroke-width="2" marker-end="url(#ab)"/><path d="M30 98 h46" stroke="var(--s1)" stroke-width="2" marker-end="url(#ab)"/>
  <text x="18" y="58" class="dl">Airflow</text>
  <text x="410" y="70" class="dl">Cooling fins</text><text x="410" y="150" class="dl">Cu base</text>
  <text x="300" y="207" class="dl">Chip</text><text x="300" y="185" class="dl">TIM1</text>
  <text x="96" y="208" class="dl" fill="var(--s1)">Diamond</text>
  <path d="M168 200 C 190 190, 196 172, 196 160" fill="none" stroke="var(--ink-3)" stroke-width="1"/>
</svg>`;

const LESSONS = [
  { id: "welcome", title: "What Thego does", mins: 1, html: () => `
    <p class="lead">Find where diamond can do the most to cool a chip.</p>
    <p>Choose a <b>Project</b>, then select a <b>Case</b> or import a STEP assembly. Identify the chips, how they are cooled and which parts can change material.</p>
    ${STACK_SVG}
    <p><b>Problem 1</b> uses as little diamond as possible while meeting a temperature limit. <b>Problem 2</b> seeks the lowest peak temperature within a diamond budget. Each produces a map of where to place material when optimisation succeeds.</p>
    <div class="acts"><button class="act primary" data-act="tour">Take the tour</button><button class="act" data-act="lesson:detail-project">Explore the theory</button><button class="act" data-lesson="detail-rx">Forced-air worked example →</button></div>` },
  { id: "first", title: "Your first run", mins: 3, hands: true, html: () => `
    <p class="lead">Practise Problem 2 on the built-in heat sink.</p>
    <ol class="steps">
      <li>Save any settings you want to keep. The guide switches cases and needs a project containing <b>demo_heatsink_3d</b>.</li>
      <li>The demo uses the Python solver, a coarse 2 mm mesh and a short iteration schedule. It budgets 25% of the maximum allowed diamond volume. The form converts this to a percentage of the design part.</li>
      <li>Review the material and budget, then click <b>Run</b> to start the local solve.</li>
      <li>Read the peak junction temperature, diamond volume and constraint. Check mesh sensitivity before applying a design in practice.</li>
    </ol>
    <div class="acts"><button class="act primary" data-act="quickstart">Load guided demo</button><button class="act" data-act="restore">Reload current case</button></div>` },
  { id: "results", title: "Read the results", mins: 2, html: () => `
    <p class="lead">Check the constraint first, then inspect the layout.</p>
    <dl class="knobs">${[
      ["Junction temperature", "#kpis", "Report the peak T<sub>max</sub>. The smooth optimisation metric T<sub>KS</sub> may differ."],
      ["Diamond volume", "#kpis .kpi:nth-child(2)", "Check the value in mm³ and which volume the percentage refers to."],
      ["Constraint", "#kpis .kpi:nth-child(3)", "Check the temperature limit for Problem 1 and the budget for Problem 2."],
      ["Iterations", "#chart-temp", "Use the stopping reason and constraint alongside the curve."],
      ["Layout", "#v3d", "Rotate the part and inspect slices. The threshold changes visibility only."],
      ["Final check", ".tabs", "Open Summary &amp; BOM for the verified design and material totals."],
    ].map(([title, target, text]) => `<dt>${title} <button class="act sm" data-act="spot:${target}">Show</button></dt><dd>${text}</dd>`).join("")}</dl>
    <div class="acts"><button class="act primary" data-act="results-tour">Take the results tour</button><button class="act" data-act="open-runs">Open Runs</button></div>` },
  { id: "analyzer", title: "Results Analyzer", mins: 2, html: () => `
    <p class="lead">Use <b>Analyze ↗</b> beside <b>Thermal stress</b> to open saved fields in a separate tab. The viewer reads completed results without starting a solver.</p>
    <p>Choose the reference under <b>A</b>. Use <b>Compare</b> to choose <b>B</b> from a project or <b>Import result</b> to preview a single-result package. Results are grouped by study and design. Expand a row for its source, saved time and workspace alias. Expand <b>similar records</b> to select an earlier analysis. Open <b>Source &amp; checks</b> for the audit.</p>
    <p>In <b>Geometry</b>, tick a box to show or hide a part. Click its name to highlight it or double-click to isolate it. <b>Restore</b> brings back the previous selection, layout and camera. Use <b>Fit to view</b> to frame the visible parts. In <b>Boundary patches</b>, <b>All</b> fits the patches that carry the current quantity into one view.</p>
    <p>For a volume field, open <b>Slice</b> in the toolbar. Choose XY, XZ, YZ or a custom normal. Drag to preview and release to cut, or type a coordinate in mm and press <b>Apply</b>. <b>+ Model</b> adds a translucent reference. Toggle <b>Vectors</b> to hide arrows. <b>Off</b> returns to the volume.</p>
    <p>With <b>Temperature</b> selected, enable <b>Heat flux arrows</b>. Colour shows temperature in K. Arrow length shows conductive heat flux in W/m². Adjust density and scale under <b>Display</b>. Choose <b>Probe</b> for the components.</p>
    <h3>Two forced-air comparisons</h3>
    <div class="cmp"><section><h5>OpenFOAM</h5><p>Choose an accepted copper baseline for A and its coupled Problem 2 verification for B. Under <b>Solid regions</b>, select the same chip and temperature.</p><button class="act" data-lesson="detail-analyzer-flow">Compare temperatures</button></section>
    <section><h5>CalculiX</h5><p>Choose the two matching structural analyses driven by those thermal fields. Select <b>Interfaces → Combined</b>, choose a TIM1 face and observe from the TIM1 side.</p><button class="act" data-lesson="detail-analyzer-stress">Read interface arrows</button></section></div>
    <p>Open <b>Difference</b> and check <b>Compatibility</b>. The sign is <b>B − A</b>. A negative temperature change means cooler at that location. The normal stress map uses positive tension. Its arrows show the change in shear.</p>
    <p>Missing field or mesh mismatch? Inspect each saved result separately. A demo or a comparison with changed loads cannot establish a material benefit.</p>` },
  { id: "problems", title: "Choose a problem", mins: 2, html: () => `
    <p class="lead">Which engineering limit must your design meet?</p>
    <div class="cmp"><section><h5>Problem 1</h5><p><b>Save diamond under a temperature limit</b></p><p>At 25 °C ambient, a 65 °C copper peak gives a 40 K rise. Reducing that rise by ${ThegoGuide.reduction}% sets a ${ThegoGuide.riseExample(ThegoGuide.reduction).target} °C limit.</p><p>Try the same reduction on a fictional assembly with a different copper peak.</p><button class="act" data-act="rx-practice">Try the 1% precheck</button></section>
    <section><h5>Problem 2</h5><p><b>Cool the chip under a volume budget</b></p><p>Enter a share of the design volume. A 40% budget for a 250 mm³ lid allows 100 mm³ of diamond.</p><p>A voxel can exceed 40% if it respects the local limits.</p></section></div>
    <p>If Problem 1 stops at Stage 0, record the gap between the best uniform candidate and the limit. Check Problem 2 independently.</p>
    <div class="acts"><button class="act" data-act="lesson:detail-limits">Try the temperature slider</button></div>
    <p>The separate midpoint demo changes the current form using two uniform references.</p>
    <div class="acts"><button class="act" data-act="load-p1">Set midpoint limit</button></div>` },
  { id: "params", title: "Six checks before a run", mins: 2, html: () => `
    <dl class="knobs">${[
      ["Power and size", "power", "Check the units, each chip’s power and the total heat input."],
      ["Cooling", "exterior", "Check air temperature, speed and radiation. Count each heat loss once."],
      ["Particles", "materials", "Review the conductivity curve and critical diameter. Match measurements to the intended process."],
      ["Local fraction", "optimiser", "Set the composite range, for example 0–80%. Enable 100% pure inserts separately. Check where the minimum applies."],
      ["Filter and grades", "optimiser", "The radius controls spatial smoothing. Recipe levels specify allowable final compositions."],
      ["Mesh", "mesh", "Resolve thin layers and hot spots. A design voxel may cover several thermal cells."],
    ].map(([title, target, text]) => `<dt>${title} <button class="act sm" data-act="spot-open:${target}">Show</button></dt><dd>${text}</dd>`).join("")}</dl>
    <p>Available settings depend on the case. For STEP parts, edit material and power in <b>Configure STEP</b>.</p>` },
  { id: "advanced", title: "Cloud runs and recipes", mins: 2, html: () => `
    <dl class="knobs">
      <dt>Pulsed loads</dt><dd>Where supported, select transient <b>Analysis</b> and set the waveform, time step and observation window. Short pulses can store heat in the solid.</dd>
      <dt>Manufacturing</dt><dd>Set voxel size under <b>Manufacturing</b>. In <b>Materials</b>, use a single sample or multi-point LFA conductivity data.</dd>
      <dt>Run on Colab</dt><dd>Check the project and runtime. Choose <b>Current problem</b> for one problem, <b>Full OpenFOAM study</b> for a new study or <b>P1 + P2 · Reuse Cu baseline</b> for an accepted baseline. Submitting uploads the selected task’s inputs.</dd>
      <dt>More recipes</dt><dd>Set 0, 60, 65, 70, 75% before a run. Once the continuous field is saved, add 0, 20, 40, 60, 80% in <b>Material recipe comparison</b> and compare the final solves.</dd>
    </dl><div class="acts"><button class="act" data-act="lesson:detail-baseline">Frozen walls</button><button class="act" data-act="lesson:detail-grades">Recipe projection</button></div>` },
  { id: "trouble", title: "Troubleshooting", mins: 2, html: () => `
    <dl class="knobs">
      <dt>Run unavailable</dt><dd>Read the form warning. Check power shares, fraction bounds, pure copper eligibility and recipe levels. A 100% grade requires inserts.</dd>
      <dt>Critical diameter</dt><dd>Check particle units and interface resistance. Very small particles can make the composite less conductive than copper.</dd>
      <dt>INFEASIBLE or trivial</dt><dd>Check Stage 0. The uniform reference may exceed the limit, or the minimum allowed design may already pass. Record the precheck outcome separately.</dd>
      <dt>Small KS margin</dt><dd>Compare T<sub>max</sub> and T<sub>KS</sub> to the limit. Review the effective smoothing parameter and check constraints again after grading.</dd>
      <dt>OpenFOAM stalls</dt><dd>Read the log and check mesh quality, energy balance and checkpoint status. Use a coarse mesh for diagnosis. Only reuse an accepted baseline.</dd>
    </dl>` },
  { id: "glossary", title: "Glossary", mins: 0, html: () => `
    <input class="input gl-search" placeholder="Search terms such as junction, KS or voxel" aria-label="Search glossary">
    <p class="gl-empty" hidden>No matches. Try a different term.</p>
    <dl class="gloss">${GLOSSARY.map(([t, d]) => `<div class="g"><dt>${t}</dt><dd>${d}</dd></div>`).join("")}</dl>` },
];

const GLOSSARY = [
  ["Voxel", "A design block with one material variable. It may cover several thermal cells."],
  ["v<sub>d</sub> · diamond fraction", "The local volume share of diamond. 0% means copper and 100% means a pure diamond insert."],
  ["v<sub>max</sub> · upper bound", "Check the local composite ceiling and whether pure inserts are enabled."],
  ["V<sub>dia</sub> · diamond volume", "Sum of each cell volume multiplied by its diamond fraction."],
  ["κ · conductivity", "How easily a material conducts heat, in W/(m·K)."],
  ["k̃ · conductivity ratio", "Candidate conductivity divided by copper conductivity."],
  ["Hasselman–Johnson", "Estimates composite conductivity from particle size, interface resistance and composition."],
  ["Critical diameter", "Particle size where the effective particle conductivity equals that of copper in the model."],
  ["R<sub>dc</sub> · interface resistance", "Area-specific resistance between diamond and copper, in m²·K/W."],
  ["TIM1", "Thermal interface material between a chip and its heat spreader."],
  ["Junction temperature", "Temperature evaluated in the selected chip monitor regions."],
  ["T<sub>max</sub> · peak", "Highest computed temperature in the monitors. Include the observation window for a transient."],
  ["T<sub>KS</sub> · smooth peak", "Differentiable Kreisselmeier–Steinhauser measure. The steady sum form bounds the peak from above."],
  ["K<sub>j</sub> · limit", "Maximum allowed junction temperature in Problem 1."],
  ["V<sub>budget</sub>", "Total diamond volume allowed in Problem 2."],
  ["Stage 0 · precheck", "Checks materials and solves the copper and allowed uniform references."],
  ["Stage 1 · optimisation", "Repeatedly solves temperatures and gradients and updates the layout."],
  ["Stage 2 · final check", "Applies configured grading and repairs, then solves the final layout."],
  ["CHT · conjugate heat transfer", "Coupled calculation of heat transfer in the fluid and solid."],
  ["Frozen exterior", "Local heat transfer conditions from a baseline are held fixed during optimisation."],
  ["h · heat transfer coefficient", "Heat flow per unit area and temperature difference, in W/(m²·K)."],
  ["Topology optimisation", "Search for a spatial distribution of material under constraints."],
  ["Sensitivity", "Change in a response per small change in a design variable."],
  ["Adjoint", "An auxiliary solve used to compute a response gradient for many variables."],
  ["MMA", "Method of Moving Asymptotes. Uses gradients to update a constrained design."],
  ["Helmholtz filter", "Smooths the spatial distribution over a chosen length scale."],
  ["Projection and β", "Projection moves fractions towards recipe levels. Larger β sharpens the transition."],
  ["Greyness", "Measures how far local values lie from the permitted levels."],
  ["Iteration", "One cycle of solving, computing sensitivities and updating a design."],
  ["BOM", "Bill of materials, including volumes and masses."],
  ["VTK", "3D result format readable by ParaView."],
];

const LEARN_TRACKS = { quick: LESSONS, detail: [...ThegoGuide.lessons, ThegoForcedAirExample] };

const Learn = {
  el: null, reading: {}, track: "quick", at: { quick: LESSONS[0].id, detail: ThegoGuide.lessons[0].id },
  build() {
    if (this.el) return;
    const d = document.createElement("dialog");
    d.className = "learn"; d.hidden = true; d.lang = "en";
    d.setAttribute("aria-labelledby", "learn-title");
    d.innerHTML = `<div class="learn-backdrop"></div><div class="learn-panel">
      <div class="learn-header">
        <h2 id="learn-title">Thego <span>Learn</span></h2>
        <div class="segmented" role="group" aria-label="Learning track">
          <button data-track="quick">Quick Start</button><button data-track="detail">Detailed Guide</button>
        </div>
        <button class="learn-close" aria-label="Close Learn" title="Esc">×</button>
        <select class="select learn-jump" aria-label="Select chapter"></select>
      </div>
      <aside class="learn-nav"><div class="learn-head">
        <div class="learn-prog"><div></div></div><span class="learn-count"></span></div>
        <nav aria-label="Chapters"></nav><button class="act ghost" data-act="tour">↺ Replay tour</button></aside>
      <article class="learn-body" aria-labelledby="lesson-heading" tabindex="0"></article></div>`;
    document.body.appendChild(d);
    this.el = d;
    $(".learn-backdrop", d).onclick = $(".learn-close", d).onclick = () => this.close();
    d.addEventListener("cancel", (e) => { e.preventDefault(); this.close(); });
    d.addEventListener("keydown", (e) => { if (e.key === "Escape") e.stopPropagation(); });
    $(".learn-jump", d).onchange = (e) => this.show(e.target.value);
    d.addEventListener("click", (e) => {
      const mode = e.target.closest("[data-track]");
      if (mode) {
        if (this.track !== mode.dataset.track) this.show(this.at[mode.dataset.track]);
        return;
      }
      const a = e.target.closest("[data-act]"); if (a) return this.act(a.dataset.act);
      const n = e.target.closest("[data-lesson]"); if (n) this.show(n.dataset.lesson);
    });
    d.addEventListener("input", (e) => {
      if (e.target.id === "learn-reduction") {
        const percent = e.target.valueAsNumber;
        $("#learn-target", d).textContent = ThegoGuide.riseExample(percent).text;
        $("#learn-rise", d).innerHTML = ThegoGuide.riseDiagram(percent);
        return;
      }
      if (!e.target.matches(".gl-search")) return;
      const q = e.target.value.trim().toLowerCase();
      const terms = $$(".gloss .g", d);
      for (const g of terms) g.hidden = !g.textContent.toLowerCase().includes(q);
      $(".gl-empty", d).hidden = Array.from(terms).some(g => !g.hidden);
    });
  },
  open(id) {
    this.build();
    Coach.end(true);
    tip.hide();
    this.lastIdx = null;
    this.el.hidden = false;
    this.show(id || this.at[this.track]);
    if (!this.el.open) this.el.showModal();
    $(".learn-header [aria-pressed=true]", this.el).focus();
    this.reveal();
  },
  close() {
    if (!this.el) return;
    this.el.close();
    this.el.hidden = true;
  },
  reveal() {
    const nav = $(".learn-nav", this.el), active = $("nav .on", nav);
    const row = active.getBoundingClientRect(), area = nav.getBoundingClientRect();
    if (row.bottom > area.bottom) nav.scrollTop += row.bottom - area.bottom + 8;
    if (row.top < area.top) nav.scrollTop -= area.top - row.top + 8;
  },
  show(id) {
    const track = LEARN_TRACKS.detail.some(l => l.id === id) ? "detail" : "quick";
    const lessons = LEARN_TRACKS[track], done = doneSet();
    const i = Math.max(0, lessons.findIndex(l => l.id === id)), L = lessons[i];
    const switched = track !== this.track;
    this.track = track;
    this.at[track] = L.id;
    for (const button of $$("[data-track]", this.el)) {
      button.setAttribute("aria-pressed", String(button.dataset.track === track));
    }
    const real = lessons.filter(l => l.mins), n = real.filter(l => done.has(l.id)).length;
    const nav = $(".learn-nav", this.el), body = $(".learn-body", this.el);
    const fromNav = nav.contains(document.activeElement), fromBody = body.contains(document.activeElement);
    $("nav", nav).innerHTML = lessons.map((l, k) => `<button data-lesson="${l.id}" ${k === i ? 'class="on" aria-current="step"' : ""}>
      <span class="ln ${done.has(l.id) ? "ok" : ""}">${done.has(l.id) ? "✓" : l.mins ? k + 1 : "Aa"}</span>
      <span class="lt2">${l.title}${l.hands ? " <em>Practice</em>" : ""}</span>
      <span class="lm">${l.mins ? l.mins + " min" : ""}</span></button>`).join("");
    $(".learn-jump", this.el).innerHTML = lessons.map((l,k) =>
      `<option value="${l.id}" ${i === k ? "selected" : ""}>${done.has(l.id) ? "✓" : k+1} ${l.title}</option>`).join("");
    $(".learn-prog div", nav).style.width = `${100*n/real.length}%`;
    $(".learn-count", nav).textContent = `${n} of ${real.length} chapters complete`;
    const prev = lessons[i-1], next = lessons[i+1];
    body.innerHTML = `<div class="lesson-inner"><div class="lesson-kicker">${L.mins ? `${track === "quick" ? "Quick Start" : "Detailed Guide"} ${String(i+1).padStart(2,"0")} / ${real.length} · ${L.mins} min` : "REFERENCE"}</div>
      <h2 id="lesson-heading" tabindex="-1">${L.title}</h2>${L.html()}
      <footer class="lesson-foot">
        ${prev ? `<button class="act ghost" data-lesson="${prev.id}">← Previous chapter</button>` : ""}
        ${L.mins ? `<button class="act ghost" data-act="complete:${L.id}" ${done.has(L.id) ? "disabled" : ""}>${done.has(L.id) ? "✓ Complete" : next ? "Finish and continue" : "Mark as read"}</button>` : ""}
        ${next ? `<button class="act primary" data-lesson="${next.id}">${next.mins ? "Next" : "Glossary"} →</button>` :
          `<button class="act" data-lesson="${track === "quick" ? "detail-project" : "glossary"}">${track === "quick" ? "Open Detailed Guide" : "Browse glossary"} →</button>`}
      </footer></div>`;
    if (L.mount) L.mount(body, this.reading[L.id] ??= {});
    body.scrollTop = 0;
    if (switched || i === 0) nav.scrollTop = 0;
    if (fromNav) $("nav .on", nav).focus({preventScroll:true});
    if (fromBody) $("#lesson-heading", body).focus({preventScroll:true});
    if (this.el.open) this.reveal();
    if (!switched && this.lastIdx != null && this.lastIdx !== i) enterFrom($(".lesson-inner", body), i - this.lastIdx);
    this.lastIdx = i;
  },
  act(a) {
    const [k, arg] = a.split(/:(.*)/s);
    if (k === "tour") return Coach.start(TOURS.main(), { name: "main", onEnd: skipped => { if (!skipped) markDone("welcome"); } });
    if (k === "lesson-open") { Coach.end(false); return this.open("welcome"); }
    if (k === "lesson") return this.show(arg);
    if (k === "rx-practice") {
      this.reading[ThegoForcedAirExample.id] = {step: ThegoForcedAirExample.practiceStep};
      return this.show(ThegoForcedAirExample.id);
    }
    if (k === "complete") {
      const lessons = LEARN_TRACKS[this.track], i = lessons.findIndex(l => l.id === arg);
      if (i < 0 || !lessons[i].mins) return;
      markDone(arg);
      return this.show((lessons[i+1] || lessons[i]).id);
    }
    if (k === "quickstart") { Coach.end(true); return quickStart(); }
    if (k === "restore") { this.close(); return restoreCase(); }
    if (k === "load-p1") { this.close(); return loadP1(); }
    if (k === "open-runs") { this.close(); return setTimeout(() => clickIf("#runs-btn"), 50); }
    if (k === "results-tour") {
      if (!S.history.length) { this.close(); toast("Open a completed optimisation from Runs first."); return Coach.start([{ el: "#runs-btn", title: "Open a completed run", body: "Select a finished result, then choose <b>Learn → Quick Start → Read the results → Take the results tour</b>." }]); }
      return Coach.start(TOURS.results(), { name: "results", onEnd: skipped => { if (!skipped) markDone("results"); } });
    }
    if (k === "spot") return Coach.start([{ el: arg, title: "Find a result", body: "Hover over a nearby ⓘ for help." }]);
    if (k === "spot-open") {
      const selector = `#sections details[data-id=${arg}]`;
      if (!$(selector)) return Coach.start([{ el: "#sections", title: "Section unavailable for this case", body: "For a STEP case, check the parts and meshes under Configure STEP." }]);
      openSection(arg);
      return Coach.start([{ el: selector, title: "Find a setting", body: "Hover over the ⓘ beside a setting for guidance and typical values." }]);
    }
  },
};

// =================================================================== hands-on flows
let guided = false;

async function quickStart() {
  Learn.close();
  if (isRunning()) { toast("A run is in progress — wait for it to finish or stop it first."); return; }
  const demo = S.cases.find(c => c.case === "demo_heatsink_3d");
  if (!demo) return toast("Select a project that contains demo_heatsink_3d first.");
  if (!await selectCase(demo.case)) return;
  const c = S.cfg;
  c.mesh.cell_size = 2.0; c.mesh.cells_z = { chip: 1, tim1: 1, base: 3, fins: 4 };
  c.optimization.problem2.V_budget = { fraction_of_max: 0.25 };
  c.optimization.problem2.levels = LocalFraction.defaultLevels(c.optimization);
  c.optimization.problem2.continuous_iter = 15; c.optimization.problem2.iter_per_beta = 6;
  c.optimization.problem2.beta_schedule = [2, 4, 8, 16];
  c.backend = "python";
  S.mode = "problem2";
  renderModeFields(); renderSections(); renderLegends(); updateRunButton(); renderKPIs();
  await refreshPreview();
  guided = true;
  Coach.start(TOURS.first(), { name: "first", onEnd: (skipped) => { if (skipped) guided = false; } });
}

async function restoreCase() {
  if (isRunning()) return toast("Wait for the current run to finish.");
  if (await selectCase(S.caseName)) toast("Original case settings restored.");
}

async function loadP1() {
  if (isRunning()) return toast("Wait for the current run to finish.");
  if (!S.cfg) return toast("Select or import a case first.");
  S.mode = "problem1";
  S.cfg.optimization.problem1.K_j = { between_bounds: 0.5 };
  renderModeFields(); renderLegends(); updateRunButton(); renderKPIs();
  Coach.start([
    { el: "#mode-fields", title: "Problem 1 configured", body: "The demo sets the temperature limit halfway between the peaks for the best uniform candidate and the lowest allowed fraction. The optimiser will minimise diamond use under this limit." },
    { el: "#run-btn", title: "Check the inputs", body: "Check the conditions and material settings before clicking <b>Run</b>. Read the form warning if the button is disabled.", nextLabel: "Got it" },
  ]);
}

window.Tutorial = {
  onRunStarted() { Coach.signal("run-started"); },
  onRunFinished(st) {
    if (!guided) return;
    guided = false;
    const final = st.summary?.verified_final;
    if (st.status !== "done" || !Number.isFinite(final?.T_max)) return;
    markDone("first");
    const copper = st.pre?.T_max_Cu;
    const delta = Number.isFinite(copper) ? ` Peak change from copper is ${fmt(final.T_max - copper, 2)} K.` : "";
    setTimeout(() => Coach.start([
      { title: "Demo complete", body: `<p>The final check gives a peak of <b>${fmt(final.T_max - 273.15, 2)} °C</b> with ${fmt(final.V_dia_mm3, 2)} mm³ of diamond.${delta}</p><p>Check the constraint and stopping reason.</p>`, nextLabel: "View results" },
      ...TOURS.results(),
    ], { name: "results", onEnd: skipped => { if (!skipped) markDone("results"); } }), 600);
  },
  open: (id) => Learn.open(id),
};

// =================================================================== wiring
function initTutorial() {
  bindHelp();
  $("#learn-btn").addEventListener("click", () => Learn.open());
  addEventListener("keydown", (e) => {
    if (e.key !== "?" || e.target.closest("input, select, textarea, [contenteditable], dialog:not(.learn)")) return;
    e.preventDefault();
    if (Learn.el && !Learn.el.hidden) Learn.close(); else Learn.open();
  });
  if (!localStorage.getItem("cw-onboarded")) {
    localStorage.setItem("cw-onboarded", "1");
    setTimeout(() => {
      if (Learn.el?.open || Coach.el?.hidden === false) return;
      Coach.start([{
        title: "Welcome to Thego",
        body: `<p>Explore the workbench or learn how to optimise a diamond layout.</p>
          <div class="choice">
            <button class="act primary" data-coach-act="tour"><b>Two-minute tour</b><span>Explore the workbench</span></button>
            <button class="act" data-coach-act="quickstart"><b>Load guided demo</b><span>Switch cases and start a run manually</span></button>
            <button class="act" data-coach-act="lesson-open"><b>Open Learn</b><span>Quick Start · Detailed Guide · Glossary</span></button>
          </div>`,
        skipLabel: "Maybe later", hideNext: true,
      }], { name: "welcome" });
    }, 700);
  }
}
document.addEventListener("DOMContentLoaded", initTutorial);
