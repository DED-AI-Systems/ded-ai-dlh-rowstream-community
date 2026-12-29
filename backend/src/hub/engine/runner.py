"""Execução de uma sincronização: fonte → LGPD → destino, stream por stream.

O estado incremental de um stream só é gravado depois que o destino confirmou a escrita
(close). Se algo falhar no meio, a próxima execução relê a partir do último estado gravado.

Entrega "pelo menos uma vez": se o processo cair entre o destino confirmar e o estado ser
gravado, a próxima tentativa relê a mesma janela. Por isso:
  - com chave primária, os destinos fazem upsert: a releitura não duplica;
  - no lakehouse, cada janela tem um código (lote) no nome dos arquivos, e a releitura da mesma
    janela substitui os arquivos dela em vez de acrescentar;
  - sem chave, nos outros destinos, as linhas da janela relida podem se repetir (fica no log).
Enquanto roda, a execução manda um sinal de vida (batimento_em) a cada minuto: o worker só a
considera abandonada quando o sinal para, não pela hora em que começou.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import traceback
from contextlib import contextmanager

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from hub.config import settings
from hub.connectors.base import ConnectorError, StreamSpec, WriteContext, colunas_unicas
from hub.connectors.registry import destination_class, source_class
from hub.crypto import read_secret
from hub.engine import tentativas
from hub.engine.frescor import Frescor
from hub.governance import pii
from hub.models import Conexao, Destino, EstadoStream, Execucao, Fonte
from hub.timeutil import now, tz

log = logging.getLogger("hub.engine")
BATIMENTO_SEGUNDOS = 60


def slug(value: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")[:60] or "x"


def build_source(session: Session, fonte: Fonte):
    cls = source_class(fonte.conector, session)
    return cls({**(fonte.config or {}), **read_secret(session, fonte.segredo_id)})


def build_destination(session: Session, destino: Destino):
    cls = destination_class(destino.conector)
    return cls({**(destino.config or {}), **read_secret(session, destino.segredo_id)})


class JobLog(logging.Handler):
    """Guarda o log da execução na própria execução (aparece no painel)."""

    def __init__(self):
        super().__init__()
        self.lines: list[str] = []
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def org_salt(conexao: Conexao) -> bytes:
    """Sal do hash de LGPD por organização: cruza conexões do mesmo cliente, nunca entre clientes."""
    return hashlib.sha256(f"{settings().pii_salt}|{conexao.organizacao_id}".encode()).digest()


def check_organization(conexao: Conexao) -> None:
    org = conexao.organizacao
    if org.status in ("suspensa", "cancelada"):
        raise ConnectorError(f"Organização {org.status}: fale com a DED AI.")
    if org.status == "teste" and org.teste_ate and org.teste_ate < now().date():
        raise ConnectorError("O período de teste da organização terminou.")


def slug_da_conexao(session: Session, conn: Conexao) -> str:
    """Nome da conexão nos destinos. Duas conexões da organização com o mesmo nome no mesmo destino
    gravariam na mesma tabela: a criada depois ganha um sufixo com o começo do id dela (a primeira
    mantém o nome, então as tabelas que já existem não mudam)."""
    base = slug(conn.nome)
    outras = session.execute(
        select(Conexao.id, Conexao.nome, Conexao.criada_em).where(
            Conexao.organizacao_id == conn.organizacao_id, Conexao.destino_id == conn.destino_id, Conexao.id != conn.id
        )
    ).all()
    minha = (conn.criada_em, str(conn.id))
    if any(slug(n) == base and (c, str(i)) < minha for i, n, c in outras if c is not None):
        return f"{base[:52]}_{str(conn.id)[:6]}"
    return base


def nomes_fisicos(conn: Conexao, conn_slug: str) -> tuple[str, str]:
    """(cliente, conexão) como aparecem nos destinos.

    Com o isolamento por organização (Rowstream Cloud), os dois levam um código do id da
    organização: duas organizações que gravam no mesmo banco, bucket ou cluster nunca dividem uma
    tabela, coleção, índice, pasta ou tabela do Glue, mesmo com nomes iguais. Sem isolamento
    (instalação própria, uma empresa), os nomes ficam como sempre foram, sem mudar o que já existe.
    """
    from hub.rede import isolado

    cliente = slug(conn.organizacao.nome)
    if not isolado():
        return cliente, conn_slug
    # Código de 12 caracteres tirado do id inteiro (não só do começo, que pode se repetir).
    org = hashlib.sha256(str(conn.organizacao_id).encode()).hexdigest()[:12]
    return f"{cliente[:40]}_{org}", f"o{org}_{conn_slug}"


def lote(conn: Conexao, stream: str, estado: dict) -> str:
    """Código da janela lida: o mesmo stream a partir do mesmo estado dá o mesmo código."""
    chave = f"{conn.id}|{stream}|{json.dumps(estado, sort_keys=True, default=str)}"
    return hashlib.sha256(chave.encode()).hexdigest()[:10]


@contextmanager
def batimento(execucao_id):
    """Atualiza execucoes.batimento_em a cada minuto, numa thread, enquanto a execução roda."""
    from hub.db import session_scope

    parar = threading.Event()

    def bater() -> None:
        avisado = False
        while not parar.wait(BATIMENTO_SEGUNDOS):
            try:
                with session_scope() as s:
                    s.execute(update(Execucao).where(Execucao.id == execucao_id).values(batimento_em=now()))
            except Exception as exc:  # noqa: BLE001 - o sinal de vida nunca derruba a execução
                if not avisado:
                    log.warning("não consegui gravar o sinal de vida da execução: %s", exc)
                    avisado = True

    t = threading.Thread(target=bater, name=f"batimento-{execucao_id}", daemon=True)
    t.start()
    try:
        yield
    finally:
        parar.set()


def run_execution(session: Session, execucao: Execucao) -> Execucao:
    with batimento(execucao.id):
        return _run_execution(session, execucao)


def _run_execution(session: Session, execucao: Execucao) -> Execucao:
    handler = JobLog()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    conn: Conexao = execucao.conexao
    execucao.status, execucao.iniciada_em, execucao.worker = "executando", now(), settings().worker_id
    session.commit()

    stats: dict = {}
    source = destination = None
    try:
        check_organization(conn)
        source = build_source(session, conn.fonte)
        destination = build_destination(session, conn.destino)
        selected = [s for s in (conn.streams or []) if s.get("selected", True)]
        if not selected:
            raise ConnectorError("A conexão não tem streams selecionados.")
        dt = now().date().isoformat()
        salt = org_salt(conn)
        client_slug, conn_slug = nomes_fisicos(conn, slug_da_conexao(session, conn))
        log.info(
            "conexão %s: %s → %s, %d streams", conn.nome, conn.fonte.conector, conn.destino.conector, len(selected)
        )

        for s in selected:
            spec = StreamSpec(
                name=s["name"],
                sync_mode=s.get("sync_mode", "full_refresh"),
                cursor=s.get("cursor"),
                primary_key=list(s.get("primary_key") or []),
            )
            row = session.get(EstadoStream, (conn.id, spec.name))
            state = dict(row.estado) if row and spec.sync_mode == "incremental" else {}
            log.info("[%s] lendo (%s)%s", spec.name, spec.sync_mode, f", a partir de {state}" if state else "")
            if spec.sync_mode == "incremental" and not spec.primary_key and conn.destino.conector != "lakehouse":
                log.warning(
                    "[%s] sem chave primária: se a execução cair depois de gravar, a próxima tentativa pode "
                    "repetir as linhas desta janela no destino",
                    spec.name,
                )

            writer = None
            detected: dict[str, str] = {}
            applied: dict[str, str] = {}
            new_state = None
            rows_read = 0
            frescor = Frescor(spec.cursor)
            try:
                for batch in source.read(spec, state):
                    if batch.state is not None:
                        new_state = batch.state
                    table = colunas_unicas(batch.table)
                    if table.num_columns == 0 or table.num_rows == 0:
                        continue
                    rows_read += table.num_rows
                    frescor.observar(table)  # antes da LGPD: a coluna de data pode sair na política
                    if not detected:
                        detected = pii.detect(table)
                        if detected:
                            log.info(
                                "[%s] dados pessoais: %s",
                                spec.name,
                                ", ".join(f"{k} ({v})" for k, v in detected.items()),
                            )
                    table, applied_now = pii.apply(
                        table, detected, conn.politica_pii, conn.excecoes_pii or {}, salt, spec.name
                    )
                    applied.update(applied_now)
                    if writer is None:
                        ctx = WriteContext(
                            client_id=str(conn.organizacao_id),
                            client_slug=client_slug,
                            connection_id=str(conn.id),
                            connection_slug=conn_slug,
                            stream=spec.name,
                            sync_mode=spec.sync_mode,
                            primary_key=spec.primary_key,
                            run_id=str(execucao.id)[:8],
                            lote=lote(conn, spec.name, state),
                            dt=dt,
                            source_connector=conn.fonte.conector,
                            pii_columns={k: detected.get(k, "manual") for k, p in applied.items() if p != "drop"},
                            pii_policy=applied,
                        )
                        writer = destination.open_stream(ctx, table.schema)
                    writer.ctx.pii_policy = applied
                    writer.write(table)
                if writer is not None:
                    writer.ctx.frescor = frescor.resultado()
                result = writer.close() if writer else None
            except Exception:
                if writer is not None:
                    try:
                        writer.abort()
                    except Exception:  # noqa: BLE001
                        log.warning("[%s] não consegui desfazer a escrita parcial", spec.name)
                raise

            if new_state is not None and spec.sync_mode == "incremental":
                if row is None:
                    session.add(EstadoStream(conexao_id=conn.id, stream=spec.name, estado=new_state))
                else:
                    row.estado = new_state
            stats[spec.name] = {
                "linhas": result.rows if result else 0,
                "bytes": result.bytes if result else 0,
                "local": result.location if result else "",
                "pii": {k: {"tipo": detected.get(k, "manual"), "politica": v} for k, v in applied.items()},
                "estado": new_state,
                "linhas_lidas": rows_read,
                "frescor": frescor.resultado(),
            }
            execucao.estatisticas = dict(stats)
            execucao.linhas = sum(v["linhas"] for v in stats.values())
            execucao.bytes = sum(v["bytes"] for v in stats.values())
            session.commit()
            log.info(
                "[%s] %d linhas gravadas%s",
                spec.name,
                stats[spec.name]["linhas"],
                f" em {result.location}" if result and result.location else "",
            )

        execucao.status = "ok"
    except Exception as exc:  # noqa: BLE001 - a execução registra qualquer falha
        session.rollback()
        execucao.status = "falhou"
        execucao.erro = str(exc) if isinstance(exc, ConnectorError) else f"{type(exc).__name__}: {exc}"
        log.error("falhou: %s", execucao.erro)
        if not isinstance(exc, ConnectorError):
            log.error(traceback.format_exc(limit=5))
        nova = tentativas.agendar(execucao, exc, now())
        if nova is not None:
            session.add(nova)
            log.info(
                "falha passageira: nova tentativa (%d de %d) às %s",
                nova.tentativa,
                tentativas.MAX_TENTATIVAS,
                nova.executar_apos.astimezone(tz()).strftime("%H:%M"),
            )
    finally:
        for conector in (source, destination):
            if conector is not None:
                try:
                    conector.close()
                except Exception:  # noqa: BLE001
                    log.warning("não consegui fechar as conexões de %s", type(conector).__name__)
        execucao.finalizada_em = now()
        execucao.estatisticas = stats
        execucao.log = "\n".join(handler.lines)[-200_000:]
        log.removeHandler(handler)
        session.commit()
    return execucao
