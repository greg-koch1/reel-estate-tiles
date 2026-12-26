import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aerial import common


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """The tests must work offline: any connection to another computer fails."""
    real = socket.socket.connect

    def connect(self, address):
        if isinstance(address, tuple) and address[0] not in ('127.0.0.1', '::1', 'localhost'):
            raise AssertionError(f'a test tried to reach {address[0]}')
        return real(self, address)
    monkeypatch.setattr(socket.socket, 'connect', connect)


@pytest.fixture
def two_qualities(monkeypatch):
    """As with --quality 75 85, in this process and in its workers."""
    monkeypatch.setattr(common, 'QUALITIES', common.QUALITIES)
    monkeypatch.setenv('AERIAL_QUALITY', '75')
    common.use_quality([75, 85])
