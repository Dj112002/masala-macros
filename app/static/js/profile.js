// Profiles page: list of people, add/edit wizard, and per-person details view.

const STEPS = ["About", "Body", "Health", "Allergies & diet", "Goals", "Review"];
const OTHER_MAX = 200;
const NAME_MAX = 30;

// Every field a profile stores (besides id / computed / timestamps).
const emptyForm = () => ({
  name: "",
  age: "",
  sex: "",
  height_cm: "",
  weight_kg: "",
  activity_level: "",
  conditions: [],
  conditions_other: "",
  allergies: [],
  diets: [],
  allergies_other: "",
  weight_goal: "maintain_weight",
  extra_goals: [],
  goals_other: "",
});

const pickFormFields = (obj) => {
  const out = emptyForm();
  for (const key of Object.keys(out)) if (obj[key] !== undefined) out[key] = obj[key];
  return out;
};

// Which step each server-side field error belongs to (so we can jump back to it).
const FIELD_STEP = {
  name: 1, age: 1,
  sex: 2, height_cm: 2, weight_kg: 2, activity_level: 2,
  conditions: 3, conditions_other: 3,
  allergies: 4, diets: 4, allergies_other: 4,
  weight_goal: 5, extra_goals: 5, goals_other: 5,
};

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

document.addEventListener("alpine:init", () => {
  window.Alpine.data("profilePage", () => ({
    steps: STEPS,
    mode: "loading", // "loading" | "list" | "view" | "wizard"
    step: 1,
    profiles: [],
    activeId: null,
    editingId: null, // null = adding a new person
    form: emptyForm(),
    errors: {},
    result: null, // full calculation shown on Review / details
    preview: null, // live BMI/BMR preview on step 2
    busy: false,
    apiError: "",
    flash: "",
    storageOk: true,
    max: NG.MAX_PROFILES,
    options: {},
    _previewTimer: null,

    init() {
      this.options = JSON.parse(this.$root.dataset.options || "{}");
      this.storageOk = NG.store.available();
      this.reload();

      const wantsNew = new URLSearchParams(window.location.search).has("new");
      if (wantsNew) window.history.replaceState(null, "", window.location.pathname);

      if (this.profiles.length === 0 || (wantsNew && this.profiles.length < this.max)) {
        this.startNew();
      } else {
        this.mode = "list";
      }

      // Refresh everyone's numbers silently in case formulas changed since saving.
      Promise.allSettled(this.profiles.map((p) => NG.refreshComputed(p))).then(() => this.reload());

      window.addEventListener(NG.ACTIVE_CHANGED, () => this.reload());
      this.$watch("form", () => {
        if (this.mode === "wizard" && this.step === 2) this.schedulePreview();
      });
    },

    reload() {
      this.profiles = NG.store.all();
      this.activeId = NG.store.active()?.id ?? null;
    },

    // ---- Modes ----------------------------------------------------------------
    get isFirstProfile() {
      return this.profiles.length === 0;
    },

    startNew() {
      this.editingId = null;
      this.form = emptyForm();
      if (this.isFirstProfile) this.form.name = "Me";
      this.result = null;
      this.preview = null;
      this.errors = {};
      this.apiError = "";
      this.mode = "wizard";
      this.goTo(1);
    },

    edit(id) {
      const p = NG.store.get(id);
      if (!p) return;
      this.editingId = id;
      this.form = pickFormFields(p);
      this.result = p.computed || null;
      this.errors = {};
      this.flash = "";
      this.mode = "wizard";
      this.goTo(1);
    },

    view(id) {
      const p = NG.store.get(id);
      if (!p) return;
      this.editingId = id;
      this.form = pickFormFields(p);
      this.result = p.computed || null;
      this.mode = "view";
      this.$nextTick(() => this.$root.scrollIntoView({ behavior: "smooth", block: "start" }));
    },

    backToList() {
      this.reload();
      this.editingId = null;
      this.errors = {};
      this.apiError = "";
      this.mode = this.profiles.length ? "list" : "wizard";
    },

    use(id) {
      NG.store.setActive(id);
      this.reload();
      this.flash = `Now analyzing meals for ${NG.store.get(id)?.name}.`;
    },

    // ---- Wizard navigation ----------------------------------------------------
    get progressPct() {
      return Math.round((this.step / this.steps.length) * 100);
    },

    async next() {
      this.apiError = "";
      if (!this.validateStep(this.step)) return;
      if (this.step === 5) {
        const ok = await this.calculate();
        if (!ok) return;
      }
      this.goTo(this.step + 1);
    },

    back() {
      this.apiError = "";
      this.goTo(this.step - 1);
    },

    goTo(n) {
      this.step = Math.min(Math.max(n, 1), this.steps.length);
      this.$nextTick(() => {
        this.$refs["step" + this.step]?.focus();
        this.$root.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    },

    // ---- Validation (mirrors the server rules for instant feedback) -----------
    validateStep(n) {
      const f = this.form;
      const e = {};
      if (n === 1) {
        const name = (f.name || "").trim();
        if (!name) e.name = "Please enter a nickname, e.g. Me, Mom or Ali.";
        else if (name.length > NAME_MAX) e.name = `Please keep the nickname under ${NAME_MAX} characters.`;
        else if (NG.store.nameTaken(name, this.editingId)) e.name = `There's already a profile called "${name}".`;
        if (!Number.isInteger(f.age)) e.age = "Please enter the age in whole years.";
        else if (f.age < 1 || f.age > 120) e.age = "Age must be between 1 and 120.";
      }
      if (n === 2) {
        if (!f.sex) e.sex = "Please choose one option.";
        if (!isNum(f.height_cm) || f.height_cm < 50 || f.height_cm > 250)
          e.height_cm = "Height must be between 50 and 250 cm.";
        if (!isNum(f.weight_kg) || f.weight_kg < 2 || f.weight_kg > 400)
          e.weight_kg = "Weight must be between 2 and 400 kg.";
        if (!f.activity_level) e.activity_level = "Please choose an activity level.";
      }
      if (n === 3 && f.conditions_other.length > OTHER_MAX) e.conditions_other = `Max ${OTHER_MAX} characters.`;
      if (n === 4 && f.allergies_other.length > OTHER_MAX) e.allergies_other = `Max ${OTHER_MAX} characters.`;
      if (n === 5) {
        if (!f.weight_goal) e.weight_goal = "Please choose a weight goal.";
        if (f.goals_other.length > OTHER_MAX) e.goals_other = `Max ${OTHER_MAX} characters.`;
      }
      this.errors = e;
      return Object.keys(e).length === 0;
    },

    // ---- Server calls ---------------------------------------------------------
    schedulePreview() {
      clearTimeout(this._previewTimer);
      const f = this.form;
      const ready =
        Number.isInteger(f.age) && f.sex && isNum(f.height_cm) && f.height_cm >= 50 && f.height_cm <= 250 &&
        isNum(f.weight_kg) && f.weight_kg >= 2 && f.weight_kg <= 400 && f.activity_level;
      if (!ready) {
        this.preview = null;
        return;
      }
      this._previewTimer = setTimeout(async () => {
        try {
          this.preview = await NG.postJSON("/api/profile/compute", NG.calcInput(this.form));
        } catch {
          this.preview = null;
        }
      }, 400);
    },

    async calculate() {
      this.busy = true;
      try {
        this.result = await NG.postJSON("/api/profile/compute", NG.calcInput(this.form));
        return true;
      } catch (err) {
        this.apiError = err.message;
        if (err.fields && Object.keys(err.fields).length) {
          this.errors = err.fields;
          const firstStep = Math.min(...Object.keys(err.fields).map((k) => FIELD_STEP[k] || 1));
          this.goTo(firstStep);
        }
        return false;
      } finally {
        this.busy = false;
      }
    },

    // ---- Save / delete --------------------------------------------------------
    save() {
      const data = { ...pickFormFields(this.form), computed: this.result };
      data.name = data.name.trim();
      if (this.editingId) {
        NG.store.upsert({ ...data, id: this.editingId });
        this.backToList();
        this.flash = `Saved changes to ${data.name}.`;
      } else {
        NG.store.upsert(data); // new profiles become the active one
        window.location.href = this.$root.dataset.afterSave || "/analyze";
      }
    },

    remove(id) {
      const p = NG.store.get(id);
      if (!p) return;
      if (!window.confirm(`Delete ${p.name}'s profile from this browser? This can't be undone.`)) return;
      NG.store.remove(id);
      this.backToList();
      this.flash = `${p.name}'s profile was deleted.`;
      if (!this.profiles.length) this.startNew();
    },

    // ---- Display helpers ------------------------------------------------------
    fmt: NG.fmt,

    label(group, id) {
      return (this.options[group] || []).find((o) => o.id === id)?.label || id;
    },

    labels(group, ids, other = "") {
      const parts = (ids || []).map((id) => this.label(group, id));
      if (other && other.trim()) parts.push(other.trim());
      return parts.length ? parts.join(", ") : "None";
    },
  }));
});
