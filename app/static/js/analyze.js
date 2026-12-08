// Analyze page: pick a meal photo -> preview (+ optional note) -> analyzing -> results.
//
// The results screen is editable, and everything recalculates instantly in the browser:
//   - portions: [−]/[+] buttons, typing grams, or "I ate ¼ · ½ · ¾ · All"
//   - items: rename (new nutrition lookup), add, remove, include a "maybe" item
//   - totals and "% of daily needs" use NG.math (nutrition-math.js), no server call needed
// Two things also happen in the background after edits:
//   - the advice line refreshes ~1.5 s after the last edit (POST /api/advice), see scheduleAdvice()
//   - every edit is recorded and sent in small batches to POST /api/feedback, see recordEvent()

const PROGRESS_MESSAGES = [
  [0, "Looking at your photo…"],
  [2000, "Identifying the foods…"],
  [5000, "Looking up nutrition…"],
  [10000, "Personalizing…"],
  [20000, "Still working, thanks for waiting…"],
];

// ---- Tunable numbers (one place, so they're easy to find) ---------------------
const ADVICE_DELAY_MS = 1500; // refresh the advice this long after the LAST edit (debounce)
const ADVICE_MAX_REFRESHES = 10; // per analysis, to keep AI costs in check
const ADVICE_MIN_CHANGE = 0.05; // 5%: smaller changes in calories/macros don't refresh the advice
const FEEDBACK_DELAY_MS = 4000; // send recorded edits after 4 s without new edits
const FEEDBACK_MAX_EVENTS = 50; // the server accepts at most 50 events per request
const STEP_FRACTION = 0.1; // [−]/[+] change a portion by 10% of the AI's original estimate
const MIN_GRAMS = 5; // [−] never goes below this
const MAX_GRAMS = 5000;
const NAME_MAX = 80; // same limit as /api/lookup

// The macros shown as tiles, and the extra nutrients under "More nutrients".
const MACRO_KEYS = ["kcal", "protein_g", "carbs_g", "fat_g"];
const MORE_NUTRIENT_KEYS = ["sugar_g", "sat_fat_g", "sodium_mg", "calcium_mg", "iron_mg", "potassium_mg", "vitamin_c_mg"];

// The profile fields the server needs to personalize the result. The nickname is NEVER sent.
// Example: {name: "Mom", age: 62, …, computed: {…}} -> {age: 62, sex: "female", …} (no name, no computed)
function profilePayload(p) {
  return {
    age: p.age,
    sex: p.sex,
    height_cm: p.height_cm,
    weight_kg: p.weight_kg,
    activity_level: p.activity_level,
    weight_goal: p.weight_goal || "maintain_weight",
    extra_goals: p.extra_goals || [],
    conditions: p.conditions || [],
    conditions_other: p.conditions_other || "",
    allergies: p.allergies || [],
    diets: p.diets || [],
    allergies_other: p.allergies_other || "",
    goals_other: p.goals_other || "",
  };
}

// 160 -> "160", 162.5 -> "162.5": grams as text for inputs and feedback events.
const gramsText = (g) => String(Math.round(g * 10) / 10);

// Keep a number between lo and hi. Example: clamp(7000, 1, 5000) -> 5000
const clamp = (n, lo, hi) => Math.min(Math.max(n, lo), hi);

// How much did a total change, as a fraction? relChange(200, 210) -> 0.05 (5%).
// The floor of 1 avoids dividing by ~0: relChange(0, 0.3) -> 0.3 instead of "infinite".
const relChange = (before, after) => Math.abs(after - before) / Math.max(Math.abs(before), 1);

let uidCounter = 0;

// Turn one item from /api/analyze into the editable shape this page works with.
function toEditable(raw, fromMaybe = false) {
  const grams = Number(raw.est_grams) || 100;
  return {
    uid: raw.id || `added${++uidCounter}`,
    name: raw.name,
    estGrams: grams, // the AI's original estimate: [−]/[+] steps and "I ate ½" are based on this
    grams, // current portion
    gramsInput: gramsText(grams), // what's typed in the grams box (may be half-typed, e.g. "1")
    nutrition: raw.nutrition ?? null, // FoodNutrition (per 100 g), or null = "Nutrition not found"
    eaten: fromMaybe ? false : true, // counts toward the totals
    fromMaybe, // the AI thought it might not be part of the meal (e.g. a drink in the background)
    householdUnit: raw.household_unit || "",
    cookingMethod: raw.cooking_method || "",
    looking: false, // a nutrition lookup is running for this item
    error: "",
    editing: false, // rename box open
    draftName: "",
  };
}

