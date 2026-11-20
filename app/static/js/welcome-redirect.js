// Runs in <head> on the welcome page only (NOT deferred), before the page is drawn:
// returning visitors who already have a profile go straight to the Analyze page.
(function () {
  try {
    if (localStorage.getItem("ng_profile")) {
      window.location.replace(document.currentScript.dataset.target || "/analyze");
    }
  } catch (e) {
    /* storage blocked: just show the welcome page */
  }
})();
