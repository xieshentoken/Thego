/* Read-only walkthrough using fictional inputs and worked results. */
"use strict";

const ThegoForcedAirExample = (() => {
  const ambient = 298.15, copper = 358.15;
  const replay = 358, uniform80 = 357.47, uniform75 = 357.52;
  const celsius = kelvin => (kelvin - 273.15).toFixed(3);

  function screen(percent) {
    const limit = ThegoGuide.riseLimit(ambient, copper, percent);
    const margin = limit - uniform80;
    const verdict = replay <= limit ? "Copper already meets the limit"
      : margin >= 0 ? "Pass · uniform 80% is within the limit"
      : "Stop · uniform 80% exceeds the limit";
    return {limit, margin, text: `${percent}% → ${celsius(limit)} °C · ${verdict}`};
  }

  const example = screen(ThegoGuide.reduction);

  function card(id, title, rows, caption) {
    return `
      <figure class="rx-shot">
        <button type="button" data-rx-zoom="${id}" aria-label="Enlarge schematic — ${title}">
          <span class="rx-schematic">
            <strong>${title}</strong>
            ${rows.map(([label, value]) => `<span class="rx-schematic-row"><span>${label}</span><b>${value}</b></span>`).join("")}
          </span>
        </button>
        <figcaption>${caption}</figcaption>
      </figure>`;
  }

  const steps = [
    {
      title: "Import the STEP assembly",
      body: `<p class="lead">How little diamond can cut the peak temperature rise by 1%? Where should it go if the budget is 40% of the lid?</p>
        <p class="tg-action">Practise both problems with a fictional forced-air assembly. The diagrams show illustrative settings and results. Select any card to enlarge it.</p>
        <h3>Open the model</h3>
        <p>For your own assembly, choose <b>+</b> in <b>Project</b>, select <b>Import STEP</b>, and open the case through <b>Configure STEP</b>.</p>
        <div class="rx-pair">
          ${card("entry", "Project and case", [["Project", "Cooling example"], ["Case", "Two-chip assembly"], ["Open", "Configure STEP"]], "Open Configure STEP from the selected case.")}
          ${card("model", "Assembly schematic", [["Air volume", "Inlet → fins → outlet"], ["Thermal stack", "Fins → lid → interfaces → chips"]], "Rotate the model preview to inspect the duct and check the orientation and scale.")}
        </div>
        <p>A missing air region changes the cooling problem. Check that the duct surrounds the fins.</p>`,
    },
    {
      title: "Assign parts and power",
      body: `<p class="lead">Only the lid can change material. Both chips generate heat and both count towards the peak.</p>
        <p>In <b>STEP parts</b>, assign <b>Design heatsink</b> to the lid. Leave <b>Design Z limit</b> blank to include the whole part. Assign <b>Chip</b> to both heat sources.</p>
        ${card("parts", "STEP parts", [["Lid", "Design heatsink"], ["Chip A", "2 W"], ["Chip B", "2 W"], ["Duct", "Coolant volume"]], "The two power entries sum to 4 W.")}
        <p>Assign the interfaces to <b>TIM1</b>, keep the fins and circuit board as <b>Fixed solid</b> and set the duct to <b>Coolant volume</b>.</p>
        <h3>Check the material inputs</h3>
        <p>Review the copper, diamond and composite cards for conductivity, particle size and interface resistance. For radiation, assign emissivity to each exposed material. Click <b>Check materials</b> and <b>Save setup</b>.</p>`,
    },
    {
      title: "Check the mesh pair",
      body: `<p class="lead">OpenFOAM resolves the duct and solids. Thego optimises the lid on the corresponding solid mesh.</p>
        <p>Open <b>Configure STEP → OpenFOAM verification workflow</b>. Keep the accepted mesh pair together and confirm both members cover the intended regions.</p>
        ${card("mesh", "Mesh checks", [["Flow and solids", "Multi-region OpenFOAM"], ["Solid design grid", "Gmsh 2.2"], ["Heat input", "4 W"]], "Check the reported regions, units and heat input before running.")}
        <ol class="steps">
          <li>Expand <b>Bind a new mesh bundle</b>. Choose the compressed multi-region mesh under <b>Strict OpenFOAM mesh</b> and the matching Gmsh mesh under <b>Gmsh mother mesh</b>.</li>
          <li>Check region names and distinguish inlet, outlet and duct walls.</li>
          <li>Click <b>Bind meshes</b>. Check the region count and available inlet fields.</li>
        </ol>
        <p><b>Resolution check.</b> Compare the design length scale with the particle size and group elements into manufacturable blocks before fabrication.</p>`,
    },
    {
      practice: true,
      title: "Set cooling and constraints",
      body: `<p class="lead">Use one forced-air setup with radiation for every comparison.</p>
        <p>Under <b>Study setup</b>, enter <b>25 °C</b> and a mean inlet speed of <b>2 m/s</b> along +Y. The outlet is a pressure boundary. Use the same reference temperature for the inlet, duct walls and radiation surroundings in this example.</p>
        <ol class="steps">
          <li>Set <b>Problem 1 target</b> to <b>Reduce pure-copper temperature rise</b>. Enter <b>1</b> in <b>Reduction of copper temperature rise (%)</b>. Enter <b>40</b> for the Problem 2 budget.</li>
          <li>Select the lid under <b>Design regions</b>. Hold Command or Ctrl to select both chips under <b>Junction-temperature monitors</b>.</li>
          <li>Under <b>Advanced solver settings</b>, enable <b>Include surface radiation using saved emissivities</b>. Check iteration cap, heat balance tolerance and peak drift tolerance.</li>
        </ol>
        <div class="tg-demo rx-practice">
          <label for="rx-reduction">Practise the temperature precheck</label>
          <input type="range" id="rx-reduction" min="0" max="5" step="0.1" value="${ThegoGuide.reduction}" aria-describedby="rx-practice-note">
          <output for="rx-reduction" id="rx-verdict">${example.text}</output>
          <small id="rx-practice-note">The slider changes only this worked example. The following steps use 1%.</small>
        </div>
        <details class="rx-archive">
          <summary>See why the 5% target fails</summary>
          ${card("targets", "A stricter target", [["Reduction", "5%"], ["Temperature limit", "82.000 °C"], ["Uniform 80% peak", "84.320 °C"]], "The best uniform reference exceeds this target. Use 1% for the rest of the example.")}
        </details>
        <p><b>Budget check.</b> The example CAD lid volume is 250 mm³. The eligible mesh volume is 248 mm³, so a 100 mm³ budget represents about 40.32% of the eligible region.</p>
        <div class="tg-math">V<sub>budget</sub> = 0.40 × 250 = 100 mm³</div>`,
    },
    {
      title: "Accept the copper baseline",
      body: `<p class="lead">Use the coupled OpenFOAM copper peak to calculate the temperature-rise target.</p>
        <p>Read the first row of <b>OpenFOAM study</b>. For a new run, set the recipes before submission. Check <b>Colab settings</b>, choose <b>Cloud task → Full OpenFOAM study</b> and click <b>Run on Colab</b>.</p>
        ${card("study", "Copper reference", [["Hottest chip", "85.000 °C"], ["Secondary chip", "84.500 °C"], ["Generated and leaving the duct", "4 W each"]], "Use the accepted coupled copper peak to set the limit.")}
        <h3>Check temperature and heat balance</h3>
        <p>Confirm residual, peak drift and heat balance checks. In this example, 4 W leaves the duct for 4 W generated. The solid-side split is 3.8 W by convection and 0.2 W by radiation. These are two accounts of the same heat.</p>
        <div class="tg-example"><b>Worked example</b>The rise above the inlet is 60 K. A 1% reduction removes 0.6 K from the copper peak.</div>
        <div class="tg-math">T<sub>limit</sub> = 25 + 0.99 × (85 − 25) = ${celsius(example.limit)} °C</div>
        <p>The solid FEM replay holds the accepted wall conditions fixed. Its copper peak is ${celsius(replay)} °C. Use that replay as the reference for comparisons within FEM.</p>`,
    },
    {
      title: "Pass the Problem 1 precheck",
      body: `<p class="lead">The 1% target passes the temperature precheck. The optimiser can now look for a layout that uses less diamond.</p>
        <p>Under <b>Optimiser</b>, set <b>Local minimum</b> to 0%, <b>Composite max</b> to 80% and leave pure diamond inserts off.</p>
        <p>Each problem has its own <b>Default recipe levels (%)</b> field. Select <b>Problem 1</b> and enter <b>0, 25, 50, 65, 75</b>. Switch to <b>Problem 2</b> and enter the same five values. The 1% reduction belongs in <b>Study setup</b>.</p>
        <div class="rx-settings">
          ${card("settings", "Optimiser", [["Problem 2 budget", "40%"], ["Default levels", "0 / 25 / 50 / 65 / 75%"], ["Projection β", "2 → 4 → 8 → 16"]], "The 75% ceiling applies to the recipe. The continuous search can reach 80%.")}
          <div><h3>Set A · default</h3>
            <p>Choose the filter radius in model units. A single layout may use multiple grades.</p>
            <p>Use <b>P1 + P2 · Reuse Cu baseline</b> when the study already has the intended target. Reuse keeps the saved constraint. Create a new study when the target changes.</p>
          </div>
        </div>
        <h3>Read the Problem 1 precheck</h3>
        ${card("optimise", "Precheck and verification", [["Stage 0", "Check the uniform references"], ["Problem 1", "Find a lower-volume design"], ["Verify Problem 1", "Check the completed candidate in coupled flow"]], "The combined cloud task runs its own precheck.")}
        <p>In <b>Log</b>, compare the Stage 0 peaks with the limit. The copper replay reaches ${celsius(replay)} °C. A uniform 80% lid reaches ${celsius(uniform80)} °C.</p>
        <div class="tg-math">${celsius(example.limit)} − ${celsius(uniform80)} = ${example.margin.toFixed(3)} K of headroom</div>
        <p><b>Check the available grades.</b> Set A stops at 75%. Its uniform reference reaches ${celsius(uniform75)} °C, leaving ${(example.limit - uniform75).toFixed(3)} K of headroom.</p>
        <h3>Continue to the minimum-volume design</h3>
        <p>Watch <b>Convergence → Diamond volume</b>. In <b>Summary &amp; BOM → Verified design</b>, check the re-solved peak against ${celsius(example.limit)} °C after grading. Record the diamond volume and use <b>Verify Problem 1</b> for a coupled check.</p>
        <p>The precheck establishes feasibility of a uniform reference. Finding the minimum volume requires a completed optimisation.</p>`,
    },
    {
      title: "Read the Problem 2 run",
      body: `<p class="lead">Problem 2 uses its own 100 mm³ budget.</p>
        <p>In <b>Runs</b>, open the Problem 2 result. Check <b>Convergence</b> at the end of the continuous stage and each projection stage. The temperature and volume charts share an iteration axis.</p>
        ${card("convergence", "Convergence readings", [["Peak temperature", "K"], ["KS curve", "Smooth objective"], ["Volume budget", "100 mm³"]], "Read the re-solved peak after grading and check the volume against the budget.")}
        <p><b>Why does the chart say 75%?</b> The dashed uniform reference uses the highest grade in set A. Problem 1 checks the full 80% composite limit. Neither uniform lid fits the 40% budget.</p>
        <h3>Check the layout after grading</h3>
        <p>The continuous reference uses <b>99.9 mm³</b> and peaks at <b>84.460 °C</b>. After projection, the example for set A uses <b>99.2 mm³</b> and peaks at <b>84.450 °C</b>. Check <b>Summary &amp; BOM</b> and <b>Material recipe comparison</b> for both values.</p>
        <p>Projection can continue to update the design. A small improvement over a finite continuous run is possible.</p>`,
    },
    {
      title: "Add a second five-grade set",
      body: `<p class="lead">Use the same continuous design as the starting point for each recipe.</p>
        <ol class="steps">
          <li>Keep the Problem 2 result open. Find <b>Material recipe comparison</b> and check that the <b>Continuous</b> row is available.</li>
          <li>For set B, enter <b>0, 20, 40, 60, 80</b> under <b>New recipe set (%)</b>. Set <b>Compute on</b> to <b>Colab</b> and click <b>Analyse recipe set</b>. If the row already exists, select it directly.</li>
          <li>Open each recipe layout. The five percentages are the available local fractions.</li>
        </ol>
        ${card("recipes", "Material recipe comparison", [["Continuous", "99.9 mm³"], ["Set A", "99.2 mm³ · Pass"], ["Set B", "99.5 mm³ · Pass"]], "Check both layouts against the same budget and fixed wall conditions.")}
        <p>Set B allows 20% and 40% where loading is light and 80% where more diamond helps. Its example uses <b>99.5 mm³</b> and peaks at <b>84.440 °C</b>. Both recipes use the same copper baseline.</p>`,
    },
    {
      title: "Compare the two layouts",
      body: `<p class="lead">Match the viewing controls before comparing the colours.</p>
        <p>Open the default recipe. In <b>Diamond distribution</b>, set the visibility threshold to <b>15%</b>. Under <b>Field slice</b>, select <b>v<sub>d</sub></b> and <b>Top</b>. Choose a plane through the lid and repeat at that position for the added recipe.</p>
        ${card("default", "Set A · default grades", [["Visible threshold", "15%"], ["Slice plane", "Top"], ["Highest local fraction", "75%"]], "Use the full-volume total to check the budget.")}
        ${card("alternative", "Set B · added grades", [["Visible threshold", "15%"], ["Slice plane", "Top"], ["Highest local fraction", "80%"]], "A darker area indicates a higher local fraction on the same scale.")}
        <p>Hiding low fractions changes the view only. A slice alone cannot establish the hottest chip temperature.</p>`,
    },
    {
      title: "Decide what the results support",
      body: `<p class="lead">Problem 1 passes the 1% screen. Both graded Problem 2 examples meet the volume budget.</p>
        <div class="rx-table" tabindex="0" role="region" aria-label="Scroll to compare the worked results">
          <table>
            <caption>Worked example · Peak junction temperature and diamond use</caption>
            <thead><tr><th scope="col">Result</th><th scope="col">Peak (°C)</th><th scope="col">Diamond (mm³)</th><th scope="col">Constraint check</th></tr></thead>
            <tbody>
              <tr><th scope="row">Copper · OpenFOAM</th><td>85.000</td><td>0</td><td>Baseline accepted</td></tr>
              <tr><th scope="row">Copper · FEM replay</th><td>${celsius(replay)}</td><td>0</td><td>FEM reference</td></tr>
              <tr><th scope="row">P1 · 1% precheck</th><td>${celsius(uniform80)}</td><td>—</td><td>Pass · ${example.margin.toFixed(3)} K left</td></tr>
              <tr><th scope="row">P2 · Continuous</th><td>84.460</td><td>99.9</td><td>Within budget</td></tr>
              <tr><th scope="row">P2 · A (default)</th><td>84.450</td><td>99.2</td><td>Pass · 0.8 mm³ left</td></tr>
              <tr><th scope="row">P2 · B (added)</th><td>84.440</td><td>99.5</td><td>Pass · 0.5 mm³ left</td></tr>
            </tbody>
          </table>
        </div>
        <p>The P1 row checks a uniform reference against the 1% limit. The dash marks an unresolved minimum volume. The P2 rows use frozen-wall FEM and their own budget.</p>
        <div class="tg-example"><b>Decision</b>Set B predicts a peak 0.010 K lower using 0.3 mm³ more diamond. Compare joining, grade availability and block sizes before choosing a prototype.</div>
        <h3>Isolate the benefit of placement</h3>
        <p>Open <b>Uniform vs optimised layouts</b> and compare both designs at the same diamond volume.</p>
        ${card("gain", "Equal-volume comparison", [["Uniform peak", "84.600 °C"], ["Optimised peak", "84.440 °C"], ["Predicted gain", "0.160 K"]], "The temperature change compares placement at fixed volume.")}
        <h3>Check coupled verification</h3>
        <p>Suppose a separate three-grade layout reached 84.730 °C in coupled OpenFOAM. The 0.270 K drop from copper applies to that three-grade layout only. Verify your chosen five-grade design separately and check mesh sensitivity and heat balance.</p>
        <h3>Explore comparable fields</h3>
        <p>In Results Analyzer, A means the reference and B means the candidate. The recipe labels in the table apply to the two five-grade sets.</p>
        <div class="acts"><button class="act" data-lesson="detail-analyzer-flow">OpenFOAM · temperature and flow</button><button class="act" data-lesson="detail-analyzer-stress">CalculiX · TIM1 stress</button></div>`,
    },
  ];

  function html() {
    return `<div class="rx-case">
      <div class="rx-controls">
        <label for="rx-step">Case step</label>
        <select id="rx-step" class="select">${steps.map((step, i) =>
          `<option value="${i}">${i + 1} / ${steps.length} · ${step.title}</option>`).join("")}</select>
        <button class="act" data-rx-move="-1" aria-label="Previous case step" disabled>←</button>
        <button class="act" data-rx-move="1" aria-label="Next case step">→</button>
      </div>
      ${steps.map((step, i) => `<section aria-label="${step.title}"${i ? " hidden" : ""}>
        ${step.body}
        ${steps[i + 1] ? `<button class="act primary rx-next" data-rx-move="1">Next · ${steps[i + 1].title} →</button>` : ""}
      </section>`).join("")}
      <dialog class="rx-viewer" aria-labelledby="rx-caption">
        <form method="dialog"><span id="rx-caption"></span><button class="act" autofocus>Close</button></form>
        <div class="rx-viewer-content" tabindex="0"></div>
      </dialog>
    </div>`;
  }

  function mount(body, reading) {
    const root = body.querySelector(".rx-case");
    const menu = root.querySelector("#rx-step");
    const pages = root.querySelectorAll("section");
    const [back, next] = root.querySelectorAll(".rx-controls button");
    const viewer = root.querySelector(".rx-viewer");
    function show(index, focus = true) {
      reading.step = index;
      menu.selectedIndex = index;
      pages.forEach((page, i) => { page.hidden = i !== index; });
      back.disabled = index === 0;
      next.disabled = index === pages.length - 1;
      body.scrollTop = 0;
      if (focus) menu.focus({preventScroll: true});
    }
    show(reading.step ?? 0, false);
    menu.onchange = () => show(menu.selectedIndex);
    root.addEventListener("input", e => {
      if (e.target.id === "rx-reduction") {
        root.querySelector("#rx-verdict").textContent = screen(e.target.valueAsNumber).text;
      }
    });
    root.addEventListener("click", e => {
      const move = e.target.closest("[data-rx-move]");
      if (move) return show(menu.selectedIndex + Number(move.dataset.rxMove));
      const button = e.target.closest("[data-rx-zoom]");
      if (!button) return;
      const content = viewer.querySelector(".rx-viewer-content");
      content.replaceChildren(button.querySelector(".rx-schematic").cloneNode(true));
      viewer.querySelector("#rx-caption").textContent = button.nextElementSibling.textContent;
      viewer.showModal();
      content.scrollTo(0, 0);
    });
  }

  return {id: "detail-rx", title: "Forced-air worked example", mins: 12, html, mount,
    practiceStep: steps.findIndex(step => step.practice)};
})();
