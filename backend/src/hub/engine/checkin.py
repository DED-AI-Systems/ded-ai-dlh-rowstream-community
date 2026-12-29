"""Check-in das instalações próprias no Rowstream Cloud.

- Com licença: avisa quando a chave é ativada e uma vez por dia (versão e contadores de uso:
  organizações, usuários, conexões e execuções nas últimas 24 horas). Faz parte da licença.
- Community: manda só a versão e um identificador aleatório da instalação, sem identificar o cliente.
  Desliga com HUB_CHECKIN=desligado.
- Nunca manda dados integrados, nomes de tabelas, credenciais ou dados pessoais.
- Sem internet o Rowstream continua funcionando; depois de 30 dias sem contato o painel avisa.
  Para instalações isoladas: "hub licenca relatorio" gera o mesmo conteúdo para ativação manual.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timedelta

import httpx
from sqlalchemy import text

from hub import __version__
from hub.config import settings
from hub.db import session_scope
from hub.timeutil import now

log = logging.getLogger("hub.checkin")
DIARIO = timedelta(hours=24)
NOVA_TENTATIVA = timedelta(hours=1)


def _ler_config(s, chave: str):
    linha = s.execute(text("select valor from rowstream.config where chave = :c"), {"c": chave}).first()
    return linha[0] if linha else None


def _gravar_config(s, chave: str, valor) -> None:
    s.execute(
        text(
            "insert into rowstream.config (chave, valor) values (:c, cast(:v as jsonb)) "
            "on conflict (chave) do update set valor = excluded.valor, atualizado_em = now()"
        ),
        {"c": chave, "v": json.dumps(valor)},
    )


def hash_da_chave(chave: str) -> str:
    return hashlib.sha256(chave.strip().encode()).hexdigest()


def versao() -> str:
    v = os.environ.get("HUB_VERSAO_IMAGEM", "").strip()
    return v if v and v != "dev" else __version__


def montar(s, evento: str) -> dict:
    """O conteúdo exato do check-in (o mesmo que "hub licenca relatorio" imprime)."""
    instancia = _ler_config(s, "instancia_id")
    if not instancia:
        instancia = str(uuid.uuid4())
        _gravar_config(s, "instancia_id", instancia)
    corpo: dict = {"instancia_id": instancia, "evento": evento, "versao": versao()}
    licenca = _ler_config(s, "licenca")
    chave = os.environ.get("HUB_LICENSE_KEY", "").strip()
    if licenca and chave:
        conta = s.execute(
            text(
                "select (select count(*) from rowstream.organizacoes), "
                "(select count(distinct user_id) from rowstream.membros), "
                "(select count(*) from rowstream.conexoes), "
                "(select count(*) from rowstream.execucoes where criada_em > now() - interval '24 hours')"
            )
        ).one()
        corpo |= {
            "licenca_hash": hash_da_chave(chave),
            "cliente": licenca.get("cliente"),
            "plano": licenca.get("plano"),
            "expira_em": licenca.get("expira_em"),
            "contadores": dict(
                zip(("organizacoes", "usuarios", "conexoes", "execucoes_24h"), map(int, conta), strict=True)
            ),
        }
    return corpo


def desligado() -> bool:
    """Só o Community pode desligar; com licença o check-in faz parte do contrato."""
    pedido = os.environ.get("HUB_CHECKIN", "").strip().lower() in ("desligado", "off", "false", "0", "nao", "não")
    return pedido and not os.environ.get("HUB_LICENSE_KEY", "").strip()


def cabecalhos(url: str, chave: str) -> dict[str, str]:
    """O endereço público (rowstream.com.br/api/checkin) põe a chave e o schema sozinho: mandar os dois
    de novo duplica os cabeçalhos e o Supabase recusa (401). Só quem aponta direto para o Supabase
    (HUB_CHECKIN_URL com /rest/v1/) manda."""
    if "/rest/v1/" not in url:
        return {"Content-Type": "application/json"}
    return {
        "apikey": chave,
        "Content-Profile": "rowstream_cloud",  # schema-da-nuvem (o check-in vai para o Rowstream Cloud)
        "Content-Type": "application/json",
    }


def talvez_enviar(cliente_http: httpx.Client | None = None) -> str:
    """Manda o check-in se for a hora. Devolve o que fez (para log e testes); nunca levanta erro."""
    try:
        with session_scope() as s:
            if (_ler_config(s, "edicao") or "cloud") == "cloud":
                return "nuvem"  # o Rowstream Cloud não faz check-in em si mesmo
            if desligado():
                return "desligado"
            estado = _ler_config(s, "checkin") or {}
            agora = now()
            chave = os.environ.get("HUB_LICENSE_KEY", "").strip()
            hash_atual = hash_da_chave(chave) if chave else None
            evento = "ativacao" if hash_atual and estado.get("licenca_hash") != hash_atual else "diario"

            def quando(campo: str) -> datetime | None:
                return datetime.fromisoformat(estado[campo]) if estado.get(campo) else None

            ultimo_ok, tentativa = quando("ultimo_ok"), quando("ultima_tentativa")
            if evento == "diario" and ultimo_ok and agora - ultimo_ok < DIARIO:
                return "em dia"
            if tentativa and agora - tentativa < NOVA_TENTATIVA and (not ultimo_ok or tentativa > ultimo_ok):
                return "aguardando nova tentativa"
            corpo = montar(s, evento)
            estado |= {"ultima_tentativa": agora.isoformat()}
            estado.setdefault("primeira_tentativa", agora.isoformat())
            cfg = settings()
            http = cliente_http or httpx.Client(timeout=15)
            try:
                r = http.post(
                    cfg.checkin_url, json={"p": corpo}, headers=cabecalhos(cfg.checkin_url, cfg.checkin_chave)
                )
                r.raise_for_status()
                estado |= {"ultimo_ok": agora.isoformat(), "licenca_hash": hash_atual}
                resultado = evento
                log.info("check-in enviado (%s)", evento)
            except httpx.HTTPError as e:
                log.warning("check-in não enviado (%s); o Rowstream segue funcionando normalmente", e)
                resultado = "falhou"
            finally:
                if cliente_http is None:
                    http.close()
            _gravar_config(s, "checkin", estado)
            return resultado
    except Exception:  # noqa: BLE001 - check-in nunca derruba o worker
        log.exception("erro no check-in")
        return "erro"
