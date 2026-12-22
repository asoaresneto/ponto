import re
from pymongo import MongoClient, ASCENDING, DESCENDING
from werkzeug.security import generate_password_hash
from config import Config, now_sp

_client: MongoClient | None = None


def clean_digits(val: str | None) -> str:
    if not val:
        return ""
    return re.sub(r"\D", "", str(val))


def get_client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(Config.MONGO_URI, tz_aware=True)
    return _client


def get_db():
    return get_client()[Config.MONGO_DB_NAME]


def init_db():
    """
    Inicializa coleções, índices obrigatórios e dados semente (empresa padrão,
    escalas CLT padrão, feriados nacionais e usuário administrador inicial)
    caso o banco esteja vazio.
    """
    db = get_db()

    # 1. Empresas (Empregadores / Estabelecimentos - controla contador atômico de NSR)
    db.empresas.create_index([("cnpj", ASCENDING)], unique=True)

    # 2. Usuários (Admins e Colaboradores)
    db.usuarios.create_index([("cpf", ASCENDING)], unique=True)
    db.usuarios.create_index([("email", ASCENDING)], unique=True, sparse=True)
    db.usuarios.create_index([("empresa_id", ASCENDING), ("ativo", ASCENDING)])

    # 3. Marcações de Ponto (REP-P Imutáveis - NSR único por empresa)
    db.marcacoes_ponto.create_index(
        [("empresa_id", ASCENDING), ("nsr", ASCENDING)], unique=True
    )
    db.marcacoes_ponto.create_index(
        [("usuario_id", ASCENDING), ("data_referencia", ASCENDING), ("data_hora", ASCENDING)]
    )
    db.marcacoes_ponto.create_index([("hash_sha256", ASCENDING)], unique=True)
    db.marcacoes_ponto.create_index([("empresa_id", ASCENDING), ("data_referencia", DESCENDING)])

    # 4. Ajustes de Ponto / Tratamentos (Auditáveis para AEJ - nunca alteram marcacoes_ponto)
    db.ajustes_ponto.create_index(
        [("usuario_id", ASCENDING), ("data_referencia", ASCENDING), ("status", ASCENDING)]
    )
    db.ajustes_ponto.create_index([("empresa_id", ASCENDING), ("status", ASCENDING), ("criado_em", DESCENDING)])

    # 5. Escalas de Trabalho
    db.escalas.create_index([("codigo", ASCENDING)], unique=True)

    # 6. Feriados
    db.feriados.create_index([("data", ASCENDING), ("empresa_id", ASCENDING)], unique=True)

    # 7. Aceites / Assinaturas Eletrônicas de Espelho Mensal
    db.aceites_espelho.create_index(
        [("usuario_id", ASCENDING), ("competencia", ASCENDING)], unique=True
    )

    # 8. Trilha de Auditoria (Audit Logs)
    db.audit_logs.create_index([("criado_em", DESCENDING)])
    db.audit_logs.create_index([("entidade", ASCENDING), ("acao", ASCENDING)])

    # 9. Cache de Geocodificação Reversa (Nominatim OpenStreetMap)
    db.geo_cache.create_index([("chave", ASCENDING)], unique=True)

    # 10. Tokens de Recuperação de Senha (uso único com expiração)
    db.password_resets.create_index([("token_hash", ASCENDING)], unique=True)
    db.password_resets.create_index([("usuario_id", ASCENDING), ("usado", ASCENDING)])
    db.password_resets.create_index([("expira_em", ASCENDING)])

    # 11. Log de Acesso dos Usuários (Auditoria de Autenticação e Segurança)
    db.logs_acesso.create_index([("data_hora", DESCENDING)])
    db.logs_acesso.create_index([("evento", ASCENDING), ("data_hora", DESCENDING)])
    db.logs_acesso.create_index([("usuario_id", ASCENDING), ("data_hora", DESCENDING)])
    db.logs_acesso.create_index([("email", ASCENDING), ("data_hora", DESCENDING)])

    _seed_initial_data(db)
    return db


