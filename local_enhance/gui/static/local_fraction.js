/* Percentage inputs and discrete recipes for the local diamond loading. */
const LocalFraction = (() => {
  const format = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  const formatSmall = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 3 });
  const lastComposite = 1 - Number.EPSILON / 2;
  // Only an exact 100% selects the pure phase. Keep nearby composite levels distinct.
  const same = (a, b) => a === b || (a > 0 && b > 0 && a < 1 && b < 1 && Math.abs(a - b) <= Math.max(a, b) * 1e-12);
  // Shift the decimal representation without rounding an out-of-range entry to the cap.
  function scale(value, power) {
    if (!Number.isFinite(value)) return value;
    const [digits, exponent = "0"] = String(value).split("e");
    return Number(`${digits}e${Number(exponent) + power}`);
  }
  const entry = value => String(scale(value, 2));
  const fraction = value => scale(value, -2);
  const upperPercent = entry(lastComposite);
  const explicit = o => Number.isFinite(o.composite_v_max);
  const fixedPure = o => !explicit(o) && o.v_min === 1 && o.v_max === 1;
  const pure = o => o.allow_pure_diamond ?? (o.v_max === 1);
  const cap = o => o.composite_v_max ?? (o.v_max === 1 ? (fixedPure(o) ? 0 : lastComposite) : o.v_max);

  function snapshot(optimization) {
    // Keep legacy study inputs unchanged until the user explicitly edits the domain.
    return {
      v_min: optimization.v_min ?? 0,
      v_max: optimization.v_max ?? 0.8,
      v_min_mode: optimization.v_min_mode ?? "filled",
      ...(explicit(optimization) ? { composite_v_max: cap(optimization), allow_pure_diamond: pure(optimization) } : {}),
      problem2: { levels: [...optimization.problem2.levels],
        ...(Object.hasOwn(optimization.problem2, "xy_gradient") ? {xy_gradient:optimization.problem2.xy_gradient} : {}) },
    };
  }

  function draft(o) {
    return { min: entry(o.v_min), max: entry(cap(o)), mode: o.v_min_mode, pure: pure(o) };
  }

  function parse({ min, max, mode, pure = false }) {
    const percentage = value => value.trim() === "" ? NaN : Number(value);
    const low = percentage(min), high = percentage(max);
    const invalid = value => !Number.isFinite(value) || value < 0 || value >= 100;
    if (invalid(low) || invalid(high)) {
      return { error: "Enter composite limits from 0% to below 100%. Use the insert option for pure diamond.", minInvalid: invalid(low), maxInvalid: invalid(high) };
    }
    if (low > high) {
      return { error: "The local minimum must be at or below the composite maximum.", minInvalid: true, maxInvalid: true };
    }
    const composite_v_max = fraction(high);
    return { v_min: fraction(low), composite_v_max, allow_pure_diamond: pure,
      v_max: pure ? 1 : composite_v_max, v_min_mode: mode };
  }

  function hint(o) {
    if (!explicit(o) && o.v_max === 1) return "Legacy range. Composite recipes can approach 100%. Exactly 100% is pure diamond.";
    if (cap(o) === 0) return pure(o) ? "Only pure copper (0%) and pure diamond inserts (100%) are available." : "Only pure copper (0%) is available.";
    return pure(o)
      ? `Composite up to ${percent(cap(o))}, or a 100% insert. No grades in between.`
      : "";
  }

  function allowed(value, o) {
    if (!Number.isFinite(value) || value < 0) return false;
    if (value === 1) return pure(o);
    if (value === 0 && o.v_min_mode === "filled") return true;
    return value >= (o.v_min ?? 0) && value <= cap(o);
  }

  function readLevels(text, o, { optional = false } = {}) {
    if (optional && text.trim() === "") return { levels: null };
    const { v_min: min, v_max: max, v_min_mode: mode } = o;
    const values = text.trim().split(/[,\s]+/).filter(Boolean).map(Number);
    if (!values.length || values.some(value => !Number.isFinite(value))) {
      return { error: "Enter a list of percentages, for example 0, 40, 80." };
    }
    if (values.some(value => value < 0 || value > 100)) return { error: "Enter levels from 0 to 100%." };
    const levels = values.map(fraction);
    if (levels.some((value, index) => index > 0 && value <= levels[index - 1])) {
      return { error: "List the levels from lowest to highest, once each." };
    }
    if (levels.includes(1) && !pure(o)) return { error: "Enable pure diamond inserts in Optimiser before adding 100%." };
    if (!optional && levels.length === 1 && levels[0] === 1 && explicit(o) && pure(o)) return { levels };
    if (!optional && levels[0] !== min && !(mode === "filled" && levels[0] === 0)) {
      return { error: mode === "filled" ? "Start the levels at 0 or the local minimum." : "Start the levels at the local minimum." };
    }
    if (levels.some(value => !allowed(value, o))) {
      return { error: `Keep all levels within the local range (${describe(o)}).` };
    }
    if (!optional && !explicit(o) && levels.at(-1) !== max) return { error: `End the levels at the local maximum (${percent(max)}).` };
    return { levels };
  }

  function porosityReference(cfg) {
    return cfg.materials?.porosity_reference_fraction ?? (explicit(cfg.optimization) ? 0.8 : cfg.optimization.v_max || 0.8);
  }

  function applyDomain(cfg, bounds) {
    // A domain edit must not change the legacy material's porosity calibration.
    cfg.materials ??= {};
    cfg.materials.porosity_reference_fraction ??= porosityReference(cfg);
    Object.assign(cfg.optimization, bounds);
  }

  function defaultLevels(o) {
    if (fixedPure(o)) return o.v_min_mode === "filled" ? [0, 1] : [1];
    const lo = o.v_min ?? 0, hi = explicit(o) ? cap(o) : o.v_max;
    return [...new Set([...(o.v_min_mode === "all" ? [] : [0]), lo, (lo + hi) / 2, hi, ...(pure(o) ? [1] : [])])];
  }

  function adjustLevels(source, o) {
    const { v_min: min, v_min_mode: mode } = o;
    const original = source.problem2.levels;
    const priorCap = cap(source), max = cap(o);
    const interior = original.filter(value => value !== 0 && value !== 1 && !same(value, source.v_min) && !same(value, priorCap));
    if (fixedPure(o)) return { levels: defaultLevels(o), removed: interior };
    if (pure(o) && original.length === 1 && original[0] === 1) return { levels: [1], removed: [] };
    const zero = mode === "filled" && (source.v_min_mode === "all" || original[0] === 0);
    const includeMin = !zero || original.some(value => same(value, source.v_min) || same(value, min));
    const legacyCapChanged = !explicit(source) && source.v_max === 1 && max < lastComposite;
    const includeCap = !pure(o) || legacyCapChanged || original.some(value => same(value, priorCap) || same(value, max));
    const kept = interior.filter(value => value > min && value < max && !same(value, min) && !same(value, max));
    const removed = interior.filter(value => (value < min && !same(value, min)) || (value > max && !same(value, max)));
    const levels = [...new Set([...(zero ? [0] : []), ...(includeMin ? [min] : []), ...kept,
      ...(includeCap ? [max] : []), ...(pure(o) ? [1] : [])])];
    return { levels, removed };
  }

  function percent(value) {
    if (!Number.isFinite(value)) return "—";
    const share = 100 * value;
    if (value < 1 && share >= 99.995) return share > 99.999999 ? "<100%" : `${entry(value)}%`;
    return `${(share > 0 && share < 0.01 ? formatSmall : format).format(share)}%`;
  }

  const scopes = { all: "All eligible cells", filled: "Diamond-filled cells (0% allowed)" };
  function describe(o, levels) {
    const min = o.v_min ?? o.allowed_min, max = o.v_max ?? o.allowed_max;
    if (!Number.isFinite(min) || !Number.isFinite(max)) return "—";
    if (levels?.length === 1 && levels[0] === 1) return "100%";
    const zero = (o.v_min_mode ?? o.min_mode) === "filled" && min > 0 && (!Array.isArray(levels) || levels.includes(0));
    const top = o.composite_v_max ?? max, insert = o.allow_pure_diamond && top < 1;
    const interval = min === top ? percent(top) : `${percent(min)}–${percent(top)}`;
    return [zero && "0%", min <= top && interval, insert && "100%"].filter(Boolean).join(" or ");
  }

  const levelsEntry = levels => levels.map(entry).join(", ");
  return { upperPercent, hint, snapshot, draft, parse, readLevels, defaultLevels, adjustLevels, allowed, porosityReference, applyDomain,
    entry, fraction, levelsEntry, percent, describe, scopes, fixedPure, cap, pure };
})();
