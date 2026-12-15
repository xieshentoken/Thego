/* Shared presentation of the diamond budget in the optimisation and CHT forms. */
const BudgetRange = (() => {
  const numbers = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  const small = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 3 });
  const entry = new Intl.NumberFormat("en-US", { useGrouping: false, maximumSignificantDigits: 12 });
  const cubicMillimetres = { m: 1e9, mm: 1, um: 1e-9 };
  const format = value => value > 0 && value < 0.01 ? small.format(value) : numbers.format(value);

  function selectedVolume(volumes, names) {
    const values = names.map(name => volumes?.[name]);
    return values.length && values.every(Number.isFinite) ? values.reduce((total, value) => total + value, 0) : null;
  }

  function designVolume(blocks, parts, solids) {
    if (parts) {
      const tags = Object.keys(parts).filter(tag => parts[tag].role === "heatsink");
      const volumes = Object.fromEntries((solids ?? []).map(solid => [solid.id, solid.volume_mm3]));
      return selectedVolume(volumes, tags);
    }
    // Lattice blocks are non-overlapping boxes in physical millimetres.
    return blocks?.filter(block => block.zone === "heatsink").reduce((total, block) => {
      const volume = block.max.reduce((product, value, axis) => product * (value - block.min[axis]), 1);
      return total + volume;
    }, 0);
  }

  function percent(volume, reference) {
    return Number.isFinite(volume) && reference > 0 ? 100 * (volume / reference) : null;
  }

  function volumeAtPercent(share, reference) {
    return Number.isFinite(share) && reference > 0 ? (share / 100) * reference : null;
  }

  function describe(volume, reference) {
    if (!Number.isFinite(volume)) return "—";
    const share = percent(volume, reference);
    return `${format(volume)} mm³${share === null ? "" : ` · ${format(share)} vol%`}`;
  }

  // Preserve a legacy full-loading budget before changing the process domain.
  function independentShare(spec, vMax, {reference,eligible}) {
    if (Number.isFinite(spec?.design_percent)) return spec.design_percent;
    if (!Number.isFinite(spec?.fraction_of_max) || !(eligible > 0)) return null;
    const share = percent(spec.fraction_of_max * vMax * eligible, reference);
    return share > 0 && share <= 100 ? share : null;
  }

  function minimumLoading({ eligible, estimated, budget, lowest, vMax, fractionOfMax }) {
    if (!(lowest > 0)) return {};
    const minimum = eligible > 0 ? lowest * eligible : null;
    const below = (value, limit) => value * (1 + 1e-12) < limit;
    const exceedsRatio = Number.isFinite(fractionOfMax) && below(fractionOfMax * vMax, lowest);
    const exceedsVolume = minimum !== null && Number.isFinite(budget) && below(budget, minimum);
    if (!exceedsRatio && !exceedsVolume) return {};
    if (!exceedsRatio && estimated) {
      return { message: `Budget may be below the ${format(minimum)} mm³ estimated minimum for the lowest level.` };
    }
    if (minimum !== null) {
      return { insufficient: true, message: `The lowest level requires ${estimated ? "about " : ""}${format(minimum)} mm³ of diamond. Increase the budget or lower that level.` };
    }
    return { insufficient: true, message: `The lowest level requires ${format((100 * lowest) / vMax)}% of full loading. Increase the budget or lower that level.` };
  }

  function hint({ reference, eligible, vMax, vMin, minMode, budget, estimated = false, savedMesh = false, estimateBudget = false, unresolved = "" }) {
    if (!(reference > 0)) return "Select Design parts with a known solid volume.";
    const details = [`Design parts ${numbers.format(reference)} mm³`];
    if (Number.isFinite(budget)) details.push(`Budget ${estimateBudget ? "≈ " : ""}${format(budget)} mm³`);
    const zoneShare = percent(budget, eligible);
    if (zoneShare !== null) details.push(`${estimated ? "≈ " : ""}${format(zoneShare)} vol% in eligible region`);
    if (eligible === 0) details.push("No eligible mesh cells");
    else if (eligible > 0 && Number.isFinite(vMax)) {
      const capacity = vMax * eligible;
      if (minMode === "all" && vMin > 0) {
        details.push(`${estimated ? "Estimated minimum loading" : "Minimum loading"} ${format(percent(vMin * eligible, reference))} vol%`);
      }
      const label = estimated ? "Estimated capacity" : savedMesh ? "Capacity on last mesh" : "Full-loading capacity";
      details.push(`${label} ${format(percent(capacity, reference))} vol%`);
      if (budget >= capacity * (1 - 1e-9) && budget > 0) details.push(
        estimated ? "Budget may exceed full loading" : "Budget does not constrain loading");
    } else details.push("Capacity available after meshing");
    if (unresolved) details.push(unresolved);
    return details.join(" · ");
  }

  return {
    selectedVolume, designVolume, independentShare, percent, volumeAtPercent, describe, hint, minimumLoading,
    entry: share => Number.isFinite(share) ? entry.format(share) : "",
    mm3PerUnit: unit => cubicMillimetres[unit] ?? 1,
  };
})();
