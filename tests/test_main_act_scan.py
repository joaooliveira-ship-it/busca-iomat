import unittest
from unittest.mock import patch

import pymupdf

import main


def make_pdf(page_texts):
    doc = pymupdf.open()
    for text in page_texts:
        page = doc.new_page()
        if text:
            page.insert_text((50, 80), text, fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


class ExtractPdfPagesTests(unittest.TestCase):
    def test_extracts_all_pages_and_reports_blank_page_after_ocr(self):
        pdf = make_pdf([
            "AUTORIZACAO DE CURSO TECNICO EM ENFERMAGEM",
            "",
        ])
        pages, stats = main.extract_pdf_pages(pdf)
        self.assertEqual(len(pages), 2)
        self.assertEqual(stats["total_paginas_pdf"], 2)
        self.assertIn(2, stats["paginas_sem_texto_apos_ocr"])


class RunEtecActScanTests(unittest.TestCase):
    def test_selects_largest_pdf_and_runs_detector_without_sheet_or_webhook(self):
        small_pdf = make_pdf(["Arquivo curto de teste."])
        main_pdf = make_pdf([
            "AUTORIZACAO DE CURSO. Fica autorizada a oferta do curso TECNICO EM ENFERMAGEM. ETEC DE CUIABA.",
            "Publicada, registrada, cumpra-se. Cuiaba-MT.",
        ])
        editions = [
            {"id": "100", "numero": 29374, "data": "2026-12-10"},
            {"id": "101", "numero": 29374, "data": "2026-12-10"},
        ]

        with patch.object(main, "obter_diario", return_value={"id": 1, "nome": "Diario Oficial"}), \
             patch.object(main, "get_editions", return_value=editions), \
             patch.object(main, "download_pdf", side_effect=lambda diary_id, eid: small_pdf if eid == "100" else main_pdf):
            report = main.run_etec_act_scan(
                main.date(2026, 12, 10),
                "1",
                "regras_atos.json",
                "etecs_mt.json",
            )

        self.assertEqual(report["edicoes_identificadas"], 2)
        self.assertEqual(report["edicoes_consultadas"], 1)
        self.assertEqual(report["pdfs_baixados"], 2)
        self.assertEqual(report["resultados"][0]["edicao_id"], "101")
        self.assertEqual(report["resultados"][0]["extracao"]["total_paginas_pdf"], 2)
        self.assertEqual(report["pdfs_menores_ignorados"][0]["edicao_id"], "100")
        self.assertGreaterEqual(report["total_candidatos"], 1)
        self.assertTrue(report["sem_planilha"])
        self.assertTrue(report["sem_webhook"])

    def test_group_is_not_scanned_if_one_pdf_cannot_be_compared(self):
        good_pdf = make_pdf(["PDF principal com texto suficiente para leitura."])
        editions = [
            {"id": "200", "numero": 29375, "data": "2026-12-11"},
            {"id": "201", "numero": 29375, "data": "2026-12-11"},
        ]

        def fake_download(diary_id, edition_id):
            if edition_id == "201":
                raise main.BuscaIOMATError("falha simulada no download")
            return good_pdf

        with patch.object(main, "obter_diario", return_value={"id": 1, "nome": "Diario Oficial"}), \
             patch.object(main, "get_editions", return_value=editions), \
             patch.object(main, "download_pdf", side_effect=fake_download):
            report = main.run_etec_act_scan(
                main.date(2026, 12, 11),
                "1",
                "regras_atos.json",
                "etecs_mt.json",
            )

        self.assertEqual(report["edicoes_consultadas"], 0)
        self.assertEqual(report["status"], "COLETA_INCOMPLETA_VER_ERROS")
        self.assertTrue(any("seleção bloqueada" in item for item in report["erros"]))

    def test_tie_for_largest_pdf_is_blocked(self):
        candidates = [
            {"edition_id": "a", "total_paginas_pdf": 348},
            {"edition_id": "b", "total_paginas_pdf": 348},
        ]
        with self.assertRaises(main.BuscaIOMATError):
            main.select_main_pdf(candidates)


if __name__ == "__main__":
    unittest.main(verbosity=2)
