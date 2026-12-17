import contextlib
import socket

import httpx
import pytest
from fastapi import FastAPI

from parking_bot.loadtest.servers import free_port, serve


def test_serve_answers_on_a_local_port_and_stops():
    app = FastAPI()
    app.get("/ping")(lambda: {"pong": True})

    with serve(app) as url:
        assert url.startswith("http://127.0.0.1:")
        assert httpx.get(f"{url}/ping").json() == {"pong": True}

    with pytest.raises(httpx.HTTPError):
        httpx.get(f"{url}/ping", timeout=1)


def test_free_port_gives_a_port_that_can_be_bound():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", free_port()))


def test_serve_reports_a_server_that_did_not_start():
    @contextlib.asynccontextmanager
    async def lifespan(app):
        raise RuntimeError("boom")
        yield

    with pytest.raises(RuntimeError, match="did not start"), serve(FastAPI(lifespan=lifespan)):
        pass
