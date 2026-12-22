import csv
import hashlib
import io
import zlib
from bson import ObjectId
from config import Config, now_sp
from database import get_db
from services.clt_engine import apurar_espelho_mensal, usuario_eh_isento_ponto


def formatar_cpf(cpf: str) -> str:
    d = (cpf or "").zfill(11)
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return cpf or ""


def formatar_cnpj(cnpj: str) -> str:
    d = (cnpj or "").zfill(14)
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return cnpj or ""


def _crc16_kermit_hex(texto: str) -> str:
    """Calcula CRC de 4 dígitos hexadecimais para registros AFD Portaria 671."""
    crc = zlib.crc32(texto.encode("utf-8")) & 0xFFFF
    return f"{crc:04X}"


def _listar_ids_usuarios_clt(db, empresa_id: ObjectId) -> set[ObjectId]:
    """
    Retorna o conjunto de `_id` dos empregados efetivamente submetidos ao controle
    de jornada CLT (excluindo usuários `admin` isentos e prestadores `PJ`).
    """
    escalas_map = {e["_id"]: e for e in db.escalas.find({})}
    ids_clt: set[ObjectId] = set()
    for u in db.usuarios.find({"empresa_id": empresa_id}):
        esc = escalas_map.get(u.get("escala_id"))
        isento, _ = usuario_eh_isento_ponto(u, esc)
        if not isento:
            ids_clt.add(u["_id"])
    return ids_clt


