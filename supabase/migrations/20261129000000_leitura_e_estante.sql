-- BookShelf · Sprints 3 e 4 · Leitura, progresso e estante (H04, H05, H07, H11, H24)
-- Cada leitora só vê e altera os próprios dados. O master lê tudo (métricas).
-- Funciona também com login anônimo do Supabase: "Salve seu lugar" converte a conta
-- anônima em conta com e-mail/Google sem perder o progresso (o user_id é o mesmo).

create type public.estado_estante as enum ('quero_ler', 'lendo', 'lido');
create type public.tema_leitor as enum ('claro', 'escuro', 'sepia');
create type public.grafia_leitor as enum ('atual', 'original');

-- Estante (H07) --------------------------------------------------------
create table public.estante (
  user_id       uuid not null references auth.users(id) on delete cascade,
  livro_id      bigint not null references public.livros(id) on delete cascade,
  estado        public.estado_estante not null default 'quero_ler',
  adicionado_em timestamptz not null default now(),
  iniciado_em   timestamptz,
  terminado_em  timestamptz,
  primary key (user_id, livro_id)
);
create index estante_user_estado_idx on public.estante (user_id, estado, adicionado_em desc);

-- Progresso: um registro por leitora e livro, o "você parou aqui" (H04) -----
create table public.progresso (
  user_id      uuid not null references auth.users(id) on delete cascade,
  livro_id     bigint not null references public.livros(id) on delete cascade,
  capitulo_id  bigint not null references public.capitulos(id) on delete cascade,
  posicao      numeric(6,5) not null default 0 check (posicao between 0 and 1), -- dentro do capítulo
  pct_livro    numeric(6,5) not null default 0 check (pct_livro between 0 and 1),
  lido_em      timestamptz not null default now(),  -- relógio do aparelho que leu
  atualizado_em timestamptz not null default now(),
  primary key (user_id, livro_id)
);

-- Entre aparelhos vale a leitura mais recente: um envio atrasado (celular que
-- estava sem rede) não sobrescreve um ponto mais novo vindo de outro aparelho.
create or replace function public.trg_progresso_mais_recente() returns trigger
language plpgsql as $$
begin
  if tg_op = 'UPDATE' and new.lido_em < old.lido_em then
    return null;  -- descarta silenciosamente o envio antigo
  end if;
  if not exists (select 1 from public.capitulos c where c.id = new.capitulo_id and c.livro_id = new.livro_id) then
    raise exception 'Capítulo % não pertence ao livro %', new.capitulo_id, new.livro_id;
  end if;
  new.atualizado_em := now();
  return new;
end $$;
create trigger progresso_mais_recente before insert or update on public.progresso
  for each row execute function public.trg_progresso_mais_recente();

-- Progresso move a estante: abrir = "lendo"; chegar ao fim = "lido" (celebração).
create or replace function public.trg_progresso_estante() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.estante (user_id, livro_id, estado, iniciado_em)
  values (new.user_id, new.livro_id, 'lendo', now())
  on conflict (user_id, livro_id) do update
    set estado = case when public.estante.estado = 'lido' then 'lido'::public.estado_estante
                      else 'lendo'::public.estado_estante end,
        iniciado_em = coalesce(public.estante.iniciado_em, now());
  if new.pct_livro >= 0.995 then
    update public.estante set estado = 'lido', terminado_em = coalesce(terminado_em, now())
    where user_id = new.user_id and livro_id = new.livro_id;
  end if;
  return null;
end $$;
create trigger progresso_estante after insert or update on public.progresso
  for each row execute function public.trg_progresso_estante();

