// Analyze page. Shows who we're analyzing for (the active profile) and their daily targets.
// Photo upload + analysis arrive in milestone 3.

document.addEventListener("alpine:init", () => {
  window.Alpine.data("analyzePage", () => ({
    profile: null,
    ready: false,
    fmt: NG.fmt,

    init() {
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
  }));
});
