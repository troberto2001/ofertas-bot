"""Bot de ofertas: lê ofertas, converte o link para o teu e publica no teu canal.

Dois modos (variável MODE no .env):

  web      (por omissão) SEM conta. Lê canais PÚBLICOS pela pré-visualização web
           (t.me/s/canal) e publica com o bot, que tem de ser administrador do
           teu canal de destino. Ninguém no canal de origem dá por nada.
           Sem emojis premium (um bot normal não os pode enviar).

  account  Usa a tua conta (userbot) para ler grupos/canais, mesmo privados, e
           publicar (com emojis premium, se a conta tiver Premium).

Em ambos há um bot de controlo (BotFather) que só responde a ti.
"""
from __future__ import annotations

import asyncio
import collections
import html
import io
import logging
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime

from telethon import Button, TelegramClient, errors, events, utils
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import MessageEntityCustomEmoji

from . import links, render, webfeed
from .channels import Channels
from .config import Config
from .hacoo import HacooError, HacooGenerator, SessionVault
from .links import UA
from .menu import MenuMixin
from .reports import ReportsMixin
from .parser import Offer, find_urls, parse
from .title_translation import translate_product_title
from .store import Store
from .watchdog import Watchdog

log = logging.getLogger("ofertas")

HELD_MAX_AGE_SEC = 6 * 3600   # ofertas em espera expiram (já podem estar desatualizadas)
HACOO_DOWN_SEC = 120          # após uma falha, os posts seguintes esperam em vez de repetir logo o login
FILL_DEDUP_HOURS = 24 * 365  # "encher canal" não repete ofertas durante um ano
NOTICE_COOLDOWN_SEC = 1800  # o mesmo aviso de falha não se repete antes de 30 min

AJUDA = """<b>Comandos</b>

<b>Estado</b>
/estado – resumo do bot
/ultimas – últimas publicações
/exemplo – FORÇAR: mostra as 5 ofertas mais recentes da origem (ou /exemplo 10)
/teste – igual, mas SEM link (para testar formato, imagem e permissões do canal)
/pausar · /retomar – parar/continuar

<b>Publicação</b>
/manual – cada oferta chega aqui para aprovares
/auto – publica sozinho
/codigo CODIGO – muda o teu código de desconto
/modelo – ver/mudar o modelo da mensagem
/linkmodelo LINK – cola um link teu da loja (gerado na tua conta)
/hacoo_login – ligar o gerador Hacoo (email e palavra-passe, só em privado)
/hacoo_estado · /hacoo_sair – ver sessão / apagar sessão local
/hacoo_teste – VERIFICAR: a conta Hacoo está ligada e a converter? (não publica nada; aceita um link)
/espera – ofertas à espera do Hacoo (repetem sozinhas no próximo post) · /espera agora · /espera limpar
/traducao ligar|desligar – traduzir os títulos de espanhol para português (ligada por omissão)
/hacoo_modelo – voltar explicitamente ao método /linkmodelo
/cancelar – cancelar o pedido de credenciais
/limite N – máximo de publicações por hora

<b>Canais, rotas e comissões</b>
/inicio – abre o menu (o resto faz-se por botões) · /menu · /canais – canais de destino (ligar, desligar, adicionar, remover)
/rotas – que origens alimentam cada canal (toca no canal para ligar/desligar origens)
/comissoes – total de hoje · /comissoes agora · /comissoes diagnostico · /comissoes moeda $
/avisos ligar|desligar – avisos técnicos (desligados por omissão; as comissões chegam sempre) · /problemas – últimos erros

<b>Origem e destino</b>
/adicionar t.me/canal – canal público a copiar (modo web) ou grupo (modo conta)
/fontes – ver fontes · /remover – tirar uma fonte
/destino @canal – ADICIONA um canal de destino (o bot tem de ser administrador)
/recarregar – recarregar o ficheiro rules.json

<i>Só modo conta:</i> /escolher (botões), /topico ID_FONTE ID_TOPICO"""


@dataclass
class Job:
    chat_id: int
    msg_id: int
    offer: Offer
    photo_url: str | None = None
    web: bool = False
    origin: str = ""

    @property
    def src(self) -> str:
        return Channels.src_of(self.web, self.chat_id, self.origin)


def msg_link(chat_id: int, msg_id: int) -> str:
    s = str(chat_id)
    if s.startswith("-100"):
        return f"https://t.me/c/{s[4:]}/{msg_id}"
    return f"(grupo {chat_id}, mensagem {msg_id})"


def collect_urls(m) -> list[str]:
    urls: list[str] = []
    for e in m.entities or []:
        u = getattr(e, "url", None)
        if u:
            urls.append(u)
    markup = getattr(m, "reply_markup", None)
    for row in getattr(markup, "rows", None) or []:
        for b in getattr(row, "buttons", None) or []:
            u = getattr(b, "url", None)
            if u:
                urls.append(u)
    return find_urls(m.raw_text or "", urls)


def topic_of(m) -> int:
    """ID do tópico de um fórum (1 = geral)."""
    rt = getattr(m, "reply_to", None)
    if rt and getattr(rt, "forum_topic", False):
        return rt.reply_to_top_id or rt.reply_to_msg_id or 1
    return 1


