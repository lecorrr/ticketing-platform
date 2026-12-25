// Talks to the API. Anything but success becomes a Problem that carries the API's own code.

// A minute and a half when the shop is full. The visitor reads that we go on trying.
const TRIES = 20;

export class Problem extends Error {
  constructor(status, body) {
    super(body.detail ?? `HTTP ${status}`);
    this.status = status;
    this.code = body.code ?? "broken";
    this.places = body.places ?? [];
  }
}

export const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

/**
 * When the shop is full it answers 503 and says in how many seconds to come back; during a deploy
 * a connection may break. Either way the same request goes again, which is safe with all of them:
 * an order carries a key that makes the second one find the first. A bank that does not answer is
 * for the visitor to know, who can choose the other one.
 */
export async function call(method, path, { body, headers = {}, onBusy = () => {}, as } = {}) {
  const request = { method, headers: { ...headers }, cache: "no-cache", referrerPolicy: "no-referrer" };
  if (body !== undefined) {
    request.headers["content-type"] = "application/json";
    request.body = JSON.stringify(body);
  }
  for (let attempt = 1; ; attempt += 1) {
    const last = attempt === TRIES;
    let answer;
    try {
      answer = await fetch(path, request);
    } catch (lost) {
      if (last) throw new Problem(0, { detail: String(lost) });
    }
    if (answer?.ok) return as === "blob" ? answer.blob() : readJson(answer);
    if (answer) {
      const problem = new Problem(answer.status, (await readJson(answer)) ?? {});
      const comeBack = answer.status === 503 && problem.code !== "provider_unavailable";
      if (!comeBack || last) throw problem;
    }
    onBusy();
    const seconds = Number(answer?.headers.get("retry-after")) || 2;
    await sleep((seconds + Math.random()) * 1000);
  }
}

async function readJson(answer) {
  const isJson = /json/.test(answer.headers.get("content-type") ?? "");
  return isJson && answer.status !== 204 ? answer.json() : null;
}
