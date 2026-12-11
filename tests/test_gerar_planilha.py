import importlib.util
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "gerar_planilha.py"
spec = importlib.util.spec_from_file_location("gerar_planilha", MODULE_PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PlanilhaTests(unittest.TestCase):
    def test_registra_todos_os_candidatos_sem_filtrar_status(self):
        report = {
            "data": "2026-11-26",
            "diario": {"nome": "Diário Oficial"},
            "resultados": [{
                "edicao_id": "19452",
                "numero_edicao": 29365,
                "deteccao": {"candidatos": [
                    {"numero_ato_cee": "837/2026", "status": "CANDIDATO_COM_MUNICIPIO_REQUER_REVISAO",
                     "decisao_regulatoria": "AUTORIZACAO",
                     "etecs_evidencias": [{"codigo": 657, "municipio_referencia": "Tangará da Serra"}],
                     "cursos_encontrados": [{"expressao_original": "TÉCNICO EM ADMINISTRAÇÃO"}],
                     "paginas_envolvidas": [{"pagina_impressa": 33, "pagina_fisica_pdf": 33}],
                     "tipo_de_ato": {"trecho_evidencia": "ATO 837/2026"}},
                    {"numero_ato_cee": "848/2026", "status": "TIPO_DE_ATO_ENCONTRADO_CURSO_NAO_IDENTIFICADO",
                     "decisao_regulatoria": "AUTORIZACAO", "etecs_evidencias": [],
                     "cursos_encontrados": [], "paginas_envolvidas": [],
                     "tipo_de_ato": {"trecho_evidencia": "ATO 848/2026"}},
                ]}
            }]
        }
        rows = module.build_rows(report)
        self.assertEqual(len(rows) - 1, 2)
        self.assertEqual(rows[1][4], "837/2026")
        self.assertEqual(rows[2][4], "848/2026")
        self.assertEqual(rows[2][5], "TIPO_DE_ATO_ENCONTRADO_CURSO_NAO_IDENTIFICADO")

    def test_cria_arquivo_excel_com_abas_de_candidatos_e_resumo(self):
        report = {"data": "2026-11-26", "diario": {}, "resultados": []}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "planilha.xlsx"
            module.create_workbook(report, output)
            self.assertTrue(output.exists())
            from openpyxl import load_workbook
            wb = load_workbook(output, read_only=True)
            self.assertEqual(wb.sheetnames, ["Candidatos", "Resumo"])


if __name__ == "__main__":
    unittest.main()
