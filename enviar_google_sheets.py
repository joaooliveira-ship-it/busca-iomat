#!/usr/bin/env python3
"""Envia o relatório JSON do Busca IOMAT ao Apps Script da planilha homologadora."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import requests


def send_report(report_path: Path, endpoint: str, token: str, timeout: int = 90) -> dict:
    if not endpoint.startswith("https://script.google.com/macros/s/") or not endpoint.endswith("/exec"):
        raise ValueError("IOMAT_WEBHOOK_URL deve ser a URL publicada do Apps Script, terminada em /exec.")
    if not token:
        raise ValueError("IOMAT_WEBHOOK_TOKEN não foi configurado.")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report.get("resultados"), list):
        raise ValueError("Relatório JSON não contém a lista resultados.")
    payload = dict(report)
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
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="reports/resultado.json")
    args = parser.parse_args()
    endpoint = os.environ.get("IOMAT_WEBHOOK_URL", "").strip()
    token = os.environ.get("IOMAT_WEBHOOK_TOKEN", "")
    result = send_report(Path(args.input), endpoint, token)
    print(
        "Google Sheets: sucesso | candidatos recebidos={candidatosRecebidos} "
        "| gravados={gravados} | duplicados={duplicados} | aba={aba}".format(**result)
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("ERRO NO ENVIO AO GOOGLE SHEETS: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
