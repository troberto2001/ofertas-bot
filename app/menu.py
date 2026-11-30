"""Menu por botões (teclado fixo + menus inline) e gestão de canais e rotas."""
from __future__ import annotations

import asyncio
import html
import logging

from telethon import Button
from telethon.errors import MessageNotModifiedError

log = logging.getLogger("ofertas.menu")

# Teclado fixo (como o do GGsoma): o texto do botão chega como mensagem.
KEYBOARD_ROWS = [
    ["📺 Canais", "🔀 Rotas"],
    ["📡 Onde o bot está"],
    ["💰 Comissões", "📊 Estado"],
    ["⚙️ Definições", "🔄 Forçar 5 últimas"],
    ["❓ Ajuda"],
]
LABELS = {label: i for i, row in enumerate(KEYBOARD_ROWS) for label in row}


def keyboard():
    return [[Button.text(label, resize=True) for label in row] for row in KEYBOARD_ROWS]


def onoff(v: bool) -> str:
    return "✅" if v else "⛔"


HOME_ROW = [Button.inline("🏠 Menu inicial", "m:home")]


def _has_home(rows) -> bool:
    def data(b):
        d = getattr(b, "data", None)
        return d if d is not None else getattr(getattr(b, "type", None), "data", None)

    return any(data(b) == b"m:home" for r in rows for b in r)


