// The front page: what is coming up.
import { call } from "./api.js";
import { act, h, run } from "./page.js";
import { dayAndTime, money, say, when } from "./text.js";

run(async (main) => {
  const list = h("ol.programme");
  const more = h("button.quiet", { type: "button" }, say("more"));
  const note = h("p.note", { role: "alert" });
  let cursor = null;

  async function load() {
    const from = cursor ? `&cursor=${encodeURIComponent(cursor)}` : "";
    const page = await call("GET", `/v1/events?limit=20${from}`);
    list.append(...page.items.map(line));
    cursor = page.next_cursor;
    more.hidden = cursor === null;
  }

  await load();
  more.addEventListener("click", () => act(main, note, load));
  const nothing = list.childElementCount ? null : h("p.note", {}, say("nothingYet"));
  main.replaceChildren(h("h1", {}, say("programme")), nothing ?? list, more, note);
});

function line(event) {
  const opensLater = Date.parse(event.sale_opens_at) > Date.now();
  return h(
    "li",
    {},
    h(
      "a.event",
      { href: `/event.html?id=${event.id}` },
      h(
        "time.day",
        { datetime: event.starts_at },
        h("b", {}, when(event.starts_at, { day: "numeric" })),
        when(event.starts_at, { month: "short" }),
      ),
      h(
        "span.what",
        {},
        h("strong", {}, event.title),
        h("span", {}, `${event.hall}, ${event.city}`),
        h("span", {}, dayAndTime(event.starts_at)),
      ),
      h(
        "span.price",
        {},
        opensLater
          ? say("saleOpens", { when: when(event.sale_opens_at, { day: "numeric", month: "long" }) })
          : say("from", { price: money(event.from_kop) }),
      ),
    ),
  );
}
