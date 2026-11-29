"""Gera o dicionário de formas do português atual usado pela grafia v2.

Fonte: dicionário pt-BR do LibreOffice (VERO, licença LGPL/MPL), em
https://github.com/LibreOffice/dictionaries/tree/master/pt_BR. O Hunspell guarda radicais
com regras de afixos; aqui as regras são aplicadas para listar as formas (≈10 milhões).

Uso: python lexico.py pt_BR.dic pt_BR.aff .cache/lexico_pt.txt
"""
import re, sys

def ler_aff(caminho):
    regras = {}  # flag -> (tipo, cross, [(strip, add, addflags, cond_re)])
    linhas = open(caminho, encoding="utf-8").read().splitlines()
    i = 0
    while i < len(linhas):
        p = linhas[i].split()
        if len(p) == 4 and p[0] in ("SFX", "PFX") and p[3].isdigit():
            tipo, flag, cross, n = p[0], p[1], p[2] == "Y", int(p[3])
            lista = []
            for j in range(1, n + 1):
                q = linhas[i + j].split()
                strip = "" if q[2] == "0" else q[2]
                add, _, addflags = q[3].partition("/")
                add = "" if add == "0" else add
                cond = q[4] if len(q) > 4 else "."
                cre = re.compile((cond + "$") if tipo == "SFX" else ("^" + cond))
                lista.append((strip, add, addflags, cre))
            regras[flag] = (tipo, cross, lista)
            i += n + 1
        else:
            i += 1
    return regras

def aplicar(palavra, flags, regras, profundidade=0):
    formas = set()
    sufixadas = [palavra]
    for f in flags:
        r = regras.get(f)
        if not r or r[0] != "SFX":
            continue
        for strip, add, addflags, cre in r[2]:
            if cre.search(palavra) and (not strip or palavra.endswith(strip)):
                nova = (palavra[: len(palavra) - len(strip)] if strip else palavra) + add
                formas.add(nova)
                sufixadas.append(nova)
                if addflags and profundidade < 1:
                    formas |= aplicar(nova, addflags, regras, profundidade + 1)
    for f in flags:
        r = regras.get(f)
        if not r or r[0] != "PFX":
            continue
        for strip, add, addflags, cre in r[2]:
            for base in (sufixadas if r[1] else [palavra]):
                if cre.search(base) and (not strip or base.startswith(strip)):
                    formas.add(add + base[len(strip):])
    return formas

def expandir(dic, aff):
    regras = ler_aff(aff)
    palavras = set()
    for linha in open(dic, encoding="utf-8").read().splitlines()[1:]:
        linha = linha.split("\t")[0].strip()
        if not linha or linha.startswith("#"):
            continue
        base, _, flags = linha.partition("/")
        palavras.add(base)
        if flags:
            palavras |= aplicar(base, flags, regras)
    return palavras

if __name__ == "__main__":
    ps = expandir(sys.argv[1], sys.argv[2])
    with open(sys.argv[3], "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(ps)))
    print(len(ps))
