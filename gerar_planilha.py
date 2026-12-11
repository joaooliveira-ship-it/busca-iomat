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
                outside_rows.append(_candidate_row(report, edition, candidate, reason))
    return etec_rows, outside_rows


def _format_sheet(ws, rows: list[list[Any]], table_name: str) -> None:
    for row in rows:
        ws.append(row)
    fill = PatternFill("solid", fgColor="17365D")
    for cell in ws[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    ws.row_dimensions[1].height = 34
    widths = [15, 20, 12, 14, 18, 42, 24, 14, 28, 42, 28, 35, 100, 65]
    for index, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    if ws.max_row >= 2:
        table = Table(displayName=table_name, ref=ws.dimensions)
        table.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2", showFirstColumn=False,
            showLastColumn=False, showRowStripes=True, showColumnStripes=False
        )
        ws.add_table(table)


def create_workbook(report: dict[str, Any], output: Path) -> tuple[int, int]:
    etec_rows, outside_rows = split_candidates(report)
    wb = Workbook()
    ws = wb.active
    ws.title = "Atos das ETECs"
    _format_sheet(ws, etec_rows, "AtosETECs")
    outside = wb.create_sheet("Fora do escopo")
    _format_sheet(outside, outside_rows, "AtosForaEscopo")

    summary = wb.create_sheet("Resumo")
    summary_rows = [
        ["Campo", "Valor"],
        ["Data", report.get("data", "")],
        ["Status da execução", report.get("status", "")],
        ["Diário", (report.get("diario") or {}).get("nome", "")],
        ["Edições consultadas", report.get("edicoes_consultadas", "")],
        ["PDFs baixados", report.get("pdfs_baixados", "")],
        ["Total de candidatos examinados", len(etec_rows) + len(outside_rows) - 2],
        ["Atos vinculados às ETECs", len(etec_rows) - 1],
        ["Candidatos fora do escopo", len(outside_rows) - 1],
        ["Erros", _join(report.get("erros", []))],
        ["Observação", report.get("observacao", "")],
    ]
    for row in summary_rows:
        summary.append(row)
    for cell in summary[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="17365D")
    summary.column_dimensions["A"].width = 38
    summary.column_dimensions["B"].width = 110
    for row in summary.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output)
    return len(etec_rows) - 1, len(outside_rows) - 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="reports/resultado.json")
    parser.add_argument("--output", default="reports/planilha_atos.xlsx")
    args = parser.parse_args()
    report = json.loads(Path(args.input).read_text(encoding="utf-8"))
    etecs, outside = create_workbook(report, Path(args.output))
    print(f"Planilha criada: {args.output} | ETECs: {etecs} | fora do escopo: {outside}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