document.addEventListener("alpine:init", () => {
  window.Alpine.data("analyzePage", () => ({
    // who
    profile: null,
    ready: false,
    isIPhone: /iPhone|iPod/i.test(navigator.userAgent),
    // stage: "pick" | "preview" | "analyzing" | "result"
    stage: "pick",
    file: null,
    previewUrl: "",
    previewFailed: false, // e.g. HEIC photos can't be previewed in Chrome (still analyzable)
    comment: "",
    dragging: false,
    error: "",
    cameraOpen: false,
    cameraReady: false,
    cameraError: "",
    progressText: "",
    maxMb: 10,
    maxComment: 300,
    labels: {}, // nutrient key -> label, e.g. {"sat_fat_g": "Saturated fat"} (from the server)
    _abort: null,
    _timers: [],
    fmt: NG.fmt,
    fractions: [[0.25, "¼"], [0.5, "½"], [0.75, "¾"], [1, "All"]],
    nameMax: NAME_MAX,
    minGrams: MIN_GRAMS,

    // ---- Result state ----
    result: null, // the raw /api/analyze response
    analyzedFor: "", // nickname of the person this analysis is for (shown on screen only)
    analyzedProfile: null, // their profile at analysis time (advice refreshes use the same person)
    analyzedComment: "", // the note sent with the photo; it's the "question" for advice refreshes
    items: [], // editable items, see toEditable()
    personal: null, // personalization: {advice: {line, answer}, allergen_warnings, diet_warnings}
    itemsOpen: true,
    moreOpen: false,
    addOpen: false,
    newItem: { name: "", grams: "100" },
    addError: "",
    adviceUpdating: false, // show "Updating advice…"
    adviceOutdated: false, // hit the refresh cap: advice may not reflect the latest edits
    adviceRefreshes: 0,
    _seenNames: new Set(), // every item name seen in this analysis (lowercase), see visibleWarnings()
    _lastAdvised: null, // totals the current advice was written for, see adviceNeedsRefresh()
    _adviceTimer: null,
    _adviceAbort: null,
    _lookupAborts: {}, // item uid -> AbortController of its running lookup
    _feedback: [], // edit events waiting to be sent
    _feedbackTimer: null,

    init() {
      this.maxMb = Number(this.$root.dataset.maxMb) || 10;
      this.maxComment = Number(this.$root.dataset.maxComment) || 300;
      try {
        this.labels = JSON.parse(this.$root.dataset.labels || "{}");
      } catch {
        this.labels = {};
      }
      this.load();
      this.ready = true;
      if (this.profile) {
        NG.refreshComputed(this.profile)
          .then((p) => p && (this.profile = p))
          .catch(() => {});
      }
      // Header switcher changed the person: update this page instantly.
      // (A result already on screen stays tied to the person it was analyzed for.)
      window.addEventListener(NG.ACTIVE_CHANGED, () => this.load());
      // Leaving the page (closing the tab, switching apps on iPad): send pending feedback now.
      window.addEventListener("pagehide", () => {
        this.flushFeedback();
        this.closeCamera();
      });
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "hidden") {
          this.flushFeedback();
          this.closeCamera();
        }
      });
    },

    load() {
      this.profile = NG.store.active();
    },

    get isSelf() {
      return (this.profile?.name || "").trim().toLowerCase() === "me";
    },

    // ---- Picking a photo ------------------------------------------------------
    openPicker() {
      this.$refs.fileInput.click();
    },

    async openCamera() {
      this.cameraOpen = true;
      this.cameraReady = false;
      this.cameraError = "";
      if (!navigator.mediaDevices?.getUserMedia) {
        this.cameraError = "Camera access isn't available here. Use Choose a meal photo instead, or open this page over HTTPS.";
        return;
      }

      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: { facingMode: { ideal: "environment" } },
        });
        if (!this.cameraOpen) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        this.cameraReady = true;
        await this.$nextTick();
        const video = this.$refs.cameraPreview;
        if (!video) {
          stream.getTracks().forEach((track) => track.stop());
          this.cameraReady = false;
          return;
        }
        video.srcObject = stream;
        await video.play().catch(() => {});
      } catch (err) {
        this.cameraError = err.name === "NotAllowedError" || err.name === "SecurityError"
          ? "Camera access was blocked. Allow camera access for this site, then try again."
          : err.name === "NotFoundError"
            ? "No camera was found on this device. You can choose a meal photo instead."
            : "Couldn't start the camera. You can choose a meal photo instead.";
      }
    },

    closeCamera() {
      const video = this.$refs.cameraPreview;
      video?.srcObject?.getTracks().forEach((track) => track.stop());
      if (video) video.srcObject = null;
      this.cameraOpen = false;
      this.cameraReady = false;
      this.cameraError = "";
    },

    captureCameraPhoto() {
      const video = this.$refs.cameraPreview;
      if (!video?.videoWidth || !video.videoHeight) {
        this.cameraError = "The camera is still starting. Please wait a moment and try again.";
        return;
      }

      const canvas = document.createElement("canvas");
      const scale = Math.min(1, 2560 / Math.max(video.videoWidth, video.videoHeight));
      canvas.width = Math.round(video.videoWidth * scale);
      canvas.height = Math.round(video.videoHeight * scale);
      const context = canvas.getContext("2d");
      if (!context) {
        this.cameraError = "Couldn't capture the photo. Please try again.";
        return;
      }
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      canvas.toBlob((blob) => {
        if (!blob) {
          this.cameraError = "Couldn't capture the photo. Please try again.";
          return;
        }
        const file = new File([blob], `meal-${Date.now()}.jpg`, { type: "image/jpeg" });
        this.closeCamera();
        this.handleFile(file);
      }, "image/jpeg", 0.92);
    },

    onFileChosen(event) {
      this.handleFile(event.target.files?.[0]);
      event.target.value = ""; // allow choosing the same file again later
    },

    onDrop(event) {
      this.dragging = false;
      this.handleFile(event.dataTransfer?.files?.[0]);
    },

    handleFile(file) {
      this.error = "";
      if (!file) return;
      const isHeic = /\.(heic|heif|avif)$/i.test(file.name);
      if (!file.type.startsWith("image/") && !isHeic) {
        this.error = "That file isn't a photo. Please choose a JPG, PNG, HEIC, WEBP or AVIF image.";
        return;
      }
      if (file.size > this.maxMb * 1024 * 1024) {
        this.error = `That photo is larger than ${this.maxMb} MB. Please choose a smaller one.`;
        return;
      }
      this.clearPreview();
      this.file = file;
      this.previewUrl = URL.createObjectURL(file);
      this.previewFailed = false;
      this.stage = "preview";
    },

    clearPreview() {
      if (this.previewUrl) URL.revokeObjectURL(this.previewUrl);
      this.previewUrl = "";
      this.file = null;
    },

    // ---- Analyzing ------------------------------------------------------------
    async analyze() {
      if (!this.file || this.stage === "analyzing") return;
      this.error = "";
      this.stage = "analyzing";
      this.startProgress();

      // Remember who and what this analysis is for (the active person could change later).
      const person = this.profile;
      const note = this.comment.trim();

      const form = new FormData();
      form.append("image", this.file, this.file.name);
      if (note) form.append("comment", note);
      if (person) form.append("profile", JSON.stringify(profilePayload(person)));
      this._abort = new AbortController();

      try {
        const data = await NG.postForm("/api/analyze", form, { signal: this._abort.signal });
        this.showResult(data, person, note);
        this.stage = "result";
        this.$nextTick(() => this.$refs.resultHeading?.focus());
      } catch (err) {
        if (err.name !== "AbortError") this.error = err.message;
        this.stage = "preview";
      } finally {
        this.stopProgress();
        this._abort = null;
      }
    },

    cancel() {
      this._abort?.abort();
    },

    startProgress() {
      this.stopProgress();
      this._timers = PROGRESS_MESSAGES.map(([ms, text]) => setTimeout(() => (this.progressText = text), ms));
    },

    stopProgress() {
      this._timers.forEach(clearTimeout);
      this._timers = [];
    },

    startOver() {
      this.flushFeedback(); // send the edits from this analysis before we forget it
      this.resetResult();
      this.clearPreview();
      this.comment = "";
      this.error = "";
      this.stage = "pick";
    },

    // ---- Loading / clearing a result -----------------------------------------
    showResult(data, person, note) {
      this.resetResult();
      this.result = data;
      this.analyzedFor = person?.name || "";
      this.analyzedProfile = person;
      this.analyzedComment = note;
      this.items = (data.items || []).map((raw) => toEditable(raw, raw.likely_eaten === false));
      this.items.forEach((i) => this._seenNames.add(i.name.toLowerCase()));
      this.personal = data.personalization || null;
      this._lastAdvised = this.adviceSnapshot(); // the server's advice was written for these totals
    },

    resetResult() {
      clearTimeout(this._adviceTimer);
      clearTimeout(this._feedbackTimer);
      this._adviceAbort?.abort();
      Object.values(this._lookupAborts).forEach((c) => c.abort());
      Object.assign(this, {
        result: null, items: [], personal: null, analyzedFor: "", analyzedProfile: null, analyzedComment: "",
        itemsOpen: true, moreOpen: false, addOpen: false, newItem: { name: "", grams: "100" }, addError: "",
        adviceUpdating: false, adviceOutdated: false, adviceRefreshes: 0,
        _seenNames: new Set(), _lastAdvised: null, _adviceTimer: null, _adviceAbort: null,
        _lookupAborts: {}, _feedback: [], _feedbackTimer: null,
      });
    },

    // ---- Derived numbers (recomputed automatically whenever an item changes) ---
    get eatenItems() {
      return this.items.filter((i) => i.eaten);
    },

    get maybeItems() {
      return this.items.filter((i) => !i.eaten);
    },

    // Eaten items we have nutrition for: only these are in the totals.
    get countedItems() {
      return this.eatenItems.filter((i) => i.nutrition);
    },

    // Eaten items without nutrition ("Nutrition not found"), shown as a note under the total.
    get missingCount() {
      return this.eatenItems.filter((i) => !i.nutrition && !i.looking).length;
    },

    // Meal totals, e.g. {kcal: {value: 520, min: 480, max: 560}, protein_g: {…}, …}
    get totals() {
      return NG.math.addUp(this.countedItems.map((i) => this.portion(i)));
    },

    // The daily targets of the person this result is for (the server's numbers win).
    get targets() {
      return this.result?.targets || this.analyzedProfile?.computed?.targets || null;
    },

    // % of daily needs, e.g. {kcal: 26, protein_g: 31.4, …}
    get pct() {
      return NG.math.pctOfDaily(this.totals, this.targets);
    },

    get analyzedSelf() {
      return this.analyzedFor.trim().toLowerCase() === "me";
    },

    // "your" or "Mom's", for sentences like "26% of Mom's daily calories".
    get whose() {
      return this.analyzedSelf || !this.analyzedFor ? "your" : `${this.analyzedFor}'s`;
    },

    // The "Daily targets" card: the active person before analyzing, the analyzed person on the result.
    get shownTargets() {
      return this.stage === "result" ? this.targets : this.profile?.computed?.targets;
    },

    get targetsHeading() {
      if (this.stage === "result") return this.whose === "your" ? "Your daily targets" : `${this.whose} daily targets`;
      if (!this.profile) return "Daily targets";
      return this.isSelf ? "Your daily targets" : `${this.profile?.name}'s daily targets`;
    },

    // Extra nutrients we have for EVERY counted item (addUp drops the others).
    get moreNutrients() {
      return MORE_NUTRIENT_KEYS.filter((k) => this.totals[k]);
    },

    // Every source used, without repeats, e.g. ["USDA FoodData Central", "Tarla Dalal", "AI estimate"].
    get sourceNames() {
      const names = new Set();
      for (const i of this.countedItems) {
        if (i.nutrition.source_type === "llm_estimate") names.add("AI estimate");
        else (i.nutrition.sources || []).forEach((s) => names.add(s.name));
      }
      return [...names];
    },

    // Items whose nutrition is a range (sources disagreed): explained under the total.
    get hasRanges() {
      return this.countedItems.some((i) => NG.math.hasRange(i.nutrition.per_100g));
    },

    // Allergen / diet warnings, minus foods the user has since removed.
    // Caution first: a warning only disappears when EVERY food it mentions was removed or
    // renamed by the user. Names we don't recognise are kept. The next advice refresh
    // replaces the warnings with the server's fresh check anyway.
    visibleWarnings(list) {
      const eaten = new Set(this.eatenItems.map((i) => i.name.toLowerCase()));
      const stillThere = (name) => eaten.has(name.toLowerCase()) || !this._seenNames.has(name.toLowerCase());
      return (list || [])
        .map((w) => ({ ...w, items: (w.items || []).filter(stillThere) }))
        .filter((w, n) => w.items.length || !(list[n].items || []).length);
    },

    get allergenWarnings() {
      return this.visibleWarnings(this.personal?.allergen_warnings);
    },

    get dietWarnings() {
      return this.visibleWarnings(this.personal?.diet_warnings);
    },

    // ---- Per-item display helpers ----------------------------------------------
    portion(item) {
      return NG.math.scale(item.nutrition?.per_100g, item.grams);
    },

    itemKcal(item) {
      return NG.math.fmtNutrient(this.portion(item).kcal, "kcal");
    },

    // "Protein 4.3 g · Carbs 45 g · Fat 0.5 g"
    macroLine(item) {
      const p = this.portion(item);
      return ["protein_g", "carbs_g", "fat_g"]
        .filter((k) => p[k])
        .map((k) => `${this.label(k)} ${NG.math.fmtNutrient(p[k], k)}`)
        .join(" · ");
    },

    // Badge text + style for where the numbers came from.
    sourceBadge(item) {
      const n = item.nutrition;
      if (n.source_type === "usda") return { text: "USDA", cls: "bg-brand-50 text-brand-700 ring-brand-100" };
      if (n.source_type === "web") {
        const count = (n.sources || []).length;
        return { text: `Web · ${count} source${count === 1 ? "" : "s"}`, cls: "bg-sky-50 text-sky-800 ring-sky-100" };
      }
      return { text: "AI estimate", cls: "bg-amber-50 text-amber-900 ring-amber-200" };
    },

    // Source links that are safe to open (http/https only), e.g. [{name: "USDA FoodData Central", url: "https://…"}]
    sourceLinks(item) {
      return (item.nutrition?.sources || []).filter((s) => /^https?:\/\//i.test(s.url || ""));
    },

    itemHasRange(item) {
      return NG.math.hasRange(item.nutrition?.per_100g);
    },

    label(key) {
      return this.labels[key] || key;
    },

    fmtNutrient: NG.math.fmtNutrient,
    fmtPct: NG.math.fmtPct,

    // ---- Editing portions -----------------------------------------------------
    // Every change goes through here, so totals, feedback and advice stay in sync.
    setGrams(item, grams, { syncInput = true } = {}) {
      const before = item.grams;
      const after = clamp(Math.round(grams * 10) / 10, 1, MAX_GRAMS);
      item.grams = after;
      if (syncInput) item.gramsInput = gramsText(after);
      if (after !== before) {
        this.recordEvent("portion_change", item, gramsText(before), gramsText(after));
        this.afterEdit();
      }
    },

    // [−] / [+]: 10% of the AI's original estimate per tap.
    // Example: estimate 160 g -> steps of 16 g: 160 -> 176 -> 192 … and never below 5 g.
    stepGrams(item, direction) {
      const step = Math.max(1, Math.round(item.estGrams * STEP_FRACTION));
      this.setGrams(item, Math.max(MIN_GRAMS, item.grams + direction * step));
    },

    // Typing in the grams box: update the totals on every keystroke, but leave the box
    // alone while typing (so "1" on the way to "150" isn't overwritten).
    onGramsInput(item, text) {
      item.gramsInput = text;
      const n = Number(text);
      if (text !== "" && Number.isFinite(n) && n > 0) this.setGrams(item, n, { syncInput: false });
    },

    // Leaving the grams box: tidy up what's shown (e.g. empty or "0" -> back to the last valid value).
    onGramsBlur(item) {
      item.gramsInput = gramsText(item.grams);
    },

    // "I ate ½": every eaten item becomes half of its ORIGINAL estimate (not half of the current value).
    // Example: rice estimated 160 g, now 200 g -> "½" sets it to 80 g.
    applyFraction(fraction) {
      this.eatenItems.forEach((i) => this.setGrams(i, Math.max(1, Math.round(i.estGrams * fraction))));
    },

    isFraction(fraction) {
      const list = this.eatenItems;
      return list.length > 0 && list.every((i) => i.grams === Math.max(1, Math.round(i.estGrams * fraction)));
    },

    // ---- Editing items --------------------------------------------------------
    startRename(item) {
      item.editing = true;
      item.draftName = item.name;
      item.error = "";
      this.$nextTick(() => document.getElementById(`rename-${item.uid}`)?.select());
    },

    cancelRename(item) {
      item.editing = false;
    },

    // Rename = "that's not rice, it's quinoa": look up the new name and replace the nutrition.
    // The name changes right away; if the lookup fails we put the old name back.
    async saveRename(item) {
      const name = item.draftName.trim().slice(0, NAME_MAX);
      item.editing = false;
      if (!name || name === item.name) return;
      const before = item.name;
      item.name = name;
      this._seenNames.add(name.toLowerCase());
      const ok = await this.lookup(item, name);
      if (!ok) {
        if (item.name === name) item.name = before;
        return;
      }
      this.recordEvent("rename", { ...item, name: before }, before, name);
      this.afterEdit();
    },

    // Ask the server for nutrition per 100 g of `name`. Returns true if the lookup answered
    // (even with "not found"), false on errors. Renaming again cancels the previous lookup.
    async lookup(item, name) {
      this._lookupAborts[item.uid]?.abort();
      const ctrl = new AbortController();
      this._lookupAborts[item.uid] = ctrl;
      item.looking = true;
      item.error = "";
      try {
        const data = await NG.postJSON("/api/lookup", { name, is_composite_dish: null }, { signal: ctrl.signal });
        item.nutrition = data?.nutrition ?? null;
        return true;
      } catch (err) {
        if (err.name !== "AbortError") item.error = `Couldn't look up "${name}". ${err.message}`;
        return false;
      } finally {
        if (this._lookupAborts[item.uid] === ctrl) {
          item.looking = false;
          delete this._lookupAborts[item.uid];
        }
      }
    },

    openAdd() {
      this.addOpen = true;
      this.addError = "";
      this.$nextTick(() => document.getElementById("add-name")?.focus());
    },

    // "+ Add item": the item appears right away with "Looking up…", then gets its nutrition.
    async addItem() {
      const name = this.newItem.name.trim().slice(0, NAME_MAX);
      const grams = Number(this.newItem.grams);
      if (!name || !Number.isFinite(grams) || grams <= 0 || grams > MAX_GRAMS) {
        this.addError = `Please enter a food name and a weight between 1 and ${MAX_GRAMS} g.`;
        return;
      }
      this.items.push(toEditable({ name, est_grams: grams }));
      const item = this.items[this.items.length - 1]; // the reactive copy Alpine made of it
      this._seenNames.add(name.toLowerCase());
      this.recordEvent("add", item, null, gramsText(grams));
      this.newItem = { name: "", grams: "100" };
      this.addOpen = false;
      this.addError = "";
      await this.lookup(item, name); // if it fails, the item stays with "Nutrition not found"
      this.afterEdit();
    },

    // ✕ on an item. Items that came from the "maybe" list go back there; others are removed.
    removeItem(item) {
      if (item.fromMaybe) {
        item.eaten = false;
        this.recordEvent("exclude", item, gramsText(item.grams), null);
      } else {
        this._lookupAborts[item.uid]?.abort();
        this.items = this.items.filter((i) => i.uid !== item.uid);
        this.recordEvent("remove", item, gramsText(item.grams), null);
      }
      this.afterEdit();
    },

    // "Include" a "maybe" item (e.g. the user did drink the lassi in the background).
    includeItem(item) {
      item.eaten = true;
      this.recordEvent("include", item, null, gramsText(item.grams));
      this.afterEdit();
    },

    afterEdit() {
      this.scheduleFeedback();
      this.scheduleAdvice();
    },

    // ---- Automatic advice refresh (Architecture §4.1) ---------------------------
    // What the advice depends on: the main totals and which foods are in the meal.
    adviceSnapshot() {
      const t = this.totals;
      const snap = { names: this.countedItems.map((i) => i.name.toLowerCase()).sort().join("|") };
      MACRO_KEYS.forEach((k) => (snap[k] = t[k]?.value ?? 0));
      return snap;
    },

    // Refresh only when it matters:
    //   - the list of foods changed (rename/add/remove/include: allergens may change), or
    //   - calories or any macro changed by 5% or more since the advice was written.
    // Example: advice written for 520 kcal; now 530 kcal (+1.9%) -> no refresh; 560 kcal (+7.7%) -> refresh.
    adviceNeedsRefresh() {
      const now = this.adviceSnapshot();
      const last = this._lastAdvised;
      if (!last || now.names !== last.names) return true;
      return MACRO_KEYS.some((k) => relChange(last[k], now[k]) >= ADVICE_MIN_CHANGE);
    },

    // Called after every edit. Waits until the user stops editing for 1.5 s (each new edit
    // restarts the wait), so five quick taps on [+] cause ONE request, not five.
    scheduleAdvice() {
      if (!this.personal) return; // no personalization to refresh (e.g. no profile was sent)
      clearTimeout(this._adviceTimer);
      // A newer edit makes any request still on its way out of date: cancel it.
      this._adviceAbort?.abort();
      this._adviceAbort = null;
      if (!this.countedItems.length || !this.adviceNeedsRefresh()) {
        this.adviceUpdating = false;
        return;
      }
      if (this.adviceRefreshes >= ADVICE_MAX_REFRESHES) {
        this.adviceUpdating = false;
        this.adviceOutdated = true;
        return;
      }
      this.adviceUpdating = true;
      this._adviceTimer = setTimeout(() => this.refreshAdvice(), ADVICE_DELAY_MS);
    },

    async refreshAdvice() {
      // Wait for running lookups (rename/add), so the advice sees the new item's nutrition.
      if (this.items.some((i) => i.looking)) {
        this._adviceTimer = setTimeout(() => this.refreshAdvice(), ADVICE_DELAY_MS);
        return;
      }
      const snapshot = this.adviceSnapshot();
      const ctrl = new AbortController();
      this._adviceAbort = ctrl;
      this.adviceRefreshes += 1;
      try {
        const data = await NG.postJSON("/api/advice", this.adviceRequest(), { signal: ctrl.signal });
        if (data?.personalization) this.personal = data.personalization;
        this._lastAdvised = snapshot;
      } catch {
        // Cancelled by a newer edit, or the server failed: keep the old advice, quietly.
      } finally {
        if (this._adviceAbort === ctrl) {
          this._adviceAbort = null;
          this.adviceUpdating = false;
        }
      }
    },

    // Request body for POST /api/advice (Architecture §17).
    adviceRequest() {
      return {
        dish_title: this.result?.dish_title || "",
        ...(this.analyzedComment ? { question: this.analyzedComment } : {}),
        items: this.countedItems.map((i) => ({
          name: i.name,
          grams: i.grams,
          per_100g: i.nutrition.per_100g,
          assumptions: i.cookingMethod ? [`Cooking method: ${i.cookingMethod}`] : [],
        })),
        profile: profilePayload(this.analyzedProfile),
      };
    },

    // ---- Feedback events (OPS-6): what users correct tells us where the AI is wrong ----
    // Example event: {type: "portion_change", item: "Rice", before: "160", after: "220"}
    recordEvent(type, item, before, after) {
      if (!this.result?.analysis_id) return;
      const last = this._feedback[this._feedback.length - 1];
      // Several portion changes in a row on one item become ONE event:
      // 160 -> 176 -> 192 is recorded as before "160", after "192".
      if (type === "portion_change" && last?.type === type && last.uid === item.uid) {
        last.after = after;
        if (last.after === last.before) this._feedback.pop(); // back where it started: nothing to report
        return;
      }
      this._feedback.push({ uid: item.uid, type, item: item.name.slice(0, NAME_MAX), before, after });
    },

    scheduleFeedback() {
      clearTimeout(this._feedbackTimer);
      if (this._feedback.length) this._feedbackTimer = setTimeout(() => this.flushFeedback(), FEEDBACK_DELAY_MS);
    },

    // Send everything recorded so far. Fire-and-forget: we never wait for it or show errors.
    // `keepalive: true` lets the request finish even if the page is being closed.
    flushFeedback() {
      clearTimeout(this._feedbackTimer);
      const analysisId = this.result?.analysis_id;
      while (analysisId && this._feedback.length) {
        const events = this._feedback.splice(0, FEEDBACK_MAX_EVENTS).map(({ uid, ...event }) => event);
        fetch("/api/feedback", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ analysis_id: analysisId, events }),
          keepalive: true,
        }).catch(() => {});
      }
    },
  }));
});
