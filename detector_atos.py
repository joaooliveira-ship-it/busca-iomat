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

    closure_pattern = re.compile(
        r"\b(?:PUBLICADA REGISTRADA CUMPRA SE|PUBLICADO REGISTRADO CUMPRA SE|"
        r"PUBLIQUE SE REGISTRE SE CUMPRA SE|REGISTRE SE PUBLIQUE SE CUMPRA SE)\b"
    )
    # Marcadores que indicam fim do ato / início de protocolo ou de outro documento.
    boundary_before_pattern = re.compile(
        r"\b(?:PROTOCOLO\s+\d+|E\s+G\s+B\s+\d+|"
        r"EDITAL(?:\s+DE)?|PORTARIA|RESOLUCAO|DECRETO|EXTRATO|AVISO|TERMO)\b"
    )
    footer_cleanup_pattern = re.compile(
        r"(?:\s*<#E\.G\.B#[^>]*>|\s*Protocolo\s+\d+).*$",
        flags=re.DOTALL | re.IGNORECASE,
    )

    for index, act in enumerate(act_matches):
        next_start = act_matches[index + 1].start if index + 1 < len(act_matches) else len(normalized_full)
        hard_end = min(next_start, act.start + max_segment_chars)
        after_act = normalized_full[act.end:hard_end]

        closure = closure_pattern.search(after_act)
        boundary = boundary_before_pattern.search(after_act)

        cut_positions: list[tuple[int, str]] = []
        if closure:
            cut_positions.append((act.end + closure.end(), "MARCADOR_DE_ENCERRAMENTO"))
        if boundary:
            cut_positions.append((act.end + boundary.start(), "LIMITE_DE_BLOCO_OU_DOCUMENTO"))
        if next_start < len(normalized_full) and next_start <= act.start + max_segment_chars:
            cut_positions.append((next_start, "PROXIMO_TIPO_DE_ATO"))

        if cut_positions:
            segment_end, segment_end_reason = min(cut_positions, key=lambda item: item[0])
        else:
            segment_end = hard_end
            segment_end_reason = "LIMITE_CONSERVADOR_DE_CARACTERES"

        segment_normalized = normalized_full[act.start:segment_end]

        # Retém apenas atos que contenham menção a curso técnico dentro do segmento.
        segment_courses = [m for m in course_matches if act.start <= m.start < segment_end]
        if not segment_courses:
            continue

        touched_pages = _page_map_for_range(page_spans, act.start, segment_end)
        school_evidence = _find_school_evidence(segment_normalized, schools)

        for course in segment_courses:
            used_course_match_keys.add((course.item_id, course.start, course.end))

        if school_evidence:
            if any(e["nivel_evidencia"] in {"NOME_OFICIAL_OU_ALIAS_VERIFICADO", "CODIGO_INSTITUCIONAL_EXPLICITO"} for e in school_evidence):
                status = "CANDIDATO_FORTE_REQUER_REVISAO_HUMANA"
            elif any(e["nivel_evidencia"] == "ALIAS_DE_BUSCA_NAO_VALIDADO" for e in school_evidence):
                status = "CANDIDATO_COM_ALIAS_ETEC_NAO_VALIDADO"
            else:
                status = "CANDIDATO_COM_MUNICIPIO_REQUER_REVISAO"
        else:
            status = "ATO_E_CURSO_ENCONTRADOS_ETEC_NAO_COMPROVADA"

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

        raw_segment_start = normalized_starts[act.start] if act.start < len(normalized_starts) else 0
        raw_segment_end = (
            normalized_ends[segment_end - 1]
            if segment_end > 0 and segment_end - 1 < len(normalized_ends)
            else raw_segment_start
        )
        full_act_text = full_text[raw_segment_start:raw_segment_end].strip()
        full_act_text = footer_cleanup_pattern.sub("", full_act_text).strip()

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
            },
            "cursos_encontrados": [m.as_dict() for m in segment_courses],
            "etecs_evidencias": school_evidence,
            "paginas_envolvidas": touched_pages,
            "limite_do_segmento": segment_end_reason,
            "observacao": (
                "Candidato detectado por regras textuais. Exige conferência do ato completo, da instituição mantenedora e do município da oferta."
            ),
        })
