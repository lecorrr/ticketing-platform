// Tickets go on sale and a crowd arrives. Every buyer opens the page, picks two seats next to each
// other from the map, mostly near the stage like everybody else, and pays. With a waiting room
// they get in line first. Started by scripts/load.py, which puts the event on and checks the books
// afterwards.
import http from "k6/http";
import { sleep } from "k6";
import exec from "k6/execution";
import { b64decode } from "k6/encoding";
import { Counter, Trend } from "k6/metrics";

const SHOP = __ENV.SHOP;
const SIMULATORS = __ENV.SIMULATORS;
const EVENT = __ENV.EVENT;
const BUYERS = Number(__ENV.BUYERS);
const WITHIN_S = Number(__ENV.WITHIN_S);
const WAITING_ROOM = __ENV.WAITING_ROOM === "1";

// As often as the page (web/js/api.js), which a test compares.
const TRIES = 20;
// From the press of the button until the places are held, coming back when told to included.
const toHold = new Trend("to_hold", true);
const inLine = new Trend("in_line", true); // from joining the waiting room to being let in
const toTickets = new Trend("to_tickets", true); // from "pay" at the bank until the order is paid
const outcomes = {};
for (const name of ["bought", "seat_gone", "sold_out", "declined", "gave_up", "refused", "broken"]) {
  outcomes[name] = new Counter(`buyers_${name}`);
}
const failures = new Counter("server_errors");
const noAnswers = new Counter("no_answers");
const sentAway = new Counter("sent_away");
const bankSilent = new Counter("bank_silent"); // presses of "pay" that the simulated bank never got
const came = new Counter("came");
const wentHome = new Counter("went_home"); // whatever the outcome, and not cut off at the end
const comeBack = new Counter("told_to_come_back"); // requests that got "busy, in a few seconds"

export const options = {
  discardResponseBodies: false,
  scenarios: {
    rush: {
      executor: "constant-arrival-rate",
      rate: BUYERS,
      timeUnit: `${WITHIN_S}s`,
      duration: `${WITHIN_S}s`,
      preAllocatedVUs: BUYERS,
      gracefulStop: "120s",
    },
  },
  thresholds: {
    // What the README promises to buyers.
    server_errors: ["count==0"],
    to_hold: ["p(99)<1000"],
    dropped_iterations: ["count==0"],
  },
  summaryTrendStats: ["count", "avg", "med", "p(95)", "p(99)", "max"],
};

function ask(method, path, body, headers, name) {
  const params = {
    headers: Object.assign(
      { "content-type": "application/json", "x-forwarded-for": address() },
      headers || {},
    ),
    tags: { name },
    timeout: "20s",
  };
  // As the page does: it comes back when it is told to, and when a connection breaks.
  for (let attempt = 1; ; attempt += 1) {
    const answer = http.request(method, `${SHOP}${path}`, body && JSON.stringify(body), params);
    const isLost = answer.status === 0;
    const isBusy = answer.status === 503 && answer.json("code") === "busy";
    if (!isLost && !isBusy) {
      if (answer.status >= 500) failures.add(1);
      return answer;
    }
    if (isLost) noAnswers.add(1);
    if (attempt === TRIES) {
      sentAway.add(1);
      return answer;
    }
    if (isBusy) comeBack.add(1);
    sleep(isBusy ? Number(answer.headers["Retry-After"]) : 2);
  }
}

// Limits are per address. A crowd has as many addresses as heads.
function address() {
  if (exec.vu.idInTest === 0) return "10.255.255.255"; // setup, before there are buyers
  const buyer = exec.scenario.iterationInTest;
  return `10.${(buyer >> 16) & 255}.${(buyer >> 8) & 255}.${buyer & 255}`;
}

export function setup() {
  const map = ask("GET", `/v1/events/${EVENT}/map`, null, null, "map").json();
  // The best seats come first. Numbers that follow each other are neighbours.
  const rows = map.sections.flatMap((section) => section.rows || []);
  const places = rows.flatMap((row) => row.seats.map((seat) => seat[0]));
  return { places, pairs: places.filter((place, i) => places[i + 1] === place + 1) };
}

function takenPlaces() {
  const answer = ask("GET", `/v1/events/${EVENT}/availability`, null, null, "availability");
  return answer.status === 200 ? new Uint8Array(b64decode(answer.json("taken"))) : null;
}

// Two seats next to each other, and most people want to sit in front: the chance falls off towards
// the back. When there are no such two any more, whichever are left.
function choose(hall, taken) {
  const isFree = (place) => !((taken[place >> 3] >> (place & 7)) & 1);
  const pairs = hall.pairs.filter((place) => isFree(place) && isFree(place + 1));
  if (pairs.length > 0) {
    const first = pairs[Math.floor(pairs.length * Math.pow(Math.random(), 2))];
    return [first, first + 1];
  }
  const free = hall.places.filter(isFree);
  return free.length > 0 ? [0, 1].map((i) => free[(i + exec.vu.idInTest) % free.length]) : null;
}

