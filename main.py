#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Busca textual independente no Diário Oficial de Mato Grosso (IOMAT).

- Consulta o diário e as edições de uma única data.
- Baixa o PDF oficial de cada edição retornada.
- Pesquisa um termo em todas as páginas com texto extraível.
- Compara a página impressa do PDF com a página esperada.
- Gera relatório JSON local; não acessa planilhas, webhooks ou Apps Script.

A pesquisa não usa o filtro de atos das ETECs do Radar original.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import unicodedata
from datetime import date, datetime
from typing import Any
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    import pymupdf
except ImportError:  # Compatibilidade com versões antigas do pacote PyMuPDF.
    import fitz as pymupdf  # type: ignore[no-redef]

BASE_URL = os.getenv("IOMAT_BASE_URL", "https://api.iomat.mt.gov.br").rstrip("/")
API_PREFIX = "/transparencia/v1"
PORTAL_EDITIONS_URL = "https://www.iomat.mt.gov.br/apifront/portal/edicoes/edicoes_from_data.json"
TZ_MT = ZoneInfo("America/Cuiaba")
HTTP_TIMEOUT = (15, 90)
PAGE_LIMIT = 100
DEFAULT_DIARY_ID = os.getenv("IOMAT_DIARIO_ID", "1").strip() or "1"
LOG = logging.getLogger("busca_iomat")


class BuscaIOMATError(RuntimeError):
    """Erro que impede confirmar a pesquisa com segurança."""


def normalizar(texto: Any) -> str:
    """Remove acentos e padroniza caixa e espaços para comparar termos."""
    valor = unicodedata.normalize("NFD", str(texto or ""))
    valor = "".join(ch for ch in valor if unicodedata.category(ch) != "Mn")
    valor = valor.upper()
    valor = re.sub(r"[^A-Z0-9]+", " ", valor)
    return re.sub(r"\s+", " ", valor).strip()


def parse_date(value: str) -> date:
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise argparse.ArgumentTypeError("Data inválida. Use AAAA-MM-DD ou DD/MM/AAAA.")


def build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=0.7,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.headers.update({
        "Accept": "application/json",
        "User-Agent": "BuscaIOMAT/1.0 (consulta publica de diario oficial)",
    })
    return session


SESSION = build_session()


