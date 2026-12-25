// One event: its hall with the live seat map, what the visitor chooses, and holding it.
import { call, Problem, sleep } from "./api.js";
import { colourOf, SeatMap } from "./map.js";
import { countDown, h, run, whatWentWrong } from "./page.js";
import { clock, dayAndTime, money, say } from "./text.js";
import { leaveLine, waitForTurn } from "./waiting.js";

function tell(area, key) {
  area.replaceChildren(h("p.note", { role: "status" }, say(key)));
}

async function untilItOpens(event, area) {
  if (Date.now() >= Date.parse(event.sale_opens_at)) return;
  const number = h("b.ahead");
  area.replaceChildren(h("section.line", {}, h("p.big", {}, number, h("span", {}, say("opensIn")))));
  await countDown(event.sale_opens_at, (seconds) => {
    number.textContent = clock(seconds);
  });
}

async function throughTheLine(event, area) {
  for (let again = false; ; again = true) {
    const pass = await waitForTurn(event, area, { again });
    const hall = new Hall(event, area, pass);
    await hall.open();
    await hall.passIsOver;
    leaveLine(event);
  }
}

class Hall {
  constructor(event, area, pass = null) {
    this._event = event;
    this._area = area;
    this._pass = pass;
    this._seats = new Set(); // chosen on the map
    this._best = null; // or { zone, quantity }: any that are side by side
    this.passIsOver = new Promise((done) => {
      this._endPass = done;
    });
  }

  async open() {
    const path = `/v1/events/${this._event.id}`;
    this._map = new SeatMap(await call("GET", `${path}/map`), {
      describe: (seat) => `${say("seat", { ...seat, seat: seat.label })}, ${this._price(seat.zone)}`,
      choose: (seat) => this._toggle(seat),
    });
    this._build();
    await this._readAvailability();
    this._follow(path);
  }

  _price(zone) {
    return money(this._event.zones[zone].price_kop);
  }

  // What the visitor sees beside the map.

  _build() {
    this._zones = this._event.zones.map((zone, index) => this._zoneLine(zone, index));
    this._chosen = h("ul.chosen");
    this._sum = h("dl.sum");
    this._note = h("p.note", { role: "alert" });
    this._button = h("button.main", { type: "submit" }, say("hold"));
    const field = (name, type, more) =>
      h("label", {}, say(name), h("input", { name, type, required: true, autocomplete: name, ...more }));
    this._form = h(
      "form",
      { novalidate: true, onsubmit: (event) => this._submit(event) },
      this._chosen,
      this._sum,
      field("name", "text", { maxlength: 100 }),
      field("email", "email", { maxlength: 254 }),
      h("p.hint", {}, say("emailHint")),
      this._note,
      this._button,
    );
    this._area.replaceChildren(
      h(
        "div.buying",
        {},
        this._map.element,
        h(
          "aside",
          {},
          h("h2", {}, say("zones")),
          h("ul.zones", {}, this._zones.map((zone) => zone.line)),
          h("p.hint", {}, say("zonesHint")),
          h("h2", {}, say("yours")),
          this._form,
        ),
      ),
    );
    this._show();
  }

  _zoneLine(zone, index) {
    const free = h("span.free");
    const quantity = h("output", {}, "0");
    const step = (sign, by, text) =>
      h(
        "button.step",
        { type: "button", "aria-label": say(text, { zone: zone.name }), onclick: () => this._step(index, by) },
        sign,
      );
    const line = h(
      "li",
      {},
      h(`i.dot.${colourOf(index)}`),
      h("span.zone", {}, h("strong", {}, zone.name), h("span", {}, money(zone.price_kop), " · ", free)),
      h("span.steps", {}, step("−", -1, "fewer"), quantity, step("+", 1, "moreOf")),
    );
    return { line, free, quantity };
  }

  _show() {
    const lines = this._lines();
    const fee = lines.reduce((sum, line) => sum + line.fee, 0);
    const tickets = lines.reduce((sum, line) => sum + line.price, 0);
    this._map.choose(this._seats);
    this._zones.forEach((zone, index) => {
      zone.quantity.textContent = this._best?.zone === index ? this._best.quantity : 0;
    });
    this._chosen.replaceChildren(
      ...(lines.length ? lines.map((line) => this._line(line)) : [h("li.none", {}, say("nothingChosen"))]),
    );
    this._sum.replaceChildren(
      ...(lines.length
        ? [
            h("dt", {}, say("fee")),
            h("dd", {}, money(fee)),
            h("dt.total", {}, say("total")),
            h("dd.total", {}, money(tickets + fee)),
          ]
        : []),
    );
    this._button.disabled = lines.length === 0;
  }

  _line({ what, price, drop }) {
    return h(
      "li",
      {},
      h("span", {}, what),
      h("span", {}, money(price)),
      h("button.drop", { type: "button", "aria-label": say("remove", { what }), onclick: drop }, "×"),
    );
  }

  _lines() {
    // As the server counts it: a fee on every ticket, rounded half up.
    const fee = (kop) => Math.floor((kop * this._event.fee_bps * 2 + 10000) / 20000);
    if (this._best) {
      const { zone, quantity } = this._best;
      const { name, price_kop: price } = this._event.zones[zone];
      const what = say("best", { zone: name, n: quantity });
      const drop = () => this._step(zone, -quantity);
      return [{ what, price: price * quantity, fee: fee(price) * quantity, drop }];
    }
    return [...this._seats].map((place) => {
      const seat = this._map.seat(place);
      const price = this._event.zones[seat.zone].price_kop;
      const what = say("seat", { ...seat, seat: seat.label });
      return { what, price, fee: fee(price), drop: () => this._toggle(seat) };
    });
  }

