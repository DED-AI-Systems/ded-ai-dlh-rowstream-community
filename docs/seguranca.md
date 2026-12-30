# Segurança e garantias do Rowstream

O que o Rowstream protege, como, e o que fica por conta de quem instala. Vale para o Community e
para o Rowstream Cloud; as diferenças aparecem em cada item.

## Quem roda junto

| Modo | Quando | Como ligar |
|---|---|---|
| Uma empresa (padrão do Community) | O servidor é de uma empresa só. Os conectores podem falar com sistemas da rede dela e ler arquivos da pasta `/dados`. | nada |
| Isolamento por organização | Várias empresas no mesmo servidor (é o caso do Rowstream Cloud). | `HUB_ISOLAMENTO=organizacao` |

No Rowstream Cloud o isolamento fica sempre ligado: o worker o liga sozinho quando o banco é da
edição cloud, mesmo que a variável falte (falha fechada).

## O que o isolamento por organização garante

- **Rede interna fechada.** Fontes e destinos (HTTP/REST, arquivos por link, PostgreSQL, MySQL,
  SQL Server, Oracle, MongoDB, Elasticsearch/OpenSearch) recusam endereços que resolvem para
  localhost, redes privadas, link-local (como o 169.254.169.254 de metadados), multicast e
  reservados. Em HTTP a checagem vale também para cada redirecionamento e próxima página. No
  MongoDB, para cada servidor da connection string (com `mongodb+srv://`, depois de resolver o SRV).
- **Sem arquivos locais.** Nem para ler (fonte "Arquivo", SQLite) nem para gravar (SQLite,
  lakehouse em pasta).
- **Sem a identidade AWS da plataforma.** S3, Glue e DynamoDB só funcionam com a access key da
  própria organização. A role do servidor nunca é usada por um conector de cliente.
- **Nomes físicos separados.** Tabelas, coleções, índices, pastas do lakehouse e tabelas do Glue
  levam um código derivado do id da organização. Duas organizações que gravam no mesmo banco,
  cluster ou bucket nunca dividem um objeto, mesmo com nomes de organização, conexão e stream iguais.

### O que a aplicação não cobre sozinha: DNS rebinding

A checagem de endereço resolve o nome antes de conectar, e o driver resolve de novo ao conectar.
Um nome cujo DNS muda entre as duas resoluções pode escapar da checagem. **Quem roda várias
organizações precisa de um firewall de saída** que bloqueie redes internas no ponto da conexão.
No Rowstream Cloud ele existe: os workers só têm saída para a internet pública (as redes internas
ficam de fora nas regras do security group). A checagem da aplicação é a segunda camada.

## Instalação de uma empresa só

- Arquivos locais, para ler e gravar, só dentro de `HUB_PASTA_ARQUIVOS` (padrão `/dados`), depois
  de resolver links e `..`. Vazio ou `nenhuma` desliga os caminhos locais.
- `HUB_REDE_INTERNA=bloqueada` fecha a rede interna sem ligar o resto do isolamento.
- Os nomes físicos ficam como sempre foram (`<conexão>__<stream>`), para não renomear o que já existe.

## Entrega dos dados: pelo menos uma vez

O estado incremental de um stream só é gravado depois que o destino confirma a escrita. Se o
processo cair entre a confirmação e a gravação do estado, a próxima tentativa relê a mesma janela.

| Destino | Na releitura da mesma janela |
|---|---|
| Lakehouse (Parquet) | Substitui os arquivos daquela janela (o nome leva o código do lote): não duplica. |
| Bancos, MongoDB, DynamoDB, OpenSearch **com chave primária** | Atualiza o que já existe (upsert): não duplica. |
| Os mesmos **sem chave primária** | As linhas da janela podem se repetir. O log da execução avisa. |

Para não ter repetição, defina a chave primária dos streams incrementais.

## Execuções, tentativas e vários workers

- A fila usa `SELECT ... FOR UPDATE SKIP LOCKED`: vários workers não pegam a mesma execução.
- Ao pegar uma execução, o worker grava o início e o sinal de vida. Enquanto roda, o sinal de vida
  (`execucoes.batimento_em`) é atualizado a cada minuto.
- Abandonada é a execução sem sinal de vida há 10 minutos (não a que começou há muito tempo). A
  recuperação também usa `SKIP LOCKED`: com vários workers, cada execução abandonada gera uma
  nova tentativa só.
- Falha passageira (rede, banco fora do ar, tempo esgotado) tenta de novo até 3 vezes, com esperas
  de cerca de 1 e 4 minutos. Erro de configuração não repete.

## Dados pessoais (LGPD)

A detecção automática de dados pessoais olha nomes de colunas e uma amostra dos valores: é uma
**sugestão**, não uma garantia. Colunas que ela não reconhece passam como estão. Revise a lista de
colunas de cada conexão antes de produção e ajuste nas exceções por coluna.

## Arquivos e exportação

- Downloads com limite de tamanho (`HUB_ARQUIVO_MAX_GB`, padrão 50). ZIP com limite de arquivos,
  de tamanho descompactado e de taxa de compressão. Planilhas com XML malicioso são recusadas.
- Excel e JSON grandes são lidos em lotes (JSON em lista ou JSON Lines).
- A exportação pelo painel converte em lotes, direto para o disco, e entrega só os arquivos da
  própria execução. Texto que começa com `=` vai para o Excel como texto, não como fórmula.
- Erros do SQLAlchemy não levam os valores dos parâmetros (as linhas) para o log da execução.

## Agentes de IA (MCP)

O servidor MCP ([rowstream-mcp](https://github.com/DED-AI-Systems/ded-ai-dlh-mcp-rowstream)) roda
no computador do usuário e usa o login dele: as mesmas regras de acesso (RLS) e papéis do painel.
O código de conexão, gerado em **Agentes de IA** com a senha (e o anti-robô no Cloud), cria uma
sessão separada da do navegador e vale uma vez. Nenhuma ferramenta devolve configuração ou
credenciais de fontes e destinos. **Desconectar agentes** encerra as outras sessões da conta.

## Cadeia de fornecimento

- Dependências Python travadas com hash (`requirements.lock`), usadas no Docker e no CI.
- Imagens publicadas com lista de pacotes (SBOM), proveniência do build e verificação de
  vulnerabilidades. Actions de terceiros fixadas pelo commit quando é o caso.
