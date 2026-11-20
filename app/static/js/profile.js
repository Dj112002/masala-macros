// Profile page: step-by-step wizard (first visit / edit) and saved-profile view.

const STEPS = ["About you", "Your body", "Health", "Allergies & diet", "Goals", "Review"];
const OTHER_MAX = 200;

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
    mode: "loading", // "loading" | "wizard" | "view"
    step: 1,
    form: emptyForm(),
    errors: {},
    result: null, // full calculation shown on the Review step / view
    preview: null, // live BMI/BMR preview on step 2
    busy: false,
    apiError: "",
    flash: "",
    hasSaved: false,
    storageOk: true,
    options: {},
    _previewTimer: null,

    init() {
      this.options = JSON.parse(this.$root.dataset.options || "{}");
      this.storageOk = NG.store.available();
      const saved = NG.store.load();
      if (saved) {
        this.hasSaved = true;
        this.form = { ...emptyForm(), ...saved };
        this.result = saved.computed || null;
        this.mode = "view";
        // Refresh numbers silently in case formulas/defaults changed since saving.
        NG.refreshComputed(saved)
          .then((p) => (this.result = p.computed))
          .catch(() => {});
      } else {
        this.mode = "wizard";
      }
      // Live preview while the user fills in step 2.
      this.$watch("form", () => {
        if (this.mode === "wizard" && this.step === 2) this.schedulePreview();
      });
    },

    // ---- Navigation ---------------------------------------------------------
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

    // ---- Validation (mirrors the server rules for instant feedback) ---------
    validateStep(n) {
      const f = this.form;
      const e = {};
      if (n === 1) {
        if ((f.name || "").length > 50) e.name = "Please keep the name under 50 characters.";
        if (!Number.isInteger(f.age)) e.age = "Please enter your age in whole years.";
        else if (f.age < 1 || f.age > 120) e.age = "Age must be between 1 and 120.";
      }
      if (n === 2) {
        if (!f.sex) e.sex = "Please choose one option.";
        if (!isNum(f.height_cm) || f.height_cm < 50 || f.height_cm > 250)
          e.height_cm = "Height must be between 50 and 250 cm.";
        if (!isNum(f.weight_kg) || f.weight_kg < 2 || f.weight_kg > 400)
          e.weight_kg = "Weight must be between 2 and 400 kg.";
        if (!f.activity_level) e.activity_level = "Please choose your activity level.";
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

    // ---- Server calls -------------------------------------------------------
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

    // ---- Save / edit / delete -----------------------------------------------
    save() {
      const profile = {
        ...this.form,
        name: (this.form.name || "").trim(),
        schema_version: NG.PROFILE_SCHEMA_VERSION,
        computed: this.result,
        updated_at: new Date().toISOString(),
      };
      NG.store.save(profile);
      if (this.hasSaved) {
        this.mode = "view";
        this.flash = "Profile updated.";
      } else {
        window.location.href = this.$root.dataset.afterSave || "/analyze";
      }
    },

    edit() {
      this.flash = "";
      this.errors = {};
      this.mode = "wizard";
      this.goTo(1);
    },

    cancelEdit() {
      const saved = NG.store.load();
      this.form = { ...emptyForm(), ...saved };
      this.result = saved?.computed || this.result;
      this.errors = {};
      this.mode = "view";
    },

    remove() {
      if (!window.confirm("Delete your profile from this browser? This can't be undone.")) return;
      NG.store.clear();
      this.form = emptyForm();
      this.result = null;
      this.preview = null;
      this.hasSaved = false;
      this.flash = "Your profile was deleted from this browser.";
      this.mode = "wizard";
      this.goTo(1);
    },

    // ---- Display helpers ----------------------------------------------------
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
