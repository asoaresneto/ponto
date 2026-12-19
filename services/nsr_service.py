import hashlib
import threading
from datetime import timedelta
from bson import ObjectId
from pymongo import ReturnDocument
from config import Config, now_sp
from database import get_db
from services.audit_service import registrar_auditoria
from services.geocoding import geocodificar_reverso, normalizar_geo_status

# Lock em memória complementar à operação atômica por empresa no MongoDB
# para serializar o encadeamento de hashes SHA-256 na mesma instância
_nsr_lock = threading.Lock()

TIPOS_MARCACAO = [
    ("ENTRADA", "Entrada"),
    ("INICIO_INTERVALO", "Início Intervalo"),
    ("FIM_INTERVALO", "Fim Intervalo"),
    ("SAIDA", "Saída"),
]

MAPA_LABEL_TIPO = dict(TIPOS_MARCACAO)


def sugerir_proximo_tipo(batidas_dia: list[dict]) -> tuple[str, str]:
    """
    Sugere o próximo tipo de marcação com base nas marcações efetivas do dia
    (originais + ajustes de inclusão aprovados).
    Ciclo padrão: ENTRADA -> INICIO_INTERVALO -> FIM_INTERVALO -> SAIDA.
    Se houver mais de 4 batidas (ex: 2º turno), alterna ENTRADA e SAIDA.
    """
    qtd = len(batidas_dia)
    if qtd == 0:
        return ("ENTRADA", "Entrada")
    if qtd == 1:
        return ("INICIO_INTERVALO", "Início Intervalo")
    if qtd == 2:
        return ("FIM_INTERVALO", "Fim Intervalo")
    if qtd == 3:
        return ("SAIDA", "Saída")
    if qtd % 2 == 0:
        return ("ENTRADA", "Entrada (Turno Extra)")
    return ("SAIDA", "Saída (Turno Extra)")


def calcular_hash_marcacao(
    cnpj: str,
    nsr: int,
    cpf: str,
    iso_timestamp: str,
    tipo: str,
    hash_anterior: str,
) -> str:
    """
    Gera o Hash SHA-256 encadeado (estilo blockchain/REP-P) contendo:
    CNPJ | NSR (9 dígitos) | CPF | DataHora ISO-8601 | Tipo | Hash Anterior
    """
    payload = f"{cnpj}|{nsr:09d}|{cpf}|{iso_timestamp}|{tipo}|{hash_anterior}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def obter_data_referencia_batida(usuario: dict, escala: dict | None, dt_oficial) -> str:
    """
    Determina a data de referência (YYYY-MM-DD) da batida.
    Para escalas noturnas que atravessam a meia-noite (ex: 12x36 Noturno 19h-07h),
    se o colaborador bateu ENTRADA ontem à noite e ainda não encerrou a jornada,
    uma batida na madrugada (antes das 11:00) vincula-se à data de início do turno.
    """
    hoje_str = dt_oficial.strftime("%Y-%m-%d")
    if dt_oficial.hour < 11:
        db = get_db()
        ontem_str = (dt_oficial.date() - timedelta(days=1)).strftime("%Y-%m-%d")
        batidas_ontem = list(
            db.marcacoes_ponto.find(
                {"usuario_id": usuario["_id"], "data_referencia": ontem_str}
            ).sort("data_hora", 1)
        )
        if batidas_ontem:
            ultima_ontem = batidas_ontem[-1]
            dt_ultima = ultima_ontem["data_hora"].astimezone(Config.TZ)
            # Se última batida de ontem foi após as 17h ou jornada está em aberto (<4 batidas e não SAIDA)
            diferenca_horas = (dt_oficial - dt_ultima).total_seconds() / 3600.0
            if ultima_ontem.get("tipo") != "SAIDA" and diferenca_horas <= 15:
                return ontem_str
    return hoje_str


