-- =====================================================================================
-- Rowstream · schema_licencas.sql
-- Check-in das instalações próprias: cada instalação avisa o Rowstream Cloud quando a licença é
-- ativada e uma vez por dia (versão e contadores de uso). O Community manda só a versão, sem
-- identificar o cliente, e pode desligar (HUB_CHECKIN=desligado).
-- Nunca chegam aqui dados integrados, nomes de tabelas, credenciais ou dados pessoais.
-- Só o Rowstream Cloud recebe check-ins; numa instalação própria as funções respondem "ignorado".
-- Painel: Licenças (super admin).
-- =====================================================================================

set search_path = "HubDedAI", public, extensions;

create table if not exists "HubDedAI".instalacoes (
  instancia_id    uuid primary key,          -- gerado na instalação, sem relação com o cliente
  licenca_hash    text,                      -- sha256 da chave; null = Community
  cliente         text,
  plano           text not null default 'community',
  expira_em       date,
  versao          text not null default '',
  primeira_vez    timestamptz not null default now(),
  ativada_em      timestamptz,
  ultimo_contato  timestamptz not null default now(),
  contatos        integer not null default 1,
  contadores      jsonb not null default '{}',
  origem          text not null default 'automatica' check (origem in ('automatica', 'manual'))
);
create index if not exists instalacoes_licenca on "HubDedAI".instalacoes (licenca_hash);

create table if not exists "HubDedAI".instalacoes_eventos (
  id            bigserial primary key,
  instancia_id  uuid not null references "HubDedAI".instalacoes(instancia_id) on delete cascade,
  evento        text not null check (evento in ('ativacao', 'diario', 'manual')),
  versao        text not null default '',
  contadores    jsonb not null default '{}',
  criado_em     timestamptz not null default now()
);
create index if not exists instalacoes_eventos_inst on "HubDedAI".instalacoes_eventos (instancia_id, criado_em desc);

alter table "HubDedAI".instalacoes enable row level security;
alter table "HubDedAI".instalacoes_eventos enable row level security;
revoke all on "HubDedAI".instalacoes, "HubDedAI".instalacoes_eventos from public, anon, authenticated;
grant select on "HubDedAI".instalacoes, "HubDedAI".instalacoes_eventos to authenticated;
drop policy if exists instalacoes_ler on "HubDedAI".instalacoes;
create policy instalacoes_ler on "HubDedAI".instalacoes for select to authenticated using ("HubDedAI".eh_super_admin());
drop policy if exists instalacoes_eventos_ler on "HubDedAI".instalacoes_eventos;
create policy instalacoes_eventos_ler on "HubDedAI".instalacoes_eventos for select to authenticated using ("HubDedAI".eh_super_admin());

-- Valida e grava um check-in. Campos desconhecidos são ignorados; contadores só os números conhecidos.
create or replace function "HubDedAI"._checkin(p jsonb, p_origem text) returns jsonb
language plpgsql security definer set search_path = "HubDedAI", public as $$
declare
  inst uuid;
  ev text := coalesce(p->>'evento', 'diario');
  hash text := nullif(lower(trim(coalesce(p->>'licenca_hash', ''))), '');
  plano text := coalesce(nullif(p->>'plano', ''), 'community');
  versao text := left(coalesce(p->>'versao', ''), 40);
  cont jsonb := '{}';
  k text;
  ult timestamptz;
