"""Diagnóstico da falha do gerador: captura em memória, sem dados sensíveis, só no /hacoo_teste."""
import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.hacoo import HacooError, HacooGenerator, SessionVault, _Transient
from test_force import make_app


class FakeLocator:
    def __init__(self, page, boom=False): self.page, self.boom = page, boom
    async def fill(self, v):
        if self.boom: raise TimeoutError("private-cookie-value")
    async def all_inner_texts(self): return ["Sign out", "Copy   Link", "x" * 80]
    @property
    def first(self): return self
    async def click(self, **kw): raise TimeoutError("covered")


class FakePage:
    url = "https://affiliate.hacoo.app/en-GB/promotion/link?token=SECRET#x"
    keyboard = type("K", (), {"press": AsyncMock()})()
    def locator(self, sel): return FakeLocator(self, boom=True)
    def get_by_role(self, *a, **k): return FakeLocator(self)
    async def screenshot(self, **kw): return b"\xff\xd8shot"


class Gen(HacooGenerator):
    @asynccontextmanager
    async def _page(self, state=None):
        yield FakePage(), object()
    async def _open_generator(self, page): pass


def test_failure_captures_safe_diagnostics_and_hides_cause(tmp_path):
    g = Gen(SessionVault(tmp_path / "s.enc", Fernet.generate_key().decode()))
    with pytest.raises(_Transient) as exc:
        asyncio.run(g._convert_once(5, "https://www.hacoo.pl/p/1", {"state": {}, "created": 0}))
    assert exc.value.step == "colar o link" and "private-cookie" not in str(exc.value)
    f = g.last_failure
    assert f["where"] == "affiliate.hacoo.app/en-GB/promotion/link"  # sem query nem fragmento
    assert "SECRET" not in repr({k: v for k, v in f.items() if k != "shot"})
    assert f["buttons"][1] == "Copy Link" and len(f["buttons"][2]) == 30 and f["shot"].startswith(b"\xff\xd8")


def test_hacoo_check_sends_screenshot_only_on_failure(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.store.set("hacoo_generator", True)

    async def fail(owner, url):
        app.hacoo.last_failure = {"step": "criar o link", "kind": "TimeoutError", "where": "affiliate.hacoo.app/x",
                                  "buttons": ["Sign out"], "shot": b"\xff\xd8shot"}
        raise HacooError("Conversão Hacoo falhou ou excedeu o tempo limite (fase: criar o link). Não publiquei.")

    app.hacoo.convert = AsyncMock(side_effect=fail)

    async def go():
        await app.hacoo_check()
        await app.http.aclose()

    asyncio.run(go())
    files = [m for m in app.bot.sent if m[0] == "file"]
    assert len(files) == 1 and "Fase: criar o link" in files[0][1] and "Sign out" in files[0][1]
    app.store.db.close()
