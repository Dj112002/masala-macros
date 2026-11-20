// Nutrition Guide: shared browser helpers + Alpine.js components used on every page.
// Loaded before Alpine (both `defer`), so the `alpine:init` listener is in place in time.

window.NG = window.NG || {};

// ---------------------------------------------------------------------------
// Profile storage (localStorage). The profile never leaves this browser except
// for the calculation fields sent to /api/profile/compute (never the name).
// ---------------------------------------------------------------------------
NG.PROFILE_KEY = "ng_profile";
NG.PROFILE_SCHEMA_VERSION = 1;

NG.store = (() => {
  let memoryFallback = null; // used if the browser blocks localStorage (e.g. strict private mode)

  return {
    available() {
      try {
        localStorage.setItem("__ng_test", "1");
        localStorage.removeItem("__ng_test");
        return true;
      } catch {
        return false;
      }
    },
    load() {
      try {
        const raw = localStorage.getItem(NG.PROFILE_KEY) ?? memoryFallback;
        const profile = raw ? JSON.parse(raw) : null;
        return profile && profile.schema_version === NG.PROFILE_SCHEMA_VERSION ? profile : null;
      } catch {
        return null; // corrupted data: treat as "no profile"
      }
    },
    save(profile) {
      const raw = JSON.stringify(profile);
      try {
        localStorage.setItem(NG.PROFILE_KEY, raw);
      } catch {
        memoryFallback = raw;
      }
    },
    clear() {
      try {
        localStorage.removeItem(NG.PROFILE_KEY);
      } catch {
        /* ignore */
      }
      memoryFallback = null;
    },
  };
})();

// ---------------------------------------------------------------------------
// API helper: POST JSON, throw a friendly Error (with .fields) on failure.
// ---------------------------------------------------------------------------
NG.postJSON = async (path, body) => {
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw Object.assign(new Error("Can't reach the server. Check your connection and try again."), { fields: {} });
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    /* non-JSON response */
  }
  if (!response.ok) {
    const err = new Error(data?.error?.message || "Something went wrong. Please try again.");
    err.fields = data?.error?.fields || {};
    err.status = response.status;
    throw err;
  }
  return data;
};

// Only the fields the calculator needs. The name is deliberately NOT included.
NG.calcInput = (p) => ({
  age: p.age,
  sex: p.sex,
  height_cm: p.height_cm,
  weight_kg: p.weight_kg,
  activity_level: p.activity_level,
  weight_goal: p.weight_goal,
  extra_goals: p.extra_goals || [],
  conditions: p.conditions || [],
});

// Recalculate targets for a saved profile (e.g. after we change a formula) and re-save it.
NG.refreshComputed = async (profile) => {
  const computed = await NG.postJSON("/api/profile/compute", NG.calcInput(profile));
  const updated = { ...profile, computed };
  NG.store.save(updated);
  return updated;
};

NG.fmt = (n) => (typeof n === "number" ? n.toLocaleString("en-US") : "–");

// ---------------------------------------------------------------------------
// Alpine components shared by all pages
// ---------------------------------------------------------------------------
document.addEventListener("alpine:init", () => {
  // Mobile navigation toggle (header).
  window.Alpine.data("navMenu", () => ({
    open: false,
    toggle() {
      this.open = !this.open;
    },
    close() {
      this.open = false;
    },
  }));
});
