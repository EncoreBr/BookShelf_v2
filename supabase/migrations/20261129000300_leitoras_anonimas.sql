-- BookShelf · Revisão das regras de acesso para login anônimo (29/11/2026)
-- No Supabase, quem entra anonimamente também é "authenticated"; o que diferencia é
-- o campo is_anonymous do JWT. Revisão:
--   · Catálogo: leitura pública; não muda.
--   · Estante, progresso, sessões e preferências: a leitora anônima gerencia só os próprios
--     dados (user_id = auth.uid()). É o desejado: "Salve seu lugar" converte a conta e
--     mantém o mesmo user_id.
--   · Master: depende de app_metadata.role, que só a service role grava. Um anônimo nunca é master.
-- O que muda aqui: a métrica-norte separa leitoras com conta de anônimas, para que
-- contas descartáveis não inflem o número.

create or replace function public.is_anonima() returns boolean
language sql stable security definer set search_path = '' as $$
  select coalesce((auth.jwt() ->> 'is_anonymous')::boolean, false)
$$;
grant execute on function public.is_anonima() to anon, authenticated;

alter table public.sessoes_leitura
  add column anonima boolean not null default public.is_anonima();

-- O master nunca é anônimo (defesa extra, caso app_metadata seja mal configurado).
create or replace function public.is_admin() returns boolean
language sql stable security definer set search_path = '' as $$
  select coalesce((auth.jwt() -> 'app_metadata' ->> 'role') = 'admin', false)
     and not coalesce((auth.jwt() ->> 'is_anonymous')::boolean, false)
$$;

drop view if exists public.metrica_norte;
create view public.metrica_norte with (security_invoker = true) as
with ativas as (
  select date_trunc('month', inicio)::date as mes,
         count(distinct user_id) filter (where not anonima) as leitoras_com_conta,
         count(distinct user_id) filter (where anonima)     as leitoras_anonimas
  from public.sessoes_leitura group by 1
), terminados as (
  select date_trunc('month', e.terminado_em)::date as mes,
         count(*) filter (where s.user_id is not null) as terminados_com_conta,
         count(*) as terminados_total
  from public.estante e
  left join lateral (select user_id from public.sessoes_leitura x
                     where x.user_id = e.user_id and not x.anonima limit 1) s on true
  where e.estado = 'lido' and e.terminado_em is not null group by 1
)
select a.mes, a.leitoras_com_conta, a.leitoras_anonimas,
       coalesce(t.terminados_com_conta, 0) as livros_terminados_com_conta,
       coalesce(t.terminados_total, 0)     as livros_terminados_total,
       round(coalesce(t.terminados_com_conta, 0)::numeric / nullif(a.leitoras_com_conta, 0), 2) as livros_por_leitora  -- métrica-norte
from ativas a left join terminados t using (mes)
order by a.mes;
grant select on public.metrica_norte to authenticated;
