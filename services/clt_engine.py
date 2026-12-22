import calendar
from datetime import date, datetime, time, timedelta
from bson import ObjectId
from config import Config, now_sp
from database import get_db
from services.geocoding import extrair_info_geo_marcacao

DIAS_SEMANA_PT = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


def normalizar_data_iso(valor: str | None) -> str:
    """
    Normaliza uma string de data opcional para o formato padronizado 'YYYY-MM-DD'.
    Aceita 'YYYY-MM-DD' ou 'DD/MM/YYYY'. Retorna '' se vazio ou inválido.
    """
    if not valor:
        return ""
    s = str(valor).strip()[:10]
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def formatar_data_br(valor: str | date | datetime | None) -> str:
    """Formata uma data ('YYYY-MM-DD', date ou datetime) para 'DD/MM/YYYY' (ou '-' se vazia)."""
    if not valor:
        return "-"
    if isinstance(valor, (date, datetime)):
        return valor.strftime("%d/%m/%Y")
    iso = normalizar_data_iso(str(valor))
    if not iso:
        return "-"
    return f"{iso[8:10]}/{iso[5:7]}/{iso[0:4]}"


def obter_data_inicio_efetiva(usuario: dict | None) -> date | None:
    """
    Retorna a data de início de registro efetiva do funcionário (`data_inicio_registro`,
    com fallback compatível para `data_admissao` em cadastros legados), ou None se vazia.
    """
    if not usuario:
        return None
    raw = usuario.get("data_inicio_registro") or usuario.get("data_admissao") or ""
    iso = normalizar_data_iso(raw)
    if not iso:
        return None
    try:
        return datetime.strptime(iso, "%Y-%m-%d").date()
    except ValueError:
        return None


def usuario_eh_pj(usuario: dict | None, escala: dict | None = None) -> bool:
    """Retorna True quando o usuário está vinculado como PJ (Prestador de Serviço)."""
    if not usuario:
        return False
    if (usuario.get("tipo_vinculo") or "").strip().upper() == "PJ":
        return True
    if escala:
        cod = (escala.get("codigo") or "").upper()
        tp = (escala.get("tipo") or "").lower()
        if tp == "pj" or cod.startswith("PJ"):
            return True
    return False


def usuario_eh_isento_ponto(usuario: dict | None, escala: dict | None = None) -> tuple[bool, str]:
    """
    Determina se o usuário é isento de controle de jornada CLT e obrigatoriedade de batida:
    - Perfil 'admin' -> isento ("ADMIN")
    - Tipo de vínculo / jornada 'PJ' -> isento ("PJ")
    - Demais colaboradores -> sujeitos à apuração CLT ("CLT")
    """
    if not usuario:
        return (False, "CLT")
    if usuario.get("perfil") == "admin":
        return (True, "ADMIN")
    if usuario_eh_pj(usuario, escala):
        return (True, "PJ")
    return (False, "CLT")


def formatar_minutos(minutos: float | int, mostrar_sinal: bool = False) -> str:
    """Formata minutos inteiros/float para HH:MM ou +HH:MM / -HH:MM."""
    val = int(round(minutos))
    sinal = ""
    if val < 0:
        sinal = "-"
        val = abs(val)
    elif mostrar_sinal and val > 0:
        sinal = "+"
    h = val // 60
    m = val % 60
    return f"{sinal}{h:02d}:{m:02d}"


def hhmm_para_minutos(hhmm: str) -> int:
    partes = hhmm.strip().split(":")
    return int(partes[0]) * 60 + int(partes[1])


