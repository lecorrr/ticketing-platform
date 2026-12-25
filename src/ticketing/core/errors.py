"""What can go wrong, in words the caller can act on. `code` is part of the API."""

from collections.abc import Sequence


class TicketingError(Exception):
    code = "error"


class ConfigError(TicketingError):
    code = "config"


class InvalidRequestError(TicketingError):
    code = "invalid_request"


class AuthenticationError(TicketingError):
    code = "unauthenticated"


class PermissionDeniedError(TicketingError):
    code = "forbidden"


class SecondFactorNeededError(PermissionDeniedError):
    """The action moves money or cannot be undone, and the session has no fresh second factor."""

    code = "second_factor_needed"


class NotFoundError(TicketingError):
    code = "not_found"


class ConflictError(TicketingError):
    code = "conflict"


class PlacesTakenError(ConflictError):
    code = "places_taken"

    def __init__(self, places: Sequence[int]) -> None:
        super().__init__("some of these places have just been taken")
        self.places = tuple(places)


class SoldOutError(ConflictError):
    code = "sold_out"


class BuyerLimitError(ConflictError):
    """This buyer has as many places as the organiser allows one person."""

    code = "buyer_limit"


class SaleClosedError(ConflictError):
    code = "sale_closed"


class PassNeededError(PermissionDeniedError):
    """The event has a waiting room, and this visitor has not been let in."""

    code = "pass_needed"


class TooManyRequestsError(TicketingError):
    code = "too_many_requests"

    def __init__(self, message: str, *, retry_after_s: int) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class UnavailableError(TicketingError):
    """Something this program depends on does not answer. Trying again later may help."""

    code = "try_again"


class BusyError(UnavailableError):
    """Nothing is broken, there are only too many people at once. The same request can come again
    in a few seconds."""

    code = "busy"


class ProviderUnavailableError(UnavailableError):
    """A provider did not answer, so nobody knows whether it did what it was asked."""

    code = "provider_unavailable"


class ProviderBusyError(ProviderUnavailableError):
    """A provider is there and wants fewer requests from us."""


class ProviderRejectedError(TicketingError):
    """A provider answered no. Asking again would get the same answer."""

    code = "provider_rejected"
