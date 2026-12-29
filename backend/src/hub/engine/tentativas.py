"""Nova tentativa automática de uma execução que falhou por um problema passageiro.

Passageiro é o que costuma resolver sozinho: rede, banco ou API fora do ar por alguns minutos,
tempo esgotado. Erro de configuração (senha errada, tabela que não existe) não repete: tentar de
novo só gastaria créditos. No máximo MAX_TENTATIVAS no total, com espera crescente entre elas.
"""

from __future__ import annotations

import random
import socket
from datetime import datetime, timedelta

import httpx
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from hub.connectors.base import ConnectorError
from hub.models import Execucao

MAX_TENTATIVAS = 3
ESPERA_BASE = timedelta(minutes=1)  # 1, 4 e 16 minutos (com ±20% para não chegarem juntas)

# Pedaços de mensagens de drivers e APIs que indicam falha passageira.
_PASSAGEIRO = (
    "timeout",
    "timed out",
    "tempo esgotado",
    "connection refused",
    "connection reset",
    "could not connect",
    "server closed the connection",
    "connection was closed",
    "temporarily unavailable",
    "too many connections",
    "deadlock",
    "name or service not known",
    "network is unreachable",
    "broken pipe",
    "503",
    "502",
    "504",
)


def transitorio(exc: BaseException) -> bool:
    """A falha parece passageira? Olha a exceção e a causa dela."""
    vistos = 0
    while exc is not None and vistos < 5:
        if isinstance(exc, (httpx.TransportError, socket.timeout, TimeoutError, ConnectionError, PoolTimeout)):
            return True
        if isinstance(exc, OperationalError) or (isinstance(exc, DBAPIError) and exc.connection_invalidated):
            return True
        if isinstance(exc, ConnectorError) and any(p in str(exc).lower() for p in _PASSAGEIRO):
            return True
        exc, vistos = exc.__cause__ or exc.__context__, vistos + 1
    return False


def espera(tentativa: int, sorte: float | None = None) -> timedelta:
    """Espera antes da próxima tentativa, depois da tentativa número `tentativa` falhar."""
    fator = 0.8 + 0.4 * (random.random() if sorte is None else sorte)  # noqa: S311 - não é criptografia
    return ESPERA_BASE * (4 ** (tentativa - 1)) * fator


def agendar(execucao: Execucao, exc: BaseException, agora: datetime) -> Execucao | None:
    """A próxima tentativa (ainda não gravada), ou None se não deve repetir."""
    if execucao.conexao_id is None or execucao.orquestrador != "worker":
        return None  # as do Airflow têm as próprias tentativas
    if (execucao.tentativa or 1) >= MAX_TENTATIVAS or not transitorio(exc):
        return None
    return Execucao(
        conexao_id=execucao.conexao_id,
        organizacao_id=execucao.organizacao_id,
        gatilho="nova_tentativa",
        tentativa=(execucao.tentativa or 1) + 1,
        executar_apos=agora + espera(execucao.tentativa or 1),
    )
