import io
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from config import Config, now_sp
from services.clt_engine import formatar_data_br
from services.export_service import formatar_cnpj, formatar_cpf
from services.geocoding import extrair_info_geo_marcacao


def gerar_pdf_comprovante(marcacao: dict) -> bytes:
    """
    Gera o Comprovante de Registro de Ponto do Trabalhador em PDF
    em estrita conformidade com o Art. 79 / Art. 80 da Portaria MTP nº 671/2021:
    - Cabeçalho "COMPROVANTE DE REGISTRO DE PONTO DO TRABALHADOR"
    - Identificação do empregador (Razão Social, CNPJ, CEI/CNO/CAEPF)
    - Identificação do trabalhador (Nome, CPF)
    - Data e horário oficial da marcação (HH:MM:SS e fuso UTC-03:00)
    - Tipo de marcação
    - NSR (Número Sequencial de Registro)
    - Código Hash SHA-256 de autenticação e Registro INPI REP-P
    """
    buf = io.BytesIO()
    # Formato compacto tipo recibo oficial centralizado em A4 (fácil impressão ou envio mobile)
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"Comprovante Ponto NSR {marcacao['nsr']:09d}",
    )

    styles = getSampleStyleSheet()
    st_titulo = ParagraphStyle(
        "TituloRecibo",
        parent=styles["Heading2"],
        fontSize=12,
        leading=15,
        alignment=1,
        textColor=colors.HexColor("#201a55"),
        spaceAfter=4,
    )
    st_sub = ParagraphStyle(
        "SubRecibo",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11,
        alignment=1,
        textColor=colors.HexColor("#475569"),
        spaceAfter=10,
    )
    st_label = ParagraphStyle(
        "Label",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#64748b"),
    )
    st_valor = ParagraphStyle(
        "Valor",
        parent=styles["Normal"],
        fontSize=10,
        leading=13,
        textColor=colors.HexColor("#0f172a"),
    )
    st_hash = ParagraphStyle(
        "Hash",
        parent=styles["Code"],
        fontName="Courier",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#1e293b"),
    )

    elementos = []
    elementos.append(
        Paragraph("COMPROVANTE DE REGISTRO DE PONTO DO TRABALHADOR", st_titulo)
    )
    elementos.append(
        Paragraph(
            f"REP-P — Portaria MTP nº 671/2021 • Registro INPI: {marcacao.get('inpi_registro', Config.REP_INPI_REGISTRO)}",
            st_sub,
        )
    )

    cei_cno = marcacao.get("empresa_cei_cno") or "Não aplicável"
    dados_tabela = [
        [
            Paragraph("<b>NSR (Nº Sequencial)</b>", st_label),
            Paragraph(f"<b>{int(marcacao['nsr']):09d}</b>", st_valor),
        ],
        [
            Paragraph("<b>Empregador</b>", st_label),
            Paragraph(marcacao.get("empresa_razao", ""), st_valor),
        ],
        [
            Paragraph("<b>CNPJ / CEI-CNO</b>", st_label),
            Paragraph(
                f"{formatar_cnpj(marcacao.get('empresa_cnpj', ''))}  |  CEI/CNO: {cei_cno}",
                st_valor,
            ),
        ],
        [
            Paragraph("<b>Colaborador(a)</b>", st_label),
            Paragraph(marcacao.get("usuario_nome", ""), st_valor),
        ],
        [
            Paragraph("<b>CPF do Trabalhador</b>", st_label),
            Paragraph(formatar_cpf(marcacao.get("usuario_cpf", "")), st_valor),
        ],
        [
            Paragraph("<b>Data e Horário Oficial</b>", st_label),
            Paragraph(
                f"<b>{marcacao.get('data_formatada', '')} às {marcacao.get('hora_formatada', '')}</b> ({Config.TIMEZONE_NAME})",
                st_valor,
            ),
        ],
        [
            Paragraph("<b>Tipo de Marcação</b>", st_label),
            Paragraph(f"<b>{marcacao.get('tipo_label', marcacao.get('tipo', ''))}</b>", st_valor),
        ],
    ]

    geo_info = extrair_info_geo_marcacao(marcacao)
    if geo_info["tem_coords"]:
        precisao_str = (
            f"  |  <b>Precisão:</b> ±{int(round(geo_info['accuracy']))}m"
            if geo_info["accuracy"] is not None
            else ""
        )
        texto_geo_pdf = (
            f"{geo_info['endereco_aproximado']}<br/>"
            f"<font size='8.5' color='#475569'>Lat: {geo_info['latitude']:.6f}, "
            f"Lng: {geo_info['longitude']:.6f}{precisao_str}</font>"
        )
    else:
        texto_geo_pdf = f"{geo_info['geo_status_label']} ({geo_info['geo_status']})"

    dados_tabela.append(
        [
            Paragraph("<b>Localização / Endereço GPS</b>", st_label),
            Paragraph(texto_geo_pdf, st_valor),
        ]
    )

    tabela = Table(dados_tabela, colWidths=[48 * mm, 122 * mm])
    tabela.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6f7fd")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    elementos.append(tabela)
    elementos.append(Spacer(1, 5 * mm))

    hash_box = Table(
        [
            [Paragraph("<b>CÓDIGO HASH SHA-256 DE AUTENTICAÇÃO (ENCADEADO)</b>", st_label)],
            [Paragraph(marcacao.get("hash_sha256", ""), st_hash)],
            [
                Paragraph(
                    f"Hash Anterior: {(marcacao.get('hash_anterior') or '')[:48]}...",
                    st_label,
                )
            ],
        ],
        colWidths=[170 * mm],
    )
    hash_box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#94a3b8")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    elementos.append(hash_box)
    elementos.append(Spacer(1, 4 * mm))
    elementos.append(
        Paragraph(
            f"Documento emitido eletronicamente por {Config.REP_SOFTWARE_NOME} v{Config.REP_SOFTWARE_VERSAO} em {now_sp().strftime('%d/%m/%Y %H:%M:%S')}. Registro original imutável.",
            st_sub,
        )
    )

    doc.build(elementos)
    return buf.getvalue()