export default function (hall) {
  // On a machine that is full, k6 notices late that the time is over and goes on sending people.
  if (exec.scenario.iterationInTest >= BUYERS) return;
  came.add(1);
  buy(hall);
  wentHome.add(1);
}

function buy(hall) {
  ask("GET", `/v1/events/${EVENT}`, null, null, "event");
  const pass = WAITING_ROOM ? waitForTurn() : {};
  if (pass === null) return;
  ask("GET", `/v1/events/${EVENT}/map`, null, null, "map");
  const order = hold(hall, pass);
  if (order === null) return;
  // One in twenty closes the page. Their seats come back when the hold runs out.
  if (Math.random() < 0.05) {
    outcomes.gave_up.add(1);
    return;
  }
  sleep(1 + Math.random() * 2);
  const token = { "x-order-token": order.token };
  let provider = Math.random() < 0.7 ? "liqpay" : "monobank";
  if (Math.random() < 0.05) {
    pay(order, token, provider, "failure");
    outcomes.declined.add(1);
    provider = provider === "liqpay" ? "monobank" : "liqpay";
  }
  const paidAt = pay(order, token, provider, "success");
  if (paidAt === null) return;
  // The page asks every second, too.
  for (let i = 0; i < 60; i += 1) {
    sleep(1);
    const seen = ask("GET", `/v1/orders/${order.id}`, null, token, "order");
    if (seen.status === 200 && seen.json("status") === "paid") {
      toTickets.add(Date.now() - paidAt);
      outcomes.bought.add(1);
      if (Math.random() < 0.2) {
        ask("GET", `/v1/orders/${order.id}/tickets.pdf`, null, token, "tickets.pdf");
      }
      return;
    }
    // No news for a while: the callback may have got lost.
    if (i % 10 === 2) ask("POST", `/v1/orders/${order.id}/payments/returned`, null, token, "back");
  }
  outcomes.broken.add(1);
}

function waitForTurn() {
  const cameAt = Date.now();
  let mine = ask("POST", `/v1/events/${EVENT}/queue`, null, null, "join").json();
  while (mine.turn === "waiting") {
    if (mine.places_left === 0) {
      outcomes.sold_out.add(1);
      return null;
    }
    sleep(mine.poll_after_s);
    mine = ask("GET", `/v1/events/${EVENT}/queue/${mine.visitor}`, null, null, "my turn?").json();
  }
  if (mine.turn !== "inside") {
    outcomes.refused.add(1, { status: mine.turn });
    return null;
  }
  inLine.add(Date.now() - cameAt);
  return { "x-pass": mine.visitor_pass };
}

function hold(hall, pass) {
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const taken = takenPlaces();
    if (taken === null) continue;
    const places = choose(hall, taken);
    if (places === null) {
      outcomes.sold_out.add(1);
      return null;
    }
    sleep(0.5 + Math.random() * 2);
    const pressedAt = Date.now();
    const answer = ask(
      "POST",
      `/v1/events/${EVENT}/orders`,
      {
        email: `${crypto.randomUUID()}@example.com`,
        name: "Леся Українка",
        places: [...new Set(places)],
      },
      Object.assign({ "idempotency-key": crypto.randomUUID() }, pass),
      "hold",
    );
    if (answer.status === 201) {
      toHold.add(Date.now() - pressedAt);
      return answer.json();
    }
    if (answer.status === 409) {
      outcomes.seat_gone.add(1);
      continue;
    }
    outcomes.refused.add(1, { status: answer.status });
    return null;
  }
  outcomes.gave_up.add(1);
  return null;
}

function pay(order, token, provider, outcome) {
  const answer = ask("POST", `/v1/orders/${order.id}/payments`, { provider }, token, "payment");
  if (answer.status !== 201) {
    outcomes.refused.add(1, { status: answer.status });
    return null;
  }
  const form = answer.json();
  const button =
    form.method === "POST"
      ? [`${SIMULATORS}/sim/liqpay/pay`, Object.assign({ outcome }, form.fields)]
      : [`${SIMULATORS}/sim/monobank/${form.url.split("/").pop()}/pay`, { outcome }];
  // The bank is a simulated one on the same machine. Who gets no answer from it presses again.
  for (let press = 0; press < 3; press += 1) {
    const pressedAt = Date.now();
    const answer = http.post(button[0], button[1], { tags: { name: "bank" }, timeout: "30s" });
    if (answer.status === 200) return pressedAt;
    bankSilent.add(1);
  }
  outcomes.broken.add(1);
  return null;
}

export function handleSummary(data) {
  return { stdout: JSON.stringify(data.metrics) };
}
