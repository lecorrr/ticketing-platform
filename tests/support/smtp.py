"""A mail server that answers what a test tells it to, for what a real one does rarely."""

import asyncio
from types import TracebackType
from typing import Self


class SmtpServer:
    """Offers neither STARTTLS nor a sign-in, and remembers every line it was sent."""

    def __init__(self) -> None:
        self.to_recipients = "250 fine"
        self.heard: list[str] = []
        self.letters = 0
        self._server: asyncio.Server | None = None

    @property
    def address(self) -> str:
        assert self._server is not None
        host, port = self._server.sockets[0].getsockname()
        return f"{host}:{port}"

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._talk, "127.0.0.1", 0)
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        assert self._server is not None
        self._server.close()

    async def _talk(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        answers = {"EHLO": "250 test", "RCPT": self.to_recipients, "QUIT": "221 bye"}
        writer.write(b"220 test\r\n")
        while line := (await reader.readline()).decode().strip():
            self.heard.append(line)
            word = line.split()[0].upper()
            if word == "DATA":
                writer.write(b"354 go on\r\n")
                await reader.readuntil(b"\r\n.\r\n")
                self.letters += 1
            writer.write(f"{answers.get(word, '250 fine')}\r\n".encode())
        writer.close()