begin
  if "HubDedAI".edicao() <> 'cloud' then return jsonb_build_object('ok', false, 'motivo', 'ignorado'); end if;
  if p is null or jsonb_typeof(p) <> 'object' or length(p::text) > 4000 then
    raise exception 'check-in inválido' using errcode = '22023';
  end if;
  begin inst := (p->>'instancia_id')::uuid; exception when others then inst := null; end;
  if inst is null then raise exception 'check-in sem instancia_id' using errcode = '22023'; end if;
  if p_origem = 'manual' then ev := 'manual';
  elsif ev not in ('ativacao', 'diario') then raise exception 'evento inválido' using errcode = '22023'; end if;
  if hash is not null and hash !~ '^[0-9a-f]{64}$' then raise exception 'licenca_hash inválido' using errcode = '22023'; end if;
  if plano not in ('community', 'essencial', 'profissional', 'empresa') then plano := 'community'; end if;
  if hash is null then plano := 'community'; end if;
  -- Community: anônimo, sem contadores. Licenciado: só os contadores conhecidos, inteiros.
  if hash is not null and jsonb_typeof(p->'contadores') = 'object' then
    foreach k in array array['organizacoes', 'usuarios', 'conexoes', 'execucoes_24h'] loop
      if jsonb_typeof(p->'contadores'->k) = 'number' then
        cont := cont || jsonb_build_object(k, least(greatest((p->'contadores'->>k)::numeric, 0), 10000000)::bigint);
      end if;
    end loop;
  end if;

  select ultimo_contato into ult from "HubDedAI".instalacoes where instancia_id = inst;
  -- Contra repetição: um contato a cada 10 minutos por instalação (a ativação sempre entra).
  if ult is not null and ult > now() - interval '10 minutes' and ev = 'diario' then
    return jsonb_build_object('ok', true, 'motivo', 'repetido');
  end if;

  insert into "HubDedAI".instalacoes as i (instancia_id, licenca_hash, cliente, plano, expira_em, versao,
                                            ativada_em, contadores, origem)
  values (inst, hash, case when hash is null then null else left(nullif(trim(p->>'cliente'), ''), 120) end, plano,
          case when hash is not null and (p->>'expira_em') ~ '^\d{4}-\d{2}-\d{2}$' then (p->>'expira_em')::date end,
          versao, case when ev in ('ativacao', 'manual') then now() end, cont, p_origem)
  on conflict (instancia_id) do update set
    licenca_hash = excluded.licenca_hash, cliente = excluded.cliente, plano = excluded.plano,
    expira_em = excluded.expira_em, versao = excluded.versao, ultimo_contato = now(),
    contatos = i.contatos + 1, contadores = excluded.contadores, origem = excluded.origem,
    ativada_em = case when ev in ('ativacao', 'manual') or i.licenca_hash is distinct from excluded.licenca_hash
                      then now() else i.ativada_em end;

  -- Histórico: guarda a ativação e um contato por dia (os outros só atualizam o resumo acima).
  if ev <> 'diario' or not exists (select 1 from "HubDedAI".instalacoes_eventos
                                    where instancia_id = inst and criado_em > now() - interval '20 hours') then
    insert into "HubDedAI".instalacoes_eventos (instancia_id, evento, versao, contadores) values (inst, ev, versao, cont);
  end if;
  delete from "HubDedAI".instalacoes_eventos where instancia_id = inst and criado_em < now() - interval '400 days';
  return jsonb_build_object('ok', true);
end $$;
revoke execute on function "HubDedAI"._checkin(jsonb, text) from public, anon, authenticated;

-- Chamado pelas instalações (sem login, pela chave pública do Rowstream Cloud).
create or replace function "HubDedAI".registrar_checkin(p jsonb) returns jsonb
language sql security definer set search_path = "HubDedAI", public as $$
  select "HubDedAI"._checkin(p, 'automatica');
$$;
revoke execute on function "HubDedAI".registrar_checkin(jsonb) from public;
grant execute on function "HubDedAI".registrar_checkin(jsonb) to anon, authenticated;

-- Ativação manual (cliente sem acesso à internet): o super admin cola o relatório gerado por
-- "hub licenca relatorio" na tela Licenças.
create or replace function "HubDedAI".registrar_checkin_manual(p jsonb) returns jsonb
language plpgsql security definer set search_path = "HubDedAI", public as $$
begin
  if not "HubDedAI".eh_super_admin() then raise exception 'só a equipe DED AI' using errcode = '42501'; end if;
  return "HubDedAI"._checkin(p, 'manual');
end $$;
revoke execute on function "HubDedAI".registrar_checkin_manual(jsonb) from public, anon;
grant execute on function "HubDedAI".registrar_checkin_manual(jsonb) to authenticated;

-- A instalação própria mostra no painel se o check-in está atrasado (o worker grava em config.checkin).
create or replace function "HubDedAI".instancia() returns jsonb
language sql stable security definer set search_path = "HubDedAI", public as $$
  select jsonb_build_object(
    'edicao', "HubDedAI".edicao(),
    'licenca', case when "HubDedAI".licenca() is null then null else jsonb_build_object(
        'plano', "HubDedAI".licenca()->>'plano', 'cliente', "HubDedAI".licenca()->>'cliente',
        'expira_em', "HubDedAI".licenca()->>'expira_em', 'organizacoes', "HubDedAI".licenca()->'organizacoes',
        'recursos', "HubDedAI".licenca()->'recursos') end,
    'checkin_atrasado', coalesce((
        select "HubDedAI".licenca() is not null
           and coalesce((valor->>'ultimo_ok')::timestamptz, (valor->>'primeira_tentativa')::timestamptz)
               < now() - interval '30 days'
          from "HubDedAI".config where chave = 'checkin'), false));
$$;
grant execute on function "HubDedAI".instancia() to anon, authenticated;
