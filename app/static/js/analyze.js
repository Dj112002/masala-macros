// Analyze page. Milestone 2: checks for a profile and shows daily targets.
// Photo upload + analysis arrive in milestone 3.

document.addEventListener("alpine:init", () => {
  window.Alpine.data("analyzePage", () => ({
    profile: null,
    ready: false,
    fmt: NG.fmt,

    init() {
      this.profile = NG.store.load();
      this.ready = true;
      if (this.profile) {
        NG.refreshComputed(this.profile)
          .then((p) => (this.profile = p))
          .catch(() => {});
      }
    },

    get greeting() {
      const name = this.profile?.name?.trim();
      return name ? `Hi ${name}, what are you eating?` : "What are you eating?";
    },
  }));
});
