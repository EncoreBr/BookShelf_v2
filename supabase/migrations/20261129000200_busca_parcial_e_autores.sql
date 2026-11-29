-- BookShelf · Busca por pedaço de palavra e navegação por autores (Sprint 2, ajuste do PO 29/11/2026)
-- Antes: "mach" não achava nada (a busca exigia a palavra inteira ou parecida).
-- Agora: título, autor, coletânea e tema também casam por trecho, sem acento.

create or replace function public.buscar_livros(q text, p_nivel smallint default null, p_max_minutos int default null)
returns setof public.vitrine_livros
language sql stable security invoker as $$
  with termo as (select public.sem_acento(lower(trim(coalesce(q, '')))) as t)
  select v.* from public.vitrine_livros v
  join public.livros l on l.id = v.id, termo
  where (termo.t = ''
         or l.busca @@ websearch_to_tsquery('portuguese', termo.t)
         or public.sem_acento(lower(v.titulo)) like '%' || termo.t || '%'
         or public.sem_acento(lower(coalesce(v.autores, ''))) like '%' || termo.t || '%'
         or public.sem_acento(lower(coalesce(v.tradutores, ''))) like '%' || termo.t || '%'
         or public.sem_acento(lower(coalesce(v.colecao_titulo, ''))) like '%' || termo.t || '%'
         or (length(termo.t) >= 4 and public.sem_acento(v.titulo) % termo.t)
         or exists (select 1 from public.livros_categorias lc join public.categorias c on c.id = lc.categoria_id
                    where lc.livro_id = l.id and public.sem_acento(lower(c.nome)) like '%' || termo.t || '%'))
    and (p_nivel is null or v.nivel_linguagem = p_nivel)
    and (p_max_minutos is null or v.minutos_leitura <= p_max_minutos)
  order by
    (public.sem_acento(lower(v.titulo)) like termo.t || '%') desc,          -- título começa com o termo
    (public.sem_acento(lower(coalesce(v.autores, ''))) like '%' || termo.t || '%') desc,
    ts_rank(l.busca, websearch_to_tsquery('portuguese', termo.t)) desc,
    v.colecao_id nulls first, v.titulo
$$;

-- Autores com obra publicada, para a navegação "por autor" (H22 começa aqui).
create or replace view public.autores_vitrine with (security_invoker = true) as
select a.id, a.slug, a.nome, a.ano_nascimento, a.ano_morte, a.nacionalidade,
       count(distinct l.id) filter (where l.colecao_id is null) as obras,
       count(distinct l.id) filter (where l.colecao_id is not null) as contos,
       min(l.minutos_leitura) as menor_leitura_min
from public.autores a
join public.livros_autores la on la.autor_id = a.id and la.papel = 'autor'
join public.livros l on l.id = la.livro_id and l.status = 'publicado'
group by a.id;

grant select on public.autores_vitrine to anon, authenticated;