def exportar_afd_portaria671(
    empresa_id: ObjectId,
    data_inicio: str,
    data_fim: str,
    usuario_id: ObjectId | None = None,
    apenas_clt: bool = True,
) -> str:
    """
    Gera o Arquivo Fonte de Dados (AFD) para REP-P nos moldes do Anexo III da
    Portaria MTP nº 671/2021:
    - Tipo 1: Cabeçalho (empregador, CNPJ, CNO/CAEPF, período, geração, INPI REP-P)
    - Tipo 7: Marcação de ponto no REP-P (NSR, DataHora ISO-8601 com fuso, CPF,
              DataHora gravação, identificador coletor, online/offline, Hash SHA-256)
    - Tipo 9: Trailer com totalizadores de registros e assinatura/tipo 9
    """
    db = get_db()
    empresa = db.empresas.find_one({"_id": empresa_id})
    if not empresa:
        raise ValueError("Empresa não encontrada para geração do AFD.")

    filtro = {
        "empresa_id": empresa_id,
        "data_referencia": {"$gte": data_inicio, "$lte": data_fim},
    }
    if usuario_id:
        if apenas_clt:
            ids_clt = _listar_ids_usuarios_clt(db, empresa_id)
            filtro["usuario_id"] = usuario_id if usuario_id in ids_clt else ObjectId("000000000000000000000000")
        else:
            filtro["usuario_id"] = usuario_id
    elif apenas_clt:
        ids_clt = list(_listar_ids_usuarios_clt(db, empresa_id))
        filtro["usuario_id"] = {"$in": ids_clt}

    marcacoes = list(db.marcacoes_ponto.find(filtro).sort("nsr", 1))
    agora = now_sp().replace(microsecond=0)
    dh_geracao_iso = agora.strftime("%Y-%m-%dT%H:%M:%S%z")
    # Formata offset ISO com dois pontos (-03:00) conforme Anexo III Portaria 671
    if len(dh_geracao_iso) >= 5 and dh_geracao_iso[-5] in ("+", "-"):
        dh_geracao_iso = dh_geracao_iso[:-2] + ":" + dh_geracao_iso[-2:]

    cnpj = (empresa.get("cnpj") or "").zfill(14)[:14]
    cno = (empresa.get("cei_cno") or "").zfill(14)[:14]
    razao = (empresa.get("razao_social") or "")[:150].ljust(150)
    inpi = Config.REP_INPI_REGISTRO.zfill(17)[:17]

    linhas = []

    # Registro Tipo 1 - Cabeçalho AFD REP-P (modelo Portaria 671)
    cab_base = (
        f"000000000"  # Pos 1-9: 000000000
        f"1"  # Pos 10: Tipo do registro (1)
        f"1"  # Pos 11: Tipo identificador empregador (1=CNPJ, 2=CPF)
        f"{cnpj}"  # Pos 12-25: CNPJ/CPF (14 pos)
        f"{cno}"  # Pos 26-39: CNO/CAEPF (14 pos)
        f"{razao}"  # Pos 40-189: Razão social (150 pos)
        f"{inpi}"  # Pos 190-206: Nº registro INPI REP-P (17 pos)
        f"{data_inicio}"  # Pos 207-216: Data inicial (AAAA-MM-DD)
        f"{data_fim}"  # Pos 217-226: Data final (AAAA-MM-DD)
        f"{dh_geracao_iso}"  # Pos 227-250: Data/hora geração (24 pos)
        f"003"  # Pos 251-253: Versão leiaute AFD Portaria 671 (003)
        f"1"  # Tipo fabricante (1=CNPJ)
        f"{cnpj}"  # CNPJ desenvolvedor/empregador
        f"{''.ljust(30)}"  # Modelo
    )
    crc_cab = _crc16_kermit_hex(cab_base)
    linhas.append(f"{cab_base}{crc_cab}")

    # Registros Tipo 7 - Marcação de Ponto REP-P
    qtd_tipo_7 = 0
    for m in marcacoes:
        qtd_tipo_7 += 1
        nsr_fmt = f"{int(m['nsr']):09d}"
        dt_m = m["data_hora"].astimezone(Config.TZ).replace(microsecond=0)
        dh_marc = dt_m.strftime("%Y-%m-%dT%H:%M:%S%z")
        if len(dh_marc) >= 5 and dh_marc[-5] in ("+", "-"):
            dh_marc = dh_marc[:-2] + ":" + dh_marc[-2:]

        cpf_m = (m.get("usuario_cpf") or "").zfill(12)[:12]
        coletor = "01"  # 01 = Aplicativo Web/Mobile Coletor REP-P
        on_off = "0"  # 0 = On-line (horário direto do servidor)
        hash_sha = (m.get("hash_sha256") or "").ljust(64)[:64]

        linha_7 = (
            f"{nsr_fmt}"  # Pos 1-9: NSR
            f"7"  # Pos 10: Tipo 7 (Marcação REP-P)
            f"{dh_marc}"  # Pos 11-34: Data/hora marcação (AAAA-MM-DDThh:mm:ss±hh:mm)
            f"{cpf_m}"  # Pos 35-46: CPF do empregado (12 pos com zero à esquerda)
            f"{dh_marc}"  # Pos 47-70: Data/hora gravação no REP-P
            f"{coletor}"  # Pos 71-72: Identificador coletor
            f"{on_off}"  # Pos 73: 0=On-line, 1=Off-line
            f"{hash_sha}"  # Pos 74-137: Código Hash SHA-256 (64 hex)
        )
        linhas.append(linha_7)

    # Registro Tipo 9 - Trailer
    trailer = (
        f"999999999"  # Pos 1-9
        f"9"  # Tipo 9
        f"{0:09d}"  # Qtd tipo 2
        f"{0:09d}"  # Qtd tipo 3
        f"{0:09d}"  # Qtd tipo 4
        f"{0:09d}"  # Qtd tipo 5
        f"{0:09d}"  # Qtd tipo 6
        f"{qtd_tipo_7:09d}"  # Qtd tipo 7 (REP-P)
    )
    linhas.append(trailer)

    # Assinatura eletrônica simbólica (Registro Tipo 100 / Hash SHA-256 do arquivo)
    conteudo_base = "\r\n".join(linhas) + "\r\n"
    hash_arquivo = hashlib.sha256(conteudo_base.encode("utf-8")).hexdigest()
    linhas.append(f"ASSINATURA_DIGITAL_SHA256:{hash_arquivo}")

    return "\r\n".join(linhas) + "\r\n"