def _seed_initial_data(db):
    agora = now_sp()

    # Semente de Escalas CLT Padrão
    if db.escalas.count_documents({}) == 0:
        escalas_padrao = [
            {
                "codigo": "CLT_44H_COMERCIAL",
                "nome": "44h Semanais (Seg-Sex 08:00-12:00 / 13:12-18:00)",
                "tipo": "semanal",
                "carga_semanal_min": 2640,
                "intervalo_minimo_min": 60,
                # 0=Seg ... 6=Dom
                "dias": {
                    "0": {"ativo": True, "horarios": ["08:00", "12:00", "13:12", "18:00"], "carga_min": 528},
                    "1": {"ativo": True, "horarios": ["08:00", "12:00", "13:12", "18:00"], "carga_min": 528},
                    "2": {"ativo": True, "horarios": ["08:00", "12:00", "13:12", "18:00"], "carga_min": 528},
                    "3": {"ativo": True, "horarios": ["08:00", "12:00", "13:12", "18:00"], "carga_min": 528},
                    "4": {"ativo": True, "horarios": ["08:00", "12:00", "13:12", "18:00"], "carga_min": 528},
                    "5": {"ativo": False, "horarios": [], "carga_min": 0},
                    "6": {"ativo": False, "horarios": [], "carga_min": 0},
                },
                "criado_em": agora,
            },
            {
                "codigo": "CLT_44H_SABADO",
                "nome": "44h Semanais c/ Sábado (Seg-Sex 08:00-12:00/13:30-17:30 + Sáb 08:00-12:00)",
                "tipo": "semanal",
                "carga_semanal_min": 2640,
                "intervalo_minimo_min": 60,
                "dias": {
                    "0": {"ativo": True, "horarios": ["08:00", "12:00", "13:30", "17:30"], "carga_min": 480},
                    "1": {"ativo": True, "horarios": ["08:00", "12:00", "13:30", "17:30"], "carga_min": 480},
                    "2": {"ativo": True, "horarios": ["08:00", "12:00", "13:30", "17:30"], "carga_min": 480},
                    "3": {"ativo": True, "horarios": ["08:00", "12:00", "13:30", "17:30"], "carga_min": 480},
                    "4": {"ativo": True, "horarios": ["08:00", "12:00", "13:30", "17:30"], "carga_min": 480},
                    "5": {"ativo": True, "horarios": ["08:00", "12:00"], "carga_min": 240},
                    "6": {"ativo": False, "horarios": [], "carga_min": 0},
                },
                "criado_em": agora,
            },
            {
                "codigo": "CLT_40H_COMERCIAL",
                "nome": "40h Semanais (Seg-Sex 09:00-12:00 / 13:00-18:00)",
                "tipo": "semanal",
                "carga_semanal_min": 2400,
                "intervalo_minimo_min": 60,
                "dias": {
                    "0": {"ativo": True, "horarios": ["09:00", "12:00", "13:00", "18:00"], "carga_min": 480},
                    "1": {"ativo": True, "horarios": ["09:00", "12:00", "13:00", "18:00"], "carga_min": 480},
                    "2": {"ativo": True, "horarios": ["09:00", "12:00", "13:00", "18:00"], "carga_min": 480},
                    "3": {"ativo": True, "horarios": ["09:00", "12:00", "13:00", "18:00"], "carga_min": 480},
                    "4": {"ativo": True, "horarios": ["09:00", "12:00", "13:00", "18:00"], "carga_min": 480},
                    "5": {"ativo": False, "horarios": [], "carga_min": 0},
                    "6": {"ativo": False, "horarios": [], "carga_min": 0},
                },
                "criado_em": agora,
            },
            {
                "codigo": "CLT_30H_MEIO_PERIODO",
                "nome": "30h Semanais Meio Período (Seg-Sex 08:00-14:15 c/ 15m intervalo)",
                "tipo": "semanal",
                "carga_semanal_min": 1800,
                "intervalo_minimo_min": 15,
                "dias": {
                    "0": {"ativo": True, "horarios": ["08:00", "11:00", "11:15", "14:15"], "carga_min": 360},
                    "1": {"ativo": True, "horarios": ["08:00", "11:00", "11:15", "14:15"], "carga_min": 360},
                    "2": {"ativo": True, "horarios": ["08:00", "11:00", "11:15", "14:15"], "carga_min": 360},
                    "3": {"ativo": True, "horarios": ["08:00", "11:00", "11:15", "14:15"], "carga_min": 360},
                    "4": {"ativo": True, "horarios": ["08:00", "11:00", "11:15", "14:15"], "carga_min": 360},
                    "5": {"ativo": False, "horarios": [], "carga_min": 0},
                    "6": {"ativo": False, "horarios": [], "carga_min": 0},
                },
                "criado_em": agora,
            },
            {
                "codigo": "CLT_12X36_DIURNO",
                "nome": "Escala 12x36 Diurno (07:00-19:00 c/ 1h intervalo)",
                "tipo": "12x36",
                "carga_turno_min": 660,
                "horarios_turno": ["07:00", "12:00", "13:00", "19:00"],
                "intervalo_minimo_min": 60,
                "dias": {},
                "criado_em": agora,
            },
            {
                "codigo": "CLT_12X36_NOTURNO",
                "nome": "Escala 12x36 Noturno (19:00-07:00 c/ 1h intervalo)",
                "tipo": "12x36",
                "carga_turno_min": 660,
                "horarios_turno": ["19:00", "00:00", "01:00", "07:00"],
                "intervalo_minimo_min": 60,
                "dias": {},
                "criado_em": agora,
            },
            {
                "codigo": "PJ_PRESTADOR",
                "nome": "PJ (Prestador de Serviço — Sem Vínculo/Controle CLT)",
                "tipo": "pj",
                "carga_semanal_min": 0,
                "intervalo_minimo_min": 0,
                "dias": {},
                "criado_em": agora,
            },
        ]
        db.escalas.insert_many(escalas_padrao)
    else:
        # Garante que a opção de jornada PJ exista também em bancos já inicializados
        db.escalas.update_one(
            {"codigo": "PJ_PRESTADOR"},
            {
                "$setOnInsert": {
                    "codigo": "PJ_PRESTADOR",
                    "nome": "PJ (Prestador de Serviço — Sem Vínculo/Controle CLT)",
                    "tipo": "pj",
                    "carga_semanal_min": 0,
                    "intervalo_minimo_min": 0,
                    "dias": {},
                    "criado_em": agora,
                }
            },
            upsert=True,
        )

    # Semente de Empresa Padrão
    empresa = db.empresas.find_one({})
    if not empresa:
        res_emp = db.empresas.insert_one(
            {
                "razao_social": Config.DEFAULT_EMPRESA_RAZAO,
                "nome_fantasia": "Matriz",
                "cnpj": clean_digits(Config.DEFAULT_EMPRESA_CNPJ),
                "cei_cno": "",
                "endereco": "Av. Paulista, 1000 - Bela Vista, São Paulo/SP",
                "nsr_atual": 0,
                "ultimo_hash": "GENESIS_REP_P_PORTARIA_671_2021",
                "ativo": True,
                "criado_em": agora,
            }
        )
        empresa_id = res_emp.inserted_id
    else:
        empresa_id = empresa["_id"]

    # Semente de Feriados Nacionais para o ano corrente
    ano_atual = agora.year
    if db.feriados.count_documents({}) == 0:
        feriados_nacionais = [
            (f"{ano_atual}-01-01", "Confraternização Universal"),
            (f"{ano_atual}-04-21", "Tiradentes"),
            (f"{ano_atual}-05-01", "Dia do Trabalhador"),
            (f"{ano_atual}-09-07", "Independência do Brasil"),
            (f"{ano_atual}-10-12", "Nossa Senhora Aparecida"),
            (f"{ano_atual}-11-02", "Finados"),
            (f"{ano_atual}-11-15", "Proclamação da República"),
            (f"{ano_atual}-11-20", "Dia Nacional de Zumbi e da Consciência Negra"),
            (f"{ano_atual}-12-25", "Natal"),
        ]
        for dt_str, desc in feriados_nacionais:
            db.feriados.insert_one(
                {
                    "data": dt_str,
                    "descricao": desc,
                    "empresa_id": None,  # Nacional (vale para todas)
                    "criado_em": agora,
                }
            )

    # Semente de Usuário Administrador Padrão se banco de usuários estiver vazio
    if db.usuarios.count_documents({}) == 0:
        escala_padrao = db.escalas.find_one({"codigo": "CLT_44H_COMERCIAL"})
        db.usuarios.insert_one(
            {
                "nome": "Administrador Geral RH",
                "cpf": clean_digits(Config.DEFAULT_ADMIN_CPF),
                "pis_nis": "00000000000",
                "email": Config.DEFAULT_ADMIN_EMAIL.lower().strip(),
                "senha_hash": generate_password_hash(Config.DEFAULT_ADMIN_PASSWORD),
                "perfil": "admin",
                "cargo": "Gestor de RH / DP",
                "departamento": "Recursos Humanos",
                "matricula": "ADM001",
                "data_nascimento": "",
                "data_inicio_registro": f"{ano_atual}-01-02",
                "data_admissao": f"{ano_atual}-01-02",
                "empresa_id": empresa_id,
                "escala_id": escala_padrao["_id"] if escala_padrao else None,
                "banco_horas_ativo": True,
                "ativo": True,
                "criado_em": agora,
            }
        )
        db.audit_logs.insert_one(
            {
                "entidade": "sistema",
                "acao": "BOOTSTRAP_ADMIN",
                "detalhes": "Criação automática da empresa padrão, escalas CLT e usuário administrador inicial.",
                "usuario_id": None,
                "usuario_nome": "SISTEMA",
                "ip": "127.0.0.1",
                "criado_em": agora,
            }
        )
