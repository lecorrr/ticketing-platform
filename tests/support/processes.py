"""The program as separate processes, started the way a server starts them."""

from base64 import urlsafe_b64encode

# The bytes 0 to 31, as good a key as any here.
KEY = urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
