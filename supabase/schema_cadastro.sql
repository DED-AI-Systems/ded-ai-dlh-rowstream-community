-- =====================================================================================
-- Rowstream · schema_cadastro.sql
-- Cadastro self-service na nuvem (rowstream.com.br/app/criar-conta): quem cria a conta pelo Rowstream
-- (metadado sistema = 'hub') ganha na hora uma organização no plano Teste (14 dias) e vira o admin.
-- Guarda o aceite dos Termos de Uso, da Política de Privacidade e do DPA (versão e data).
-- Fora da nuvem (instalação própria) não faz nada: lá não há cadastro aberto.
-- Contas do Obras (mesmo Supabase) nunca ganham organização no Rowstream.
-- =====================================================================================

set search_path = "rowstream", public, extensions;

create table if not exists "rowstream".aceites_termos (
  id          bigserial primary key,
  user_id     uuid not null references auth.users(id) on delete cascade,
  documento   text not null check (documento in ('termos','privacidade','dpa')),
  versao      text not null,
  aceito_em   timestamptz not null default now(),
  origem      text not null default 'cadastro'
);
create index if not exists aceites_termos_user on "rowstream".aceites_termos (user_id);
alter table "rowstream".aceites_termos enable row level security;
drop policy if exists aceites_ler on "rowstream".aceites_termos;
create policy aceites_ler on "rowstream".aceites_termos for select to authenticated
  using (user_id = auth.uid() or "rowstream".eh_super_admin());

create or replace function "rowstream".cadastro_hub() returns trigger
language plpgsql security definer set search_path = "rowstream", public as $$
declare
  meta jsonb := coalesce(to_jsonb(new) -> 'raw_user_meta_data', '{}');
  empresa text := left(trim(coalesce(meta->>'empresa', '')), 120);
  nome text := left(trim(coalesce(meta->>'nome', '')), 120);
  versao text := coalesce(nullif(meta->>'termos', ''), '1.0');
  org uuid;
begin
  if meta->>'sistema' is distinct from 'hub' or "rowstream".edicao() <> 'cloud' then return new; end if;
  if empresa = '' then return new; end if;
  begin
    if "rowstream"._conta_do_obras(new.id) then return new; end if;
    if exists (select 1 from "rowstream".membros where user_id = new.id) then return new; end if;
    insert into "rowstream".organizacoes (nome, plano_id, status, teste_ate)
      values (empresa, 'teste', 'teste', current_date + 14) returning id into org;
    insert into "rowstream".membros (organizacao_id, user_id, papel, nome, email)
      values (org, new.id, 'admin', nome, coalesce(new.email, ''));
    insert into "rowstream".aceites_termos (user_id, documento, versao)
      select new.id, d, versao from unnest(array['termos','privacidade','dpa']) d;
  exception when others then
    -- O cadastro do login nunca falha por causa do Rowstream: a conta fica sem organização e a equipe vê o aviso.
    raise warning 'cadastro_hub: não criei a organização de %: %', new.email, sqlerrm;
  end;
  return new;
end $$;
revoke execute on function "rowstream".cadastro_hub() from public, anon, authenticated;

-- Gatilho em auth.users (o mesmo padrão "handle_new_user" do Supabase). Sem permissão no schema auth
-- (instalação própria com usuário restrito), segue sem ele: lá o cadastro é só por convite.
do $$ begin
  drop trigger if exists hub_cadastro on auth.users;
  create trigger hub_cadastro after insert on auth.users
    for each row execute function "rowstream".cadastro_hub();
exception when insufficient_privilege then
  raise notice 'Sem permissão para criar o gatilho de cadastro em auth.users: cadastro aberto desligado.';
end $$;
