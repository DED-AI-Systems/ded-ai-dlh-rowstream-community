"""Baixar os dados de uma execução (tarefa "baixar_dados", pedida pelo painel).

De onde lê: os Parquet que a execução gravou, achados em execucoes.estatisticas
  - Airflow (nuvem): estatisticas.refine.<stream>.local  (bronze da DED AI, s3://...)
  - worker (Community e conexões fora do Airflow): estatisticas.<stream>.local  (pasta ou s3://)
Só os arquivos desta execução (part-<8 primeiros do id>-*.parquet). Se não houver (uma execução mais
nova substituiu a partição), avisa em vez de entregar dados de outra execução.
A conversão é em lotes, direto para um arquivo temporário em disco: a memória usada não cresce
com o tamanho da exportação. As tarefas do painel rodam uma de cada vez em cada worker.

O que entrega: um arquivo por stream em CSV, Excel ou Parquet, com link que vale 1 hora.
  - S3 (HUB_DOWNLOADS_BUCKET): s3://<bucket>/_downloads/<org>/<tarefa>/<arquivo> + link assinado
  - instalação própria: <HUB_DOWNLOADS_DIR>/<token>/<arquivo>, servido pelo nginx em /baixar/
Os dados pessoais já saem tratados (pseudonimizados na leitura), como estão no destino.
"""

from __future__ import annotations

import logging
import re
import secrets
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq
from sqlalchemy.orm import Session

from hub.config import settings
from hub.connectors.base import ConnectorError
from hub.models import Execucao, Tarefa
from hub.timeutil import now

log = logging.getLogger("hub.downloads")

FORMATOS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "parquet": "application/vnd.apache.parquet",
}
LIMITE_EXCEL = 1_000_000  # o Excel abre até 1.048.576 linhas
LIMITE_LINHAS = 5_000_000  # acima disso, CSV/Excel ficam pesados demais: só Parquet
VALIDADE = 3600


def locais(execucao: Execucao) -> dict[str, str]:
    """{stream: local da partição} que esta execução gravou."""
    est = execucao.estatisticas or {}
    for etapa in ("refine", "entrega"):
        bloco = est.get(etapa)
        if isinstance(bloco, dict):
            achados = {s: d["local"] for s, d in bloco.items() if isinstance(d, dict) and d.get("local")}
            if achados:
                return achados
    return {s: d["local"] for s, d in est.items() if isinstance(d, dict) and str(d.get("local", "")).strip()}


def _s3():
    import boto3

    return boto3.client("s3", region_name=settings().aws_region)


def _partes(local: str, run: str, pasta: Path) -> list[Path]:
    """Os Parquet desta execução na partição, em disco (do S3, baixados para `pasta`)."""
    prefixo_run = f"part-{run}-"
    if local.startswith("s3://"):
        u = urlparse(local)
        bucket, prefixo = u.netloc, u.path.strip("/") + "/"
        s3 = _s3()
        chaves, token = [], None
        while True:
            kw = {"Bucket": bucket, "Prefix": prefixo, **({"ContinuationToken": token} if token else {})}
            r = s3.list_objects_v2(**kw)
            chaves += [o["Key"] for o in r.get("Contents", []) if o["Key"].endswith(".parquet")]
            if not r.get("IsTruncated"):
                break
            token = r["NextContinuationToken"]
        desta = sorted(k for k in chaves if Path(k).name.startswith(prefixo_run))
        partes = []
        for k in desta:
            alvo = pasta / Path(k).name
            s3.download_file(bucket, k, str(alvo))
            partes.append(alvo)
    else:
        p = Path(local)
        partes = sorted(a for a in p.glob("*.parquet") if a.name.startswith(prefixo_run)) if p.exists() else []
    if not partes:
        raise ConnectorError(
            "Não encontrei os arquivos desta execução. Eles podem ter sido substituídos por uma mais nova."
        )
    return partes


def _schema(partes: list[Path]) -> pa.Schema:
    esquemas = [pq.read_schema(p) for p in partes]
    try:
        return pa.unify_schemas(esquemas, promote_options="permissive")
    except (pa.ArrowInvalid, pa.ArrowTypeError):
        # Tipos que não se conciliam entre arquivos: a coluna sai como texto.
        tipos: dict[str, set] = {}
        for e in esquemas:
            for f in e:
                tipos.setdefault(f.name, set()).add(f.type)
        return pa.schema([(n, next(iter(t)) if len(t) == 1 else pa.string()) for n, t in tipos.items()])


def _lotes(partes: list[Path], schema: pa.Schema, tamanho: int = 50_000) -> Iterator[pa.Table]:
    for p in partes:
        for lote in pq.ParquetFile(p).iter_batches(batch_size=tamanho):
            t = pa.Table.from_batches([lote])
            colunas = []
            for f in schema:
                if f.name not in t.column_names:
                    colunas.append(pa.nulls(t.num_rows, f.type))
                    continue
                c = t[f.name]
                if c.type != f.type:
                    try:
                        c = c.cast(f.type)
                    except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as exc:
                        raise ConnectorError(f"A coluna {f.name} mudou de tipo entre os arquivos: {exc}") from exc
                colunas.append(c)
            yield pa.Table.from_arrays(colunas, schema=schema)


def _linhas(partes: list[Path]) -> int:
    return sum(pq.ParquetFile(p).metadata.num_rows for p in partes)


def _nome_arquivo(conexao: str, stream: str, quando, formato: str) -> str:
    from zoneinfo import ZoneInfo

    base = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{conexao}_{stream}").strip("_")[:80]
    local = quando.astimezone(ZoneInfo(settings().timezone)) if quando.tzinfo else quando
    return f"{base}_{local:%Y-%m-%d_%H%M}.{formato}"


