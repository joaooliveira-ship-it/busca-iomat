#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Motor conservador de detecção de atos regulatórios das ETECs de MT.

Este módulo apenas identifica candidatos e evidências textuais. Não grava em
planilhas, não acessa rede e não declara validade jurídica de atos.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


class DetectorConfigError(ValueError):
    """Erro de estrutura ou conteúdo dos arquivos de configuração."""


@dataclass(frozen=True)
class Match:
    item_id: str
    original: str
    normalized: str
    start: int
    end: int
    excerpt: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.item_id,
            "expressao_original": self.original,
            "expressao_normalizada": self.normalized,
            "inicio_normalizado": self.start,
            "fim_normalizado": self.end,
            "trecho_original": self.excerpt,
        }


def normalize_with_map(value: Any) -> tuple[str, list[int], list[int]]:
    """Normaliza texto e mantém mapa para recuperar offsets no texto original.

    Retorna (texto_normalizado, mapa_inicio, mapa_fim). Cada posição normalizada
    aponta para o intervalo de caracteres original que a produziu.
    """
    original = str(value or "")
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    pending_space: tuple[int, int] | None = None

    for index, char in enumerate(original):
        decomposed = unicodedata.normalize("NFD", char)
        decomposed = "".join(
            part for part in decomposed
            if unicodedata.category(part) != "Mn"
        ).upper()

        for out_char in decomposed:
            if out_char.isascii() and out_char.isalnum():
                if pending_space is not None and chars:
                    chars.append(" ")
                    starts.append(pending_space[0])
                    ends.append(pending_space[1])
                pending_space = None
                chars.append(out_char)
                starts.append(index)
                ends.append(index + 1)
            else:
                if chars:
                    if pending_space is None:
                        pending_space = (index, index + 1)
                    else:
                        pending_space = (pending_space[0], index + 1)

    # Espaço final pendente é descartado.
    return "".join(chars), starts, ends


def normalize_text(value: Any) -> str:
    return normalize_with_map(value)[0]


def _excerpt(original: str, starts: list[int], ends: list[int], start: int, end: int, radius: int = 220) -> str:
    if not starts or start >= len(starts) or end <= 0:
        return ""
    raw_start = starts[start]
    raw_end = ends[min(end - 1, len(ends) - 1)]
    left = max(0, raw_start - radius)
    right = min(len(original), raw_end + radius)
    return re.sub(r"\s+", " ", original[left:right]).strip()


def _validate_config(rules: dict[str, Any], schools: dict[str, Any]) -> None:
    acts = rules.get("tipos_de_ato")
    courses = rules.get("cursos_tecnicos")
    etecs = schools.get("etecs")
    if not isinstance(acts, list) or len(acts) != 13:
        raise DetectorConfigError("regras_atos.json deve conter exatamente 13 tipos_de_ato.")
    if not isinstance(courses, list) or len(courses) != 100:
        raise DetectorConfigError("regras_atos.json deve conter exatamente 100 cursos_tecnicos.")
    if not isinstance(etecs, list) or len(etecs) != 17:
        raise DetectorConfigError("etecs_mt.json deve conter exatamente 17 ETECs.")

    for label, items, original_field, normalized_field in (
        ("tipos_de_ato", acts, "expressao_original", "expressao_normalizada"),
        ("cursos_tecnicos", courses, "nome_original", "nome_normalizado"),
    ):
        seen: set[str] = set()
        for item in items:
            required = ("id", original_field, normalized_field)
            if not isinstance(item, dict) or any(not item.get(key) for key in required):
                raise DetectorConfigError(f"Item inválido em {label}: campos obrigatórios ausentes.")
            if item["id"] in seen:
                raise DetectorConfigError(f"ID duplicado em {label}: {item['id']}.")
            seen.add(item["id"])
            if normalize_text(item[original_field]) != item[normalized_field]:
                raise DetectorConfigError(f"Texto normalizado divergente em {label}: {item['id']}.")
            aliases = item.get("aliases", [])
            if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
                raise DetectorConfigError(f"Aliases inválidos em {label}: {item['id']}.")

    codes: set[int] = set()
    for school in etecs:
        if not isinstance(school, dict) or not isinstance(school.get("codigo"), int):
            raise DetectorConfigError("Cada ETEC precisa ter um código inteiro.")
        if school["codigo"] in codes:
            raise DetectorConfigError(f"Código de ETEC duplicado: {school['codigo']}.")
        if not school.get("municipio_referencia"):
            raise DetectorConfigError(f"ETEC {school['codigo']} sem município de referência.")
        for alias_key in ("aliases_verificados", "aliases_busca"):
            aliases = school.get(alias_key, [])
            if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
                raise DetectorConfigError(f"ETEC {school['codigo']}: {alias_key} deve ser uma lista de textos.")
        codes.add(school["codigo"])

    expected_codes = {321, 617, 656, 657, 867, 1437, 1621, 2392, 3337, 3905, 4858, 5002, 5003, 5008, 5009, 5010, 5107}
    if codes != expected_codes:
        missing = sorted(expected_codes - codes)
        unexpected = sorted(codes - expected_codes)
        raise DetectorConfigError(
            f"Cadastro das ETECs diverge da lista do projeto; ausentes={missing}; inesperados={unexpected}."
        )


