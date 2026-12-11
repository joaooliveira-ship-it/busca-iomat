#!/usr/bin/env python3
"""Converte o relatório JSON do Busca IOMAT em planilha XLSX, sem reclassificar candidatos."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo


def _join(values: Any, key: str | None = None) -> str:
    if not isinstance(values, list):
        return ""
    out = []
    for value in values:
        if isinstance(value, dict):
            item = value.get(key, "") if key else ""
        else:
            item = value
        if item not in (None, ""):
            out.append(str(item))
    return "; ".join(dict.fromkeys(out))


def _pages(candidate: dict[str, Any]) -> str:
    pages = candidate.get("paginas_envolvidas") or []
    vals = []
    for p in pages:
        if isinstance(p, dict):
            printed = p.get("pagina_impressa")
            physical = p.get("pagina_fisica_pdf")
            val = f"impressa {printed}" if printed else ""
            if physical:
                val += f" (PDF {physical})"
            if val:
                vals.append(val)
    return "; ".join(dict.fromkeys(vals))


def build_rows(report: dict[str, Any]) -> list[list[Any]]:
    headers = [
        "Data do Diário", "Diário", "Edição", "ID da edição",
        "Número do ato CEE", "Status identificado", "Decisão identificada",
        "Código ETEC", "Município de referência da ETEC",
        "Cursos encontrados", "Páginas", "Evidência institucional",
        "Trecho do ato / evidência", "Classificação do escopo",
    ]
    rows: list[list[Any]] = []
    for edition in report.get("resultados", []):
        detection = edition.get("deteccao", {})
        for candidate in detection.get("candidatos", []):
            etec_evidence = candidate.get("etecs_evidencias") or []
            courses = candidate.get("cursos_encontrados") or []
            # Uma linha por candidato, mantendo todos os vínculos encontrados no texto.
            rows.append([
                report.get("data", ""),
                (report.get("diario") or {}).get("nome", ""),
                edition.get("numero_edicao", ""),
                edition.get("edicao_id", ""),
                candidate.get("numero_ato_cee", ""),
                candidate.get("status", ""),
                candidate.get("decisao_regulatoria", ""),
                _join(etec_evidence, "codigo"),
                _join(etec_evidence, "municipio_referencia"),
                _join(courses, "expressao_original"),
                _pages(candidate),
                _join(etec_evidence, "nivel_evidencia"),
                (candidate.get("tipo_de_ato") or {}).get("trecho_evidencia", ""),
                ("VINCULADO ÀS 17 ETECs" if etec_evidence else "FORA DO ESCOPO DAS 17 ETECs"),
            ])
    return [headers, *rows]


def create_workbook(report: dict[str, Any], output: Path) -> int:
    wb = Workbook()
    ws = wb.active
    ws.title = "Candidatos"
    rows = build_rows(report)
    for row in rows:
        ws.append(row)

    header_fill = PatternFill("solid", fgColor="17365D")
    for cell in ws[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    ws.row_dimensions[1].height = 32

    widths = [15, 20, 12, 14, 18, 42, 24, 14, 28, 42, 28, 35, 100, 34]
    for index, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    if ws.max_row >= 2:
        table = Table(displayName="CandidatosIOMAT", ref=ws.dimensions)
        table.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2", showFirstColumn=False,
            showLastColumn=False, showRowStripes=True, showColumnStripes=False
        )
        ws.add_table(table)

    audit = wb.create_sheet("Resumo")
    etec_count = sum(
        1 for edition in report.get("resultados", [])
        for candidate in (edition.get("deteccao", {}) or {}).get("candidatos", [])
        if candidate.get("etecs_evidencias")
    )
    outside_count = max(0, len(rows) - 1 - etec_count)
    summary = [
        ["Campo", "Valor"],
        ["Data", report.get("data", "")],
        ["Status da execução", report.get("status", "")],
        ["Diário", (report.get("diario") or {}).get("nome", "")],
        ["Edições consultadas", report.get("edicoes_consultadas", "")],
        ["PDFs baixados", report.get("pdfs_baixados", "")],
        ["Total de candidatos", report.get("total_candidatos", len(rows) - 1)],
        ["Candidatos vinculados às 17 ETECs", etec_count],
        ["Candidatos fora do escopo institucional", outside_count],
        ["Erros", _join(report.get("erros", []))],
        ["Sem planilha no relatório original", report.get("sem_planilha", "")],
        ["Observação", report.get("observacao", "")],
    ]
    for row in summary:
        audit.append(row)
    for cell in audit[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
    audit.column_dimensions["A"].width = 38
    audit.column_dimensions["B"].width = 110
    for row in audit.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output)
    return max(0, len(rows) - 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="reports/resultado.json")
    parser.add_argument("--output", default="reports/planilha_atos.xlsx")
    args = parser.parse_args()
    report = json.loads(Path(args.input).read_text(encoding="utf-8"))
    count = create_workbook(report, Path(args.output))
    print(f"Planilha criada: {args.output} | candidatos registrados: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
