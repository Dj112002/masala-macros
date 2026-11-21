// Analyze page: pick a meal photo -> preview (+ optional note) -> analyzing -> detected foods.
// Nutrition numbers are added in milestone 4; editing items/portions in milestone 5.

const PROGRESS_MESSAGES = [
  [0, "Looking at your photo…"],
  [2000, "Identifying the foods…"],
  [5000, "Estimating portion sizes…"],
  [10000, "Almost done…"],
  [20000, "Still working, thanks for waiting…"],
];

document.addEventListener("alpine:init", () => {
  window.Alpine.data("analyzePage", () => ({
    // who
    profile: null,
    ready: false,
    // stage: "pick" | "preview" | "analyzing" | "result"
    stage: "pick",
    file: null,
    previewUrl: "",
    previewFailed: false, // e.g. HEIC photos can't be previewed in Chrome (still analyzable)
    comment: "",
    dragging: false,
    error: "",
    progressText: "",
    result: null,
    analyzedFor: "",
    maxMb: 10,
    maxComment: 300,
    _abort: null,
    _timers: [],
    fmt: NG.fmt,

    init() {
      this.maxMb = Number(this.$root.dataset.maxMb) || 10;
      this.maxComment = Number(this.$root.dataset.maxComment) || 300;
      this.load();
      this.ready = true;
      if (this.profile) {
        NG.refreshComputed(this.profile)
          .then((p) => p && (this.profile = p))
          .catch(() => {});
      }
      // Header switcher changed the person: update this page instantly.
      window.addEventListener(NG.ACTIVE_CHANGED, () => this.load());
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
      this.analyzedFor = this.profile?.name || "";
      this.startProgress();

      const form = new FormData();
      form.append("image", this.file, this.file.name);
      if (this.comment.trim()) form.append("comment", this.comment.trim());
      this._abort = new AbortController();

      try {
        this.result = await NG.postForm("/api/analyze", form, { signal: this._abort.signal });
        this.stage = "result";
        this.$nextTick(() => this.$refs.resultHeading?.focus());
      } catch (err) {
        if (err.name === "AbortError") {
          this.stage = "preview";
          return;
        }
        this.error = err.message;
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
      this.clearPreview();
      this.comment = "";
      this.result = null;
      this.error = "";
      this.stage = "pick";
    },

    // ---- Display helpers ------------------------------------------------------
    get eatenItems() {
      return (this.result?.items || []).filter((i) => i.likely_eaten);
    },

    get maybeItems() {
      return (this.result?.items || []).filter((i) => !i.likely_eaten);
    },

    confidenceClass(c) {
      return {
        high: "bg-brand-50 text-brand-700 ring-brand-100",
        medium: "bg-amber-50 text-amber-800 ring-amber-100",
        low: "bg-red-50 text-red-700 ring-red-100",
      }[c] || "bg-slate-50 text-slate-600 ring-slate-100";
    },
  }));
});
