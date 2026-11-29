import unittest
from unittest import mock

import bookshelf_carga as bc
import grafia
import medidas

TEXTO = """The Project Gutenberg eBook of Contos
*** START OF THE PROJECT GUTENBERG EBOOK CONTOS ***

CAPITULO I
Do titulo

Uma noite destas, vindo da cidade para o Engenho Novo, encontrei no trem um rapaz. Elle fallou da lua e dos ministros. Hontem não quiz sahir de casa.

CAPITULO II
Do livro

Agora que expliquei o titulo, passo a escrever o livro. A pharmacia ficava atraz da egreja, e o theatro tinha cavallos.

*** END OF THE PROJECT GUTENBERG EBOOK CONTOS ***
licença...
"""

META = {"id": 55752, "title": "Dom Casmurro", "subjects": ["Brazilian fiction"], "bookshelves": [],
        "authors": [{"name": "Assis, Machado de", "birth_year": 1839, "death_year": 1908}],
        "translators": [], "formats": {"text/plain; charset=utf-8": "https://x/55752.txt"}}


class Regras(unittest.TestCase):
    def test_dominio_publico(self):
        self.assertEqual(bc.ano_dominio_publico(META), 1979)
        trad = {**META, "translators": [{"name": "Vivo, Fulano", "death_year": None}]}
        self.assertIsNone(bc.ano_dominio_publico(trad))
        tard = {**META, "translators": [{"name": "X", "death_year": 1960}]}
        self.assertEqual(bc.ano_dominio_publico(tard), 2031)

    def test_nome(self):
        self.assertEqual(bc.nome_natural("Assis, Machado de"), "Machado de Assis")
        self.assertEqual(bc.nome_natural("Lobato, Monteiro (José Bento Monteiro)"), "Monteiro Lobato")
        self.assertEqual(bc.slugify("Reinações de Narizinho"), "reinacoes-de-narizinho")

    def test_tipo(self):
        self.assertEqual(bc.tipo_obra({"subjects": ["Brazilian poetry"]}, 99999), "poesia")
        self.assertEqual(bc.tipo_obra({"subjects": []}, 3000), "conto")
        self.assertEqual(bc.tipo_obra({"subjects": []}, 66000), "romance")


class Texto(unittest.TestCase):
    def test_limpa_e_separa(self):
        t = bc.limpar_gutenberg(TEXTO)
        self.assertNotIn("START OF", t)
        self.assertNotIn("licença", t)
        caps = bc.separar_capitulos(t, "Contos")
        self.assertEqual(len(caps), 2)
        self.assertEqual(caps[0][0], "CAPITULO I · Do titulo")
        self.assertTrue(caps[1][1].startswith("Agora"))

    def test_grafia(self):
        a = grafia.atualizar("Elle fallou da pharmacia e do theatro; hontem quiz sahir. Philippe ficou.")
        self.assertEqual(a, "Ele falou da farmacia e do teatro; ontem quiz sair. Philippe ficou.")
        self.assertEqual(grafia.atualizar("aspecto, pessoa, carro, assunto"), "aspecto, pessoa, carro, assunto")
        self.assertEqual(grafia.atualizar("annos e cavallos"), "anos e cavalos")

    def test_medidas(self):
        curto = "O gato dorme. A casa é azul. Eu li o livro."
        longo = ("Considerando-se a extraordinária complexidade das circunstâncias "
                 "historicamente determinadas, a interpretação preponderante, desenvolvida "
                 "pelos comentadores contemporâneos, permanece substancialmente controversa.")
        self.assertGreater(medidas.flesch_pt(curto), medidas.flesch_pt(longo))
        self.assertEqual(medidas.nivel(medidas.flesch_pt(curto), medidas.media_palavras_frase(curto), None), 1)
        self.assertEqual(medidas.nivel(medidas.flesch_pt(longo), medidas.media_palavras_frase(longo), None), 3)


