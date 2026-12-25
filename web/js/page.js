// What every page needs: building elements, the header, and saying what went wrong.
import { Problem } from "./api.js";
import { language, say, useOtherLanguage } from "./text.js";

const SVG = "http://www.w3.org/2000/svg";
const DRAWN = new Set(["svg", "g", "rect", "path", "text"]);

/**
 * h("p.note", { role: "status" }, "Hello"). Text goes in as text and never as HTML, because titles
 * and names are written by people we do not know.
 */
export function h(what, attributes = {}, ...children) {
  const [tag, ...classes] = what.split(".");
  const element = DRAWN.has(tag)
    ? document.createElementNS(SVG, tag)
    : document.createElement(tag);
  if (classes.length) element.setAttribute("class", classes.join(" "));
  for (const [name, value] of Object.entries(attributes)) {
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (value === true) element.setAttribute(name, "");
    else if (value !== false && value != null) element.setAttribute(name, value);
  }
  element.append(...children.flat().filter((child) => child != null));
  return element;
}

/** Fills in the texts of the page and runs it. `<main>` is what it may change. */
export async function run(page) {
  document.documentElement.lang = language;
  document.querySelector(".brand").textContent = say("brand");
  const other = document.querySelector(".language");
  other.textContent = say("otherLanguage");
  other.lang = language === "uk" ? "en" : "uk";
  other.addEventListener("click", useOtherLanguage);
  // Who comes back from the bank with the browser's own button gets the page as it was.
  addEventListener("pageshow", ({ persisted }) => persisted && location.reload());
  const main = document.querySelector("main");
  main.replaceChildren(h("p.note", { role: "status" }, say("loading")));
  try {
    await page(main);
  } catch (error) {
    main.replaceChildren(h("p.note.bad", { role: "alert" }, whatWentWrong(error)));
    if (!(error instanceof Problem)) throw error;
  }
}

export function whatWentWrong(error) {
  if (error instanceof Problem) {
    if (error.code === "provider_unavailable") return say("bankSilent");
    if (error.status === 404) return say("notFound");
    if (error.status === 429) return say("tooMany");
  }
  return say("broken");
}

/** Does what a button asked for. Meanwhile the buttons of `area` rest; `note` says what failed. */
export async function act(area, note, what) {
  const buttons = area.querySelectorAll("button");
  note.textContent = "";
  for (const button of buttons) button.disabled = true;
  try {
    await what();
  } catch (error) {
    if (!(error instanceof Problem)) throw error;
    note.textContent = whatWentWrong(error);
  } finally {
    for (const button of buttons) button.disabled = false;
  }
}

/** Calls `show` with the seconds that are left, every second, and returns when none are. */
export async function countDown(until, show, { signal } = {}) {
  for (;;) {
    const left = (Date.parse(until) - Date.now()) / 1000;
    if (left <= 0 || signal?.aborted) return;
    show(left);
    await new Promise((done) => setTimeout(done, 250));
  }
}
