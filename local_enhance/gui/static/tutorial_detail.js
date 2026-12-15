/* Learn: self-contained teaching examples. No case, job or network access. */
"use strict";

const ThegoGuide = (() => {
  const reduction = 1;
  const riseLimit = (ambient, copper, percent) => ambient + (copper - ambient) * (1 - percent / 100);
  // All labels and SVG coordinates below are authored locally, never taken from a case.
  const ink = "var(--ink-2)", blue = "var(--s1)", warm = "var(--s2)", line = "var(--line-strong)";
  const each = (n, draw) => Array.from({length: n}, (_, i) => draw(i)).join("");
  const label = (x, y, text, color = ink, anchor = "middle") =>
    `<text x="${x}" y="${y}" text-anchor="${anchor}" fill="${color}">${text}</text>`;
  const box = (x, y, w, h, color = blue, alpha = .12, radius = 3) =>
    `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${radius}" fill="${color}" fill-opacity="${alpha}" stroke="${color}"/>`;
  const path = (d, color = ink, dashed = false) =>
    `<path d="${d}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"${dashed ? ' stroke-dasharray="5 5"' : ""}/>`;
  const arrow = (x, y, end, color = ink) => path(`M${x} ${y} H${end} m-6 -5 l6 5 -6 5`, color);
  const point = (x, y, color) => `<circle cx="${x}" cy="${y}" r="4" fill="${color}"/>`;
  const node = (x, y, w, name, color = blue) => box(x, y, w, 36, color) + label(x + w/2, y + 23, name);
  const tiles = (values, x, y, w, h) => values.map((v, i) =>
    box(x + i*w, y, w-3, h, blue, .04 + .55*v) + label(x + i*w + (w-3)/2, y+h/2+5, Math.round(v*100)+"%")).join("");
  const frac = (a, b) => `<span class="tg-frac"><span>${a}</span><span>${b}</span></span>`;
  const math = (...equations) => `<div class="tg-math">${equations.map(eq => `<div>${eq}</div>`).join("")}</div>`;
  const section = (title, formula, explanation) => `<h3>${title}</h3>${formula}<p>${explanation}</p>`;
  const worked = (ex) => `<div class="tg-example"><b>Worked example</b>${ex}</div>`;
  const chapter = (id, title, mins, lead, action, drawing, caption, content) => ({
    id: "detail-" + id, title, mins,
    html: () => `<p class="lead">${lead}</p>
      ${id === "project" ? '<div class="acts"><button class="act" data-lesson="detail-rx">Explore the N001-RX case study →</button></div>' : ""}
      <p class="tg-action">${action}</p>
      <figure class="tg-figure"><div><svg viewBox="0 0 560 148" role="img" aria-label="${caption}">${drawing}</svg></div>
      <figcaption>${caption}</figcaption></figure>${content}`,
  });

  const lessons = [
    chapter("project", "Projects and cases", 2,
      "Where should a copper lid contain diamond to cool its hottest chip with less material?",
      "Select a <b>Project</b> or click <b>+</b> to create one. Choose a parametric model under <b>Case</b>, or click <b>Import STEP</b> for an assembly. Open <b>Runs</b> to inspect earlier calculations in that project.",
      node(12, 56, 104, "Project") + arrow(122, 74, 150) + node(156, 56, 104, "Case") +
      path("M260 74 H287 V32 H318 M287 74 V116 H318 M287 74 H318", line) +
      node(318, 14, 228, "Copper reference", ink) +
      node(318, 56, 228, "P1 · Minimise diamond", warm) +
      node(318, 98, 228, "P2 · Minimise temperature"),
      "A case can have several runs. Match the heat sources, monitored regions and cooling conditions before comparing them.",
      section("Read the thermal resistance", math(`R<sub>θ</sub> = ${frac("T<sub>max</sub> − T<sub>amb</sub>", "P<sub>total</sub>")}`),
        "At steady state, divide the rise in peak junction temperature above ambient by total power. The result is the effective thermal resistance in K/W for this operating point. If air cooling accounts for most of the rise, improving conduction through the lid alone may have little effect.") +
      worked("Two chips dissipate 3 W each. With 25 °C ambient and a 65 °C copper peak, the rise is 40 K and R<sub>θ</sub> = 40 / 6 ≈ 6.67 K/W. Chapters 1–15 use illustrative values. The N001-RX case study uses saved results.") +
      "<p>A project groups related cases. A case defines geometry and operating conditions. Each run records its own inputs and outputs. Thego uses diamond volume as a proxy for material cost. Cutting, joining and manufacturing yield also affect the final price.</p>"),

    chapter("power", "Sources and interfaces", 3,
      "Trace the heat path from each chip to the surroundings before choosing which parts may change.",
      "Click <b>Configure STEP</b>. In <b>STEP parts</b>, check units, materials and power. Monitor both chips and select only the replaceable lid as the design region. Use <b>Save setup</b> before preparing the mesh.",
      each(8, i => box(108+i*44, 10, 12, 32, ink, .18, 1)) +
      box(88, 42, 372, 20, ink) + box(88, 64, 372, 26) +
      label(274, 81, "Design lid") + label(474, 56, "Heat sink", ink, "start") +
      [130, 322].map((x, i) => box(x, 92, 96, 8, warm, .35, 1) + node(x, 102, 96, i ? "B  ·  3 W" : "A  ·  3 W", warm) +
        path(`M${x+48} 110 v-36 m-5 5 l5 -5 5 5`, warm)).join("") +
      label(436, 101, "TIM", ink, "start"),
      "Heat sources, temperature monitors and design regions have separate roles. Arrows show heat flow.",
      section("Distribute power over the mesh", math("P<sub>total</sub> = Σ P<sub>i</sub>  q‴<sub>i</sub> = P<sub>i</sub> / V<sub>i</sub>"),
        "A part dissipating P watts throughout volume V in m³ has a uniform volumetric source q‴ in W/m³. If you specify hotspots, apportion the same total power and check that integrating over the regions recovers it.") +
      worked("A 12 mm³ chip dissipates 3 W. Since 1 mm³ = 10⁻⁹ m³, q‴ = 3 / (12 × 10⁻⁹) = 2.5 × 10⁸ W/m³.") +
      section("Add the interface resistances in series", math(`k<sub>eq</sub> = ${frac("t", "t / k<sub>TIM</sub> + R<sub>c</sub>")}`),
        "For a thermal interface material (TIM), t is thickness in m, k is conductivity in W/(m·K) and R<sub>c</sub> is contact resistance per unit area in m²·K/W. If the measured effective conductivity already includes contact losses, adding them again overestimates the temperature drop.")),

    chapter("voxel", "Mesh and design voxels", 3,
      "Resolve temperature gradients with a fine mesh. Group cells into design voxels to give neighbouring cells a common recipe.",
      "Check resolution at thin layers and contacts under <b>Mesh</b>. Set a design voxel size in <b>Manufacturing</b> where supported. For a shared STEP mesh, also check the part assignments, interfaces and volumes.",
      each(32, i => box(24+i%8*24, 20+Math.floor(i/8)*24, 23, 23, ink, .04, 0)) +
      box(24, 20, 96, 96, blue, .25, 0) + arrow(232, 68, 298) +
      box(316, 20, 96, 96, blue, .35) + box(414, 20, 96, 96, blue, .09) +
      label(364, 73, "60%") + label(462, 73, "20%") +
      label(120, 138, "32 thermal cells") + label(413, 138, "2 design variables"),
      "A two-dimensional section. Each group of 16 cells shares one diamond fraction, while temperatures may vary within the group.",
      section("Weight each fraction by its actual volume", math("V<sub>dia</sub> = Σ V<sub>i</sub> f<sub>i</sub>  f̄ = V<sub>dia</sub> / Σ V<sub>i</sub>"),
        "fᵢ is the local diamond fraction, so enter 60% as 0.60 in this calculation. Vᵢ is the eligible volume of voxel i. Boundary voxels can be clipped by geometry, so taking an unweighted mean may misstate the total.") +
      worked("With two 10 mm³ blocks, use 10 × 0.60 + 10 × 0.20 = 8 mm³. If the right block is trimmed to 5 mm³, the total falls to 7 mm³ while the mean rises to 46.7%.") +
      section("Check the particle scale", math("N<sub>d</sub> = ℓ / d"),
        "Use the same units for characteristic length ℓ and particle diameter d. A small ratio calls the effective-medium approximation into question. Check the minimum joinable block size, seam resistance and connectivity separately.")),

    chapter("material", "Composite conductivity", 4,
      "A diamond particle conducts heat well. Heat crossing the diamond–copper interface also encounters resistance.",
      "For a parametric case, choose a particle model or measured data under <b>Materials</b>. For STEP, check the properties in <b>STEP parts</b> and <b>Composite settings</b>. Set the composite cap separately from the pure diamond insert option.",
      box(14, 12, 206, 122, warm, .09) +
      `<circle cx="102" cy="73" r="43" fill="var(--surface)" stroke="${blue}" stroke-width="5"/>` +
      label(102, 63, "Diamond") + path("M61 78 H143", ink) + label(102, 96, "d") + label(186, 116, "Cu") +
      path("M136 46 L163 37 H209", blue) + label(187, 31, "Interface") +
      path("M296 14 V114 H538", ink) + label(280, 24, "k") + label(512, 137, "Fraction") +
      path("M296 99 Q408 86 522 18", blue) + path("M296 99 Q425 92 522 67", warm, true) +
      label(400, 29, "Low resistance") + label(426, 109, "High resistance"),
      "At a fixed particle size, a larger interface resistance reduces the gain. Both illustrative curves still improve on copper.",
      section("Effective particle conductivity", math(`k<sub>d</sub>* = ${frac("k<sub>d</sub>", "1 + 2 k<sub>d</sub> R<sub>dc</sub> / d")}  d<sub>crit</sub> = ${frac("2 k<sub>d</sub> k<sub>Cu</sub> R<sub>dc</sub>", "k<sub>d</sub> − k<sub>Cu</sub>")}`),
        "Use metres for d and m²·K/W for interfacial resistance R<sub>dc</sub>. When intrinsic k<sub>d</sub> exceeds k<sub>Cu</sub>, setting k<sub>d</sub>* = k<sub>Cu</sub> gives the critical diameter. Smaller particles decrease conductivity in this model.") +
      section("Hasselman–Johnson mixing law", math(`α = ${frac("k<sub>d</sub>* − k<sub>Cu</sub>", "k<sub>d</sub>* + 2 k<sub>Cu</sub>")}  k₀ = k<sub>Cu</sub> ${frac("1 + 2αf", "1 − αf")}`,
        "φ = φ<sub>max</sub> (f / f<sub>ref</sub>)<sup>p</sup>  k = k₀ (1 − φ) / (1 + φ/2)"),
        "α measures the conductivity contrast. The dense composite has conductivity k₀. Porosity φ reduces it to k, with reference loading f<sub>ref</sub> and exponent p. An allowed 100% insert uses dense pure diamond properties.") +
      worked("For k<sub>Cu</sub> = 400 and k<sub>d</sub>* = 1000 W/(m·K), α = 1/3. At 60% diamond with zero porosity, k = 400 × 1.4 / 0.8 = 700 W/(m·K).") +
      section("Alternative material models", math("1 − f = [(k<sub>d</sub>* − k₀) / (k<sub>d</sub>* − k<sub>Cu</sub>)] (k<sub>Cu</sub> / k₀)<sup>1/3</sup>"),
        "The differential effective medium (DEM) model solves this implicit equation for k₀. A single measured sample can calibrate the effective particle conductivity. An LFA table interpolates between measurements. Check temperature, porosity and the calibrated range.")),

    chapter("cooling", "Airflow and radiation", 3,
      "Identify where heat leaves the assembly, then choose a prescribed heat transfer coefficient or an explicit air domain.",
      "Use <b>Air side</b> for parametric cases. For coupled STEP studies, check the duct, flow direction, inlet temperature, speed and surface emissivities in the <b>OpenFOAM verification workflow</b> and part settings. Check gravity for buoyancy-driven flow.",
      path("M14 14 H546 M14 130 H546", ink) + label(75, 37, "Inlet") + label(484, 37, "Outlet") +
      [56, 84, 112].map(y => arrow(30, y, 122, blue) + arrow(438, y, 530, blue)).join("") +
      box(154, 104, 252, 25, warm, .19) + label(280, 122, "Hot wall") +
      each(6, i => box(168+i*41, 68, 18, 36, warm, .16)) +
      path("M132 83 C160 20 368 20 426 83", blue) + path("M280 72 l-7 -9 14 -9 -14 -9 7 -10 v-13 m-5 6 5 -6 5 6", warm) +
      label(205, 29, "Convection") + label(324, 32, "Radiation"),
      "Flow carries sensible heat out of the duct. Exposed surfaces also exchange radiation with their surroundings.",
      section("Simplified surface heat flux", math("q″<sub>conv</sub> = h (T<sub>s</sub> − T<sub>ref</sub>)",
        "q″<sub>rad</sub> = ε F σ (T<sub>s</sub>⁴ − T<sub>sur</sub>⁴)"),
        "Outward flux is positive in W/m². The local coefficient h is in W/(m²·K). T<sub>ref</sub> is the fluid reference and T<sub>sur</sub> is the radiative environment. The grey-surface approximation uses emissivity ε, effective view factor F and σ ≈ 5.67 × 10⁻⁸ W/(m²·K⁴). Use kelvin for fourth powers, with T[K] = T[°C] + 273.15.") +
      worked("For h = 50 W/(m²·K), a 55 °C surface in 25 °C air loses 50 × 30 × 0.002 = 3 W by convection over 20 cm².") +
      section("Convert airflow into inlet speed", math("ū = Q̇<sub>air</sub> / A<sub>in</sub>  ṁ ≈ ρ ū A<sub>in</sub>"),
        "Divide the volume flow rate in m³/s by the effective inlet area in m² to obtain the mean normal speed in m/s. Air density ρ is in kg/m³. Bypass and duct losses affect how much of the fan’s free-air rating actually reaches the fins.") +
      section("How the air domain is solved", math("∇·(ρ u) = 0  ρ (u·∇) u = −∇p + ∇·τ + ρ g",
        "ρ c<sub>p</sub> u·∇T ≈ ∇·(k ∇T) − ∇·q<sub>rad</sub>"),
        "Mass and momentum balance determine velocity u under pressure p, viscous stress τ and gravity g. The simplified energy equation omits pressure work and viscous dissipation. The strict workflow uses steady laminar air and, when enabled, discrete ordinates (fvDOM) for radiation. Check the flow regime before applying this model.")),

    chapter("baseline", "Copper and frozen walls", 4,
      "Solve the air and solid domains for copper, then transfer the local cooling response to the solid optimiser.",
      "Prepare the shared STEP mesh and confirm the operating conditions. In the <b>Colab</b> task menu, choose <b>Full OpenFOAM study</b> for a new study or <b>P1 + P2 · Reuse Cu baseline</b> for a matching accepted baseline. <b>Current problem</b> submits only the selected problem.",
      node(12, 56, 134, "Copper CHT") + arrow(151, 74, 183) +
      node(190, 56, 160, "Wall h and Tref", warm) + arrow(356, 74, 388) +
      node(394, 56, 154, "Solid FEM") + label(79, 36, "Air + solid") +
      label(270, 36, "Match wall flux") + label(471, 36, "Iterate") +
      path("M471 94 V119 H80 V96 m-5 6 5 -6 5 6", ink, true) + label(275, 140, "Check a candidate with a new coupled solve"),
      "The frozen wall preserves the local response at the reference state. During optimisation the air field stays fixed.",
      section("Check energy and mass conservation", math("δ<sub>Q</sub> = |Q<sub>out</sub> − P<sub>total</sub>| / P<sub>total</sub>",
        "δ<sub>m</sub> = |ṁ<sub>in</sub> + ṁ<sub>out</sub>| / |ṁ<sub>in</sub>|"),
        "For steady positive power, compare total net heat leaving the domain with input power. Include port enthalpy, diffusion, radiation and other outer walls for forced flow. Inlet mass flow is negative. For a closed air domain, check the far field. Count the heat crossing each control boundary once and inspect every required check.") +
      worked("With 6 W generated and 5.94 W leaving the domain, the mismatch is 0.06 W or 1%. Check residuals, drift and flow balance too. A saved checkpoint alone cannot establish acceptance.") +
      section("Transfer the OpenFOAM wall", math("q″(T) ≈ q″₀ + H (T − T₀) = H (T − T<sub>ref</sub>)",
        "H = max(q″<sub>c</sub> / max(T₀ − T<sub>amb</sub>, 1 K), 0.5) + 4 ε σ T₀³",
        "h = Σ Aᵢ Hᵢ / Σ Aᵢ  T<sub>ref</sub> = Σ Aᵢ (Hᵢ Tᵢ − q″ᵢ) / Σ Aᵢ Hᵢ"),
        "Each strict subface i has area Aᵢ and baseline flux q″ᵢ, including radiation when enabled. The convective part of the slope H has a lower bound of 0.5 W/(m²·K). Combine subfaces into a parent face with effective h and reference temperature. Adding the same radiation again would double-count it. Rebuild the baseline after changing airflow, emissivity or heat sources.")),

    chapter("heat", "Steady heat conduction", 3,
      "At steady state, the heat generated inside a control volume equals its net outward heat flow.",
      "Check the backend and mesh before reading a temperature slice. Regular grids support finite volumes. STEP solids use tetrahedral finite elements. A conjugate OpenFOAM study also solves the air domain.",
      box(25, 30, 204, 82, warm) + box(229, 30, 304, 82) +
      path("M229 12 V128", ink, true) + label(229, 12, "Face A") +
      point(127, 71, warm) + point(381, 71, blue) + label(127, 54, "Tᵢ") + label(381, 54, "Tⱼ") +
      arrow(137, 71, 371) + label(127, 98, "kᵢ") + label(381, 98, "kⱼ") +
      path("M127 121 v8 H381 v-8", line) + label(177, 144, "ℓᵢ") + label(305, 144, "ℓⱼ"),
      "Two half-cells act as thermal resistances in series. Both carry the same heat rate.",
      section("From Fourier’s law to heat balance", math("q″ = −k ∇T  −∇·(k ∇T) = q‴"),
        "Heat flows down the temperature gradient. Integrating over a control volume gives the balance between face fluxes and heat generation. An ideal contact maintains temperature continuity and conserves normal heat flux.") +
      section("Two discretisations", math(`Gᵢⱼ = ${frac("A", "ℓᵢ / kᵢ + ℓⱼ / kⱼ")}  Qᵢⱼ = Gᵢⱼ (Tᵢ − Tⱼ)`,
        "K<sub>e</sub> = V<sub>e</sub> Bᵀ k B  K T = b"),
        "For finite volumes, use face area A and centre-to-face distance ℓ. G is conductance in W/K. Linear tetrahedra use the shape-function gradient matrix B and element volume Vₑ to assemble K. Sources and boundary terms contribute to b. Nonlinear properties or boundaries require iteration.") +
      worked("Both half-cells are 0.5 mm thick, with conductivities of 400 and 100 W/(m·K). For a 10 mm² face, G = 1.6 W/K. A difference of 2 K transfers 3.2 W.")),

    chapter("transient", "Pulses and heat storage", 3,
      "A short pulse stores energy in the assembly. Temperature takes time to fall after power switches off.",
      "In a supported <b>Analysis</b>, select transient operation and set the initial temperature, waveform, time step and observation window. Inspect power and peak temperature separately in the time trace.",
      box(178, 10, 324, 112, blue, .055, 0) + path("M54 10 V122 H526", ink) +
      path("M54 111 H114 V36 H254 V111 H510", warm) + path("M54 111 H114 C145 58 207 45 254 45 C288 64 353 94 510 103", blue) +
      label(77, 29, "Power") + label(393, 29, "Window") + label(361, 68, "Rise") +
      label(178, 141, "Start") + label(500, 141, "Time"),
      "Power and temperature rise use separate normalisations. Peaks before the selected window are excluded from its acceptance check.",
      section("Backward Euler integration", math("H(T) = ρ ∫<sub>Tref</sub><sup>T</sup> c<sub>p</sub>(θ) dθ",
        "V (Hⁿ − Hⁿ⁻¹) / Δt + Σ Q<sub>out</sub>ⁿ = Pⁿ"),
        "H is enthalpy per unit volume in J/m³, ρ is density, c<sub>p</sub> is specific heat and Δt is the time step. At each step, input power balances stored energy per second and net heat loss at the new temperature.") +
      worked("At 6 W for 0.2 s, the input is 1.2 J. Losing 0.3 J leaves 0.9 J in storage. Instantaneous cooling need not equal 6 W during the pulse.") +
      section("Smooth temperature over the observation window", math("T<sub>KS,t</sub> = M + ln[Σₙ (Δtₙ / τ) Σⱼ exp(β (Tⱼⁿ − M))] / β"),
        "For the sum form, M is the actual peak in the window, τ is the time normalisation and β has units K⁻¹. Time weighting reduces time-step dependence. The smooth value can fall below the instantaneous peak. Refine the time step for short pulses and check the peak within the window.")),

    chapter("limits", "Problems and prechecks", 4,
      "Set a temperature ceiling to minimise material, or set a material budget to minimise temperature.",
      "Select <b>Problem 1</b> or <b>Problem 2</b>. In a full study, enter an absolute limit or select <b>Reduce pure-copper temperature rise</b>. The budget is a percentage of <b>Design parts</b> volume.",
      label(20, 24, "Rise", ink, "start") + box(88, 10, 380, 20, ink, .06) +
      `<g id="learn-rise">${riseDiagram(reduction)}</g>` + label(480, 25, "65 °C", ink, "start") +
      label(88, 54, "25 °C") +
      label(20, 101, "Budget", ink, "start") + box(88, 86, 380, 20, ink, .06) +
      box(88, 86, 152, 20, blue, .42) + label(480, 101, "232 mm³", ink, "start") +
      label(88, 132, "0") + label(240, 132, "40% · 92.8 mm³"),
      "Orange shows the permitted temperature rise. Blue shows the fixed diamond budget. Move the slider below to change the target.",
      `<div class="tg-demo"><label for="learn-reduction">Reduce temperature rise</label><output for="learn-reduction" id="learn-target">${riseExample(reduction).text}</output>
        <input type="range" id="learn-reduction" min="0" max="20" value="${reduction}" step="1" aria-describedby="learn-demo-note">
        <small id="learn-demo-note">Ambient 25 °C, copper peak 65 °C. This example leaves your case unchanged.</small></div>` +
      section("Problem 1 · Meet the junction limit", math("min V<sub>dia</sub> subject to T<sub>max</sub> ≤ K<sub>j</sub>",
        "K<sub>j</sub> = T<sub>amb</sub> + (1 − r / 100) (T<sub>Cu</sub> − T<sub>amb</sub>)"),
        "r is the percentage reduction in rise above ambient. The relative setting in a regular case uses a different interpolation, K<sub>j</sub> = T<sub>best uniform</sub> + a (T<sub>lowest loading</sub> − T<sub>best uniform</sub>), where 0 ≤ a ≤ 1.") +
      section("Problem 2 · Stay within budget", math("min T<sub>KS</sub> subject to V<sub>dia</sub> ≤ B = (b / 100) V<sub>parts</sub>"),
        "Convert b percent of the design parts to mm³. Check that the eligible region, local limits and grades can attain the intended loading. A minimum applied only to filled cells still allows copper elsewhere. An 80% local cap can coexist with a 40% total budget.") +
      worked("A 232 mm³ lid has a 92.8 mm³ budget at 40%. If the entire lid is eligible, filling half at 80% and leaving half as copper uses as much diamond as a uniform 40% lid. Heat flows differently in the two layouts.") +
      section("Stage 0 · Screen the inputs", math("ΔT<sub>margin</sub> = K<sub>j</sub> − T<sub>best uniform</sub>"),
        "Evaluate copper, the lowest permitted loading and uniform candidates. If the minimum already meets the target, the solver can return it. If even the best uniform candidate is too hot, Problem 1 can stop here. Record the shortfall, keep the original target and assess Problem 2 against its own budget. This screen cannot rule out every non-uniform layout.")),

    chapter("ks", "Hotspots and KS", 3,
      "The hotspot can jump between chips. Optimisation uses a smooth temperature metric. Acceptance uses the actual peak.",
      "Compare T<sub>max</sub> and T<sub>KS</sub> in <b>Junction temperature</b> and the iteration chart. Monitor the same chips throughout and read the final peak under <b>Verified design</b>.",
      path("M62 16 V122 H514", ink) + each(6, i => {
        const h = [30, 60, 90, 90, 72, 44][i];
        return box(102+64*i, 122-h, 36, h, i===2 || i===3 ? warm : blue, .28);
      }) + path("M62 32 H500", warm, true) + path("M62 20 H500", blue, true) +
      label(524, 23, "KS") + label(526, 46, "Peak") + label(280, 143, "Monitored points"),
      "In the steady sum form, the smooth maximum is at least as high as the hottest monitored point.",
      section("Compute the smooth maximum stably", math("M = maxⱼ Tⱼ  S = Σⱼ exp[β (Tⱼ − M)]",
        "T<sub>KS</sub> = M + ln(S) / β  M ≤ T<sub>KS</sub> ≤ M + ln(N) / β"),
        "Subtract the maximum M before exponentiation. Each term is at most one and at least one term equals one, so 1 ≤ S ≤ N for N monitored points. Larger β in K⁻¹ concentrates weight near the hottest point. This bound is specific to the steady sum form.") +
      worked("For two equal peaks of 65 °C and β = 5 K⁻¹, T<sub>KS</sub> = 65 + ln(2) / 5 ≈ 65.139 °C. The actual peak is 65 °C.") +
      section("How hotspots influence the update", math("∂T<sub>KS</sub> / ∂Tⱼ = exp[β (Tⱼ − M)] / S"),
        "Equal temperatures get equal weights. Cooler points contribute less. The volume-weighted mean form can fall below the peak. Problem 1 may increase β or correct smoothing bias. Check T<sub>max</sub> for acceptance.")),

    chapter("filter", "Continuous filtering", 3,
      "First let the optimiser choose values across the composite range. Apply manufacturing grades later.",
      "In <b>Optimiser</b>, set the local minimum, composite maximum and filter radius. For composites only, disable pure diamond inserts. Enter the default grades before running. The continuous field can still take intermediate values.",
      label(22, 42, "Raw", ink, "start") + tiles([0,.8,0,.8,0,.8], 112, 18, 70, 38) +
      label(22, 111, "Filtered", ink, "start") + tiles([.2,.6,.2,.6,.2,.6], 112, 87, 70, 38) +
      path("M287 60 v21 m-5 -5 5 5 5 -5", ink),
      "Alternating fractions smooth out. This example uses equal volumes and periodic neighbours. Both rows average 40%.",
      section("Helmholtz filter", math("u − r² ∇²u = x  ∂u / ∂n = 0",
        "(D + r² L) u = D x  D = diag(Vᵢ)"),
        "x denotes the raw variables, u the smoothed field and r a physical length. On the voxel grid, L couples neighbours by contact area divided by centre distance. Zero normal flux at the boundary preserves constant fields. Local spikes spread into nearby blocks.") +
      worked("For a periodic line alternating between 0 and 0.8, let r equal half the spacing. The low value solves u + 2 × 0.25 × (u − 0.6) = 0, giving u = 0.2. Endpoints of a finite part can behave differently.") +
      section("Map the design to thermal cells", math("f<sub>cell</sub> = M P(u)"),
        "P is the identity in the continuous stage. M copies each voxel value to its thermal cells. The radius controls smoothing but cannot guarantee a minimum joinable block size. An optional 100% insert remains separate. Intermediate fractions above the composite cap are excluded.")),

    chapter("mma", "Gradients and stopping", 4,
      "After solving for temperature, estimate where extra diamond would reduce the hotspot most.",
      "Check move limits, tolerances and iteration caps under <b>Optimiser</b>. Read temperature, volume, constraint and physical design change together. Each projection stage resets the MMA search bounds.",
      node(8, 29, 110, "Layout") + arrow(123, 47, 148) + node(154, 29, 100, "Thermal field") +
      arrow(259, 47, 284) + node(290, 29, 104, "Adjoint", warm) + arrow(399, 47, 424) +
      node(430, 29, 122, "MMA update", warm) +
      path("M491 65 V99 H63 V66 m-5 6 5 -6 5 6", ink) + label(280, 124, "Repeat with the new design until the stage stops"),
      "One adjoint solve gives the sensitivities of one scalar metric to all design variables.",
      section("Differentiate through the heat equation", math("R(T, x) = 0  R<sub>T</sub>ᵀ λ = ∇<sub>T</sub> J",
        "dJ / dx = ∇<sub>x</sub> J − R<sub>x</sub>ᵀ λ"),
        "R is the discrete heat balance, J an objective or constraint, and λ the adjoint. Differentiating R = 0 eliminates separate state solves for every variable. Propagate the gradient back through the voxel mapping, projection derivative and transposed filter solve. Transient adjoints also run backwards in time.") +
      section("Method of moving asymptotes", math("J̃(x) = c + Σᵢ [ pᵢ / (Uᵢ − xᵢ) + qᵢ / (xᵢ − Lᵢ) ]"),
        "Lᵢ and Uᵢ are moving asymptotes. The current gradient gives non-negative pᵢ and qᵢ for local approximations of the objective and constraint. Solve for the next design within the move limits. MMA does not guarantee a global optimum.") +
      section("When does a stage stop?", math("δ = maxᵢ |fᵢⁿ − fᵢⁿ⁻¹| / f<sub>max</sub>  ΔJ = |Jⁿ − Jⁿ⁻¹|"),
        "After the minimum number of iterations, the change in physical design and objective must both fall below their tolerances while the constraint remains feasible for the required number of consecutive steps. Hitting the iteration cap also ends a stage. A flat curve alone does not establish convergence.") +
      worked("With an upper bound of 0.80 and a maximum change of 0.004, δ = 0.5%. This passes a 1% change tolerance. Check the objective and constraint as well.")),

    chapter("grades", "Projection and repair", 4,
      "A grade is an allowed recipe for one voxel. A lid made from a five-grade set may contain several different recipes.",
      "Enter increasing percentages under <b>Default recipe levels (%)</b>. For a continuous range of 0–80%, try 0, 60, 65, 70, 75. Check the local minimum, copper eligibility and composite cap.",
      label(16, 33, "Continuous", ink, "start") + tiles([.28,.55,.66,.78], 134, 9, 101, 34) +
      label(16, 81, "Set A", ink, "start") + tiles([0,.6,.65,.75], 134, 57, 101, 34) +
      label(16, 129, "Set B", ink, "start") + tiles([.2,.6,.6,.8], 134, 105, 101, 34),
      "Nearest grades for one row of voxels. Set B offers 0, 20, 40, 60 and 80%. The diagram omits projection refinement and constraint repair.",
      section("Problem 2 · Approach neighbouring grades", math("s = (u − a) / (b − a)  η = 0.5",
        `P(u) = a + (b − a) ${frac("tanh(βη) + tanh[β(s − η)]", "tanh(βη) + tanh[β(1 − η)]")}`),
        "Normalise u between adjacent grades a and b. Increase the dimensionless projection sharpness β in stages such as 2, 4, 8 and 16. This β is independent of temperature KS. When grades are configured, Problem 1 snaps its continuous result and checks the temperature limit.") +
      worked("The first cell at 28% is 28 percentage points from 0 and 32 from 60. Its nearest grade is 0% in A and 20% in B. The continuous cap can remain 80% even though set A stops at 75%.") +
      section("Repair the constraint after snapping", math("f̂ᵢ = arg min<sub>g ∈ G</sub> |fᵢ − g|  ΔVᵢ = Vᵢ Δfᵢ",
        "Sᵢ = |∂T<sub>KS</sub> / ∂fᵢ| / Vᵢ"),
        "G is the set of allowed grades. If snapping exceeds the budget, Problem 2 lowers grades where the predicted temperature penalty per volume saved is small. If the design is too hot, Problem 1 raises grades where added volume offers more cooling. Sensitivities are local estimates. Re-solve the actual layout with the filter off and check feasibility again.")),

    chapter("compare", "Compare recipes", 3,
      "Hold the continuous design and original constraint fixed to measure the effect of manufacturing choices.",
      "Open a saved result with a continuous field. In <b>Material recipe comparison</b>, enter 0, 20, 40, 60, 80 under <b>New recipe set (%)</b>. Choose the computer or Colab and click <b>Analyse recipe set</b>. Older results without a continuous field need a new optimisation first.",
      label(16, 40, "Uniform", ink, "start") + tiles([.4,.4,.4,.4], 76, 16, 75, 38) +
      label(16, 114, "Layout", ink, "start") + tiles([0,.8,.8,0], 76, 90, 75, 38) +
      label(465, 40, "64.2 °C") + label(465, 114, "63.8 °C") + path("M465 48 V92 m-5 -5 5 5 5 -5", blue) +
      label(508, 75, "0.4 K"),
      "Four equal blocks give 40% mean loading in both rows. The temperatures here are illustrative.",
      section("What the two comparisons measure", math("f̄<sub>eligible</sub> = V<sub>dia</sub> / V<sub>eligible</sub>",
        "ΔT<sub>gain</sub> = T<sub>uniform</sub>(f̄<sub>eligible</sub>) − T<sub>layout</sub>"),
        "The recipe table lists the continuous reference and re-solved grade sets with their peaks, volumes and constraint status. Problem 2 refines the new grades from the saved continuous design. <b>Uniform vs optimised layouts</b> matches the same diamond volume in the eligible region. A height limit can make that region smaller than the budget denominator.") +
      worked("The layout gain is 64.2 − 63.8 = 0.4 K. A design at 35% needs its own uniform reference at 35%. Without a matched point, some of the difference may come from using more material.") +
      section("Recheck the original constraints", math("m₁ = K<sub>j</sub> − T<sub>max</sub>  m₂ = B − V<sub>dia</sub>"),
        "Problem 1 reports temperature margin in K. Problem 2 reports remaining volume in mm³. Positive values indicate headroom. Use unrounded results and solver tolerances, including the 0.01 K final temperature tolerance in Problem 1. Keep precheck references separate from completed designs. A frozen-wall comparison re-solves the solid under the original boundary conditions.")),

    chapter("report", "Review and export", 3,
      "Before releasing a design, confirm the peak, material quantities, constraint status and verification model.",
      "Check <b>Summary &amp; BOM → Verified design</b>. Inspect islands, seams and hotspots in the 3D view and field slice. The visibility threshold cannot be used to measure the total diamond volume.",
      each(36, i => {
        const j = i%9, k = Math.floor(i/9), island = j===7 && k===1;
        const core = j>0 && j<5 && (k>0 || j===2);
        return box(16+j*31, 13+k*31, 28, 28, island ? warm : core ? blue : line, island || core ? .5 : .12);
      }) + path("M247 58 L312 40 H334", warm) + label(346, 45, "Isolated voxel", ink, "start") +
      path("M132 88 L307 106 H334", blue) + label(346, 111, "Main region", ink, "start"),
      "Regions are connected across shared faces. When editing an island, decide whether to hold the mass constant or measure a saving.",
      section("Read the bill of materials", math("m<sub>dia</sub> = Σ ρ<sub>d,i</sub> (1 − φᵢ) Vᵢ fᵢ"),
        "The volume constraint uses Σ Vᵢ fᵢ. The BOM calculates mass from density ρ and porosity φ. With kg/m³ and m³ the result is in kg. With porosity, holding mass constant can give a different layout from holding nominal diamond volume constant.") +
      worked("Ignoring pores, a diamond density of 3.51 mg/mm³ gives 92.8 × 3.51 = 325.728 mg, about 0.326 g. Joining costs still matter.") +
      section("Assess a local edit", math("ΔT<sub>edit</sub> = T<sub>edited</sub> − T<sub>original</sub>"),
        "For supported steady Python STEP voxel runs, select a region under <b>Island impact</b> and click <b>Evaluate peak temperature</b>. A positive change means a hotter peak. Check mass and headroom before using <b>Export original design</b> or <b>Export evaluated change</b>.") +
      "<p><b>Release record.</b> List the case, mesh, power, boundaries, monitored regions, solver stage and constraint. Identify any frozen-wall prediction. Use an independent coupled verification to assess changes in flow, then check energy balance and mesh sensitivity.</p>"),
    chapter("analyzer-flow", "OpenFOAM differences", 4,
      "Check whether a cooler peak also means every part of the lid is cooler. This example uses the archived N001-RX three-grade verification.",
      "Open <b>Analyze ↗</b> next to <b>Thermal stress</b>, or open a saved result from <b>Runs</b>. For study <b>7e5f2712d6f8</b>, choose <b>A</b> as the copper baseline at step 177. Click <b>Compare</b> and choose <b>B</b> as the coupled Problem 2 verification at step 137. Use <b>Check match</b> for the active quantity and selection. <b>Suggested</b> identifies comparable designs in this study. Only <b>Can subtract</b> confirms matching samples. <b>Linked analysis</b> identifies the thermal transfer between solvers. Confirm both 6 W forced-air and radiation audits in <b>Source &amp; checks</b>.",
      node(16, 18, 156, "A · Copper 177") + node(16, 94, 156, "B · Design 137", warm) +
      path("M172 36 H202 V74 H225 M172 112 H202 V74", line) +
      node(225, 56, 130, "Match cells") + arrow(360, 74, 389) + node(395, 56, 146, "B − A", warm) +
      label(467, 31, "Same positions") + label(467, 124, "Temperature · K"),
      "Stable cases and their saved grids establish correspondence. Two steady terminal states can have different iteration counts.",
      section("Keep the same colour scale", math("T<sub>low</sub> = min Tᵢ", "T<sub>high</sub> = max Tᵢ"),
        "Use <b>All</b> to assemble the solid regions. Clear the heat sink checkbox and then the lid checkbox to expose the chips. The camera stays in place. <b>Global</b> uses all available regions with that quantity in the current scope, including hidden parts. Wait for the range to finish loading. <b>Visible</b> rescales to the checked regions. A and B share the same scale. The difference uses a separate symmetric scale.") +
      section("Inspect individual boundary faces", math("ΔT = T<sub>B</sub> − T<sub>A</sub>"),
        "Choose <b>Boundary patches</b> in a single result. On the N001-RX copper baseline, <b>All</b> fits 39 temperature patches or six velocity patches in one view. Incompatible patches are disabled. Hide the outer walls to reveal the interior. Double-click a patch to isolate its side of a shared surface before probing. <b>Restore</b> returns to the previous view. Use the two- or four-pane layout to page through patches separately.") +
      section("Find the original chip peaks", math("ΔTᵢ = T<sub>B,i</sub> − T<sub>A,i</sub>",
        "ΔT<sub>peak</sub> = max(T<sub>B</sub>) − max(T<sub>A</sub>)"),
        "Choose <b>Solid regions</b> and temperature. Inspect EIC_A and EIC_B in turn. Take the hotter native chip maximum for each design, then subtract. <b>Difference</b> adds the local B − A field when <b>Compatibility</b> confirms the correspondence. A geometry-only match permits side-by-side inspection. Missing data or ambiguous ownership prevents subtraction.") +
      worked("The archived copper peak is 357.31869 K and the coupled design peak is 356.97497 K. The decrease is 0.34372 K. Under <b>Projected nodes</b>, choose RX_Lid_Cu. Its peak fell 0.37077 K, yet the largest local increase was +0.28590 K. The hottest node can move. Keep projected nodal values separate from native cell values.") +
      section("Follow a local change", math("Δs = ‖v<sub>B</sub>‖ − ‖v<sub>A</sub>‖", "Δv = v<sub>B</sub> − v<sub>A</sub>"),
        "Select <b>Fluid regions</b>, Air_Duct and the velocity vector. In <b>Slice</b>, choose XZ, enter Y = 0 mm and click <b>Apply</b>. The reference section has 915 samples. Use <b>Centre</b> for the midpoint of the selected bounds, or <b>Pick</b> to place a plane through a sample. The same plane is used in both designs. Use <b>Probe</b> on the plot or enter reference coordinates for <b>Nearest sample</b>. The colour shows speed change. Arrow length shows the projected vector change. A saved speed alone cannot recover a direction.") +
      section("Read vectors on a slice", math("n · x = d", "vₙ = v · n", "v∥ = v − vₙ n"),
        "The unit normal n defines a signed distance d from the origin in mm. XY uses Z, XZ uses Y and YZ uses X. Dragging shows a position guide. Release to sample the volume. The cut count can be smaller than the checked set. <b>2D</b> faces the plane, <b>3D</b> lets you rotate and <b>+ Model</b> adds a reference excluded from probes and statistics. The colour shows speed. In-plane arrows show v∥. With <b>Normal</b>, ⊙ points towards you and ⊗ away from you. <b>Flip</b> changes the viewing side. Check the components in the probe. A scalar speed cannot supply vectors.") +
      section("Trace conductive heat flow", math("q = −k ∇T"),
        "Choose <b>Temperature → Heat flux arrows</b>. The full arrow points along the projected heat flow and its length scales linearly with the 3D magnitude. In a slice, select the in-plane component, normal symbols or full vector. A and B share a scale across selected parts. B − A shows ΔT in K and Δq in W/m². <b>Probe</b> reads the model coordinates and components. Native cells use a least-squares gradient with saved boundary conditions and local conductivity. Fluids show molecular conduction only. Projected nodes and linked structural temperatures use volume-weighted gradients within each body. Mapping can distort local peaks. Use native cells for local analysis and wetted-wall powers for the energy balance. Without matching thermal data the overlay is unavailable.") +
      section("Check pressure and heat balance", math("p̄ = Σ Aᵢ pᵢ / Σ Aᵢ", "Δp<sub>duct</sub> = p̄<sub>in</sub> − p̄<sub>out</sub>", "Q = Σ Aᵢ qᵢ"),
        "Use static p in Pa with a common reference. Reduced p_rgh uses a different definition. Select the inlet and outlet in <b>Source &amp; checks</b> when multiple saved port means exist. For <b>Wetted walls</b>, positive heat flux leaves the solid. With area in m² and flux in W/m², the integral is in W. Frozen h uses its saved reference temperature. A missing radiation field leaves its contribution unknown. Keep the wall balance separate from enthalpy leaving the duct.") +
      "<p>The archived B result transfers about 5.80779 W by convection and 0.19221 W by radiation. A historical snapshot may only support temperatures or summary values. If conditions differ, treat the comparison as exploratory. A new five-grade design needs its own coupled verification.</p>" +
      '<div class="acts"><button class="act" data-lesson="detail-analyzer-stress">Next · CalculiX interfaces</button></div>'),

    chapter("analyzer-stress", "CalculiX interfaces", 4,
      "Compare the bonded TIM1 interfaces of two designs using their saved CalculiX results.",
      "For N001-RX, open <b>Analyze ↗</b> and choose the copper structural analysis driven by baseline 177 for <b>A</b>. Click <b>Compare</b> and select the analysis associated with Problem 2 verification 137 for <b>B</b>. Check the parent stage, load step, material assumptions and restraints. If only one structural result exists, use <b>Single</b>. A thermal field alone cannot supply stresses.",
      box(22, 20, 188, 49, blue) + box(22, 71, 188, 54, warm) +
      label(116, 47, "Copper lid") + label(116, 102, "TIM1") + point(183, 70, ink) +
      path("M183 70 V12 m-5 6 5 -6 5 6", blue) + label(199, 16, "n", blue) +
      arrow(183, 70, 274, warm) + label(253, 57, "τ", warm) +
      label(323, 30, "A", ink, "start") + arrow(353, 25, 403, blue) + label(420, 30, "+10 MPa", ink, "start") +
      label(323, 78, "B", ink, "start") + path("M403 73 H353 m6 -5 -6 5 6 5", warm) + label(420, 78, "−10 MPa", ink, "start") +
      path("M403 121 H303 m6 -5 -6 5 6 5", ink) + label(420, 126, "−20 MPa", ink, "start"),
      "Left, the observation side sets the outward normal. Right, opposite shear vectors have identical magnitudes but a nonzero vector difference.",
      section("Cut through TIM1", math("t = σ n", "σₙ = n · t", "τ = t − σₙ n"),
        "In <b>Bodies</b>, isolate TIM1_A in verification 137. Choose <b>Slice → XY</b> and apply Z = 2.24 mm. <b>Slice normal</b> colours the normal stress and draws the shear vector. <b>Slice shear</b> shows the shear magnitude. <b>Slice traction</b> includes the normal component. These quantities use the element stress tensor on the chosen plane. They cannot establish contact pressure or failure. Nodal displacements use linear interpolation of components before taking the magnitude. <b>Off</b> returns to the volume.") +
      section("Set the observation side", math("Fᵢ = Σₑ Vₑ σₑ ∇Nᵢ", "Aᵢ = Σ△ A△ / 3", "tᵢ = Fᵢ / Aᵢ", "σₙ = tᵢ · n", "τᵢ = tᵢ − σₙ n"),
        "Select <b>Interfaces → Combined</b>. Check the four TIM1_A and TIM1_B pairs with RX_Lid_Cu and their EICs. Use <b>Grid</b> in Single mode to see four plots. Check <b>Observation side</b> for each pair. Here n points from TIM1 towards the neighbour. Tetrahedral stresses and shape gradients give nodal forces. Each incident triangle contributes one third of its area. N/mm² gives MPa. Changing sides reverses both traction and n, preserving the normal scalar.") +
      worked("Use the archived demonstration result beginning 843e3b8e. At TIM1_A / RX_Lid_Cu, the TIM1-side mean normal stress was +4.95 MPa. Select <b>Shear</b> to see an area-weighted P95 of about 16.73 MPa. The four historical interfaces each cover 18.36 mm². Use the inspector to check force residuals and coverage.") +
      section("Read the arrows", math("Δ‖τ‖ = ‖τ<sub>B</sub>‖ − ‖τ<sub>A</sub>‖", "Δτ = τ<sub>B</sub> − τ<sub>A</sub>", "F<sub>shear</sub> = ‖Σᵢ Aᵢ τᵢ‖"),
        "In <b>Combined</b>, blue indicates compression and warm colours indicate tension. Arrows show shear. <b>Shear</b> colours by magnitude. <b>Traction 3D</b> includes the normal component. In <b>Difference</b>, a reversal from +10 to −10 MPa gives zero magnitude change and −20 MPa along that axis. Rotate the model to reveal out-of-plane components. Changing arrow density or scale leaves the full statistics unchanged.") +
      section("Inspect and share", math("x̄ = Σᵢ wᵢ xᵢ / Σᵢ wᵢ"),
        "Click an extremum in <b>Inspector</b> to probe the original sample. Weights represent volume, face area or nodal shares. P95 is the first sorted value reaching 95% of total weight. Deformation affects display only. <b>Export</b> provides an image, the inspected region’s CSV package, the view manifest or a source package. In the source picker use <b>Import result → Open read-only</b> to attach a checked package. Reopen the same local view with its tab URL while both sources remain available.") +
      "<p>The historical demo uses a 20 °C stress-free reference, bonded interfaces and 3-2-1 restraints. A grease layer can behave differently. Check thin meshes and edge concentrations. The recovered stresses cannot establish contact pressure or failure. Ambiguous normals, shared junctions or unresolved support forces can prevent recovery. Use the exact parent’s mapped temperature for a transfer check across solvers.</p>"),

  ];

  function riseExample(percent) {
    const remaining = 1 - percent / 100;
    const target = riseLimit(25, 65, percent).toFixed(1);
    return {target, remaining, text: `${percent}% → Target ${target} °C`};
  }
  function riseDiagram(percent) {
    const {target, remaining} = riseExample(percent);
    const width = 380 * remaining;
    return box(88, 10, width, 20, warm, .42) + label(88 + width, 54, `Target ${target} °C`);
  }
  return { lessons, reduction, riseLimit, riseExample, riseDiagram };
})();
