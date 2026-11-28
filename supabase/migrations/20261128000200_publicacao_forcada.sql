-- BookShelf · Publicação forçada pelo master (decisão do PO, 28/11/2026)
-- O master pode publicar uma obra fora da regra dos 70 anos, desde que marque
-- publicacao_forcada e escreva o motivo. Fica registrado quem forçou e quando.
-- Ninguém mais força: nem leitoras, nem o script de carga.

alter table public.livros
  add column publicacao_forcada  boolean not null default false,
  add column motivo_forcada      text,
  add column forcada_por         uuid,
  add column forcada_em          timestamptz,
  add constraint forcada_tem_motivo
    check (not publicacao_forcada or length(trim(coalesce(motivo_forcada, ''))) >= 10);

create or replace function public.trg_livro_antes_salvar() returns trigger
language plpgsql as $$
begin
  new.dominio_publico_desde := public.calcular_dominio_publico(new.id);

  if new.publicacao_forcada and not public.is_admin() then
    raise exception 'Só o acesso master pode forçar a publicação';
  end if;
  if new.publicacao_forcada and (tg_op = 'INSERT' or not old.publicacao_forcada) then
    new.forcada_por := auth.uid();
    new.forcada_em  := now();
  end if;

  if new.status = 'publicado'
     and not new.publicacao_forcada
     and (new.dominio_publico_desde is null
          or new.dominio_publico_desde > extract(year from now())) then
    raise exception 'Livro % não está em domínio público no Brasil (DP desde: %). O master pode forçar com publicacao_forcada e motivo_forcada.',
      new.slug, coalesce(new.dominio_publico_desde::text, 'desconhecido');
  end if;

  new.busca := setweight(to_tsvector('portuguese', public.sem_acento(new.titulo)), 'A')
            || setweight(to_tsvector('portuguese', public.sem_acento(coalesce(new.subtitulo, ''))), 'B')
            || setweight(to_tsvector('portuguese', public.sem_acento(coalesce(new.sinopse, ''))), 'C');
  new.atualizado_em := now();
  return new;
end $$;
