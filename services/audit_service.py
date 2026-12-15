from bson import ObjectId
from config import now_sp
from database import get_db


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