class Carga(unittest.TestCase):
    def test_endereco_supabase_sem_caminho_duplicado(self):
        for url in (
            "https://bookshelf.supabase.co",
            "https://bookshelf.supabase.co/",
            " https://bookshelf.supabase.co/rest/v1/ ",
            "https://bookshelf.supabase.co/rest/v1",
            "https://bookshelf.supabase.co/rest/v1/rest/v1///",
        ):
            with self.subTest(url=url):
                db = bc.Supabase(url, "chave-falsa")
                self.assertEqual(db.base, "https://bookshelf.supabase.co/rest/v1/")
                resposta = mock.MagicMock()
                resposta.__enter__.return_value.read.return_value = b'[{"id": 1}]'
                with mock.patch.object(bc.urllib.request, "urlopen", return_value=resposta) as abrir:
                    self.assertEqual(db.upsert("autores", [{"slug": "machado"}], "slug"), [{"id": 1}])
                self.assertEqual(abrir.call_args.args[0].full_url,
                                 "https://bookshelf.supabase.co/rest/v1/autores?on_conflict=slug")

    def test_carregar_livro_com_banco_falso(self):
        chamadas = []

        class DB:
            def upsert(self, tabela, linhas, conflito):
                chamadas.append((tabela, linhas))
                return [{"id": len(chamadas)}]

            def upsert_lotes(self, tabela, linhas, conflito):
                chamadas.append((tabela, linhas))

            def patch(self, tabela, filtro, valores):
                chamadas.append(("patch", valores))
                if valores.get("status") == "publicado":
                    raise bc.ErroBanco(400, '{"message":"Livro x não está em domínio público no Brasil"}')

        with mock.patch.object(bc, "gutendex", return_value={"results": [META]}), \
             mock.patch.object(bc, "_get", return_value=TEXTO.encode()):
            r = bc.carregar_livro(DB(), 55752, None, publicar=True)
        self.assertEqual(r["resultado"], "retido (fora do domínio público)")
        tabelas = [c[0] for c in chamadas]
        self.assertEqual(tabelas[:3], ["autores", "livros", "livros_autores"])
        self.assertEqual(tabelas.count("capitulos"), 1)  # um envio só
        self.assertEqual(len(next(c[1] for c in chamadas if c[0] == "capitulos")), 2)
        livro = next(c[1][0] for c in chamadas if c[0] == "livros")
        self.assertNotIn("status", livro)
        self.assertEqual(livro["slug"], "dom-casmurro-machado-de-assis")
        cap = next(c[1][0] for c in chamadas if c[0] == "capitulos")
        self.assertIn("Ele falou", cap["texto_atual"])
        self.assertIn("Elle fallou", cap["texto_original"])
        self.assertEqual(chamadas[-1], ("patch", {"status": "retido"}))


class Espelhos(unittest.TestCase):
    def test_cai_para_espelho_quando_site_principal_falha(self):
        visitadas = []

        def falso(url, tentativas=4, timeout=60):
            visitadas.append(url)
            if "gutenberg.org/ebooks" in url or url.endswith("-0.txt") is False:
                raise bc.urllib.error.URLError("503")
            return "Olá".encode("iso-8859-1")

        with mock.patch.object(bc, "_get", side_effect=falso):
            texto = bc.baixar_texto({"formats": {"text/plain; charset=utf-8": "https://www.gutenberg.org/ebooks/23400.txt.utf-8"}}, 23400)
        self.assertEqual(texto, "Olá")
        self.assertEqual(visitadas[0], "https://www.gutenberg.org/ebooks/23400.txt.utf-8")
        self.assertIn("2/3/4/0/23400/23400-0.txt", visitadas[-1])


class Desempenho(unittest.TestCase):
    def test_lotes_respeitam_tamanho(self):
        envios = []
        db = bc.Supabase("https://x.supabase.co", "k")
        db._req = lambda metodo, caminho, corpo=None, prefer="": envios.append(len(corpo))
        linhas = [{"texto": "a" * 1000} for _ in range(10)]
        db.upsert_lotes("capitulos", linhas, "livro_id,ordem", max_bytes=3500)
        self.assertEqual(sum(envios), 10)
        self.assertTrue(all(n <= 3 for n in envios))

    def test_metadados_em_lote_uma_consulta(self):
        consultas = []
        def falso(params=None, url=None):
            consultas.append(params)
            return {"results": [{"id": int(i)} for i in params["ids"].split(",")], "next": None}
        with mock.patch.object(bc, "gutendex", side_effect=falso):
            meta = bc.metadados_em_lote(list(range(1, 41)))
        self.assertEqual(len(meta), 40)
        self.assertEqual(len(consultas), 2)  # 32 + 8

    def test_pula_ja_carregado_e_so_publica(self):
        class DB:
            def __init__(self): self.patches = []
            def get(self, caminho): return [{"id": 7, "fonte_id": "55752", "status": "rascunho", "capitulos_qtd": 3}]
            def patch(self, tabela, filtro, valores): self.patches.append(valores)
        db = DB()
        args = mock.Mock(forcar=False, publicar=True, paralelo=2, ids=[55752], relatorio="/tmp/rel_teste.csv")
        with mock.patch.object(bc, "Supabase", return_value=db), \
             mock.patch.dict("os.environ", {"SUPABASE_URL": "u", "SUPABASE_SERVICE_ROLE_KEY": "k"}), \
             mock.patch.object(bc, "carregar_livro") as carregar, \
             mock.patch.object(bc, "metadados_em_lote", return_value={}):
            bc.cmd_carregar(args)
        carregar.assert_not_called()
        self.assertEqual(db.patches, [{"status": "publicado"}])


