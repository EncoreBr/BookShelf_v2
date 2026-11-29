"""Revisor de IA do BookShelf (Sprint 5, H09 e H10).

Para cada capítulo publicado ainda sem apoio (ou cujo texto mudou), pede ao Claude o
glossário, os trechos difíceis, o contexto, a síntese e, nos livros densos (nível 3), a
leitura facilitada. Grava em public.apoio_leitura.

Uso:
  python revisor.py estimar [--livros slug ...]          # quantos capítulos e custo aproximado, sem chamar a IA
  python revisor.py gerar   [--livros slug ...] [--limite N] [--paralelo 3] [--refazer]

  python revisor.py modelos                              # modelos Gemini disponíveis na sua chave

Variáveis: SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY e uma chave de IA:
  GEMINI_API_KEY    (Google AI Studio, nível gratuito; usado se existir)
  ANTHROPIC_API_KEY (Claude, pago)
REVISOR_MODELO escolhe o modelo; sem ela, o Gemini usa o Flash mais novo da sua chave.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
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
MODELO_CLAUDE = "claude-sonnet-5-5"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/"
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


# ------------------------------------------------------------------ Gemini (Google AI Studio, nível gratuito)

class Ritmo:
    """Respeita o limite de requisições por minuto do nível gratuito."""
    def __init__(self, por_minuto: int):
        self.intervalo = 60.0 / max(1, por_minuto)
        self.proxima = 0.0
        self.trava = threading.Lock()

    def esperar(self) -> None:
        with self.trava:
            agora = time.monotonic()
            espera = self.proxima - agora
            self.proxima = max(agora, self.proxima) + self.intervalo
        if espera > 0:
            time.sleep(espera)


class CotaEsgotada(RuntimeError):
    pass


def _gemini_req(caminho: str, chave: str, corpo: dict | None = None) -> dict:
    req = urllib.request.Request(GEMINI_URL + caminho, method="POST" if corpo is not None else "GET",
                                 data=json.dumps(corpo).encode() if corpo is not None else None,
                                 headers={"x-goog-api-key": chave, "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())


def modelos_gemini(chave: str) -> list[str]:
    nomes, token = [], ""
    while True:
        dados = _gemini_req("models?pageSize=200" + (f"&pageToken={token}" if token else ""), chave)
        for m in dados.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                nomes.append(m["name"].removeprefix("models/"))
        token = dados.get("nextPageToken", "")
        if not token:
            return nomes


def escolher_flash(nomes: list[str]) -> str | None:
    """O Flash estável mais novo (sem lite, prévia, imagem, voz ou "latest")."""
    def versao(nome: str) -> tuple:
        return tuple(int(x) for x in re.findall(r"\d+", nome.split("-flash")[0]))
    candidatos = [n for n in nomes if re.fullmatch(r"gemini-[\d.]+-flash", n)]
    return max(candidatos, key=versao) if candidatos else None


def gratuitos_em_ordem(nomes: list[str]) -> list[str]:
    """Flash estáveis (mais novo primeiro) e depois Flash-Lite. Cada modelo tem a sua cota diária
    no nível gratuito; quando uma acaba, o revisor passa para o próximo."""
    def versao(nome: str) -> tuple:
        return tuple(int(x) for x in re.findall(r"\d+", nome.split("-flash")[0]))
    flash = sorted((n for n in nomes if re.fullmatch(r"gemini-[\d.]+-flash", n)), key=versao, reverse=True)
    lite = sorted((n for n in nomes if re.fullmatch(r"gemini-[\d.]+-flash-lite", n)), key=versao, reverse=True)
    return flash + lite


def tipo_de_cota(corpo: str) -> str:
    """'dia' quando a cota diária acabou, 'minuto' quando é só o ritmo, '' se não der para saber."""
    try:
        detalhes = json.loads(corpo).get("error", {}).get("details", [])
    except ValueError:
        detalhes = []
    ids = " ".join(v.get("quotaId", "") for d in detalhes for v in d.get("violations", []))
    texto = ids or corpo
    if "PerDay" in texto or "per day" in texto.lower():
        return "dia"
    if "PerMinute" in texto or "per minute" in texto.lower():
        return "minuto"
    return ""


class Rodizio:
    """Modelo atual do Gemini; troca para o próximo quando a cota diária do atual acaba."""
    def __init__(self, modelos: list[str]):
        self.modelos, self.i, self.trava = modelos, 0, threading.Lock()

    @property
    def atual(self) -> str | None:
        return self.modelos[self.i] if self.i < len(self.modelos) else None

    def esgotou(self, modelo: str) -> str | None:
        with self.trava:
            if self.atual == modelo:
                self.i += 1
                if self.atual:
                    print(f"TROCA · cota diária de {modelo} acabou; seguindo com {self.atual}", flush=True)
            return self.atual


def chamar_gemini(sistema: str, usuario: str, rodizio: Rodizio, chave: str, max_tokens: int, ritmo: Ritmo) -> tuple[str, dict]:
    corpo = {
        "systemInstruction": {"parts": [{"text": sistema}]},
        "contents": [{"role": "user", "parts": [{"text": usuario}]}],
        # o modelo "pensa" antes de responder e isso consome saída: folga generosa
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": max_tokens + 8_000},
    }
    tentativa = 0
    while True:
        modelo = rodizio.atual
        if not modelo:
            raise CotaEsgotada("cota diária gratuita de todos os modelos esgotada; rode de novo amanhã (renova à meia-noite do Pacífico)")
        ritmo.esperar()
        try:
            dados = _gemini_req(f"models/{modelo}:generateContent", chave, corpo)
            cand = (dados.get("candidates") or [{}])[0]
            texto = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []) if not p.get("thought"))
            if not texto:
                raise ValueError(f"resposta vazia ({cand.get('finishReason', 'sem motivo')})")
            uso = dados.get("usageMetadata", {})
            return texto, {"input_tokens": uso.get("promptTokenCount", 0), "modelo": modelo,
                           "output_tokens": uso.get("candidatesTokenCount", 0) + uso.get("thoughtsTokenCount", 0)}
        except urllib.error.HTTPError as e:
            corpo_erro = e.read().decode(errors="replace")
            if e.code in (402, 403):
                raise CotaEsgotada("a chave pertence a um projeto com faturamento (pré-pago sem crédito) ou sem permissão; "
                                   "crie a chave num projeto do AI Studio sem faturamento para usar o nível gratuito") from None
            if e.code == 429 and tipo_de_cota(corpo_erro) == "dia":
                rodizio.esgotou(modelo)
                continue
            tentativa += 1
            if e.code in (429, 500, 503) and tentativa <= 6:
                time.sleep(min(120, 20 * tentativa))  # 503 = modelo sobrecarregado; costuma passar
                continue
            raise RuntimeError(f"Gemini {e.code}: {corpo_erro[:300]}") from None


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
    livros = sorted({l["titulo"] for l, _ in itens})
    print(f"{len(itens)} capítulos em {len(livros)} livros")
    print(f"~{entrada:,} tokens de entrada, ~{saida:,} de saída")
    if os.environ.get("GEMINI_API_KEY"):
        print(f"Gemini, nível gratuito: sem custo. Uma requisição por capítulo; a {args.rpm} por minuto, "
              f"~{len(itens) / args.rpm:.0f} min. Se a cota diária acabar, o restante fica para o dia seguinte.")
    else:
        custo = entrada / 1e6 * PRECO_MTOK[0] + saida / 1e6 * PRECO_MTOK[1]
        print(f"Claude: custo aproximado US$ {custo:.2f} (modelo {args.modelo or MODELO_CLAUDE})")
    for t in livros:
        print("  -", t)


def cmd_gerar(args) -> None:
    db = conectar()
    gemini, claude = os.environ.get("GEMINI_API_KEY"), os.environ.get("ANTHROPIC_API_KEY")
    if gemini:
        lista = [args.modelo] if args.modelo else gratuitos_em_ordem(modelos_gemini(gemini))
        if not lista:
            sys.exit("Nenhum modelo Flash disponível nesta chave; rode 'modelos' e informe um em REVISOR_MODELO.")
        rodizio, ritmo = Rodizio(lista), Ritmo(args.rpm)
        modelo = " → ".join(lista)
        chamar = lambda s, u, m: chamar_gemini(s, u, rodizio, gemini, m, ritmo)  # noqa: E731
    elif claude:
        modelo = args.modelo or MODELO_CLAUDE
        chamar = lambda s, u, m: chamar_claude(s, u, modelo, claude, m)  # noqa: E731
    else:
        sys.exit("Defina GEMINI_API_KEY (gratuita) ou ANTHROPIC_API_KEY nos segredos do GitHub.")
    args.modelo = modelo
    sistema = prompt_sistema()
    itens = fila(db, args)
    print(f"{len(itens)} capítulos na fila · modelo {modelo}", flush=True)
    totais = {"ok": 0, "erro": 0, "entrada": 0, "saida": 0, "descartes": 0}
    parar = threading.Event()

    def um(livro: dict, cap: dict) -> str:
        if parar.is_set():
            return "pulado (cota esgotada)"
        nivel = livro.get("nivel_linguagem")
        texto = cap["texto_atual"]
        max_tokens = min(32_000, tokens_aprox(texto[:MAX_CARACTERES]) * 2 + 2_000) if nivel == 3 else 4_000
        resposta, uso = chamar(sistema, mensagem_usuario(livro, cap), max_tokens)
        try:
            limpo, descartes = validar(ler_json(resposta), texto, nivel)
        except ValueError:  # uma segunda chance com o lembrete do formato
            resposta, uso2 = chamar(sistema, mensagem_usuario(livro, cap) +
                                    "\n\nResponda somente com o JSON do formato pedido.", max_tokens)
            uso = {**{k: uso.get(k, 0) + uso2.get(k, 0) for k in ("input_tokens", "output_tokens")}, "modelo": uso2.get("modelo")}
            limpo, descartes = validar(ler_json(resposta), texto, nivel)
        db.upsert("apoio_leitura", [{
            "capitulo_id": cap["id"], "livro_id": livro["id"], **limpo,
            "modelo": uso.get("modelo") or args.modelo, "prompt_versao": PROMPT_VERSAO, "hash_texto": hash_texto(texto),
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
            except CotaEsgotada as e:
                if not parar.is_set():
                    print(f"PAUSA · {e}", flush=True)
                parar.set()
            except Exception as e:  # noqa: BLE001 — um capítulo com erro não para a fila
                print(f"ERRO · {l['titulo']} · cap. {c['ordem']}: {e}", flush=True)
                totais["erro"] += 1
    custo = 0.0 if gemini else totais["entrada"] / 1e6 * PRECO_MTOK[0] + totais["saida"] / 1e6 * PRECO_MTOK[1]
    print(f"\nConcluído: {totais['ok']} ok, {totais['erro']} com erro · {totais['entrada']:,} tokens de entrada, "
          f"{totais['saida']:,} de saída (~US$ {custo:.2f}) · {totais['descartes']} itens descartados por não estarem no texto")
    if parar.is_set():
        print("Cota gratuita do dia acabou: os capítulos restantes entram na próxima rodada.")
    if totais["erro"]:
        sys.exit(1)


def cmd_modelos(args) -> None:
    chave = os.environ.get("GEMINI_API_KEY")
    if not chave:
        sys.exit("Defina GEMINI_API_KEY.")
    nomes = modelos_gemini(chave)
    for n in sorted(nomes):
        print(n)
    print("\nOrdem de uso no nível gratuito: " + " → ".join(gratuitos_em_ordem(nomes)))


def cmd_amostra(args) -> None:
    """Mostra no log os últimos apoios gerados, para o PO avaliar a qualidade."""
    db = conectar()
    linhas = db.get(f"apoio_leitura?select=capitulo_id,modelo,glossario,dificuldades,contexto,sintese,avisos,"
                    f"capitulos(ordem,titulo,livros(titulo))&order=gerado_em.desc&limit={args.limite or 3}")
    for a in linhas:
        cap = a.get("capitulos") or {}
        print(f"\n=== {(cap.get('livros') or {}).get('titulo')} · cap. {cap.get('ordem')} ({a['modelo']})")
        print(json.dumps({k: a[k] for k in ("sintese", "contexto", "glossario", "dificuldades", "avisos")},
                         ensure_ascii=False, indent=2))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("modelos")
    m.set_defaults(livros=[], limite=0, refazer=False)
    a = sub.add_parser("amostra")
    a.add_argument("--limite", type=int, default=3)
    for nome in ("estimar", "gerar"):
        s = sub.add_parser(nome)
        s.add_argument("--livros", nargs="*", default=[], help="slugs (vazio = todos os publicados)")
        s.add_argument("--limite", type=int, default=0, help="máximo de capítulos nesta rodada")
        s.add_argument("--refazer", action="store_true", help="gera de novo mesmo se já existe")
        s.add_argument("--modelo", default=os.environ.get("REVISOR_MODELO") or None)
        s.add_argument("--paralelo", type=int, default=1)
        s.add_argument("--rpm", type=int, default=int(os.environ.get("REVISOR_RPM") or 8),
                       help="requisições por minuto no Gemini gratuito")
    args = p.parse_args()
    {"estimar": cmd_estimar, "gerar": cmd_gerar, "modelos": cmd_modelos, "amostra": cmd_amostra}[args.cmd](args)


if __name__ == "__main__":
    main()
