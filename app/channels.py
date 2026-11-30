"""Canais de destino e rotas (origem -> destino).

- Cada destino tem um número fixo (uid), um nome, e pode estar ligado ou desligado.
- Por omissão TODAS as origens alimentam TODOS os destinos. Só se guardam as
  exceções (rotas desligadas), por isso origens e destinos novos ficam logo ligados.
- A chave de anti-duplicados do destino 1 é a de sempre; os outros levam "@uid".
"""
from __future__ import annotations

import re


class Channels:
    def __init__(self, store):
        self.store = store

    # ---------- destinos ----------
    def dests(self) -> list[dict]:
        d = self.store.get("dests")
        if d is None:  # migração: o antigo destino único passa a ser o canal 1
            legacy = self.store.get("dest")
            if not legacy:
                return []
            d = [{"uid": 1, "chat": legacy, "title": self.store.get("dest_title") or str(legacy), "enabled": True}]
        return [dict(x) for x in d]

    def _save(self, dests: list[dict]) -> None:
        self.store.set("dests", dests)
        self.store.set("dest_uid_seq", max([int(self.store.get("dest_uid_seq", 0))] + [x["uid"] for x in dests]))

    def get(self, uid: int) -> dict | None:
        return next((d for d in self.dests() if d["uid"] == uid), None)

    def enabled(self) -> list[dict]:
        return [d for d in self.dests() if d["enabled"]]

    def dest_chats(self) -> set[int]:
        return {d["chat"] for d in self.dests()}

    def add_dest(self, chat: int, title: str) -> dict:
        dests = self.dests()
        for d in dests:
            if d["chat"] == chat:
                d["title"] = title
                self._save(dests)
                return d
        seq = max([int(self.store.get("dest_uid_seq", 0))] + [d["uid"] for d in dests])
        d = {"uid": seq + 1, "chat": chat, "title": title, "enabled": True}
        dests.append(d)
        self._save(dests)
        return d

    def remove_dest(self, uid: int) -> bool:
        dests = self.dests()
        rest = [d for d in dests if d["uid"] != uid]
        if len(rest) == len(dests):
            return False
        self._save(rest)
        self.store.set("routes_off", [r for r in self.routes_off() if not r.startswith(f"{uid}|")])
        return True

    def toggle_dest(self, uid: int) -> bool | None:
        dests = self.dests()
        for d in dests:
            if d["uid"] == uid:
                d["enabled"] = not d["enabled"]
                self._save(dests)
                return d["enabled"]
        return None

    # ---------- rotas ----------
    def routes_off(self) -> list[str]:
        return list(self.store.get("routes_off", []))

    def route_on(self, uid: int, src: str) -> bool:
        return f"{uid}|{src}" not in self.routes_off()

    def toggle_route(self, uid: int, src: str) -> bool:
        off = self.routes_off()
        k = f"{uid}|{src}"
        if k in off:
            off.remove(k)
        else:
            off.append(k)
        self.store.set("routes_off", off)
        return k not in off

    def targets(self, src: str) -> list[dict]:
        """Destinos ligados que recebem desta origem."""
        return [d for d in self.enabled() if self.route_on(d["uid"], src)]

    # ---------- chaves ----------
    @staticmethod
    def suffix(uid: int) -> str:
        return "" if uid == 1 else f"@{uid}"

    @staticmethod
    def src_of(web: bool, chat_id: int, origin: str) -> str:
        """Identifica a origem: nome do canal (web) ou id do grupo (conta)."""
        if web:
            m = re.match(r"https://t\.me/([^/]+)/", origin or "")
            return m.group(1).lower() if m else ""
        return str(chat_id)