  // Choosing.

  _toggle(seat) {
    this._best = null;
    this._note.textContent = "";
    if (!this._seats.delete(seat.place)) {
      if (this._seats.size === this._event.max_places) this._sayLimit();
      else this._seats.add(seat.place);
    }
    this._show();
  }

  _step(zone, by) {
    const before = this._best?.zone === zone ? this._best.quantity : 0;
    const quantity = Math.max(0, before + by);
    this._note.textContent = "";
    this._seats.clear();
    if (quantity > this._event.max_places) this._sayLimit();
    else this._best = quantity ? { zone, quantity } : null;
    this._show();
  }

  _sayLimit() {
    this._note.textContent = say("atMost", { n: this._event.max_places });
  }

  // The map changes while they choose.

  async _readAvailability() {
    const { taken } = await call("GET", `/v1/events/${this._event.id}/availability`);
    this._map.setAll(Uint8Array.from(atob(taken), (letter) => letter.charCodeAt(0)));
    this._mapChanged();
  }

  _mapChanged() {
    const free = this._map.free(this._event.zones.length);
    this._zones.forEach((zone, index) => {
      zone.free.textContent = say("free", { n: free[index] });
    });
    const gone = [...this._seats].filter((place) => this._map.isTaken(place) && !this._holding);
    if (gone.length) this._drop(gone);
  }

  _drop(places) {
    const what = places.map((place) => {
      const seat = this._map.seat(place);
      return say("seat", { ...seat, seat: seat.label });
    });
    for (const place of places) this._seats.delete(place);
    this._note.textContent = say("gone", { what: what.join("; ") });
    this._show();
  }

  _follow(path) {
    const readAgain = async (withinMs) => {
      // Every browser loses its stream in the same moment. They do not all ask at once.
      await sleep(Math.random() * withinMs);
      await this._readAvailability().catch(() => {});
    };
    let isOver = false;
    let stream;
    const connect = () => {
      stream = new EventSource(`${path}/live`);
      // What the server says is up to a second old, and the stream begins now. The second reading
      // has what fell between the two.
      stream.addEventListener("open", () => readAgain(300).then(() => sleep(1500)).then(() => readAgain(0)));
      stream.addEventListener("resync", () => readAgain(2000));
      stream.addEventListener("change", ({ data }) => {
        const { taken, freed } = JSON.parse(data);
        this._map.change(taken, freed);
        this._mapChanged();
      });
      // A stream that breaks is opened again by the browser. One that was refused is not, and a
      // full shop refuses: the map would stand still from then on.
      stream.addEventListener("error", async () => {
        if (stream.readyState !== EventSource.CLOSED) return;
        await sleep(2000 + Math.random() * 4000);
        if (!isOver) connect();
      });
    };
    connect();
    this.passIsOver.then(() => {
      isOver = true;
      stream.close();
    });
  }

  // Holding what was chosen.

  async _submit(submitted) {
    submitted.preventDefault();
    if (!this._form.reportValidity()) return;
    const buyer = Object.fromEntries(new FormData(this._form));
    const wanted = this._best
      ? { zone_id: this._event.zones[this._best.zone].id, quantity: this._best.quantity }
      : { places: [...this._seats] };
    const headers = { "idempotency-key": crypto.randomUUID() };
    if (this._pass) headers["x-pass"] = this._pass;
    this._holding = true;
    this._button.disabled = true;
    this._button.textContent = say("holding");
    this._note.textContent = "";
    try {
      const order = await call("POST", `/v1/events/${this._event.id}/orders`, {
        body: { ...buyer, ...wanted, language: document.documentElement.lang },
        headers,
        onBusy: () => {
          this._note.textContent = say("busy");
        },
      });
      leaveLine(this._event);
      location.assign(`/order.html#${order.id}.${order.token}`);
    } catch (error) {
      this._holding = false;
      this._button.textContent = say("hold");
      this._show();
      this._refused(error);
    }
  }

  _refused(error) {
    if (!(error instanceof Problem)) throw error;
    const seats = error.places.filter((place) => this._seats.has(place));
    if (error.code === "places_taken" && seats.length) {
      this._map.change(seats, []);
      this._drop(seats);
    } else if (error.code === "pass_needed") this._endPass();
    else if (error.code === "sold_out") this._note.textContent = say("notSoMany");
    else if (error.code === "sale_closed") tell(this._area, "saleClosed");
    else if (error.code === "buyer_limit") this._sayLimit();
    else if (error.code === "invalid_request") this._note.textContent = say("checkFields");
    else this._note.textContent = whatWentWrong(error);
  }
}

run(async (main) => {
  const id = new URLSearchParams(location.search).get("id") ?? "";
  if (!/^[0-9a-f-]{36}$/.test(id)) throw new Problem(404, {});
  const event = await call("GET", `/v1/events/${id}`);
  document.title = event.title;
  const area = h("div");
  main.replaceChildren(
    h(
      "div.head",
      {},
      h("h1", {}, event.title),
      h("p", {}, dayAndTime(event.starts_at)),
      h("p", {}, `${event.hall}, ${event.city}, ${event.address}`),
      event.description ? h("p.about", {}, event.description) : null,
    ),
    area,
  );
  if (event.status === "cancelled") return tell(area, "eventCancelled");
  if (Date.now() >= Date.parse(event.sale_closes_at)) return tell(area, "saleClosed");
  if (event.waiting_room) return throughTheLine(event, area);
  await untilItOpens(event, area);
  await new Hall(event, area).open();
});
