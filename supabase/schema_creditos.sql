-- =====================================================================================
-- Rowstream · schema_creditos.sql
-- Créditos de execução por organização.
--
--   planos.creditos_mensais   o plano dá N créditos por mês (renovados no dia 1, horário de Brasília;
--                             o que sobrou do plano não acumula, os créditos comprados não expiram)
--   precos                    quanto custa uma execução: por conector (conector:<id>), por categoria
--                             (categoria:banco, categoria:saas...) e a entrega em destino externo
--                             (etapa:entrega). Vale o mais específico.
--   creditos_movimentos       extrato: plano, compra, bônus, ajuste, execução, estorno, expiração
--
-- Toda execução nova (painel, agenda, Airflow ou worker) é cobrada na hora em que é criada.
-- Sem saldo: pelo painel dá erro; pela agenda/Airflow a execução já nasce "falhou".
-- Execução que falhou ou foi cancelada é estornada. Fontes públicas da DED AI não cobram.
-- Pode rodar de novo sem apagar dados.
-- =====================================================================================

set search_path = "rowstream", public, extensions;

alter table "rowstream".planos add column if not exists creditos_mensais numeric(12,2) not null default 0;
alter table "rowstream".planos add column if not exists preco_credito    numeric(12,4) not null default 0;  -- R$ por crédito avulso

-- Quantidade inicial por plano (só onde ainda está zerada: a DED AI ajusta no painel).
update "rowstream".planos p set creditos_mensais = v.c
  from (values ('teste', 100), ('essencial', 1000), ('profissional', 5000), ('empresa', 20000)) v(id, c)
 where p.id = v.id and p.creditos_mensais = 0;

create table if not exists "rowstream".precos (
  chave         text primary key,              -- conector:<id> | categoria:<categoria> | etapa:entrega | padrao
  creditos      numeric(12,2) not null check (creditos >= 0),
  descricao     text not null default '',
  atualizado_em timestamptz not null default now()
);
insert into "rowstream".precos (chave, creditos, descricao) values
  ('padrao',            2, 'Qualquer execução sem preço mais específico'),
  ('categoria:arquivo', 1, 'Arquivos (CSV, Excel, JSON, Parquet)'),
  ('categoria:publico', 1, 'Dados públicos'),
  ('categoria:banco',   2, 'Bancos de dados'),
  ('categoria:api',     3, 'APIs REST e conectores personalizados'),
  ('categoria:saas',    3, 'Sistemas (CRM, ERP...)'),
  ('etapa:entrega',     1, 'Entrega em destino externo (banco ou bucket do cliente)')
on conflict (chave) do nothing;

alter table "rowstream".execucoes add column if not exists custo_creditos numeric(12,2) not null default 0;

create table if not exists "rowstream".creditos_movimentos (
  id              bigserial primary key,
  organizacao_id  uuid not null references "rowstream".organizacoes(id) on delete cascade,
  em              timestamptz not null default now(),
  tipo            text not null check (tipo in ('plano','compra','bonus','ajuste','execucao','estorno','expiracao')),
  creditos        numeric(12,2) not null,      -- + entra, - sai
  competencia     date,                        -- mês do plano (tipo plano/expiracao)
  execucao_id     uuid references "rowstream".execucoes(id) on delete set null,
  descricao       text not null default '',
  criado_por      uuid
);
create index if not exists creditos_org on "rowstream".creditos_movimentos(organizacao_id, em desc);
create unique index if not exists creditos_execucao_unica on "rowstream".creditos_movimentos(execucao_id, tipo)
  where tipo in ('execucao','estorno');
create unique index if not exists creditos_plano_mes on "rowstream".creditos_movimentos(organizacao_id, competencia, tipo)
  where tipo in ('plano','expiracao');

alter table "rowstream".precos              enable row level security;
alter table "rowstream".creditos_movimentos enable row level security;
do $$
declare p record;
begin
  for p in select policyname, tablename from pg_policies where schemaname = 'rowstream'
            and tablename in ('precos','creditos_movimentos') and policyname not like 'pipeline%' loop
    execute format('drop policy %I on "rowstream".%I', p.policyname, p.tablename);
  end loop;
