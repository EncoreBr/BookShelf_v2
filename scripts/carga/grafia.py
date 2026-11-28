"""Grafia atualizada para textos em português anteriores ao Formulário Ortográfico de 1943.

Regra do projeto (decisão do PO, 28/11/2026): o leitor mostra a grafia atualizada por
padrão e guarda a original. Esta conversão é APROXIMADA: corrige os padrões mais
frequentes (consoantes gregas, consoantes dobradas, y, h no meio da palavra e um
dicionário de palavras comuns). Não mexe em acentuação nem em nomes próprios.
O PO revisa uma amostra de cada livro antes de publicar.
"""
import re

# Palavras frequentes cuja forma antiga as regras abaixo não resolvem sozinhas.
DICIONARIO = {
    "hontem": "ontem", "sahir": "sair", "sahiu": "saiu", "sahia": "saía", "sahi": "saí",
    "cahir": "cair", "cahiu": "caiu", "cahia": "caía", "prohibir": "proibir",
    "prohibido": "proibido", "comprehender": "compreender", "comprehendeu": "compreendeu",
    "comprehendo": "compreendo", "comprehensão": "compreensão", "Deos": "Deus",
    "acto": "ato", "actos": "atos", "actor": "ator", "actriz": "atriz", "acção": "ação",
    "acções": "ações", "director": "diretor", "directora": "diretora", "exacto": "exato",
    "exactamente": "exatamente", "affecto": "afeto", "afecto": "afeto", "objecto": "objeto",
    "projecto": "projeto", "aspecto": "aspecto", "respeito": "respeito", "fructo": "fruto",
    "fructos": "frutos", "escripto": "escrito", "escriptor": "escritor", "assumpto": "assunto",
    "prompto": "pronto", "promptamente": "prontamente", "baptismo": "batismo",
    "baptizar": "batizar", "Egypto": "Egito", "egypcio": "egípcio", "sciencia": "ciência",
    "scena": "cena", "scenas": "cenas", "sceptico": "cético", "annos": "anos", "anno": "ano",
    "elle": "ele", "elles": "eles", "ella": "ela", "ellas": "elas", "aquelle": "aquele",
    "aquella": "aquela", "aquelles": "aqueles", "aquellas": "aquelas", "daquelle": "daquele",
    "daquella": "daquela", "naquelle": "naquele", "naquella": "naquela", "delle": "dele",
    "della": "dela", "nelle": "nele", "nella": "nela", "bello": "belo", "bella": "bela",
    "cavallo": "cavalo", "cabello": "cabelo", "cabellos": "cabelos", "fallar": "falar",
    "fallou": "falou", "mez": "mês", "portuguez": "português", "inglez": "inglês",
    "francez": "francês", "atraz": "atrás", "atravez": "através", "traz": "traz",
    "voz": "voz", "paiz": "país", "logar": "lugar", "logares": "lugares",
}

# Excecoes: palavras atuais que as regras estragariam.
PRESERVAR = {"aspecto", "respeito", "pacto", "facto", "tacto", "traz", "voz"}

_REGRAS = [
    (re.compile(r"ph"), "f"),
    (re.compile(r"th"), "t"),
    (re.compile(r"rh"), "r"),
    (re.compile(r"(?<=[a-zà-ü])y(?=[a-zà-ü])"), "i"),
    (re.compile(r"(?<=[a-zà-ü])y\b"), "i"),
    (re.compile(r"([bdfglmnpt])\1"), r"\1"),          # ll, mm, nn, tt, pp, ff, gg, dd, bb
    (re.compile(r"cc(?=[aou])"), "c"),                # accommodar -> acomodar
    (re.compile(r"(?<=[aeiou])h(?=[aeiou])"), ""),    # sahida -> saida (acento fica para revisao)
]

_PALAVRA = re.compile(r"[A-Za-zÀ-ÿ]+")


def _casar_caixa(original: str, nova: str) -> str:
    if original.isupper() and len(original) > 1:
        return nova.upper()
    if original[0].isupper():
        return nova[0].upper() + nova[1:]
    return nova


def atualizar_palavra(p: str) -> str:
    baixa = p.lower()
    if baixa in PRESERVAR:
        return p
    if p in DICIONARIO:
        return DICIONARIO[p]
    if baixa in DICIONARIO:
        return _casar_caixa(p, DICIONARIO[baixa])
    # Nome próprio (maiúscula no meio da frase) fica como está; o início de frase
    # também, por segurança: a revisão do PO cobre esses casos.
    if p[0].isupper():
        return p
    nova = baixa
    for regra, troca in _REGRAS:
        nova = regra.sub(troca, nova)
    return nova if nova != baixa else p


def atualizar(texto: str) -> str:
    """Devolve o texto na grafia atualizada (aproximada)."""
    return _PALAVRA.sub(lambda m: atualizar_palavra(m.group(0)), texto)


def taxa_de_mudanca(original: str, atualizado: str) -> float:
    """% de palavras alteradas: ajuda o PO a decidir quais livros revisar primeiro."""
    a, b = _PALAVRA.findall(original), _PALAVRA.findall(atualizado)
    if not a:
        return 0.0
    return round(100 * sum(1 for x, y in zip(a, b) if x != y) / len(a), 2)
