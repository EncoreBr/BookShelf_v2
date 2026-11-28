# Carga do acervo

Leva livros em português do Project Gutenberg para o Supabase, respeitando a regra brasileira de domínio público (70 anos após a morte do último autor ou tradutor, contados de 1º de janeiro seguinte). Só usa a biblioteca padrão do Python 3.10+.

## Fluxo

1. **Candidatos**: rode o workflow *Acervo · candidatos* (aba Actions → Run workflow). Baixe o `candidatos.csv` da execução. A coluna `pode_publicar` já diz quem passa na regra.
2. **Aprovação (PO)**: copie para `livros_aprovados.txt` o `gutenberg_id` dos livros escolhidos e faça commit na `main`. O workflow *Acervo · carga* roda sozinho e grava tudo como **rascunho**.
3. **Revisão**: no relatório da carga, olhe `grafia_alterada_pct` e `nivel`; revise uma amostra no banco (texto atualizado × original).
4. **Publicação**: rode *Acervo · carga* à mão com **publicar** marcado. O banco publica o que está em domínio público e marca o resto como `retido`.

## O que o script faz em cada livro

- Remove o cabeçalho e a licença do Gutenberg e separa os capítulos.
- Gera a **grafia atualizada** (aproximada: `ph→f`, `th→t`, consoantes dobradas, `y→i`, `h` no meio da palavra e um dicionário de palavras comuns). Não corrige acentos nem nomes próprios; a original fica guardada ao lado.
- Mede palavras, tempo de leitura (200 palavras/min), Flesch adaptado ao português e média de palavras por frase, e atribui o **nível de linguagem** com cortes provisórios (calibrar com ~30 livros).
- Grava autores e tradutores, o livro, os vínculos e os capítulos. Rodar de novo atualiza sem duplicar e não despublica.

Opcional: um arquivo `frequencias_pt.txt` (uma palavra por linha, do português atual) ativa a medida de vocabulário raro.

## Segredos do repositório (Settings → Secrets and variables → Actions, ambiente `producao`)

| Segredo | Onde achar no Supabase |
| --- | --- |
| `SUPABASE_URL` | Project Settings → API → Project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Project Settings → API → service_role (nunca no app) |
| `SUPABASE_PROJECT_REF` | O código no meio da URL do projeto |
| `SUPABASE_DB_PASSWORD` | A senha do banco definida ao criar o projeto |
| `SUPABASE_ACCESS_TOKEN` | Account → Access Tokens |

## Rodar no próprio computador

```bash
cd scripts/carga
python -m unittest -v test_carga
python bookshelf_carga.py candidatos --limite 300
export SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=...
python bookshelf_carga.py carregar --ids 55752 --publicar
```
