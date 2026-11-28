-- BookShelf · Acesso master (PO)
-- Quem tem app_metadata.role = 'admin' no Supabase Auth lê e escreve tudo no acervo,
-- inclusive rascunhos. app_metadata só pode ser alterado com a service role
-- (painel do Supabase ou servidor), nunca pelo próprio usuário no app.
-- A regra dos 70 anos continua valendo para PUBLICAR, também para o master:
-- ele pode inserir qualquer obra como rascunho ou retida, mas o banco não deixa
-- publicar o que não está em domínio público no Brasil.

create or replace function public.is_admin() returns boolean
language sql stable security definer set search_path = '' as $$
  select coalesce((auth.jwt() -> 'app_metadata' ->> 'role') = 'admin', false)
$$;
grant execute on function public.is_admin() to anon, authenticated;

do $$
declare t text;
begin
  foreach t in array array['autores','livros','livros_autores','capitulos','categorias',
                           'livros_categorias','trilhas','trilhas_livros'] loop
    execute format('create policy "master gerencia %1$s" on public.%1$I
                      for all to authenticated
                      using (public.is_admin()) with check (public.is_admin())', t);
    execute format('grant insert, update, delete on public.%I to authenticated', t);
  end loop;
end $$;