end $$;
create policy precos_ler on "rowstream".precos for select to authenticated using (true);
create policy precos_super on "rowstream".precos for all to authenticated
  using ("rowstream".eh_super_admin()) with check ("rowstream".eh_super_admin());
-- Extrato: admin e tech lead (o saldo aparece para todos pelo creditos_resumo).
create policy creditos_ler on "rowstream".creditos_movimentos for select to authenticated
  using ("rowstream".pode_operar(organizacao_id));

grant select, insert, update, delete on "rowstream".precos to authenticated;
grant select on "rowstream".creditos_movimentos to authenticated;
revoke insert, update, delete on "rowstream".creditos_movimentos from authenticated;
grant all on "rowstream".precos, "rowstream".creditos_movimentos to service_role;
grant usage, select on sequence "rowstream".creditos_movimentos_id_seq to service_role;
grant select on "rowstream".precos to hub_pipeline;
drop policy if exists pipeline_ler on "rowstream".precos;
create policy pipeline_ler on "rowstream".precos for select to hub_pipeline using (true);

-- ------------------------------------------------------------------ saldo, renovação e preço
create or replace function "rowstream".saldo_creditos(p_org uuid) returns numeric
language sql stable security definer set search_path = "rowstream", public as $$
  select coalesce(sum(creditos), 0) from "rowstream".creditos_movimentos where organizacao_id = p_org;
$$;

create or replace function "rowstream"._mes_atual() returns date language sql stable as $$
  select date_trunc('month', now() at time zone 'America/Sao_Paulo')::date;
$$;

-- Créditos do plano do mês. Chamada sozinha antes de cobrar e ao abrir a tela: sem agendador.
create or replace function "rowstream".renovar_creditos(p_org uuid) returns void
language plpgsql security definer set search_path = "rowstream", public as $$
declare o "rowstream".organizacoes; mensal numeric; mes date := "rowstream"._mes_atual();
        anterior numeric; comp_ant date; usado numeric; sobra numeric;
begin
  select * into o from "rowstream".organizacoes where id = p_org;
  if o.id is null or o.status in ('suspensa','cancelada') then return; end if;
  if exists (select 1 from "rowstream".creditos_movimentos
              where organizacao_id = p_org and tipo = 'plano' and competencia = mes) then return; end if;
  perform pg_advisory_xact_lock(hashtext('creditos:' || p_org::text));
  if exists (select 1 from "rowstream".creditos_movimentos
              where organizacao_id = p_org and tipo = 'plano' and competencia = mes) then return; end if;

  -- O que sobrou do plano anterior expira (consome-se primeiro o do plano, depois o comprado).
  select creditos, competencia into anterior, comp_ant from "rowstream".creditos_movimentos
   where organizacao_id = p_org and tipo = 'plano' order by competencia desc limit 1;
  if anterior is not null then
    select coalesce(-sum(creditos), 0) into usado from "rowstream".creditos_movimentos
     where organizacao_id = p_org and tipo in ('execucao','estorno')
       and em >= (comp_ant::timestamp at time zone 'America/Sao_Paulo');
    sobra := least(greatest(anterior - usado, 0), greatest("rowstream".saldo_creditos(p_org), 0));
    if sobra > 0 then
      insert into "rowstream".creditos_movimentos (organizacao_id, tipo, creditos, competencia, descricao)
      values (p_org, 'expiracao', -sobra, mes, 'Créditos do plano não usados no mês anterior')
      on conflict do nothing;
    end if;
  end if;

  select creditos_mensais into mensal from "rowstream".planos where id = o.plano_id;
  insert into "rowstream".creditos_movimentos (organizacao_id, tipo, creditos, competencia, descricao)
  values (p_org, 'plano', coalesce(mensal, 0), mes, 'Créditos do plano ' || o.plano_id || ' · ' || to_char(mes, 'MM/YYYY'))
  on conflict do nothing;
end $$;