def gerar_pdf_espelho_mensal(espelho: dict) -> bytes:
    """
    Gera o Relatório Espelho de Ponto Eletrônico Mensal (Art. 84 Portaria MTP nº 671/2021)
    em orientação Paisagem A4, com todas as batidas originais e tratadas, totalizadores CLT,
    banco de horas, alertas e bloco de assinatura/aceite eletrônico.
    """
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=f"Espelho de Ponto {espelho['competencia']} - {espelho['usuario']['nome']}",
    )

    styles = getSampleStyleSheet()
    st_titulo = ParagraphStyle(
        "TitEspelho",
        parent=styles["Heading2"],
        fontSize=13,
        leading=16,
        textColor=colors.HexColor("#201a55"),
        spaceAfter=2,
    )
    st_info = ParagraphStyle(
        "InfoEspelho",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#334155"),
    )
    st_cel = ParagraphStyle(
        "CelEspelho",
        parent=styles["Normal"],
        fontSize=7.5,
        leading=9.5,
        textColor=colors.HexColor("#0f172a"),
    )

    emp = espelho["empresa"] or {}
    usr = espelho["usuario"]
    esc = espelho["escala"]
    tot = espelho["totais"]
    regime_vinc = espelho.get("regime_vinculo", "CLT")
    rotulo_vinculo = (
        "PJ (Prestador de Serviço — Sem Vínculo CLT)"
        if regime_vinc == "PJ"
        else ("Administrador / Gestor (Isento de Ponto)" if regime_vinc == "ADMIN" else "Empregado CLT")
    )

    elementos = []
    elementos.append(
        Paragraph(
            f"ESPELHO DE PONTO / FREQUÊNCIA ({'Portaria MTP nº 671/2021' if regime_vinc == 'CLT' else rotulo_vinculo}) — Competência: {espelho['mes']:02d}/{espelho['ano']}",
            st_titulo,
        )
    )

    cab_dados = [
        [
            Paragraph(
                f"<b>Empregador / Contratante:</b> {emp.get('razao_social', '')}<br/>"
                f"<b>CNPJ:</b> {formatar_cnpj(emp.get('cnpj', ''))} &nbsp;&nbsp; <b>CEI/CNO:</b> {emp.get('cei_cno') or '-'}<br/>"
                f"<b>Endereço:</b> {emp.get('endereco', '-')}",
                st_info,
            ),
            Paragraph(
                f"<b>Nome:</b> {usr.get('nome', '')} &nbsp;&nbsp; <b>Vínculo:</b> {rotulo_vinculo}<br/>"
                f"<b>CPF:</b> {formatar_cpf(usr.get('cpf', ''))} &nbsp;&nbsp; <b>PIS/NIS:</b> {usr.get('pis_nis') or '-'}<br/>"
                f"<b>Cargo:</b> {usr.get('cargo') or '-'} &nbsp;&nbsp; <b>Início Registro:</b> {formatar_data_br(usr.get('data_inicio_registro') or usr.get('data_admissao'))}"
                f"{(' &nbsp;&nbsp; <b>Nasc.:</b> ' + formatar_data_br(usr.get('data_nascimento'))) if usr.get('data_nascimento') else ''}<br/>"
                f"<b>Jornada / Escala:</b> {esc['nome'] if esc else '44h Semanais Padrão'}",
                st_info,
            ),
        ]
    ]
    t_cab = Table(cab_dados, colWidths=[130 * mm, 143 * mm])
    t_cab.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elementos.append(t_cab)
    elementos.append(Spacer(1, 3 * mm))

    # Tabela dia a dia
    linhas_dias = [
        [
            "Data",
            "Dia",
            "Marcações (* = AEJ)",
            "Endereço / Localização GPS",
            "Status / Ocorrência",
            "Prev.",
            "Trab.",
            "HE 50%",
            "HE 100%",
            "Atraso",
            "Noturno",
            "Saldo",
            "Alertas",
        ]
    ]

    for d in espelho["dias"]:
        marc_list = []
        loc_resumo = "-"
        for b in d["batidas_ativas"]:
            suf = "*" if b["origem"] == "AJUSTE_APROVADO" else ""
            marc_list.append(f"{b['hora_curta']}{suf}")
            if loc_resumo == "-" and b["origem"] == "ORIGINAL":
                if b.get("tem_coords"):
                    acc_s = f" (±{int(round(b['accuracy']))}m)" if b.get("accuracy") is not None else ""
                    end_curto = (b.get("endereco_aproximado") or "")[:55]
                    loc_resumo = f"{end_curto}{acc_s}"
                elif b.get("geo_status") and b.get("geo_status") != "nao_informada":
                    loc_resumo = f"GPS: {b.get('geo_status')}"
        marc_str = "  ".join(marc_list) if marc_list else "-"

        alert_curto = ", ".join([a["codigo"].replace("ART_", "Art.") for a in d["alertas"]]) or "-"
        status_txt = d["status_dia"]
        if d["tolerancia_art58"]:
            status_txt += " (Art.58)"

        linhas_dias.append(
            [
                d["data_br"][:5],
                d["dia_semana"],
                Paragraph(marc_str, st_cel),
                Paragraph(loc_resumo, st_cel),
                Paragraph(status_txt, st_cel),
                d["fmt_previstos"],
                d["fmt_trabalhados"],
                d["fmt_extras_50"],
                d["fmt_extras_100"],
                d["fmt_atrasos"],
                d["fmt_noturno"],
                d["fmt_saldo"],
                Paragraph(alert_curto, st_cel),
            ]
        )

    # Linha Totalizadora
    linhas_dias.append(
        [
            "TOTAIS",
            "-",
            f"Faltas: {tot['dias_faltas']}d",
            f"Abonado: {tot['fmt_abonados']}",
            "Apuração CLT",
            tot["fmt_previstos"],
            tot["fmt_trabalhados"],
            tot["fmt_extras_50"],
            tot["fmt_extras_100"],
            tot["fmt_atrasos"],
            tot["fmt_noturno"],
            tot["fmt_saldo_banco"],
            f"{tot['total_alertas']} alerta(s)",
        ]
    )

    col_w = [
        13 * mm,
        10 * mm,
        36 * mm,
        46 * mm,
        29 * mm,
        14 * mm,
        14 * mm,
        15 * mm,
        16 * mm,
        14 * mm,
        15 * mm,
        16 * mm,
        35 * mm,
    ]
    t_dias = Table(linhas_dias, colWidths=col_w, repeatRows=1)
    t_dias.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#201a55")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e2e8f0")),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                ("ALIGN", (0, 0), (1, -1), "CENTER"),
                ("ALIGN", (5, 0), (11, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ]
        )
    )
    elementos.append(t_dias)
    elementos.append(Spacer(1, 5 * mm))

    # Bloco de Assinatura / Aceite Eletrônico
    aceite = espelho.get("aceite")
    if aceite:
        dt_ac = aceite["assinado_em"].astimezone(Config.TZ).strftime("%d/%m/%Y %H:%M:%S")
        txt_ass = (
            f"<b>ACEITE ELETRÔNICO REGISTRADO:</b> Assinado digitalmente pelo colaborador em {dt_ac} "
            f"(IP: {aceite.get('ip', '-')}) | Hash do Aceite: <font face='Courier'>{aceite.get('hash_aceite', '')[:40]}...</font>"
        )
    else:
        txt_ass = (
            "Reconheço a exatidão das marcações e tratamentos constantes neste Espelho de Ponto Mensal.<br/><br/>"
            "_________________________________________________________ &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; "
            "_________________________________________________________<br/>"
            f"Assinatura do(a) Colaborador(a): {usr.get('nome', '')} &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; "
            f"Assinatura do Empregador / RH ({emp.get('razao_social', '')})"
        )

    elementos.append(Paragraph(txt_ass, st_info))

    doc.build(elementos)
    return buf.getvalue()
