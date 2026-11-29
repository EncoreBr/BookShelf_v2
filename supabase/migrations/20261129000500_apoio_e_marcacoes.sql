-- BookShelf · Sprint 5 · Apoio de leitura (H09, H10) e marcações (H08)
-- apoio_leitura: glossário, trechos difíceis, contexto e síntese gerados pelo revisor de IA
--   (scripts/revisor), um registro por capítulo. Leitura pública nos livros publicados;
--   só o service role (automação) e o master escrevem.
-- marcacoes: trechos destacados pela leitora, com nota opcional. Cada leitora só vê as suas.

create table public.apoio_leitura (
  capitulo_id        bigint primary key references public.capitulos(id) on delete cascade,
  livro_id           bigint not null references public.livros(id) on delete cascade,
  glossario          jsonb not null default '[]'::jsonb,   -- [{termo, sentido}]
  dificuldades       jsonb not null default '[]'::jsonb,   -- [{trecho, explicacao}]
  contexto           text,
  sintese            text,
  leitura_facilitada text,                                  -- só livros de nível 3 (densos)
  avisos             jsonb not null default '[]'::jsonb,   -- para o PO; não aparece no app
  modelo             text not null,
  prompt_versao      text not null,
  hash_texto         text not null,                         -- refaz o apoio se o capítulo mudar
  gerado_em          timestamptz not null default now(),
  revisado_por_po    boolean not null default false,
  oculto             boolean not null default false,        -- o master esconde um apoio ruim sem apagar
  check (jsonb_typeof(glossario) = 'array' and jsonb_typeof(dificuldades) = 'array' and jsonb_typeof(avisos) = 'array')
);
create index apoio_livro_idx on public.apoio_leitura (livro_id);

alter table public.apoio_leitura enable row level security;
create policy "apoio de livros publicados" on public.apoio_leitura
  for select using (not oculto and exists (select 1 from public.livros l where l.id = livro_id and l.status = 'publicado'));
create policy "master gerencia o apoio" on public.apoio_leitura
  for all to authenticated using (public.is_admin()) with check (public.is_admin());
grant select on public.apoio_leitura to anon, authenticated;
grant insert, update, delete on public.apoio_leitura to authenticated;
-- a leitora não precisa ver os avisos internos nem metadados de geração
revoke select on public.apoio_leitura from anon, authenticated;
grant select (capitulo_id, livro_id, glossario, dificuldades, contexto, sintese, leitura_facilitada, oculto)
  on public.apoio_leitura to anon, authenticated;

-- Marcações -----------------------------------------------------------------
create type public.cor_marcacao as enum ('marca', 'nota');  -- uma cor só (design system); 'nota' = com comentário

create table public.marcacoes (
  id           bigint generated always as identity primary key,
  user_id      uuid not null references auth.users(id) on delete cascade,
  livro_id     bigint not null references public.livros(id) on delete cascade,
  capitulo_id  bigint not null references public.capitulos(id) on delete cascade,
  inicio       integer not null check (inicio >= 0),      -- posição no texto_atual (caracteres)
  fim          integer not null,
  trecho       text not null check (char_length(trecho) between 1 and 2000),
  nota         text check (char_length(nota) <= 2000),
  criado_em    timestamptz not null default now(),
  atualizado_em timestamptz not null default now(),
  check (fim > inicio)
);
create index marcacoes_user_livro_idx on public.marcacoes (user_id, livro_id, capitulo_id, inicio);

create or replace function public.trg_marcacao_coerente() returns trigger
language plpgsql as $$
begin
  if not exists (select 1 from public.capitulos c where c.id = new.capitulo_id and c.livro_id = new.livro_id) then
    raise exception 'Capítulo % não pertence ao livro %', new.capitulo_id, new.livro_id;
  end if;
  new.atualizado_em := now();
  return new;
end $$;
create trigger marcacao_coerente before insert or update on public.marcacoes
  for each row execute function public.trg_marcacao_coerente();

alter table public.marcacoes enable row level security;
create policy "leitora gerencia as próprias marcações" on public.marcacoes
  for all to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());
grant select, insert, update, delete on public.marcacoes to authenticated;
