// Install support (offline copy of the last digest) and a plain message when a change is refused.
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
document.addEventListener("htmx:responseError", (event) => {
  const box = document.getElementById("problem");
  let text = event.detail.xhr.responseText;
  try { text = JSON.parse(text).detail; } catch (_) { /* plain text */ }
  box.textContent = typeof text === "string" ? text : "That did not work.";
  box.hidden = false;
});
document.addEventListener("htmx:beforeRequest", () => { document.getElementById("problem").hidden = true; });