-- Preço de uma execução da conexão: fonte (conector > categoria > padrão) + entrega externa.
create or replace function "rowstream".custo_execucao(p_conexao uuid) returns numeric
language sql stable security definer set search_path = "rowstream", public as $$
  select coalesce(
           (select creditos from "rowstream".precos where chave = 'conector:' || f.conector),
           (select creditos from "rowstream".precos where chave = 'categoria:' || k.categoria),
           (select creditos from "rowstream".precos where chave = 'padrao'), 0)
       + case when d.conector = 'dedai_lakehouse' then 0
              else coalesce((select creditos from "rowstream".precos where chave = 'etapa:entrega'), 0) end
    from "rowstream".conexoes c
    join "rowstream".fontes f on f.id = c.fonte_id
    join "rowstream".destinos d on d.id = c.destino_id
    left join "rowstream".conectores k on k.id = f.conector
   where c.id = p_conexao;
$$;

-- ------------------------------------------------------------------ cobrança e estorno
create or replace function "rowstream".cobrar_execucao() returns trigger
language plpgsql security definer set search_path = "rowstream", public as $$
declare custo numeric; saldo numeric;
begin
  if new.organizacao_id is null or new.conexao_id is null or new.status <> 'pendente' then return new; end if;
  perform "rowstream".renovar_creditos(new.organizacao_id);
  perform pg_advisory_xact_lock(hashtext('creditos:' || new.organizacao_id::text));
  custo := coalesce("rowstream".custo_execucao(new.conexao_id), 0);
  if custo <= 0 then return new; end if;
  saldo := "rowstream".saldo_creditos(new.organizacao_id);
  if saldo < custo then
    if auth.uid() is not null then   -- painel: mensagem direta
      raise exception 'Créditos insuficientes: a execução custa % e o saldo é %. Fale com a DED AI para recarregar.',
        trim(to_char(custo, 'FM999G999G990D00')), trim(to_char(saldo, 'FM999G999G990D00'));
    end if;
    new.status := 'falhou';
    new.finalizada_em := now();
    new.erro := format('Créditos insuficientes: a execução custa %s e o saldo é %s.', custo, saldo);
    return new;
  end if;
  new.custo_creditos := custo;
  return new;
end $$;

create or replace function "rowstream".lancar_cobranca() returns trigger
language plpgsql security definer set search_path = "rowstream", public as $$
begin
  if new.custo_creditos > 0 then
    insert into "rowstream".creditos_movimentos (organizacao_id, tipo, creditos, execucao_id, descricao, criado_por)
    values (new.organizacao_id, 'execucao', -new.custo_creditos, new.id,
            'Execução · ' || coalesce((select nome from "rowstream".conexoes where id = new.conexao_id), ''), new.criada_por)
    on conflict do nothing;
  end if;
  return null;
end $$;

create or replace function "rowstream".estornar_execucao() returns trigger
language plpgsql security definer set search_path = "rowstream", public as $$
begin
  if new.custo_creditos > 0 and new.status in ('falhou','cancelada') and old.status is distinct from new.status then
    insert into "rowstream".creditos_movimentos (organizacao_id, tipo, creditos, execucao_id, descricao)
    values (new.organizacao_id, 'estorno', new.custo_creditos, new.id,
            'Estorno · execução ' || case new.status when 'falhou' then 'com falha' else 'cancelada' end)
    on conflict do nothing;
  end if;
  return null;
end $$;

revoke execute on function "rowstream".cobrar_execucao() from public, anon, authenticated;
revoke execute on function "rowstream".lancar_cobranca() from public, anon, authenticated;
revoke execute on function "rowstream".estornar_execucao() from public, anon, authenticated;

-- "b_" depois do "a_preparar" (gatilhos BEFORE rodam em ordem alfabética): já com conexão e organização.
drop trigger if exists b_cobrar on "rowstream".execucoes;
create trigger b_cobrar before insert on "rowstream".execucoes for each row execute function "rowstream".cobrar_execucao();
drop trigger if exists lancar_cobranca on "rowstream".execucoes;
create trigger lancar_cobranca after insert on "rowstream".execucoes for each row execute function "rowstream".lancar_cobranca();
drop trigger if exists estornar on "rowstream".execucoes;
create trigger estornar after update of status on "rowstream".execucoes for each row execute function "rowstream".estornar_execucao();

