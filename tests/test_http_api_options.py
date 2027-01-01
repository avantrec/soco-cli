"""Tests for the command line options of the HTTP API server."""

import sys

import pytest

from soco_cli import http_api


@pytest.fixture
def serve(monkeypatch):
    """Start the server with the supplied options; returns where it listens"""

    def _serve(*options):
        listens = []
        monkeypatch.setattr(
            http_api.uvicorn,
            "run",
            lambda app, **kwargs: listens.append((kwargs["host"], kwargs["port"])),
        )
        monkeypatch.setattr(sys, "argv", ["sonos-http-api-server"] + list(options))
        with pytest.raises(SystemExit) as finished:
            http_api.main()
        assert finished.value.code == 0
        return listens[0]

    for name in ("HOST", "PORT", "USE_LOCAL", "MACRO_FILE"):
        # Restores the values that the options change
        monkeypatch.setattr(http_api, name, getattr(http_api, name, None), False)
    monkeypatch.setattr(http_api, "MACROS", {})
    monkeypatch.setattr(http_api.logging.getLogger(), "handlers", [])
    monkeypatch.setattr(http_api, "get_speaker", lambda *_: (None, ""))
    monkeypatch.setattr(http_api, "get_all_speaker_names", lambda: [])
    return _serve


def test_listens_on_all_addresses_by_default(serve):
    assert serve() == ("0.0.0.0", 8000)


def test_host(serve):
    assert serve("--host", "127.0.0.1") == ("127.0.0.1", 8000)


def test_host_and_port(serve):
    assert serve("--host", "::1", "-p", "51000") == ("::1", 51000)
