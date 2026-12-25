// Somebody was invited to work for an organiser and chooses a password.
import { call, Problem } from "./api.js";
import { h, run, whatWentWrong } from "./page.js";
import { say } from "./text.js";

run(async (main) => {
  const invitation = location.hash.slice(1);
  if (!invitation) throw new Problem(404, {});
  const input = h("input", {
    name: "password",
    type: "password",
    autocomplete: "new-password",
    minlength: 15,
    maxlength: 128,
    required: true,
  });
  const shown = h("input", {
    type: "checkbox",
    onchange: () => {
      input.type = shown.checked ? "text" : "password";
    },
  });
  const note = h("p.note", { role: "alert" });
  const button = h("button.main", { type: "submit" }, say("save"));

  async function submit(event) {
    event.preventDefault();
    note.textContent = "";
    button.disabled = true;
    try {
      await call("POST", "/v1/staff/invitations/accept", {
        body: { invitation, password: input.value },
      });
      main.replaceChildren(h("h1", {}, say("invitationTitle")), h("p.note.good", {}, say("invitationDone")));
    } catch (error) {
      if (!(error instanceof Problem)) throw error;
      button.disabled = false;
      note.textContent = error.status === 401 ? say("invitationOld") : explain(error);
    }
  }

  main.replaceChildren(
    h("h1", {}, say("invitationTitle")),
    h(
      "form.narrow",
      { onsubmit: submit },
      h("p", {}, say("invitationHint")),
      h("label", {}, say("password"), input),
      h("label.check", {}, shown, say("show")),
      note,
      button,
    ),
  );
});

/** What is wrong with a password is said by the server, which knows the rules. */
function explain(error) {
  return error.code === "invalid_request" ? error.message : whatWentWrong(error);
}
