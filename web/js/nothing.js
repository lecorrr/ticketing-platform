// For an address that leads nowhere.
import { Problem } from "./api.js";
import { run } from "./page.js";

run(async () => {
  throw new Problem(404, {});
});
