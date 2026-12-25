// An order: paying for it, waiting for the bank, and the tickets. Its number and its key stand
// behind the '#' of the address, which browsers do not send to any server.
import { call, Problem, sleep } from "./api.js";
import { act, countDown, h, run } from "./page.js";
import { clock, dayAndTime, money, say } from "./text.js";

const ASK_THE_BANK_AFTER_S = 3;
const ASK_THE_BANK_EVERY_S = 10;

class OrderPage {
  constructor(main, path, key) {
    this._main = main;
    this._path = path;
    this._key = key;
    this._changed = new AbortController();
  }

  async open() {
    this._providers = await call("GET", "/v1/payment-methods");
    await this._read();
    this._build();
    while (["reserved", "awaiting_payment"].includes(this._order.status)) {
      if (this._order.status === "reserved") await this._untilItRunsOut();
      else await this._untilTheBankAnswers();
    }
  }

  async _read() {
    this._order = await call("GET", this._path, { headers: this._key });
  }

  _build() {
    const { number, event, lines, fee_kop: fee, total_kop: total } = this._order;
    this._state = h("section.state", { "aria-live": "polite" });
    this._main.replaceChildren(
      h(
        "div.head",
        {},
        h("p.number", {}, `${say("orderTitle")} ${number}`),
        h("h1", {}, event.title),
        h("p", {}, dayAndTime(event.starts_at)),
        h("p", {}, `${event.hall}, ${event.city}, ${event.address}`),
      ),
      h(
        "div.order",
        {},
        this._state,
        h(
          "section",
          {},
          h("ul.chosen", {}, lines.map(line)),
          h(
            "dl.sum",
            {},
            h("dt", {}, say("fee")),
            h("dd", {}, money(fee)),
            h("dt.total", {}, say("total")),
            h("dd.total", {}, money(total)),
          ),
        ),
      ),
    );
    this._show();
  }

  _show() {
    const { status, email, event } = this._order;
    const back = h("a", { href: `/event.html?id=${event.id}` }, say("backToEvent"));
    this._note = h("p.note", { role: "alert" });
    const states = {
      reserved: () => [
        this._time(),
        this._payButtons(),
        this._note,
        this._button("quiet", say("cancel"), () => this._cancel()),
      ],
      awaiting_payment: () => [
        this._news(),
        h("p", {}, say("payAgain")),
        this._payButtons(),
        this._note,
        this._time(),
      ],
      paid: () => [
        h("h2.good", {}, say("paid")),
        h("p", {}, say("paidHint", { email })),
        this._button("main", say("download"), () => this._download()),
        this._note,
      ],
      expired: () => [h("p.note", {}, say("expired")), back],
      cancelled: () => [h("p.note", {}, say("cancelled")), back],
      refunded: () => [h("p.note", {}, say("refunded"))],
    };
    this._state.dataset.status = status;
    this._state.replaceChildren(...states[status]());
  }

  _time() {
    this._left = h("b.ahead");
    return h("p.big", {}, this._left, h("span", {}, say("yoursUntil")));
  }

  _news() {
    if (this._bankIsSilent) return h("p.note.bad", {}, say("bankSilent"));
    if (this._order.payment?.status === "failed") return h("p.note.bad", {}, say("declined"));
    return h("div.bank", {}, h("h2", {}, say("waitingForBank")), h("p", {}, say("waitingHint")));
  }

  _payButtons() {
    const texts = say("payWith");
    const button = (provider) => this._button("main", texts[provider], () => this._pay(provider));
    return h("div.pay", {}, this._providers.map(button));
  }

  /** Whatever it did, and also when it failed, the order may be another one afterwards. */
  _button(kind, text, what) {
    const onclick = () => act(this._state, this._note, what).finally(() => this._changed.abort());
    return h(`button.${kind}`, { type: "button", onclick }, text);
  }

  async _untilItRunsOut() {
    this._changed = new AbortController();
    await this._tick(this._changed.signal);
    // Somebody has to put the places back on sale, which takes a few seconds.
    if (!this._changed.signal.aborted) await sleep(1500);
    await this._readAndShow();
  }

  async _untilTheBankAnswers() {
    const watch = new AbortController();
    this._tick(watch.signal);
    const since = Date.now();
    let nextQuestion_s = ASK_THE_BANK_AFTER_S;
    while (this._order.status === "awaiting_payment") {
      await sleep(1000);
      const seconds = (Date.now() - since) / 1000;
      if (seconds >= nextQuestion_s) {
        nextQuestion_s += ASK_THE_BANK_EVERY_S;
        // The bank's message may be lost. This makes the shop ask it.
        await call("POST", `${this._path}/payments/returned`, { headers: this._key }).catch(() => {});
      }
      await this._readAndShow();
    }
    watch.abort();
  }

  async _readAndShow() {
    const before = [this._order.status, this._order.payment?.status].join();
    await this._read();
    if ([this._order.status, this._order.payment?.status].join() !== before) this._show();
  }

  async _tick(signal) {
    if (!this._order.hold_expires_at) return;
    await countDown(
      this._order.hold_expires_at,
      (seconds) => {
        this._left.textContent = clock(seconds);
      },
      { signal },
    );
  }

  async _pay(provider) {
    this._note.textContent = say("opening");
    this._bankIsSilent = false;
    const form = await call("POST", `${this._path}/payments`, {
      body: { provider },
      headers: this._key,
      onBusy: () => {
        this._note.textContent = say("busy");
      },
    }).catch((error) => {
      this._bankIsSilent = error.code === "provider_unavailable";
      throw error;
    });
    if (form.method === "GET") return location.assign(form.url);
    const fields = Object.entries(form.fields).map(([name, value]) =>
      h("input", { type: "hidden", name, value }),
    );
    const page = h("form", { method: "post", action: form.url, "accept-charset": "utf-8" }, fields);
    this._main.append(page);
    page.submit();
  }

  async _cancel() {
    await call("DELETE", this._path, { headers: this._key });
  }

  async _download() {
    const file = await call("GET", `${this._path}/tickets.pdf`, { headers: this._key, as: "blob" });
    const address = URL.createObjectURL(file);
    h("a", { href: address, download: `${this._order.number}.pdf` }).click();
    setTimeout(() => URL.revokeObjectURL(address), 60_000);
  }
}

function line({ section, row, seat, zone, price_kop: price }) {
  const what = row ? say("seat", { section, row, seat }) : zone;
  return h("li", {}, h("span", {}, what), h("span", {}, money(price)));
}

run(async (main) => {
  const [id, ...rest] = location.hash.slice(1).split(".");
  const token = rest.join(".");
  if (!id || !token) throw new Problem(404, {});
  await new OrderPage(main, `/v1/orders/${id}`, { "x-order-token": token }).open();
});
