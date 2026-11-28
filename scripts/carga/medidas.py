"""Medidas de texto para o selo de linguagem (H25) e o tempo de leitura.

Flesch adaptado ao português (Martins et al., 1996):
    248,835 − 1,015 × (palavras por frase) − 84,6 × (sílabas por palavra)
Os cortes de nível abaixo são PROVISÓRIOS: o plano ágil prevê calibrá-los numa
amostra de ~30 livros revisada pelo PO.
"""
import re
from pathlib import Path

PALAVRAS_POR_MINUTO = 200
_PALAVRA = re.compile(r"[A-Za-zÀ-ÿ]+(?:-[A-Za-zÀ-ÿ]+)*")
_FRASE = re.compile(r"[.!?…]+[\"'»”)]*\s+|\n\s*\n")
_VOGAIS = re.compile(r"[aeiouáéíóúâêôãõàüy]+", re.IGNORECASE)

# Cortes provisórios (calibrar com o PO)
CORTE_FLUIDA = 50.0   # Flesch >= 50 e frases curtas
CORTE_ATENTA = 30.0   # Flesch >= 30
FRASE_LONGA = 25.0    # palavras por frase
VOCAB_RARO_DENSO = 8.0  # % de palavras fora da lista de frequência


def palavras(texto: str) -> list[str]:
    return _PALAVRA.findall(texto)


def silabas(palavra: str) -> int:
    return max(1, len(_VOGAIS.findall(palavra)))


def frases(texto: str) -> list[str]:
    return [f for f in _FRASE.split(texto) if _PALAVRA.search(f)]


def flesch_pt(texto: str) -> float | None:
    ps, fs = palavras(texto), frases(texto)
    if not ps or not fs:
        return None
    asl = len(ps) / len(fs)
    asw = sum(silabas(p) for p in ps) / len(ps)
    return round(248.835 - 1.015 * asl - 84.6 * asw, 1)


def media_palavras_frase(texto: str) -> float | None:
    ps, fs = palavras(texto), frases(texto)
    return round(len(ps) / len(fs), 1) if ps and fs else None


def carregar_frequencias(caminho: Path) -> set[str] | None:
    """Lista de palavras frequentes do português atual, uma por linha (opcional)."""
    if not caminho.exists():
        return None
    return {l.strip().lower() for l in caminho.read_text(encoding="utf-8").splitlines() if l.strip()}


def pct_vocab_raro(texto: str, frequentes: set[str] | None) -> float | None:
    if not frequentes:
        return None
    ps = [p.lower() for p in palavras(texto) if p[0].islower()]
    if not ps:
        return None
    return round(100 * sum(1 for p in ps if p not in frequentes) / len(ps), 2)


def nivel(flesch: float | None, mpf: float | None, raro: float | None) -> int | None:
    """1 fluida · 2 atenta · 3 densa."""
    if flesch is None:
        return None
    n = 3
    if flesch >= CORTE_ATENTA:
        n = 2
    if flesch >= CORTE_FLUIDA and (mpf or 0) <= FRASE_LONGA:
        n = 1
    if raro is not None and raro >= VOCAB_RARO_DENSO:
        n = max(n, 3)
    return n
