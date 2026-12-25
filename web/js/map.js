// The seat map: what the hall looks like, what is taken, and which seats this visitor wants.
import { h } from "./page.js";
import { say } from "./text.js";

const SEAT = 1.64; // of the two columns that a seat takes up
const COLOURS = 8; // zone-0 to zone-7 in site.css
const top = (y) => y * 2; // rows are as far apart as seats

export const colourOf = (zone) => `zone-${zone % COLOURS}`;

export class SeatMap {
  /**
   * `plan` is the API's map document. `describe(seat)` puts a seat into words, `choose(seat)` is
   * called when the visitor clicks a free one.
   */
  constructor(plan, { describe, choose }) {
    this._describe = describe;
    this._choose = choose;
    this._seats = new Map();
    this._rows = [];
    this._standing = [];
    this._taken = new Set();
    this._eye = null;
    this._words = h("p.words", { role: "status" }, say("hint"));
    this._svg = this._draw(plan.sections);
    this.element = h("div.hall", {}, h("div.scroll", {}, this._svg), this._words);
  }

  seat(place) {
    return this._seats.get(place);
  }

  isTaken(place) {
    return this._taken.has(place);
  }

  /** `bitmap` has bit n set if place n is taken. */
  setAll(bitmap) {
    const isTaken = (place) => ((bitmap[place >> 3] ?? 0) >> (place & 7)) & 1;
    const all = [...this._places()];
    this.change(
      all.filter((place) => isTaken(place)),
      all.filter((place) => !isTaken(place)),
    );
  }

  change(taken, freed) {
    for (const place of taken) this._taken.add(place);
    for (const place of freed) this._taken.delete(place);
    for (const place of [...taken, ...freed]) {
      this._seats.get(place)?.drawn.classList.toggle("taken", this._taken.has(place));
    }
  }

  choose(places) {
    for (const seat of this._seats.values()) {
      seat.drawn.classList.toggle("chosen", places.has(seat.place));
    }
  }

  /** How many places are free in each zone. */
  free(zones) {
    const free = new Array(zones).fill(0);
    for (const seat of this._seats.values()) free[seat.zone] += this._taken.has(seat.place) ? 0 : 1;
    for (const area of this._standing) {
      for (let place = area.from; place < area.from + area.places; place += 1) {
        free[area.zone] += this._taken.has(place) ? 0 : 1;
      }
    }
    return free;
  }

  *_places() {
    yield* this._seats.keys();
    for (const area of this._standing) {
      for (let index = 0; index < area.places; index += 1) yield area.from + index;
    }
  }

  _draw(sections) {
    const seated = sections.flatMap((section) => section.rows ?? []);
    const columns = seated.flatMap((row) => row.seats.map(([, x]) => x));
    const left = Math.min(-9, ...columns);
    const right = Math.max(9, ...columns);
    const width = right - left + 8;
    const drawn = [
      h("path.stage", { d: `M ${left} -3 Q 0 -5.2 ${right} -3` }),
      h("text.stage", { x: 0, y: -2.6 }, say("stage")),
      ...sections.map((section) =>
        section.kind === "standing" ? this._area(section, right - left) : this._section(section),
      ),
    ];
    const lastRow = sections.at(-1).rows?.at(-1).y ?? sections.at(-1).y + 0.5;
    const height = top(lastRow) + SEAT + 5.6;
    const svg = h(
      "svg",
      {
        viewBox: `${left - 4} -5.1 ${width} ${height}`,
        tabindex: 0,
        role: "application",
        "aria-label": say("hall"),
        onfocus: () => this._look(this._eye ?? this._rows[0]?.[0]),
        onclick: ({ target }) => this._click(target),
        onpointerover: ({ target }) => this._look(this._at(target)),
        onkeydown: (event) => this._key(event),
      },
      ...drawn,
    );
    // A seat is large enough for a finger; on a small screen the hall can be moved about.
    svg.style.minWidth = `${width * 11}px`;
    svg.style.maxWidth = `${width * 17}px`;
    return svg;
  }

  _section(section) {
    return h(
      "g",
      {},
      h("text.section", { x: 0, y: top(section.y) - 0.75 }, section.name),
      ...section.rows.map((row) => this._row(section, row)),
    );
  }

  _row(section, row) {
    const seats = row.seats.map(([place, x, label]) => {
      const drawn = h(`rect.seat.${colourOf(row.zone)}`, {
        x: x - SEAT / 2,
        y: top(row.y),
        width: SEAT,
        height: SEAT,
        rx: 0.42,
        "data-place": place,
      });
      const seat = { place, x, label, row: row.label, section: section.name, zone: row.zone, drawn };
      this._seats.set(place, seat);
      return seat;
    });
    this._rows.push(seats);
    const middle = top(row.y) + SEAT * 0.7;
    const mark = (x) => h("text.row", { x, y: middle }, row.label);
    return h("g", {}, mark(seats[0].x - 2), ...seats.map((seat) => seat.drawn), mark(seats.at(-1).x + 2));
  }

  _area(section, width) {
    this._standing.push(section);
    const shape = { x: -width * 0.35, y: top(section.y), width: width * 0.7, height: SEAT * 1.7, rx: 0.5 };
    return h(
      "g",
      {},
      h(`rect.area.${colourOf(section.zone)}`, shape),
      h("text.area", { x: 0, y: top(section.y) + SEAT * 1.02 }, section.name),
    );
  }

  _at(element) {
    return this._seats.get(Number(element.dataset?.place));
  }

  _click(element) {
    const seat = this._at(element);
    if (!seat) return;
    this._look(seat);
    if (!this._taken.has(seat.place)) this._choose(seat);
  }

  _look(seat) {
    if (!seat) return;
    this._eye?.drawn.classList.remove("eye");
    this._eye = seat;
    seat.drawn.classList.add("eye");
    const state = say(this._taken.has(seat.place) ? "seatTaken" : "seatFree");
    this._words.textContent = `${this._describe(seat)}, ${state}`;
  }

  _key(event) {
    const move = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] }[event.key];
    if (move) this._look(this._neighbour(...move));
    else if ((event.key === "Enter" || event.key === " ") && this._eye) this._click(this._eye.drawn);
    else return;
    event.preventDefault();
  }

  _neighbour(rows, seats) {
    if (!this._eye) return this._rows[0]?.[0];
    const row = this._rows.findIndex((members) => members.includes(this._eye));
    if (seats) return this._rows[row][this._rows[row].indexOf(this._eye) + seats];
    const nearest = (best, seat) =>
      Math.abs(seat.x - this._eye.x) < Math.abs(best.x - this._eye.x) ? seat : best;
    return this._rows[row + rows]?.reduce(nearest);
  }
}
