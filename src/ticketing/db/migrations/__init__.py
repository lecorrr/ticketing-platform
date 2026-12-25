"""Schema changes, in order. `upgrade` is what the deploy runs before the new version starts."""

# A migration that cannot get its lock gives up instead of queueing every request behind it.
LOCK_TIMEOUT = "5s"
