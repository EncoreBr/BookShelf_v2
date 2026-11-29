"""Grafia atualizada para textos em português anteriores ao Formulário Ortográfico de 1943.

Regra do projeto (decisão do PO, 28/11/2026): o leitor mostra a grafia atualizada por
padrão e guarda a original.

Versão 3 (29/11/2026): além do dicionário, uma lista de frequência do português
brasileiro atual decide entre formas possíveis (paes → pais, não pães; arvores → árvores,
porque "arvores" do verbo arvorar é raríssimo), trata pronomes com hífen da grafia antiga
(consolal-o → consolá-lo, desnortea-o → desnorteia-o) e aplica mais regras da reforma.

Versão 2, guiada por dicionário:
  1. Junta as elisões antigas (n'um → num, d'aquelle → daquele) e corrige a crase antiga (á → à).
  2. Para cada palavra que NÃO existe no português atual, gera variantes com as regras da
     reforma (ph→f, th→t, y→i, consoantes dobradas e mudas, h no meio, ae→ai, z↔s, eo→eu…).
  3. Aceita a primeira variante que existe no dicionário pt-BR (LibreOffice/VERO), recolocando
     os acentos que o dicionário indica (caracteristicas → características).
  4. Na dúvida (mais de uma forma possível), não mexe. Palavra que já existe hoje nunca muda.

O dicionário expandido (≈10 milhões de formas) é gerado por `lexico.py` e lido de
LEXICO_PT (variável de ambiente) ou de .cache/lexico_pt.txt. Sem ele, o módulo usa só as
regras fixas da versão 1, menos precisas, e avisa.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path

AQUI = Path(__file__).resolve().parent
_PALAVRA = re.compile(r"[A-Za-zÀ-ÿ]+")


def sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


# ---------------------------------------------------------------- Dicionário

class Lexico:
    """Formas do português atual, indexadas pela forma minúscula sem acento."""

    def __init__(self, caminho: Path):
        self.por_chave: dict[str, str | tuple[str, ...]] = {}
        with open(caminho, encoding="utf-8") as f:
            for linha in f:
                forma = linha.rstrip("\n")
                if not forma or " " in forma:
                    continue
                chave = sem_acento(forma.lower())
                atual = self.por_chave.get(chave)
                if atual is None:
                    self.por_chave[chave] = forma
                elif isinstance(atual, str):
                    if atual != forma:
                        self.por_chave[chave] = (atual, forma)
                elif forma not in atual:
                    self.por_chave[chave] = atual + (forma,)

    def formas(self, chave: str) -> tuple[str, ...]:
        v = self.por_chave.get(chave)
        return () if v is None else ((v,) if isinstance(v, str) else v)

    def existe(self, palavra_minuscula: str) -> bool:
        fs = self.formas(sem_acento(palavra_minuscula))
        return any(f.lower() == palavra_minuscula for f in fs)


class Frequencias:
    """Frequência de uso no português brasileiro atual (FrequencyWords, legendas OpenSubtitles 2018)."""

    def __init__(self, caminho: Path):
        self.f: dict[str, int] = {}
        with open(caminho, encoding="utf-8") as arq:
            for linha in arq:
                partes = linha.split()
                if len(partes) == 2 and partes[1].isdigit():
                    self.f[partes[0]] = int(partes[1])

    def __call__(self, palavra: str) -> int:
        return self.f.get(palavra, 0)


_FREQ: Frequencias | None = None
_FREQ_TENTADA = False
_TRAVA = threading.Lock()  # vários livros em paralelo: carregar uma vez só, por completo


def frequencias() -> Frequencias | None:
    global _FREQ, _FREQ_TENTADA
    with _TRAVA:
      if not _FREQ_TENTADA:
        caminho = Path(os.environ.get("FREQ_PT", AQUI / ".cache" / "frequencias_pt.txt"))
        if caminho.exists():
            _FREQ = Frequencias(caminho)
        else:
            print(f"Aviso: frequências {caminho} ausentes; escolhas sem desempate por uso.", file=sys.stderr)
        _FREQ_TENTADA = True
    return _FREQ


def usar_frequencias(fq: Frequencias | None) -> None:
    global _FREQ, _FREQ_TENTADA
    _FREQ, _FREQ_TENTADA = fq, True
    _atualizar_minuscula.cache_clear()


_LEXICO: Lexico | None = None
_TRAVA_LEXICO = threading.Lock()
_LEXICO_TENTADO = False


def lexico() -> Lexico | None:
    global _LEXICO, _LEXICO_TENTADO
    with _TRAVA_LEXICO:
      if not _LEXICO_TENTADO:
        caminho = Path(os.environ.get("LEXICO_PT", AQUI / ".cache" / "lexico_pt.txt"))
        if caminho.exists():
            _LEXICO = Lexico(caminho)
        else:
            print(f"Aviso: dicionário {caminho} ausente; grafia só com regras fixas (v1).", file=sys.stderr)
        _LEXICO_TENTADO = True
    return _LEXICO


def usar_lexico(lx: Lexico | None) -> None:
    """Para testes: injeta um dicionário."""
    global _LEXICO, _LEXICO_TENTADO
    _LEXICO, _LEXICO_TENTADO = lx, True
    _atualizar_minuscula.cache_clear()


# ---------------------------------------------------------------- Regras da reforma

# Cada regra é opcional; o dicionário decide qual combinação vale.
_REGRAS_OPCIONAIS = [
    (re.compile(r"ph"), "f"),
    (re.compile(r"th"), "t"),
    (re.compile(r"rh"), "r"),
    (re.compile(r"y"), "i"),
    (re.compile(r"ch(?=[aou]|r|l)"), "c"),         # chimica, chronica, chlora
    (re.compile(r"([bdfglmnpt])\1"), r"\1"),        # elle, annos, commum, apparecer
    (re.compile(r"rr(?=[ei]n)"), "r"),              # occurrencia → ocorrência
    (re.compile(r"mpt"), "nt"),                     # prompto → pronto
    (re.compile(r"cc(?=[aouç])"), "c"),             # accommodar
    (re.compile(r"cç"), "ç"),                       # acção
    (re.compile(r"cc(?=[ei])"), "c"),               # occidental
    (re.compile(r"c(?=t)"), ""),                    # acto, director
    (re.compile(r"p(?=t)"), ""),                    # escripto, prompto
    (re.compile(r"pç"), "ç"),                       # assumpção
    (re.compile(r"m(?=n)"), ""),                    # damno, somno
    (re.compile(r"g(?=m)"), ""),                    # augmentar
    (re.compile(r"g(?=n)"), ""),                    # signal
    (re.compile(r"^sc"), "c"),                      # sciencia, scena
    (re.compile(r"(?<=[aeiouáéíóú])h(?=[aeiouáéíóú])"), ""),  # sahir, comprehender
    (re.compile(r"^h(?=[aeiou])"), ""),             # hontem, hum
    (re.compile(r"ae(?=s?$)"), "ai"),               # paradoxaes, vae, esponsaes, paes
    (re.compile(r"ea(?=s?$|m$)"), "eia"),           # desnortea → desnorteia, serpea
    (re.compile(r"(?<=[cr])ea"), "ia"),             # creança → criança
    (re.compile(r"ue(?=s$)"), "ui"),                # azues → azuis
    (re.compile(r"ch(?=[ei])"), "qu"),              # orchestra → orquestra
    (re.compile(r"xh"), "x"),                       # exhortar → exortar
    (re.compile(r"m(?=[sdtcfgzvq])"), "n"),         # comsigo, bemdita, emquanto → enquanto
    (re.compile(r"éo(?=s?$)"), "éu"),               # céo, chapéo, véo, réo
    (re.compile(r"éa(?=s?$)"), "eia"),              # idéa, assembléa
    (re.compile(r"(?<=[dt])ea(?=nt)"), "ia"),       # deante, adeante
    (re.compile(r"g(?=[ei])"), "j"),                # magestade, engeitado, geito
    (re.compile(r"(?<=[aeiou]n)c(?=[ie])"), "s"),   # anciedade → ansiedade
    (re.compile(r"(?<=[aeiou]n)ç"), "s"),           # cançado → cansado
    (re.compile(r"^ex(?=[tcp][^h])"), "es"),        # extrangeiro, expectaculo
    (re.compile(r"(?<=[aeiou])s(?=[aeiou])"), "ss"),# proseguir → prosseguir
    (re.compile(r"cc(?=r)"), "c"),                  # accrescentou
    (re.compile(r"^desh"), "des"),                  # deshonra
    (re.compile(r"an$"), "ã"),                      # irman, manhan
    (re.compile(r"ans$"), "ãs"),                    # irmans
    (re.compile(r"(?<=[aeiou])c(?=[ei])"), "ss"),   # socegar → sossegar
    (re.compile(r"^s(?=[ei])"), "c"),               # setim → cetim
    (re.compile(r"oe(?=s?$)"), "oi"),               # heroe
    (re.compile(r"eo(?=s?$)"), "eu"),               # chapeo, judeo
    (re.compile(r"z"), "s"),                        # paiz, paizagem, portuguez
    (re.compile(r"(?<=[aeiou])s(?=[aeiou])"), "z"), # analysar → analisar (via y), quasi
    (re.compile(r"i$"), "e"),                       # quasi → quase
    (re.compile(r"u$"), "o"),                       # (raro) Gutenberg
    (re.compile(r"x(?=c)"), ""),                    # exceptuar? (raro)
]

# Trocas de vogal: só para palavras que NÃO existem hoje (taboleiro → tabuleiro,
# creado → criado); a frequência escolhe. Nunca mexem em palavra válida.
_REGRAS_VOGAIS = [
    (re.compile(r"o(?=[^aeiou]+[aeiou])"), "u"),
    (re.compile(r"e(?=[^aeiou]+[aeiou])"), "i"),
    (re.compile(r"i(?=[^aeiou]+[aeiou])"), "e"),
    (re.compile(r"u(?=[^aeiou]+[aeiou])"), "o"),
]

_MAX_VARIANTES = 400

# Homógrafos: a forma sem acento existe hoje só como verbo raro (arvorar, reminiscenciar),
# mas no texto antigo é quase sempre o substantivo acentuado.
_PREFERIR_ACENTO = re.compile(
    r"(encia|encias|ancia|ancias|oria|orias|icia|icias|ario|arios|aria|arias|orio|orios|"
    r"eria|erias|uria|urias|ulo|ulos|ica|icas|ico|icos)$")
_PREFERIR_ACENTO_PALAVRAS = {
    "arvore", "arvores", "pagina", "paginas", "lagrima", "lagrimas", "musica", "musicas",
    "duvida", "duvidas", "pratica", "praticas", "noticia", "noticias", "historia", "historias",
    "gloria", "glorias", "memoria", "memorias", "materia", "materias", "camara", "camaras",
    "lampada", "lampadas", "sabado", "sabados", "numero", "numeros", "ultimo", "ultima",
    "ultimos", "ultimas", "proximo", "proxima", "unico", "unica", "publico", "publica",
    "papeis", "historias", "memorias", "contemporaneas",
}


def _acentuada(lx: "Lexico", p: str) -> str | None:
    """Forma acentuada única com a mesma chave (para homógrafos com verbo raro)."""
    cands = {f for f in lx.formas(sem_acento(p)) if f.lower() == f and f != p and sem_acento(f) == p}
    return cands.pop() if len(cands) == 1 else None


def _variantes(p: str, vogais: bool = False) -> list[str]:
    """Variantes em ordem de menos regras aplicadas para mais."""
    regras = _REGRAS_OPCIONAIS + (_REGRAS_VOGAIS if vogais else [])
    vistas = {p}
    camada = [p]
    saida = []
    for _ in range(4):  # até 4 regras combinadas
        proxima = []
        for v in camada:
            for regra, troca in regras:
                n = regra.sub(troca, v, count=1) if (regra, troca) in _REGRAS_VOGAIS else regra.sub(troca, v)
                if n != v and n not in vistas:
                    vistas.add(n)
                    proxima.append(n)
                    saida.append(n)
                    if len(saida) >= _MAX_VARIANTES:
                        return saida
        camada = proxima
        if not camada:
            break
    return saida


def _escolher(lx: Lexico, variante: str) -> str | None:
    formas = lx.formas(sem_acento(variante))
    minusculas = {f for f in formas if f.lower() == f}
    if variante in minusculas:
        return variante
    candidatas = {f for f in minusculas if sem_acento(f) == sem_acento(variante)}
    if len(candidatas) == 1:
        return candidatas.pop()
    return None


# Casos que as regras não alcançam (troca de vogal, monossílabos ambíguos).
EXCECOES = {
    "mez": "mês", "mezes": "meses", "occurrencia": "ocorrência", "occurrencias": "ocorrências",
    "occorrer": "ocorrer", "quiz": "quis", "poz": "pôs", "fez": "fez", "vez": "vez",
    "dous": "dois", "cousa": "coisa", "cousas": "coisas", "doudo": "doido", "louro": "louro",
    "hespanhol": "espanhol", "hespanha": "Espanha", "logar": "lugar", "logares": "lugares",
    "assucar": "açúcar", "ha": "há", "tres": "três", "té": "até",
    "cincoenta": "cinquenta", "peor": "pior", "peores": "piores", "teem": "têm", "têem": "têm",
    "vossê": "você", "vossês": "vocês", "poude": "pôde", "snr": "sr", "snrs": "srs",
    "despois": "depois", "comquanto": "conquanto", "porfim": "por fim", "aopé": "ao pé",
    "elrei": "el-rei", "sósinho": "sozinho", "sósinha": "sozinha", "egoa": "égua", "egoas": "éguas",
    "agoa": "água", "agoas": "águas", "ágoa": "água", "ágoas": "águas", "manhãa": "manhã", "egreja": "igreja", "egrejas": "igrejas", "deos": "deus", "braz": "brás", "papeis": "papéis",
}


# Quanto uma forma alternativa precisa ser mais usada para substituir uma palavra que já
# existe hoje (esta/está: 9×, fica; ha/há: 48×, troca; arvores/árvores: 41×, troca).
RAZAO_TROCA = 10
_ACENTO_ANTIGO = re.compile(r"[áéíóú]r[ae]s?$|[áéíóú]ra(m|s)?$")
_OXITONA_VERBAL = re.compile(r"(ara|era|ira|aras|eras|iras|aram|eram|iram)$")


def _candidatas(lx: "Lexico", p: str) -> list[str]:
    """Formas atuais possíveis para p: acentos que faltam e variantes da reforma."""
    vistas: list[str] = []
    for v in [p] + _variantes(p, vogais=not lx.existe(p)):
        for f in lx.formas(sem_acento(v)):
            if f.lower() == f and sem_acento(f) == sem_acento(v) and f not in vistas:
                vistas.append(f)
    return vistas


@lru_cache(maxsize=300_000)
def _atualizar_minuscula(p: str) -> str | None:
    if p in EXCECOES:
        return EXCECOES[p]
    lx = lexico()
    if lx is None:
        return None
    fq = frequencias()
    if fq is not None:
        cands = _candidatas(lx, p)
        if not cands:
            return None
        # acento antigo de mais-que-perfeito (deixára → deixara): sem o acento, se existir
        if p != sem_acento(p) and lx.existe(sem_acento(p)) and _ACENTO_ANTIGO.search(p):
            return sem_acento(p)
        melhor = max(cands, key=lambda c: (fq(c), -cands.index(c)))
        if lx.existe(p):
            if len(p) <= 3 or _OXITONA_VERBAL.search(sem_acento(melhor)) and sem_acento(melhor) == p:
                return p  # si/se, enterrara/enterrará: nunca troca palavra curta nem tempo verbal
            return melhor if fq(melhor) >= RAZAO_TROCA * fq(p) + 20 else p
        if fq(melhor) > 0:
            return melhor
        # sem uso registrado: segue a ordem (acento primeiro, depois menos regras)
    if lx.existe(p):
        if (p in _PREFERIR_ACENTO_PALAVRAS or _PREFERIR_ACENTO.search(p)) and (a := _acentuada(lx, p)):
            return a
        return p
    # z final antigo vira s com acento (paiz → país, mez → mês, portuguez → português)
    if p.endswith("z") and (a := _acentuada(lx, p[:-1] + "s")):
        return a
    # 1) só acento faltando (caracteristicas → características)
    if (e := _escolher(lx, p)):
        return e
    # 2) regras da reforma + acento
    for v in _variantes(p):
        if (e := _escolher(lx, v)):
            return e
    return None


def _casar_caixa(original: str, nova: str) -> str:
    if original.isupper() and len(original) > 1:
        return nova.upper()
    if original[0].isupper():
        return nova[0].upper() + nova[1:]
    return nova


def _nome_proprio(lx: Lexico, p: str) -> str | None:
    """Nome próprio antigo que o dicionário conhece com maiúscula (Egypto → Egito)."""
    baixa = p.lower()
    for v in [baixa] + _variantes(baixa):
        formas = [f for f in lx.formas(sem_acento(v)) if f[:1].isupper() and f[1:] == f[1:].lower() and len(f) > 1]
        if len(formas) == 1:
            return formas[0]
    return None


_INTOCAVEIS = {"à", "às", "À", "Às"}


def atualizar_palavra(p: str) -> str:
    if p in _INTOCAVEIS:
        return p
    lx = lexico()
    if lx is None:
        return _v1_palavra(p)
    baixa = p.lower()
    if p[0].isupper():
        if any(f == p for f in lx.formas(sem_acento(baixa))) and not lx.existe(baixa):
            return p  # nome próprio que existe assim (Sá, Lisboa)
        nova = _atualizar_minuscula(baixa)  # mesma regra das minúsculas (Memorias → Memórias)
        if nova is not None:
            return _casar_caixa(p, nova) if nova != baixa else p
        prop = _nome_proprio(lx, p)
        return prop if prop else p
    nova = _atualizar_minuscula(baixa)
    return nova if nova is not None else p


# ---------------------------------------------------------------- Elisões e crase

_JUNTAR = {
    "um": "num", "uma": "numa", "uns": "nuns", "umas": "numas",
}
_DE_ARTIGO = {"um", "uma", "uns", "umas"}
_ELISAO = re.compile(r"\b([dDnN])['’]([A-Za-zÀ-ÿ]+)")
_ELISAO_PRONOME = re.compile(r"\b([Ll])h['’](?=[oa]s?\b)")          # lh'o → lho (lhe + o)
_ELISAO_OUTR = re.compile(r"\b([Oo])utr['’](?=[A-Za-zÀ-ÿ])")        # outr'hora → outrora
_CRASE = re.compile(r"(?<![A-Za-zÀ-ÿ])([áÁ])(s?)(?![A-Za-zÀ-ÿ])")


def _elisao(m: re.Match) -> str:
    letra, resto = m.group(1), m.group(2)
    baixa = resto.lower()
    if letra in "nN" and baixa in _JUNTAR:
        r = _JUNTAR[baixa]
        return r.capitalize() if letra.isupper() else r
    if letra in "dD" and baixa in _DE_ARTIGO:
        return ("De " if letra.isupper() else "de ") + resto
    junto = atualizar_palavra(letra + resto)
    lx = lexico()
    if lx is None or lx.existe(junto.lower()):
        return junto
    prep = {"d": "de", "n": "em"}[letra.lower()]
    return (prep.capitalize() if letra.isupper() else prep) + " " + atualizar_palavra(resto)


# Pronome com "l" da grafia antiga: consolal-o → consolá-lo, detel-a → detê-la,
# surprehendel-as → surpreendê-las, partil-o → parti-lo, eil-a → ei-la.
_ENCLISE_L = re.compile(r"\b([A-Za-zÀ-ÿ]+?)([aeiouAEIOU])l-(o|a|os|as)\b")
_ACENTO_INFINITIVO = {"a": "á", "e": "ê", "i": "i", "o": "ô", "u": "u"}


def _enclise(m: re.Match) -> str:
    radical, vogal, pron = m.group(1), m.group(2), m.group(3)
    if (radical + vogal).lower() == "ei":
        return f"{radical}{vogal}-l{pron}"
    infinitivo = atualizar_palavra(radical + vogal + "r")
    if not infinitivo.lower().endswith("r"):
        return m.group(0)
    base = infinitivo[:-1]
    v = base[-1]
    base = base[:-1] + _ACENTO_INFINITIVO.get(v.lower(), v)
    return f"{base}-l{pron}"


_TOKEN = re.compile(
    r"(?P<enclise>\b[A-Za-zÀ-ÿ]+?[aeiouAEIOU]l-(?:os|as|o|a)\b)"
    r"|(?P<pron>(?<=-)(?:lo|la|los|las|no|na|nos|nas|me|te|se|lhe|lhes|vos)\b)"
    r"|(?P<palavra>[A-Za-zÀ-ÿ]+)")


def _token(m: re.Match) -> str:
    if m.group("enclise"):
        return _ENCLISE_L.sub(_enclise, m.group("enclise"))
    if m.group("pron"):
        return m.group("pron")  # pronome depois de hífen fica como está (detê-la, não detê-lá)
    return atualizar_palavra(m.group("palavra"))


def atualizar(texto: str) -> str:
    """Devolve o texto na grafia atualizada."""
    t = _ELISAO_PRONOME.sub(lambda m: m.group(1) + "h", texto)
    t = _ELISAO_OUTR.sub(lambda m: m.group(1) + "utr", t)
    t = _ELISAO.sub(_elisao, t)
    t = _CRASE.sub(lambda m: ("À" if m.group(1) == "Á" else "à") + m.group(2), t)
    return _TOKEN.sub(_token, t)


# ---------------------------------------------------------------- Medidas de qualidade

def taxa_de_mudanca(original: str, atualizado: str) -> float:
    """% de palavras alteradas: ajuda o PO a decidir quais livros revisar primeiro."""
    a, b = _PALAVRA.findall(original), _PALAVRA.findall(atualizado)
    if not a:
        return 0.0
    return round(100 * sum(1 for x, y in zip(a, b) if x != y) / len(a), 2)


def fora_do_dicionario(texto: str) -> float | None:
    """% de palavras minúsculas que não existem no português atual (quanto menor, melhor)."""
    lx = lexico()
    if lx is None:
        return None
    ps = [p for p in _PALAVRA.findall(texto) if p[0].islower()]
    if not ps:
        return 0.0
    return round(100 * sum(1 for p in ps if not lx.existe(p)) / len(ps), 2)


def pendentes(texto: str, limite: int = 30) -> list[tuple[str, int]]:
    """Palavras ainda fora do dicionário, mais frequentes primeiro: lista para o PO revisar."""
    lx = lexico()
    if lx is None:
        return []
    cont: dict[str, int] = {}
    for p in _PALAVRA.findall(texto):
        if p[0].islower() and not lx.existe(p):
            cont[p] = cont.get(p, 0) + 1
    return sorted(cont.items(), key=lambda x: -x[1])[:limite]


# ---------------------------------------------------------------- Versão 1 (sem dicionário)

DICIONARIO_V1 = {
    "hontem": "ontem", "sahir": "sair", "sahiu": "saiu", "cahir": "cair", "prohibir": "proibir",
    "comprehender": "compreender", "acto": "ato", "acção": "ação", "director": "diretor",
    "exacto": "exato", "objecto": "objeto", "fructo": "fruto", "escripto": "escrito",
    "assumpto": "assunto", "sciencia": "ciência", "scena": "cena", "annos": "anos", "anno": "ano",
    "elle": "ele", "elles": "eles", "ella": "ela", "ellas": "elas", "aquelle": "aquele",
    "aquella": "aquela", "delle": "dele", "della": "dela", "nelle": "nele", "nella": "nela",
    "mez": "mês", "paiz": "país", "logar": "lugar", "vae": "vai",
}
_REGRAS_V1 = [
    (re.compile(r"ph"), "f"), (re.compile(r"th"), "t"), (re.compile(r"rh"), "r"),
    (re.compile(r"(?<=[a-zà-ü])y(?=[a-zà-ü])"), "i"), (re.compile(r"(?<=[a-zà-ü])y\b"), "i"),
    (re.compile(r"([bdfglmnpt])\1"), r"\1"), (re.compile(r"cc(?=[aou])"), "c"),
    (re.compile(r"(?<=[aeiou])h(?=[aeiou])"), ""),
]
PRESERVAR_V1 = {"aspecto", "respeito", "pacto", "facto", "tacto", "traz", "voz"}


def _v1_palavra(p: str) -> str:
    baixa = p.lower()
    if baixa in PRESERVAR_V1:
        return p
    if baixa in DICIONARIO_V1:
        return _casar_caixa(p, DICIONARIO_V1[baixa])
    if p[0].isupper():
        return p
    nova = baixa
    for regra, troca in _REGRAS_V1:
        nova = regra.sub(troca, nova)
    return nova if nova != baixa else p
