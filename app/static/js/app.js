// Nutrition Guide: shared browser helpers + Alpine.js components used on every page.
// Loaded before Alpine (both `defer`), so the `alpine:init` listener is in place in time.

window.NG = window.NG || {};

// ---------------------------------------------------------------------------
// Profile storage (localStorage)
//
// Stored under one key as:
//   { schema_version: 2, active_id: "p_…", profiles: [ {id, name, age, …, computed}, … ] }
//
// Profiles never leave this browser, except the calculation fields sent to
// /api/profile/compute (never the nickname).
// ---------------------------------------------------------------------------
NG.STORE_KEY = "ng_profiles";
NG.LEGACY_KEY = "ng_profile"; // v1: a single profile object (milestone 2)
NG.SCHEMA_VERSION = 2;
NG.MAX_PROFILES = 10;
NG.ACTIVE_CHANGED = "ng:active-profile-changed"; // window event when the active person changes

NG.newId = () =>
  "p_" + (window.crypto?.randomUUID?.() || Date.now().toString(36) + Math.random().toString(36).slice(2));

NG.store = (() => {
  let memoryFallback = null; // used if the browser blocks localStorage (e.g. strict private mode)
  const empty = () => ({ schema_version: NG.SCHEMA_VERSION, active_id: null, profiles: [] });

  const readRaw = (key) => {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  };

  const write = (state) => {
    const raw = JSON.stringify(state);
    try {
      localStorage.setItem(NG.STORE_KEY, raw);
    } catch {
      memoryFallback = raw;
    }
  };

  // Migration: v1 single profile  ->  v2 list with one person.
  // Example: {name: "", age: 30, …}  ->  {active_id: "p_1", profiles: [{id: "p_1", name: "Me", age: 30, …}]}
  const migrateLegacy = () => {
    const raw = readRaw(NG.LEGACY_KEY);
    if (!raw) return null;
    let old = null;
    try {
      old = JSON.parse(raw);
    } catch {
      /* corrupted: drop it */
    }
    const state = empty();
    if (old && old.schema_version === 1) {
      const id = NG.newId();
      const { schema_version, ...fields } = old;
      state.profiles.push({ ...fields, id, name: (old.name || "").trim() || "Me" });
      state.active_id = id;
    }
    write(state);
    try {
      localStorage.removeItem(NG.LEGACY_KEY);
    } catch {
      /* ignore */
    }
    return state;
  };

  const read = () => {
    const raw = readRaw(NG.STORE_KEY) ?? memoryFallback;
    if (!raw) return migrateLegacy() || empty();
    try {
      const state = JSON.parse(raw);
      if (state?.schema_version !== NG.SCHEMA_VERSION || !Array.isArray(state.profiles)) return empty();
      // Repair: active must point at an existing profile.
      if (!state.profiles.some((p) => p.id === state.active_id)) state.active_id = state.profiles[0]?.id ?? null;
      return state;
    } catch {
      return empty(); // corrupted data: start fresh
    }
  };

  const announce = (id) => window.dispatchEvent(new CustomEvent(NG.ACTIVE_CHANGED, { detail: { id } }));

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
    all() {
      return read().profiles;
    },
    get(id) {
      return read().profiles.find((p) => p.id === id) || null;
    },
    active() {
      const s = read();
      return s.profiles.find((p) => p.id === s.active_id) || null;
    },
    setActive(id) {
      const s = read();
      if (!s.profiles.some((p) => p.id === id) || s.active_id === id) return;
      s.active_id = id;
      write(s);
      announce(id);
    },
    // Insert or update. New profiles get an id and become active.
    upsert(profile) {
      const s = read();
      const now = new Date().toISOString();
      const i = s.profiles.findIndex((p) => p.id === profile.id);
      if (i >= 0) {
        s.profiles[i] = { ...s.profiles[i], ...profile, updated_at: now };
        write(s);
        return s.profiles[i];
      }
      if (profile.id) return null; // was deleted meanwhile: don't resurrect it
      const created = { ...profile, id: NG.newId(), created_at: now, updated_at: now };
      s.profiles.push(created);
      s.active_id = created.id;
      write(s);
      announce(created.id);
      return created;
    },
    remove(id) {
      const s = read();
      s.profiles = s.profiles.filter((p) => p.id !== id);
      if (s.active_id === id) {
        s.active_id = s.profiles[0]?.id ?? null;
        announce(s.active_id);
      }
      write(s);
    },
    // Is this nickname already used by ANOTHER profile? (case-insensitive)
    nameTaken(name, exceptId = null) {
      const n = (name || "").trim().toLowerCase();
      return read().profiles.some((p) => p.id !== exceptId && (p.name || "").trim().toLowerCase() === n);
    },
  };
})();

// ---------------------------------------------------------------------------
// API helpers: POST JSON or a form (file upload). On failure they throw a friendly
// Error with .status, .code (e.g. "not_food") and .fields (per-field messages).
// ---------------------------------------------------------------------------
NG.postJSON = (path, body, opts = {}) =>
  NG._post(path, { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, opts);

// `formData` is a FormData object, e.g. with an image file. The browser sets the right headers.
NG.postForm = (path, formData, opts = {}) => NG._post(path, { body: formData }, opts);

NG._post = async (path, init, { signal } = {}) => {
  let response;
  try {
    response = await fetch(path, { method: "POST", signal, ...init });
  } catch (err) {
    if (err.name === "AbortError") throw err; // the user cancelled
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
    err.code = data?.error?.code || null;
    throw err;
  }
  return data;
};

// Only the fields the calculator needs. The nickname is deliberately NOT included.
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
  return NG.store.upsert({ id: profile.id, computed });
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

  // "For: Mom ▾" switcher in the header: who are we analyzing meals for?
  window.Alpine.data("profileSwitcher", () => ({
    open: false,
    profiles: [],
    activeId: null,
    max: NG.MAX_PROFILES,

    init() {
      this.reload();
      window.addEventListener(NG.ACTIVE_CHANGED, () => this.reload());
    },
    reload() {
      this.profiles = NG.store.all();
      this.activeId = NG.store.active()?.id ?? null;
    },
    get activeName() {
      return this.profiles.find((p) => p.id === this.activeId)?.name || "";
    },
    choose(id) {
      NG.store.setActive(id);
      this.open = false;
    },
  }));
});
