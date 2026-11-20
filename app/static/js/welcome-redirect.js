// Runs in <head> on the welcome page only (NOT deferred), before the page is drawn:
// returning visitors who already have a profile go straight to the Analyze page.
(function () {
  try {
    var hasProfiles = false;
    var raw = localStorage.getItem("ng_profiles");
    if (raw) {
      var state = JSON.parse(raw);
      hasProfiles = !!(state && state.profiles && state.profiles.length);
    } else if (localStorage.getItem("ng_profile")) {
      hasProfiles = true; // old single-profile format; converted on the next page
    }
    if (hasProfiles) {
      window.location.replace(document.currentScript.dataset.target || "/analyze");
    }
  } catch (e) {
    /* storage blocked or corrupted: just show the welcome page */
  }
})();
