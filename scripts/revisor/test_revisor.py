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



class TestGemini(unittest.TestCase):
    def test_escolhe_o_flash_estavel_mais_novo(self):
        nomes = ["gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.9-flash-preview-11-2026",
                 "gemini-3.8-flash-image", "gemini-3.8-pro", "gemini-flash-latest", "gemini-3.10-flash"]
        self.assertEqual(revisor.escolher_flash(nomes), "gemini-3.10-flash")
        self.assertIsNone(revisor.escolher_flash(["gemini-3.8-pro"]))

    def test_ritmo_espaca_as_chamadas(self):
        ritmo = revisor.Ritmo(600)  # 0,1 s entre chamadas
        inicio = revisor.time.monotonic()
        for _ in range(3):
            ritmo.esperar()
        self.assertGreaterEqual(revisor.time.monotonic() - inicio, 0.19)



class TestRodizio(unittest.TestCase):
    def test_ordem_flash_depois_lite(self):
        nomes = ["gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite",
                 "gemini-3.8-flash-tts", "gemini-flash-latest", "gemini-3.8-pro"]
        self.assertEqual(revisor.gratuitos_em_ordem(nomes),
                         ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])

    def test_tipo_de_cota(self):
        dia = '{"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}'
        minuto = '{"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]}]}}'
        self.assertEqual(revisor.tipo_de_cota(dia), "dia")
        self.assertEqual(revisor.tipo_de_cota(minuto), "minuto")
        self.assertEqual(revisor.tipo_de_cota("qualquer"), "")

    def test_rodizio_troca_uma_vez_por_modelo(self):
        r = revisor.Rodizio(["a", "b"])
        self.assertEqual(r.esgotou("a"), "b")
        self.assertEqual(r.esgotou("a"), "b")  # outra thread avisando o mesmo modelo não pula o "b"
        self.assertIsNone(r.esgotou("b"))


if __name__ == "__main__":
    unittest.main()
