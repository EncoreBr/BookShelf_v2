import unittest

import revisor

TEXTO = ("Era um homem de poucas palavras e muita fazenda. Mandou selar o alazão "
         "e partiu antes da alvorada, que o caminho até a vila era longo e ermo.")


class TestRevisor(unittest.TestCase):
    def test_le_json_com_cerca(self):
        self.assertEqual(revisor.ler_json('Aqui:\n```json\n{"sintese": "x"}\n```'), {"sintese": "x"})
        self.assertEqual(revisor.ler_json('{"a": {"b": 1}}'), {"a": {"b": 1}})
        with self.assertRaises(ValueError):
            revisor.ler_json("sem json")

    def test_descarta_o_que_nao_esta_no_texto(self):
        dados = {"glossario": [{"termo": "alazão", "sentido": "cavalo de pelo avermelhado"},
                               {"termo": "Alazão", "sentido": "repetido"},
                               {"termo": "cabriolé", "sentido": "inventado"}],
                 "dificuldades": [{"trecho": "que o caminho até a vila era longo", "explicacao": "que = porque"},
                                  {"trecho": "frase que não existe", "explicacao": "x"}],
                 "sintese": "Partida de madrugada.", "leitura_facilitada": "texto", "avisos": []}
        limpo, descartes = revisor.validar(dados, TEXTO, nivel=2)
        self.assertEqual([g["termo"] for g in limpo["glossario"]], ["alazão"])
        self.assertEqual(len(limpo["dificuldades"]), 1)
        self.assertIsNone(limpo["leitura_facilitada"])  # só nível 3
        self.assertEqual(len(descartes), 2)
        self.assertEqual(len(limpo["avisos"]), 2)

    def test_acento_e_espacos_nao_atrapalham(self):
        dados = {"glossario": [{"termo": "ERMO", "sentido": "deserto"}],
                 "dificuldades": [{"trecho": "antes da  alvorada,", "explicacao": "madrugada"}],
                 "sintese": "s", "leitura_facilitada": "Ele saiu cedo.", "avisos": None}
        limpo, _ = revisor.validar(dados, TEXTO, nivel=3)
        self.assertEqual(len(limpo["glossario"]), 1)
        self.assertEqual(len(limpo["dificuldades"]), 1)
        self.assertEqual(limpo["leitura_facilitada"], "Ele saiu cedo.")

    def test_limites_e_sintese_obrigatoria(self):
        palavras = TEXTO.replace(".", "").replace(",", "").split()
        dados = {"glossario": [{"termo": p, "sentido": "s"} for p in palavras],
                 "dificuldades": [{"trecho": p, "explicacao": "e"} for p in palavras], "sintese": "s"}
        limpo, _ = revisor.validar(dados, TEXTO, nivel=1)
        self.assertLessEqual(len(limpo["glossario"]), revisor.MAX_GLOSSARIO)
        self.assertLessEqual(len(limpo["dificuldades"]), revisor.MAX_DIFICULDADES)
        with self.assertRaises(ValueError):
            revisor.validar({"glossario": []}, TEXTO, nivel=1)

    def test_prompt_e_mensagem(self):
        self.assertTrue(revisor.prompt_sistema().startswith("## Papel"))
        msg = revisor.mensagem_usuario({"titulo": "Iracema", "autores": "José de Alencar", "nivel_linguagem": 3},
                                       {"ordem": 2, "titulo": None, "texto_atual": TEXTO})
        self.assertIn('"nivel_linguagem": 3', msg)
        self.assertIn("Capítulo 2", msg)
        self.assertIn("<texto>", msg)

    def test_hash_muda_com_o_texto(self):
        self.assertNotEqual(revisor.hash_texto("a"), revisor.hash_texto("b"))
        self.assertEqual(revisor.hash_texto("a"), revisor.hash_texto("a"))


if __name__ == "__main__":
    unittest.main()
