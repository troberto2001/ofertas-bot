"""Títulos em espanhol -> português de Portugal (dicionário fixo, sem serviços externos).

Regras (conservadoras, para nunca estragar marcas nem modelos):
- só traduz a palavra de produto no INÍCIO do título (Camiseta -> T-shirt) e os
  complementos que vêm logo a seguir (de mujer -> de senhora); o resto fica igual;
- frases fixas conhecidas (ex.: "Muchos colores disponibles") traduzem em qualquer posição;
- o que não está no dicionário não se mexe.
"""
from __future__ import annotations

import re

# Palavra(s) de produto no início do título. Usa o vocabulário do próprio canal.
HEADS: dict[str, str] = {
    "camiseta": "T-shirt", "camisetas": "T-shirts", "playera": "T-shirt",
    "bolso": "Mala", "bolsos": "Malas", "bolso bandolera": "Mala a tiracolo", "bandolera": "Mala a tiracolo",
    "sudadera": "Sweatshirt", "sudaderas": "Sweatshirts",
    "chaqueta": "Casaco", "chaquetas": "Casacos", "abrigo": "Casaco", "abrigos": "Casacos",
    "suéter": "Camisola", "sueter": "Camisola", "jersey": "Camisola", "jerséis": "Camisolas",
    "pantalón": "Calças", "pantalon": "Calças", "pantalones": "Calças",
    "pantalones cortos": "Calções", "pantalón corto": "Calções", "short": "Calções", "shorts": "Calções",
    "pantalones vaqueros": "Calças de ganga", "pantalón vaquero": "Calças de ganga", "vaqueros": "Calças de ganga",
    "zapatillas": "Sapatilhas", "zapatilla": "Sapatilha", "zapatos": "Sapatos",
    "gafas": "Óculos", "cinturón": "Cinto", "cinturon": "Cinto",
    "cartera": "Carteira", "monedero": "Porta-moedas", "tarjetero": "Porta-cartões",
    "pulsera": "Pulseira", "brazalete": "Bracelete", "collar": "Colar", "anillo": "Anel",
    "pendientes": "Brincos", "gorra": "Boné", "calcetines": "Meias", "bufanda": "Cachecol",
    "guantes": "Luvas", "falda": "Saia", "chaleco": "Colete", "pijama": "Pijama",
    "chándal": "Fato de treino", "chandal": "Fato de treino", "bañador": "Fato de banho",
    "riñonera": "Bolsa de cintura", "neceser": "Necessaire", "cortavientos": "Corta-vento",
    "mallas": "Leggings", "zuecos": "Socas", "sandalias": "Sandálias", "chanclas": "Chinelos",
    "mocasines": "Mocassins", "calzoncillos": "Boxers", "equipación": "Equipamento",
    "auriculares": "Auscultadores", "funda": "Capa", "llavero": "Porta-chaves", "reloj": "Relógio",
    "sombrero": "Chapéu", "toalla": "Toalha", "camisa": "Camisa", "nueva": "NOVA",
}

# Complementos que, colados ao produto, também se traduzem ("" = apagar).
MODS: dict[str, str] = {
    "de mujer": "de senhora", "de hombre": "de homem", "de niño": "de criança", "de niña": "de criança",
    "de niños": "de criança", "de manga larga": "de manga comprida", "de manga corta": "de manga curta",
    "de algodón": "de algodão", "de punto": "de malha", "de invierno": "de inverno", "de verano": "de verão",
    "con capucha": "com capuz", "con cremallera": "com fecho de correr", "de deporte": "", "deportivas": "",
    "de fútbol": "de futebol", "inalámbricos": "sem fios", "inalámbricas": "sem fios",
    "mujer": "de senhora", "hombre": "de homem", "trenzado": "entrançado", "de varios equipos": "de várias equipas",
    "vaquero": "de ganga", "por separado": "em separado",
}

# Frases fixas do canal, em qualquer posição do título.
PHRASES: dict[str, str] = {
    "muchos colores disponibles": "Muitas cores disponíveis",
    "en varios colores": "em várias cores", "en várias cores": "em várias cores", "en muitas cores": "em muitas cores",
    "en hacoo": "na Hacoo",
    "para niños": "para crianças", "para ninos": "para crianças",
    "tallas pequeñas": "Tamanhos pequenos", "se agotan rápido": "esgotam rápido",
    "enlace oculto": "Link oculto", "enlace camuflado": "Link camuflado",
    "foto real de cómo llega": "foto real de como chega", "fotos reales de cómo llega": "fotos reais de como chega",
    "y hasta la talla": "e até ao tamanho", "con cremallera": "com fecho de correr",
    "año nuevo chino": "Ano Novo Chinês", "año nuevo": "Ano Novo",
    "pedid una talla más": "pede um tamanho acima",
    "enlace camuflado el producto correcto es el que aparece en la imagen guía que comparto es decir el producto "
    "que te llegará es el que aparece en la derecha": "LINK CAMUFLADO: o produto correto é o que aparece na "
    "imagem guia que partilho, ou seja, o produto que vais receber é o que aparece à direita",
}


def _rx(words: dict[str, str]) -> str:
    keys = sorted(words, key=len, reverse=True)
    return "|".join(r"[\s,]+".join(map(re.escape, k.split())) for k in keys)


def _norm(s: str) -> str:
    return " ".join(s.lower().replace(",", " ").split())


def _case(src: str, pt: str) -> str:
    if not pt:
        return pt
    letters = [c for c in src if c.isalpha()]
    if len(letters) > 1 and all(c.isupper() for c in letters):
        return pt.upper()
    if src[:1].islower():
        return pt[:1].lower() + pt[1:]
    return pt


_PREFIX = r"(?:[\s\[(]|[^\w\s#@/:.\-\[\]()])*"
_HEAD = re.compile(rf"^({_PREFIX})({_rx(HEADS)})(?=[\s\])]|$|[^\w\-#@/:.])", re.I)
_MOD = re.compile(rf"^(\s+)({_rx(MODS)})(?=[\s\])]|$|[^\w\-#@/:.])", re.I)
_PHRASE = re.compile(rf"(?<!\w)({_rx(PHRASES)})(?!\w)", re.I)


def translate_product_title(title: str) -> str:
    if not title:
        return title
    out = _PHRASE.sub(lambda m: _case(m.group(1), PHRASES[_norm(m.group(1))]), title)
    m = _HEAD.match(out)
    if not m:
        return out
    pt = _case(m.group(2), HEADS[_norm(m.group(2))])
    rest = out[m.end():]
    if _norm(m.group(2)) == "nueva":  # "NUEVA Camiseta ..." -> "NOVA T-shirt ..."
        return out[: m.start(2)] + pt + translate_product_title(rest)
    upper = pt.isupper() and len(pt) > 1
    while True:
        mm = _MOD.match(rest)
        if not mm:
            break
        rep = MODS[_norm(mm.group(2))]
        if upper:
            rep = rep.upper()
        pt += (mm.group(1)[:1] + rep) if rep else ""
        rest = rest[mm.end():]
    return out[: m.start(2)] + pt + rest
