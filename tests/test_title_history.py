"""Títulos reais do canal (histórico de novembro) -> português de Portugal."""
import pytest

from app.title_translation import translate_product_title as T

CASES = [
    ("Camiseta Casablanca💥👜 Muchos colores disponibles🚨♾", "T-shirt Casablanca💥👜 Muitas cores disponíveis🚨♾"),
    ("Bolso Coach en varios colores", "Mala Coach em várias cores"),
    ("Chaqueta Canada Goose💥👜 Muchos colores disponibles♾🚨", "Casaco Canada Goose💥👜 Muitas cores disponíveis♾🚨"),
    ("Suéter Carhartt💥👜", "Camisola Carhartt💥👜"),
    ("Jersey Comme Des Garçons💥👜", "Camisola Comme Des Garçons💥👜"),
    ("Pantalón The North Face 💥👜", "Calças The North Face 💥👜"),
    ("‼️PARA NIÑOS‼️", "‼️PARA CRIANÇAS‼️"),
    ("Pulsera Swarovski💥👜", "Pulseira Swarovski💥👜"),
    ("Gafas Tiffany & Co 💥👜", "Óculos Tiffany & Co 💥👜"),
    ("Conjunto Adidas Año Nuevo Chino", "Conjunto Adidas Ano Novo Chinês"),
    ("NUEVA Camiseta de varios equipos⚽️", "NOVA T-shirt de várias equipas⚽️"),
    ("Nike P-6000 en Hacoo", "Nike P-6000 na Hacoo"),
    ("Dior B30 en Hacoo y hasta la talla 47", "Dior B30 na Hacoo e até ao tamanho 47"),
    ("Sweatshirt Ralph Lauren con cremallera en várias cores", "Sweatshirt Ralph Lauren com fecho de correr em várias cores"),
    ("Riñonera The North Face", "Bolsa de cintura The North Face"),
    ("Tallas PEQUEÑAS", "Tamanhos pequenos"),
]


@pytest.mark.parametrize(("src", "expected"), CASES)
def test_real_channel_titles(src, expected):
    assert T(src) == expected


def test_camouflaged_link_notice_is_translated():
    src = ("Nike Air Force 1 en Hacoo ‼️ ENLACE CAMUFLADO, el producto correcto es el que aparece en la imagen guía "
           "que comparto, es decir, el producto que te llegará es el que aparece en la derecha")
    out = T(src)
    assert out.startswith("Nike Air Force 1 na Hacoo ‼️ LINK CAMUFLADO: o produto correto") and "à direita" in out
    assert " el " not in out


def test_already_portuguese_titles_are_stable():
    for t in ("T-shirt Stone Island", "Mala Carolina Herrera em várias cores", "Adidas Samba OG leopardo"):
        assert T(t) == t and T(T(t)) == t
