import unittest
from pathlib import Path
from detector_atos import load_config, detect_acts

BASE = Path(__file__).resolve().parents[1]

class RegressaoDiario26112026(unittest.TestCase):
    def test_localiza_os_11_atos_das_etecs_no_diario_real(self):
        rules, schools = load_config(BASE / 'regras_atos.json', BASE / 'etecs_mt.json')
        raw = (BASE / 'fixtures/diario_2026-11-26_paginas_33_34.txt').read_text(encoding='utf-8')
        pages = []
        for physical, marker in ((33, '===== PAGINA FISICA 33 ====='), (34, '===== PAGINA FISICA 34 =====')):
            start = raw.index(marker) + len(marker)
            next_marker = raw.find('===== PAGINA FISICA', start)
            text = raw[start: next_marker if next_marker >= 0 else len(raw)].strip()
            pages.append({'pagina_fisica_pdf': physical, 'pagina_impressa': physical, 'texto': text})
        report = detect_acts(pages, rules, schools)
        etec_candidates = [c for c in report['candidatos'] if c['etecs_evidencias']]
        expected = {f'{n}/2026' for n in range(837, 848)}
        found = {c['numero_ato_cee'] for c in etec_candidates}
        self.assertEqual(found, expected)
        self.assertEqual(len(etec_candidates), 11)
        self.assertTrue(all(c['decisao_regulatoria'] == 'AUTORIZACAO' for c in etec_candidates))
        self.assertEqual(len({c['numero_ato_cee'] for c in etec_candidates}), 11)

if __name__ == '__main__':
    unittest.main()