class MenuMixin:
    # ---------- origens e destinos ----------
    def source_list(self) -> list[tuple[str, str]]:
        """[(chave da origem, nome)] pela ordem em que aparecem nos menus."""
        if self.web:
            return [(n.lower(), f"t.me/{n}") for n in self.web_sources]
        return [(str(s.chat_id), s.title or str(s.chat_id)) for s in self.store.list_sources() if s.active]

    def route_summary(self) -> str:
        srcs = self.source_list()
        ds = self.ch.dests()
        if not ds:
            return "Ainda não tens canais de destino. Carrega em ➕ Adicionar canal."
        lines = []
        for d in ds:
            ins = [lbl for key, lbl in srcs if self.ch.route_on(d["uid"], key)]
            estado = "" if d["enabled"] else " (desligado)"
            lines.append(f"{onoff(d['enabled'])} <b>{html.escape(d['title'])}</b>{estado} ← " + (html.escape(", ".join(ins)) if ins else "<i>nenhuma origem</i>"))
        return "\n".join(lines)

    # ---------- vistas ----------
    def home_view(self):
        ds = self.ch.dests()
        on = [d for d in ds if d["enabled"]]
        last = self.store.count_since(86400)
        text = (
            "👋 <b>Bot de ofertas</b>\n"
            "Copio ofertas das origens, ponho o teu link e o teu código e publico nos teus canais.\n\n"
            f"{'⏸ Em pausa' if self.paused else '▶️ A correr'} · aprovação {'automática' if self.mode == 'auto' else 'manual'}\n"
            f"📺 Canais ligados: {len(on)}/{len(ds)} · 📥 Origens: {self.n_sources()}\n"
            f"📤 Últimas 24h: {last} publicações"
        )
        b = self.main_buttons()
        return text, b

    def main_buttons(self):
        return [
            [Button.inline("📺 Canais de destino", "m:ch"), Button.inline("📡 Onde o bot está", "m:bc")],
            [Button.inline("🔀 Rotas", "m:ro"), Button.inline("📥 Origens", "m:src")],
            [Button.inline("💰 Comissões", "m:com"), Button.inline("📊 Estado", "m:st")],
            [Button.inline("🔄 Forçar 5 últimas", "f:5"), Button.inline("🧪 Sem link", "g:5")],
            [Button.inline("🔎 Verificar Hacoo", "h:1"), Button.inline("⚙️ Definições", "m:set")],
            [Button.inline("❓ Ajuda", "m:help")],
        ]

    def channels_view(self):
        ds = self.ch.dests()
        rows = [[Button.inline(f"{onoff(d['enabled'])} {d['title'][:34]}", f"m:cd:{d['uid']}")] for d in ds]
        rows.append([Button.inline("➕ Adicionar canal", "m:ca")])
        rows.append([Button.inline("⬅️ Menu", "m:home")])
        text = "📺 <b>Canais de destino</b>\nToca num canal para ver de que origens recebe.\n\n" + self.route_summary()
        return text, rows

    def routes_view(self):
        ds = self.ch.dests()
        rows = [[Button.inline(f"✏️ {d['title'][:34]}", f"m:cd:{d['uid']}")] for d in ds]
        rows.append([Button.inline("⬅️ Menu", "m:home")])
        return "🔀 <b>Rotas</b> (canal ← origens)\n\n" + self.route_summary(), rows

    def channel_view(self, uid: int):
        d = self.ch.get(uid)
        if not d:
            return self.channels_view()
        srcs = self.source_list()
        rows = [
            [Button.inline(f"{onoff(self.ch.route_on(uid, key))} {lbl[:34]}", f"m:rt:{uid}:{i}")]
            for i, (key, lbl) in enumerate(srcs)
        ]
        rows.append([Button.inline("📥 Encher canal (35 últimas)", f"m:fl:{uid}")])
        rows.append([Button.inline("🧪 Testar publicação", f"m:ct:{uid}")])
        rows.append([Button.inline("⏸ Desligar canal" if d["enabled"] else "▶️ Ligar canal", f"m:ce:{uid}"),
                     Button.inline("🗑 Remover", f"m:cx:{uid}")])
        rows.append([Button.inline("⬅️ Canais", "m:ch")])
        text = (
            f"📺 <b>{html.escape(d['title'])}</b> (canal {uid}) {onoff(d['enabled'])}\n"
            "✅ = este canal recebe ofertas dessa origem; toca para ligar/desligar.\n"
            "Sem origens ligadas, o canal não recebe nada."
            + ("" if srcs else "\n\n<i>Ainda não há origens. Usa 📥 Origens.</i>")
        )
        return text, rows

    def hacoo_view(self):
        text = "🔗 <b>Conta Hacoo</b>\nA mesma conta serve para converter os links e ler as comissões."
        rows = [
            [Button.inline("🔐 Iniciar sessão", "m:hl"), Button.inline("📋 Estado", "m:he")],
            [Button.inline("🔎 Verificar conversão", "h:1"), Button.inline("🚪 Terminar sessão", "m:hs")],
            [Button.inline("⬅️ Definições", "m:set")],
        ]
        return text, rows

    def sources_view(self):
        srcs = self.source_list()
        text = "📥 <b>Origens</b>\n" + ("\n".join(f"• {html.escape(lbl)}" for _, lbl in srcs) if srcs else "Ainda não tens origens.")
        rows = [[Button.inline("➕ Adicionar origem", "m:sa"), Button.inline("🗑 Remover", "m:sd")],
                [Button.inline("⬅️ Menu", "m:home")]]
        return text, rows

    def settings_view(self):
        text = "⚙️ <b>Definições</b>"
        rows = [
            [Button.inline(f"{'⚡ Automático' if self.mode == 'auto' else '✋ Manual'} (alterar)", "m:tm")],
            [Button.inline("▶️ Retomar" if self.paused else "⏸ Pausar", "m:tp")],
            [Button.inline(f"🔔 Avisos técnicos: {'ligados' if self.s('alerts', False) else 'desligados'}", "m:ta")],
            [Button.inline(f"🌍 Tradução dos títulos: {'ligada' if self.s('translate_titles', True) else 'desligada'}", "m:tt")],
            [Button.inline(f"💰 Relatórios de comissões: {'ligados' if self.s('commissions_on', True) else 'desligados'}", "m:tc")],
            [Button.inline(f"🔑 Código: {self.code or '—'}", "m:ac"), Button.inline(f"⏱ Limite/h: {self.max_per_hour}", "m:al")],
            [Button.inline("📝 Modelo da mensagem", "m:am"), Button.inline("🕘 Últimas publicações", "m:au")],
            [Button.inline("🔗 Conta Hacoo", "m:hc")],
            [Button.inline(f"⏳ Em espera (Hacoo): {self.store.held_count()}", "m:es"), Button.inline("🐞 Problemas", "m:pb")],
            [Button.inline("⬅️ Menu", "m:home")],
        ]
        return text, rows

    # ---------- envio / edição ----------
    async def show(self, event, view, edit: bool = False) -> None:
        text, rows = view
        if not _has_home(rows) and not text.startswith("👋"):
            rows = list(rows) + [HOME_ROW]
        if edit:
            try:
                await event.edit(text, buttons=rows, parse_mode="html")
            except MessageNotModifiedError:
                pass
        else:
            msg = await event.respond(text, buttons=rows, parse_mode="html")
            mid = getattr(msg, "id", None)
            if mid:
                self.tidy_ids.append(mid)

    async def send_home(self, event) -> None:
        await event.respond("Escolhe no menu 👇", buttons=keyboard())  # teclado fixo
        await self.show(event, self.home_view())

    # ---------- arrumação do chat ----------
    async def tidy_before(self) -> None:
        """Apaga os menus anteriores do bot para ficar só o mais recente."""
        ids, self.tidy_ids = self.tidy_ids, []
        if ids:
            try:
                await self.bot.delete_messages(self.owner, ids)
            except Exception:
                log.debug("Não consegui apagar mensagens antigas", exc_info=True)

    async def tidy_user_message(self, event) -> None:
        """Apaga a mensagem que o dono enviou (toque no teclado, valor pedido...)."""
        try:
            await event.delete()
        except Exception:
            pass

    # ---------- onde o bot está ----------
    async def on_chat_action(self, event) -> None:
        """Regista canais/grupos onde o bot foi adicionado ou promovido (para a aba 📡)."""
        try:
            me = await self.bot.get_me()
            uid = getattr(event, "user_id", None)
            if uid != me.id and me.id not in (getattr(event, "user_ids", None) or []):
                return
            chat = await event.get_chat()
            from telethon import utils as tl_utils
            cid = tl_utils.get_peer_id(chat)
            known = {int(k): v for k, v in (self.s("known_chats", {}) or {}).items()}
            if getattr(event, "user_kicked", False) or getattr(event, "user_left", False):
                known.pop(cid, None)
            else:
                known[cid] = getattr(chat, "title", None) or str(cid)
            self.store.set("known_chats", {str(k): v for k, v in known.items()})
        except Exception:
            log.debug("ChatAction ignorada", exc_info=True)

    async def bot_chats_view(self):
        known = {int(k): v for k, v in (self.s("known_chats", {}) or {}).items()}
        dest_ids = {d["chat"]: d for d in self.ch.dests()}
        for d in self.ch.dests():
            known.setdefault(d["chat"], d["title"])
        me = await self.bot.get_me()
        lines, rows = [], []
        for cid, title in known.items():
            adm = ""
            try:
                perms = await self.bot.get_permissions(cid, me)
                adm = " · admin ✅" if perms.is_admin else " · sem admin ⚠️"
            except Exception:
                adm = " · sem acesso ❌"
            state = "📺 destino" if cid in dest_ids else "➖ não é destino"
            lines.append(f"• <b>{html.escape(title)}</b>{adm} · {state}")
            if cid in dest_ids:
                rows.append([Button.inline(f"🔀 Origens de {title[:28]}", f"m:cd:{dest_ids[cid]['uid']}")])
            else:
                rows.append([Button.inline(f"➕ Usar {title[:28]} como destino", f"m:ba:{cid}")])
        text = "📡 <b>Canais onde o bot está</b>\n" + ("\n".join(lines) if lines else "Ainda não vi nenhum canal. Adiciona o bot como administrador de um canal e ele aparece aqui.") + "\n\nToca em 🔀 para escolher de que origens cada canal recebe."
        return text, rows

    # ---------- teclado fixo ----------
    async def handle_label(self, event, text: str) -> bool:
        if text not in LABELS:
            return False
        if text == "📺 Canais":
            await self.show(event, self.channels_view())
        elif text == "📡 Onde o bot está":
            await self.show(event, await self.bot_chats_view())
        elif text == "🔀 Rotas":
            await self.show(event, self.routes_view())
        elif text == "💰 Comissões":
            await self.show(event, await self.commissions_view())
        elif text == "📊 Estado":
            await self.cmd_estado(event, "")
        elif text == "⚙️ Definições":
            await self.show(event, self.settings_view())
        elif text == "🔄 Forçar 5 últimas":
            await event.respond("🔄 A obter as últimas ofertas…")
            await self.force_recent(5)
        elif text == "❓ Ajuda":
            from .main import AJUDA
            await event.respond(AJUDA, parse_mode="html", buttons=self.main_buttons())
        return True

    # ---------- callbacks "m:" ----------
    async def menu_action(self, event, val: str) -> None:
        parts = val.split(":")
        act = parts[0]
        uid = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        if act == "home":
            await self.show(event, self.home_view(), edit=True)
        elif act == "bc":
            await self.show(event, await self.bot_chats_view(), edit=True)
        elif act == "ba" and len(parts) > 1 and parts[1].lstrip("-").isdigit():
            cid = int(parts[1])
            title = (self.s("known_chats", {}) or {}).get(str(cid), str(cid))
            if cid not in self.ch.dest_chats():
                self.ch.add_dest(cid, title)
            await event.answer("Canal adicionado como destino.")
            await self.show(event, await self.bot_chats_view(), edit=True)
        elif act == "ch":
            await self.show(event, self.channels_view(), edit=True)
        elif act == "ro":
            await self.show(event, self.routes_view(), edit=True)
        elif act == "cd" and uid is not None:
            await self.show(event, self.channel_view(uid), edit=True)
        elif act == "rt" and uid is not None and len(parts) > 2 and parts[2].isdigit():
            srcs = self.source_list()
            i = int(parts[2])
            if i < len(srcs):
                self.ch.toggle_route(uid, srcs[i][0])
            await event.answer("Rota atualizada.")
            await self.show(event, self.channel_view(uid), edit=True)
        elif act == "ce" and uid is not None:
            self.ch.toggle_dest(uid)
            await event.answer("Feito.")
            await self.show(event, self.channel_view(uid), edit=True)
        elif act == "fl" and uid is not None:
            d = self.ch.get(uid)
            name = html.escape(d["title"]) if d else str(uid)
            rows = [[Button.inline("✅ Sim, encher", f"m:fy:{uid}"), Button.inline("↩️ Cancelar", f"m:cd:{uid}")]]
            await self.show(event, (
                f"📥 Copiar as <b>35 últimas ofertas</b> das origens ligadas para <b>{name}</b> e publicar já?\n"
                "Cada oferta leva o teu link e código. As que já estão no canal não se repetem, por isso podes "
                "voltar a fazer isto quando quiseres.", rows), edit=True)
        elif act == "fy" and uid is not None:
            await event.answer("Começou.")
            asyncio.create_task(self.fill_channel(uid, 35))
            await self.show(event, self.channel_view(uid), edit=True)
        elif act == "ct" and uid is not None:
            d = self.ch.get(uid)
            await event.answer("A testar…")
            if d:
                try:
                    msg = await self.bot.send_message(d["chat"], "✅ Teste do bot de ofertas (podes apagar).")
                    res = f"✅ Consegui publicar em <b>{html.escape(d['title'])}</b>."
                    try:
                        await self.bot.delete_messages(d["chat"], [msg.id])
                    except Exception:
                        pass
                except Exception as exc:
                    res = (f"❌ Não consigo publicar em <b>{html.escape(d['title'])}</b>: {html.escape(str(exc) or type(exc).__name__)}\n"
                           "Adiciona o bot como administrador do canal com permissão para publicar mensagens.")
                await event.respond(res, parse_mode="html")
        elif act == "cx" and uid is not None:
            d = self.ch.get(uid)
            name = html.escape(d["title"]) if d else str(uid)
            rows = [[Button.inline("🗑 Sim, remover", f"m:cy:{uid}"), Button.inline("↩️ Não", f"m:cd:{uid}")]]
            await self.show(event, (f"Remover o canal <b>{name}</b> da lista? (Não apaga nada no Telegram.)", rows), edit=True)
        elif act == "cy" and uid is not None:
            self.ch.remove_dest(uid)
            await event.answer("Removido.")
            await self.show(event, self.channels_view(), edit=True)
        elif act == "ca":
            await event.answer()
            await self.cmd_destino(event, "")
        elif act == "src":
            await self.show(event, self.sources_view(), edit=True)
        elif act == "sa":
            await event.answer()
            self.awaiting = "fonte"
            await event.respond("📥 Envia agora o link do canal de origem (ex.: t.me/nomedocanal)." if self.web else "📥 Envia agora o link ou @ do grupo de origem.")
        elif act == "ac":
            await event.answer()
            self.awaiting = "codigo"
            await event.respond(f"🔑 Código atual: {self.code or '(vazio)'}\nEnvia o novo código.")
        elif act == "al":
            await event.answer()
            self.awaiting = "limite"
            await event.respond("⏱ Envia o máximo de publicações por hora (1 a 200).")
        elif act == "am":
            await event.answer()
            await self.cmd_modelo(event, "")
        elif act == "au":
            await event.answer()
            await self.cmd_ultimas(event, "")
        elif act == "hc":
            await self.show(event, self.hacoo_view(), edit=True)
        elif act == "hl":
            await event.answer()
            await self.cmd_hacoo_login(event, "")
        elif act == "he":
            await event.answer()
            await self.cmd_hacoo_estado(event, "")
        elif act == "hs":
            await event.answer()
            await self.cmd_hacoo_sair(event, "")
        elif act == "sd":
            await event.answer()
            await self.cmd_remover(event, "")
        elif act == "st":
            await event.answer()
            await self.cmd_estado(event, "")
        elif act == "set":
            await self.show(event, self.settings_view(), edit=True)
        elif act == "tm":
            self.store.set("mode", "manual" if self.mode == "auto" else "auto")
            await self.show(event, self.settings_view(), edit=True)
        elif act == "tp":
            self.store.set("paused", not self.paused)
            await self.show(event, self.settings_view(), edit=True)
        elif act == "ta":
            self.store.set("alerts", not self.s("alerts", False))
            await self.show(event, self.settings_view(), edit=True)
        elif act == "tt":
            self.store.set("translate_titles", not self.s("translate_titles", True))
            await self.show(event, self.settings_view(), edit=True)
        elif act == "tc":
            self.store.set("commissions_on", not self.s("commissions_on", True))
            await self.show(event, self.settings_view(), edit=True)
        elif act == "es":
            await event.answer()
            await self.cmd_espera(event, "")
        elif act == "pb":
            await event.answer()
            await self.cmd_problemas(event, "")
        elif act == "com":
            await self.show(event, await self.commissions_view(), edit=True)
        elif act == "cn":
            await event.answer("A ler o relatório da Hacoo…")
            await self.commission_now(manual=True)
            await self.show(event, await self.commissions_view(), edit=True)
        elif act == "cdg":
            await event.answer("A diagnosticar…")
            await self.commission_diagnose()
        elif act == "help":
            await event.answer()
            from .main import AJUDA
            await event.respond(AJUDA, parse_mode="html", buttons=self.main_buttons())
        else:
            await event.answer("Opção desconhecida.")