def exportar_aej_csv(
    empresa_id: ObjectId,
    ano: int,
    mes: int,
    usuario_id: ObjectId | None = None,
    apenas_clt: bool = True,
) -> str:
    """
    Gera o Arquivo Eletrônico de Jornada (AEJ - Programa de Tratamento de Registro de Ponto,
    Portaria MTP nº 671/2021 Art. 83) em formato CSV estruturado com trilha completa de
    marcações originais, tratamentos (inclusões/desconsiderações/abonos), motivos, aprovadores
    e totalizadores diários CLT.
    """
    db = get_db()
    filtro_usr = {"empresa_id": empresa_id}
    if usuario_id:
        filtro_usr["_id"] = usuario_id

    usuarios_brutos = list(db.usuarios.find(filtro_usr).sort("nome", 1))
    if apenas_clt:
        ids_clt = _listar_ids_usuarios_clt(db, empresa_id)
        usuarios = [u for u in usuarios_brutos if u["_id"] in ids_clt]
    else:
        usuarios = usuarios_brutos
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")

    writer.writerow(
        [
            "TIPO_REGISTRO",
            "CNPJ_EMPREGADOR",
            "COMPETENCIA",
            "CPF_COLABORADOR",
            "PIS_NIS",
            "NOME_COLABORADOR",
            "ESCALA",
            "DATA",
            "DIA_SEMANA",
            "STATUS_DIA",
            "MARCACOES_ORIGINAIS_NSR",
            "TRATAMENTOS_AJUSTES_AEJ",
            "HORAS_PREVISTAS",
            "HORAS_TRABALHADAS",
            "HORAS_ABONADAS",
            "EXTRAS_50",
            "EXTRAS_100",
            "ATRASOS_FALTAS",
            "ADICIONAL_NOTURNO_REDUZIDO",
            "SALDO_BANCO_HORAS",
            "TOLERANCIA_ART58",
            "ALERTAS_CLT",
            "LOCAIS_GEOLOCALIZACAO",
        ]
    )

    for u in usuarios:
        espelho = apurar_espelho_mensal(u["_id"], ano, mes)
        emp = espelho["empresa"]
        esc = espelho["escala"]
        nome_escala = esc["nome"] if esc else "44h Padrão"

        for dia in espelho["dias"]:
            originais_txt = " | ".join(
                [
                    f"{b['hora']}[NSR:{b['nsr']:09d}|{'ATIVA' if b['ativa'] else 'DESCONSIDERADA'}]"
                    for b in dia["batidas"]
                    if b["origem"] == "ORIGINAL"
                ]
            )
            tratamentos_txt = " | ".join(
                [
                    f"INCLUSAO:{b['hora']}({b.get('motivo', '')})"
                    for b in dia["batidas"]
                    if b["origem"] == "AJUSTE_APROVADO"
                ]
            )
            if dia["motivo_abono"]:
                abono_str = f"ABONO:{dia['min_abonados']}min({dia['motivo_abono']})"
                tratamentos_txt = (
                    f"{tratamentos_txt} | {abono_str}" if tratamentos_txt else abono_str
                )

            alertas_txt = " | ".join([a["texto"] for a in dia["alertas"]])
            locais_lista = []
            for b in dia["batidas_ativas"]:
                if b["origem"] != "ORIGINAL":
                    continue
                if b.get("tem_coords"):
                    acc_val = b.get("accuracy")
                    acc_txt = f" ±{int(round(acc_val))}m" if acc_val is not None else ""
                    locais_lista.append(
                        f"{b['hora_curta']}: {b['endereco_aproximado']} ({b['latitude']:.6f},{b['longitude']:.6f}{acc_txt})"
                    )
                else:
                    locais_lista.append(
                        f"{b['hora_curta']}: GPS {b.get('geo_status', 'nao_informada')}"
                    )
            locais_txt = " | ".join(locais_lista)

            writer.writerow(
                [
                    "AEJ_APURACAO_DIARIA",
                    emp.get("cnpj", ""),
                    espelho["competencia"],
                    u.get("cpf", ""),
                    u.get("pis_nis", ""),
                    u.get("nome", ""),
                    nome_escala,
                    dia["data"],
                    dia["dia_semana"],
                    dia["status_dia"],
                    originais_txt or "-",
                    tratamentos_txt or "-",
                    dia["fmt_previstos"],
                    dia["fmt_trabalhados"],
                    f"{dia['min_abonados'] // 60:02d}:{dia['min_abonados'] % 60:02d}",
                    dia["fmt_extras_50"],
                    dia["fmt_extras_100"],
                    dia["fmt_atrasos"],
                    dia["fmt_noturno"],
                    dia["fmt_saldo"],
                    "SIM" if dia["tolerancia_art58"] else "NAO",
                    alertas_txt or "OK",
                    locais_txt or "-",
                ]
            )

    return buffer.getvalue()
