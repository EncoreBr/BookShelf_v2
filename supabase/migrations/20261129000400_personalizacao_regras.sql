-- BookShelf · Personalização por regras (H15 etapa 1, Sprint 4 — decisão do PO 29/11/2026)
-- Faixas que mudam com a leitura de cada pessoa, sem algoritmo de aprendizado:
--   1. "Continue com [autor]"      → autores dos livros que ela leu ou está lendo
--   2. "Do tamanho do que você lê" → duração parecida com a dos livros que ela terminou
--   3. "No seu nível"              → nível de linguagem dos livros terminados
-- Tudo com security_invoker: cada leitora só enxerga o resultado dela (RLS de estante).
-- Livros já na estante da leitora não aparecem nas sugestões.

create or replace view public.sugestoes_leitora with (security_invoker = true) as
with minha as (
  select e.user_id, e.livro_id, e.estado, l.minutos_leitura, l.nivel_linguagem,
         coalesce(e.terminado_em, e.iniciado_em, e.adicionado_em) as quando
  from public.estante e join public.livros l on l.id = e.livro_id
  where e.user_id = auth.uid()
),
autores_lidos as (
  select la.autor_id, max(m.quando) as recencia, count(*) as peso
  from minha m join public.livros_autores la on la.livro_id = m.livro_id and la.papel = 'autor'
  where m.estado in ('lendo', 'lido')
  group by la.autor_id
),
perfil as (
  select percentile_cont(0.5) within group (order by minutos_leitura) as minutos_tipicos,
         mode() within group (order by nivel_linguagem) as nivel_tipico
  from minha where estado = 'lido'
),
por_autor as (
  select 'autor'::text as faixa, a.nome as rotulo, v.*,
         row_number() over (partition by al.autor_id order by v.colecao_id nulls first, v.minutos_leitura) as ordem_na_faixa,
         al.recencia as relevancia
  from autores_lidos al
  join public.autores a on a.id = al.autor_id
  join public.livros_autores la on la.autor_id = al.autor_id and la.papel = 'autor'
  join public.vitrine_livros v on v.id = la.livro_id
  where not exists (select 1 from minha m where m.livro_id = v.id)
),
por_tamanho as (
  select 'tamanho'::text as faixa, 'Do tamanho do que você lê'::text as rotulo, v.*,
         row_number() over (order by abs(v.minutos_leitura - p.minutos_tipicos), v.id) as ordem_na_faixa,
         now() as relevancia
  from perfil p, public.vitrine_livros v
  where p.minutos_tipicos is not null
    and v.minutos_leitura between p.minutos_tipicos * 0.5 and p.minutos_tipicos * 1.5
    and not exists (select 1 from minha m where m.livro_id = v.id)
),
por_nivel as (
  select 'nivel'::text as faixa, 'No seu nível de linguagem'::text as rotulo, v.*,
         row_number() over (order by v.minutos_leitura, v.id) as ordem_na_faixa,
         now() as relevancia
  from perfil p, public.vitrine_livros v
  where p.nivel_tipico is not null and v.nivel_linguagem = p.nivel_tipico
    and not exists (select 1 from minha m where m.livro_id = v.id)
)
select * from por_autor   where ordem_na_faixa <= 12
union all
select * from por_tamanho where ordem_na_faixa <= 12
union all
select * from por_nivel   where ordem_na_faixa <= 12;

comment on view public.sugestoes_leitora is
  'Faixas personalizadas por regras (H15 etapa 1). Colunas: faixa (autor|tamanho|nivel), rotulo (nome do autor ou título da faixa), colunas de vitrine_livros, ordem_na_faixa, relevancia (ordenar faixas de autor por relevancia desc).';

grant select on public.sugestoes_leitora to authenticated;