-- ------------------------------------------------------------------ painel
-- Resumo da organização (renova o mês se preciso).
create or replace function "rowstream".creditos_resumo(p_org uuid) returns jsonb
language plpgsql security definer set search_path = "rowstream", public as $$
declare o "rowstream".organizacoes; pl "rowstream".planos; mes date := "rowstream"._mes_atual();
begin
  if not "rowstream".pode_ver(p_org) then raise exception 'Sem permissão.'; end if;
  perform "rowstream".renovar_creditos(p_org);
  select * into o from "rowstream".organizacoes where id = p_org;
  select * into pl from "rowstream".planos where id = o.plano_id;
  return jsonb_build_object(
    'saldo', "rowstream".saldo_creditos(p_org),
    'plano', pl.nome, 'plano_id', pl.id, 'creditos_mensais', pl.creditos_mensais,
    'consumo_mes', coalesce((select -sum(creditos) from "rowstream".creditos_movimentos
                              where organizacao_id = p_org and tipo in ('execucao','estorno')
                                and em >= (mes::timestamp at time zone 'America/Sao_Paulo')), 0),
    'execucoes_mes', (select count(*) from "rowstream".execucoes
                       where organizacao_id = p_org and custo_creditos > 0 and status not in ('falhou','cancelada')
                         and criada_em >= (mes::timestamp at time zone 'America/Sao_Paulo')),
    'renova_em', (mes + interval '1 month')::date);
end $$;

-- Preço de cada conexão da organização (aparece na tela de processos e de créditos).
create or replace function "rowstream".custos_conexoes(p_org uuid) returns table (conexao_id uuid, creditos numeric)
language sql stable security definer set search_path = "rowstream", public as $$
  select c.id, "rowstream".custo_execucao(c.id) from "rowstream".conexoes c
   where c.organizacao_id = p_org and "rowstream".pode_ver(p_org);
$$;

-- Recarga, bônus ou ajuste: só a equipe DED AI.
create or replace function "rowstream".adicionar_creditos(p_org uuid, p_creditos numeric, p_tipo text default 'compra',
  p_descricao text default '') returns numeric
language plpgsql security definer set search_path = "rowstream", public as $$
begin
  if not "rowstream".eh_super_admin() then raise exception 'Só a DED AI lança créditos.'; end if;
  if p_tipo not in ('compra','bonus','ajuste') then raise exception 'Tipo inválido: use compra, bonus ou ajuste.'; end if;
  if p_creditos = 0 or (p_tipo <> 'ajuste' and p_creditos < 0) then raise exception 'Quantidade inválida.'; end if;
  insert into "rowstream".creditos_movimentos (organizacao_id, tipo, creditos, descricao, criado_por)
  values (p_org, p_tipo, p_creditos, coalesce(nullif(p_descricao, ''), initcap(p_tipo)), auth.uid());
  insert into "rowstream".auditoria (organizacao_id, ator, ator_email, acao, alvo, detalhe)
  values (p_org, auth.uid(), coalesce(auth.jwt()->>'email', ''), 'creditos.' || p_tipo, p_org::text,
          jsonb_build_object('creditos', p_creditos, 'descricao', p_descricao));
  return "rowstream".saldo_creditos(p_org);
end $$;

-- Créditos do plano: só o super admin muda (a política planos_super já cobre a tabela).

revoke execute on function "rowstream".saldo_creditos(uuid) from public, anon, authenticated;
revoke execute on function "rowstream".renovar_creditos(uuid) from public, anon, authenticated;
revoke execute on function "rowstream".custo_execucao(uuid) from public, anon, authenticated;
revoke execute on function "rowstream".creditos_resumo(uuid) from public, anon;
revoke execute on function "rowstream".custos_conexoes(uuid) from public, anon;
revoke execute on function "rowstream".adicionar_creditos(uuid, numeric, text, text) from public, anon;
grant execute on function "rowstream".saldo_creditos(uuid) to hub_pipeline, service_role;
grant execute on function "rowstream".creditos_resumo(uuid) to authenticated;
grant execute on function "rowstream".custos_conexoes(uuid) to authenticated;
grant execute on function "rowstream".adicionar_creditos(uuid, numeric, text, text) to authenticated;

notify pgrst, 'reload schema';
