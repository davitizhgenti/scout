// Suggestions: keyboard, selection and the detail view on narrow screens. Everything works without it by mouse or touch.
const body = document.body;
// Filters start folded on a phone and open on anything wider.
const filterWrap = document.getElementById("filter-wrap");
if (filterWrap && window.matchMedia("(min-width: 700px)").matches) filterWrap.open = true;
const rows = () => [...document.querySelectorAll("tr.row")];
const selected = () => document.querySelector("tr.row.selected");

function select(row) {
  if (!row) return;
  selected()?.classList.remove("selected");
  row.classList.add("selected");
  row.scrollIntoView({ block: "nearest" });
  htmx.trigger(row, "click");
}

document.addEventListener("htmx:afterSwap", (event) => {
  if (event.detail.target.id === "detail") body.dataset.detail = "open";
});
document.addEventListener("htmx:oobAfterSwap", () => { const r = selected(); if (r) r.classList.add("selected"); });
document.addEventListener("click", (event) => {
  const row = event.target.closest("tr.row");
  if (row) { selected()?.classList.remove("selected"); row.classList.add("selected"); }
  if (event.target.closest("[data-close]")) delete body.dataset.detail;
  if (event.target.closest("[data-close-help]")) document.getElementById("help").close();
});

document.addEventListener("keydown", (event) => {
  if (event.target.matches("input, select, textarea") || event.ctrlKey || event.metaKey || event.altKey) {
    if (event.key === "Escape") event.target.blur();
    return;
  }
  const list = rows();
  const at = list.indexOf(selected());
  const press = (key) => document.querySelector(`#detail [data-key="${key}"]`)?.click();
  switch (event.key) {
    case "j": select(list[at + 1] ?? list[0]); break;
    case "k": select(list[at - 1] ?? list[list.length - 1]); break;
    case "s": case "a": case "x": case "u": press(event.key); break;
    case "Enter": document.querySelector("#detail h2 a")?.click(); break;
    case "/": event.preventDefault(); document.getElementById("q")?.focus(); break;
    case "?": document.getElementById("help")?.showModal(); break;
    case "Escape": delete body.dataset.detail; break;
    default: return;
  }
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
document.addEventListener("htmx:responseError", (event) => {
  const box = document.getElementById("problem");
  let text = event.detail.xhr.responseText;
  try { text = JSON.parse(text).detail; } catch (_) { /* plain text */ }
  box.textContent = typeof text === "string" ? text : "That did not work.";
  box.hidden = false;
});
document.addEventListener("htmx:beforeRequest", () => { document.getElementById("problem").hidden = true; });
