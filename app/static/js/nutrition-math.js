// Portion math + number formatting for the results screen (NG.math).
//
// This is the browser twin of app/services/nutrition/math.py. Keep the two in step:
// the server computes the first totals, and the browser recomputes them instantly
// whenever the user edits a portion, so both must give the same answer.
//
// Every nutrient value is an object {value, min, max}:
//   - exact value:        {value: 130, min: 130, max: 130}
//   - sources disagreed:  {value: 250, min: 220, max: 280}  (value = midpoint, used for "% of daily")
// All nutrient values from the server are PER 100 g of food.

window.NG = window.NG || {};

NG.math = (() => {
  // Same keys and order as NUTRIENT_KEYS in app/schemas/nutrition.py (a test checks they match).
  // The unit is part of the key name: "_g" = grams, "_mg" = milligrams, "kcal" = kilocalories.
  const KEYS = [
    "kcal", "protein_g", "carbs_g", "fat_g",
    "fiber_g", "sugar_g", "sat_fat_g", "sodium_mg",
    "calcium_mg", "iron_mg", "potassium_mg", "vitamin_c_mg",
  ];

  // Which daily target belongs to which nutrient (the profile calls calories "calories").
  // Mirrors pct_of_daily on the server: calories->kcal, protein_g, carbs_g, fat_g, fiber_g, sodium_mg.
  const TARGET_FOR = {
    kcal: "calories", protein_g: "protein_g", carbs_g: "carbs_g",
    fat_g: "fat_g", fiber_g: "fiber_g", sodium_mg: "sodium_mg",
  };

  // Round to 3 decimals, like Python's round(x, 3). Example: round3(2.69 * 1.8) -> 4.842
  const round3 = (x) => Math.round(x * 1000) / 1000;

  // Nutrients for a portion of `grams`.
  // Example: rice per 100 g = 130 kcal; 180 g -> 130 × 180 / 100 = 234 kcal.
  // Ranges scale the same way: {value 250, min 220, max 280} for 200 g -> {500, 440, 560}.
  function scale(per100, grams) {
    const f = Math.max(Number(grams) || 0, 0) / 100;
    const out = {};
    for (const [key, v] of Object.entries(per100 || {})) {
      out[key] = { value: round3(v.value * f), min: round3(v.min * f), max: round3(v.max * f) };
    }
    return out;
  }

  // Sum several portions (each the output of scale()).
  // A nutrient is in the total only if EVERY portion has it. Otherwise the total would
  // quietly undercount. Example: rice has fiber, but the web value for dal has none ->
  // the meal total has NO fiber_g, instead of showing only the rice's fiber.
  function addUp(portions) {
    if (!portions.length) return {};
    const totals = {};
    for (const key of KEYS) {
      if (!portions.every((p) => key in p)) continue;
      const sum = (field) => round3(portions.reduce((acc, p) => acc + p[key][field], 0));
      totals[key] = { value: sum("value"), min: sum("min"), max: sum("max") };
    }
    return totals;
  }

  // "% of daily needs", using the middle value. Example: 520 kcal of a 2,000 kcal target -> 26.
  // Returns e.g. {kcal: 26, protein_g: 31.4}. Nutrients without a target (or missing) are left out.
  function pctOfDaily(totals, targets) {
    const pct = {};
    if (!targets) return pct;
    for (const [key, targetKey] of Object.entries(TARGET_FOR)) {
      const target = targets[targetKey];
      if (totals[key] && typeof target === "number" && target > 0) {
        pct[key] = Math.round((totals[key].value / target) * 1000) / 10; // 1 decimal, e.g. 16.3
      }
    }
    return pct;
  }

  // ---- Formatting -----------------------------------------------------------

  function unitOf(key) {
    if (key === "kcal") return "kcal";
    return key.endsWith("_mg") ? "mg" : "g";
  }

  // Sensible rounding per unit:
  //   kcal -> whole numbers (523.4 -> "523")
  //   g    -> one decimal under 10 g (8.64 -> "8.6"), whole numbers from 10 g (33.3 -> "33")
  //   mg   -> whole numbers (412.7 -> "413")
  function fmtNumber(n, key) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "–";
    const decimals = unitOf(key) === "g" && Math.abs(n) < 10 ? 1 : 0;
    return n.toLocaleString("en-US", { maximumFractionDigits: decimals, minimumFractionDigits: 0 });
  }

  // One nutrient with its unit. A range is shown when min and max still differ AFTER rounding.
  //   {value 520, min 520, max 520} -> "520 kcal"   (or "≈ 520 kcal" with {approx: true})
  //   {value 520, min 480, max 560} -> "480–560 kcal"
  //   missing                       -> "–"
  function fmtNutrient(nv, key, { approx = false } = {}) {
    if (!nv) return "–";
    const unit = unitOf(key);
    const lo = fmtNumber(nv.min, key);
    const hi = fmtNumber(nv.max, key);
    if (lo !== hi) return `${lo}–${hi} ${unit}`;
    return `${approx ? "≈ " : ""}${fmtNumber(nv.value, key)} ${unit}`;
  }

  // 16.3 -> "16%", 0.3 -> "<1%", undefined -> "".
  function fmtPct(p) {
    if (typeof p !== "number" || !Number.isFinite(p)) return "";
    if (p > 0 && p < 0.5) return "<1%";
    return `${Math.round(p)}%`;
  }

  // Does this per-100 g nutrition contain any range? (sources disagreed on some nutrient)
  function hasRange(per100) {
    return Object.values(per100 || {}).some((v) => v.max - v.min > 1e-9);
  }

  return { KEYS, scale, addUp, pctOfDaily, unitOf, fmtNumber, fmtNutrient, fmtPct, hasRange };
})();
