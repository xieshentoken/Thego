/* Read-only case study. Figures are cropped workbench captures, bundled for offline use.
 * N001-RX study 7e5f2712d6f8, baseline step 177. Problem 2 summaries from
 * the afee0a83 reuse run and its 3ce61046 recipe analysis. */
"use strict";

const ThegoRXCase = (() => {
  // Baseline audit and afee0a83 Stage 0 values, in K. The exercise changes only the limit.
  const copper = 357.3186914143, ambient = 298.15;
  const replay = 357.1985293521126, uniform80 = 356.66451907071706, uniform75 = 356.68783164900793;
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
  const shot = (name, alt, caption) => `
    <figure class="rx-shot">
      <button type="button" data-rx-zoom aria-label="Enlarge screenshot — ${alt}">
        <img src="/static/n001-rx/${name}.png" alt="${alt}" loading="lazy">
      </button>
      <figcaption>${caption}</figcaption>
    </figure>`;
  const steps = [
    {
      title: "Import the STEP assembly",
      body: `<p class="lead">How little diamond can cut the peak temperature rise by 1%? Where should it go if the budget is 40% of the lid?</p>
        <p class="tg-action">Practise the Problem 1 temperature check with saved N001-RX data, then compare two completed Problem 2 layouts. Select any image to enlarge it. The guide never starts a job.</p>
        <h3>Open the model</h3>
        <p>In <b>Project</b>, select <b>N001-RX</b>. To trace the original import in a new project, click <b>+</b>, then <b>Import STEP</b> and choose <b>N001-RX-EIC-RHS-R1.step</b>. In the existing project, select <b>N001-RX-EIC-RHS-R1</b> under <b>Case</b> and click <b>Configure STEP</b>.</p>
        <div class="rx-pair">
          ${shot("entry", "N001-RX project and case selectors with the STEP controls", "Use Configure STEP to inspect the existing case.")}
          ${shot("model", "Preview of the fin array and lid inside the air duct", "Rotate the preview and inspect the duct around the fins.")}
        </div>
        <p><b>Check the import.</b> Count 11 parts, including the air volume. Use <b>Model preview</b> to check the orientation and scale. A missing air region changes the cooling problem.</p>`,
    },
    {
      title: "Assign parts and power",
      body: `<p class="lead">Only the lid can change material. Both chips generate heat and both count towards the peak.</p>
        <p>In <b>STEP parts</b>, assign <b>RX_Lid_Cu</b> to <b>Design heatsink</b> and leave <b>Design Z limit</b> blank for the whole part. Set <b>EIC_A</b> and <b>EIC_B</b> to <b>Chip</b>, each with conductivity 148 W/(m·K) and <b>Part power</b> of 3 W.</p>
        ${shot("parts", "STEP parts table with the lid, two 3 W chips, interfaces, fixed parts and coolant", "Read across each row. The two power entries give 3 + 3 = 6 W for the assembly.")}
        <p>Assign TIM1_A, TIM1_B and TIM2 to <b>TIM1</b> with conductivity 12 W/(m·K). Keep the bumps, PCB and FinSink_6063 as <b>Fixed solid</b>. Set Air_Duct to <b>Coolant volume</b>.</p>
        <h3>Check the material inputs</h3>
        <p>The composite model uses copper at 394 and diamond at 1,800 W/(m·K), 100 µm particles and interface resistance 10⁻⁸ m²·K/W. Review the material cards, click <b>Check materials</b> and use <b>Save setup</b> when creating a case.</p>
        <p><b>Surface assumptions.</b> The study borrowed emissivities from R4. The values are 0.80 for fins, 0.12 for the lid, 0.90 for exposed TIM, 0.65 for chips and 0.85 for bumps and PCB. Replace these with measured values when available.</p>`,
    },
    {
      title: "Check the mesh pair",
      body: `<p class="lead">OpenFOAM resolves the duct and solids. Thego optimises the lid on the corresponding solid mesh.</p>
        <p>Open <b>Configure STEP → OpenFOAM verification workflow</b>. For this saved case, match the study ID and counts below. Keep the accepted mesh pair in place.</p>
        ${shot("mesh", "Accepted OpenFOAM study 7e5f2712d6f8 with 11 regions and a 6 W heat input", "The saved study has 407,964 strict hex cells and 90,119 solid tetrahedra.")}
        <h3>To reproduce the setup with new meshes</h3>
        <ol class="steps">
          <li>Expand <b>Bind a new mesh bundle</b>. Select the compressed multi-region OpenFOAM mesh under <b>Strict OpenFOAM mesh</b> and the matching Gmsh 2.2 solid mesh under <b>Gmsh mother mesh</b>.</li>
          <li>Check region names and units. Forced flow needs separate inlet and outlet patches and duct walls. A sealed exterior cannot reproduce this run.</li>
          <li>Click <b>Bind meshes</b>. Check the region count, heat input and available inlet fields before continuing.</li>
        </ol>
        <p><b>Resolution check.</b> The lid has 34,035 design variables. A finite element is a numerical unit. The saved size check reports about 0.093 mm against a five-particle length of 0.50 mm. Review the homogenisation scale and group cells into manufacturable blocks before fabrication.</p>`,
    },
    {
      practice: true,
      title: "Set cooling and constraints",
      body: `<p class="lead">Use the forced-air study with radiation for every comparison.</p>
        <p>Under <b>Study setup</b>, enter <b>25 °C</b> and a mean inlet speed of <b>3.048 m/s</b> along +Y. The outlet is a pressure boundary. The inlet, duct walls and radiation surroundings share the same reference temperature. The speed represents an assumed 600 ft/min operating point. The actual fan maximum is unknown.</p>
        <ol class="steps">
          <li>In a new study, set <b>Problem 1 target</b> to <b>Reduce pure-copper temperature rise</b>. Enter <b>1</b> in <b>Reduction of copper temperature rise (%)</b>. Enter <b>40</b> for the Problem 2 budget.</li>
          <li>Select only RX_Lid_Cu under <b>Design regions</b>. Hold Command or Ctrl to select both EICs under <b>Junction-temperature monitors</b>.</li>
          <li>Expand <b>Advanced solver settings</b>. Enable <b>Include surface radiation using saved emissivities</b> and set gravity to (0, 0, −9.81) m/s². Check the 1,600-iteration cap, 2.5% heat balance tolerance and 0.5 K peak drift tolerance.</li>
        </ol>
        <div class="tg-demo rx-practice">
          <label for="rx-reduction">Practise the temperature precheck</label>
          <input type="range" id="rx-reduction" min="0" max="5" step="0.1" value="${ThegoGuide.reduction}" aria-describedby="rx-practice-note">
          <output for="rx-reduction" id="rx-verdict">${example.text}</output>
          <small id="rx-practice-note">Move the slider to test a different reduction against the saved peaks. This exercise only changes the preview. The following steps use 1%.</small>
        </div>
        <details class="rx-archive">
          <summary>View the original study setup · archived 5% target</summary>
          ${shot("targets", "Archived N001-RX setup with the previous 5% target", "The saved study locks the original 5% setting. Use 1% for this exercise before submitting a new study.")}
        </details>
        <p><b>Budget check.</b> The CAD lid volume is 231.951038 mm³. The eligible mesh volume is slightly smaller at 231.673505 mm³, so the same budget appears as about 40.05% of the eligible region.</p>
        <div class="tg-math">V<sub>budget</sub> = 0.40 × 231.951038 ≈ 92.780415 mm³</div>`,
    },
    {
      title: "Accept the copper baseline",
      body: `<p class="lead">Use the OpenFOAM copper peak to calculate the 1% temperature-rise target.</p>
        <p>For this exercise, read the first row of the saved <b>OpenFOAM study</b>. For a new run, set the two recipes in step 6 before submitting. Check <b>Colab settings</b>, choose <b>Cloud task → Full OpenFOAM study</b> and click <b>Run on Colab</b>. The study includes the downstream stages.</p>
        ${shot("study", "Copper row converged at 84.17 °C with EIC_A hottest and 5.999 W leaving the domain", "Use the top row. The Pending entries and three-grade results belong to the archived study.")}
        <h3>Check temperature and heat balance</h3>
        <p>The coupled solve passed the residual, peak drift and duct heat checks at iteration <b>177</b>. EIC_A reached <b>84.169 °C</b> and EIC_B reached 83.716 °C. About 5.999 W left the domain for 6 W generated. The solid-side split was 5.808 W by convection and 0.192 W by radiation. These are two ways to account for the same heat.</p>
        <div class="tg-example"><b>Worked example</b>The rise above the inlet is 59.169 K. A 1% reduction removes about 0.592 K from the copper peak.</div>
        <div class="tg-math">T<sub>limit</sub> = 25 + 0.99 × (84.16869 − 25) ≈ ${celsius(example.limit)} °C</div>
        <p>During optimisation, the solid FEM solver holds the step-177 wall conditions fixed. Its copper replay gives 84.049 °C, about 0.120 K below the coupled result. Use that replay for comparisons within FEM.</p>`,
    },
    {
      title: "Pass the Problem 1 precheck",
      body: `<p class="lead">The 1% target passes the temperature precheck. Now the optimiser can look for a layout that uses less diamond.</p>
        <p>Under <b>Optimiser</b>, set <b>Local minimum</b> to 0%, <b>Composite max</b> to 80% and leave pure diamond inserts off.</p>
        <p>Each problem has its own <b>Default recipe levels (%)</b> field. Select <b>Problem 1</b> and enter <b>0, 60, 65, 70, 75</b>. Switch to <b>Problem 2</b> and enter the same five values. The 1% reduction belongs in <b>Study setup</b>. The workbench’s <b>Relative position</b> uses a different formula.</p>
        <div class="rx-settings">
          ${shot("settings", "Budget of 40%, five default levels and the projection schedule", "Example form filled with the saved run’s settings.")}
          <div><h3>Set A · default</h3>
            <p>The saved study uses a 40% budget and a 1.5 mm filter radius. It allows 30 continuous iterations, then up to 15 iterations at each β value of 2, 4, 8 and 16.</p>
            <p>The 75% top grade applies to the final recipe options. The continuous stage can still reach 80%. A single lid can contain multiple grades.</p>
            <p>Use <b>P1 + P2 · Reuse Cu baseline</b> only if the accepted study already has the 1% target. Reuse keeps the saved constraint. For the locked 5% study, follow the new-study path in steps 4–5 to run at 1%.</p>
          </div>
        </div>
        <h3>Read the Problem 1 precheck</h3>
        ${shot("optimise", "Optimisation and verification controls in the original study", "These controls show the individual stages. The combined cloud task runs its own precheck.")}
        <p>In <b>Log</b>, compare the Stage 0 peak temperatures with the limit. The saved copper replay reaches ${celsius(replay)} °C, so copper alone falls short. A uniform 80% lid reaches ${celsius(uniform80)} °C, below the 1% limit.</p>
        <div class="tg-math">${celsius(example.limit)} − ${celsius(uniform80)} ≈ ${example.margin.toFixed(3)} K of headroom</div>
        <p><b>Check the available grades.</b> Set A stops at 75%. Its uniform reference reaches ${celsius(uniform75)} °C, leaving ${(example.limit - uniform75).toFixed(3)} K of headroom. This gives you a feasible starting reference using an available grade.</p>
        <h3>Continue to the minimum-volume design</h3>
        <p>Watch <b>Convergence → Diamond volume</b> as material is removed. In <b>Summary &amp; BOM → Verified design</b>, check the re-solved peak against ${celsius(example.limit)} °C after grading, then record the diamond volume. Use <b>Verify Problem 1</b> for a coupled check of a completed layout.</p>
        <p>This exercise tests the limit using saved uniform temperatures. A new optimisation is needed to report a minimum volume and a verified 1% layout.</p>`,
    },
    {
      title: "Read the Problem 2 run",
      body: `<p class="lead">Problem 2 uses its own 92.780415 mm³ budget.</p>
        <p>In <b>Runs</b>, open the Problem 2 result with default levels 0/60/65/70/75%. Check <b>Convergence</b> and hover over the end of the continuous stage, then the projection stages. The two charts share an iteration axis.</p>
        ${shot("convergence", "Temperature and diamond volume traces for the 95 recorded iterations", "The orange peak is in kelvin. The blue curve at the left is the smooth KS objective. The volume trace at the right stays near 40%.")}
        <p><b>Why does the chart say 75%?</b> The dashed uniform reference uses the highest grade in set A. Problem 1 checks the full 80% composite limit. The continuous search also allowed 80%. Neither uniform lid would fit the 40% budget.</p>
        <h3>Check the layout after grading</h3>
        <p>The continuous reference uses <b>92.77979 mm³</b> and peaks at <b>83.612 °C</b>. The optimiser then sharpens the projection, assigns permitted grades and checks the actual layout. The chart records 95 states including stage evaluations.</p>
        <p>Open <b>Summary &amp; BOM</b> and check the final values against <b>Material recipe comparison</b>. Set A uses <b>92.41055 mm³</b> and peaks at <b>83.604 °C</b>. Use the re-solved peak for reporting. The chart endpoint is rounded and the KS curve serves the optimiser.</p>
        <p><b>Interpret the change.</b> Projection includes further design updates. A small peak improvement over the finite continuous run is possible. The continuous reference carries no guarantee of global optimality.</p>`,
    },
    {
      title: "Add a second five-grade set",
      body: `<p class="lead">Use the saved continuous design as the common starting point.</p>
        <ol class="steps">
          <li>Keep the original Problem 2 result open. Find <b>Material recipe comparison</b> and check that the <b>Continuous</b> row is available.</li>
          <li>For set B, enter <b>0, 20, 40, 60, 80</b> under <b>New recipe set (%)</b>. Set <b>Compute on</b> to <b>Colab</b> and click <b>Analyse recipe set</b> to add a result. If the row already exists, select it directly.</li>
          <li>Compare the two recipe buttons. Each opens a spatial layout. The five percentages are the local choices available to that layout.</li>
        </ol>
        ${shot("recipes", "Continuous, default and additional five-grade results with both graded constraints passing", "Set B was refined from the continuous field. Both checks use the original frozen OpenFOAM wall.")}
        <h3>Check what changed</h3>
        <p>Set B allows 20% and 40% in lightly loaded regions and 80% where more diamond helps. It uses <b>92.60394 mm³</b> and peaks at <b>83.600 °C</b>. The solver evaluated a new arrangement under the same budget. It did not rerun the copper baseline.</p>`,
    },
    {
      title: "Compare the two layouts",
      body: `<p class="lead">Match the viewing controls before comparing the colours.</p>
        <p>Click the default recipe row. In <b>Diamond distribution</b>, set the visibility threshold to <b>15%</b>. Under <b>Field slice</b>, select <b>v<sub>d</sub></b>, <b>Top</b> and <b>z = 3.51 mm</b>. Repeat for the added recipe row.</p>
        ${shot("default", "Default recipe layout and top slice with a computed maximum of 70% and mean of 39.89%", "Set A · The allowed grades reach 75%. This result uses up to 70%, with broad areas at similar fractions.")}
        ${shot("alternative", "Additional recipe layout and top slice with an 80% maximum and 39.97% mean", "Set B · The darker band reaches a higher loading. Lower grades make the transition to copper more gradual.")}
        <p><b>Read the scales.</b> The left view hides values below 15%. The right slice starts at 0%. Hiding low fractions changes the view only. Use the full-volume totals to check the budget. A slice alone cannot establish the hottest chip temperature.</p>`,
    },
    {
      title: "Decide what the results support",
      body: `<p class="lead">Problem 1 passes the 1% temperature screen. Both completed Problem 2 layouts meet the volume budget.</p>
        <div class="rx-table" tabindex="0" role="region" aria-label="Scroll to compare the saved results">
          <table>
            <caption>N001-RX · Peak junction temperature and diamond use</caption>
            <thead><tr><th scope="col">Result</th><th scope="col">Peak (°C)</th><th scope="col">Diamond (mm³)</th><th scope="col">Constraint check</th></tr></thead>
            <tbody>
              <tr><th scope="row">Copper · OpenFOAM</th><td>84.169</td><td>0</td><td>Baseline accepted</td></tr>
              <tr><th scope="row">Copper · FEM replay</th><td>84.049</td><td>0</td><td>FEM reference</td></tr>
              <tr><th scope="row">P1 · 1% precheck</th><td>${celsius(uniform80)}</td><td>—</td><td>Pass · ${example.margin.toFixed(3)} K left</td></tr>
              <tr><th scope="row">P2 · Continuous</th><td>83.612</td><td>92.77979</td><td>Within budget</td></tr>
              <tr><th scope="row">P2 · A (default)</th><td>83.604</td><td>92.41055</td><td>Pass · 0.36987 mm³ left</td></tr>
              <tr><th scope="row">P2 · B (added)</th><td>83.600</td><td>92.60394</td><td>Pass · 0.17647 mm³ left</td></tr>
            </tbody>
          </table>
        </div>
        <p>The P1 row compares the uniform 80% reference with the ${celsius(example.limit)} °C tutorial limit. The dash means the minimum diamond volume remains to be solved. The P2 rows use frozen-wall FEM and their own budget. Both graded peaks are slightly above the P1 limit.</p>
        <div class="tg-example"><b>Decision</b>B predicts a peak just 0.004 K lower for 0.19339 mm³ more diamond. Treat this as a thermal near tie. A saves material. Compare joining, grade availability and block sizes before choosing a prototype.</div>
        <h3>Isolate the benefit of placement</h3>
        <p>Select B and open <b>Uniform vs optimised layouts</b>. Read the uniform point at the same eligible loading, 39.9717%. This holds the amount of diamond fixed.</p>
        ${shot("gain", "Equal-volume comparison showing a 0.132 K gain for the optimised layout", "Uniform 83.732 °C − optimised 83.600 °C = 0.132 K from placement at equal volume.")}
        <h3>What has full OpenFOAM verification?</h3>
        <p>The earlier <b>0/40/80%</b> design in step 5 reached 83.584 °C in Thego and 83.825 °C in coupled OpenFOAM. Its coupled improvement over copper was 0.344 K. That check covers the earlier three-grade layout only.</p>
        <p>For a five-grade release decision, verify the selected layout with coupled flow and radiation, check mesh sensitivity and heat balance, then reassess the actual joined parts. The 0.004 K gap is too small to establish a physical winner from the present evidence.</p>
        <h3>Explore the saved fields</h3>
        <p>Use the archived copper and three-grade verification for these two comparisons. In Results Analyzer, A means the reference and B means the candidate. The recipe labels in the table above apply only to the two five-grade sets.</p>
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
        <div tabindex="0"><img alt=""></div>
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
      const image = button.querySelector("img");
      const large = viewer.querySelector("img");
      large.src = image.src;
      large.alt = image.alt;
      viewer.querySelector("#rx-caption").textContent = button.nextElementSibling.textContent;
      viewer.showModal();
      large.parentElement.scrollTo(0, 0);
    });
  }

  return {id: "detail-rx", title: "N001-RX case study", mins: 12, html, mount,
    practiceStep: steps.findIndex(step => step.practice)};
})();
