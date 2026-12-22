from bson import ObjectId
from config import Config, now_sp
from database import get_db

EVENTOS_LOG_ACESSO = [
    ("login_sucesso", "Login com Sucesso"),
    ("login_falha", "Falha de Login"),
    ("logout", "Logout"),
    ("solicitacao_reset_senha", "Solicitação de Reset de Senha"),
    ("senha_redefinida", "Senha Redefinida"),
]

MAPA_LABEL_EVENTO_ACESSO = dict(EVENTOS_LOG_ACESSO)


def registrar_auditoria(
    entidade: str,
    acao: str,
    detalhes: str,
    usuario: dict | None = None,
    ip: str = "",
    metadados: dict | None = None,
):
    """Registra evento imutável na coleção audit_logs."""
    db = get_db()
    uid = usuario.get("_id") if usuario else None
    if isinstance(uid, str):
        uid = ObjectId(uid)
    db.audit_logs.insert_one(
        {
            "entidade": entidade,
            "acao": acao,
            "detalhes": detalhes,
            "usuario_id": uid,
            "usuario_nome": usuario.get("nome", "SISTEMA") if usuario else "SISTEMA",
            "usuario_cpf": usuario.get("cpf", "") if usuario else "",
            "ip": ip or "",
            "metadados": metadados or {},
            "criado_em": now_sp(),
        }
    )


def registrar_log_acesso(
    evento: str,
    usuario: dict | None = None,
    email_informado: str = "",
    ip: str = "",
    user_agent: str = "",
    empresa_id: ObjectId | None = None,
    detalhes: str = "",
):
    """
    Registra evento de autenticação/segurança na coleção `logs_acesso` com:
    - data_hora (timezone-aware America/Sao_Paulo, salva em UTC pelo PyMongo e exibida em DD/MM/YYYY HH:MM:SS)
    - usuario_id, nome, email, cpf (quando identificado)
    - evento (login_sucesso, login_falha, logout, solicitacao_reset_senha, senha_redefinida)
    - ip (X-Forwarded-For / X-Real-IP) e user_agent
    """
    db = get_db()
    agora = now_sp()

    uid = usuario.get("_id") if usuario else None
    if isinstance(uid, str):
        try:
            uid = ObjectId(uid)
        except Exception:
            uid = None

    emp_id = empresa_id or (usuario.get("empresa_id") if usuario else None)
    if emp_id is None:
        emp_doc = db.empresas.find_one({}, {"_id": 1})
        emp_id = emp_doc["_id"] if emp_doc else None

    email_final = (
        (usuario.get("email") if usuario else "") or email_informado or ""
    ).strip().lower()
    nome_final = (usuario.get("nome") if usuario else "") or ""
    cpf_final = (usuario.get("cpf") if usuario else "") or ""

    db.logs_acesso.insert_one(
        {
            "empresa_id": emp_id,
            "data_hora": agora,
            "data_referencia": agora.strftime("%Y-%m-%d"),
            "data_hora_br": agora.astimezone(Config.TZ).strftime("%d/%m/%Y %H:%M:%S"),
            "usuario_id": uid,
            "nome": nome_final,
            "email": email_final,
            "cpf": cpf_final,
            "evento": evento,
            "ip": (ip or "").strip()[:80],
            "user_agent": (user_agent or "").strip()[:400],
            "detalhes": (detalhes or "").strip()[:300],
        }
    )
