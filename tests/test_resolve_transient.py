"""Falha temporária do encurtador (503/timeout) != "loja não suportada": a oferta espera."""
import asyncio

import httpx

from app import links
from app.main import Job
from app.parser import parse
from test_force import handler as normal_handler, make_app


def job(n=1):
    return Job(0, 200 + n, parse(f"Tenis {n}\n25€", [f"https://c.onlyaff.app/AAA{n}"]), web=True,
               origin=f"https://t.me/canal/{200 + n}")


def down(req):
    if req.url.host == "c.onlyaff.app":
        return httpx.Response(503, text="upstream connect error")
    return normal_handler(req)


def timeout(req):
    if req.url.host == "c.onlyaff.app":
        raise httpx.ConnectTimeout("t")
    return normal_handler(req)


def setup(tmp_path, monkeypatch, h):
    monkeypatch.setattr(links, "RESOLVE_RETRY_DELAY", 0)
    app = make_app(tmp_path, monkeypatch)
    app.store.set("mode", "auto")
    app.http = httpx.AsyncClient(transport=httpx.MockTransport(h))
    return app


def test_outage_holds_offer_and_recovers_on_next_post(tmp_path, monkeypatch):
    for h in (down, timeout):
        app = setup(tmp_path / h.__name__, monkeypatch, h) if (tmp_path / h.__name__).mkdir() is None else None

        async def run():
            await app.process(job(1))
            assert app.store.held_count() == 1 and app.store.recent(10) == []
            sent = " ".join(m[1] for m in app.bot.sent)
            assert "Loja não suportada" not in sent and "em espera" in sent
            await app.http.aclose()
            app.http = httpx.AsyncClient(transport=httpx.MockTransport(normal_handler))  # serviço voltou
            assert await app.drain_held(manual=True) == 1
            assert app.store.held_count() == 0 and app.store.recent(10)[0]["title"].startswith("Tenis 1")
            await app.http.aclose()

        asyncio.run(run())
        app.store.db.close()


def test_retry_inside_resolve_survives_a_single_blip(tmp_path, monkeypatch):
    calls = {"n": 0}

    def flaky(req):
        if req.url.host == "c.onlyaff.app":
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(503)
        return normal_handler(req)

    app = setup(tmp_path, monkeypatch, flaky)
    asyncio.run(app.process(job(2)))
    assert calls["n"] == 2 and app.store.held_count() == 0 and len(app.store.recent(10)) == 1
    asyncio.run(app.http.aclose())
    app.store.db.close()


def test_genuinely_unsupported_link_is_still_reported_and_not_held(tmp_path, monkeypatch):
    def other(req):
        if req.url.host == "c.onlyaff.app":
            return httpx.Response(302, headers={"location": "https://www.amazon.es/dp/1"})
        if req.url.host == "www.amazon.es":
            return httpx.Response(200, text="ok")
        return normal_handler(req)

    app = setup(tmp_path, monkeypatch, other)
    asyncio.run(app.process(job(3)))
    assert app.store.held_count() == 0
    assert any("Loja não suportada" in m[1] for m in app.bot.sent)
    asyncio.run(app.http.aclose())
    app.store.db.close()
