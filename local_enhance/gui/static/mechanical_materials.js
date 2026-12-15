/* Presentation only. Material changes are committed in the thermal study editor. */
const MechanicalMaterials = (() => {
  const columns = {fraction: "Fraction", K: "T (K)", E_GPa: "E (GPa)", nu: "ν", cte_ppm: "α (ppm/K)"};

  function table(rows, esc) {
    const headers = Object.values(columns).map(c => `<th scope="col">${c}</th>`).join("");
    return `<div class="property-scroll"><table class="property-table" aria-label="Elastic and thermal properties">
      <thead><tr>${headers}<th scope="col" aria-label="Remove"></th></tr></thead>
      <tbody>${rows.map((row, i) => `<tr>${Object.entries(columns).map(([key,label]) =>
        `<td><input class="input" aria-label="${label} · Row ${i+1}" type="number" step="any" value="${esc(row[key] ?? "")}" id="tm-${key}${i}"></td>`).join("")}
        <td><button id="tm-remove${i}" class="act" aria-label="Remove property row ${i+1}">−</button></td></tr>`).join("")}</tbody>
      </table></div>`;
  }

  function source({ inStudy, cards, select, button, selected, mode }) {
    const options = Object.fromEntries(Object.entries(cards).map(([id, c]) => [id, c.name + " · " + id.slice(0,8)]));
    const library = `<div id="tm-from-library" class="bar material-picker"${mode === "library" ? "" : " hidden"}>
      ${select("Mechanical card", "card", {"": "Choose revision", ...options}, selected)}
      ${button("apply-card", inStudy ? "Assign" : "Edit copy")}</div>`;
    if (!inStudy) return library;
    return `<div class="material-modes" role="group" aria-label="Material source">
      ${["STEP", "Library", "Custom"].map(name =>
        `<button type="button" data-source="${name.toLowerCase()}" aria-pressed="${name.toLowerCase() === mode}">${name}</button>`).join("")}
      </div>${library}
      <div id="tm-from-step"${mode === "step" ? "" : " hidden"}>${button("step-card", "Use saved STEP properties")}</div>`;
  }
  return {columns, table, source};
})();
