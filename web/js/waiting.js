// The waiting room: a place in line, kept in this tab, until it is the visitor's turn.
import { call, Problem, sleep } from "./api.js";
import { countDown, h } from "./page.js";
import { clock, say } from "./text.js";

const kept = (event) => `line:${event.id}`;

/** Shows the line in `area` and returns the pass that lets the visitor buy. */
export async function waitForTurn(event, area, { again = false } = {}) {
  const number = h("b.ahead");
  const people = h("span");
  const wait = h("p");
  const left = h("p.left");
  const note = again ? h("p.note", {}, say("inLineAgain")) : null;
  area.replaceChildren(
    h(
      "section.line",
      { role: "status" },
      note,
      h("h2", {}, say("lineTitle")),
      h("p.big", {}, number, people),
      wait,
      left,
    ),
  );
  for (;;) {
    const place = await ask(event);
    if (place.turn === "inside") return place.visitor_pass;
    if (place.turn === "early") {
      await countDown(event.sale_opens_at, (seconds) => {
        number.textContent = clock(seconds);
        people.textContent = say("opensIn");
        wait.textContent = "";
      });
      await sleep(Math.random() * 1000);
      continue;
    }
    number.textContent = place.ahead;
    people.textContent = say("ahead", { n: place.ahead });
    const minutes = Math.ceil((place.wait_s ?? 0) / 60);
    wait.textContent = place.wait_s > 45 ? say("lineWait", { minutes }) : say("lineSoon");
    left.textContent =
      place.places_left === 0 ? say("soldOut") : say("placesLeft", { n: place.places_left ?? 0 });
    await sleep(place.poll_after_s * 1000);
  }
}

export function leaveLine(event) {
  sessionStorage.removeItem(kept(event));
}

async function ask(event) {
  const visitor = sessionStorage.getItem(kept(event));
  const path = `/v1/events/${event.id}/queue`;
  if (visitor) {
    const place = await call("GET", `${path}/${visitor}`);
    // The line has forgotten this visitor, who was away for long, so they join it again.
    if (place.turn !== "unknown") return place;
  }
  const place = await call("POST", path);
  if (!place?.visitor) throw new Problem(0, {});
  sessionStorage.setItem(kept(event), place.visitor);
  return place;
}
