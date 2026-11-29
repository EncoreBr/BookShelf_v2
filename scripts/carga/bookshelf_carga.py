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
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time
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


def urls_candidatas(livro: dict, gid: int) -> list[str]:
    """URL do Gutendex primeiro; depois os espelhos oficiais (o site principal sai do ar às vezes)."""
    s = str(gid)
    pasta = "/".join(s[:-1]) + "/" + s if len(s) > 1 else s
    urls = [u] if (u := url_texto(livro)) else []
    for espelho in ESPELHOS:
        for nome in (f"{gid}-0.txt", f"{gid}.txt", f"{gid}-8.txt"):
            urls.append(f"{espelho}{pasta}/{nome}")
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
            return decodificar(_get(url, tentativas=1, timeout=20))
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


def ler_ids(args) -> list[int]:
    if args.ids:
        return args.ids
    caminho = Path(args.aprovados)
    ids = []
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.split("#", 1)[0].strip()
        if linha:
            ids.append(int(linha.split()[0]))
    return ids


def carregar_livro(db: Supabase, gid: int, frequentes, publicar: bool) -> dict:
    meta = gutendex({"ids": gid})["results"]
    if not meta:
        return {"id": gid, "resultado": "não encontrado no Gutendex"}
    l = meta[0]
    original = limpar_gutenberg(baixar_texto(l, gid))
    titulo = l["title"].split(";")[0].split(":")[0].strip()
    subtitulo = l["title"][len(titulo):].lstrip(":; ").strip() or None
    caps_orig = separar_capitulos(original, titulo)
    caps = [(t, grafia.atualizar(c), c) for t, c in caps_orig]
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
    for ordem, (t, atual_c, orig_c) in enumerate(caps, start=1):
        db.upsert("capitulos", [{
            "livro_id": livro["id"], "ordem": ordem, "titulo": t,
            "texto_atual": atual_c, "texto_original": orig_c,
            "palavras": len(medidas.palavras(atual_c)),
        }], "livro_id,ordem")

    # Recalcula o DP agora que os vínculos existem; publica se pedido
    resultado = "rascunho"
    try:
        valores = {"status": "publicado"} if publicar else {"atualizado_em": dt.datetime.now(dt.timezone.utc).isoformat()}
        db.patch("livros", f"id=eq.{livro['id']}", valores)
        resultado = "publicado" if publicar else "rascunho"
    except ErroBanco as e:
        if "domínio público" in e.mensagem:
            db.patch("livros", f"id=eq.{livro['id']}", {"status": "retido"})
            resultado = "retido (fora do domínio público)"
        else:
            raise

    return {"id": gid, "titulo": titulo, "resultado": resultado, "capitulos": len(caps),
            "palavras": n_palavras, "flesch_pt": fl, "nivel": medidas.nivel(fl, mpf, raro),
            "grafia_alterada_pct": grafia.taxa_de_mudanca(original, atual)}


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
    relatorio = []
    for i, gid in enumerate(ids, start=1):
        print(f"[{i}/{len(ids)}] Gutenberg {gid} …", flush=True)
        try:
            r = carregar_livro(db, gid, frequentes, args.publicar)
        except Exception as e:  # um livro com problema não derruba a carga
            r = {"id": gid, "resultado": f"erro: {e}"}
        print("   ", r.get("titulo", ""), "→", r["resultado"])
        relatorio.append(r)
        time.sleep(1)
    campos = ["id", "titulo", "resultado", "capitulos", "palavras", "flesch_pt", "nivel", "grafia_alterada_pct"]
    with open(args.relatorio, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos, extrasaction="ignore")
        w.writeheader()
        w.writerows(relatorio)
    erros = sum(1 for r in relatorio if r["resultado"].startswith("erro"))
    print(f"\nRelatório em {args.relatorio}. {len(relatorio) - erros} ok, {erros} com erro.")
    if erros == len(relatorio):
        sys.exit(1)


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
    k.set_defaults(func=cmd_carregar)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