def calcular_minutos_noturnos_relogio(inicio: datetime, fim: datetime) -> float:
    """
    Calcula quantos minutos de relógio entre `inicio` e `fim` caem na faixa noturna
    urbana da CLT (Art. 73 § 2º: entre 22:00 de um dia e 05:00 do dia seguinte).
    """
    if fim <= inicio:
        return 0.0

    total_noturno_seg = 0.0
    dia_cursor = inicio.date() - timedelta(days=1)
    dia_limite = fim.date() + timedelta(days=1)

    while dia_cursor <= dia_limite:
        janela_ini = datetime.combine(dia_cursor, time(22, 0), tzinfo=Config.TZ)
        janela_fim = datetime.combine(
            dia_cursor + timedelta(days=1), time(5, 0), tzinfo=Config.TZ
        )
        inter_ini = max(inicio, janela_ini)
        inter_fim = min(fim, janela_fim)
        if inter_fim > inter_ini:
            total_noturno_seg += (inter_fim - inter_ini).total_seconds()
        dia_cursor += timedelta(days=1)

    return total_noturno_seg / 60.0


def obter_jornada_prevista_dia(
    escala: dict | None,
    usuario: dict,
    dt_alvo: date,
    eh_feriado: bool,
) -> tuple[int, list[str], int]:
    """
    Retorna (minutos_previstos, horarios_previstos, intervalo_minimo_min)
    para o colaborador em determinada data.
    Usuários 'admin' ou 'PJ' têm jornada prevista zero (isentos de ponto CLT).
    """
    isento, _ = usuario_eh_isento_ponto(usuario, escala)
    if isento:
        return (0, [], 0)

    # Verifica se data alvo é anterior à data de início de registro / admissão (inclusive no fallback)
    dt_inicio_reg = obter_data_inicio_efetiva(usuario)
    if dt_inicio_reg and dt_alvo < dt_inicio_reg:
        return (0, [], 0)

    if not escala:
        # Fallback 44h comercial Seg-Sex
        if dt_alvo.weekday() < 5 and not eh_feriado:
            return (528, ["08:00", "12:00", "13:12", "18:00"], 60)
        return (0, [], 60)

    tipo_escala = escala.get("tipo", "semanal")
    intervalo_min = int(escala.get("intervalo_minimo_min", 60))

    if tipo_escala == "12x36":
        # Na escala 12x36 trabalha dia sim, dia não a partir da data_base_escala ou data_inicio_registro/data_admissao
        base_str = (
            usuario.get("data_base_escala")
            or usuario.get("data_inicio_registro")
            or usuario.get("data_admissao")
            or "2026-01-01"
        )
        try:
            dt_base = datetime.strptime(base_str[:10], "%Y-%m-%d").date()
        except ValueError:
            dt_base = date(2026, 1, 1)
        dias_corridos = (dt_alvo - dt_base).days
        if dias_corridos >= 0 and dias_corridos % 2 == 0:
            return (
                int(escala.get("carga_turno_min", 660)),
                escala.get("horarios_turno", ["07:00", "12:00", "13:00", "19:00"]),
                intervalo_min,
            )
        return (0, [], intervalo_min)

    # Escala semanal padrão
    if eh_feriado:
        return (0, [], intervalo_min)

    dia_cfg = escala.get("dias", {}).get(str(dt_alvo.weekday()), {})
    if not dia_cfg or not dia_cfg.get("ativo"):
        return (0, [], intervalo_min)

    return (
        int(dia_cfg.get("carga_min", 0)),
        dia_cfg.get("horarios", []),
        intervalo_min,
    )


