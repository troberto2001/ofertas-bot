"""Relatório de comissões da Hacoo: leitura tolerante da resposta e formatação.

Os valores da Hacoo vêm em CÊNTIMOS e as datas em milissegundos (a própria página
divide por 100 e formata os milissegundos).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Lisbon")


def extract_orders(obj, _depth: int = 0) -> list[dict]:
    """Procura, em qualquer ponto do JSON, objetos com 'orderNo' (as linhas do relatório)."""
    found: list[dict] = []
    if _depth > 8:
        return found
    if isinstance(obj, dict):
        if "orderNo" in obj:
            return [obj]
        for v in obj.values():
            found += extract_orders(v, _depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            found += extract_orders(v, _depth + 1)
    return found


def _int(v) -> int | None:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


def is_canceled(rec: dict) -> bool:
    """Qualquer campo de estado em texto que diga cancelada/canceled/cancelled."""
    for k, v in rec.items():
        if "status" in str(k).lower() and isinstance(v, str) and "cancel" in v.lower():
            return True
    return False


def normalize(rec: dict) -> dict | None:
    """Uma linha do relatório -> {order_no, created_ms, amount (cêntimos), sign_amount, status, currency}."""
    no = rec.get("orderNo")
    created = _int(rec.get("createTime"))
    if not no or created is None:
        return None
    amount = _int(rec.get("totalCommissionAmount"))
    if amount is None:
        amount = _int(rec.get("commissionAmount"))
    sign = _int(rec.get("signTotalCommissionAmount"))
    if sign is None:
        sign = _int(rec.get("signCommissionAmount"))
    status = str(rec.get("orderStatus") or "")
    if is_canceled(rec):
        amount = 0  # canceladas não contam
    return {
        "order_no": str(no), "created_ms": created, "amount": max(amount or 0, 0), "sign_amount": sign,
        "status": status, "currency": rec.get("currency") or None,
    }


def money(cents: int, currency: str = "USD") -> str:
    s = f"{cents / 100:,.2f}"  # 1,234.56
    if currency in ("$", "USD"):
        return f"US${s}"
    return f"{s} {currency}".strip()


def now_lisbon() -> datetime:
    return datetime.now(TZ)


def day_bounds_ms(d: date) -> tuple[int, int]:
    start = datetime(d.year, d.month, d.day, tzinfo=TZ)
    end = start + timedelta(days=1)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def next_slot(now: datetime) -> datetime:
    """Próxima hora certa ou meia hora (Lisboa), com 20 s de folga para a Hacoo registar a encomenda."""
    base = now.replace(second=0, microsecond=0)
    base += timedelta(minutes=(30 - base.minute % 30) or 30)
    return base + timedelta(seconds=20)


def window_label(slot: datetime) -> str:
    end = slot.replace(second=0, microsecond=0)
    return f"{(end - timedelta(minutes=30)):%H:%M}–{end:%H:%M}"
