import asyncio

import pytest


@pytest.fixture
def desktop_loop():
    with asyncio.Runner() as runner:
        yield runner.get_loop()