def _celula(ws, v):
    """Valor de uma célula do Excel. Texto que começa com = viraria fórmula no openpyxl (um dado como
    =HYPERLINK(...) executaria ao abrir): fica gravado como texto."""
    if isinstance(v, (dict, list)):
        v = str(v)
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
        from openpyxl.cell import WriteOnlyCell

        c = WriteOnlyCell(ws, value=v)
        c.data_type = "s"
        return c
    return v


def _converter(partes: list[Path], formato: str, arquivo: Path) -> int:
    """Grava os Parquet da execução em `arquivo`, no formato pedido, lote a lote. Devolve os bytes."""
    schema = _schema(partes)
    if formato == "parquet":
        with pq.ParquetWriter(arquivo, schema, compression="zstd") as w:
            for t in _lotes(partes, schema):
                w.write_table(t)
    elif formato == "csv":
        with arquivo.open("wb") as fh:
            # Texto em UTF-8 com BOM: o Excel brasileiro abre acentos certo com duplo clique.
            fh.write("\ufeff".encode())
            with pacsv.CSVWriter(fh, schema) as w:
                for t in _lotes(partes, schema):
                    w.write_table(t)
    else:
        from openpyxl import Workbook

        wb = Workbook(write_only=True)  # grava as linhas em disco à medida que entram
        ws = wb.create_sheet("dados")
        ws.append(schema.names)
        for t in _lotes(partes, schema):
            for linha in zip(*(c.to_pylist() for c in t.columns), strict=False):
                ws.append([_celula(ws, v) for v in linha])
        wb.save(arquivo)
    return arquivo.stat().st_size


def _publicar(org: str, tarefa: str, nome: str, arquivo: Path, formato: str) -> str:
    cfg = settings()
    if cfg.downloads_bucket:
        chave = f"_downloads/{org}/{tarefa}/{nome}"
        s3 = _s3()
        # upload_file manda em partes (multipart) direto do disco.
        s3.upload_file(str(arquivo), cfg.downloads_bucket, chave, ExtraArgs={"ContentType": FORMATOS[formato]})
        return s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": cfg.downloads_bucket,
                "Key": chave,
                "ResponseContentDisposition": f'attachment; filename="{nome}"',
            },
            ExpiresIn=VALIDADE,
        )
    if cfg.downloads_dir:
        raiz = Path(cfg.downloads_dir)
        _limpar(raiz)
        token = secrets.token_urlsafe(24)
        destino = raiz / token / nome
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(arquivo), destino)
        return f"{cfg.site_url}/baixar/{token}/{nome}"
    raise ConnectorError("Download não configurado neste servidor (HUB_DOWNLOADS_BUCKET ou HUB_DOWNLOADS_DIR).")


def _limpar(raiz: Path) -> None:
    """Instalação própria: apaga os downloads com mais de 1 dia."""
    if not raiz.exists():
        return
    limite = time.time() - 86400
    for pasta in raiz.iterdir():
        try:
            if pasta.is_dir() and pasta.stat().st_mtime < limite:
                shutil.rmtree(pasta, ignore_errors=True)
        except OSError:
            pass


def baixar_dados(session: Session, t: Tarefa) -> dict:
    formato = (t.entrada or {}).get("formato", "csv")
    if formato not in FORMATOS:
        raise ConnectorError("Formato inválido: use csv, xlsx ou parquet.")
    e = session.get(Execucao, uuid.UUID(str(t.alvo_id)))
    if e is None or e.organizacao_id != t.organizacao_id:
        raise ConnectorError("Execução não encontrada.")
    if e.status != "ok":
        raise ConnectorError("Só dá para baixar os dados de uma execução concluída.")
    streams = locais(e)
    pedido = (t.entrada or {}).get("stream")
    if pedido:
        streams = {s: v for s, v in streams.items() if s == pedido}
    if not streams:
        raise ConnectorError("Esta execução não gravou arquivos para baixar (o destino é um banco de dados?).")

    run = str(e.id).replace("-", "")[:8]
    quando = e.finalizada_em or now()
    nome_cx = e.conexao.nome if e.conexao else "dados"
    arquivos = []
    for stream, local in streams.items():
        with tempfile.TemporaryDirectory(prefix="rowstream-download-") as tmp:
            pasta = Path(tmp)
            partes = _partes(local, run, pasta)
            linhas = _linhas(partes)
            fmt = formato
            aviso = ""
            if fmt == "xlsx" and linhas > LIMITE_EXCEL:
                fmt, aviso = "csv", f"{linhas:,} linhas passam do limite do Excel: enviado em CSV.".replace(",", ".")
            if fmt != "parquet" and linhas > LIMITE_LINHAS:
                fmt, aviso = "parquet", "Arquivo grande demais para CSV/Excel: enviado em Parquet."
            nome = _nome_arquivo(nome_cx, stream, quando, fmt)
            saida = pasta / f"saida.{fmt}"
            tamanho = _converter(partes, fmt, saida)
            url = _publicar(str(e.organizacao_id), str(t.id), nome, saida, fmt)
        arquivos.append(
            {
                "stream": stream,
                "nome": nome,
                "url": url,
                "formato": fmt,
                "linhas": linhas,
                "bytes": tamanho,
                "partes": len(partes),
                "aviso": aviso,
            }
        )
        log.info("download %s: %s (%d linhas, %d bytes)", t.id, nome, linhas, tamanho)
    return {"arquivos": arquivos, "expira_em": (now() + timedelta(seconds=VALIDADE)).isoformat()}