def load_config(rules_path: str | Path, schools_path: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        rules = json.loads(Path(rules_path).read_text(encoding="utf-8"))
        schools = json.loads(Path(schools_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DetectorConfigError(f"Não foi possível ler os arquivos JSON: {exc}") from exc
    if not isinstance(rules, dict) or not isinstance(schools, dict):
        raise DetectorConfigError("Os arquivos de configuração precisam conter objetos JSON.")
    _validate_config(rules, schools)
    return rules, schools


def _phrase_matches(text: str, entries: list[dict[str, Any]], original_key: str, normalized_key: str, id_key: str) -> list[Match]:
    normalized_text, starts, ends = normalize_with_map(text)
    found: list[Match] = []
    for entry in entries:
        phrase = entry.get(normalized_key) or normalize_text(entry.get(original_key, ""))
        if not phrase:
            continue
        pattern = re.compile(r"(?<![A-Z0-9])" + re.escape(phrase) + r"(?![A-Z0-9])")
        for hit in pattern.finditer(normalized_text):
            found.append(Match(
                item_id=str(entry[id_key]),
                original=str(entry[original_key]),
                normalized=phrase,
                start=hit.start(),
                end=hit.end(),
                excerpt=_excerpt(text, starts, ends, hit.start(), hit.end()),
            ))
    return found


def _suppress_contained_matches(matches: list[Match]) -> list[Match]:
    """Evita classificar prefixo curto quando a mesma expressão longa começa ali."""
    ordered = sorted(matches, key=lambda m: (m.start, -(m.end - m.start), m.item_id))
    kept: list[Match] = []
    for candidate in ordered:
        contained = any(
            existing.start <= candidate.start
            and existing.end >= candidate.end
            and (existing.start, existing.end) != (candidate.start, candidate.end)
            for existing in kept
        )
        if not contained:
            kept.append(candidate)
    return kept


def _page_map_for_range(page_spans: list[dict[str, Any]], start: int, end: int) -> list[dict[str, Any]]:
    touched = []
    for span in page_spans:
        if span["norm_end"] > start and span["norm_start"] < end:
            touched.append({
                "pagina_fisica_pdf": span["pagina_fisica_pdf"],
                "pagina_impressa": span.get("pagina_impressa"),
            })
    return touched


def _find_school_evidence(segment: str, schools: dict[str, Any]) -> list[dict[str, Any]]:
    normalized_segment = normalize_text(segment)
    found: list[dict[str, Any]] = []
    institutional_markers = (
        "ETEC", "ESCOLA TECNICA", "ESCOLA ESTADUAL", "UNIDADE ESCOLAR",
        "ESCOLA TECNICA ESTADUAL", "UNIDADE DE ENSINO",
    )
    for school in schools["etecs"]:
        code = str(school["codigo"])
        municipality = normalize_text(school["municipio_referencia"])
        verified_names = [school.get("nome_oficial") or ""] + list(school.get("aliases_verificados") or [])
        search_aliases = list(school.get("aliases_busca") or [])
        matched_names = [name for name in verified_names if name and normalize_text(name) in normalized_segment]
        matched_search_aliases = [name for name in search_aliases if name and normalize_text(name) in normalized_segment]
        code_pattern = re.compile(
            r"(?:\b(?:ETEC|CODIGO|COD|INSTITUICAO|INSTITUICAO DE ENSINO)\s*(?:N[ºO.]?\s*)?" + re.escape(code) + r"\b)"
            r"|(?:\b" + re.escape(code) + r"\s*(?:ETEC|ESCOLA TECNICA)\b)"
        )
        code_match = bool(code_pattern.search(normalized_segment))
        city_match = False
        city_context = ""
        if municipality:
            for match in re.finditer(r"(?<![A-Z0-9])" + re.escape(municipality) + r"(?![A-Z0-9])", normalized_segment):
                left = normalized_segment[max(0, match.start() - 100):match.start()]
                right = normalized_segment[match.end():min(len(normalized_segment), match.end() + 100)]
                context = left + " " + right
                marker = next((m for m in institutional_markers if m in context), None)
                if marker:
                    city_match = True
                    city_context = marker
                    break
        if matched_names or matched_search_aliases or code_match or city_match:
            if matched_names:
                evidence_level = "NOME_OFICIAL_OU_ALIAS_VERIFICADO"
            elif code_match:
                evidence_level = "CODIGO_INSTITUCIONAL_EXPLICITO"
            elif matched_search_aliases:
                evidence_level = "ALIAS_DE_BUSCA_NAO_VALIDADO"
            else:
                evidence_level = "MUNICIPIO_COM_CONTEXTO_INSTITUCIONAL"
            found.append({
                "codigo": school["codigo"],
                "municipio_referencia": school["municipio_referencia"],
                "nome_oficial_correspondente": matched_names,
                "aliases_de_busca_correspondentes": matched_search_aliases,
                "codigo_institucional_explicito": code_match,
                "municipio_com_contexto_institucional": city_match,
                "marcador_institucional": city_context or None,
                "nivel_evidencia": evidence_level,
            })
    return found


def _make_page_stream(pages: Iterable[dict[str, Any]]) -> tuple[str, list[dict[str, Any]], list[int]]:
    chunks: list[str] = []
    spans: list[dict[str, Any]] = []
    pages_without_text: list[int] = []
    cursor = 0
    for item in pages:
        physical = int(item.get("pagina_fisica_pdf") or item.get("page_number") or len(spans) + 1)
        text = str(item.get("texto") or item.get("text") or "")
        if not text.strip():
            pages_without_text.append(physical)
        separator = "\n"
        start = cursor
        chunks.append(text)
        cursor += len(text)
        end = cursor
        spans.append({
            "pagina_fisica_pdf": physical,
            "pagina_impressa": item.get("pagina_impressa"),
            "start": start,
            "end": end,
        })
        chunks.append(separator)
        cursor += len(separator)
    return "".join(chunks), spans, pages_without_text


def detect_acts(
    pages: Iterable[dict[str, Any]],
    rules: dict[str, Any],
    schools: dict[str, Any],
    max_segment_chars: int = 3500,
) -> dict[str, Any]:
    """Detecta atos candidatos, sem declarar confirmação jurídica.

    Cada página deve ser dict com pagina_fisica_pdf, texto e, opcionalmente,
    pagina_impressa. Texto de páginas consecutivas é unido para capturar atos
    que continuem na página seguinte.
    """
    _validate_config(rules, schools)
    page_items = list(pages)
    full_text, page_spans, pages_without_text = _make_page_stream(page_items)

    normalized_full, normalized_starts, normalized_ends = normalize_with_map(full_text)
    # Converte os limites brutos de cada página para offsets do texto normalizado.
    for span in page_spans:
        indices = [
            i for i, (raw_start, raw_end) in enumerate(zip(normalized_starts, normalized_ends))
            if raw_start >= span["start"] and raw_end <= span["end"]
        ]
        if indices:
            span["norm_start"] = indices[0]
            span["norm_end"] = indices[-1] + 1
        else:
            span["norm_start"] = 0
            span["norm_end"] = 0

    # Cabeçalhos oficiais do CEE/MT (ex.: ATO 837/2026-CEE/MT) são
    # delimitadores primários. A versão anterior só iniciava segmentos ao
    # encontrar frases longas do catálogo, deixando passar atos reais.
    header_matches: list[Match] = []
    header_pattern = re.compile(
        r"\bATO\s+0*(\d{1,4})\s+(20\d{2})\s+CEE\s+MT\b"
    )
    for hit in header_pattern.finditer(normalized_full):
        header_matches.append(Match(
            item_id=f"CEE_ATO_{hit.group(1)}_{hit.group(2)}",
            original=hit.group(0), normalized=hit.group(0),
            start=hit.start(), end=hit.end(),
            excerpt=_excerpt(full_text, normalized_starts, normalized_ends, hit.start(), hit.end()),
        ))
    configured_act_matches = _suppress_contained_matches(_phrase_matches(
        full_text, rules["tipos_de_ato"], "expressao_original", "expressao_normalizada", "id"
    ))
    act_matches = header_matches if header_matches else configured_act_matches

    course_matches = _suppress_contained_matches(_phrase_matches(
        full_text, rules["cursos_tecnicos"], "nome_original", "nome_normalizado", "id"
    ))
    # A nomenclatura oficial costuma ser "Curso de Educação Profissional
    # Técnica de Nível Médio em Administração", não "Técnico em Administração".
    contextual_course_matches: list[Match] = []
    for course in rules["cursos_tecnicos"]:
        base = course["nome_normalizado"]
        if base.startswith("TECNICO EM "):
            course_name = base[len("TECNICO EM "):]
        elif base.startswith("TECNICO "):
            course_name = base[len("TECNICO "):]
        else:
            continue
        patterns = (
            r"\bCURSO DE EDUCACAO PROFISSIONAL TECNICA DE NIVEL MEDIO EM\s+" + re.escape(course_name) + r"\b",
            r"\bCURSO TECNICO DE NIVEL MEDIO EM\s+" + re.escape(course_name) + r"\b",
            r"\bCURSO TECNICO EM\s+" + re.escape(course_name) + r"\b",
        )
        for pattern in patterns:
            for hit in re.finditer(pattern, normalized_full):
                contextual_course_matches.append(Match(
                    item_id=str(course["id"]), original=course["nome_original"],
                    normalized=hit.group(0), start=hit.start(), end=hit.end(),
                    excerpt=_excerpt(full_text, normalized_starts, normalized_ends, hit.start(), hit.end()),
                ))
    course_matches = _suppress_contained_matches(course_matches + contextual_course_matches)

    act_matches.sort(key=lambda item: (item.start, item.end))
    candidates: list[dict[str, Any]] = []
    used_course_match_keys: set[tuple[str, int, int]] = set()

    for index, act in enumerate(act_matches):
        next_start = act_matches[index + 1].start if index + 1 < len(act_matches) else len(normalized_full)
        # Limites conservadores: próximo cabeçalho, marcador de encerramento
        # documental ou janela máxima. Isso reduz associação de cursos de atos vizinhos.
        hard_end = min(next_start, act.start + max_segment_chars)
        after_act = normalized_full[act.end:hard_end]
        closure_pattern = re.compile(
            r"\b(?:PUBLICADA REGISTRADA CUMPRA SE|PUBLICADO REGISTRADO CUMPRA SE|"
            r"PUBLIQUE SE REGISTRE SE CUMPRA SE|REGISTRE SE PUBLIQUE SE CUMPRA SE)\b"
        )
        closure = closure_pattern.search(after_act)
        if closure:
            segment_end = act.end + closure.end()
            segment_end_reason = "MARCADOR_DE_ENCERRAMENTO"
        elif next_start < len(normalized_full) and next_start <= act.start + max_segment_chars:
            segment_end = next_start
            segment_end_reason = "PROXIMO_TIPO_DE_ATO"
        else:
            segment_end = hard_end
            segment_end_reason = "LIMITE_CONSERVADOR_DE_CARACTERES"
        segment_normalized = normalized_full[act.start:segment_end]

        # Curso deve aparecer depois do cabeçalho do ato e antes do próximo ato.
        segment_courses = [m for m in course_matches if act.start <= m.start < segment_end]
        # Reconstrói uma aproximação do trecho original a partir das páginas tocadas.
        touched_pages = _page_map_for_range(page_spans, act.start, segment_end)
        page_texts = []
        for p in touched_pages:
            page_texts.append(p)
        # ETEC evidence is evaluated on a bounded raw-text window starting at the
        # original phrase's first mapped page. For normalized offsets, use the
        # complete page stream's normalized counterpart as a conservative context.
        segment_for_school = segment_normalized
        school_evidence = _find_school_evidence(segment_for_school, schools)

        for course in segment_courses:
            used_course_match_keys.add((course.item_id, course.start, course.end))

        if segment_courses and school_evidence:
            if any(e["nivel_evidencia"] in {"NOME_OFICIAL_OU_ALIAS_VERIFICADO", "CODIGO_INSTITUCIONAL_EXPLICITO"} for e in school_evidence):
                status = "CANDIDATO_FORTE_REQUER_REVISAO_HUMANA"
            elif any(e["nivel_evidencia"] == "ALIAS_DE_BUSCA_NAO_VALIDADO" for e in school_evidence):
                status = "CANDIDATO_COM_ALIAS_ETEC_NAO_VALIDADO"
            else:
                status = "CANDIDATO_COM_MUNICIPIO_REQUER_REVISAO"
        elif segment_courses:
            status = "ATO_E_CURSO_ENCONTRADOS_ETEC_NAO_COMPROVADA"
        else:
            status = "TIPO_DE_ATO_ENCONTRADO_CURSO_NAO_IDENTIFICADO"

        segment_action = None
        if act.item_id.startswith("CEE_ATO_"):
            action_match = re.search(
                r"\b(AUTORIZACAO|RECONHECIMENTO|RENOVACAO|CREDENCIAMENTO|"
                r"RE CREDENCIAMENTO|REVALIDACAO|INDEFERIMENTO|CANCELAMENTO|"
                r"ALTERACAO|RETIFICACAO|SUSPENSAO|DESCREDENCIAMENTO)\b",
                segment_normalized,
            )
            segment_action = action_match.group(1) if action_match else None
            if not segment_action:
                status = "CABECALHO_CEE_SEM_DECISAO_REGULATORIA_IDENTIFICADA"
        # Guarda o texto integral do ato, desde o cabeçalho até o marcador
        # de encerramento ou o próximo cabeçalho. A planilha deve conter o ato
        # completo, não apenas o pequeno trecho de evidência do cabeçalho.
        raw_segment_start = normalized_starts[act.start] if act.start < len(normalized_starts) else 0
        raw_segment_end = (
            normalized_ends[segment_end - 1]
            if segment_end > 0 and segment_end - 1 < len(normalized_ends)
            else raw_segment_start
        )
        full_act_text = full_text[raw_segment_start:raw_segment_end].strip()

        candidates.append({
            "status": status,
            "texto_integral_ato": full_act_text,
            "numero_ato_cee": (
                f"{act.item_id.split('_')[2]}/{act.item_id.split('_')[3]}"
                if act.item_id.startswith("CEE_ATO_") else None
            ),
            "decisao_regulatoria": segment_action,
            "tipo_de_ato": {
                "id": act.item_id,
                "expressao_original": act.original,
                "trecho_evidencia": act.excerpt,
            },
            "cursos_encontrados": [m.as_dict() for m in segment_courses],
            "etecs_evidencias": school_evidence,
            "paginas_envolvidas": touched_pages,
            "limite_do_segmento": segment_end_reason,
            "observacao": (
                "Candidato detectado por regras textuais. Exige conferência do ato completo, da instituição mantenedora e do município da oferta."
            ),
        })

    # Menções de curso fora de um segmento iniciado por tipo de ato são exibidas
    # separadamente para auditoria, mas nunca viram atos confirmados.
    course_mentions_without_act = [
        m.as_dict() for m in course_matches
        if (m.item_id, m.start, m.end) not in used_course_match_keys
    ]

    status_counts: dict[str, int] = {}
    for candidate in candidates:
        status_counts[candidate["status"]] = status_counts.get(candidate["status"], 0) + 1

    return {
        "resumo": {
            "paginas_recebidas": len(page_items),
            "paginas_sem_texto_extraivel": sorted(set(pages_without_text)),
            "tipos_de_ato_encontrados": len(act_matches),
            "mencoes_de_cursos_encontradas": len(course_matches),
            "candidatos_a_ato": len(candidates),
            "mencoes_de_curso_sem_tipo_de_ato": len(course_mentions_without_act),
            "classificacao": status_counts,
        },
        "candidatos": candidates,
        "mencoes_de_curso_sem_tipo_de_ato": course_mentions_without_act,
        "alertas": [
            "Este motor não confirma validade jurídica; todos os candidatos exigem revisão da publicação original.",
            "O cadastro atual das ETECs contém códigos e municípios, mas ainda não contém nomes oficiais verificados.",
            "Município isolado nunca é suficiente para confirmar uma ETEC.",
            "Aliases de busca cadastrados sem validação documental são evidência auxiliar e exigem revisão.",
            "Páginas sem texto extraível tornam a cobertura incompleta até executar OCR ou verificar o PDF visualmente.",
        ] if pages_without_text else [
            "Este motor identifica candidatos textuais; a confirmação final exige revisão do ato e vínculo institucional.",
            "O cadastro atual das ETECs contém códigos e municípios, mas ainda não contém nomes oficiais verificados.",
            "Município isolado nunca é suficiente para confirmar uma ETEC.",
            "Aliases de busca cadastrados sem validação documental são evidência auxiliar e exigem revisão.",
        ],
        "sem_planilha": True,
        "sem_webhook": True,
    }