-- Sessões de leitura: base da métrica-norte e do tempo de leitura -----------
create table public.sessoes_leitura (
  id             bigint generated always as identity primary key,
  user_id        uuid not null references auth.users(id) on delete cascade,
  livro_id       bigint not null references public.livros(id) on delete cascade,
  inicio         timestamptz not null,
  fim            timestamptz not null,
  segundos       integer generated always as (extract(epoch from (fim - inicio))::int) stored,
  palavras_lidas integer not null default 0 check (palavras_lidas >= 0),
  capitulo_inicio bigint references public.capitulos(id) on delete set null,
  capitulo_fim    bigint references public.capitulos(id) on delete set null,
  dispositivo    text check (dispositivo in ('celular', 'tablet', 'desktop', 'e-reader')),
  modo_foco      boolean not null default false,  -- H11
  constraint sessao_coerente check (fim >= inicio and fim - inicio <= interval '6 hours')
);
create index sessoes_user_idx on public.sessoes_leitura (user_id, inicio desc);
create index sessoes_mes_idx  on public.sessoes_leitura (inicio);

-- Preferências do leitor (H05, H24): seguem a leitora entre aparelhos --------
create table public.preferencias_leitor (
  user_id        uuid primary key references auth.users(id) on delete cascade,
  tema           public.tema_leitor not null default 'claro',
  tamanho_fonte  smallint not null default 19 check (tamanho_fonte between 14 and 38), -- até 200%
  alto_contraste boolean not null default false,
  grafia         public.grafia_leitor not null default 'atual',  -- decisão do PO
  modo_foco      boolean not null default false,
  atualizado_em  timestamptz not null default now()
);

-- "Continuar de onde parei" pronto para a tela Início ------------------------
create or replace view public.continuar_lendo with (security_invoker = true) as
select p.user_id, p.livro_id, v.slug, v.titulo, v.autores, v.capa_variante,
       p.capitulo_id, c.ordem as capitulo_ordem, c.titulo as capitulo_titulo, p.posicao,
       round(p.pct_livro * 100)::int as pct,
       greatest(1, ceil(v.minutos_leitura * (1 - p.pct_livro)))::int as minutos_restantes,
       p.lido_em
from public.progresso p
join public.vitrine_livros v on v.id = p.livro_id
join public.capitulos c on c.id = p.capitulo_id
join public.estante e on e.user_id = p.user_id and e.livro_id = p.livro_id and e.estado = 'lendo';

-- Métrica-norte: livros terminados por leitora ativa por mês (o master vê todas; a leitora, só as próprias) --
create or replace view public.metrica_norte with (security_invoker = true) as
with ativas as (
  select date_trunc('month', inicio)::date as mes, count(distinct user_id) as leitoras_ativas
  from public.sessoes_leitura group by 1
), terminados as (
  select date_trunc('month', terminado_em)::date as mes, count(*) as livros_terminados
  from public.estante where estado = 'lido' and terminado_em is not null group by 1
)
select a.mes, a.leitoras_ativas, coalesce(t.livros_terminados, 0) as livros_terminados,
       round(coalesce(t.livros_terminados, 0)::numeric / nullif(a.leitoras_ativas, 0), 2) as livros_por_leitora
from ativas a left join terminados t using (mes)
order by a.mes;

-- Acesso ---------------------------------------------------------------
alter table public.estante             enable row level security;
alter table public.progresso           enable row level security;
alter table public.sessoes_leitura     enable row level security;
alter table public.preferencias_leitor enable row level security;

do $$
declare t text;
begin
  foreach t in array array['estante', 'progresso', 'sessoes_leitura', 'preferencias_leitor'] loop
    execute format('create policy "leitora gerencia os próprios dados" on public.%I
                      for all to authenticated
                      using (user_id = auth.uid()) with check (user_id = auth.uid())', t);
    execute format('create policy "master lê tudo" on public.%I
                      for select to authenticated using (public.is_admin())', t);
    execute format('grant select, insert, update, delete on public.%I to authenticated', t);
  end loop;
end $$;
-- Sessão registrada não se edita pela leitora (evita inflar a métrica): só inserir e apagar.
revoke update on public.sessoes_leitura from authenticated;

grant select on public.continuar_lendo to authenticated;
grant select on public.metrica_norte to authenticated;
