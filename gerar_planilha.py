
    
  
#!/usr/bin/env python3
"""Gera planilha do Busca IOMAT separando atos das 17 ETECs e atos fora do escopo.
Não altera o detector, as regras, os candidatos nem a classificação jurídica.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo


HEADERS = [
    "Data do Diário", "Diário", "Edição", "ID da edição",
    "Número do ato CEE", "Classificação no radar", "Decisão identificada",
    "Código ETEC", "Município da ETEC", "Curso técnico identificado",
    "Páginas", "Evidência institucional", "Trecho do ato / evidência",
    "Classificação do escopo",
    "Motivo da separação",
]


def _join(values: Any, key: str | None = None) -> str:
    if not isinstance(values, list):
        return ""
    result = []
    for value in values:
        item = value.get(key, "") if isinstance(value, dict) and key else (
            value if not isinstance(value, dict) else ""
        )
        if item not in (None, ""):
            result.append(str(item))
    return "; ".join(dict.fromkeys(result))


def _pages(candidate: dict[str, Any]) -> str:
    result = []
    for page in candidate.get("paginas_envolvidas") or []:
        if isinstance(page, dict):
            printed = page.get("pagina_impressa")
            physical = page.get("pagina_fisica_pdf")
            label = f"impressa {printed}" if printed else ""
            if physical:
                label += f" (PDF {physical})"
            if label:
                result.append(label)
    return "; ".join(dict.fromkeys(result))


def _candidate_row(report: dict[str, Any], edition: dict[str, Any],
                   candidate: dict[str, Any], reason: str) -> list[Any]:
    evidence = candidate.get("etecs_evidencias") or []
    courses = candidate.get("cursos_encontrados") or []
    return [
        report.get("data", ""),
        (report.get("diario") or {}).get("nome", ""),
        edition.get("numero_edicao", ""),
        edition.get("edicao_id", ""),
        candidate.get("numero_ato_cee", ""),
        candidate.get("status", ""),
        candidate.get("decisao_regulatoria", ""),
        _join(evidence, "codigo"),
        _join(evidence, "municipio_referencia"),
        _join(courses, "expressao_original"),
        _pages(candidate),
        _join(evidence, "nivel_evidencia"),
        (candidate.get("tipo_de_ato") or {}).get("trecho_evidencia", ""),
        "VINCULADO ÀS 17 ETECs" if (candidate.get("etecs_evidencias") or []) else "FORA DO ESCOPO DAS 17 ETECs",
        reason,
    ]


def split_candidates(report: dict[str, Any]) -> tuple[list[list[Any]], list[list[Any]]]:
    """A evidência institucional já emitida pelo detector define o vínculo ETEC.
    Qualquer decisão (inclusive indeferimento) permanece na aba ETECs se houver
    evidência de uma das 17 escolas. Candidatos sem evidência ETEC vão para fora
    do escopo; não são apagados.
    """
    etec_rows = [HEADERS]
    outside_rows = [HEADERS]
    for edition in report.get("resultados", []):
        for candidate in (edition.get("deteccao") or {}).get("candidatos", []):
            evidence = candidate.get("etecs_evidencias") or []
            if evidence:
                reason = "Vínculo com ETEC identificado pelo detector; manter no monitoramento."
                etec_rows.append(_candidate_row(report, edition, candidate, reason))
            else:
                reason = (
                    "Nenhuma evidência de vínculo com as 17 ETECs no resultado do detector; "
                    "fora do escopo institucional deste radar."
                )

