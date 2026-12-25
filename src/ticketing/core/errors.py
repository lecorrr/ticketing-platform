"""What can go wrong, in words the caller can act on. `code` is part of the API."""


class TicketingError(Exception):
    code = "error"


class ConfigError(TicketingError):
    code = "config"