class App(MenuMixin, ReportsMixin):
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.web = cfg.mode == "web"
        self.store = Store(cfg.db_path)
        self.ch = Channels(self.store)
        self.recent_alerts: collections.deque = collections.deque(maxlen=20)
        self.client = None if self.web else TelegramClient(cfg.user_session, cfg.api_id, cfg.api_hash)
        self.bot = TelegramClient(cfg.bot_session, cfg.api_id, cfg.api_hash)
        self.http = links.make_client()
        self.queue: asyncio.Queue[Job] = asyncio.Queue()
        self.owner: int = cfg.owner_id or 0
        self.premium = False
        self.awaiting: str | None = None
        self.tidy_ids: list[int] = []
        self.dest_fail_ts: dict[int, float] = {}
        self.fill_running = False
        self._fill_result: str | None = None
        self.idle_alerted = False
        self.warned_template = False
        self.web_fail: dict[str, int] = {}
        self.started = time.time()
        self.watchdog = Watchdog(
            cfg.data_dir / "heartbeat",
            is_connected=self.bot.is_connected,
            web_expected=lambda: self.web and not self.paused and bool(self.web_sources),
            web_poll_sec=cfg.web_poll_sec,
        )
        creds = (cfg.hacoo_email, cfg.hacoo_password) if cfg.hacoo_email and cfg.hacoo_password else None
        self.hacoo = HacooGenerator(SessionVault(cfg.data_dir / "hacoo-session.enc", cfg.hacoo_session_key), creds)
        self._notice_at: dict[str, float] = {}
        self.hacoo_step = None
        self.hacoo_email = None
        self.hacoo_deadline = 0.0
        self.hacoo_timer = None
        self.command_lock = asyncio.Lock()
        self.process_lock = asyncio.Lock()
        self.hacoo_down_until = 0.0
        self.publish_lock = asyncio.Lock()

    # ---------- definições ----------
    def s(self, key: str, default=None):
        return self.store.get(key, default)

    @property
    def template(self) -> str:
        return self.s("template", render.DEFAULT_TEMPLATE)

    @property
    def code(self) -> str:
        return self.s("code", self.cfg.default_code)

    @property
    def mode(self) -> str:
        return self.s("mode", "manual")

    @property
    def paused(self) -> bool:
        return bool(self.s("paused", False))

    @property
    def max_per_hour(self) -> int:
        return int(self.s("max_per_hour", self.cfg.max_per_hour))

    @property
    def web_sources(self) -> list[str]:
        return list(self.s("web_sources", []))

    def n_sources(self) -> int:
        return len(self.web_sources) if self.web else len(self.store.list_sources())

    # ---------- avisos ----------
    async def notify(self, text: str, always: bool = False, **kw) -> None:
        """Aviso técnico ao dono. Desligado por omissão (/avisos ligar); fica em /problemas.
        Só as comissões e os pedidos explícitos do dono passam sempre."""
        if not always and not self.s("alerts", False):
            self.recent_alerts.append((time.time(), re.sub(r"<[^>]+>", "", text)))
            log.info("Aviso suprimido (avisos desligados): %s", text[:100].replace("\n", " "))
            return
        try:
            await self.bot.send_message(self.owner, text, parse_mode="html", **kw)
        except Exception as e:  # o dono ainda não abriu o bot, etc.
            log.warning("Aviso via bot falhou: %s", e)
            if self.client:
                try:
                    await self.client.send_message("me", re.sub(r"<[^>]+>", "", text))
                except Exception:
                    log.exception("Não consegui avisar o dono")

    # ---------- arranque ----------
    async def start(self) -> None:
        tasks = []
        if not self.web:
            await self.client.connect()
            if not await self.client.is_user_authorized():
                raise SystemExit("Conta não autenticada. Corre: botctl login")
            me = await self.client.get_me()
            if getattr(me, "bot", False):
                raise SystemExit(
                    "A sessão está ligada a um BOT (usaste o token no login). "
                    "Apaga data/user.session e faz 'botctl login' com um número de telemóvel."
                )
            self.premium = bool(getattr(me, "premium", False))
            if not self.owner:
                self.owner = me.id
            self.client.add_event_handler(self.on_source_message, events.NewMessage())
            tasks += [self.client.run_until_disconnected()]
        else:
            tasks += [self.web_poller()]

        await self.bot.start(bot_token=self.cfg.bot_token)
        links.load_rules(self.cfg.rules_path)  # cria o ficheiro por omissão
        self.bot.add_event_handler(
            self.on_command, events.NewMessage(from_users=self.owner, incoming=True)
        )
        self.bot.add_event_handler(self.on_button, events.CallbackQuery())
        self.bot.add_event_handler(self.on_chat_action, events.ChatAction())

        log.info("Pronto. modo=%s dono=%s premium=%s aprovacao=%s", self.cfg.mode, self.owner, self.premium, self.mode)
        extra = (
            "🌐 Modo sem conta (canais públicos pela web)."
            if self.web
            else ("✅ Telegram Premium ativo." if self.premium else "ℹ️ Conta sem Premium: emojis premium viram emojis normais.")
        )
        crashed = self.store.get("running", False)  # ficou a 1 se o processo anterior não terminou bem
        self.store.set("running", True)
        aviso = "⚠️ Reiniciei sozinho (o arranque anterior não terminou bem).\n" if crashed else ""
        await self.notify(f"🤖 Bot iniciado.\n{aviso}{extra}\nEnvia /estado ou /ajuda.")
        self.watchdog.start_thread()
        tasks += [self.worker(), self.idle_monitor(), self.watchdog.run(), self.commission_loop(), self.bot.run_until_disconnected()]
        try:
            await asyncio.gather(*tasks)
        finally:
            self.store.set("running", False)  # paragem limpa (ex.: botctl stop)
            self._cancel_hacoo_login()
            await self.hacoo.close()
            await self.http.aclose()

    # ---------- leitura: modo conta ----------
    async def on_source_message(self, event) -> None:
        try:
            if self.paused:
                return
            if event.chat_id in self.ch.dest_chats():
                return  # nunca ler os próprios canais de destino
            src = self.store.get_source(event.chat_id)
            if not src or not src.active:
                return
            m = event.message
            if src.topic_id and topic_of(m) != src.topic_id:
                return
            if self.cfg.require_photo and not m.photo:
                return
            offer = parse(m.raw_text or "", collect_urls(m))
            if not offer:
                return
            await self.queue.put(Job(event.chat_id, m.id, offer))
        except Exception:
            log.exception("Erro a ler mensagem da fonte")

    # ---------- leitura: modo web ----------
    async def poll_channel(self, name: str) -> None:
        posts = await webfeed.fetch(self.http, name)
        key = f"web_last:{name}"
        last = self.s(key)
        top = max(p.id for p in posts)
        if last is None:  # primeira vez: marca o ponto de partida, não publica o histórico
            self.store.set(key, top)
            return
        new = sorted((p for p in posts if p.id > last), key=lambda p: p.id)
        if new:
            self.store.set(key, top)
        for p in new:
            if self.cfg.require_photo and not p.photo_url:
                continue
            offer = parse(p.text, p.urls)
            if not offer:
                continue
            await self.queue.put(
                Job(0, p.id, offer, photo_url=p.photo_url, web=True, origin=f"https://t.me/{name}/{p.id}")
            )

    async def web_poller(self) -> None:
        while True:
            if not self.paused:
                for name in self.web_sources:
                    try:
                        await asyncio.wait_for(self.poll_channel(name), timeout=60)
                        self.web_fail[name] = 0
                    except Exception as e:
                        n = self.web_fail.get(name, 0) + 1
                        self.web_fail[name] = n
                        log.warning("Falhou a ler %s (%s): %s", name, n, e)
                        if n == 5:
                            await self.notify(
                                f"⚠️ Não consigo ler o canal <b>{html.escape(name)}</b> há várias tentativas: "
                                f"{html.escape(str(e))}"
                            )
                    await asyncio.sleep(random.uniform(1, 4))
            self.watchdog.web_cycle_done()
            await asyncio.sleep(self.cfg.web_poll_sec + random.uniform(0, 15))

    # ---------- processamento ----------
    async def worker(self) -> None:
        while True:
            job = await self.queue.get()
            try:
                await self.drain_held()  # novo post: primeiro as que ficaram em espera
                await self.process(job)
            except Exception as e:
                log.exception("Erro a processar oferta")
                await self.notify(f"⚠️ Erro a processar uma oferta: {html.escape(str(e))}")
            finally:
                self.queue.task_done()

    async def _preview_nolink(self, job: Job) -> None:
        """Teste: a oferta tal como ficaria, mas sem a linha do link (não converte nada).
        Publicável pelo botão; não fica no histórico nem conta para os limites."""
        origem = job.origin or msg_link(job.chat_id, job.msg_id)
        values = {
            "titulo": self.product_title(job.offer.title),
            "preco": job.offer.price,
            "codigo": self.code or None,
            "link": None,  # as linhas com campos vazios são omitidas no modelo
        }
        payload = {
            "chat_id": job.chat_id, "msg_id": job.msg_id, "values": values,
            "key": f"teste:{job.chat_id}:{job.msg_id}",
            "web": job.web, "photo_url": job.photo_url, "origin": origem, "test": True, "src": job.src,
        }
        await self.send_for_approval(payload, note="🧪 TESTE (sem link)\n\n")

    async def _fail(self, force: bool, text: str) -> str:
        """Em modo normal avisa o dono; em modo forçado devolve o texto para o resumo."""
        if not force:
            now = time.monotonic()
            last = self._notice_at.get(text)
            if last is None or now - last > NOTICE_COOLDOWN_SEC:
                if len(self._notice_at) > 200:  # não deixar crescer sem limite
                    self._notice_at = {k: v for k, v in self._notice_at.items() if now - v <= NOTICE_COOLDOWN_SEC}
                self._notice_at[text] = now
                await self.notify(text)
            else:
                log.info("Aviso repetido suprimido (máx. 1 igual a cada 30 min): %s", text[:80])
        return text

    # ---------- título em português ----------
    def product_title(self, title: str) -> str:
        return translate_product_title(title) if self.s("translate_titles", True) else title

    async def cmd_traducao(self, event, arg):
        a = (arg or "").strip().lower()
        if a in ("ligar", "desligar"):
            self.store.set("translate_titles", a == "ligar")
        elif a:
            return await event.respond("Uso: /traducao ligar | desligar")
        on = bool(self.s("translate_titles", True))
        await event.respond(
            "🌍 Tradução dos títulos (espanhol → português de Portugal): "
            + ("<b>ligada</b>" if on else "<b>desligada</b>") + ". /traducao ligar · /traducao desligar",
            parse_mode="html",
        )

    # ---------- ofertas em espera (Hacoo em baixo) ----------
    def _hold(self, job: Job) -> None:
        key = f"{job.chat_id}:{job.msg_id}"
        payload = {
            "chat_id": job.chat_id, "msg_id": job.msg_id, "photo_url": job.photo_url,
            "web": job.web, "origin": job.origin,
            "offer": {"title": job.offer.title, "price": job.offer.price, "urls": list(job.offer.urls)},
        }
        if self.store.hold(key, payload):
            log.info("Oferta %s em espera (Hacoo indisponível)", key)

    @staticmethod
    def _job_from(payload: dict) -> Job:
        o = payload["offer"]
        return Job(payload["chat_id"], payload["msg_id"], Offer(o["title"], o["price"], list(o["urls"])),
                   payload.get("photo_url"), bool(payload.get("web")), payload.get("origin", ""))

    async def drain_held(self, manual: bool = False) -> int:
        """Repete as ofertas em espera (mais antigas primeiro). Pára à primeira que voltar a falhar."""
        if not manual and (self.paused or time.monotonic() < self.hacoo_down_until):
            return 0
        done = 0
        if manual:
            self.hacoo_down_until = 0.0
        for row in self.store.held_all(HELD_MAX_AGE_SEC):
            if self.paused:
                break
            self.store.held_delete(row["id"])
            try:
                await self.process(self._job_from(row["payload"]))
            except Exception:
                log.exception("Erro a retomar oferta em espera")
                self._hold(self._job_from(row["payload"]))
                break
            if self.store.has_held_key(row["key"]):  # voltou a falhar: espera pelo próximo post
                break
            done += 1
        if done:
            await self.notify(f"✅ Hacoo recuperou: retomei {done} oferta(s) que estavam em espera.")
        return done

    async def process(self, job: Job, force: bool = False, nolink: bool = False, fill_uid: int | None = None) -> str | None:
        async with self.process_lock:
            return await self._process(job, force, nolink, fill_uid)

    async def _process(self, job: Job, force: bool = False, nolink: bool = False, fill_uid: int | None = None) -> str | None:
        """Converte e publica/envia para aprovação. Devolve o motivo se não avançou.
        force=True: ignora o anti-duplicados e envia sempre para aprovação manual.
        nolink=True (teste): não converte o link; mostra a oferta sem a linha do link."""
        force = force or fill_uid is not None  # encher canal: falhas vão para o resumo, nada fica em espera
        self._fill_result = None
        if not force and (self.paused or not self.source_allowed(job.web, job.chat_id, job.origin)):
            return None
        if nolink:
            await self._preview_nolink(job)
            return None
        rules = links.load_rules(self.cfg.rules_path)
        rule = final = None
        transient = False
        for u in job.offer.urls:
            try:
                res = await links.resolve(u, rules, self.http)
            except links.ResolveUnavailable as e:
                transient = True
                log.warning("Link temporariamente indisponível %s: %s", u, e)
                continue
            except Exception as e:
                log.warning("Falhou a resolver %s: %s", u, e)
                continue
            r = links.match_rule(res, rules)
            if r:
                rule, final = r, res
                break
        origem = job.origin or msg_link(job.chat_id, job.msg_id)
        if not rule and transient:
            if not force:
                self._hold(job)  # serviço de links em baixo: tenta outra vez no próximo post
            return await self._fail(
                force,
                "⚠️ O serviço de links (onlyaff) não respondeu. "
                + ("<b>Não publiquei.</b>" if force else "A oferta fica em espera e volto a tentar no próximo post.")
                + f"\nOrigem: {origem}",
            )
        if not rule:
            return await self._fail(
                force,
                "⚠️ Loja não suportada ou link que não consegui seguir. <b>Não publiquei.</b>\n"
                f"Links: {html.escape(' '.join(job.offer.urls))}\nOrigem: {origem}",
            )
        pid = links.extract_id(rule, final)
        if not pid:
            return await self._fail(
                force,
                f"⚠️ O formato do link da loja <b>{rule.name}</b> mudou (não encontro o ID do produto). "
                f"<b>Não publiquei.</b>\n{html.escape(final)}\nOrigem: {origem}",
            )
        key = f"{rule.name}:{pid}"
        if fill_uid is not None:
            d = self.ch.get(fill_uid)
            if d and self.store.was_posted(key + self.ch.suffix(fill_uid), FILL_DEDUP_HOURS):
                self._fill_result = "dup"  # já está neste canal: nem converto o link
                return None
        if not force and (self.store.was_posted(key, self.cfg.dedup_hours) or self.store.has_pending_key(key)):
            return None
        if rule.name == "hacoo" and self.s("hacoo_generator", False):
            if not force and time.monotonic() < self.hacoo_down_until:
                self._hold(job)  # acabou de falhar: não repete o login a cada post
                return "Hacoo indisponível; oferta em espera."
            try:
                link = await self.hacoo.convert(self.owner, final)
            except HacooError as exc:
                if force:
                    return await self._fail(force, "⚠️ " + html.escape(str(exc)) + " Não publiquei.")
                self.hacoo_down_until = time.monotonic() + HACOO_DOWN_SEC
                self._hold(job)
                return await self._fail(
                    force,
                    "⚠️ " + html.escape(str(exc)) + " Não publiquei: a oferta fica em espera e volto a tentar "
                    "(com novo login) no próximo post.",
                )
        else:
            link = links.build_link(rule, pid, final)
        if not link:
            msg = (
                "⚠️ Ainda não tenho o teu link de afiliado da loja "
                f"<b>{rule.name}</b>. Gera um link de um produto na tua conta e envia:\n"
                "<code>/linkmodelo SEU_LINK</code>\nAté lá não publico nada."
            )
            if not force and not self.warned_template:
                self.warned_template = True
                await self.notify(msg)
            return msg

        key = f"{rule.name}:{pid}"
        note = ""
        src = job.src
        all_targets = self.ch.targets(src)
        if self.ch.dests() and not all_targets:
            log.info("Sem canal de destino ligado para a origem %s: %s ignorada", src, key)
            return None if not force else "Nenhum canal de destino ligado recebe desta origem (vê 📺 Canais)."
        if fill_uid is not None:
            d = self.ch.get(fill_uid)
            if not d or not d["enabled"] or not self.ch.route_on(fill_uid, src):
                return "Este canal está desligado ou não recebe desta origem."
            payload = {
                "chat_id": job.chat_id, "msg_id": job.msg_id, "key": key, "web": job.web, "photo_url": job.photo_url,
                "origin": origem, "src": src, "targets": [fill_uid], "fill": True,
                "values": {"titulo": self.product_title(job.offer.title), "preco": job.offer.price,
                           "codigo": self.code or None, "link": link},
            }
            ok = await self.publish(payload)
            self._fill_result = "ok" if ok else "fail"
            return None if ok else "Não consegui publicar (vê o aviso do canal)."
        # anti-duplicados por canal de destino
        fresh = [d for d in all_targets if not self.store.was_posted(key + self.ch.suffix(d["uid"]), self.cfg.dedup_hours)]
        targets = fresh
        if force:
            targets = all_targets
            if all_targets and not fresh:
                note = f"⚠️ Já publicada nas últimas {self.cfg.dedup_hours}h\n\n"
        elif (all_targets and not fresh) or self.store.has_pending_key(key):
            log.info("Duplicado ignorado: %s", key)
            return None

        values = {
            "titulo": self.product_title(job.offer.title),
            "preco": job.offer.price,
            "codigo": self.code or None,
            "link": link,
        }
        payload = {
            "chat_id": job.chat_id, "msg_id": job.msg_id, "values": values, "key": key,
            "web": job.web, "photo_url": job.photo_url, "origin": origem, "src": src,
            "targets": [d["uid"] for d in targets],
        }
        if force:
            await self.send_for_approval(payload, note=note)
        elif self.mode == "auto":
            await self.publish(payload)
        else:
            await self.send_for_approval(payload)
        return None

    # ---------- imagens ----------
    async def _download(self, url: str) -> io.BytesIO | None:
        try:
            r = await self.http.get(url, headers={"User-Agent": UA}, follow_redirects=True)
            r.raise_for_status()
        except Exception as e:
            log.warning("Falhou a descarregar a imagem: %s", e)
            return None
        f = io.BytesIO(r.content)
        f.name = "oferta.jpg"
        return f

    # ---------- aprovação manual ----------
    async def send_for_approval(self, payload: dict, note: str = "") -> None:
        pid = self.store.add_pending(payload["key"], payload)
        text, _ = render.render(self.template, payload["values"], premium=False)
        note = self.targets_note(payload) + note
        text = note + render.to_plain(text)
        buttons = [[Button.inline("✅ Publicar", f"ok:{pid}"), Button.inline("❌ Rejeitar", f"no:{pid}")]]
        try:
            if payload.get("web"):
                f = await self._download(payload["photo_url"]) if payload.get("photo_url") else None
                if f:
                    await self.bot.send_file(self.owner, f, caption=text[:1000], buttons=buttons)
                else:
                    await self.bot.send_message(self.owner, text, buttons=buttons, link_preview=False)
            else:
                m = await self.client.get_messages(payload["chat_id"], ids=payload["msg_id"])
                if m and m.photo:
                    data = await self.client.download_media(m, file=bytes)
                    f = io.BytesIO(data)
                    f.name = "oferta.jpg"
                    await self.bot.send_file(self.owner, f, caption=text[:1000], buttons=buttons)
                else:
                    await self.bot.send_message(self.owner, text, buttons=buttons, link_preview=False)
        except Exception as e:
            log.warning("Pré-visualização falhou: %s", e)
            await self.notify(
                "⚠️ Tenho uma oferta por aprovar mas não consegui enviar-ta. "
                "Abre este bot e envia /start."
            )

    # ---------- publicar ----------
    def source_allowed(self, web: bool, chat_id: int, origin: str) -> bool:
        if web:
            return any(origin.startswith(f"https://t.me/{name}/") for name in self.web_sources)
        src = self.store.get_source(chat_id)
        return bool(src and src.active and chat_id not in self.ch.dest_chats())

    async def _throttle(self, uids: list[int]) -> None:
        """Limite por hora por canal de destino e intervalo mínimo entre ofertas."""
        while any(self.store.count_since_dest(3600, self.ch.suffix(u)) >= self.max_per_hour for u in uids):
            await asyncio.sleep(30)
        gap = time.time() - (self.store.last_post_ts() or 0)
        if gap < self.cfg.min_interval:
            await asyncio.sleep(self.cfg.min_interval - gap)

    async def publish(self, payload: dict) -> bool:
        async with self.publish_lock:
            return await self._publish(payload)

    def payload_targets(self, payload: dict) -> list[dict]:
        """Destinos ligados que recebem desta origem (e que a oferta tinha como alvo, se indicado)."""
        web = bool(payload.get("web"))
        src = payload.get("src") or Channels.src_of(web, payload.get("chat_id") or 0, payload.get("origin", ""))
        uids = payload.get("targets")
        return [d for d in self.ch.targets(src) if uids is None or d["uid"] in uids]

    def targets_note(self, payload: dict) -> str:
        names = [d["title"] for d in self.payload_targets(payload)]
        if len(self.ch.dests()) < 2 or not names:
            return ""
        return "📺 Vai para: " + ", ".join(names) + "\n\n"

    async def _publish(self, payload: dict) -> bool:
        web = bool(payload.get("web"))
        if self.paused or not self.source_allowed(web, payload["chat_id"], payload.get("origin", "")):
            await self.notify("Publicação cancelada: bot em pausa ou fonte já não autorizada.")
            return False
        if not self.ch.dests():
            await self.notify("⚠️ Falta escolher o canal de destino: /destino @canal")
            return False
        targets = self.payload_targets(payload)
        if not targets:
            await self.notify("⚠️ Nenhum canal de destino ligado recebe desta origem (vê 📺 Canais).")
            return False
        photo = None
        m = None
        if web:
            if payload.get("photo_url"):
                photo = await self._download(payload["photo_url"])
                if photo is None and self.cfg.require_photo:
                    await self.notify("⚠️ Não consegui descarregar a imagem. Não publiquei.\n" + payload.get("origin", ""))
                    return False
        else:
            m = await self.client.get_messages(payload["chat_id"], ids=payload["msg_id"])
            if not m:
                await self.notify("⚠️ A mensagem original já não existe. Não publiquei.")
                return False
        if payload.get("fill"):
            gap = time.time() - (self.store.last_post_ts() or 0)  # só o intervalo mínimo; sem limite por hora
            if gap < self.cfg.min_interval:
                await asyncio.sleep(self.cfg.min_interval - gap)
        elif not payload.get("test"):
            await self._throttle([d["uid"] for d in targets])
        # Recheck after sleeping: pause/removal/route changes can happen while queued.
        if self.paused or not self.source_allowed(web, payload["chat_id"], payload.get("origin", "")):
            return False
        targets = self.payload_targets(payload)
        if not targets:
            return False
        premium = False if web else self.premium
        text, spec = render.render(self.template, payload["values"], premium=premium)
        ents = [MessageEntityCustomEmoji(o, l, d) for o, l, d in spec] or None
        sender = self.bot if web else self.client
        any_ok = False
        for d in targets:
            dest = d["chat"]
            sent = False
            for attempt in (1, 2):
                try:
                    if web:
                        if photo:
                            photo.seek(0)
                            await sender.send_file(dest, photo, caption=text, parse_mode=None)
                        else:
                            await sender.send_message(dest, text, parse_mode=None, link_preview=False)
                    elif m.photo:
                        await sender.send_file(dest, m.photo, caption=text, formatting_entities=ents, parse_mode=None)
                    else:
                        await sender.send_message(dest, text, formatting_entities=ents, parse_mode=None, link_preview=False)
                    sent = True
                    break
                except errors.FloodWaitError as e:
                    if attempt == 2:
                        await self.notify(f"⚠️ Telegram pediu para esperar {e.seconds}s. Não publiquei em {html.escape(d['title'])}.")
                        break
                    await asyncio.sleep(e.seconds + 1)
                except Exception as e:
                    log.exception("Falhou a publicar")
                    # falha de publicação num canal é sempre avisada (no máx. 1x por canal de 6 em 6 h)
                    last = self.dest_fail_ts.get(d["uid"], 0)
                    due = time.time() - last > 6 * 3600
                    if due:
                        self.dest_fail_ts[d["uid"]] = time.time()
                    await self.notify(
                        f"⚠️ Falhou a publicação em {html.escape(d['title'])}: {html.escape(str(e))}\n"
                        "Confirma que o bot é administrador do canal de destino com permissão para publicar "
                        "(📺 Canais → canal → 🧪 Testar).",
                        always=due,
                    )
                    break
            if sent:
                any_ok = True
                if not payload.get("test"):  # os testes não entram no histórico nem nos limites
                    self.store.mark_posted(
                        payload["key"] + self.ch.suffix(d["uid"]), payload.get("chat_id") or 0, payload.get("msg_id") or 0,
                        payload["values"].get("titulo") or "", payload["values"].get("link") or "",
                        # encher: recuado 1h para não gastar o limite por hora das ofertas normais
                        ts=int(time.time()) - 3700 if payload.get("fill") else None,
                    )
                log.info("Publicado %s em %s", payload["key"], d["title"])
        if any_ok:
            self.idle_alerted = False
        return any_ok

    # ---------- alerta de inatividade ----------
    async def idle_monitor(self) -> None:
        while True:
            await asyncio.sleep(1800)
            try:
                if self.paused or self.idle_alerted or not self.n_sources():
                    continue
                last = self.store.last_post_ts() or self.started
                if time.time() - last > self.cfg.idle_alert_hours * 3600:
                    self.idle_alerted = True
                    await self.notify(
                        f"⏰ Há mais de {self.cfg.idle_alert_hours}h sem publicar nada. "
                        "Pode ser normal, ou a origem mudou. Vê /estado."
                    )
            except Exception:
                log.exception("idle_monitor")

    # ---------- comandos ----------
    async def on_command(self, event) -> None:
        # Check here too: callers and future handlers must not bypass privacy.
        if event.sender_id != self.owner or not event.is_private:
            return
        async with self.command_lock:
            if self.hacoo_step:
                await self._receive_hacoo_credential(event)
                return
            await self._dispatch_command(event)

    async def _dispatch_command(self, event) -> None:
        text = (event.raw_text or "").strip()
        await self.tidy_before()
        try:
            if await self.handle_label(event, text):
                return
            if text.startswith("/"):
                self.awaiting = None
                cmd, _, arg = text.partition(" ")
                cmd = cmd.split("@")[0].lower()
                handler = getattr(self, "cmd_" + cmd[1:], None)
                if handler:
                    await handler(event, arg.strip())
                else:
                    await event.respond("Comando desconhecido. /ajuda")
            elif self.awaiting == "modelo":
                await self.set_template(event)
            elif self.awaiting == "destino":
                await self.set_dest_from_message(event)
            elif self.awaiting in ("fonte", "codigo", "limite"):
                what, self.awaiting = self.awaiting, None
                handler = {"fonte": self.cmd_adicionar, "codigo": self.cmd_codigo, "limite": self.cmd_limite}[what]
                await handler(event, text)
        except Exception as e:
            log.exception("Erro num comando")
            await event.respond(f"⚠️ Erro: {e}")
        await self.tidy_user_message(event)

    def _cancel_hacoo_login(self):
        if self.hacoo_timer:
            self.hacoo_timer.cancel()
        self.hacoo_timer = self.hacoo_step = self.hacoo_email = None
        self.hacoo_deadline = 0.0

    async def cmd_cancelar(self, event, arg):
        self._cancel_hacoo_login()
        self.awaiting = None
        await event.respond("Pedido cancelado.")

    async def cmd_hacoo_login(self, event, arg):
        if arg:
            await event.delete()
            await event.respond("Não coloques credenciais no comando. Envia apenas /hacoo_login.")
            return
        try:
            self.hacoo.vault.require_key()
        except HacooError as exc:
            await event.respond(str(exc))
            return
        self._cancel_hacoo_login()
        self.hacoo_step = "email"
        self.hacoo_deadline = time.monotonic() + 180
        self.hacoo_timer = asyncio.get_running_loop().call_later(180, self._expire_hacoo_login)
        await event.respond(
            "Envia o email da tua conta Hacoo neste chat privado. Tens 3 minutos para concluir. "
            "O bot tentará apagar as mensagens com credenciais antes de as usar; "
            "os chats com bots não têm encriptação ponta a ponta. "
            "A palavra-passe não será guardada. /cancelar interrompe o pedido."
        )

    def _expire_hacoo_login(self):
        # Keep a sentinel so a late password is deleted, never treated as a command.
        self.hacoo_email = None
        self.hacoo_step = "expired"
        self.hacoo_timer = None

    async def _receive_hacoo_credential(self, event):
        # No exceptions with credential-bearing objects may reach the generic logger.
        try:
            await event.delete()
        except Exception:
            self._cancel_hacoo_login()
            await event.respond("Não consegui apagar a mensagem com credenciais. Apaga-a manualmente. Login cancelado; não usei as credenciais.")
            return
        raw = event.raw_text or ""
        if raw.strip() == "/cancelar":
            self._cancel_hacoo_login()
            await event.respond("Pedido cancelado.")
            return
        if time.monotonic() > self.hacoo_deadline:
            self._cancel_hacoo_login()
            await event.respond("Pedido expirado. Recomeça com /hacoo_login.")
            return
        if getattr(event.message, "fwd_from", None):
            self._cancel_hacoo_login()
            await event.respond("Não aceito credenciais reencaminhadas. Recomeça com /hacoo_login.")
            return
        if self.hacoo_step == "email":
            if len(raw) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", raw.strip()):
                await event.respond("Email inválido. Envia novamente o email, ou /cancelar.")
                return
            self.hacoo_email, self.hacoo_step = raw.strip(), "password"
            await event.respond("Envia agora a palavra-passe Hacoo (ou /cancelar).")
            return
        email = self.hacoo_email
        self._cancel_hacoo_login()
        if not raw or len(raw) > 1024:
            await event.respond("Palavra-passe vazia ou demasiado longa. Recomeça com /hacoo_login.")
            return
        # Once chosen, never fall back silently to an old affiliate template.
        self.store.set("hacoo_generator", True)
        try:
            await self.hacoo.login(self.owner, email, raw)
        except HacooError as exc:
            await event.respond(str(exc))
        except Exception:
            await event.respond("Não foi possível guardar a sessão Hacoo. Verifica a configuração do servidor.")
        else:
            await event.respond("✅ Sessão Hacoo guardada cifrada. Gerador ativo; usa /exemplo para rever uma oferta antes de /auto.")
        finally:
            raw = email = None

    async def cmd_espera(self, event, arg):
        a = (arg or "").strip().lower()
        if a == "limpar":
            return await event.respond(f"🗑 Apaguei {self.store.held_clear()} oferta(s) em espera.")
        if a == "agora":
            n = await self.drain_held(manual=True)
            left = self.store.held_count()
            return await event.respond(f"Retomadas: {n} · ainda em espera: {left}" + (" (Hacoo ainda a falhar)" if left else ""))
        rows = self.store.held_all(HELD_MAX_AGE_SEC)
        if not rows:
            return await event.respond("Nada em espera.")
        lines = [f"⏳ <b>{len(rows)} em espera</b> (tento no próximo post; expiram em 6h):"]
        for r in rows[:10]:
            lines.append("• " + html.escape(r["payload"]["offer"]["title"][:60]))
        lines.append("/espera agora · /espera limpar")
        await event.respond("\n".join(lines), parse_mode="html")

    async def cmd_hacoo_estado(self, event, arg):
        mode = "gerador" if self.s("hacoo_generator", False) else "modelo"
        try:
            self.hacoo.vault.load(self.owner)
            status = "sessão local disponível (validada no site na próxima conversão)"
        except HacooError as exc:
            status = str(exc)
        auto = " Autenticação automática: ligada." if self.hacoo.auto_login else ""
        await event.respond(f"Hacoo: {mode}. {status}{auto}")

    async def cmd_hacoo_teste(self, event, arg):
        await self.hacoo_check(arg)

    async def _hacoo_test_product(self, link: str) -> tuple[str | None, str]:
        """Escolhe o produto para o teste: o link dado, a oferta mais recente da origem,
        ou a última publicada. Devolve (url_do_produto_hacoo | None, descrição/erro)."""
        rules = links.load_rules(self.cfg.rules_path)
        candidates: list[str] = []
        origem = ""
        if link:
            candidates = find_urls(link)
            origem = "o link que enviaste"
            if not candidates:
                return None, "Não percebi o link. Uso: /hacoo_teste https://www.hacoo.pl/p/123"
        elif self.web:
            for name in self.web_sources:
                try:
                    posts = await webfeed.fetch(self.http, name)
                except Exception:
                    continue
                picked, _ = webfeed.recent_offers(posts, 1, False)
                if picked:
                    candidates, origem = picked[0][1].urls, f"a oferta mais recente de t.me/{name}"
                    break
        if not candidates:
            rows = self.store.recent(1)
            if rows and str(rows[0]["key"]).startswith("hacoo:"):
                pid = str(rows[0]["key"]).split(":", 1)[1]
                return f"https://www.hacoo.pl/p/{pid}", "o último produto que publiquei"
            return None, "Não tenho nenhum produto para testar. Envia: /hacoo_teste https://www.hacoo.pl/p/123"
        for u in candidates:
            try:
                final = await links.resolve(u, rules, self.http)
            except Exception:
                continue
            r = links.match_rule(final, rules)
            if r and r.name == "hacoo" and links.extract_id(r, final):
                return final, origem
        return None, "Esse link não leva a um produto da Hacoo."

    async def hacoo_check(self, link: str = "") -> None:
        """Verifica a sério, sem publicar nada, se a conta Hacoo está ligada e a converter."""
        async def say(text: str, **kw) -> None:
            await self.bot.send_message(self.owner, text, parse_mode="html", link_preview=False, **kw)

        await say("🔎 A verificar a Hacoo (pode demorar até 1-2 minutos)…")
        url, origem = await self._hacoo_test_product((link or "").strip())
        if not url:
            await say("⚠️ " + html.escape(origem))
            return
        try:
            self.hacoo.vault.load(self.owner)
            sessao = "presente"
        except HacooError:
            sessao = "ausente ou expirada"
        auto = "ligada" if self.hacoo.auto_login else "desligada"
        gerador = "" if self.s("hacoo_generator", False) else (
            "\nℹ️ O modo gerador está <b>desligado</b>: o bot não converte pela Hacoo até fazeres /hacoo_login."
        )
        t0 = time.monotonic()
        self.hacoo.last_run = None
        self.hacoo.last_failure = None
        try:
            link_ok = await self.hacoo.convert(self.owner, url)
        except HacooError as exc:
            await say(
                "❌ <b>Hacoo com problema</b>\n"
                f"Motivo: {html.escape(str(exc))}\n"
                f"Sessão local antes do teste: {sessao} · Autenticação automática: {auto}\n"
                "Nada foi publicado." + gerador
            )
            fail = self.hacoo.last_failure
            if fail and fail.get("shot"):
                shot = io.BytesIO(fail["shot"])
                shot.name = "hacoo-falha.jpg"
                await self.bot.send_file(
                    self.owner, shot,
                    caption=(f"Captura da página da Hacoo na falha (só tu a vês). Fase: {fail['step']} · "
                             f"{fail['where']} · botões: {', '.join(fail['buttons']) or '(nenhum)'}")[:1000],
                )
            return
        except Exception as exc:  # nunca mostrar a mensagem original (pode ter dados)
            log.warning("Verificação Hacoo: erro inesperado (%s)", type(exc).__name__)
            await say("❌ <b>Hacoo com problema</b>\nErro inesperado ao converter. Vê o log (botctl logs).\nNada foi publicado.")
            return
        run = self.hacoo.last_run or {}
        extra = []
        if run.get("relogged"):
            extra.append("autenticou-se sozinho nesta verificação (a sessão estava ausente ou tinha expirado)")
        if run.get("retries"):
            extra.append(f"repetiu {run['retries']} vez(es) por uma falha temporária")
        pid = links.extract_id(links.match_rule(url, links.load_rules(self.cfg.rules_path)), url) or "?"
        await say(
            "✅ <b>Hacoo OK: sessão válida e a converter</b>\n"
            f"Produto de teste: {html.escape(origem)} (id {html.escape(str(pid))})\n"
            f"Tempo: {time.monotonic() - t0:.1f}s"
            + ("\nNota: " + "; ".join(extra) if extra else "")
            + f"\nSessão local antes do teste: {sessao} · Autenticação automática: {auto}\n"
            f"Link gerado: {html.escape(link_ok)}\nNada foi publicado." + gerador
        )

    async def cmd_hacoo_sair(self, event, arg):
        await self.hacoo.logout()
        await event.respond("Sessão Hacoo apagada deste servidor. O modo gerador mantém-se: não converto até novo /hacoo_login. Para revogar outras sessões, usa o site Hacoo.")

    async def cmd_hacoo_modelo(self, event, arg):
        self.store.set("hacoo_generator", False)
        await event.respond("Método de modelo selecionado explicitamente. Configura /linkmodelo com um link da tua conta.")

    async def cmd_start(self, event, arg):
        await self.send_home(event)

    cmd_ajuda = cmd_start
    cmd_inicio = cmd_start

    async def cmd_estado(self, event, arg):
        ds = self.ch.dests()
        dest = ", ".join(d["title"] + ("" if d["enabled"] else " (desligado)") for d in ds) or "não definido"
        rules = links.load_rules(self.cfg.rules_path)
        sem_modelo = [r.name for r in rules if not r.template and not (r.name == "hacoo" and self.s("hacoo_generator", False))]
        last = self.store.last_post_ts()
        ultima = datetime.fromtimestamp(last).strftime("%d/%m %H:%M") if last else "—"
        lines = [
            "<b>Estado</b>",
            f"{'⏸ Em pausa' if self.paused else '▶️ A correr'} · aprovação <b>{'automática' if self.mode == 'auto' else 'manual (aprovas tu)'}</b>",
            f"Modo: <b>{'sem conta (web)' if self.web else 'com conta'}</b> · Fontes: {self.n_sources()} · Destino: {html.escape(dest)}",
            f"Código: <code>{html.escape(self.code or '(vazio)')}</code>",
            (f"Verificação do canal a cada ~{self.cfg.web_poll_sec}s" if self.web else f"Premium: {'sim' if self.premium else 'não'}"),
            f"Últimas 24h: {self.store.count_since(86400)} publicações · última: {ultima}",
            f"Por aprovar: {self.store.count_pending()} · em espera (Hacoo): {self.store.held_count()} · limite/hora: {self.max_per_hour}",
            "Hacoo: " + ("gerador (/hacoo_estado)" if self.s("hacoo_generator", False) else "modelo (/hacoo_login para ligar o gerador)"),
        ]
        if sem_modelo:
            lines.append(f"⚠️ Falta o link modelo de: {', '.join(sem_modelo)} (/linkmodelo)")
        await event.respond("\n".join(lines), parse_mode="html", buttons=self.main_buttons())

    async def cmd_exemplo(self, event, arg):
        n = int(arg) if arg.isdigit() else 5
        await event.respond("🔄 A obter as últimas ofertas…")
        await self.force_recent(n)

    cmd_forcar = cmd_exemplo

    async def cmd_teste(self, event, arg):
        n = int(arg) if arg.isdigit() else 5
        await event.respond("🧪 A obter as últimas ofertas (sem link)…")
        await self.force_recent(n, nolink=True)

    async def collect_recent_jobs(self, n: int, uid: int) -> tuple[list[Job], list[str]]:
        """As n ofertas mais recentes entre as origens que alimentam o canal `uid` (mais antigas primeiro)."""
        per_src: list[list[Job]] = []
        errs: list[str] = []
        if self.web:
            for name in self.web_sources:
                if not self.ch.route_on(uid, name.lower()):
                    continue
                try:
                    posts = await webfeed.fetch_history(self.http, name, n * 2)
                except Exception as e:
                    errs.append(f"{html.escape(name)}: {html.escape(str(e))}")
                    continue
                picked, _ = webfeed.recent_offers(posts, n, self.cfg.require_photo)
                per_src.append([Job(0, p.id, o, photo_url=p.photo_url, web=True, origin=f"https://t.me/{name}/{p.id}") for p, o in picked])
        else:
            for s in self.store.list_sources():
                if not s.active or not self.ch.route_on(uid, str(s.chat_id)):
                    continue
                try:
                    msgs = await self.client.get_messages(s.chat_id, limit=max(150, n * 4))
                except Exception as e:
                    errs.append(f"{html.escape(s.title or str(s.chat_id))}: {html.escape(str(e))}")
                    continue
                found: list[Job] = []
                for m in msgs:
                    if len(found) >= n:
                        break
                    if s.topic_id and topic_of(m) != s.topic_id:
                        continue
                    if self.cfg.require_photo and not m.photo:
                        continue
                    offer = parse(m.raw_text or "", collect_urls(m))
                    if offer:
                        found.append(Job(s.chat_id, m.id, offer))
                per_src.append(found)
        merged: list[Job] = []  # alternado entre origens, da mais nova para a mais antiga
        i = 0
        while len(merged) < n and any(i < len(l) for l in per_src):
            for l in per_src:
                if i < len(l) and len(merged) < n:
                    merged.append(l[i])
            i += 1
        merged.reverse()  # publica a mais antiga primeiro
        return merged, errs

    async def fill_channel(self, uid: int, n: int = 35) -> None:
        """Copia as últimas n ofertas para o canal, sem repetir as que já lá estão (pode repetir-se à vontade)."""
        d = self.ch.get(uid)

        async def say(text: str, **kw) -> None:
            await self.bot.send_message(self.owner, text, parse_mode="html", link_preview=False, **kw)

        if not d:
            await say("Canal não encontrado.")
            return
        if self.fill_running:
            await say("⏳ Já estou a encher um canal. Espera que termine.")
            return
        self.fill_running = True
        try:
            jobs, errs = await self.collect_recent_jobs(n, uid)
            if not jobs:
                await say("Não encontrei ofertas recentes para este canal (vê as origens ligadas em 🔀)." + ("\n" + "\n".join(errs) if errs else ""))
                return
            await say(f"📥 A encher <b>{html.escape(d['title'])}</b> com até {len(jobs)} ofertas. Demora alguns minutos; aviso quando acabar.")
            ok = dup = 0
            fails: list[str] = []
            for i, job in enumerate(jobs, 1):
                try:
                    err = await self.process(job, fill_uid=uid)
                except Exception as e:
                    log.exception("Erro ao encher canal")
                    err = f"Erro: {html.escape(str(e))}"
                res = self._fill_result
                if err:
                    fails.append(f"{i}. {err}")
                elif res == "dup":
                    dup += 1
                elif res == "ok":
                    ok += 1
            lines = [f"✅ <b>{html.escape(d['title'])}</b>: {ok} publicada(s), {dup} já lá estavam."]
            if fails:
                lines.append(f"⚠️ {len(fails)} falharam:\n" + "\n".join(fails[:8]))
            lines += errs
            lines.append("Podes voltar a encher: as que já estão no canal não se repetem.")
            await say("\n".join(lines), buttons=self.main_buttons())
        finally:
            self.fill_running = False

    async def force_recent(self, n: int = 5, nolink: bool = False) -> None:
        """Mostra as n ofertas mais recentes da origem, ignorando 'só novas' e o
        anti-duplicados. Cada uma chega com Publicar/Rejeitar; nada é publicado sozinho."""
        n = max(1, min(int(n), 10))

        async def say(text: str, **kw) -> None:
            await self.bot.send_message(self.owner, text, parse_mode="html", link_preview=False, **kw)

        jobs: list[Job] = []
        skipped = 0
        errs: list[str] = []
        if self.web:
            names = self.web_sources
            if not names:
                await say("Sem fontes. Usa /adicionar t.me/nomedocanal")
                return
            for name in names:
                try:
                    posts = await webfeed.fetch(self.http, name)
                except Exception as e:
                    errs.append(f"{html.escape(name)}: {html.escape(str(e))}")
                    continue
                picked, sk = webfeed.recent_offers(posts, n, self.cfg.require_photo)
                skipped += sk
                for p, offer in reversed(picked):  # as mais antigas primeiro; a mais nova chega por último
                    jobs.append(Job(0, p.id, offer, photo_url=p.photo_url, web=True, origin=f"https://t.me/{name}/{p.id}"))
        else:
            srcs = [s for s in self.store.list_sources() if s.active]
            if not srcs:
                await say("Sem fontes. Usa /escolher ou /adicionar LINK.")
                return
            for s in srcs:
                try:
                    msgs = await self.client.get_messages(s.chat_id, limit=80)  # da mais nova para a mais antiga
                except Exception as e:
                    errs.append(f"{html.escape(s.title or str(s.chat_id))}: {html.escape(str(e))}")
                    continue
                found: list[Job] = []
                for m in msgs:
                    if len(found) >= n:
                        break
                    if s.topic_id and topic_of(m) != s.topic_id:
                        continue
                    if self.cfg.require_photo and not m.photo:
                        skipped += 1
                        continue
                    offer = parse(m.raw_text or "", collect_urls(m))
                    if not offer:
                        skipped += 1
                        continue
                    found.append(Job(s.chat_id, m.id, offer))
                jobs.extend(reversed(found))

        if not jobs:
            extra = ("\n" + "\n".join(errs)) if errs else ""
            await say("Não encontrei ofertas recentes (com imagem e link) na origem." + extra)
            return

        if nolink:
            await say(
                f"🧪 A preparar <b>{len(jobs)}</b> oferta(s) <b>sem link</b> (teste). "
                "Se carregares em <b>Publicar</b>, vai para o canal de destino tal como está."
            )
        else:
            await say(f"🔄 A preparar <b>{len(jobs)}</b> oferta(s). Carrega em <b>Publicar</b> nas que quiseres.")
        fails: list[str] = []
        for i, job in enumerate(jobs, 1):
            try:
                err = await self.process(job, force=True, nolink=nolink)
            except Exception as e:
                log.exception("Erro no modo forçado")
                err = f"⚠️ Erro: {html.escape(str(e))}"
            if err:
                fails.append(f"<b>{i}.</b> {err}")
        ok = len(jobs) - len(fails)
        resumo = [f"✅ {ok} enviada(s) para aprovação" + (" (sem link, só teste)." if nolink else ".")]
        if skipped:
            resumo.append(f"{skipped} mensagem(ns) ignorada(s) (sem imagem ou sem link).")
        resumo += errs
        if fails:
            resumo.append("\n<b>Não consegui converter:</b>\n" + "\n\n".join(fails))
        await say("\n".join(resumo), buttons=self.main_buttons())

    async def cmd_pausar(self, event, arg):
        self.store.set("paused", True)
        await event.respond("⏸ Em pausa. Não leio nem publico até /retomar.")

    async def cmd_retomar(self, event, arg):
        self.store.set("paused", False)
        await event.respond("▶️ Retomado.")

    async def cmd_auto(self, event, arg):
        self.store.set("mode", "auto")
        await event.respond("⚡ Modo automático: publico sem pedir aprovação.")

    async def cmd_manual(self, event, arg):
        self.store.set("mode", "manual")
        await event.respond("✋ Modo manual: cada oferta chega aqui para aprovares.")

    async def cmd_codigo(self, event, arg):
        if not arg:
            await event.respond(f"Código atual: <code>{html.escape(self.code or '(vazio)')}</code>\nUso: /codigo NOVO14", parse_mode="html")
            return
        self.store.set("code", arg)
        await event.respond(f"✅ Código mudado para <code>{html.escape(arg)}</code>", parse_mode="html")

    async def cmd_limite(self, event, arg):
        if not arg.isdigit() or not (1 <= int(arg) <= 200):
            await event.respond("Uso: /limite 12 (entre 1 e 200 por hora)")
            return
        self.store.set("max_per_hour", int(arg))
        await event.respond(f"✅ Limite: {arg} publicações por hora.")

    async def cmd_modelo(self, event, arg):
        self.awaiting = "modelo"
        nota = (
            "\nℹ️ No modo sem conta os emojis premium não são enviados (saem como emoji normal)."
            if self.web else ""
        )
        await event.respond(
            "Modelo atual:\n\n"
            f"<pre>{html.escape(render.to_plain(self.template))}</pre>\n"
            "Para mudar, envia-me <b>a próxima mensagem</b> já com o texto e os emojis que queres. "
            "Usa estes campos:\n"
            "<code>{titulo}</code> <code>{preco}</code> <code>{codigo}</code> <code>{link}</code>\n"
            "{link} é obrigatório. Se faltar um campo numa oferta (ex.: sem preço), essa linha é omitida.\n"
            "Qualquer comando cancela." + nota,
            parse_mode="html",
        )

    async def set_template(self, event) -> None:
        self.awaiting = None
        tpl = render.from_telegram(event.raw_text, event.message.entities)
        if not render.has_link_field(tpl):
            await event.respond("⚠️ O modelo tem de ter {link}. Não guardei. Tenta outra vez com /modelo.")
            return
        self.store.set("template", tpl)
        n_ce = tpl.count("{ce:")
        extra = ""
        if n_ce and (self.web or not self.premium):
            extra = f"\nℹ️ {n_ce} emoji(s) premium guardados, mas aqui saem como emoji normal."
        preview, _ = render.render(
            tpl, {"titulo": "Adidas Spezial", "preco": "25€", "codigo": self.code or "CODIGO", "link": "https://exemplo"}, premium=False
        )
        await event.respond(f"✅ Modelo guardado.{extra}\n\nExemplo:\n\n{preview}", link_preview=False)

    async def cmd_linkmodelo(self, event, arg):
        if not arg:
            await event.respond(
                "Cola um link de <b>um produto</b> gerado na tua conta de afiliado:\n"
                "<code>/linkmodelo https://www.hacoo.pl/detail/123?f=...</code>\n"
                "Eu troco só o número do produto, mantendo o resto (o teu identificador).",
                parse_mode="html",
            )
            return
        sample = find_urls(arg)
        sample = sample[0] if sample else arg
        rules = links.load_rules(self.cfg.rules_path)
        try:
            sample = await links.resolve(sample, rules, self.http)
        except Exception:
            pass
        res = links.template_from_sample(rules, sample)
        if not res:
            await event.respond("⚠️ Não reconheço esse link (loja não suportada ou sem ID de produto).")
            return
        rule, template = res
        rule.template = template
        links.save_rules(self.cfg.rules_path, rules)
        self.warned_template = False
        await event.respond(
            f"✅ Link modelo de <b>{rule.name}</b> guardado:\n<code>{html.escape(template)}</code>\n"
            "Confirma que o teu identificador de afiliado aparece aí.",
            parse_mode="html",
        )

    async def cmd_recarregar(self, event, arg):
        rules = links.load_rules(self.cfg.rules_path)
        await event.respond(f"✅ {len(rules)} regra(s) carregada(s).")

    async def cmd_ultimas(self, event, arg):
        rows = self.store.recent(10)
        if not rows:
            await event.respond("Ainda não publiquei nada.")
            return
        out = []
        for r in rows:
            when = datetime.fromtimestamp(r["ts"]).strftime("%d/%m %H:%M")
            out.append(f"{when} · {r['title'] or r['key']}\n{r['url']}")
        await event.respond("\n\n".join(out), link_preview=False)

    # ---------- fontes ----------
    async def cmd_fontes(self, event, arg):
        if self.web:
            names = self.web_sources
            if not names:
                await event.respond("Sem fontes. Usa /adicionar t.me/nomedocanal")
                return
            await event.respond("<b>Canais públicos</b>\n" + "\n".join(f"• t.me/{html.escape(n)}" for n in names), parse_mode="html")
            return
        srcs = self.store.list_sources()
        if not srcs:
            await event.respond("Sem fontes. Usa /escolher ou /adicionar LINK.")
            return
        lines = ["<b>Fontes</b>"]
        for s in srcs:
            topico = f" · tópico {s.topic_id}" if s.topic_id else ""
            lines.append(f"• {html.escape(s.title or str(s.chat_id))} (<code>{s.chat_id}</code>){topico}")
        await event.respond("\n".join(lines), parse_mode="html")

    async def cmd_remover(self, event, arg):
        if self.web:
            names = self.web_sources
            if not names:
                await event.respond("Sem fontes.")
                return
            rows = [[Button.inline(f"🗑 {n}"[:40], f"w:{n}")] for n in names]
            await event.respond("Qual canal queres remover?", buttons=rows)
            return
        srcs = self.store.list_sources()
        if not srcs:
            await event.respond("Sem fontes.")
            return
        rows = [[Button.inline(f"🗑 {(s.title or str(s.chat_id))[:36]}", f"r:{s.chat_id}")] for s in srcs]
        await event.respond("Qual fonte queres remover?", buttons=rows)

    async def cmd_adicionar(self, event, arg):
        if self.web:
            await self._add_web_source(event, arg)
            return
        if not arg:
            await event.respond("Uso: /adicionar https://t.me/+convite  (ou t.me/nome, ou @nome)")
            return
        try:
            ent = await self._join(arg)
        except Exception as e:
            await event.respond(f"⚠️ Não consegui entrar: {e}")
            return
        cid = utils.get_peer_id(ent)
        title = getattr(ent, "title", None) or str(cid)
        self.store.add_source(cid, title)
        await event.respond(f"✅ Fonte adicionada: {html.escape(title)} (<code>{cid}</code>)", parse_mode="html")

    async def _add_web_source(self, event, arg):
        name = webfeed.normalize_channel(arg)
        if not name:
            await event.respond(
                "Uso: /adicionar t.me/nomedocanal\nSó funciona com canais <b>públicos</b> (links de convite privados não).",
                parse_mode="html",
            )
            return
        try:
            posts = await webfeed.fetch(self.http, name)
        except Exception as e:
            await event.respond(f"⚠️ Não consegui ler t.me/s/{name}: {e}")
            return
        names = self.web_sources
        if name not in names:
            names.append(name)
            self.store.set("web_sources", names)
        self.store.set(f"web_last:{name}", max(p.id for p in posts))
        await event.respond(
            f"✅ Canal t.me/{html.escape(name)} adicionado ({len(posts)} mensagens visíveis).\n"
            "Só publico as ofertas <b>novas</b>, a partir de agora.",
            parse_mode="html",
        )

    async def cmd_escolher(self, event, arg):
        if self.web:
            await event.respond("No modo sem conta usa /adicionar t.me/nomedocanal (canais públicos).")
            return
        rows, _ = await self._dialog_buttons("src")
        if not rows:
            await event.respond("Não encontrei grupos. Entra no grupo com a tua conta e tenta de novo, ou usa /adicionar LINK.")
            return
        await event.respond("Toca para ligar/desligar grupos de origem (✅ = ativo):", buttons=rows)

    async def cmd_topico(self, event, arg):
        if self.web:
            await event.respond("Os tópicos só existem no modo com conta.")
            return
        parts = arg.split()
        if len(parts) != 2 or not all(re.fullmatch(r"-?\d+", p) for p in parts):
            await event.respond("Uso: /topico ID_FONTE ID_TOPICO (0 = todos). O ID da fonte vê-se em /fontes.")
            return
        chat_id, topic = int(parts[0]), int(parts[1])
        ok = self.store.set_topic(chat_id, topic or None)
        await event.respond("✅ Guardado." if ok else "⚠️ Fonte não encontrada.")

    # ---------- destino ----------
    async def cmd_destino(self, event, arg):
        if not self.web:
            rows, _ = await self._dialog_buttons("dest")
            if not rows:
                await event.respond("Não encontrei canais onde possas publicar. A tua conta tem de ser administradora do canal.")
                return
            await event.respond("Escolhe o canal onde publico:", buttons=rows)
            return
        if arg:
            name = webfeed.normalize_channel(arg)
            if not name:
                await event.respond("Uso: /destino @nomedocanal (canal público). Para um canal privado, envia /destino e reencaminha-me uma mensagem do canal.")
                return
            try:
                ent = await self.bot.get_entity(name)
            except Exception as e:
                await event.respond(f"⚠️ Não encontrei o canal: {e}")
                return
            await self._save_dest(event, ent)
            return
        self.awaiting = "destino"
        await event.respond(
            "Primeiro adiciona <b>este bot como administrador</b> do teu canal (com permissão para publicar mensagens).\n"
            "Depois envia-me o <code>@nomedocanal</code>, ou <b>reencaminha-me uma mensagem</b> do canal (serve para canais privados).",
            parse_mode="html",
        )

    async def set_dest_from_message(self, event) -> None:
        self.awaiting = None
        fwd = event.message.forward
        ent = None
        if fwd:
            ent = await fwd.get_chat()
        else:
            name = webfeed.normalize_channel(event.raw_text or "")
            if name:
                ent = await self.bot.get_entity(name)
        if ent is None:
            await event.respond("⚠️ Não percebi. Envia /destino e tenta outra vez com @nomedocanal ou uma mensagem reencaminhada.")
            return
        await self._save_dest(event, ent)

    async def _save_dest(self, event, ent) -> None:
        cid = utils.get_peer_id(ent)
        title = getattr(ent, "title", None) or str(cid)
        aviso = ""
        try:
            me = await self.bot.get_me()
            perms = await self.bot.get_permissions(ent, me)
            if not perms.is_admin or not getattr(perms, "post_messages", True):
                aviso = "\n⚠️ O bot ainda <b>não é administrador</b> com permissão para publicar. Adiciona-o como admin antes de ligares o /auto."
        except Exception:
            aviso = "\n⚠️ Não consegui confirmar que o bot é administrador do canal. Garante que é, com permissão para publicar."
        d = self.ch.add_dest(cid, title)
        await event.respond(
            f"✅ Canal adicionado: <b>{html.escape(title)}</b> (canal {d['uid']}). Recebe de todas as origens; "
            f"ajusta em 📺 Canais.{aviso}",
            parse_mode="html", buttons=self.main_buttons(),
        )

    # ---------- só modo conta ----------
    async def _dialog_buttons(self, kind: str):
        rows, titles = [], {}
        count = 0
        active = {s.chat_id for s in self.store.list_sources()}
        async for d in self.client.iter_dialogs(limit=300):
            if kind == "src" and not (d.is_group or d.is_channel):
                continue
            if kind == "dest":
                ent = d.entity
                ok = d.is_channel and getattr(ent, "broadcast", False) and (
                    getattr(ent, "creator", False)
                    or getattr(getattr(ent, "admin_rights", None), "post_messages", False)
                )
                if not ok:
                    continue
            mark = "✅ " if (kind == "src" and d.id in active) else ""
            rows.append([Button.inline((mark + (d.name or str(d.id)))[:40], f"{'s' if kind == 'src' else 'd'}:{d.id}")])
            titles[d.id] = d.name
            count += 1
            if count >= 40:
                break
        return rows, titles

    async def _join(self, link: str):
        link = link.strip()
        m = re.search(r"t\.me/(?:\+|joinchat/)([\w-]+)", link)
        if m:
            h = m.group(1)
            try:
                upd = await self.client(ImportChatInviteRequest(h))
                return upd.chats[0]
            except errors.UserAlreadyParticipantError:
                info = await self.client(CheckChatInviteRequest(h))
                return info.chat
        name = re.sub(r"^(?:https?://)?(?:t\.me/|@)", "", link).strip("/")
        ent = await self.client.get_entity(name)
        try:
            await self.client(JoinChannelRequest(ent))
        except Exception:
            pass
        return ent

    # ---------- botões ----------
    async def on_button(self, event) -> None:
        if event.sender_id != self.owner or event.chat_id != self.owner:
            await event.answer("Sem permissão.", alert=True)
            return
        data = event.data.decode()
        kind, _, val = data.partition(":")
        try:
            if kind in ("ok", "no"):
                payload = self.store.pop_pending(int(val))
                if not payload:
                    await event.answer("Já tratada.")
                    return
                if kind == "no":
                    await event.answer("Rejeitada.")
                    await self._mark(event, "❌ Rejeitada")
                    return
                await event.answer("A publicar…")
                ok = await self.publish(payload)
                await self._mark(event, "✅ Publicada" if ok else "⚠️ Falhou a publicação")
            elif kind == "f":
                await event.answer("A obter as últimas ofertas…")
                await self.force_recent(int(val) if val.isdigit() else 5)
            elif kind == "h":
                await event.answer("A verificar a Hacoo…")
                await self.hacoo_check()
            elif kind == "g":
                await event.answer("A obter as últimas ofertas (sem link)…")
                await self.force_recent(int(val) if val.isdigit() else 5, nolink=True)
            elif kind == "m":
                await self.menu_action(event, val)
            elif kind == "w":
                names = [n for n in self.web_sources if n != val]
                self.store.set("web_sources", names)
                await event.answer("Removido.")
                await event.edit(f"🗑 Canal {val} removido.")
            elif kind == "s" and self.client:
                cid = int(val)
                if self.store.get_source(cid):
                    self.store.remove_source(cid)
                    await event.answer("Fonte removida.")
                else:
                    title = ""
                    async for d in self.client.iter_dialogs(limit=300):
                        if d.id == cid:
                            title = d.name
                            break
                    self.store.add_source(cid, title)
                    await event.answer("Fonte ligada.")
                rows, _ = await self._dialog_buttons("src")
                await event.edit("Toca para ligar/desligar grupos de origem (✅ = ativo):", buttons=rows)
            elif kind == "d" and self.client:
                cid = int(val)
                title = ""
                async for d in self.client.iter_dialogs(limit=300):
                    if d.id == cid:
                        title = d.name
                        break
                d = self.ch.add_dest(cid, title or str(cid))
                await event.answer("Canal adicionado.")
                await event.edit(f"✅ Canal adicionado: {title} (canal {d['uid']}). Ajusta em 📺 Canais.")
            elif kind == "r":
                self.store.remove_source(int(val))
                await event.answer("Removida.")
                await event.edit("🗑 Fonte removida.")
        except Exception as e:
            log.exception("Erro num botão")
            await event.answer(f"Erro: {e}"[:190], alert=True)

    async def _mark(self, event, label: str) -> None:
        try:
            msg = await event.get_message()
            cap = (msg.raw_text or "")
            await event.edit(f"{label}\n\n{cap}"[:1000], buttons=None)
        except Exception:
            pass


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = Config.load()
    app = App(cfg)
    asyncio.run(app.start())


if __name__ == "__main__":
    main()