def registrar_ponto_oficial(
    usuario: dict,
    tipo_solicitado: str | None = None,
    ip: str = "",
    user_agent: str = "",
    latitude: float | None = None,
    longitude: float | None = None,
    precisao_metros: float | None = None,
    geo_status: str | None = None,
) -> dict:
    """
    Registra uma marcação de ponto oficial REP-P:
    - Horário exclusivo do servidor (America/Sao_Paulo).
    - Proteção contra duplo clique acidental (< 60 segundos).
    - Incremento atômico de NSR por empregador e encadeamento SHA-256.
    - Imutável: apenas INSERT na coleção marcacoes_ponto.
    """
    db = get_db()
    dt_oficial = now_sp().replace(microsecond=0)

    empresa = db.empresas.find_one({"_id": usuario["empresa_id"]})
    if not empresa:
        raise ValueError("Empresa vinculada ao colaborador não encontrada.")

    escala = (
        db.escalas.find_one({"_id": usuario.get("escala_id")})
        if usuario.get("escala_id")
        else None
    )

    # Prevenção contra batida duplicada em intervalo inferior a 60 segundos
    ultima_batida = db.marcacoes_ponto.find_one(
        {"usuario_id": usuario["_id"]}, sort=[("data_hora", -1)]
    )
    if ultima_batida:
        dt_ant = ultima_batida["data_hora"].astimezone(Config.TZ)
        segundos = (dt_oficial - dt_ant).total_seconds()
        if 0 <= segundos < 60:
            raise ValueError(
                f"Marcação já registrada há {int(segundos)} segundos (NSR {ultima_batida['nsr']:09d}). Aguarde 1 minuto para nova batida."
            )

    data_ref = obter_data_referencia_batida(usuario, escala, dt_oficial)

    # Batidas existentes na data de referência para sugerir tipo caso não informado
    batidas_hoje = list(
        db.marcacoes_ponto.find(
            {"usuario_id": usuario["_id"], "data_referencia": data_ref}
        ).sort("data_hora", 1)
    )
    ajustes_hoje = list(
        db.ajustes_ponto.find(
            {
                "usuario_id": usuario["_id"],
                "data_referencia": data_ref,
                "status": "APROVADO",
                "categoria": "INCLUSAO_BATIDA",
            }
        )
    )
    todas_batidas = batidas_hoje + ajustes_hoje

    tipos_validos = {t[0] for t in TIPOS_MARCACAO}
    if tipo_solicitado and tipo_solicitado in tipos_validos:
        tipo = tipo_solicitado
    else:
        tipo, _ = sugerir_proximo_tipo(todas_batidas)

    iso_ts = dt_oficial.strftime("%Y-%m-%dT%H:%M:%S%z")

    # Validação e geocodificação reversa FORA do lock de NSR para nunca bloquear a fila atômica
    tem_coordenadas = (
        latitude is not None
        and longitude is not None
        and -90.0 <= float(latitude) <= 90.0
        and -180.0 <= float(longitude) <= 180.0
    )
    lat_val = float(latitude) if tem_coordenadas else None
    lng_val = float(longitude) if tem_coordenadas else None
    acc_val = (
        round(float(precisao_metros), 1)
        if (tem_coordenadas and precisao_metros is not None and float(precisao_metros) >= 0)
        else None
    )
    status_geo_final = normalizar_geo_status(geo_status, tem_coordenadas)
    endereco_aprox = geocodificar_reverso(lat_val, lng_val) if tem_coordenadas else None

    with _nsr_lock:
        # Incrementa NSR atomicamente na empresa
        emp_atualizada = db.empresas.find_one_and_update(
            {"_id": empresa["_id"]},
            {"$inc": {"nsr_atual": 1}},
            return_document=ReturnDocument.AFTER,
        )
        novo_nsr = int(emp_atualizada["nsr_atual"])

        # Busca o hash do registro imediatamente anterior (NSR - 1) ou hash gênesis
        if novo_nsr > 1:
            reg_ant = db.marcacoes_ponto.find_one(
                {"empresa_id": empresa["_id"], "nsr": novo_nsr - 1}
            )
            hash_anterior = (
                reg_ant["hash_sha256"]
                if reg_ant
                else emp_atualizada.get("ultimo_hash", "GENESIS_REP_P_PORTARIA_671_2021")
            )
        else:
            hash_anterior = "GENESIS_REP_P_PORTARIA_671_2021"

        hash_atual = calcular_hash_marcacao(
            cnpj=empresa["cnpj"],
            nsr=novo_nsr,
            cpf=usuario["cpf"],
            iso_timestamp=iso_ts,
            tipo=tipo,
            hash_anterior=hash_anterior,
        )

        documento = {
            "nsr": novo_nsr,
            "empresa_id": empresa["_id"],
            "empresa_cnpj": empresa["cnpj"],
            "empresa_razao": empresa["razao_social"],
            "empresa_cei_cno": empresa.get("cei_cno", ""),
            "usuario_id": usuario["_id"],
            "usuario_nome": usuario["nome"],
            "usuario_cpf": usuario["cpf"],
            "usuario_pis": usuario.get("pis_nis", ""),
            "data_referencia": data_ref,
            "data_hora": dt_oficial,
            "data_hora_iso": iso_ts,
            "hora_formatada": dt_oficial.strftime("%H:%M:%S"),
            "data_formatada": dt_oficial.strftime("%d/%m/%Y"),
            "tipo": tipo,
            "tipo_label": MAPA_LABEL_TIPO.get(tipo, tipo),
            "origem": "ORIGINAL_REPP",
            "hash_anterior": hash_anterior,
            "hash_sha256": hash_atual,
            "ip": ip,
            "user_agent": (user_agent or "")[:300],
            "latitude": lat_val,
            "longitude": lng_val,
            "accuracy": acc_val,
            "geo_status": status_geo_final,
            "endereco_aproximado": endereco_aprox,
            "localizacao": (
                {
                    "latitude": lat_val,
                    "longitude": lng_val,
                    "precisao_m": acc_val,
                    "geo_status": status_geo_final,
                    "endereco_aproximado": endereco_aprox,
                }
                if tem_coordenadas
                else None
            ),
            "inpi_registro": Config.REP_INPI_REGISTRO,
            "criado_em": dt_oficial,
        }

        res = db.marcacoes_ponto.insert_one(documento)
        documento["_id"] = res.inserted_id

        db.empresas.update_one(
            {"_id": empresa["_id"]},
            {"$set": {"ultimo_hash": hash_atual}},
        )

    detalhe_geo = (
        f" | GPS: {endereco_aprox} (±{int(round(acc_val))}m)"
        if (tem_coordenadas and acc_val is not None)
        else (f" | GPS: {endereco_aprox}" if tem_coordenadas else f" | GPS: {status_geo_final}")
    )
    registrar_auditoria(
        entidade="marcacoes_ponto",
        acao="REGISTRO_PONTO_REPP",
        detalhes=f"Marcação NSR {novo_nsr:09d} ({documento['tipo_label']}) em {documento['data_formatada']} às {documento['hora_formatada']}{detalhe_geo}.",
        usuario=usuario,
        ip=ip,
        metadados={
            "nsr": novo_nsr,
            "hash_sha256": hash_atual,
            "geo_status": status_geo_final,
            "latitude": lat_val,
            "longitude": lng_val,
            "accuracy": acc_val,
        },
    )

    return documento


