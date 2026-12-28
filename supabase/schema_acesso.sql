-- =====================================================================================
-- Rowstream · atualização schema_acesso.sql
-- UMA CONTA, UM SISTEMA: o Rowstream e o Obras dividem o mesmo projeto Supabase (o mesmo Auth),
-- mas uma pessoa só pode ser de um dos dois. A equipe DED AI (super admin de qualquer um
-- dos dois) é a exceção.
--
--   · Virar membro de uma organização do Rowstream é recusado se a conta já é do Obras
--     (gatilho em membros: vale para o convite, o worker e qualquer outro caminho).
--   · convidar() recusa, logo de cara, um e-mail que já tem conta em outro sistema.
--   · tem_acesso_hub(): o painel e o app chamam depois do login; false = encerra a sessão.
--   O lado do Obras tem a regra espelhada (no repositório do Obras).
--
-- Rode DEPOIS do schema_alertas.sql. Pode rodar de novo sem apagar dados.
-- =====================================================================================

set search_path = "rowstream", public, extensions;

-- A conta é do Obras? (dinâmico: num banco sem o Obras, como o de testes, nunca é)
create or replace function "rowstream"._conta_do_obras(uid uuid) returns boolean
language plpgsql stable security definer set search_path = "rowstream", public as $$
declare achou boolean := false;
begin
  if uid is null then return false; end if;
  if to_regclass('public.membros') is not null then
    execute 'select exists (select 1 from public.membros where user_id = $1)' into achou using uid;
    if achou then return true; end if;
  end if;
  return false;
end $$;

-- Equipe DED AI: super admin do Rowstream ou do Obras
create or replace function "rowstream"._equipe_ded_ai(uid uuid) returns boolean
language plpgsql stable security definer set search_path = "rowstream", public as $$
declare achou boolean := false;
begin
  if exists (select 1 from "rowstream".super_admins where user_id = uid) then return true; end if;
  if to_regclass('public.super_admins') is not null then
    execute 'select exists (select 1 from public.super_admins where user_id = $1)' into achou using uid;
  end if;
  return achou;
end $$;

-- Para o painel e o app: esta conta pode usar o Rowstream?
create or replace function "rowstream".tem_acesso_hub() returns boolean
language sql stable security definer set search_path = "rowstream", public as $$
  select auth.uid() is not null and (
    exists (select 1 from "rowstream".super_admins where user_id = auth.uid())
    or (exists (select 1 from "rowstream".membros where user_id = auth.uid())
        and not "rowstream"._conta_do_obras(auth.uid())));
$$;

-- Gatilho: ninguém vira membro do Rowstream sendo do Obras (fora a equipe DED AI)
create or replace function "rowstream".uma_conta_um_sistema() returns trigger
language plpgsql security definer set search_path = "rowstream", public as $$
begin
  if "rowstream"._conta_do_obras(new.user_id) and not "rowstream"._equipe_ded_ai(new.user_id) then
    raise exception 'Este e-mail já tem conta no Obras. Para o Rowstream, use outro e-mail.' using errcode = '23514';
  end if;
  return new;
end $$;
drop trigger if exists uma_conta_um_sistema on "rowstream".membros;
create trigger uma_conta_um_sistema before insert or update of user_id on "rowstream".membros
  for each row execute function "rowstream".uma_conta_um_sistema();

-- Convite: recusa logo um e-mail que já tem conta em outro sistema da DED AI
create or replace function "rowstream".convidar(p_organizacao uuid, p_email text, p_papel text, p_nome text default '')
returns uuid language plpgsql security definer set search_path = "rowstream", public as $$
declare uid uuid;
begin
  if p_papel not in ('admin','tech_lead','desenvolvedor','qa') then raise exception 'Papel inválido.'; end if;
  if not "rowstream".pode_gerir_papel(p_organizacao, p_papel) then raise exception 'Sem permissão.'; end if;
  select id into uid from auth.users where lower(email) = lower(trim(p_email));
  if uid is not null and "rowstream"._conta_do_obras(uid) and not "rowstream"._equipe_ded_ai(uid) then
    raise exception 'Este e-mail já tem conta no Obras. Para o Rowstream, use outro e-mail.';
  end if;
  return "rowstream".pedir_tarefa_interna(p_organizacao, 'convidar_usuario',
    jsonb_build_object('email', lower(trim(p_email)), 'papel', p_papel, 'nome', p_nome));
end $$;

revoke execute on function "rowstream"._conta_do_obras(uuid) from public, anon, authenticated;
revoke execute on function "rowstream"._equipe_ded_ai(uuid) from public, anon, authenticated;
revoke execute on function "rowstream".uma_conta_um_sistema() from public, anon, authenticated;
revoke execute on function "rowstream".tem_acesso_hub() from public, anon;
grant execute on function "rowstream".tem_acesso_hub() to authenticated;
revoke execute on function "rowstream".convidar(uuid, text, text, text) from public, anon;
grant execute on function "rowstream".convidar(uuid, text, text, text) to authenticated;

notify pgrst, 'reload schema';
