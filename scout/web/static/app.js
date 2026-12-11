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

// Train: swipe (or arrow keys) answers the top card; more cards arrive before the deck runs out.
const deck = document.getElementById("deck");
if (deck) {
  const profile = document.getElementById("train").dataset.profile;
  let asking = false;
  const top = () => deck.querySelector(".tcard");
  const more = () => {
    if (asking) return;
    asking = true;
    const url = "/train/cards" + (profile ? `?profile=${encodeURIComponent(profile)}` : "");
    htmx.ajax("GET", url, { target: "#deck", swap: "beforeend" }).then(() => { asking = false; });
  };
  const empty = () => {
    const end = document.getElementById("deck-end");
    const done = !top() && deck.querySelector("template[data-end]");
    if (end) end.hidden = !done;
    document.getElementById("train-actions")?.toggleAttribute("hidden", !!done);
  };
  const answer = (act) => {
    const card = top();
    if (!card) return;
    const label = { yes: "saved", no: "dismissed" }[act];
    if (label) htmx.ajax("POST", `/ui/label/${card.dataset.feed}/${card.dataset.item}/${label}`, { swap: "none" });
    card.classList.add("gone");
    card.style.transform = `translateX(${act === "yes" ? 120 : act === "no" ? -120 : 0}%)`;
    setTimeout(() => { card.remove(); if (deck.querySelectorAll(".tcard").length <= 2) more(); empty(); }, 180);
  };
  document.getElementById("train-actions")?.addEventListener("click", (e) => {
    const act = e.target.closest("[data-act]")?.dataset.act;
    if (act) answer(act);
  });
  let start = null;
  deck.addEventListener("pointerdown", (e) => {
    const card = e.target.closest(".tcard");
    if (!card || card !== top() || e.target.closest("a")) return;
    start = { x: e.clientX, card };
    card.setPointerCapture(e.pointerId);
    card.classList.add("dragging");
  });
  deck.addEventListener("pointermove", (e) => {
    if (!start) return;
    const dx = e.clientX - start.x;
    start.card.style.transform = `translateX(${dx}px) rotate(${dx / 40}deg)`;
    start.card.classList.toggle("leaning-yes", dx > 40);
    start.card.classList.toggle("leaning-no", dx < -40);
  });
  const release = (e) => {
    if (!start) return;
    const dx = e.clientX - start.x, card = start.card;
    start = null;
    card.classList.remove("dragging", "leaning-yes", "leaning-no");
    if (Math.abs(dx) > 100) answer(dx > 0 ? "yes" : "no"); else card.style.transform = "";
  };
  deck.addEventListener("pointerup", release);
  deck.addEventListener("pointercancel", release);
  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input, select, textarea") || e.ctrlKey || e.metaKey || e.altKey) return;
    const act = { ArrowRight: "yes", ArrowLeft: "no", " ": "skip" }[e.key];
    if (act) { e.preventDefault(); answer(act); }
  });
  empty();
}