def verificar_integridade_cadeia(empresa_id: ObjectId) -> dict:
    """
    Audita matematicamente toda a cadeia de NSR e Hashes SHA-256 de uma empresa
    para comprovar que nenhuma marcação original foi adulterada ou apagada.
    """
    db = get_db()
    registros = list(
        db.marcacoes_ponto.find({"empresa_id": empresa_id}).sort("nsr", 1)
    )
    hash_esperado_ant = "GENESIS_REP_P_PORTARIA_671_2021"
    nsr_esperado = 1
    inconsistencias = []

    for reg in registros:
        if reg["nsr"] != nsr_esperado:
            inconsistencias.append(
                f"Quebra de sequência NSR: esperado {nsr_esperado}, encontrado {reg['nsr']}."
            )
            nsr_esperado = reg["nsr"]

        recalculado = calcular_hash_marcacao(
            cnpj=reg["empresa_cnpj"],
            nsr=reg["nsr"],
            cpf=reg["usuario_cpf"],
            iso_timestamp=reg["data_hora_iso"],
            tipo=reg["tipo"],
            hash_anterior=hash_esperado_ant,
        )
        if reg["hash_anterior"] != hash_esperado_ant or reg["hash_sha256"] != recalculado:
            inconsistencias.append(
                f"Falha criptográfica no NSR {reg['nsr']:09d}: hash divergente."
            )

        hash_esperado_ant = reg["hash_sha256"]
        nsr_esperado += 1

    return {
        "integro": len(inconsistencias) == 0,
        "total_registros": len(registros),
        "ultimo_nsr": registros[-1]["nsr"] if registros else 0,
        "ultimo_hash": registros[-1]["hash_sha256"] if registros else hash_esperado_ant,
        "inconsistencias": inconsistencias,
    }
