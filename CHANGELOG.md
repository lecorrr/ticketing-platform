# Changelog

## 1.0.3

For a machine with many projects on it. The shop itself is the same as 1.0.2. There is no migration, but
`make deploy` is not enough, because the networks change: `make down` and `make up`, which is half a minute without
the shop. The data stays.

- `make services` and `make up` broke off where Docker had no range of addresses left to give. It has about thirty,
  and a project that is stopped keeps its own. Now the services of the tests are in the network that Docker always
  has, and the shop brings the addresses of both its networks along.
- `SUBNET` in a new `.env` is 10.171.96. The one before, 172.31.250, is inside a range that Docker gives away.
- The pipeline takes every range before it starts anything.

## 1.0.2

After 35 minutes of `make stress` and every drill on a desktop with 12 cores. The shop itself is the same as 1.0.1.

- The demo's mail catcher may use 512 MB instead of 128. It keeps the letters in memory and was at 92 % of its limit;
  with a larger crowd the kernel would have ended it.
- The README, the load test and the drills have that desktop's numbers, and next to them those of a machine with
  4 processors.
- The README says how much memory `make stress` takes.
- The ports of the demo are in `.env`, and `make up`, `make smoke` and the other scripts go by it. Where 8025 was
  taken the demo did not start, and with another port the scripts still looked for the letters there.
- `make mutate` runs again. A test that came with 1.0.1 reads the load test, which was not copied for it.

## 1.0.1

Repairs what a stress test found: thousands of people who only look at the seat map, an event with hundreds of
orders that is cancelled, and parts that hang instead of dying. No migration; `make deploy TO=1.0.1` is enough, and
since the proxy changes too, its port is closed for a moment.

- 300 open seat maps used up the proxy's memory, and the kernel ended it: each one took 1 to 1.7 MB, because the
  proxy compressed it. Now it is 0.12 MB, and the shop holds 6,000 of them. Who comes after that is asked to come
  back in a few seconds.
- The refunds of a cancelled event and the banks' answers to them locked the same two rows in opposite order, and
  some of the money went back a minute or two late. Now one waits for the other.
- When seats go fast, a map gets one message in half a second with all of them, and not one for each seat.
- A page that was refused its live map tries again. Before, it showed old seats until it was reloaded.
- When the shop is full, the page goes on trying for more than a minute, as the crowd of the load test always did.
  Before, it gave up after half a minute.
- A web process can have 10,000 connections open. Since Docker 29 it was 1,024.
- A worker's processes are replaced before the container is too small for them, and not only at a size that never
  fitted.
- `make accident` makes a backup first if there is none yet. On a fresh demo it had nothing to go back to.
- `make load` and the other scripts can run as often as you like. The shop admits ten new organisers in 15 minutes
  from one address, and they all came from the same.
- `make pages` fetches the browser again if a download broke off.
- New: `make stress`, `make evening`, people who only look (`make load WATCHING=3000`), and five drills: the proxy
  dies, everything dies at once, and PostgreSQL, Redis or RabbitMQ stands still for ten seconds.

## 1.0.0

The first version.

- Halls with seats and standing room, events, price zones, blocked seats.
- Places are held for ten minutes, by number or "so many side by side", and paid with LiqPay or monobank.
- A waiting room for events that expect a crowd.
- Tickets as PDF with signed QR codes, by e-mail and on the order's page; scanning at the door with and without a
  connection.
- Refunds for single places, whole orders and cancelled events. Double-entry books, compared with the providers'
  lists every night.
- Fiscal receipts through Checkbox.
- Staff with four roles, second factor and audit log; organisers separated by row-level security.
- Deploys and rollbacks without a pause, backups to the minute, metrics, traces, 19 alerts.
