-- =====================================================================================
-- Rowstream · schema_tentativas.sql
-- Nova tentativa automática: quando uma execução falha por um problema passageiro (rede, banco
-- fora do ar, tempo esgotado), o worker cria outra execução da mesma conexão, com espera
-- crescente (cerca de 1, 4 e 16 minutos) e no máximo 3 tentativas no total. Erros que não
-- passam sozinhos (senha errada, tabela que não existe) não repetem.
--   execucoes.tentativa      1 na primeira, 2 e 3 nas novas tentativas
--   execucoes.executar_apos  a fila só pega a execução depois desse momento (null = já)
--   execucoes.batimento_em   sinal de vida, gravado a cada minuto enquanto a execução roda: o worker
--                            só considera abandonada a execução cujo sinal parou (10 minutos)
-- Pode rodar de novo sem apagar dados.
-- =====================================================================================

set search_path = "rowstream", public, extensions;

alter table "rowstream".execucoes add column if not exists tentativa int not null default 1;
alter table "rowstream".execucoes add column if not exists executar_apos timestamptz;
alter table "rowstream".execucoes add column if not exists batimento_em timestamptz;

alter table "rowstream".execucoes drop constraint if exists execucoes_gatilho_check;
alter table "rowstream".execucoes add constraint execucoes_gatilho_check
  check (gatilho in ('manual', 'agenda', 'api', 'nova_tentativa'));
