#!/usr/bin/env python3
"""Carga do acervo do BookShelf (Sprint 2 · H01, H21, H25).

Só usa a biblioteca padrão do Python (3.10+). Dois comandos:

  candidatos  Lista os livros em português do Project Gutenberg (via Gutendex) com a
              conta da regra dos 70 anos, e grava um CSV para o PO aprovar.
              Não precisa de banco.

  carregar    Baixa os livros aprovados, separa capítulos, gera a grafia atualizada,
              mede o nível de linguagem e grava no Supabase como rascunho. Com
              --publicar, tenta publicar: o banco recusa o que não está em domínio
              público no Brasil, e o livro fica como "retido".

Variáveis de ambiente para `carregar`: SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY
(a chave service role nunca vai para o app nem para o repositório).

Exemplos:
  python bookshelf_carga.py candidatos --limite 300 --saida candidatos.csv
  python bookshelf_carga.py carregar --aprovados livros_aprovados.txt --publicar
  python bookshelf_carga.py carregar --ids 55752 54829
  python bookshelf_carga.py carregar --paralelo 6 --forcar

Desempenho: metadados em lote no Gutendex, capítulos gravados em lote, vários livros
ao mesmo tempo (--paralelo) e livros já carregados pulados (use --forcar para refazer).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import grafia
import medidas

GUTENDEX = "https://gutendex.com/books/"
AQUI = Path(__file__).resolve().parent
ANO = dt.date.today().year
USER_AGENT = "BookShelf-carga/1.0 (projeto pessoal; acervo em dominio publico)"


# ---------------------------------------------------------------- HTTP

def _get(url: str, tentativas: int = 4, timeout: int = 60) -> bytes:
    for i in range(tentativas):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError) as e:
            if i == tentativas - 1:
                raise
            espera = 2 ** (i + 1)
            print(f"  ! {e} — nova tentativa em {espera}s", file=sys.stderr)
            time.sleep(espera)
    raise RuntimeError("inalcançável")


def gutendex(params: dict | None = None, url: str | None = None) -> dict:
    url = url or GUTENDEX + "?" + urllib.parse.urlencode(params or {})
    return json.loads(_get(url))


# ---------------------------------------------------------------- Regras

def ano_dominio_publico(livro: dict) -> int | None:
    """1º de janeiro seguinte aos 70 anos da morte do último autor ou tradutor."""
    pessoas = livro.get("authors", []) + livro.get("translators", [])
    if not pessoas or any(p.get("death_year") is None for p in pessoas):
        return None
    return max(p["death_year"] for p in pessoas) + 71


def nome_natural(nome_gutenberg: str) -> str:
    """'Assis, Machado de' -> 'Machado de Assis'."""
    nome = re.sub(r"\s*\(.*?\)\s*", " ", nome_gutenberg).strip()
    if "," in nome:
        sobrenome, resto = [p.strip() for p in nome.split(",", 1)]
        return f"{resto} {sobrenome}".strip()
    return nome


def slugify(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:80]


def tipo_obra(livro: dict, palavras: int) -> str:
    assuntos = " ".join(livro.get("subjects", []) + livro.get("bookshelves", [])).lower()
    if "poetry" in assuntos or "poesia" in assuntos or "poems" in assuntos:
        return "poesia"
    if "drama" in assuntos or "teatro" in assuntos or "plays" in assuntos:
        return "teatro"
    if "short stories" in assuntos or "contos" in assuntos:
        return "conto" if palavras < 15000 else "novela"
    if "essays" in assuntos:
        return "ensaio"
    if palavras < 15000:
        return "conto"
    if palavras < 40000:
        return "novela"
    return "romance"


# ---------------------------------------------------------------- Texto

_INICIO = re.compile(r"\*\*\*\s*START OF (THE|THIS) PROJECT GUTENBERG.*?\*\*\*", re.I | re.S)
_FIM = re.compile(r"\*\*\*\s*END OF (THE|THIS) PROJECT GUTENBERG", re.I)
_CAPITULO = re.compile(
    r"^[ \t]*((CAP[IÍ]TULO|Cap[ií]tulo|CANTO|Canto|ACTO|Acto|ATO|PARTE)\s+[IVXLCDM\d]+\b.*"
    r"|[IVXLC]{1,7}\.?)[ \t]*$",
    re.M,
)


def limpar_gutenberg(bruto: str) -> str:
    texto = bruto.replace("\r\n", "\n")
    m = _INICIO.search(texto)
    if m:
        texto = texto[m.end():]
    m = _FIM.search(texto)
    if m:
        texto = texto[: m.start()]
    return texto.strip()


def separar_capitulos(texto: str, titulo_livro: str) -> list[tuple[str, str]]:
    marcas = list(_CAPITULO.finditer(texto))
    if len(marcas) < 2:
        return [(titulo_livro, texto.strip())]
    caps = []
    for i, m in enumerate(marcas):
        fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        corpo = texto[m.end():fim].strip()
        # o título do capítulo pode vir na linha seguinte à marca
        primeira, _, resto = corpo.partition("\n")
        titulo = m.group(1).strip()
        if primeira and len(primeira) < 80 and resto.strip():
            titulo, corpo = f"{titulo} · {primeira.strip()}", resto.strip()
        if medidas.palavras(corpo):
            caps.append((titulo, corpo))
    return caps or [(titulo_livro, texto.strip())]


# Títulos de conto numa coletânea: linha curta toda em maiúsculas, entre linhas em branco,
# que não seja numeral romano nem marca de capítulo.
_TITULO_CONTO = re.compile(
    r"(?:^|\n)[ \t]*\n[ \t]*([A-ZÀ-Ý][A-ZÀ-Ý0-9 ,.'’\-:!?ÇÃÕÉÊÍÓÔÚÂ]{2,70})[ \t]*\n[ \t]*\n")
_NAO_TITULO = re.compile(r"^(CAP[IÍ]TULO|CANTO|ACTO|ATO|PARTE|FIM|ÍNDICE|INDICE|NOTAS?)\b|^[IVXLC]+\.?$")


_MINUSCULAS = {"a", "o", "as", "os", "e", "de", "do", "da", "dos", "das", "em", "no", "na", "nos", "nas",
               "um", "uma", "uns", "umas", "por", "para", "com", "sem", "ao", "aos", "à", "às", "d'um", "d'uma"}


def titulo_de_conto(bruto: str) -> str:
    """Conectivos em minúscula, como nos títulos editoriais: 'OS DIABOS E OS VELHOS' → 'Os Diabos e os Velhos'."""
    palavras = bruto.lower().split()
    saida = []
    for i, p in enumerate(palavras):
        if i > 0 and p.strip(".,;:!?…") in _MINUSCULAS:
            saida.append(p)
        else:
            saida.append(p[:1].upper() + p[1:])
    return " ".join(saida)


def separar_contos(texto: str, minimo_palavras: int = 800) -> list[tuple[str, str]]:
    """Divide uma coletânea em contos pelos títulos em maiúsculas.
    Trechos curtos demais (sumário, dedicatória) se juntam ao conto seguinte."""
    marcas = [m for m in _TITULO_CONTO.finditer(texto)
              if not _NAO_TITULO.match(m.group(1).strip()) and len(m.group(1).split()) <= 10]
    contos: list[tuple[str, str]] = []
    pendente = ""
    for i, m in enumerate(marcas):
        fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        corpo = (pendente + "\n\n" + texto[m.end():fim]).strip() if pendente else texto[m.end():fim].strip()
        if len(medidas.palavras(corpo)) < minimo_palavras:
            pendente = ""  # sumário/dedicatória: descarta o título, guarda nada
            continue
        titulo = titulo_de_conto(m.group(1).strip())
        contos.append((titulo, corpo))
    return contos


def url_texto(livro: dict) -> str | None:
    formatos = livro.get("formats", {})
    for chave in ("text/plain; charset=utf-8", "text/plain; charset=us-ascii", "text/plain"):
        if chave in formatos and not formatos[chave].endswith(".zip"):
            return formatos[chave]
    return None


ESPELHOS = (
    "http://www.mirrorservice.org/sites/ftp.ibiblio.org/pub/docs/books/gutenberg/",
    "http://mirrors.xmission.com/gutenberg/",
    "https://gutenberg.pglaf.org/",
)


_ESPELHO_BOM: list[str] = []          # o último endereço que funcionou vai para a frente
_TRAVA_ESPELHO = threading.Lock()


def _origem(url: str) -> str:
    for e in ESPELHOS:
        if url.startswith(e):
            return e
    return "gutendex"


def urls_candidatas(livro: dict, gid: int) -> list[str]:
    """Espelho que funcionou por último primeiro; depois URL do Gutendex e os demais espelhos."""
    s = str(gid)
    pasta = "/".join(s[:-1]) + "/" + s if len(s) > 1 else s
    urls = [u] if (u := url_texto(livro)) else []
    for espelho in ESPELHOS:
        for nome in (f"{gid}-0.txt", f"{gid}.txt", f"{gid}-8.txt"):
            urls.append(f"{espelho}{pasta}/{nome}")
    with _TRAVA_ESPELHO:
        bom = _ESPELHO_BOM[0] if _ESPELHO_BOM else None
    if bom:
        urls.sort(key=lambda u: 0 if _origem(u) == bom else 1)
    return urls


def decodificar(dados: bytes) -> str:
    for enc in ("utf-8-sig", "iso-8859-1"):
        try:
            return dados.decode(enc)
        except UnicodeDecodeError:
            continue
    return dados.decode("utf-8", errors="replace")


def baixar_texto(livro: dict, gid: int) -> str:
    ultimo = None
    for url in urls_candidatas(livro, gid):
        try:
            texto = decodificar(_get(url, tentativas=1, timeout=15))
            with _TRAVA_ESPELHO:
                _ESPELHO_BOM[:] = [_origem(url)]
            return texto
        except Exception as e:  # tenta o próximo endereço
            ultimo = e
    raise RuntimeError(f"texto indisponível em todos os espelhos ({ultimo})")


# ---------------------------------------------------------------- Supabase (PostgREST)

class Supabase:
    def __init__(self, url: str, chave: str):
        base = url.strip().rstrip("/")
        while base.endswith("/rest/v1"):
            base = base[:-len("/rest/v1")].rstrip("/")
        self.base = base + "/rest/v1/"
        self.h = {"apikey": chave, "Authorization": f"Bearer {chave}",
                  "Content-Type": "application/json"}

    def _req(self, metodo: str, caminho: str, corpo=None, prefer: str = "return=representation"):
        dados = json.dumps(corpo).encode() if corpo is not None else None
        req = urllib.request.Request(self.base + caminho, data=dados, method=metodo,
                                     headers={**self.h, "Prefer": prefer})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                txt = r.read().decode()
                return json.loads(txt) if txt else None
        except urllib.error.HTTPError as e:
            raise ErroBanco(e.code, e.read().decode()) from None

    def upsert(self, tabela: str, linhas, conflito: str):
        return self._req("POST", f"{tabela}?on_conflict={conflito}", linhas,
                         "resolution=merge-duplicates,return=representation")

    def get(self, caminho: str):
        return self._req("GET", caminho, prefer="count=none")

    def upsert_lotes(self, tabela: str, linhas: list, conflito: str, max_bytes: int = 3_000_000):
        """Grava em poucas requisições, sem passar de ~3 MB por envio."""
        lote, tamanho = [], 0
        for linha in linhas:
            n = len(json.dumps(linha))
            if lote and tamanho + n > max_bytes:
                self._req("POST", f"{tabela}?on_conflict={conflito}", lote, "resolution=merge-duplicates,return=minimal")
                lote, tamanho = [], 0
            lote.append(linha)
            tamanho += n
        if lote:
            self._req("POST", f"{tabela}?on_conflict={conflito}", lote, "resolution=merge-duplicates,return=minimal")

    def patch(self, tabela: str, filtro: str, valores: dict):
        return self._req("PATCH", f"{tabela}?{filtro}", valores)


class ErroBanco(Exception):
    def __init__(self, status: int, corpo: str):
        try:
            self.mensagem = json.loads(corpo).get("message", corpo)
        except ValueError:
            self.mensagem = corpo
        super().__init__(f"{status}: {self.mensagem}")


# ---------------------------------------------------------------- Comandos

def cmd_candidatos(args) -> None:
    linhas, url, pagina = [], None, 0
    params = {"languages": "pt", "sort": "popular"}
    while len(linhas) < args.limite:
        dados = gutendex(params) if url is None else gutendex(url=url)
        pagina += 1
        for l in dados["results"]:
            dp = ano_dominio_publico(l)
            linhas.append({
                "gutenberg_id": l["id"],
                "titulo": l["title"],
                "autores": "; ".join(nome_natural(a["name"]) for a in l["authors"]),
                "tradutores": "; ".join(nome_natural(a["name"]) for a in l.get("translators", [])),
                "anos_morte": "; ".join(str(a.get("death_year") or "?")
                                        for a in l["authors"] + l.get("translators", [])),
                "dominio_publico_desde": dp or "",
                "pode_publicar": "sim" if dp and dp <= ANO else "não",
                "tem_texto": "sim" if url_texto(l) else "não",
                "downloads": l.get("download_count", 0),
                "assuntos": "; ".join(l.get("subjects", [])[:3]),
            })
        url = dados.get("next")
        print(f"página {pagina}: {len(linhas)} livros")
        if not url:
            break
        time.sleep(1)
    linhas = linhas[: args.limite]
    with open(args.saida, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(linhas[0].keys()))
        w.writeheader()
        w.writerows(linhas)
    ok = sum(1 for l in linhas if l["pode_publicar"] == "sim" and l["tem_texto"] == "sim")
    print(f"\n{len(linhas)} candidatos em {args.saida}; {ok} publicáveis com texto.")
    print("Marque os aprovados copiando o gutenberg_id para livros_aprovados.txt.")


def ler_aprovados(caminho: Path) -> list[tuple[int, set[str]]]:
    """Cada linha: id do Gutenberg e marcas opcionais (ex.: '33056 contos')."""
    itens = []
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.split("#", 1)[0].strip()
        if linha:
            partes = linha.split()
            itens.append((int(partes[0]), {p.lower() for p in partes[1:]}))
    return itens


def ler_ids(args) -> list[int]:
    if args.ids:
        return args.ids
    return [gid for gid, _ in ler_aprovados(Path(args.aprovados))]


def coletaneas(args) -> set[int]:
    if getattr(args, "ids", None):
        return set()
    return {gid for gid, marcas in ler_aprovados(Path(args.aprovados)) if "contos" in marcas}


def metadados_em_lote(ids: list[int], tamanho: int = 32) -> dict[int, dict]:
    """Uma consulta ao Gutendex a cada 32 livros, em vez de uma por livro."""
    meta: dict[int, dict] = {}
    for i in range(0, len(ids), tamanho):
        bloco = ids[i:i + tamanho]
        try:
            dados = gutendex({"ids": ",".join(map(str, bloco))})
            while True:
                for l in dados["results"]:
                    meta[l["id"]] = l
                if not dados.get("next"):
                    break
                dados = gutendex(url=dados["next"])
        except Exception as e:
            print(f"  ! metadados em lote falharam ({e}); seguem livro a livro", file=sys.stderr)
    return meta


def ja_carregados(db: Supabase, ids: list[int]) -> dict[str, dict]:
    """fonte_id -> {id, status} dos livros que já têm capítulos no banco."""
    existentes: dict[str, dict] = {}
    for i in range(0, len(ids), 100):
        lista = ",".join(str(g) for g in ids[i:i + 100])
        linhas = db.get(f"livros?select=id,fonte_id,status,capitulos_qtd&fonte=eq.gutenberg&fonte_id=in.({lista})") or []
        for r in linhas:
            if (r.get("capitulos_qtd") or 0) > 0:
                existentes[r["fonte_id"]] = r
    return existentes


def publicar_ou_reter(db: Supabase, livro_id: int, publicar: bool) -> str:
    try:
        valores = {"status": "publicado"} if publicar else {"atualizado_em": dt.datetime.now(dt.timezone.utc).isoformat()}
        db.patch("livros", f"id=eq.{livro_id}", valores)
        return "publicado" if publicar else "rascunho"
    except ErroBanco as e:
        if "domínio público" in e.mensagem:
            db.patch("livros", f"id=eq.{livro_id}", {"status": "retido"})
            return "retido (fora do domínio público)"
        raise


def gravar_contos(db: Supabase, livro_id: int, gid: int, original: str, vinculos: list[dict],
                  autor_nome: str, frequentes, publicar: bool) -> list[str]:
    """Cada conto vira um livro próprio, ligado à coletânea, com um capítulo só."""
    resultados = []
    for n, (titulo_orig, corpo_orig) in enumerate(separar_contos(original), start=1):
        titulo_c = grafia.atualizar(titulo_orig)
        corpo = grafia.atualizar(corpo_orig)
        n_pal = len(medidas.palavras(corpo))
        fl, mpf = medidas.flesch_pt(corpo), medidas.media_palavras_frase(corpo)
        raro = medidas.pct_vocab_raro(corpo, frequentes)
        conto = db.upsert("livros", [{
            "slug": slugify(f"{titulo_c}-{autor_nome}-{gid}-{n}"),
            "titulo": titulo_c, "tipo": "conto", "palavras": n_pal, "capitulos_qtd": 1,
            "nivel_linguagem": medidas.nivel(fl, mpf, raro), "flesch_pt": fl, "pct_vocab_raro": raro,
            "media_palavras_frase": mpf, "capa_variante": ("brand", "deep", "paper")[(gid + n) % 3],
            "fonte": "gutenberg", "fonte_id": f"{gid}#{n}", "colecao_id": livro_id, "ordem_colecao": n,
        }], "fonte,fonte_id")[0]
        db.upsert("livros_autores", [{**v, "livro_id": conto["id"]} for v in vinculos], "livro_id,autor_id,papel")
        db.upsert_lotes("capitulos", [{"livro_id": conto["id"], "ordem": 1, "titulo": titulo_c,
                                       "texto_atual": corpo, "texto_original": corpo_orig,
                                       "palavras": n_pal}], "livro_id,ordem")
        resultados.append(f"{titulo_c} ({publicar_ou_reter(db, conto['id'], publicar)})")
    return resultados


def carregar_livro(db: Supabase, gid: int, frequentes, publicar: bool, meta: dict | None = None,
                   contos: bool = False) -> dict:
    l = meta
    if l is None:
        resultados = gutendex({"ids": gid})["results"]
        if not resultados:
            return {"id": gid, "resultado": "não encontrado no Gutendex"}
        l = resultados[0]
    original = limpar_gutenberg(baixar_texto(l, gid))
    titulo_bruto = l["title"].split(";")[0].split(":")[0].strip()
    subtitulo = l["title"][len(titulo_bruto):].lstrip(":; ").strip() or None
    titulo = grafia.atualizar(titulo_bruto)
    subtitulo = grafia.atualizar(subtitulo) if subtitulo else None
    caps_orig = separar_capitulos(original, titulo)
    caps = [(grafia.atualizar(t), grafia.atualizar(c), c) for t, c in caps_orig]
    atual = "\n\n".join(c for _, c, _ in caps)

    n_palavras = len(medidas.palavras(atual))
    fl = medidas.flesch_pt(atual)
    mpf = medidas.media_palavras_frase(atual)
    raro = medidas.pct_vocab_raro(atual, frequentes)

    # Autores e tradutores
    pessoas = [(a, "autor") for a in l["authors"]] + [(t, "tradutor") for t in l.get("translators", [])]
    vinculos = []
    for ordem, (p, papel) in enumerate(pessoas, start=1):
        nome = nome_natural(p["name"])
        linha = {"slug": slugify(nome), "nome": nome,
                 "nome_ordenacao": re.sub(r"\s*\(.*?\)", "", p["name"]).strip(),
                 "ano_nascimento": p.get("birth_year"), "ano_morte": p.get("death_year")}
        autor = db.upsert("autores", [linha], "slug")[0]
        vinculos.append({"autor_id": autor["id"], "papel": papel, "ordem": ordem})

    # Livro (status fica de fora: entra como rascunho e uma recarga não despublica)
    livro = db.upsert("livros", [{
        "slug": slugify(f"{titulo}-{nome_natural(l['authors'][0]['name']) if l['authors'] else gid}"),
        "titulo": titulo, "subtitulo": subtitulo, "tipo": tipo_obra(l, n_palavras),
        "palavras": n_palavras, "capitulos_qtd": len(caps), "nivel_linguagem": medidas.nivel(fl, mpf, raro),
        "flesch_pt": fl, "pct_vocab_raro": raro, "media_palavras_frase": mpf,
        "capa_variante": ("brand", "deep", "paper")[gid % 3],
        "fonte": "gutenberg", "fonte_id": str(gid),
    }], "fonte,fonte_id")[0]

    db.upsert("livros_autores", [{**v, "livro_id": livro["id"]} for v in vinculos], "livro_id,autor_id,papel")
    db.upsert_lotes("capitulos", [{
        "livro_id": livro["id"], "ordem": ordem, "titulo": t,
        "texto_atual": atual_c, "texto_original": orig_c,
        "palavras": len(medidas.palavras(atual_c)),
    } for ordem, (t, atual_c, orig_c) in enumerate(caps, start=1)], "livro_id,ordem")

    # Recalcula o DP agora que os vínculos existem; publica se pedido
    resultado = publicar_ou_reter(db, livro["id"], publicar)
    if contos:
        autor_nome = nome_natural(l["authors"][0]["name"]) if l["authors"] else str(gid)
        feitos = gravar_contos(db, livro["id"], gid, original, vinculos, autor_nome, frequentes, publicar)
        resultado += f" · {len(feitos)} contos"

    return {"id": gid, "titulo": titulo, "resultado": resultado, "capitulos": len(caps),
            "palavras": n_palavras, "flesch_pt": fl, "nivel": medidas.nivel(fl, mpf, raro),
            "grafia_alterada_pct": grafia.taxa_de_mudanca(original, atual),
            "fora_dicionario_pct": grafia.fora_do_dicionario(atual),
            "grafia_pendentes": " ".join(f"{p}({n})" for p, n in grafia.pendentes(atual, 12))}


def cmd_carregar(args) -> None:
    url, chave = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not chave:
        sys.exit("Defina SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY.")
    db = Supabase(url, chave)
    frequentes = medidas.carregar_frequencias(AQUI / "frequencias_pt.txt")
    if frequentes is None:
        print("Aviso: sem frequencias_pt.txt; o vocabulário raro fica de fora do nível.")
    ids = ler_ids(args)
    if not ids:
        sys.exit("Nenhum livro aprovado. Preencha livros_aprovados.txt ou use --ids.")
    inicio_total = time.monotonic()
    if grafia.lexico() is not None:  # carrega antes das threads
        fq = grafia.frequencias()
        print(f"Grafia: dicionário carregado; frequências {'carregadas' if fq else 'AUSENTES'}.", flush=True)
    com_contos = coletaneas(args)
    existentes = {} if args.forcar else ja_carregados(db, ids)
    # coletânea marcada cujos contos ainda não existem: precisa reprocessar
    for gid in com_contos:
        if str(gid) in existentes and not db.get(f"livros?select=id&fonte_id=like.{gid}%23*&limit=1"):
            existentes.pop(str(gid))
    meta = metadados_em_lote([g for g in ids if str(g) not in existentes])
    print(f"{len(ids)} livros · {len(existentes)} já carregados · {len(meta)} metadados em lote · "
          f"{args.paralelo} em paralelo", flush=True)

    def um(gid: int) -> dict:
        t0 = time.monotonic()
        try:
            if str(gid) in existentes:
                e = existentes[str(gid)]
                if args.publicar and e["status"] != "publicado":
                    r = {"id": gid, "resultado": "já carregado → " + publicar_ou_reter(db, e["id"], True)}
                else:
                    r = {"id": gid, "resultado": f"já carregado ({e['status']})"}
                if args.publicar and gid in com_contos:  # os contos da coletânea também
                    contos = db.get(f"livros?select=id,status&fonte=eq.gutenberg&fonte_id=like.{gid}%23*") or []
                    feitos = [publicar_ou_reter(db, c["id"], True) for c in contos if c["status"] != "publicado"]
                    r["resultado"] += f" · {len(feitos)} contos publicados"
            else:
                r = carregar_livro(db, gid, frequentes, args.publicar, meta.get(gid), gid in com_contos)
        except Exception as e:  # um livro com problema não derruba a carga
            r = {"id": gid, "resultado": f"erro: {e}"}
        r["segundos"] = round(time.monotonic() - t0, 1)
        return r

    relatorio = []
    with ThreadPoolExecutor(max_workers=max(1, args.paralelo)) as pool:
        futuros = {pool.submit(um, gid): gid for gid in ids}
        for i, f in enumerate(as_completed(futuros), start=1):
            r = f.result()
            print(f"[{i}/{len(ids)}] {r['id']} {r.get('titulo', '')} → {r['resultado']} ({r['segundos']}s)", flush=True)
            if r.get("grafia_pendentes"):
                print(f"      grafia: {r.get('fora_dicionario_pct')}% fora do dicionário · {r['grafia_pendentes']}", flush=True)
            relatorio.append(r)
    ordem = {g: i for i, g in enumerate(ids)}
    relatorio.sort(key=lambda r: ordem.get(r["id"], 0))
    print(f"Tempo total: {round(time.monotonic() - inicio_total)}s")
    campos = ["id", "titulo", "resultado", "capitulos", "palavras", "flesch_pt", "nivel", "grafia_alterada_pct", "fora_dicionario_pct", "grafia_pendentes", "segundos"]
    with open(args.relatorio, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos, extrasaction="ignore")
        w.writeheader()
        w.writerows(relatorio)
    erros = sum(1 for r in relatorio if r["resultado"].startswith("erro"))
    print(f"\nRelatório em {args.relatorio}. {len(relatorio) - erros} ok, {erros} com erro.")
    if erros == len(relatorio):
        sys.exit(1)


def cmd_reter(args) -> None:
    url, chave = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not chave:
        sys.exit("Defina SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY.")
    db = Supabase(url, chave)
    for gid in args.ids:
        db.patch("livros", f"fonte=eq.gutenberg&fonte_id=eq.{gid}", {"status": "retido"})
        print(f"{gid} → retido")


def cmd_previa_contos(args) -> None:
    """Mostra os contos que seriam criados, sem gravar nada."""
    ids = [gid for gid, marcas in ler_aprovados(Path(args.aprovados))] if not args.ids else args.ids
    meta = metadados_em_lote(ids)
    for gid in ids:
        l = meta.get(gid) or {}  # sem Gutendex, baixa direto dos espelhos do Gutenberg
        titulo = l.get("title", "(título pelo texto)")[:70]
        try:
            bruto = baixar_texto(l, gid)
        except Exception as e:
            print(f"\n## {gid} {titulo}: erro {e}")
            continue
        if not l:
            m = re.search(r"^Title:\s*(.+)$", bruto, re.M)
            titulo = m.group(1).strip()[:70] if m else titulo
        contos = separar_contos(limpar_gutenberg(bruto))
        print(f"\n## {gid} · {titulo} · {len(contos)} contos")
        for t, c in contos[:40]:
            n = len(medidas.palavras(c))
            print(f"   - {t[:60]} · {n} palavras · ≈{max(1, -(-n // 200))} min")


def cmd_trilhas(args) -> None:
    """Grava as trilhas de trilhas.json. Livros são referidos pelo fonte_id do Gutenberg
    (um conto é '<id da coletânea>#<ordem>'). Uma trilha só aparece se publicada."""
    url, chave = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not chave:
        sys.exit("Defina SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY.")
    db = Supabase(url, chave)
    for t in json.loads(Path(args.arquivo).read_text(encoding="utf-8")):
        trilha = db.upsert("trilhas", [{k: t[k] for k in ("slug", "titulo", "descricao", "ordem", "publicada")}], "slug")[0]
        refs = ",".join(f'"{f}"' for f in t["livros"])
        achados = {r["fonte_id"]: r for r in db.get(
            f"livros?select=id,fonte_id,titulo,status&fonte=eq.gutenberg&fonte_id=in.({urllib.parse.quote(refs)})") or []}
        faltam = [f for f in t["livros"] if f not in achados]
        if faltam:
            print(f"! {t['slug']}: livros não encontrados {faltam}; trilha não atualizada")
            continue
        db._req("DELETE", f"trilhas_livros?trilha_id=eq.{trilha['id']}", prefer="return=minimal")
        db.upsert_lotes("trilhas_livros", [{"trilha_id": trilha["id"], "livro_id": achados[f]["id"], "ordem": i}
                                           for i, f in enumerate(t["livros"], start=1)], "trilha_id,livro_id")
        print(f"{t['slug']}: " + " → ".join(achados[f]["titulo"] for f in t["livros"]))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("candidatos")
    c.add_argument("--limite", type=int, default=300)
    c.add_argument("--saida", default="candidatos.csv")
    c.set_defaults(func=cmd_candidatos)
    k = sub.add_parser("carregar")
    k.add_argument("--ids", type=int, nargs="*")
    k.add_argument("--aprovados", default=str(AQUI / "livros_aprovados.txt"))
    k.add_argument("--publicar", action="store_true")
    k.add_argument("--relatorio", default="relatorio_carga.csv")
    k.add_argument("--paralelo", type=int, default=4, help="livros ao mesmo tempo (padrão 4)")
    k.add_argument("--forcar", action="store_true", help="reprocessa livros que já estão no banco")
    k.set_defaults(func=cmd_carregar)
    r = sub.add_parser("reter", help="marca livros como retidos (saem da vitrine)")
    r.add_argument("--ids", type=int, nargs="+", required=True)
    r.set_defaults(func=cmd_reter)
    v = sub.add_parser("previa-contos", help="lista os contos que seriam criados, sem gravar")
    v.add_argument("--ids", type=int, nargs="*")
    v.add_argument("--aprovados", default=str(AQUI / "livros_aprovados.txt"))
    v.set_defaults(func=cmd_previa_contos)
    tr = sub.add_parser("trilhas", help="grava as trilhas de trilhas.json")
    tr.add_argument("--arquivo", default=str(AQUI / "trilhas.json"))
    tr.set_defaults(func=cmd_trilhas)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
