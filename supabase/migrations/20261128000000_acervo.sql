-- BookShelf · Sprint 2 · Acervo (H01, H02, H03, H21, H25)
-- Leitura pública só do que está publicado e em domínio público no Brasil.
-- Escrita só pelo script de carga (service role), que ignora RLS.

create extension if not exists unaccent;
create extension if not exists pg_trgm;

-- unaccent não é IMMUTABLE; este invólucro permite usá-lo em índices.
create or replace function public.sem_acento(t text) returns text
language sql immutable parallel safe as $$ select public.unaccent('public.unaccent', coalesce(t, '')) $$;

-- Tipos ---------------------------------------------------------------
create type public.papel_contribuidor as enum ('autor', 'tradutor', 'organizador');
create type public.tipo_obra as enum ('romance', 'novela', 'conto', 'cronica', 'poesia', 'teatro', 'ensaio');
create type public.status_livro as enum ('rascunho', 'publicado', 'retido');
create type public.variante_capa as enum ('brand', 'deep', 'paper');

-- Autores (e tradutores: a regra dos 70 anos vale para os dois) --------
create table public.autores (
  id               bigint generated always as identity primary key,
  slug             text not null unique,
  nome             text not null,
  nome_ordenacao   text not null,                -- "Assis, Machado de"
  ano_nascimento   smallint,
  ano_morte        smallint,                     -- null = vivo ou desconhecido → bloqueia publicação
  nacionalidade    text,
  bio              text,
  wikidata_id      text unique,                  -- Q-id, fonte do ano de morte
  criado_em        timestamptz not null default now(),
  constraint anos_coerentes check (ano_morte is null or ano_nascimento is null or ano_morte >= ano_nascimento)
);