def api_get(path: str, params: dict[str, Any] | None = None) -> Any:
    url = path if path.startswith("https://") else BASE_URL + path
    if not url.startswith(BASE_URL + "/"):
        raise BuscaIOMATError("URL externa recusada; somente a API oficial IOMAT é permitida.")
    try:
        response = SESSION.get(url, params=params, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        raise BuscaIOMATError(f"Falha de conexão com a API IOMAT: {exc}") from exc
    if not response.ok:
        raise BuscaIOMATError(
            f"IOMAT respondeu HTTP {response.status_code} em {response.url}: {response.text[:250]}"
        )
    try:
        return response.json()
    except ValueError as exc:
        raise BuscaIOMATError(
            f"A API IOMAT não retornou JSON válido (Content-Type={response.headers.get('Content-Type', '')})."
        ) from exc


def collection_items(payload: Any, origem: str) -> list[dict[str, Any]] | None:
    """Aceita os formatos de coleção já observados nas respostas da IOMAT."""
    if payload is None:
        return None
    if isinstance(payload, list):
        if all(isinstance(item, dict) for item in payload):
            return payload
        raise BuscaIOMATError(f"{origem}: a lista contém itens que não são objetos JSON.")
    if not isinstance(payload, dict):
        return None
    for key in ("data", "itens", "items", "edicoes"):
        value = payload.get(key)
        if isinstance(value, list):
            if not all(isinstance(item, dict) for item in value):
                raise BuscaIOMATError(f"{origem}: o campo {key} contém itens inválidos.")
            return value
    embedded = payload.get("_embedded")
    if isinstance(embedded, dict):
        for value in embedded.values():
            if isinstance(value, list) and all(isinstance(item, dict) for item in value):
                return value
    if payload.get("id") is not None and any(k in payload for k in ("numero", "edicao", "data")):
        return [payload]
    return None


def obter_diario(diario_id: str) -> dict[str, Any]:
    payload = api_get(f"{API_PREFIX}/diarios")
    diaries = collection_items(payload, "lista de diários")
    if diaries is None:
        raise BuscaIOMATError("A IOMAT não retornou uma lista reconhecível de diários.")
    matches = [d for d in diaries if str(d.get("id", "")).strip() == str(diario_id)]
    if len(matches) != 1:
        available = "; ".join(
            f"{d.get('id')}:{d.get('nome') or d.get('sigla') or 'sem nome'}" for d in diaries
        )
        raise BuscaIOMATError(
            f"O ID de diário {diario_id!r} não foi identificado unicamente. Diários: {available}"
        )
    diary = matches[0]
    name = normalizar(diary.get("nome") or diary.get("sigla") or "")
    if "JUSTICA" in name or "CONTAS" in name:
        raise BuscaIOMATError(f"O ID {diario_id} aponta para um diário que não é o Diário Oficial do Estado: {name}.")
    return diary


def portal_editions(day: date) -> list[dict[str, Any]] | None:
    portal = requests.Session()
    portal.headers.update({"Accept": "application/json", "User-Agent": "BuscaIOMAT/1.0"})
    try:
        response = portal.get(PORTAL_EDITIONS_URL, params={"data": day.isoformat()}, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        LOG.warning("Endpoint do portal público indisponível: %s", exc)
        return None
    if not response.ok:
        LOG.warning("Portal público respondeu HTTP %s.", response.status_code)
        return None
    try:
        return collection_items(response.json(), "portal público")
    except ValueError:
        LOG.warning("Portal público não retornou JSON válido.")
        return None


def get_editions(diary_id: str, day: date) -> list[dict[str, Any]]:
    """Consulta fontes alternativas e consolida edições da data, sem inventar ausência."""
    candidates: list[tuple[str, list[dict[str, Any]]]] = []
    diagnostics: list[str] = []

    portal_items = portal_editions(day)
    if portal_items:
        candidates.append(("portal", portal_items))
    elif portal_items == []:
        diagnostics.append("portal declarou coleção vazia")
    else:
        diagnostics.append("portal sem coleção reconhecível")

    for source, path, params in (
        ("api_legada", f"{API_PREFIX}/edicoes", {"data": day.isoformat(), "limite": PAGE_LIMIT, "pagina": 1}),
        ("api_diario", f"{API_PREFIX}/diarios/{diary_id}/edicoes", {"data": day.isoformat(), "limite": PAGE_LIMIT, "pagina": 1}),
    ):
        try:
            items = collection_items(api_get(path, params), source)
        except BuscaIOMATError as exc:
            diagnostics.append(f"{source}: {exc}")
            continue
        if items:
            candidates.append((source, items))
        elif items == []:
            diagnostics.append(f"{source} declarou coleção vazia")
        else:
            diagnostics.append(f"{source} sem coleção reconhecível")

    if not candidates:
        if any("declarou coleção vazia" in item for item in diagnostics):
            return []
        raise BuscaIOMATError("Não foi possível confirmar as edições da data. " + " | ".join(diagnostics))

    merged: dict[str, dict[str, Any]] = {}
    for source, items in candidates:
        for raw in items:
            item = dict(raw)
            eid = item.get("id") or item.get("edicao_id") or item.get("id_edicao")
            number = item.get("numero") or item.get("edicao") or item.get("numero_edicao")
            if eid is None and number is None:
                raise BuscaIOMATError(f"A fonte {source} retornou edição sem ID e sem número.")
            key = f"id:{eid}" if eid is not None else f"numero:{number}"
            merged.setdefault(key, {}).update(item)

    resolved: list[dict[str, Any]] = []
    for item in merged.values():
        eid = item.get("id") or item.get("edicao_id") or item.get("id_edicao")
        if eid is None:
            number = item.get("numero") or item.get("edicao") or item.get("numero_edicao")
            payload = api_get(
                f"{API_PREFIX}/diarios/{diary_id}/edicoes",
                {"edicao": str(number), "data": day.isoformat(), "limite": PAGE_LIMIT, "pagina": 1},
            )
            matches = collection_items(payload, "resolução de ID da edição") or []
            exact = [m for m in matches if str(m.get("numero") or m.get("edicao") or "") == str(number)]
            if len(exact) != 1 or not (exact[0].get("id") or exact[0].get("edicao_id")):
                raise BuscaIOMATError(f"Não foi possível resolver um ID único para a edição {number}.")
            item.update(exact[0])
            eid = item.get("id") or item.get("edicao_id")
        item["id"] = eid
        item.setdefault("data", day.isoformat())
        item_day = item.get("data") or item.get("data_publicacao")
        if item_day:
            parsed = None
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S"):
                try:
                    parsed = datetime.strptime(str(item_day)[:19], fmt).date()
                    break
                except ValueError:
                    continue
            if parsed and parsed != day:
                continue
        diary_name = normalizar(item.get("diario") or item.get("nome_diario") or "")
        if "JUSTICA" in diary_name or "CONTAS" in diary_name:
            continue
        resolved.append(item)

    unique: dict[str, dict[str, Any]] = {}
    for item in resolved:
        unique[str(item["id"])] = {**unique.get(str(item["id"]), {}), **item}
    return list(unique.values())


def download_pdf(diary_id: str, edition_id: str) -> bytes:
    url = f"{BASE_URL}{API_PREFIX}/diarios/{diary_id}/edicoes/{edition_id}/download"
    try:
        response = SESSION.get(url, params={"formato": "pdf"}, headers={"Accept": "application/pdf"}, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        raise BuscaIOMATError(f"Falha ao baixar PDF da edição {edition_id}: {exc}") from exc
    if not response.ok:
        raise BuscaIOMATError(f"Download do PDF da edição {edition_id} retornou HTTP {response.status_code}.")
    content = response.content or b""
    if not content.startswith(b"%PDF-"):
        raise BuscaIOMATError(
            f"A edição {edition_id} não retornou PDF válido (Content-Type={response.headers.get('Content-Type', '')}; bytes={len(content)})."
        )
    return content


def pdf_page_count(pdf_bytes: bytes) -> int:
    """Retorna a quantidade de páginas de um PDF."""
    try:
        document = pymupdf.open(
            stream=pdf_bytes,
            filetype="pdf"
        )
    except Exception as exc:
        raise BuscaIOMATError(
            f"Não foi possível verificar as páginas do PDF: {exc}"
        ) from exc

    try:
        total = int(document.page_count)

        if total < 1:
            raise BuscaIOMATError(
                "PDF sem páginas válidas."
            )

        return total

    finally:
        document.close()


def select_main_pdf(
    candidates: list[dict[str, Any]]
) -> dict[str, Any]:
    """Seleciona o PDF com maior número de páginas."""

    if not candidates:
        raise BuscaIOMATError(
            "Nenhum PDF disponível para seleção."
        )

    maior_numero_paginas = max(
        item["total_paginas_pdf"]
        for item in candidates
    )

    maiores = [
        item for item in candidates
        if item["total_paginas_pdf"] == maior_numero_paginas
    ]

    if len(maiores) != 1:
        ids = [
            str(item["edition_id"])
            for item in maiores
        ]

        raise BuscaIOMATError(
            "Empate entre PDFs com "
            f"{maior_numero_paginas} páginas. "
            f"IDs envolvidos: {ids}. "
            "Seleção automática bloqueada."
        )

    return maiores[0]


def printed_page_number(page_text: str) -> int | None:
    normalized = normalizar(page_text)
    numbers = {int(n) for n in re.findall(r"\bPAGINA\s+0*(\d+)\b", normalized)}
    return next(iter(numbers)) if len(numbers) == 1 else None


def excerpt_for(page_text: str, term: str) -> str:
    """Retorna contexto legível; usa texto normalizado se a grafia tiver acentos diferentes."""
    raw_match = re.search(re.escape(term), page_text, flags=re.IGNORECASE)
    if raw_match:
        start = max(0, raw_match.start() - 180)
        end = min(len(page_text), raw_match.end() + 240)
        return re.sub(r"\s+", " ", page_text[start:end]).strip()
    normalized = normalizar(page_text)
    target = normalizar(term)
    pos = normalized.find(target)
    if pos < 0:
        return ""
    return normalized[max(0, pos - 180):pos + len(target) + 240].strip()


def search_pdf(pdf_bytes: bytes, term: str, expected_printed_page: int) -> dict[str, Any]:
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise BuscaIOMATError(f"Não foi possível abrir o PDF oficial: {exc}") from exc

    occurrences: list[dict[str, Any]] = []
    pages_without_text: list[int] = []
    printed_labels_found: set[int] = set()
    try:
        total_pages = int(doc.page_count)
        for index in range(total_pages):
            page_text = doc.load_page(index).get_text("text") or ""
            physical_page = index + 1
            if not page_text.strip():
                pages_without_text.append(physical_page)
                continue
            printed = printed_page_number(page_text)
            if printed is not None:
                printed_labels_found.add(printed)
            if normalizar(term) in normalizar(page_text):
                occurrences.append({
                    "pagina_fisica_pdf": physical_page,
                    "pagina_impressa": printed,
                    "pagina_esperada": expected_printed_page,
                    "coincide_com_pagina_esperada": printed == expected_printed_page,
                    "trecho": excerpt_for(page_text, term),
                })
    finally:
        doc.close()

    target_page_identified = expected_printed_page in printed_labels_found
    target_page_without_text = False
    # Se não foi possível identificar a página impressa, não se presume que a página física
    # de mesmo número seja a página oficial indicada pelo usuário.
    status = ""
    if any(item["coincide_com_pagina_esperada"] for item in occurrences):
        status = "ENCONTRADO_NA_PAGINA_ESPERADA"
    elif occurrences:
        status = "ENCONTRADO_MAS_EM_OUTRA_PAGINA"
    elif pages_without_text:
        status = "INCONCLUSIVO_PODE_EXIGIR_OCR"
    elif not target_page_identified:
        status = "INCONCLUSIVO_PAGINA_IMPRESSA_NAO_IDENTIFICADA"
    else:
        status = "NAO_LOCALIZADO_NA_EDICAO"

    return {
        "status": status,
        "total_paginas_pdf": total_pages,
        "pagina_impressa_esperada_identificada": target_page_identified,
        "paginas_sem_texto_extraivel": pages_without_text,
        "ocorrencias": occurrences,
    }



def run_search(day: date, term: str, page_number: int, diary_id: str) -> dict[str, Any]:
    if not term.strip():
        raise BuscaIOMATError("O termo de pesquisa não pode ficar vazio.")
    if page_number < 1:
        raise BuscaIOMATError("A página esperada deve ser positiva.")

    diary = obter_diario(diary_id)
    editions = get_editions(diary_id, day)

    if not editions:
        return {
            "status": "NENHUMA_EDICAO_CONFIRMADA_NA_DATA",
            "data": day.isoformat(),
            "diario": diary,
            "termo": term,
            "pagina_esperada": page_number,
            "edicoes_consultadas": 0,
            "resultados": [],
            "sem_planilha": True,
            "sem_webhook": True,
        }

    # Agrupa os arquivos pelo mesmo número de edição.
    # Edições com números diferentes continuam sendo pesquisadas separadamente.
    grupos = {}

    for edition in editions:
        edition_id = str(edition["id"])

        numero = (
            edition.get("numero")
            or edition.get("edicao")
            or edition.get("numero_edicao")
        )

        chave = (
            f"numero:{normalizar(numero)}"
            if numero is not None and str(numero).strip()
            else f"id:{edition_id}"
        )

        grupos.setdefault(chave, []).append(edition)

    results = []
    errors = []
    pdfs_menores_ignorados = []
    pdfs_identificados = len(editions)
    pdfs_baixados = 0

    for chave, grupo in grupos.items():
        candidates = []
        erros_grupo = []

        # Baixa e verifica todos os PDFs do mesmo número de edição.
        for edition in grupo:
            edition_id = str(edition["id"])

            try:
                pdf = download_pdf(diary_id, edition_id)
                paginas = pdf_page_count(pdf)

                candidates.append({
                    "edition": edition,
                    "edition_id": edition_id,
                    "numero_edicao": (
                        edition.get("numero")
                        or edition.get("edicao")
                        or edition.get("numero_edicao")
                    ),
                    "pdf": pdf,
                    "pdf_bytes": len(pdf),
                    "total_paginas_pdf": paginas,
                    "data_edicao": (
                        edition.get("data")
                        or edition.get("data_publicacao")
                        or day.isoformat()
                    ),
                })

                pdfs_baixados += 1

            except BuscaIOMATError as exc:
                erros_grupo.append(
                    f"PDF {edition_id}: {exc}"
                )

        # Não escolhe um PDF se outro arquivo do mesmo grupo
        # não pôde ser baixado e comparado.
        if erros_grupo:
            errors.extend(erros_grupo)
            errors.append(
                f"Grupo {chave}: seleção bloqueada; "
                "não foi possível verificar todos os PDFs."
            )
            continue

        if not candidates:
            errors.append(
                f"Grupo {chave}: nenhum PDF válido."
            )
            continue

        # Seleciona exclusivamente o PDF com maior número de páginas.
        try:
            principal = select_main_pdf(candidates)
        except BuscaIOMATError as exc:
            errors.append(f"Grupo {chave}: {exc}")
            continue

        # Registra os arquivos menores que não serão pesquisados.
        for candidate in candidates:
            if candidate["edition_id"] != principal["edition_id"]:
                pdfs_menores_ignorados.append({
                    "edicao_id": candidate["edition_id"],
                    "numero_edicao": candidate["numero_edicao"],
                    "total_paginas_pdf": candidate["total_paginas_pdf"],
                    "motivo": "PDF menor que o principal da mesma edição.",
                })

        LOG.info(
            "PDF PRINCIPAL | edição=%s | ID=%s | páginas=%s",
            principal["numero_edicao"],
            principal["edition_id"],
            principal["total_paginas_pdf"],
        )

        # Pesquisa somente no PDF principal selecionado.
        audit = search_pdf(
            principal["pdf"],
            term,
            page_number,
        )

        results.append({
            "edicao_id": principal["edition_id"],
            "numero_edicao": principal["numero_edicao"],
            "data_edicao": principal["data_edicao"],
            "pdf_bytes": principal["pdf_bytes"],
            "arquivos_pdf_do_mesmo_numero": len(candidates),
            **audit,
        })

    any_expected = any(
        r["status"] == "ENCONTRADO_NA_PAGINA_ESPERADA"
        for r in results
    )

    any_found = any(
        r["ocorrencias"]
        for r in results
    )

    if errors:
        overall = "COLETA_INCOMPLETA_VER_ERROS"
    elif any_expected:
        overall = "ENCONTRADO_NA_PAGINA_ESPERADA"
    elif any_found:
        overall = "ENCONTRADO_MAS_EM_OUTRA_PAGINA"
    elif any(r["status"].startswith("INCONCLUSIVO") for r in results):
        overall = "INCONCLUSIVO_REQUER_VERIFICACAO"
    else:
        overall = "NAO_LOCALIZADO_NAS_EDICOES_CONSULTADAS"

    return {
        "status": overall,
        "data": day.isoformat(),
        "diario": diary,
        "termo": term,
        "pagina_esperada": page_number,
        "edicoes_identificadas": pdfs_identificados,
        "edicoes_consultadas": len(results),
        "pdfs_baixados": pdfs_baixados,
        "pdfs_menores_ignorados": pdfs_menores_ignorados,
        "erros": errors,
        "resultados": results,
        "sem_planilha": True,
        "sem_webhook": True,
    }




def extract_pdf_pages(pdf_bytes: bytes) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extrai todas as páginas; tenta OCR em páginas sem texto ou com texto mínimo."""
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise BuscaIOMATError(f"Não foi possível abrir o PDF para leitura integral: {exc}") from exc

    pages: list[dict[str, Any]] = []
    ocr_attempted: list[int] = []
    ocr_succeeded: list[int] = []
    ocr_errors: list[dict[str, Any]] = []
    no_text: list[int] = []
    short_text_after_ocr: list[int] = []

    try:
        for index in range(int(doc.page_count)):
            page = doc.load_page(index)
            physical = index + 1
            text = page.get_text("text") or ""
            ocr_applied = False

            # Texto vazio ou muito curto pode indicar página escaneada.
            if len(text.strip()) < 20:
                ocr_attempted.append(physical)
                try:
                    textpage = page.get_textpage_ocr(language="por+eng", dpi=300, full=True)
                    ocr_text = page.get_text("text", textpage=textpage) or ""
                    if len(ocr_text.strip()) > len(text.strip()):
                        text = ocr_text
                        ocr_applied = True
                        ocr_succeeded.append(physical)
                except Exception as exc:
                    ocr_errors.append({"pagina_fisica_pdf": physical, "erro": str(exc)[:500]})

            if not text.strip():
                no_text.append(physical)
            elif len(text.strip()) < 20:
                short_text_after_ocr.append(physical)

            pages.append({
                "pagina_fisica_pdf": physical,
                "pagina_impressa": printed_page_number(text),
                "texto": text,
                "ocr_aplicado": ocr_applied,
            })
    finally:
        doc.close()

    return pages, {
        "total_paginas_pdf": len(pages),
        "paginas_ocr_tentado": ocr_attempted,
        "paginas_ocr_com_texto": ocr_succeeded,
        "paginas_sem_texto_apos_ocr": no_text,
        "paginas_com_texto_muito_curto_apos_ocr": short_text_after_ocr,
        "erros_ocr": ocr_errors,
    }


def run_etec_act_scan(
    day: date,
    diary_id: str,
    rules_path: str | Path | None = None,
    schools_path: str | Path | None = None,
) -> dict[str, Any]:
    """Varre PDFs principais da data e detecta candidatos aos atos das 17 ETECs."""
    try:
        from detector_atos import DetectorConfigError, detect_acts, load_config
    except ImportError as exc:
        raise BuscaIOMATError(
            "Módulo detector_atos.py ausente ou inválido. Envie-o para a raiz do repositório."
        ) from exc

    base_dir = Path(__file__).resolve().parent
    rules_file = Path(rules_path) if rules_path else base_dir / "regras_atos.json"
    schools_file = Path(schools_path) if schools_path else base_dir / "etecs_mt.json"
    try:
        rules, schools = load_config(rules_file, schools_file)
    except (DetectorConfigError, OSError, ValueError) as exc:
        raise BuscaIOMATError(f"Configuração do detector inválida: {exc}") from exc

    diary = obter_diario(diary_id)
    editions = get_editions(diary_id, day)
    if not editions:
        return {
            "status": "NENHUMA_EDICAO_CONFIRMADA_NA_DATA",
            "data": day.isoformat(),
            "diario": diary,
            "edicoes_identificadas": 0,
            "edicoes_consultadas": 0,
            "pdfs_baixados": 0,
            "resultados": [],
            "erros": [],
            "sem_planilha": True,
            "sem_webhook": True,
        }

    groups: dict[str, list[dict[str, Any]]] = {}
    for edition in editions:
        edition_id = str(edition.get("id") or edition.get("edicao_id") or edition.get("id_edicao") or "")
        if not edition_id:
            raise BuscaIOMATError("A IOMAT retornou uma edição sem identificador; varredura interrompida.")
        number = edition.get("numero") or edition.get("edicao") or edition.get("numero_edicao")
        key = f"numero:{normalizar(number)}" if number is not None and str(number).strip() else f"id:{edition_id}"
        groups.setdefault(key, []).append(edition)

    results: list[dict[str, Any]] = []
    errors: list[str] = []
    ignored_pdfs: list[dict[str, Any]] = []
    downloaded = 0

    for group_key, group in groups.items():
        candidates: list[dict[str, Any]] = []
        group_errors: list[str] = []

        # Todos os arquivos do mesmo número de edição precisam ser baixados
        # e comparados. Se algum falhar, não escolhemos um PDF por suposição.
        for edition in group:
            edition_id = str(edition.get("id") or edition.get("edicao_id") or edition.get("id_edicao"))
            try:
                pdf_bytes = download_pdf(diary_id, edition_id)
                page_count = pdf_page_count(pdf_bytes)
                number = edition.get("numero") or edition.get("edicao") or edition.get("numero_edicao")
                candidates.append({
                    "edition_id": edition_id,
                    "numero_edicao": number,
                    "pdf": pdf_bytes,
                    "pdf_bytes": len(pdf_bytes),
                    "total_paginas_pdf": page_count,
                    "data_edicao": edition.get("data") or edition.get("data_publicacao") or day.isoformat(),
                })
                downloaded += 1
            except BuscaIOMATError as exc:
                group_errors.append(f"PDF {edition_id}: {exc}")

        if group_errors:
            errors.extend(group_errors)
            errors.append(
                f"Grupo {group_key}: seleção bloqueada porque nem todos os PDFs puderam ser comparados."
            )
            continue

        if not candidates:
            errors.append(f"Grupo {group_key}: nenhum PDF válido foi baixado.")
            continue

        try:
            principal = select_main_pdf(candidates)
        except BuscaIOMATError as exc:
            errors.append(f"Grupo {group_key}: {exc}")
            continue

        smaller = []
        for candidate in candidates:
            if candidate["edition_id"] != principal["edition_id"]:
                item = {
                    "edicao_id": candidate["edition_id"],
                    "numero_edicao": candidate["numero_edicao"],
                    "total_paginas_pdf": candidate["total_paginas_pdf"],
                    "motivo": "PDF menor que o principal dentro do mesmo número de edição.",
                }
                smaller.append(item)
                ignored_pdfs.append(item)

        LOG.info(
            "PDF PRINCIPAL | edição=%s | ID=%s | páginas=%s",
            principal["numero_edicao"], principal["edition_id"], principal["total_paginas_pdf"]
        )

        try:
            page_items, extraction = extract_pdf_pages(principal["pdf"])
            detection = detect_acts(page_items, rules, schools)
        except Exception as exc:
            errors.append(f"Edição {principal['edition_id']}: falha na extração/detecção: {exc}")
            continue

        results.append({
            "edicao_id": principal["edition_id"],
            "numero_edicao": principal["numero_edicao"],
            "data_edicao": principal["data_edicao"],
            "pdf_bytes": principal["pdf_bytes"],
            "pdfs_comparados": [
                {"edicao_id": item["edition_id"], "total_paginas_pdf": item["total_paginas_pdf"]}
                for item in candidates
            ],
            "pdfs_menores_ignorados": smaller,
            "extracao": extraction,
            "deteccao": detection,
        })

    total_candidates = sum(
        len(item["deteccao"].get("candidatos", [])) for item in results
    )
    pages_without_text = sorted({
        page
        for item in results
        for page in item["extracao"].get("paginas_sem_texto_apos_ocr", [])
    })
    ocr_issues = [
        {
            "edicao_id": item["edicao_id"],
            "paginas_sem_texto": item["extracao"].get("paginas_sem_texto_apos_ocr", []),
            "paginas_com_texto_muito_curto": item["extracao"].get("paginas_com_texto_muito_curto_apos_ocr", []),
            "erros_ocr": item["extracao"].get("erros_ocr", []),
        }
        for item in results
        if (
            item["extracao"].get("paginas_sem_texto_apos_ocr")
            or item["extracao"].get("paginas_com_texto_muito_curto_apos_ocr")
            or item["extracao"].get("erros_ocr")
        )
    ]

    if errors:
        overall_status = "COLETA_INCOMPLETA_VER_ERROS"
    elif ocr_issues:
        overall_status = "COBERTURA_INCOMPLETA_PAGINAS_EXIGEM_REVISAO_OCR"
    elif total_candidates:
        overall_status = "CANDIDATOS_IDENTIFICADOS_REQUEREM_REVISAO"
    else:
        overall_status = "NENHUM_CANDIDATO_TEXTUAL_IDENTIFICADO_NAS_PAGINAS_LIDAS"

    return {
        "status": overall_status,
        "data": day.isoformat(),
        "diario": diary,
        "escopo": {
            "tipos_de_ato_configurados": len(rules["tipos_de_ato"]),
            "cursos_tecnicos_configurados": len(rules["cursos_tecnicos"]),
            "etecs_configuradas": len(schools["etecs"]),
        },
        "edicoes_identificadas": len(editions),
        "grupos_de_edicao": len(groups),
        "edicoes_consultadas": len(results),
        "pdfs_baixados": downloaded,
        "pdfs_menores_ignorados": ignored_pdfs,
        "paginas_sem_texto_apos_ocr": pages_without_text,
        "pendencias_de_ocr": ocr_issues,
        "total_candidatos": total_candidates,
        "erros": errors,
        "resultados": results,
        "sem_planilha": True,
        "sem_webhook": True,
        "observacao": (
            "O detector identifica candidatos textuais e evidências; não declara validade jurídica. "
            "Ausência de candidatos não equivale a prova de ausência de atos quando houver falha de OCR, "
            "texto extraído incompleto ou limitações do próprio padrão documental."
        ),
    }

def main() -> int:
    parser = argparse.ArgumentParser(description="Pesquisa textual ou varredura de atos técnicos no Diário Oficial de MT.")
    parser.add_argument("--modo", choices=("termo", "atos"), default="termo", help="termo=pesquisa individual; atos=varredura dos 13 tipos, 100 cursos e 17 ETECs.")
    parser.add_argument("--data", default=datetime.now(TZ_MT).date().isoformat(), help="Data: AAAA-MM-DD ou DD/MM/AAAA.")
    parser.add_argument("--termo", default="ANDRESSA CERVIERI BONAPARTE", help="Nome ou expressão a localizar.")
    parser.add_argument("--pagina", type=int, default=297, help="Página impressa esperada no Diário Oficial.")
    parser.add_argument("--diario-id", default=DEFAULT_DIARY_ID, help="ID do Diário Oficial; padrão: 1, validado contra a lista da API.")
    parser.add_argument("--regras", default=None, help="Caminho de regras_atos.json; padrão: arquivo na raiz.")
    parser.add_argument("--etecs", default=None, help="Caminho de etecs_mt.json; padrão: arquivo na raiz.")
    parser.add_argument("--output", default="reports/resultado.json", help="Caminho do relatório JSON.")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    day = parse_date(args.data)
    if args.modo == "atos":
        LOG.info("RADAR DE ATOS ETECs | data=%s | diário=%s", day.isoformat(), args.diario_id)
        report = run_etec_act_scan(day, args.diario_id, args.regras, args.etecs)
    else:
        LOG.info("BUSCA IOMAT | data=%s | termo=%s | página impressa esperada=%s", day.isoformat(), args.termo, args.pagina)
        report = run_search(day, args.termo, args.pagina, args.diario_id)

    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nRelatório salvo em: {args.output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BuscaIOMATError as exc:
        LOG.error("PESQUISA NÃO CONCLUÍDA: %s", exc)
        raise SystemExit(1)
