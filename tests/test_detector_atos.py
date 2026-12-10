import json
import tempfile
import unittest
from pathlib import Path

from detector_atos import (
    DetectorConfigError,
    detect_acts,
    load_config,
    normalize_text,
)

BASE = Path(__file__).resolve().parents[1]
RULES_PATH = BASE / "regras_atos.json"
SCHOOLS_PATH = BASE / "etecs_mt.json"


class NormalizeTests(unittest.TestCase):
    def test_accents_punctuation_and_spaces(self):
        self.assertEqual(
            normalize_text("Autorização ED.PROFISSIONAL   Concomitante"),
            "AUTORIZACAO ED PROFISSIONAL CONCOMITANTE",
        )


class ConfigTests(unittest.TestCase):
    def test_current_config_has_13_100_17(self):
        rules, schools = load_config(RULES_PATH, SCHOOLS_PATH)
        self.assertEqual(len(rules["tipos_de_ato"]), 13)
        self.assertEqual(len(rules["cursos_tecnicos"]), 100)
        self.assertEqual(len(schools["etecs"]), 17)

    def test_invalid_course_count_is_rejected(self):
        rules, schools = load_config(RULES_PATH, SCHOOLS_PATH)
        rules["cursos_tecnicos"] = rules["cursos_tecnicos"][:-1]
        with self.assertRaises(DetectorConfigError):
            detect_acts([], rules, schools)


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.rules, self.schools = load_config(RULES_PATH, SCHOOLS_PATH)

    def test_type_and_course_are_candidate_even_without_etec(self):
        pages = [{
            "pagina_fisica_pdf": 10,
            "pagina_impressa": 10,
            "texto": (
                "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE. "
                "Fica autorizado o curso TÉCNICO EM ENFERMAGEM."
            ),
        }]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["resumo"]["candidatos_a_ato"], 1)
        self.assertEqual(
            report["candidatos"][0]["status"],
            "ATO_E_CURSO_ENCONTRADOS_ETEC_NAO_COMPROVADA",
        )

    def test_course_mention_alone_is_not_an_act(self):
        pages = [{
            "pagina_fisica_pdf": 1,
            "texto": "A escola realizou palestra para alunos do curso Técnico em Enfermagem.",
        }]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["resumo"]["candidatos_a_ato"], 0)
        self.assertEqual(report["resumo"]["mencoes_de_curso_sem_tipo_de_ato"], 1)

    def test_act_and_course_split_across_consecutive_pages(self):
        pages = [
            {
                "pagina_fisica_pdf": 1,
                "pagina_impressa": 1,
                "texto": "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE. Fica autorizado o curso",
            },
            {
                "pagina_fisica_pdf": 2,
                "pagina_impressa": 2,
                "texto": "TÉCNICO EM LOGISTICA, conforme condições estabelecidas.",
            },
        ]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["resumo"]["candidatos_a_ato"], 1)
        self.assertEqual(len(report["candidatos"][0]["cursos_encontrados"]), 1)
        self.assertEqual(
            {p["pagina_fisica_pdf"] for p in report["candidatos"][0]["paginas_envolvidas"]},
            {1, 2},
        )

    def test_longer_ead_type_suppresses_shorter_prefix(self):
        pages = [{
            "pagina_fisica_pdf": 1,
            "texto": (
                "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE EM EAD "
                "CURSO TÉCNICO EM RADIOLOGIA"
            ),
        }]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["resumo"]["tipos_de_ato_encontrados"], 1)
        self.assertEqual(
            report["candidatos"][0]["tipo_de_ato"]["id"],
            "ATO_07",
        )

    def test_municipality_without_institution_marker_does_not_match_etec(self):
        pages = [{
            "pagina_fisica_pdf": 1,
            "texto": (
                "AUTORIZAÇÃO DE CURSO. TÉCNICO EM ENFERMAGEM. "
                "O curso será ofertado em Rondonópolis."
            ),
        }]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["candidatos"][0]["etecs_evidencias"], [])

    def test_empty_page_is_reported_as_incomplete_coverage_warning(self):
        pages = [
            {"pagina_fisica_pdf": 1, "texto": "AUTORIZAÇÃO DE CURSO TÉCNICO EM ENFERMAGEM"},
            {"pagina_fisica_pdf": 2, "texto": ""},
        ]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["resumo"]["paginas_sem_texto_extraivel"], [2])
        self.assertTrue(any("OCR" in warning for warning in report["alertas"]))

    def test_explicit_code_context_is_reported_as_evidence_not_final_approval(self):
        pages = [{
            "pagina_fisica_pdf": 1,
            "texto": (
                "AUTORIZAÇÃO DE CURSO. TÉCNICO EM ENFERMAGEM. "
                "ETEC 3905 - Cuiabá."
            ),
        }]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(
            report["candidatos"][0]["status"],
            "CANDIDATO_FORTE_REQUER_REVISAO_HUMANA",
        )
        self.assertTrue(report["candidatos"][0]["etecs_evidencias"][0]["codigo_institucional_explicito"])

    def test_search_alias_is_not_treated_as_verified_official_name(self):
        pages = [{
            "pagina_fisica_pdf": 1,
            "texto": (
                "AUTORIZAÇÃO DE CURSO. TÉCNICO EM ENFERMAGEM. "
                "ETEC DE CUIABÁ. Fica autorizada a oferta."
            ),
        }]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["candidatos"][0]["status"], "CANDIDATO_COM_ALIAS_ETEC_NAO_VALIDADO")
        self.assertEqual(
            report["candidatos"][0]["etecs_evidencias"][0]["nivel_evidencia"],
            "ALIAS_DE_BUSCA_NAO_VALIDADO",
        )

    def test_course_after_act_closure_is_not_attached_to_previous_act(self):
        pages = [{
            "pagina_fisica_pdf": 1,
            "texto": (
                "AUTORIZAÇÃO DE CURSO. Publicada, registrada, cumpra-se. "
                "Em outro assunto, palestra sobre TÉCNICO EM ENFERMAGEM na ETEC DE CUIABÁ."
            ),
        }]
        report = detect_acts(pages, self.rules, self.schools)
        self.assertEqual(report["resumo"]["candidatos_a_ato"], 1)
        self.assertEqual(report["candidatos"][0]["status"], "TIPO_DE_ATO_ENCONTRADO_CURSO_NAO_IDENTIFICADO")
        self.assertEqual(report["resumo"]["mencoes_de_curso_sem_tipo_de_ato"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