def aplicar_tolerancia_art58(
    batidas_dt: list[datetime],
    horarios_previstos: list[str],
    dt_alvo: date,
    minutos_trabalhados_reais: float,
    minutos_previstos: int,
) -> tuple[float, bool]:
    """
    Aplica a regra estrita do Art. 58 § 1º da CLT:
    - Não serão descontadas nem computadas como jornada extraordinária as variações
      de horário no registro de ponto não excedentes de 5 minutos, observado o limite
      máximo de 10 minutos diários.
    - Se a soma das variações absolutas nas batidas for <= 10 min E cada batida individual
      variar <= 5 min (ou na comparação direta de jornada quando nº de batidas coincide),
      considera-se cumprida a jornada prevista sem atraso/extra.
    - Caso ultrapasse 5 min numa batida ou 10 min no somatório diário, computa-se a TOTALIDADE
      do tempo efetivamente trabalhado.
    """
    if minutos_previstos <= 0 or not horarios_previstos or not batidas_dt:
        return (minutos_trabalhados_reais, False)

    if len(batidas_dt) == len(horarios_previstos):
        soma_variacoes_abs = 0.0
        excedeu_individual_5m = False
        dt_prev_anterior = None

        for idx, hhmm in enumerate(horarios_previstos):
            mins = hhmm_para_minutos(hhmm)
            dt_prev = datetime.combine(
                dt_alvo, time(mins // 60, mins % 60), tzinfo=Config.TZ
            )
            if dt_prev_anterior and dt_prev <= dt_prev_anterior:
                dt_prev += timedelta(days=1)
            dt_prev_anterior = dt_prev

            diff_min = abs((batidas_dt[idx] - dt_prev).total_seconds()) / 60.0
            if diff_min > 5.0:
                excedeu_individual_5m = True
                break
            soma_variacoes_abs += diff_min

        if not excedeu_individual_5m and soma_variacoes_abs <= 10.0:
            return (float(minutos_previstos), True)

    # Fallback complementar: diferença líquida total do dia <= 10 min quando há 2 batidas em turno contínuo
    diff_total = abs(minutos_trabalhados_reais - minutos_previstos)
    if len(batidas_dt) != len(horarios_previstos) and diff_total <= 5.0:
        return (float(minutos_previstos), True)

    return (minutos_trabalhados_reais, False)


def calcular_dia_clt(
    dt_alvo: date,
    usuario: dict,
    escala: dict | None,
    marcacoes_originais: list[dict],
    ajustes_aprovados: list[dict],
    feriado_doc: dict | None,
    saida_dia_anterior: datetime | None,
    hoje_sp: date,
) -> dict:
    """
    Processa todas as marcações originais + ajustes aprovados de um dia e calcula:
    - Horas Trabalhadas (com redução ficta noturna se aplicável ou separada em Adicional Noturno)
    - Horas Previstas
    - Tolerância Art. 58 § 1º CLT
    - Horas Extras 50% e 100% (domingos e feriados)
    - Atrasos / Faltas
    - Adicional Noturno (22h-05h + hora reduzida 52m30s = fator 60/52.5 = 8/7)
    - Alertas Art. 66 (Interjornada < 11h) e Art. 71 (Intrajornada irregular)
    """
    data_str = dt_alvo.strftime("%Y-%m-%d")
    eh_domingo = dt_alvo.weekday() == 6
    eh_feriado = feriado_doc is not None
    tipo_escala = escala.get("tipo", "semanal") if escala else "semanal"
    isento_ponto, regime_vinculo = usuario_eh_isento_ponto(usuario, escala)
    dt_inicio_reg = obter_data_inicio_efetiva(usuario)
    anterior_ao_inicio = bool(dt_inicio_reg and dt_alvo < dt_inicio_reg)

    min_previstos, horarios_previstos, intervalo_min_escala = obter_jornada_prevista_dia(
        escala, usuario, dt_alvo, eh_feriado
    )

    # Verifica se há abono integral ou parcial aprovado para o dia
    minutos_abonados = 0
    motivo_abono = None
    batidas_unificadas = []

    # 1. Marcações originais REP-P (nunca são excluídas; mas um ajuste pode sinalizar desconsideração auditada no AEJ)
    ids_desconsiderados = set()
    for aj in ajustes_aprovados:
        if aj.get("categoria") == "DESCONSIDERAR_BATIDA" and aj.get("marcacao_alvo_id"):
            ids_desconsiderados.add(str(aj["marcacao_alvo_id"]))

    for m in marcacoes_originais:
        dt_m = m["data_hora"].astimezone(Config.TZ)
        desconsiderada = str(m["_id"]) in ids_desconsiderados
        geo_m = extrair_info_geo_marcacao(m)
        batidas_unificadas.append(
            {
                "id": str(m["_id"]),
                "nsr": m["nsr"],
                "hora": dt_m.strftime("%H:%M:%S"),
                "hora_curta": dt_m.strftime("%H:%M"),
                "dt": dt_m,
                "tipo": m.get("tipo", ""),
                "tipo_label": m.get("tipo_label", ""),
                "origem": "ORIGINAL",
                "hash_sha256": m.get("hash_sha256", ""),
                "ativa": not desconsiderada,
                "tem_coords": geo_m["tem_coords"],
                "latitude": geo_m["latitude"],
                "longitude": geo_m["longitude"],
                "accuracy": geo_m["accuracy"],
                "geo_status": geo_m["geo_status"],
                "geo_status_label": geo_m["geo_status_label"],
                "endereco_aproximado": geo_m["endereco_aproximado"],
            }
        )

    # 2. Inclusões de batida e abonos aprovados
    for aj in ajustes_aprovados:
        cat = aj.get("categoria")
        if cat == "INCLUSAO_BATIDA" and aj.get("hora_ajustada"):
            hh_mm = aj["hora_ajustada"].strip()
            partes = [int(p) for p in hh_mm.split(":")]
            h_aj, m_aj = partes[0], partes[1]
            s_aj = partes[2] if len(partes) > 2 else 0
            dt_aj = datetime.combine(dt_alvo, time(h_aj, m_aj, s_aj), tzinfo=Config.TZ)
            # Se turno noturno e batida de madrugada menor que primeira batida noturna
            if batidas_unificadas and dt_aj < batidas_unificadas[0]["dt"] and h_aj < 11:
                dt_aj += timedelta(days=1)
            batidas_unificadas.append(
                {
                    "id": str(aj["_id"]),
                    "nsr": None,
                    "hora": dt_aj.strftime("%H:%M:%S"),
                    "hora_curta": dt_aj.strftime("%H:%M"),
                    "dt": dt_aj,
                    "tipo": aj.get("tipo_marcacao", "AJUSTE"),
                    "tipo_label": f"{aj.get('tipo_marcacao', 'Ajuste')} (Ajustado)",
                    "origem": "AJUSTE_APROVADO",
                    "motivo": aj.get("motivo", ""),
                    "ativa": True,
                    "tem_coords": False,
                    "latitude": None,
                    "longitude": None,
                    "accuracy": None,
                    "geo_status": "ajuste_manual",
                    "geo_status_label": "Inclusão via Ajuste AEJ",
                    "endereco_aproximado": "",
                }
            )
        elif cat == "ABONO_FALTA":
            if aj.get("minutos_abonados") is not None:
                minutos_abonados += int(aj["minutos_abonados"])
            else:
                minutos_abonados = max(minutos_abonados, min_previstos)
            motivo_abono = aj.get("motivo", "Abono / Atestado aprovado")

    batidas_unificadas.sort(key=lambda x: x["dt"])
    batidas_ativas = [b for b in batidas_unificadas if b["ativa"]]
    dts_ativas = [b["dt"] for b in batidas_ativas]

    alertas = []
    batida_impar = len(dts_ativas) % 2 != 0
    if not isento_ponto and not anterior_ao_inicio and batida_impar and dt_alvo < hoje_sp:
        alertas.append(
            {
                "codigo": "BATIDA_IMPAR",
                "nivel": "erro",
                "texto": f"Marcação ímpar/incompleta ({len(dts_ativas)} batida(s)). Solicite ou aprove ajuste.",
            }
        )

    # Cálculo dos pares de trabalho e intervalos intrajornada
    min_relogio_trabalhados = 0.0
    min_relogio_noturnos = 0.0
    min_intervalo_total = 0.0

    for i in range(0, len(dts_ativas) - 1, 2):
        ini = dts_ativas[i]
        fim = dts_ativas[i + 1]
        if fim > ini:
            dur_min = (fim - ini).total_seconds() / 60.0
            min_relogio_trabalhados += dur_min
            if not isento_ponto:
                min_relogio_noturnos += calcular_minutos_noturnos_relogio(ini, fim)

        # Intervalo entre o fim de um par e início do próximo par (Intrajornada)
        if i + 2 < len(dts_ativas):
            ini_prox = dts_ativas[i + 2]
            if ini_prox > fim:
                min_intervalo_total += (ini_prox - fim).total_seconds() / 60.0

    # Hora noturna reduzida CLT (Art. 73 § 1º): aplica-se apenas a empregados CLT não isentos
    acrescimo_noturno_ficto = (min_relogio_noturnos / 7.0) if not isento_ponto else 0.0
    horas_noturnas_computadas = (min_relogio_noturnos + acrescimo_noturno_ficto) if not isento_ponto else 0.0
    min_trabalhados_brutos = min_relogio_trabalhados + acrescimo_noturno_ficto

    # Alerta de Interjornada (Art. 66 CLT: mínimo 11 horas consecutivas de descanso entre duas jornadas)
    interjornada_horas = None
    if not isento_ponto and dts_ativas and saida_dia_anterior:
        primeira_entrada = dts_ativas[0]
        diff_inter_h = (primeira_entrada - saida_dia_anterior).total_seconds() / 3600.0
        interjornada_horas = round(diff_inter_h, 2)
        if 0 <= diff_inter_h < 11.0:
            alertas.append(
                {
                    "codigo": "ART_66_INTERJORNADA",
                    "nivel": "alerta",
                    "texto": f"Art. 66 CLT: Descanso interjornada inferior a 11h ({diff_inter_h:.1f}h registradas).",
                }
            )

    # Alerta de Intrajornada (Art. 71 CLT) — somente regime CLT não isento
    if not isento_ponto and len(dts_ativas) >= 2 and (dt_alvo < hoje_sp or len(dts_ativas) >= 4):
        if min_relogio_trabalhados > 360:
            minimo_exigido = max(60, intervalo_min_escala)
            if min_intervalo_total < (minimo_exigido - 5):  # tolerância operacional de intervalo
                alertas.append(
                    {
                        "codigo": "ART_71_INTRAJORNADA",
                        "nivel": "alerta",
                        "texto": f"Art. 71 CLT: Intrajornada de {int(round(min_intervalo_total))}m inferior ao mínimo de {minimo_exigido}m (>6h).",
                    }
                )
            elif min_intervalo_total > 120:
                alertas.append(
                    {
                        "codigo": "ART_71_INTRAJORNADA_MAX",
                        "nivel": "info",
                        "texto": f"Art. 71 CLT: Intrajornada superior a 2h ({int(round(min_intervalo_total))}m).",
                    }
                )
        elif 240 < min_relogio_trabalhados <= 360:
            if min_intervalo_total < 15:
                alertas.append(
                    {
                        "codigo": "ART_71_INTRAJORNADA_15M",
                        "nivel": "alerta",
                        "texto": f"Art. 71 §1º CLT: Jornada entre 4h e 6h exige intervalo mínimo de 15m (realizado: {int(round(min_intervalo_total))}m).",
                    }
                )

    # Aplicação da Tolerância Legal Art. 58 § 1º CLT
    min_computados, tolerancia_aplicada = aplicar_tolerancia_art58(
        batidas_dt=dts_ativas,
        horarios_previstos=horarios_previstos,
        dt_alvo=dt_alvo,
        minutos_trabalhados_reais=min_trabalhados_brutos,
        minutos_previstos=min_previstos,
    )

    min_efetivos_com_abono = int(round(min_computados)) + minutos_abonados

    # Apuração de Extras (50% / 100%) e Atrasos/Faltas
    extras_50_min = 0
    extras_100_min = 0
    atraso_falta_min = 0

    # Dias futuros ainda não vencidos não geram falta
    dia_futuro = dt_alvo > hoje_sp
    em_andamento_hoje = dt_alvo == hoje_sp and (
        len(dts_ativas) == 0 or (len(dts_ativas) < len(horarios_previstos) and batidas_ativas[-1]["tipo"] != "SAIDA")
    )

    if isento_ponto or anterior_ao_inicio:
        # Admin, PJ ou datas anteriores ao início do registro: zero atrasos, faltas ou saldo negativo
        saldo_dia_min = 0
    elif dia_futuro:
        saldo_dia_min = 0
    elif em_andamento_hoje and min_efetivos_com_abono < min_previstos:
        # Enquanto o dia atual está em curso, não lança falta definitiva no banco de horas
        saldo_dia_min = 0
    else:
        diferenca = min_efetivos_com_abono - min_previstos
        if diferenca > 0:
            # Em domingos ou feriados (exceto escala 12x36 em domingo normal, salvo feriado conforme entendimento/config;
            # pela CLT Art. 59-A 12x36 compensa domingos/feriados dentro da jornada normal, mas o que exceder em domingo/feriado é 100%)
            if eh_feriado or (eh_domingo and tipo_escala != "12x36"):
                extras_100_min = diferenca
            else:
                extras_50_min = diferenca
            saldo_dia_min = diferenca
        elif diferenca < 0:
            atraso_falta_min = abs(diferenca)
            saldo_dia_min = diferenca
        else:
            saldo_dia_min = 0

    ultima_saida_dt = dts_ativas[-1] if len(dts_ativas) >= 2 and not batida_impar else None

    # Status amigável do dia
    if isento_ponto:
        if regime_vinculo == "PJ":
            status_dia = "PJ (Registrado)" if len(dts_ativas) > 0 else "PJ (Sem Controle CLT)"
        else:
            status_dia = "Isento (Admin)"
    elif anterior_ao_inicio and len(dts_ativas) == 0:
        status_dia = "Pré-Admissão"
    elif dia_futuro:
        status_dia = "Futuro"
    elif motivo_abono and min_efetivos_com_abono >= min_previstos:
        status_dia = "Abonado"
    elif eh_feriado and len(dts_ativas) == 0:
        status_dia = f"Feriado ({feriado_doc['descricao']})"
    elif min_previstos == 0 and len(dts_ativas) == 0:
        status_dia = "DSR / Folga"
    elif dt_alvo == hoje_sp and len(dts_ativas) > 0 and batida_impar:
        status_dia = "Em Jornada"
    elif len(dts_ativas) == 0 and min_previstos > 0 and dt_alvo < hoje_sp:
        status_dia = "Falta"
    elif batida_impar:
        status_dia = "Incompleto"
    else:
        status_dia = "Normal"

    return {
        "data": data_str,
        "data_br": dt_alvo.strftime("%d/%m/%Y"),
        "dia_semana": DIAS_SEMANA_PT[dt_alvo.weekday()],
        "eh_domingo": eh_domingo,
        "eh_feriado": eh_feriado,
        "feriado_nome": feriado_doc["descricao"] if feriado_doc else "",
        "status_dia": status_dia,
        "horarios_previstos": horarios_previstos,
        "batidas": batidas_unificadas,
        "batidas_ativas": batidas_ativas,
        "min_previstos": min_previstos,
        "min_trabalhados": int(round(min_trabalhados_brutos)),
        "min_computados": int(round(min_computados)),
        "min_abonados": minutos_abonados,
        "motivo_abono": motivo_abono,
        "min_intervalo": int(round(min_intervalo_total)),
        "min_noturnos_relogio": int(round(min_relogio_noturnos)),
        "min_noturnos_reduzidos": int(round(horas_noturnas_computadas)),
        "extras_50_min": extras_50_min,
        "extras_100_min": extras_100_min,
        "atraso_falta_min": atraso_falta_min,
        "saldo_dia_min": saldo_dia_min,
        "tolerancia_art58": tolerancia_aplicada,
        "interjornada_horas": interjornada_horas,
        "alertas": alertas,
        "ultima_saida_dt": ultima_saida_dt,
        # Strings formatadas prontas para UI e PDF
        "fmt_previstos": formatar_minutos(min_previstos),
        "fmt_trabalhados": formatar_minutos(min_trabalhados_brutos),
        "fmt_extras_50": formatar_minutos(extras_50_min),
        "fmt_extras_100": formatar_minutos(extras_100_min),
        "fmt_atrasos": formatar_minutos(atraso_falta_min),
        "fmt_noturno": formatar_minutos(horas_noturnas_computadas),
        "fmt_saldo": formatar_minutos(saldo_dia_min, mostrar_sinal=True),
    }


def apurar_espelho_mensal(usuario_id: ObjectId | str, ano: int, mes: int) -> dict:
    """
    Gera a apuração completa de um mês (competência YYYY-MM) para um colaborador,
    incluindo todos os dias do mês, totalizadores CLT, alertas e aceite eletrônico.
    """
    db = get_db()
    if isinstance(usuario_id, str):
        usuario_id = ObjectId(usuario_id)

    usuario = db.usuarios.find_one({"_id": usuario_id})
    if not usuario:
        raise ValueError("Colaborador não encontrado.")

    empresa = db.empresas.find_one({"_id": usuario["empresa_id"]})
    escala = (
        db.escalas.find_one({"_id": usuario.get("escala_id")})
        if usuario.get("escala_id")
        else None
    )

    ultimo_dia_num = calendar.monthrange(ano, mes)[1]
    dt_ini = date(ano, mes, 1)
    dt_fim = date(ano, mes, ultimo_dia_num)
    dia_anterior_str = (dt_ini - timedelta(days=1)).strftime("%Y-%m-%d")

    str_ini = dt_ini.strftime("%Y-%m-%d")
    str_fim = dt_fim.strftime("%Y-%m-%d")

    # Busca marcações originais do mês (+ último dia do mês anterior para verificar Art. 66 no dia 1)
    marcacoes_cursor = db.marcacoes_ponto.find(
        {
            "usuario_id": usuario_id,
            "data_referencia": {"$gte": dia_anterior_str, "$lte": str_fim},
        }
    ).sort("data_hora", 1)

    marcacoes_por_dia: dict[str, list[dict]] = {}
    for m in marcacoes_cursor:
        marcacoes_por_dia.setdefault(m["data_referencia"], []).append(m)

    # Busca ajustes aprovados do mês
    ajustes_cursor = db.ajustes_ponto.find(
        {
            "usuario_id": usuario_id,
            "data_referencia": {"$gte": str_ini, "$lte": str_fim},
            "status": "APROVADO",
        }
    ).sort("criado_em", 1)

    ajustes_por_dia: dict[str, list[dict]] = {}
    for aj in ajustes_cursor:
        ajustes_por_dia.setdefault(aj["data_referencia"], []).append(aj)

    # Busca ajustes pendentes para sinalizar na interface
    pendentes_cursor = db.ajustes_ponto.find(
        {
            "usuario_id": usuario_id,
            "data_referencia": {"$gte": str_ini, "$lte": str_fim},
            "status": "PENDENTE",
        }
    )
    pendentes_por_dia: dict[str, int] = {}
    for p in pendentes_cursor:
        pendentes_por_dia[p["data_referencia"]] = (
            pendentes_por_dia.get(p["data_referencia"], 0) + 1
        )

    # Busca feriados do período (nacionais ou da empresa)
    feriados_cursor = db.feriados.find(
        {
            "data": {"$gte": str_ini, "$lte": str_fim},
            "$or": [{"empresa_id": None}, {"empresa_id": usuario["empresa_id"]}],
        }
    )
    feriados_map = {f["data"]: f for f in feriados_cursor}

    # Determina última saída do dia anterior ao dia 1º
    saida_anterior: datetime | None = None
    batidas_ant = marcacoes_por_dia.get(dia_anterior_str, [])
    if len(batidas_ant) >= 2:
        saida_anterior = batidas_ant[-1]["data_hora"].astimezone(Config.TZ)

    hoje_sp = now_sp().date()
    dias_apurados = []

    tot_previstos = 0
    tot_trabalhados = 0
    tot_abonados = 0
    tot_extras_50 = 0
    tot_extras_100 = 0
    tot_atrasos = 0
    tot_noturno = 0
    tot_saldo_banco = 0
    tot_alertas = 0
    dias_faltas = 0

    for d in range(1, ultimo_dia_num + 1):
        dt_corrente = date(ano, mes, d)
        d_str = dt_corrente.strftime("%Y-%m-%d")

        info_dia = calcular_dia_clt(
            dt_alvo=dt_corrente,
            usuario=usuario,
            escala=escala,
            marcacoes_originais=marcacoes_por_dia.get(d_str, []),
            ajustes_aprovados=ajustes_por_dia.get(d_str, []),
            feriado_doc=feriados_map.get(d_str),
            saida_dia_anterior=saida_anterior,
            hoje_sp=hoje_sp,
        )
        info_dia["ajustes_pendentes"] = pendentes_por_dia.get(d_str, 0)

        if info_dia["ultima_saida_dt"]:
            saida_anterior = info_dia["ultima_saida_dt"]
        elif len(info_dia["batidas_ativas"]) == 0:
            saida_anterior = None

        # Acumula apenas dias até hoje para previstos efetivos vencidos, e previstos do mês inteiro separado
        if dt_corrente <= hoje_sp:
            tot_previstos += info_dia["min_previstos"]
        tot_trabalhados += info_dia["min_trabalhados"]
        tot_abonados += info_dia["min_abonados"]
        tot_extras_50 += info_dia["extras_50_min"]
        tot_extras_100 += info_dia["extras_100_min"]
        tot_atrasos += info_dia["atraso_falta_min"]
        tot_noturno += info_dia["min_noturnos_reduzidos"]
        tot_saldo_banco += info_dia["saldo_dia_min"]
        tot_alertas += len(info_dia["alertas"])
        if info_dia["status_dia"] == "Falta":
            dias_faltas += 1

        dias_apurados.append(info_dia)

    competencia = f"{ano:04d}-{mes:02d}"
    aceite = db.aceites_espelho.find_one(
        {"usuario_id": usuario_id, "competencia": competencia}
    )

    # No Banco de Horas (Art. 59 § 2º CLT), isentos (Admin e PJ) não acumulam banco de horas CLT
    isento_ponto, regime_vinculo = usuario_eh_isento_ponto(usuario, escala)
    banco_horas_ativo = bool(usuario.get("banco_horas_ativo", True)) and not isento_ponto

    return {
        "competencia": competencia,
        "ano": ano,
        "mes": mes,
        "usuario": usuario,
        "empresa": empresa,
        "escala": escala,
        "isento_ponto": isento_ponto,
        "regime_vinculo": regime_vinculo,
        "eh_pj": regime_vinculo == "PJ",
        "dias": dias_apurados,
        "aceite": aceite,
        "totais": {
            "min_previstos_ate_hoje": tot_previstos,
            "min_trabalhados": tot_trabalhados,
            "min_abonados": tot_abonados,
            "extras_50_min": tot_extras_50,
            "extras_100_min": tot_extras_100,
            "atrasos_min": tot_atrasos,
            "noturno_min": tot_noturno,
            "saldo_banco_min": tot_saldo_banco if banco_horas_ativo else 0,
            "banco_horas_ativo": banco_horas_ativo,
            "total_alertas": tot_alertas,
            "dias_faltas": dias_faltas,
            "fmt_previstos": formatar_minutos(tot_previstos),
            "fmt_trabalhados": formatar_minutos(tot_trabalhados),
            "fmt_abonados": formatar_minutos(tot_abonados),
            "fmt_extras_50": formatar_minutos(tot_extras_50),
            "fmt_extras_100": formatar_minutos(tot_extras_100),
            "fmt_atrasos": formatar_minutos(tot_atrasos),
            "fmt_noturno": formatar_minutos(tot_noturno),
            "fmt_saldo_banco": formatar_minutos(
                tot_saldo_banco if banco_horas_ativo else 0, mostrar_sinal=True
            ),
        },
    }
