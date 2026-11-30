"""Relatórios de comissões: a cada 30 min (só se houver) e total do dia à meia-noite (Lisboa)."""
from __future__ import annotations

import asyncio
import html
import io
import logging
from datetime import timedelta

from telethon import Button

from . import commissions as cm
from .hacoo import HacooError, LoginRequired

log = logging.getLogger("ofertas.reports")


class ReportsMixin:
    @property
    def currency(self) -> str:
        return self.s("currency", "USD")

    async def _fetch_and_store(self) -> list[dict]:
        """Lê o relatório e guarda as encomendas. Devolve as novas. A 1.ª leitura é só ponto de partida."""
        raw = await self.hacoo.fetch_orders(self.owner)
        rows = [r for r in (cm.normalize(x) for x in raw) if r]
        baseline = not self.s("commissions_baseline", False)
        new = self.store.upsert_orders(rows, baseline=baseline)
        if baseline:
            self.store.set("commissions_baseline", True)
            # não enviar o total de "ontem" no primeiro arranque
            self.store.set("commissions_daily_sent", (cm.now_lisbon().date() - timedelta(days=1)).isoformat())
        return new

    async def commission_tick(self, slot=None) -> str | None:
        """Uma volta: lê, e envia o relatório do período se houver comissão nova; à meia-noite, o total do dia."""
        slot = slot or cm.now_lisbon()
        today = cm.now_lisbon().date()
        sent = None
        if self.s("commissions_on", True):
            await self._fetch_and_store()
            since_ms = int((slot - timedelta(days=3)).timestamp() * 1000)
            fresh = self.store.unreported_orders(since_ms)
            total = sum(o["amount"] for o in fresh)
            if fresh and total > 0:
                s_ms, e_ms = cm.day_bounds_ms(today)
                day_total, day_n = self.store.orders_total(s_ms, e_ms)
                cur = self._cur(fresh)
                sent = (
                    f"💰 <b>Comissões {cm.window_label(slot)}</b>\n"
                    f"{len(fresh)} encomenda(s): <b>+{cm.money(total, cur)}</b>\n"
                    f"Total de hoje até agora: {cm.money(day_total, cur)} ({day_n} encomendas)"
                )
                await self.notify(sent, always=True)
                self.store.mark_reported([o["order_no"] for o in fresh])
        yesterday = today - timedelta(days=1)
        if self.s("commissions_daily_sent") != yesterday.isoformat() and self.s("commissions_baseline", False):
            s_ms, e_ms = cm.day_bounds_ms(yesterday)
            total, n = self.store.orders_total(s_ms, e_ms)
            await self.notify(
                f"🌙 <b>Total de comissões de {yesterday:%d/%m}</b>\n<b>{cm.money(total, self.currency)}</b> em {n} encomenda(s).",
                always=True,
            )
            self.store.set("commissions_daily_sent", yesterday.isoformat())
        return sent

    def _cur(self, orders: list[dict]) -> str:
        return self.currency  # o saldo é sempre em USD (ou a moeda escolhida em /comissoes moeda)

    async def commission_loop(self) -> None:
        while True:
            slot = cm.next_slot(cm.now_lisbon())
            await asyncio.sleep(max(1.0, (slot - cm.now_lisbon()).total_seconds()))
            try:
                if self.hacoo.vault.path.exists() or self.hacoo.auto_login:
                    await asyncio.wait_for(self.commission_tick(slot), timeout=240)
            except LoginRequired:
                log.warning("Comissões: sessão Hacoo ausente; /hacoo_login ou credenciais no .env.")
                self.recent_alerts.append((cm.now_lisbon().timestamp(), "Comissões: sessão Hacoo ausente ou expirada."))
            except HacooError as exc:
                log.warning("Comissões: %s", exc)
                self.recent_alerts.append((cm.now_lisbon().timestamp(), str(exc)))
            except Exception:
                log.exception("Erro no relatório de comissões")

    async def commission_now(self, manual: bool = False) -> None:
        try:
            await self._fetch_and_store()
        except (HacooError, LoginRequired) as exc:
            self.recent_alerts.append((cm.now_lisbon().timestamp(), str(exc) or "Sessão Hacoo ausente ou expirada."))
            await self.bot.send_message(self.owner, "⚠️ " + html.escape(str(exc) or "Sessão Hacoo ausente ou expirada (usa /hacoo_login)."), parse_mode="html")

    async def commissions_view(self):
        today = cm.now_lisbon().date()
        s, e = cm.day_bounds_ms(today)
        t_cents, t_n = self.store.orders_total(s, e)
        s, e = cm.day_bounds_ms(today - timedelta(days=1))
        y_cents, y_n = self.store.orders_total(s, e)
        on = self.s("commissions_on", True)
        text = (
            "💰 <b>Comissões</b>\n"
            f"Hoje: <b>{cm.money(t_cents, self.currency)}</b> ({t_n} encomendas)\n"
            f"Ontem: {cm.money(y_cents, self.currency)} ({y_n})\n\n"
            f"Relatório a cada 30 min (só se houver comissão): {'ligado' if on else 'desligado'}\n"
            "Total do dia: à meia-noite (hora de Lisboa).\n"
            "<i>Valores em USD lidos do relatório da Hacoo; encomendas canceladas não contam.</i>"
        )
        rows = [
            [Button.inline("🔄 Atualizar agora", "m:cn"), Button.inline("🔬 Diagnóstico", "m:cdg")],
            [Button.inline(f"{'⏸ Desligar' if on else '▶️ Ligar'} relatórios", "m:tc")],
            [Button.inline("⬅️ Menu", "m:home")],
        ]
        return text, rows

    async def commission_diagnose(self) -> None:
        """O que a página devolve (só caminhos e nomes de campos) e uma captura, para afinar a leitura."""
        self.hacoo.last_failure = None
        self.hacoo.last_reports = None
        try:
            await self._fetch_and_store()
            info = self.hacoo.last_reports or {}
            await self.bot.send_message(
                self.owner,
                "🔬 <b>Relatório lido</b>\n"
                f"Chamadas: {html.escape(', '.join(info.get('paths', [])) or '—')}\n"
                f"Linhas: {info.get('n', 0)}\n"
                f"Campos: {html.escape(', '.join(info.get('fields', [])) or '—')}"
                f"\nEstados vistos: {html.escape(', '.join(f'{s or chr(8212)} ({n})' for s, n in self.store.status_counts()) or '—')}",
                parse_mode="html",
            )
        except (HacooError, LoginRequired) as exc:
            await self.bot.send_message(self.owner, "❌ " + html.escape(str(exc) or "Sessão Hacoo ausente ou expirada."), parse_mode="html")
            fail = self.hacoo.last_failure
            if fail and fail.get("shot"):
                shot = io.BytesIO(fail["shot"])
                shot.name = "hacoo-relatorio.jpg"
                await self.bot.send_file(
                    self.owner, shot,
                    caption=(f"Captura do relatório (só tu a vês). Fase: {fail['step']} · {fail['where']} · "
                             f"botões: {', '.join(fail['buttons']) or '(nenhum)'}")[:1000],
                )

    # ---------- comandos ----------
    async def cmd_comissoes(self, event, arg):
        a = (arg or "").strip().lower()
        if a.startswith("moeda"):
            sym = arg.strip()[5:].strip()
            if sym:
                self.store.set("currency", sym[:6])
                await event.respond(f"Moeda: {sym[:6]}")
                return
        if a == "agora":
            await event.respond("A ler o relatório da Hacoo…")
            await self.commission_now(manual=True)
        elif a in ("diagnostico", "diagnóstico"):
            await self.commission_diagnose()
            return
        elif a in ("ligar", "desligar"):
            self.store.set("commissions_on", a == "ligar")
        await self.show(event, await self.commissions_view())

    async def cmd_avisos(self, event, arg):
        a = (arg or "").strip().lower()
        if a in ("ligar", "desligar"):
            self.store.set("alerts", a == "ligar")
        on = bool(self.s("alerts", False))
        await event.respond(
            f"🔔 Avisos técnicos (erros, recuperações, reinícios): <b>{'ligados' if on else 'desligados'}</b>. "
            "As comissões chegam sempre. /avisos ligar · /avisos desligar · /problemas",
            parse_mode="html",
        )

    async def cmd_problemas(self, event, arg):
        if not self.recent_alerts:
            await event.respond("Sem problemas registados desde o último arranque.")
            return
        from datetime import datetime
        lines = [f"{datetime.fromtimestamp(ts, cm.TZ):%d/%m %H:%M} · {txt[:160]}" for ts, txt in list(self.recent_alerts)[-10:]]
        await event.respond("🐞 <b>Últimos problemas</b>\n" + html.escape("\n".join(lines)), parse_mode="html")

    async def cmd_canais(self, event, arg):
        await self.show(event, self.channels_view())

    async def cmd_rotas(self, event, arg):
        await self.show(event, self.routes_view())

    async def cmd_menu(self, event, arg):
        await self.send_home(event)
