-- BookShelf · Contos como livros próprios dentro de uma coletânea (H21, decisão do PO 29/11/2026)
-- Cada conto de uma coletânea vira um livro curto ligado a ela; a coletânea continua existindo.

alter table public.livros
  add column colecao_id    bigint references public.livros(id) on delete set null,
  add column ordem_colecao smallint,
  add constraint colecao_nao_e_ela_mesma check (colecao_id is null or colecao_id <> id);

create index livros_colecao_idx on public.livros (colecao_id, ordem_colecao);

-- A vitrine ganha a coletânea de origem (colunas novas no fim, como o Postgres exige).
create or replace view public.vitrine_livros with (security_invoker = true) as
select l.id, l.slug, l.titulo, l.subtitulo, l.tipo, l.ano_publicacao, l.sinopse,
       l.minutos_leitura, l.capitulos_qtd, l.nivel_linguagem, l.capa_variante,
       string_agg(a.nome, ', ' order by la.ordem) filter (where la.papel = 'autor')    as autores,
       string_agg(a.nome, ', ' order by la.ordem) filter (where la.papel = 'tradutor') as tradutores,
       (l.minutos_leitura <= 15) as leitura_curta,
       l.colecao_id,
       (select p.titulo from public.livros p where p.id = l.colecao_id) as colecao_titulo,
       l.ordem_colecao
from public.livros l
join public.livros_autores la on la.livro_id = l.id
join public.autores a on a.id = la.autor_id
where l.status = 'publicado'
group by l.id;
