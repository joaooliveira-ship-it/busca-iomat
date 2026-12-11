#!/usr/bin/env python3
"""Envia o relatório JSON do Busca IOMAT ao Apps Script da planilha homologadora."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

import requests

# ==============================================================================
# FRASES OBRIGATÓRIAS PARA GRAVAÇÃO NO GOOGLE SHEETS
# Somente atos cujo "texto_integral_ato" contenha pelo menos UMA das frases
# abaixo serão enviados para a planilha.
#
# COMO ADICIONAR NOVAS FRASES NO FUTURO:
# Basta adicionar uma nova linha entre aspas e com vírgula no final, dentro
# dos colchetes abaixo. Não precisa se preocupar com acentos ou maiúsculas.
# ==============================================================================
FRASES_OBRIGATORIAS_SHEETS = [
    "Educação Profissional Técnica",
    "Especialização Técnica",
    # "Nova frase futura aqui",
]


def _normalizar(texto: str) -> str:
    """Remove acentos, padroniza maiúsculas e junta quebras de linha/espaços."""
    decomposed = unicodedata.normalize("NFD", str(texto or ""))
    sem_acento = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", sem_acento).upper().strip()


def _ato_permitido(candidate: dict, frases_normalizadas: list[str]) -> bool:
    texto_ato = _normalizar(candidate.get("texto_integral_ato", ""))
    return any(frase in texto_ato for frase in frases_normalizadas)


def filter_report_candidates(report: dict) -> tuple[dict, int, int]:
    """Filtra os candidatos mantendo apenas atos com as frases obrigatórias."""
    frases_norm = [_normalizar(f) for f in FRASES_OBRIGATORIAS_SHEETS if str(f).strip()]
    filtered_report = dict(report)
    filtered_results = []
    mantidos = 0
    descartados = 0

    for edition in report.get("resultados", []):
        if not isinstance(edition, dict):
            continue
        edition_copy = dict(edition)
        detection = dict(edition.get("deteccao") or {})
        candidates = detection.get("candidatos") or []

        kept_candidates = []
        for candidate in candidates:
            if isinstance(candidate, dict) and _ato_permitido(candidate, frases_norm):
                kept_candidates.append(candidate)
                mantidos += 1
            else:
                descartados += 1

        detection["candidatos"] = kept_candidates
        edition_copy["deteccao"] = detection
        filtered_results.append(edition_copy)

    filtered_report["resultados"] = filtered_results
    return filtered_report, mantidos, descartados


def send_report(report_path: Path, endpoint: str, token: str, timeout: int = 90) -> dict:
    if not endpoint.startswith("https://script.google.com/macros/s/") or not endpoint.endswith("/exec"):
        raise ValueError("IOMAT_WEBHOOK_URL deve ser a URL publicada do Apps Script, terminada em /exec.")
    if not token:
        raise ValueError("IOMAT_WEBHOOK_TOKEN não foi configurado.")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report.get("resultados"), list):
        raise ValueError("Relatório JSON não contém a lista resultados.")

    filtered_report, mantidos, descartados = filter_report_candidates(report)
    if mantidos == 0:
        return {
            "success": True,
            "skipped": True,
            "candidatosRecebidos": 0,
            "gravados": 0,
            "duplicados": 0,
            "descartados": descartados,
            "aba": "-",
        }

    payload = dict(filtered_report)
    payload["action"] = "busca_iomat_gravar"
    payload["secret"] = token
    payload["run_id"] = os.environ.get("GITHUB_RUN_ID", "")

    response = requests.post(endpoint, json=payload, timeout=timeout, allow_redirects=True)
    response.raise_for_status()
    try:
        result = response.json()
    except ValueError as exc:
        raise RuntimeError(
            "Apps Script não retornou JSON. Verifique se a implantação é um App da Web "
            "e se o acesso está configurado como Qualquer pessoa."
        ) from exc
    if not result.get("success"):
        raise RuntimeError("Apps Script recusou a gravação: " + str(result.get("error", "erro não informado")))
    result["descartados"] = descartados
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="reports/resultado.json")
    args = parser.parse_args()
    endpoint = os.environ.get("IOMAT_WEBHOOK_URL", "").strip()
    token = os.environ.get("IOMAT_WEBHOOK_TOKEN", "")
    result = send_report(Path(args.input), endpoint, token)
    if result.get("skipped"):
        print(
            "Google Sheets: nenhum ato com as frases obrigatórias encontrado "
            f"(descartados={result.get('descartados', 0)}); envio ignorado com sucesso."
        )
        return 0
    print(
        "Google Sheets: sucesso | candidatos recebidos={candidatosRecebidos} "
        "| gravados={gravados} | duplicados={duplicados} | descartados={descartados} | aba={aba}".format(**result)
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("ERRO NO ENVIO AO GOOGLE SHEETS: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
