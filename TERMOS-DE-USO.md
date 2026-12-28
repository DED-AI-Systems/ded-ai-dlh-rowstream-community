# Termo de uso da edição Community

O Rowstream Community é gratuito e distribuído sob a [Elastic License 2.0](LICENSE) (ELv2). Este termo
explica como a DED AI Systems espera que ele seja usado. Ele não substitui a licença: em caso de conflito,
vale o texto da ELv2.

## O que a Community inclui

- 1 organização por instalação
- usuários e conexões **sem limite**
- linhas, execuções e agendamentos sem limite e sem créditos
- papéis Admin, Desenvolvedor e QA

Os recursos dos planos pagos (Construtor com IA, papel Tech lead, várias organizações) são liberados pela
chave de licença. A ELv2 proíbe mover, alterar, desativar ou contornar essa funcionalidade, ou remover ou
esconder qualquer recurso protegido por ela. Mudar o código ou o banco para liberar esses recursos sem
licença viola a licença.

## Uso por empresa

A Community pode ser usada em produção, por quantas pessoas e conexões a empresa precisar. Uma empresa que
queira atender várias equipes separadas (squads, áreas, filiais) na mesma instalação, criar conectores com IA
ou ter suporte usa um plano pago.

Os planos pagos funcionam no Rowstream Cloud ou na sua própria infraestrutura, com uma chave de licença no `.env`:
**https://rowstream.com.br/#precos**

## Aviso de uso (check-in)

Uma vez por dia, a Community avisa a DED AI que existe uma instalação ativa: manda um identificador aleatório
e a versão, nada mais (nenhum dado seu, nome de empresa, tabela, credencial ou dado pessoal). Isso nos ajuda a
saber quais versões estão em uso. Para desligar, coloque `HUB_CHECKIN=desligado` no `.env`.

Com licença paga, o aviso também leva o nome do cliente da licença, o plano e contadores de uso (organizações,
usuários, conexões e execuções do dia) e faz parte da licença. Sem internet o Rowstream continua funcionando;
para servidores isolados existe a ativação manual (`hub licenca relatorio`).

## Suporte

A Community não tem suporte da DED AI. Instalação, atualização, backup e problemas ficam com a sua equipe.

## Contato

DED AI Systems · https://rowstream.com.br · licenciamento: adminstrator@dedai.com.br
