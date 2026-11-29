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
        self.assertEqual(tabelas.count("capitulos"), 2)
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


if __name__ == "__main__":
    unittest.main()
