import asyncio
from datetime import datetime, timedelta

from test_force import make_app

from app import commissions as cm
from app.hacoo import LoginRequired


class Ev:
    def __init__(self):
        self.out = []

    async def respond(self, text, **kw):
        self.out.append(text)

    async def edit(self, text, **kw):
        self.out.append(text)

    async def answer(self, *a, **kw):
        pass


def test_alerts_off_by_default_and_commission_always(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.store.set("alerts", False)
    asyncio.run(app.notify("erro qualquer"))
    assert app.bot.sent == []
    assert len(app.recent_alerts) == 1
    asyncio.run(app.notify("💰 comissão", always=True))
    assert len(app.bot.sent) == 1


def test_routes_and_targets(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    d1 = app.ch.dests()[0]["uid"]
    d2 = app.ch.add_dest(-100456, "Canal 2")["uid"]
    assert {d["uid"] for d in app.ch.targets("y")} == {d1, d2}
    app.ch.toggle_route(d2, "y")  # canal 2 deixa de receber de Y
    assert {d["uid"] for d in app.ch.targets("y")} == {d1}
    assert {d["uid"] for d in app.ch.targets("z")} == {d1, d2}
    app.ch.toggle_dest(d1)
    assert {d["uid"] for d in app.ch.targets("z")} == {d2}
    app.ch.remove_dest(d2)
    assert app.ch.targets("z") == []


def test_menu_callbacks(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    ev = Ev()
    asyncio.run(app.menu_action(ev, "ch"))
    asyncio.run(app.menu_action(ev, "cd:1"))
    asyncio.run(app.menu_action(ev, "rt:1:0"))
    assert not app.ch.route_on(1, "canal")
    asyncio.run(app.menu_action(ev, "ta"))
    assert app.s("alerts", False) is False  # estava True nos testes -> desligou
    assert ev.out


def test_label_dispatch(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    ev = Ev()
    assert asyncio.run(app.handle_label(ev, "📺 Canais"))
    assert not asyncio.run(app.handle_label(ev, "olá"))


def test_commission_parse_and_money():
    obj = {"data": {"list": [{"orderNo": "A1", "createTime": 1700000000000, "commissionAmount": 1234, "orderStatus": 1}]}}
    rows = [cm.normalize(r) for r in cm.extract_orders(obj)]
    assert rows[0]["order_no"] == "A1" and rows[0]["amount"] == 1234
    assert cm.money(123456) == "US$1,234.56"


def _order(no, cents, ms):
    return {"orderNo": no, "createTime": ms, "commissionAmount": cents, "orderStatus": 1}


def test_commission_tick_baseline_then_report_then_silence(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    now_ms = int(cm.now_lisbon().timestamp() * 1000)
    calls = {"rows": [_order("O1", 500, now_ms)]}

    async def fake(owner):
        return calls["rows"]

    monkeypatch.setattr(app.hacoo, "fetch_orders", fake)
    asyncio.run(app.commission_tick())  # 1.ª leitura: só ponto de partida
    assert not [m for k, m, _ in app.bot.sent if "Comissões" in str(m)]
    asyncio.run(app.commission_tick())  # nada de novo -> não envia
    assert not [m for k, m, _ in app.bot.sent if "Comissões" in str(m)]
    calls["rows"] = [_order("O1", 500, now_ms), _order("O2", 250, now_ms), _order("O3", 0, now_ms)]
    asyncio.run(app.commission_tick())
    msgs = [m for k, m, _ in app.bot.sent if "Comissões" in str(m)]
    assert len(msgs) == 1 and "2.50" in msgs[0]
    asyncio.run(app.commission_tick())  # já reportado -> silêncio
    assert len([m for k, m, _ in app.bot.sent if "Comissões" in str(m)]) == 1


def test_commission_login_failure_is_not_sent_without_alerts(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)

    async def boom(owner):
        raise LoginRequired()

    monkeypatch.setattr(app.hacoo, "fetch_orders", boom)
    try:
        asyncio.run(app.commission_tick())
    except LoginRequired:
        pass
    assert app.bot.sent == []


def test_buttons_set_code_and_limit_without_commands(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    ev = Ev()
    asyncio.run(app.menu_action(ev, "ac"))
    assert app.awaiting == "codigo"
    ev.raw_text = "NOVO99"
    asyncio.run(app._dispatch_command(ev))
    assert app.code == "NOVO99" and app.awaiting is None
    asyncio.run(app.menu_action(ev, "al"))
    ev.raw_text = "7"
    asyncio.run(app._dispatch_command(ev))
    assert app.max_per_hour == 7
    asyncio.run(app.menu_action(ev, "hc"))


def test_home_button_everywhere_and_tidy(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    from app.menu import _has_home

    class Bot2(type(app.bot)):
        async def get_me(self):
            class M: id = 9
            return M()

        async def get_permissions(self, c, me):
            class P: is_admin = True
            return P()

        async def delete_messages(self, to, ids):
            self.deleted = ids

    app.bot = Bot2()
    ev = Ev()
    sent = []

    async def respond(text, buttons=None, **kw):
        sent.append(buttons)
        class Msg: id = 77
        return Msg()

    ev.respond = respond
    asyncio.run(app.show(ev, app.settings_view()))
    assert _has_home(sent[0]) and app.tidy_ids == [77]
    asyncio.run(app.show(ev, app.hacoo_view()))
    assert _has_home(sent[1])
    text, rows = asyncio.run(app.bot_chats_view())
    assert "Canais onde o bot está" in text
    asyncio.run(app.tidy_before())
    assert app.bot.deleted == [77, 77] and app.tidy_ids == []


def test_canceled_orders_do_not_count():
    r = cm.normalize({"orderNo": "C1", "createTime": 1700000000000, "commissionAmount": 900, "orderStatus": "Canceled"})
    assert r["amount"] == 0
    r = cm.normalize({"orderNo": "C2", "createTime": 1700000000000, "commissionAmount": 900, "orderStatus": "Settled"})
    assert r["amount"] == 900


def test_dest_publish_failure_is_reported_even_with_alerts_off(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.store.set("alerts", False)
    app.ch.add_dest(-100777, "Canal 2")
    orig = app.bot.send_message

    async def send(to, text, **kw):
        if to == -100777:
            raise RuntimeError("CHAT_ADMIN_REQUIRED")
        return await orig(to, text, **kw)

    app.bot.send_message = send
    payload = {"web": True, "chat_id": 0, "msg_id": 1, "origin": "https://t.me/canal/1", "key": "k1",
               "values": {"titulo": "T", "link": "https://x"}, "src": "canal"}
    asyncio.run(app._publish(payload))
    errs = [m for k, m, _ in app.bot.sent if "Canal 2" in str(m) and "Falhou" in str(m)]
    assert len(errs) == 1


def test_fill_channel_publishes_once_and_can_repeat(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    object.__setattr__(app.cfg, "min_interval", 0)
    d2 = app.ch.add_dest(-100999, "Canal 2")["uid"]
    asyncio.run(app.fill_channel(d2, 35))
    to2 = [k for k, c, kw in app.bot.sent if k == "file"]
    assert len(to2) == 7  # as 7 ofertas do canal de teste, só no canal 2
    sent_before = len(app.bot.sent)
    asyncio.run(app.fill_channel(d2, 35))  # 2.ª vez: nada se repete
    new = app.bot.sent[sent_before:]
    assert not [x for x in new if x[0] == "file"]
    assert any("já lá estavam" in str(x[1]) for x in new)
    # o canal 1 não foi tocado e o limite por hora do canal 2 não ficou gasto
    assert app.store.count_since_dest(3600, "@%d" % d2) == 0
