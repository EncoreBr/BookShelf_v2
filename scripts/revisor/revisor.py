"""Revisor de IA do BookShelf (Sprint 5, H09 e H10).

Para cada capítulo publicado ainda sem apoio (ou cujo texto mudou), pede ao Claude o
glossário, os trechos difíceis, o contexto, a síntese e, nos livros densos (nível 3), a
leitura facilitada. Grava em public.apoio_leitura.

Uso:
  python revisor.py estimar [--livros slug ...]          # quantos capítulos e custo aproximado, sem chamar a IA
  python revisor.py gerar   [--livros slug ...] [--limite N] [--paralelo 3] [--refazer]

Variáveis: SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, ANTHROPIC_API_KEY, REVISOR_MODELO (opcional).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "carga"))
from bookshelf_carga import Supabase  # noqa: E402

AQUI = Path(__file__).resolve().parent
PROMPT_ARQUIVO = AQUI / "prompt_revisor.md"
PROMPT_VERSAO = "v1"
MODELO_PADRAO = "claude-sonnet-5-5"
MAX_GLOSSARIO, MAX_DIFICULDADES = 15, 6
MAX_CARACTERES = 120_000  # capítulos maiores são cortados (e avisados) para caber numa chamada
# preço aproximado por milhão de tokens (entrada, saída) só para a estimativa; confira a tabela atual
PRECO_MTOK = (3.0, 15.0)


# ------------------------------------------------------------------ prompt e resposta

def prompt_sistema() -> str:
    """O prompt do PO a partir de "## Papel" (o cabeçalho do arquivo é nota interna)."""
    texto = PROMPT_ARQUIVO.read_text(encoding="utf-8")
    i = texto.find("## Papel")
    return texto[i:] if i >= 0 else texto


def mensagem_usuario(livro: dict, cap: dict) -> str:
    texto = cap["texto_atual"]
    cortado = len(texto) > MAX_CARACTERES
    if cortado:
        texto = texto[:MAX_CARACTERES]
    meta = {
        "obra": livro["titulo"], "autor": livro.get("autores") or "desconhecido",
        "ano": livro.get("ano_publicacao"), "tipo": livro.get("tipo"),
        "nivel_linguagem": livro.get("nivel_linguagem"),
        "capitulo": cap.get("titulo") or f"Capítulo {cap['ordem']}",
        "ordem": cap["ordem"], "total_capitulos": livro.get("capitulos_qtd"),
        "texto_cortado": cortado,
    }
    return ("Metadados:\n" + json.dumps(meta, ensure_ascii=False) +
            "\n\nTexto do capítulo (grafia atualizada):\n<texto>\n" + texto + "\n</texto>")


def _sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def _aparece(trecho: str, texto_norm: str) -> bool:
    alvo = re.sub(r"\s+", " ", _sem_acento(trecho)).strip(" .,;:!?\"'«»“”…")
    return bool(alvo) and alvo in texto_norm


def ler_json(resposta: str) -> dict:
    """Extrai o JSON da resposta, mesmo se vier dentro de ```json ... ```."""
    s = resposta.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.S)
    if m:
        s = m.group(1)
    else:
        a, b = s.find("{"), s.rfind("}")
        if a < 0 or b < a:
            raise ValueError("resposta sem JSON")
        s = s[a:b + 1]
    return json.loads(s)


def validar(dados: dict, texto: str, nivel: int | None) -> tuple[dict, list[str]]:
    """Aplica as regras do prompt e descarta o que não está no texto (proteção contra invenção)."""
    descartes: list[str] = []
    norm = re.sub(r"\s+", " ", _sem_acento(texto))

    glossario = []
    for item in dados.get("glossario") or []:
        termo, sentido = str(item.get("termo", "")).strip(), str(item.get("sentido", "")).strip()
        if not termo or not sentido:
            continue
        if not _aparece(termo, norm):
            descartes.append(f"glossário fora do texto: {termo}")
            continue
        if termo.lower() not in {g["termo"].lower() for g in glossario}:
            glossario.append({"termo": termo, "sentido": sentido})

    dificuldades = []
    for item in dados.get("dificuldades") or []:
        trecho, expl = str(item.get("trecho", "")).strip(), str(item.get("explicacao", "")).strip()
        if not trecho or not expl:
            continue
        if not _aparece(trecho, norm):
            descartes.append(f"trecho fora do texto: {trecho[:40]}")
            continue
        dificuldades.append({"trecho": trecho, "explicacao": expl})

    facilitada = dados.get("leitura_facilitada")
    if nivel != 3 or not isinstance(facilitada, str) or not facilitada.strip():
        facilitada = None

    limpo = {
        "glossario": glossario[:MAX_GLOSSARIO],
        "dificuldades": dificuldades[:MAX_DIFICULDADES],
        "contexto": (str(dados.get("contexto") or "").strip() or None),
        "sintese": (str(dados.get("sintese") or "").strip() or None),
        "leitura_facilitada": facilitada,
        "avisos": [str(a) for a in (dados.get("avisos") or []) if str(a).strip()] + descartes,
    }
    if not limpo["sintese"]:
        raise ValueError("resposta sem síntese")
    return limpo, descartes


def hash_texto(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ Claude (API de mensagens)

def chamar_claude(sistema: str, usuario: str, modelo: str, chave: str, max_tokens: int) -> tuple[str, dict]:
    corpo = json.dumps({
        "model": modelo, "max_tokens": max_tokens,
        "system": [{"type": "text", "text": sistema, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": usuario}],
    }).encode()
    for tentativa in range(5):
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=corpo, method="POST", headers={
            "x-api-key": chave, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                dados = json.loads(r.read())
            texto = "".join(b.get("text", "") for b in dados.get("content", []) if b.get("type") == "text")
            return texto, dados.get("usage", {})
        except urllib.error.HTTPError as e:
            corpo_erro = e.read().decode(errors="replace")[:300]
            if e.code in (429, 500, 502, 503, 529) and tentativa < 4:
                time.sleep(int(e.headers.get("retry-after") or 0) or 10 * (tentativa + 1))
                continue
            raise RuntimeError(f"API {e.code}: {corpo_erro}") from None
    raise RuntimeError("API indisponível")


# ------------------------------------------------------------------ banco

def livros_alvo(db: Supabase, slugs: list[str]) -> list[dict]:
    campos = "id,slug,titulo,autores,ano_publicacao,tipo,nivel_linguagem,capitulos_qtd,colecao_id"
    livros = db.get(f"vitrine_livros?select={campos}&order=id")
    # coletâneas com contos separados: o apoio vai nos contos, não no volume inteiro (evita custo dobrado)
    colecoes = {l["colecao_id"] for l in livros if l.get("colecao_id")}
    livros = [l for l in livros if l["id"] not in colecoes]
    if slugs:
        livros = [l for l in livros if l["slug"] in set(slugs)]
    return livros


def pendentes(db: Supabase, livro: dict, refazer: bool) -> list[dict]:
    caps = db.get(f"capitulos?select=id,ordem,titulo,texto_atual&livro_id=eq.{livro['id']}&order=ordem")
    if refazer:
        return caps
    feitos = {a["capitulo_id"]: a for a in db.get(
        f"apoio_leitura?select=capitulo_id,hash_texto,prompt_versao&livro_id=eq.{livro['id']}")}
    return [c for c in caps if not (c["id"] in feitos and feitos[c["id"]]["hash_texto"] == hash_texto(c["texto_atual"])
                                     and feitos[c["id"]]["prompt_versao"] == PROMPT_VERSAO)]


def tokens_aprox(texto: str) -> int:
    return len(texto) // 4 + 1


# ------------------------------------------------------------------ comandos

def conectar() -> Supabase:
    url, chave = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not chave:
        sys.exit("Defina SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY.")
    return Supabase(url, chave)


def fila(db: Supabase, args) -> list[tuple[dict, dict]]:
    itens = []
    for livro in livros_alvo(db, args.livros):
        for cap in pendentes(db, livro, args.refazer):
            itens.append((livro, cap))
    return itens[: args.limite] if args.limite else itens


def cmd_estimar(args) -> None:
    db = conectar()
    itens = fila(db, args)
    sistema = tokens_aprox(prompt_sistema())
    entrada = sum(tokens_aprox(c["texto_atual"][:MAX_CARACTERES]) + sistema for _, c in itens)
    saida = sum(tokens_aprox(c["texto_atual"][:MAX_CARACTERES]) if l.get("nivel_linguagem") == 3 else 900
                for l, c in itens)
    custo = entrada / 1e6 * PRECO_MTOK[0] + saida / 1e6 * PRECO_MTOK[1]
    livros = sorted({l["titulo"] for l, _ in itens})
    print(f"{len(itens)} capítulos em {len(livros)} livros")
    print(f"~{entrada:,} tokens de entrada, ~{saida:,} de saída · custo aproximado US$ {custo:.2f} (modelo {args.modelo})")
    for t in livros:
        print("  -", t)


def cmd_gerar(args) -> None:
    db = conectar()
    chave = os.environ.get("ANTHROPIC_API_KEY")
    if not chave:
        sys.exit("Defina ANTHROPIC_API_KEY (segredo do GitHub).")
    sistema = prompt_sistema()
    itens = fila(db, args)
    print(f"{len(itens)} capítulos na fila · modelo {args.modelo}", flush=True)
    totais = {"ok": 0, "erro": 0, "entrada": 0, "saida": 0, "descartes": 0}

    def um(livro: dict, cap: dict) -> str:
        nivel = livro.get("nivel_linguagem")
        texto = cap["texto_atual"]
        max_tokens = min(32_000, tokens_aprox(texto[:MAX_CARACTERES]) * 2 + 2_000) if nivel == 3 else 4_000
        resposta, uso = chamar_claude(sistema, mensagem_usuario(livro, cap), args.modelo, chave, max_tokens)
        try:
            limpo, descartes = validar(ler_json(resposta), texto, nivel)
        except ValueError:  # uma segunda chance com o lembrete do formato
            resposta, uso2 = chamar_claude(sistema, mensagem_usuario(livro, cap) +
                                           "\n\nResponda somente com o JSON do formato pedido.", args.modelo, chave, max_tokens)
            uso = {k: uso.get(k, 0) + uso2.get(k, 0) for k in ("input_tokens", "output_tokens")}
            limpo, descartes = validar(ler_json(resposta), texto, nivel)
        db.upsert("apoio_leitura", [{
            "capitulo_id": cap["id"], "livro_id": livro["id"], **limpo,
            "modelo": args.modelo, "prompt_versao": PROMPT_VERSAO, "hash_texto": hash_texto(texto),
            "revisado_por_po": False,
        }], "capitulo_id")
        totais["entrada"] += uso.get("input_tokens", 0)
        totais["saida"] += uso.get("output_tokens", 0)
        totais["descartes"] += len(descartes)
        return (f"{livro['titulo']} · cap. {cap['ordem']}: {len(limpo['glossario'])} termos, "
                f"{len(limpo['dificuldades'])} trechos" + (", leitura facilitada" if limpo["leitura_facilitada"] else "")
                + (f", {len(descartes)} descartados" if descartes else ""))

    with ThreadPoolExecutor(max_workers=args.paralelo) as ex:
        futuros = {ex.submit(um, l, c): (l, c) for l, c in itens}
        for f in as_completed(futuros):
            l, c = futuros[f]
            try:
                print("ok ·", f.result(), flush=True)
                totais["ok"] += 1
            except Exception as e:  # noqa: BLE001 — um capítulo com erro não para a fila
                print(f"ERRO · {l['titulo']} · cap. {c['ordem']}: {e}", flush=True)
                totais["erro"] += 1
    custo = totais["entrada"] / 1e6 * PRECO_MTOK[0] + totais["saida"] / 1e6 * PRECO_MTOK[1]
    print(f"\nConcluído: {totais['ok']} ok, {totais['erro']} com erro · {totais['entrada']:,} tokens de entrada, "
          f"{totais['saida']:,} de saída (~US$ {custo:.2f}) · {totais['descartes']} itens descartados por não estarem no texto")
    if totais["erro"]:
        sys.exit(1)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for nome in ("estimar", "gerar"):
        s = sub.add_parser(nome)
        s.add_argument("--livros", nargs="*", default=[], help="slugs (vazio = todos os publicados)")
        s.add_argument("--limite", type=int, default=0, help="máximo de capítulos nesta rodada")
        s.add_argument("--refazer", action="store_true", help="gera de novo mesmo se já existe")
        s.add_argument("--modelo", default=os.environ.get("REVISOR_MODELO") or MODELO_PADRAO)
        s.add_argument("--paralelo", type=int, default=3)
    args = p.parse_args()
    {"estimar": cmd_estimar, "gerar": cmd_gerar}[args.cmd](args)


if __name__ == "__main__":
    main()
