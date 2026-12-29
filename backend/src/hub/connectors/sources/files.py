"""Arquivos por link: CSV, Excel, JSON, Parquet e ZIP com CSVs.

O cliente informa o link (http/https, s3:// ou SFTP no roadmap) e, se o servidor pedir,
usuário e senha. Planilha do Google: use o link "Publicar na web" em CSV.
Incremental: o arquivo só é lido de novo quando o ETag/Last-Modified/tamanho mudam.
"""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from hub.connectors.base import (
    Column,
    ConnectorError,
    Field,
    ReadBatch,
    SourceConnector,
    StreamInfo,
    StreamSpec,
    arrow_type_name,
    records_to_table,
)
from hub.rede import caminho_local, cliente_http

FORMATS = ["auto", "csv", "excel", "json", "parquet", "zip"]


def _slug(name: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "arquivo"


# Limites do ZIP (contra "bomba de ZIP": arquivo pequeno que vira terabytes ao descompactar).
ZIP_MAX_ARQUIVOS = 1000
ZIP_MAX_GB = float(os.environ.get("HUB_ZIP_MAX_GB", "20"))
ZIP_MAX_TAXA = 200  # descompactado/compactado acima disso, em arquivo grande, é suspeito


def _checar_zip(membros: list[zipfile.ZipInfo]) -> None:
    if len(membros) > ZIP_MAX_ARQUIVOS:
        raise ConnectorError(f"O ZIP tem {len(membros)} arquivos; o limite é {ZIP_MAX_ARQUIVOS}.")
    total = sum(m.file_size for m in membros)
    if total > ZIP_MAX_GB * 1024**3:
        raise ConnectorError(f"O ZIP descompactado passa de {ZIP_MAX_GB:g} GB (HUB_ZIP_MAX_GB).")
    for m in membros:
        if m.file_size > 100 * 1024**2 and m.file_size > ZIP_MAX_TAXA * max(m.compress_size, 1):
            raise ConnectorError(f"{m.filename}: compressão fora do normal, parece um ZIP malicioso.")


# Arquivos grandes: lidos em lotes, nunca inteiros na memória.
LOTE = 50_000  # registros por lote (Excel e JSON)
ARQUIVO_MAX_GB = float(os.environ.get("HUB_ARQUIVO_MAX_GB", "50"))
# JSON que é um único objeto formatado em várias linhas precisa ser lido inteiro.
JSON_OBJETO_MAX_MB = float(os.environ.get("HUB_JSON_OBJETO_MAX_MB", "512"))


def _lotes(registros: Iterator[dict], colunas: list[str] | None = None) -> Iterator[pa.Table]:
    lote: list[dict] = []
    for reg in registros:
        lote.append(reg if isinstance(reg, dict) else {"valor": reg})
        if len(lote) >= LOTE:
            yield records_to_table(lote, colunas)
            lote = []
    if lote:
        yield records_to_table(lote, colunas)


def _registros_de(data) -> Iterator:
    """Lista na raiz, ou a primeira lista dentro do objeto ({"data": [...]}), ou o próprio objeto."""
    if isinstance(data, list):
        yield from data
    elif isinstance(data, dict):
        lista = next((v for v in data.values() if isinstance(v, list)), None)
        yield from (lista if lista is not None else [data])
    else:
        yield data


def _json_lista(fh: io.TextIOBase) -> Iterator:
    """Itens de um array JSON ([{...}, {...}]) lidos aos poucos: memória de um item por vez."""
    dec = json.JSONDecoder()
    buf, pos, fim = "", 0, False

    def ler() -> bool:
        nonlocal buf, pos
        bloco = fh.read(1 << 20)
        buf, pos = buf[pos:] + bloco, 0
        return bool(bloco)

    while True:
        while True:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos < len(buf) or fim:
                break
            fim = not ler()
        if pos >= len(buf):
            raise ConnectorError("O JSON terminou antes de fechar a lista (falta o ]).")
        if buf[pos] == "]":
            return
        try:
            item, end = dec.raw_decode(buf, pos)
        except json.JSONDecodeError as exc:
            if fim:
                raise ConnectorError(f"JSON inválido: {exc.msg} (posição {exc.pos}).") from exc
            fim = not ler()
            continue
        if end == len(buf) and not fim:
            # Um número no fim do bloco pode continuar no próximo (12|34): lê mais e decodifica de novo.
            fim = not ler()
            continue
        yield item
        pos = end
        if pos > 1 << 20:
            buf, pos = buf[pos:], 0


def _json_registros(path: Path) -> Iterator:
    """Array JSON, JSON Lines (um objeto por linha) ou um objeto; sem carregar arquivos grandes."""
    with path.open(encoding="utf-8-sig") as fh:
        primeiro = ""
        while not primeiro:
            c = fh.read(1)
            if not c:
                return
            if not c.isspace():
                primeiro = c
        if primeiro == "[":
            yield from _json_lista(fh)
            return
        linha = primeiro + fh.readline()
        try:
            obj = json.loads(linha)
        except json.JSONDecodeError:
            obj = None
        if obj is not None:
            # JSON Lines. Se for uma linha só, vale como objeto ({"data": [...]}).
            seguinte = next((ln for ln in fh if ln.strip()), None)
            if seguinte is None:
                yield from _registros_de(obj)
                return
            yield obj
            yield json.loads(seguinte)
            for ln in fh:
                if ln.strip():
                    yield json.loads(ln)
            return
    # Um objeto formatado em várias linhas: só dá para ler inteiro.
    if path.stat().st_size > JSON_OBJETO_MAX_MB * 1024**2:
        raise ConnectorError(
            f"JSON de objeto único acima de {JSON_OBJETO_MAX_MB:g} MB. "
            "Use uma lista ([...]) ou JSON Lines (um objeto por linha), que são lidos em partes."
        )
    with path.open(encoding="utf-8-sig") as fh:
        yield from _registros_de(json.load(fh))


class FileSource(SourceConnector):
    key = "arquivo"
    title = "Arquivo por link (CSV, Excel, JSON, Parquet, ZIP)"
    category = "arquivo"
    description = "Um link para o arquivo: site, S3, planilha do Google publicada em CSV."
    fields = [
        Field("url", "Link do arquivo", type="url", placeholder="https://.../relatorio.csv"),
        Field("format", "Formato", type="select", options=FORMATS, default="auto", required=False),
        Field("username", "Usuário (se o link pedir login)", required=False),
        Field("password", "Senha (se o link pedir login)", type="password", secret=True, required=False),
        Field(
            "delimiter",
            "Separador do CSV",
            required=False,
            default="auto",
            advanced=True,
            help="auto detecta ; , | ou tab",
        ),
        Field(
            "encoding",
            "Codificação",
            required=False,
            default="auto",
            advanced=True,
            options=["auto", "utf-8", "latin1"],
            type="select",
        ),
        Field("sheet", "Aba do Excel", required=False, advanced=True, help="Vazio = todas as abas"),
        Field("aws_access_key_id", "AWS access key (s3://)", required=False, advanced=True),
        Field(
            "aws_secret_access_key",
            "AWS secret key (s3://)",
            type="password",
            secret=True,
            required=False,
            advanced=True,
        ),
    ]

    # ------------------------------------------------------------------ download
    def _fmt(self, name: str) -> str:
        fmt = self.config.get("format") or "auto"
        if fmt != "auto":
            return fmt
        ext = Path(urlparse(name).path).suffix.lower()
        return {
            ".csv": "csv",
            ".txt": "csv",
            ".tsv": "csv",
            ".xlsx": "excel",
            ".xlsm": "excel",
            ".json": "json",
            ".jsonl": "json",
            ".parquet": "parquet",
            ".zip": "zip",
        }.get(ext, "csv")

    def _version(self) -> str:
        url = self.config["url"]
        if url.startswith("s3://"):
            u = urlparse(url)
            head = self._s3().head_object(Bucket=u.netloc, Key=u.path.lstrip("/"))
            return f"{head.get('ETag')}:{head.get('ContentLength')}"
        if url.startswith(("http://", "https://")):
            with self._http() as client:
                resp = client.head(url)
                if resp.status_code >= 400:
                    return ""
                h = resp.headers
                return f"{h.get('etag', '')}:{h.get('last-modified', '')}:{h.get('content-length', '')}"
        p = caminho_local(url)
        return f"{p.stat().st_mtime_ns}:{p.stat().st_size}" if p.exists() else ""

    def _http(self) -> httpx.Client:
        auth = None
        if self.config.get("username"):
            auth = (self.config["username"], self.config.get("password") or "")
        return cliente_http(
            auth=auth,
            follow_redirects=True,
            timeout=httpx.Timeout(120, connect=20),
            headers={"User-Agent": "Rowstream/0.1 (+https://rowstream.com.br)"},
        )

    def _s3(self):
        import boto3

        kwargs = {}
        if self.config.get("aws_access_key_id"):
            kwargs = {
                "aws_access_key_id": self.config["aws_access_key_id"],
                "aws_secret_access_key": self.config.get("aws_secret_access_key"),
            }
        return boto3.client("s3", **kwargs)

    def _download(self, target: Path) -> Path:
        url = self.config["url"]
        try:
            if url.startswith("s3://"):
                u = urlparse(url)
                s3, chave = self._s3(), u.path.lstrip("/")
                tamanho = s3.head_object(Bucket=u.netloc, Key=chave).get("ContentLength", 0)
                if tamanho > ARQUIVO_MAX_GB * 1024**3:
                    raise ConnectorError(f"O arquivo passa de {ARQUIVO_MAX_GB:g} GB (HUB_ARQUIVO_MAX_GB).")
                s3.download_file(u.netloc, chave, str(target))
            elif url.startswith(("http://", "https://")):
                with self._http() as client, client.stream("GET", url) as resp:
                    if resp.status_code in (401, 403):
                        raise ConnectorError("O link pediu login: confira usuário e senha (ou se o link é público).")
                    if resp.status_code == 404:
                        raise ConnectorError("Arquivo não encontrado (404). Confira o link.")
                    resp.raise_for_status()
                    total = 0
                    with target.open("wb") as fh:
                        for chunk in resp.iter_bytes(1 << 20):
                            total += len(chunk)
                            if total > ARQUIVO_MAX_GB * 1024**3:
                                raise ConnectorError(f"O arquivo passa de {ARQUIVO_MAX_GB:g} GB (HUB_ARQUIVO_MAX_GB).")
                            fh.write(chunk)
            else:
                return caminho_local(url)
        except ConnectorError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ConnectorError(f"Não consegui baixar o arquivo: {exc}") from exc
        return target

    # ------------------------------------------------------------------ leitura
    def _encoding(self, sample: bytes) -> str:
        enc = self.config.get("encoding") or "auto"
        if enc != "auto":
            return enc
        try:
            sample.decode("utf-8")
            return "utf-8"
        except UnicodeDecodeError as exc:
            # Amostra cortada no meio de um caractere multibyte ainda é UTF-8.
            if exc.start >= len(sample) - 3:
                return "utf-8"
            return "latin1"

    def _delimiter(self, text: str) -> str:
        d = self.config.get("delimiter") or "auto"
        if d != "auto":
            return "\t" if d in ("tab", "\\t") else d
        try:
            return csv.Sniffer().sniff(text[:20000], delimiters=";,|\t").delimiter
        except csv.Error:
            return ","

    def _csv_batches(self, raw: io.BytesIO | Path) -> Iterator[pa.Table]:
        if isinstance(raw, Path):
            with raw.open("rb") as fh:
                sample = fh.read(1 << 16)
            source = str(raw)
        else:
            sample = raw.read(1 << 16)
            raw.seek(0)
            source = raw
        enc = self._encoding(sample)
        delim = self._delimiter(sample.decode(enc, errors="replace"))
        reader = pacsv.open_csv(
            source,
            read_options=pacsv.ReadOptions(encoding=enc, block_size=32 << 20),
            parse_options=pacsv.ParseOptions(delimiter=delim, newlines_in_values=True),
            convert_options=pacsv.ConvertOptions(strings_can_be_null=True),
        )
        for batch in reader:
            yield pa.Table.from_batches([batch])

    def _tables(self, path: Path, name: str) -> Iterator[tuple[str, pa.Table]]:
        fmt = self._fmt(name)
        stem = _slug(Path(urlparse(name).path).stem)
        if fmt == "csv":
            for t in self._csv_batches(path):
                yield stem, t
        elif fmt == "parquet":
            pf = pq.ParquetFile(path)
            for batch in pf.iter_batches(batch_size=100_000):
                yield stem, pa.Table.from_batches([batch])
        elif fmt == "json":
            try:
                for t in _lotes(_json_registros(path)):
                    yield stem, t
            except json.JSONDecodeError as exc:
                raise ConnectorError(f"JSON inválido: {exc.msg} (linha {exc.lineno}).") from exc
        elif fmt == "excel":
            from openpyxl import load_workbook

            wb = load_workbook(path, read_only=True, data_only=True)
            sheets = [self.config["sheet"]] if self.config.get("sheet") else wb.sheetnames
            for sheet in sheets:
                rows = wb[sheet].iter_rows(values_only=True)
                header = next(rows, None)
                if not header:
                    continue
                cols = [str(h) if h is not None else f"coluna_{i + 1}" for i, h in enumerate(header)]
                nome = f"{stem}_{_slug(sheet)}" if len(sheets) > 1 else stem
                registros = (dict(zip(cols, r, strict=False)) for r in rows if any(v is not None for v in r))
                for t in _lotes(registros, cols):
                    yield nome, t
            wb.close()
        elif fmt == "zip":
            with zipfile.ZipFile(path) as zf:
                membros = [m for m in zf.infolist() if not m.is_dir()]
                _checar_zip(membros)
                for member in membros:
                    # Todos os CSVs do ZIP formam um stream só (ex.: um arquivo por UF).
                    # Extrai um arquivo por vez para o disco: CSVs grandes não vão para a memória.
                    extracted = Path(zf.extract(member, path.parent / "zip"))
                    try:
                        for t in self._csv_batches(extracted):
                            yield stem, t
                    finally:
                        extracted.unlink(missing_ok=True)
        else:
            raise ConnectorError(f"Formato não suportado: {fmt}")

    def check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._download(Path(tmp) / "arquivo")
            if not path.exists() or path.stat().st_size == 0:
                raise ConnectorError("O arquivo está vazio.")

    def discover(self) -> list[StreamInfo]:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._download(Path(tmp) / "arquivo")
            seen: dict[str, StreamInfo] = {}
            for name, table in self._tables(path, self.config["url"]):
                if name not in seen:
                    seen[name] = StreamInfo(
                        name=name,
                        columns=[Column(f.name, arrow_type_name(f.type)) for f in table.schema],
                        supports_incremental=True,
                        description="incremental = só relê quando o arquivo mudar",
                    )
            return list(seen.values())

    def read(self, stream: StreamSpec, state: dict) -> Iterator[ReadBatch]:
        version = self._version()
        if stream.sync_mode == "incremental" and version and state.get("version") == version:
            return
        with tempfile.TemporaryDirectory() as tmp:
            path = self._download(Path(tmp) / "arquivo")
            emitted = False
            for name, table in self._tables(path, self.config["url"]):
                if name != stream.name:
                    continue
                emitted = True
                yield ReadBatch(table, None)
            if emitted:
                yield ReadBatch(pa.table({}), {"version": version})
