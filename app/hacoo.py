"""Hacoo's own generator in an isolated browser; no password persistence.

Selectors checked against the public en-GB site on 2026-10-27. Never log
Playwright exceptions: they can include input values, cookies or page content.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger("ofertas.hacoo")

ORIGIN = "https://affiliate.hacoo.app"
GENERATOR = ORIGIN + "/en-GB/promotion/link"
SIGN_IN = ORIGIN + "/en-GB/sign"
REPORTS = ORIGIN + "/en-GB/conversion/reports"
PRODUCT_HOSTS = ("hacoo.app", "hacoo.pl", "hacoo.com")
RESULT_HOSTS = PRODUCT_HOSTS + ("onlyaff.app",)
INPUT = "textarea:not([readonly])"
OUTPUT = '[role="dialog"] textarea[readonly]'


class HacooError(Exception):
    """Only fixed, safe messages may cross this boundary."""


class _Transient(Exception):
    """Falha do browser: guarda só a fase e o TIPO do erro, nunca a mensagem (pode ter dados)."""
    def __init__(self, step: str, kind: str):
        super().__init__(step)
        self.step, self.kind = step, kind


class LoginRequired(HacooError):
    def __init__(self):
        super().__init__("Sessão Hacoo ausente ou expirada. Usa /hacoo_login em privado.")


def allowed_url(url: str, hosts: tuple[str, ...]) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.port in (None, 443)
                and not p.username and not p.password
                and not any(c.isspace() for c in url)
                and any(p.hostname == h or (p.hostname or "").endswith("." + h) for h in hosts))
    except ValueError:
        return False


def product_url(url: str) -> str:
    if not allowed_url(url, PRODUCT_HOSTS):
        raise HacooError("Domínio de produto Hacoo não autorizado.")
    p = urlsplit(url)
    match = re.search(r"/(?:detail|p)/(\d+)(?:/|$)", p.path)
    if not match:
        raise HacooError("O link Hacoo não contém um produto reconhecido.")
    # Strip the previous affiliate's parameters before asking Hacoo to generate.
    return f"https://{p.hostname}{p.path[:match.end(1)]}"


def result_url(value: str, source: str) -> str:
    value = value.strip()
    if not allowed_url(value, RESULT_HOSTS) or value == source:
        raise HacooError("O gerador Hacoo não devolveu um link de afiliado válido.")
    if allowed_url(value, PRODUCT_HOSTS):
        if product_url(value) != source or not urlsplit(value).query:
            raise HacooError("O gerador Hacoo devolveu um produto inesperado.")
    return value


class SessionVault:
    """Authenticated encryption, atomic writes, owner binding and bounded age."""
    def __init__(self, path: Path, key: str, ttl: int = 7 * 86400):
        self.path, self.ttl = path, ttl
        self.cipher = None
        if key:
            try:
                self.cipher = Fernet(key.encode("ascii"))
            except (ValueError, UnicodeError):
                raise HacooError("HACOO_SESSION_KEY inválida; gera uma chave Fernet.") from None

    def require_key(self):
        if self.cipher is None:
            raise HacooError("Configura HACOO_SESSION_KEY no servidor antes de /hacoo_login.")

    def load(self, owner: int) -> dict:
        self.require_key()
        try:
            data = json.loads(self.cipher.decrypt(self.path.read_bytes(), ttl=self.ttl))
            if data["owner"] != owner or data["version"] != 1:
                raise ValueError
            if time.time() - data["created"] > self.ttl:
                raise ValueError
            return data
        except (OSError, InvalidToken, ValueError, KeyError, TypeError):
            raise LoginRequired() from None

    def save(self, owner: int, state: dict, created: float | None = None):
        self.require_key()
        data = {"version": 1, "owner": owner, "created": created or time.time(), "state": state}
        encrypted = self.cipher.encrypt(json.dumps(data).encode())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".hacoo-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(name, 0o600)
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)

    def clear(self):
        self.path.unlink(missing_ok=True)


class HacooGenerator:
    def __init__(self, vault: SessionVault, credentials: tuple[str, str] | None = None):
        self.vault = vault
        self._credentials = credentials  # só em memória; vêm do .env do servidor (opcional)
        self.lock = asyncio.Lock()
        self._pw = self._browser = None
        self.last_failure: dict | None = None  # estado da página na última falha (memória; só /hacoo_teste)
        self.last_reports: dict | None = None  # diagnóstico do último relatório (só caminhos e nomes de campos)
        self.last_run: dict | None = None  # {'relogged': bool, 'retries': int} da última conversão

    @property
    def auto_login(self) -> bool:
        return self._credentials is not None

    @asynccontextmanager
    async def _page(self, state=None):
        from playwright.async_api import async_playwright

        if self._browser is None or not self._browser.is_connected():
            if self._pw is not None:
                await self._pw.stop()
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=True)
        context = await self._browser.new_context(storage_state=state, locale="en-GB")
        try:
            page = await context.new_page()
            page.set_default_timeout(15000)
            page.set_default_navigation_timeout(30000)
            yield page, context
        finally:
            await context.close()

    @staticmethod
    def _check_origin(page):
        if urlsplit(page.url).scheme != "https" or urlsplit(page.url).netloc != "affiliate.hacoo.app":
            raise HacooError("A página de autenticação Hacoo mudou de endereço.")

    async def _open_generator(self, page):
        await page.goto(GENERATOR, wait_until="domcontentloaded")
        try:
            await page.locator(INPUT).wait_for(state="visible")
        except Exception:
            if re.search(r"/(?:join|sign|verify)(?:[/?-]|$)", page.url):
                raise LoginRequired() from None
            raise HacooError("Gerador Hacoo indisponível ou conta sem acesso à promoção de produtos.") from None
        self._check_origin(page)

    async def login(self, owner: int, email: str, password: str):
        self.vault.require_key()
        async with self.lock:
            await self._login_locked(owner, email, password)

    async def _login_locked(self, owner: int, email: str, password: str):
        try:
            async with asyncio.timeout(90), self._page() as (page, context):
                await page.goto(SIGN_IN, wait_until="domcontentloaded")
                await page.get_by_placeholder("Email", exact=True).wait_for(state="visible")
                self._check_origin(page)
                await page.get_by_placeholder("Email", exact=True).fill(email)
                await page.get_by_placeholder("Password", exact=True).fill(password)
                await page.get_by_role("tabpanel").get_by_role("button", name="Sign In", exact=True).click()
                await page.get_by_placeholder("Password", exact=True).wait_for(state="hidden")
                await self._open_generator(page)
                self.vault.save(owner, await context.storage_state())
        except HacooError:
            raise
        except Exception:
            raise HacooError("Login Hacoo não concluído. Verifica as credenciais e o acesso ao programa; se houver verificação adicional, conclui-a no site.") from None

    async def convert(self, owner: int, url: str) -> str:
        source = product_url(url)
        async with self.lock:
            relogged = False
            failures = 0
            while True:
                try:
                    try:
                        session = self.vault.load(owner)
                    except LoginRequired:
                        if self._credentials is None or relogged:
                            raise
                        relogged = True  # sem sessão guardada: autentica sozinho
                        log.info("Hacoo: sem sessão válida, a autenticar automaticamente.")
                        await self._login_locked(owner, *self._credentials)
                        session = self.vault.load(owner)
                    result = await self._convert_once(owner, source, session)
                    self.last_run = {"relogged": relogged, "retries": failures}
                    return result
                except LoginRequired:
                    self.vault.clear()
                    if self._credentials is not None and not relogged:
                        relogged = True  # o site recusou a sessão: autentica de novo e repete
                        log.info("Hacoo: sessão recusada pelo site, a autenticar automaticamente.")
                        await self._login_locked(owner, *self._credentials)
                        continue
                    raise
                except HacooError:
                    raise
                except _Transient as exc:
                    failures += 1
                    log.warning("Hacoo: falha na fase '%s' (%s), tentativa %d de 2.", exc.step, exc.kind, failures)
                    await self.close()  # a próxima tentativa usa um browser novo
                    if failures >= 2:
                        raise HacooError(
                            f"Conversão Hacoo falhou ou excedeu o tempo limite (fase: {exc.step}). "
                            "Não publiquei; verifica /hacoo_estado ou volta a usar /hacoo_login."
                        ) from None

    async def _convert_once(self, owner: int, source: str, session: dict) -> str:
        step = "abrir o gerador"
        try:
            async with asyncio.timeout(75), self._page(session["state"]) as (page, context):
                try:
                    await self._open_generator(page)
                    await self._dismiss_notices(page)
                    step = "colar o link"
                    await page.locator(INPUT).fill(source)
                    step = "criar o link"
                    await self._click_create(page)
                    step = "ler o resultado"
                    output = page.locator(OUTPUT)
                    await output.wait_for(state="visible")
                    result = result_url(await output.input_value(), source)
                except HacooError:
                    raise
                except Exception as exc:
                    await self._diagnose(page, step, type(exc).__name__)
                    raise
                self.vault.save(owner, await context.storage_state(), session["created"])
                return result
        except HacooError:
            raise
        except Exception as exc:
            raise _Transient(step, type(exc).__name__) from None

    @staticmethod
    async def _dismiss_notices(page) -> int:
        """Fecha os avisos da Hacoo (ex.: "Violation Penalty Announcement" com botão "Got it!") que
        tapam a página a cada sessão nova. Só carrega em botões de confirmação inócuos."""
        closed = 0
        for _ in range(5):
            ok = page.get_by_role("button", name=re.compile(r"^\s*(got\s+it!?|i\s+know|understood|ok|okay)\s*$", re.I)).first
            try:
                if not await ok.is_visible():
                    break
                await ok.click(timeout=5000)
            except Exception:
                break
            closed += 1
            await page.wait_for_timeout(400)
        return closed

    async def _click_create(self, page):
        """Carrega em "Create Link". Se algo tapar o botão, fecha avisos e insiste."""
        await self._dismiss_notices(page)
        button = page.get_by_role("button", name=re.compile(r"^\s*(create|generate)\s+link\s*$", re.I)).first
        try:
            await button.click(timeout=8000)
        except Exception:
            await self._dismiss_notices(page)
            await page.keyboard.press("Escape")
            await button.click(timeout=8000, force=True)

    async def _diagnose(self, page, step: str, kind: str) -> None:
        """Guarda o estado da página no momento da falha (só em memória, para /hacoo_teste).
        Sem query string, cookies nem valores de campos; o log leva só o caminho e os nomes dos botões."""
        try:
            async with asyncio.timeout(10):
                parts = urlsplit(page.url)
                where = f"{parts.netloc}{parts.path}"
                buttons = [" ".join(b.split())[:30] for b in await page.get_by_role("button").all_inner_texts()][:12]
                shot = await page.screenshot(type="jpeg", quality=60)
            self.last_failure = {"step": step, "kind": kind, "where": where, "buttons": buttons, "shot": shot}
            log.warning("Hacoo: diagnóstico fase '%s' (%s) em %s; botões: %s", step, kind, where, buttons)
        except Exception:
            self.last_failure = None

    # ---------- relatório de comissões ----------
    async def fetch_orders(self, owner: int) -> list[dict]:
        """Lê as encomendas do relatório da Hacoo (linhas em bruto, valores em cêntimos)."""
        async with self.lock:
            relogged = False
            failures = 0
            while True:
                try:
                    try:
                        session = self.vault.load(owner)
                    except LoginRequired:
                        if self._credentials is None or relogged:
                            raise
                        relogged = True
                        await self._login_locked(owner, *self._credentials)
                        session = self.vault.load(owner)
                    return await self._reports_once(owner, session)
                except LoginRequired:
                    self.vault.clear()
                    if self._credentials is not None and not relogged:
                        relogged = True
                        await self._login_locked(owner, *self._credentials)
                        continue
                    raise
                except HacooError:
                    raise
                except _Transient as exc:
                    failures += 1
                    log.warning("Hacoo: relatório, falha na fase '%s' (%s), tentativa %d de 2.", exc.step, exc.kind, failures)
                    await self.close()
                    if failures >= 2:
                        raise HacooError(f"Não consegui ler o relatório de comissões (fase: {exc.step}).") from None

    async def _reports_once(self, owner: int, session: dict) -> list[dict]:
        from .commissions import extract_orders

        step = "abrir o relatório"
        try:
            async with asyncio.timeout(90), self._page(session["state"]) as (page, context):
                seen: list = []  # (pedido, resposta JSON) das chamadas ao relatório

                async def on_response(resp):
                    try:
                        req = resp.request
                        if "modelReportList" in (req.url + (req.post_data or "")):
                            seen.append((req, await resp.json()))
                    except Exception:
                        pass

                page.on("response", lambda r: asyncio.ensure_future(on_response(r)))
                try:
                    await page.goto(REPORTS, wait_until="domcontentloaded")
                    if re.search(r"/(?:join|sign|verify)(?:[/?-]|$)", page.url):
                        raise LoginRequired()
                    self._check_origin(page)
                    step = "ler o relatório"
                    for _ in range(60):
                        if seen:
                            break
                        await self._dismiss_notices(page)
                        await asyncio.sleep(0.5)
                    if not seen:
                        raise TimeoutError("sem resposta do relatório")
                    orders = extract_orders(seen[-1][1])
                    orders = await self._replay_bigger_page(context, seen[-1][0], orders)
                except (HacooError, LoginRequired):
                    raise
                except Exception as exc:
                    await self._diagnose(page, step, type(exc).__name__)
                    raise
                self.last_reports = {
                    "paths": sorted({urlsplit(r.url).path for r, _ in seen}),
                    "n": len(orders),
                    "fields": sorted(orders[0].keys()) if orders else [],
                }
                self.vault.save(owner, await context.storage_state(), session["created"])
                return orders
        except (HacooError, LoginRequired):
            raise
        except Exception as exc:
            raise _Transient(step, type(exc).__name__) from None

    @staticmethod
    async def _replay_bigger_page(context, req, orders: list[dict]) -> list[dict]:
        """Se a primeira página vier cheia, repete o mesmo pedido com um tamanho de página maior.
        Melhor esforço: sem o formato esperado, fica-se com a primeira página."""
        from .commissions import extract_orders

        try:
            body = req.post_data_json
            if not isinstance(body, (dict, list)):
                return orders
            changed = []

            def bump(o):
                if isinstance(o, dict):
                    for k, v in o.items():
                        if re.fullmatch(r"(?i)page_?size|size|limit", k) and isinstance(v, int) and v < 200:
                            o[k] = 200
                            changed.append(k)
                        else:
                            bump(v)
                elif isinstance(o, list):
                    for v in o:
                        bump(v)

            bump(body)
            if not changed:
                return orders
            resp = await context.request.fetch(
                req.url, method=req.method, headers=req.headers, data=json.dumps(body), timeout=20000
            )
            bigger = extract_orders(await resp.json())
            return bigger if len(bigger) >= len(orders) else orders
        except Exception:
            return orders

    async def logout(self):
        async with self.lock:
            self.vault.clear()
            await self.close()

    async def close(self):
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