class Contos(unittest.TestCase):
    def test_separa_contos_por_titulo_em_maiusculas(self):
        t = ("Sumario curto.\n\nA CARTOMANTE\n\n" + "Hamlet observa a Horacio. " * 120 +
             "\n\nI\n\nContinua. " + "palavra " * 50 + "\n\nMISSA DO GALO\n\n" + "Nunca pude entender. " * 120)
        contos = bc.separar_contos(t, minimo_palavras=300)
        self.assertEqual([c[0] for c in contos], ["A Cartomante", "Missa do Galo"])
        self.assertIn("Continua", contos[0][1])  # numeral romano interno não vira conto

    def test_titulo_de_conto_com_conectivos(self):
        self.assertEqual(bc.titulo_de_conto("OS DIABOS E OS VELHOS"), "Os Diabos e os Velhos")
        self.assertEqual(bc.titulo_de_conto("A SEGUNDA VIDA"), "A Segunda Vida")
        self.assertEqual(bc.titulo_de_conto("O CAVALLO BRANCO DE NANKO"), "O Cavallo Branco de Nanko")

    def test_marca_contos_na_lista(self):
        import tempfile, pathlib
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write("# comentario\n55752\n33056 contos  # Historias sem data\n# 62383 retido\n")
        itens = bc.ler_aprovados(pathlib.Path(f.name))
        self.assertEqual(itens, [(55752, set()), (33056, {"contos"})])


class GrafiaV2(unittest.TestCase):
    """Dicionário mínimo, para testar as regras sem o arquivo de 10 milhões de formas."""
    FORMAS = ["características", "pétalas", "estética", "ocidental", "compreende", "elas", "ele",
              "paisagem", "paradoxais", "vai", "num", "daquele", "farmácia", "teatro", "cavalos",
              "ontem", "ciência", "exata", "ato", "pronto", "quase", "país", "pais", "árvores",
              "arvores", "esta", "está", "Egito", "memórias", "memorias", "póstumas", "Brás", "histórias", "historias", "sem", "data", "esponsais", "nipônico", "a", "de", "o", "e"]

    def setUp(self):
        import tempfile
        f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        f.write("\n".join(self.FORMAS)); f.close()
        grafia.usar_lexico(grafia.Lexico(f.name))

    def tearDown(self):
        grafia.usar_lexico(None)

    def test_regras_e_acentos(self):
        self.assertEqual(grafia.atualizar("caracteristicas esthetica occidental comprehende ellas"),
                         "características estética ocidental compreende elas")
        self.assertEqual(grafia.atualizar("paizagem paradoxaes vae petalas nipponico"),
                         "paisagem paradoxais vai pétalas nipônico")

    def test_elisao_crase_e_nomes(self):
        self.assertEqual(grafia.atualizar("n'um dia foi á pharmacia d'aquelle Egypto"),
                         "num dia foi à farmácia daquele Egito")

    def test_nao_mexe_no_que_existe_e_resolve_homografos(self):
        self.assertEqual(grafia.atualizar("esta está pais"), "esta está pais")
        self.assertEqual(grafia.atualizar("as arvores do paiz"), "as árvores do país")

    def test_titulo_com_maiusculas(self):
        self.assertEqual(grafia.atualizar("Memorias Posthumas de Braz"), "Memórias Póstumas de Brás")
        self.assertEqual(grafia.atualizar("Historias Sem Data"), "Histórias Sem Data")

    def test_v3_frequencia_e_enclise(self):
        import tempfile
        extra = ["pais", "pães", "consolar", "consolá", "deter", "detê", "si", "se", "enterrara", "enterrará", "Sá", "sã"]
        f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        f.write("\n".join(self.FORMAS + extra)); f.close()
        grafia.usar_lexico(grafia.Lexico(f.name))
        q = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        q.write("pais 93390\npães 1441\nse 1000000\nsi 20000\nenterrará 50\nenterrara 4\n"); q.close()
        grafia.usar_frequencias(grafia.Frequencias(q.name))
        try:
            self.assertEqual(grafia.atualizar("os paes"), "os pais")
            self.assertEqual(grafia.atualizar("consolal-o e detel-a"), "consolá-lo e detê-la")
            self.assertEqual(grafia.atualizar("a si; enterrara; de Sá"), "a si; enterrara; de Sá")
        finally:
            grafia.usar_frequencias(None)

    def test_excecoes_e_caixa(self):
        self.assertEqual(grafia.atualizar("Hontem. Mez. Singular Occurrencia."), "Ontem. Mês. Singular Ocorrência.")


if __name__ == "__main__":
    unittest.main()