-- Livros --------------------------------------------------------------
create table public.livros (
  id                  bigint generated always as identity primary key,
  slug                text not null unique,
  titulo              text not null,
  subtitulo           text,
  tipo                public.tipo_obra not null,
  ano_publicacao      smallint,
  idioma_original     text not null default 'pt',
  sinopse             text,
  -- medidas calculadas na carga sobre a grafia ATUALIZADA (decisão do PO)
  palavras            integer not null default 0 check (palavras >= 0),
  minutos_leitura     integer generated always as (greatest(1, ceil(palavras / 200.0))::int) stored, -- 200 ppm
  capitulos_qtd       smallint not null default 0,
  nivel_linguagem     smallint check (nivel_linguagem between 1 and 3), -- 1 fluida · 2 atenta · 3 densa
  flesch_pt           numeric(5,1),              -- Martins et al. (1996)
  pct_vocab_raro      numeric(5,2),              -- % fora da lista de frequência contemporânea
  media_palavras_frase numeric(5,1),
  -- capa gerada pelo design system (lombada com haste #0E0B24)
  capa_variante       public.variante_capa not null default 'brand',
  -- procedência
  fonte               text not null default 'gutenberg',
  fonte_id            text,
  dominio_publico_desde smallint,                -- preenchido por trigger: ano em que a obra entrou em DP no Brasil
  status              public.status_livro not null default 'rascunho',
  busca               tsvector,                  -- mantida por trigger
  criado_em           timestamptz not null default now(),
  atualizado_em       timestamptz not null default now(),
  unique (fonte, fonte_id)
);

create table public.livros_autores (
  livro_id  bigint not null references public.livros(id) on delete cascade,
  autor_id  bigint not null references public.autores(id) on delete restrict,
  papel     public.papel_contribuidor not null default 'autor',
  ordem     smallint not null default 1,
  primary key (livro_id, autor_id, papel)
);

-- Capítulos: as duas grafias lado a lado ------------------------------
create table public.capitulos (
  id               bigint generated always as identity primary key,
  livro_id         bigint not null references public.livros(id) on delete cascade,
  ordem            smallint not null,
  titulo           text,
  texto_atual      text not null,                -- grafia atualizada (padrão no leitor)
  texto_original   text not null,                -- grafia da fonte (opção no leitor)
  palavras         integer not null default 0,
  minutos_leitura  integer generated always as (greatest(1, ceil(palavras / 200.0))::int) stored, -- H24
  unique (livro_id, ordem)
);

-- Descoberta ----------------------------------------------------------
create table public.categorias (
  id     bigint generated always as identity primary key,
  slug   text not null unique,
  nome   text not null,
  ordem  smallint not null default 0
);

create table public.livros_categorias (
  livro_id      bigint not null references public.livros(id) on delete cascade,
  categoria_id  bigint not null references public.categorias(id) on delete cascade,
  primary key (livro_id, categoria_id)
);

create table public.trilhas (
  id         bigint generated always as identity primary key,
  slug       text not null unique,
  titulo     text not null,
  descricao  text,
  ordem      smallint not null default 0,
  publicada  boolean not null default false
);

create table public.trilhas_livros (
  trilha_id  bigint not null references public.trilhas(id) on delete cascade,
  livro_id   bigint not null references public.livros(id) on delete cascade,
  ordem      smallint not null,
  primary key (trilha_id, livro_id),
  unique (trilha_id, ordem)
);

-- Regra dos 70 anos (Lei 9.610/98, art. 41; tradução: art. 7º, XI) -----
-- A obra entra em domínio público em 1º de janeiro do ano seguinte aos 70 anos
-- da morte do ÚLTIMO autor ou tradutor vivo. Sem ano de morte → não calcula → não publica.
create or replace function public.calcular_dominio_publico(p_livro bigint) returns smallint
language sql stable as $$
  select case when bool_or(a.ano_morte is null) then null
              else (max(a.ano_morte) + 71)::smallint end
  from public.livros_autores la
  join public.autores a on a.id = la.autor_id
  where la.livro_id = p_livro and la.papel in ('autor', 'tradutor')
$$;

create or replace function public.trg_livro_antes_salvar() returns trigger
language plpgsql as $$
begin
  new.dominio_publico_desde := public.calcular_dominio_publico(new.id);
  if new.status = 'publicado'
     and (new.dominio_publico_desde is null
          or new.dominio_publico_desde > extract(year from now())) then
    raise exception 'Livro % não está em domínio público no Brasil (DP desde: %)',
      new.slug, coalesce(new.dominio_publico_desde::text, 'desconhecido');
  end if;
  new.busca := setweight(to_tsvector('portuguese', public.sem_acento(new.titulo)), 'A')
            || setweight(to_tsvector('portuguese', public.sem_acento(coalesce(new.subtitulo, ''))), 'B')
            || setweight(to_tsvector('portuguese', public.sem_acento(coalesce(new.sinopse, ''))), 'C');
  new.atualizado_em := now();
  return new;
end $$;

create trigger livro_antes_salvar before insert or update on public.livros
  for each row execute function public.trg_livro_antes_salvar();

-- Índices -------------------------------------------------------------
create index livros_busca_idx       on public.livros using gin (busca);
create index livros_titulo_trgm_idx on public.livros using gin (public.sem_acento(titulo) gin_trgm_ops);
create index autores_nome_trgm_idx  on public.autores using gin (public.sem_acento(nome) gin_trgm_ops);
create index livros_status_idx      on public.livros (status, minutos_leitura, nivel_linguagem);
create index livros_autores_autor_idx on public.livros_autores (autor_id);
create index capitulos_livro_idx    on public.capitulos (livro_id, ordem);

-- Vitrine: o que o app lê (já filtra publicados e devolve o nome do autor) ----
create or replace view public.vitrine_livros with (security_invoker = true) as
select l.id, l.slug, l.titulo, l.subtitulo, l.tipo, l.ano_publicacao, l.sinopse,
       l.minutos_leitura, l.capitulos_qtd, l.nivel_linguagem, l.capa_variante,
       string_agg(a.nome, ', ' order by la.ordem) filter (where la.papel = 'autor')    as autores,
       string_agg(a.nome, ', ' order by la.ordem) filter (where la.papel = 'tradutor') as tradutores,
       (l.minutos_leitura <= 15) as leitura_curta   -- H21
from public.livros l
join public.livros_autores la on la.livro_id = l.id
join public.autores a on a.id = la.autor_id
where l.status = 'publicado'
group by l.id;

-- Busca (H02): título, autor ou tema, sem acento -----------------------
create or replace function public.buscar_livros(q text, p_nivel smallint default null, p_max_minutos int default null)
returns setof public.vitrine_livros
language sql stable security invoker as $$
  select v.* from public.vitrine_livros v
  join public.livros l on l.id = v.id
  where (q is null or q = ''
         or l.busca @@ websearch_to_tsquery('portuguese', public.sem_acento(q))
         or public.sem_acento(l.titulo) % public.sem_acento(q)
         or exists (select 1 from public.livros_autores la join public.autores a on a.id = la.autor_id
                    where la.livro_id = l.id and public.sem_acento(a.nome) % public.sem_acento(q))
         or exists (select 1 from public.livros_categorias lc join public.categorias c on c.id = lc.categoria_id
                    where lc.livro_id = l.id and public.sem_acento(c.nome) ilike '%' || public.sem_acento(q) || '%'))
    and (p_nivel is null or v.nivel_linguagem = p_nivel)
    and (p_max_minutos is null or v.minutos_leitura <= p_max_minutos)
  order by ts_rank(l.busca, websearch_to_tsquery('portuguese', public.sem_acento(coalesce(q, '')))) desc, v.titulo
$$;

-- Acesso (RLS): leitura pública do que está publicado; sem escrita pelo app ----
alter table public.autores           enable row level security;
alter table public.livros            enable row level security;
alter table public.livros_autores    enable row level security;
alter table public.capitulos         enable row level security;
alter table public.categorias        enable row level security;
alter table public.livros_categorias enable row level security;
alter table public.trilhas           enable row level security;
alter table public.trilhas_livros    enable row level security;

create policy "livros publicados são públicos" on public.livros
  for select using (status = 'publicado');
create policy "capítulos de livros publicados" on public.capitulos
  for select using (exists (select 1 from public.livros l where l.id = livro_id and l.status = 'publicado'));
create policy "vínculos de livros publicados" on public.livros_autores
  for select using (exists (select 1 from public.livros l where l.id = livro_id and l.status = 'publicado'));
create policy "autores com obra publicada" on public.autores
  for select using (exists (select 1 from public.livros_autores la join public.livros l on l.id = la.livro_id
                            where la.autor_id = autores.id and l.status = 'publicado'));
create policy "categorias são públicas" on public.categorias for select using (true);
create policy "categorias de livros publicados" on public.livros_categorias
  for select using (exists (select 1 from public.livros l where l.id = livro_id and l.status = 'publicado'));
create policy "trilhas publicadas" on public.trilhas for select using (publicada);
create policy "itens de trilhas publicadas" on public.trilhas_livros
  for select using (exists (select 1 from public.trilhas t where t.id = trilha_id and t.publicada)
                    and exists (select 1 from public.livros l where l.id = livro_id and l.status = 'publicado'));

-- Permissões explícitas (o Supabase já concede por padrão; aqui fica documentado).
grant usage on schema public to anon, authenticated;
grant select on public.autores, public.livros, public.livros_autores, public.capitulos,
  public.categorias, public.livros_categorias, public.trilhas, public.trilhas_livros,
  public.vitrine_livros to anon, authenticated;
grant execute on function public.buscar_livros(text, smallint, int), public.sem_acento(text) to anon, authenticated;
