import calendar
import hashlib
import os
import re
import secrets
from datetime import date, datetime, time, timedelta
from functools import wraps

from bson import ObjectId
from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from config import Config, now_sp
from database import clean_digits, get_db, init_db
from services.audit_service import (
    EVENTOS_LOG_ACESSO,
    MAPA_LABEL_EVENTO_ACESSO,
    registrar_auditoria,
    registrar_log_acesso,
)
from services.clt_engine import (
    apurar_espelho_mensal,
    formatar_data_br,
    formatar_minutos,
    normalizar_data_iso,
    obter_data_inicio_efetiva,
    usuario_eh_isento_ponto,
    usuario_eh_pj,
)
from services.email_service import enviar_email_reset_senha
from services.geocoding import extrair_info_geo_marcacao
from services.export_service import (
    exportar_aej_csv,
    exportar_afd_portaria671,
    formatar_cnpj,
    formatar_cpf,
)
from services.nsr_service import (
    MAPA_LABEL_TIPO,
    TIPOS_MARCACAO,
    obter_data_referencia_batida,
    registrar_ponto_oficial,
    sugerir_proximo_tipo,
    verificar_integridade_cadeia,
)
from services.pdf_service import gerar_pdf_comprovante, gerar_pdf_espelho_mensal

EXTENSOES_ATESTADO_PERMITIDAS = {"pdf", "png", "jpg", "jpeg", "webp"}


class UsuarioLogado(UserMixin):
    def __init__(self, doc: dict):
        self.doc = doc
        self.id = str(doc["_id"])
        self._id = doc["_id"]
        self.nome = doc.get("nome", "")
        self.cpf = doc.get("cpf", "")
        self.email = doc.get("email", "")
        self.perfil = doc.get("perfil", "colaborador")
        self.empresa_id = doc.get("empresa_id")
        self.cargo = doc.get("cargo", "")
        self.ativo = bool(doc.get("ativo", True))

    @property
    def is_active(self) -> bool:
        return self.ativo

    @property
    def is_admin(self) -> bool:
        return self.perfil == "admin"


def obter_ip_real() -> str:
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.headers.get("X-Real-IP") or request.remote_addr or "127.0.0.1"


def admin_required(f):
    @wraps(f)
    @login_required
    def decorated(*args, **kwargs):
        if not current_user.is_admin:
            flash("Acesso restrito a gestores / administradores de RH.", "erro")
            return redirect(url_for("painel_colaborador"))
        return f(*args, **kwargs)

    return decorated


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)

    # Inicializa MongoDB, índices e seed do primeiro boot
    init_db()

    login_manager = LoginManager()
    login_manager.login_view = "login"
    login_manager.login_message = "Faça login para acessar o sistema de ponto."
    login_manager.login_message_category = "info"
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str):
        try:
            doc = get_db().usuarios.find_one({"_id": ObjectId(user_id)})
            if doc and doc.get("ativo", True):
                return UsuarioLogado(doc)
        except Exception:
            return None
        return None

    # Token CSRF simples e seguro baseado em sessão para formulários POST/JSON
    @app.before_request
    def garantir_csrf():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(24)
        if request.method == "POST":
            token_enviado = (
                request.form.get("csrf_token")
                or request.headers.get("X-CSRF-Token")
                or (request.get_json(silent=True) or {}).get("csrf_token")
            )
            if not token_enviado or token_enviado != session.get("csrf_token"):
                if request.path.startswith("/api/"):
                    return jsonify({"ok": False, "erro": "Sessão expirada ou token CSRF inválido. Recarregue a página."}), 403
                flash("Sessão expirada. Tente novamente.", "erro")
                return redirect(request.referrer or url_for("login"))

    @app.context_processor
    def utilitarios_template():
        agora = now_sp()
        pendentes_count = 0
        if current_user.is_authenticated and current_user.is_admin:
            pendentes_count = get_db().ajustes_ponto.count_documents(
                {"empresa_id": current_user.empresa_id, "status": "PENDENTE"}
            )
        return {
            "csrf_token": session.get("csrf_token", ""),
            "formatar_cpf": formatar_cpf,
            "formatar_cnpj": formatar_cnpj,
            "formatar_minutos": formatar_minutos,
            "formatar_data_br": formatar_data_br,
            "extrair_geo": extrair_info_geo_marcacao,
            "agora_servidor": agora,
            "software_nome": Config.REP_SOFTWARE_NOME,
            "software_versao": Config.REP_SOFTWARE_VERSAO,
            "inpi_registro": Config.REP_INPI_REGISTRO,
            "ajustes_pendentes_nav": pendentes_count,
        }

    # =========================================================================
    # PWA ROOT FILES & HEALTHCHECK
    # =========================================================================
    @app.route("/sw.js")
    def service_worker():
        resp = send_from_directory(app.static_folder, "sw.js")
        resp.headers["Content-Type"] = "application/javascript"
        resp.headers["Service-Worker-Allowed"] = "/"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.route("/manifest.json")
    def pwa_manifest():
        return send_from_directory(app.static_folder, "manifest.json")

    @app.route("/api/relogio")
    def api_relogio():
        """Retorna timestamp exato do servidor (America/Sao_Paulo) para sincronismo do relógio digital."""
        agora = now_sp()
        return jsonify(
            {
                "ok": True,
                "epoch_ms": int(agora.timestamp() * 1000),
                "hora": agora.strftime("%H:%M:%S"),
                "data_br": agora.strftime("%d/%m/%Y"),
                "timezone": Config.TIMEZONE_NAME,
            }
        )

    @app.route("/health")
    def healthcheck():
        get_db().command("ping")
        return jsonify(
            {
                "status": "healthy",
                "service": Config.REP_SOFTWARE_NOME,
                "timezone": Config.TIMEZONE_NAME,
                "server_time": now_sp().isoformat(),
            }
        )

    # =========================================================================
    # AUTENTICAÇÃO
    # =========================================================================
    @app.route("/")
    def index():
        if not current_user.is_authenticated:
            return redirect(url_for("login"))
        if current_user.is_admin:
            return redirect(url_for("admin_dashboard"))
        return redirect(url_for("painel_colaborador"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("index"))

        if request.method == "POST":
            identificador = (request.form.get("identificador") or "").strip()
            senha = request.form.get("senha") or ""
            db = get_db()

            if "@" in identificador:
                usuario_doc = db.usuarios.find_one({"email": identificador.lower()})
            else:
                cpf_limpo = clean_digits(identificador)
                usuario_doc = db.usuarios.find_one({"cpf": cpf_limpo})

            if (
                not usuario_doc
                or not check_password_hash(usuario_doc.get("senha_hash", ""), senha)
            ):
                ip_req = obter_ip_real()
                ua_req = request.headers.get("User-Agent", "")
                registrar_auditoria(
                    entidade="autenticacao",
                    acao="LOGIN_FALHA",
                    detalhes=f"Tentativa inválida para identificador '{identificador}'.",
                    usuario=usuario_doc,
                    ip=ip_req,
                )
                registrar_log_acesso(
                    evento="login_falha",
                    usuario=usuario_doc,
                    email_informado=identificador,
                    ip=ip_req,
                    user_agent=ua_req,
                    detalhes="Credenciais inválidas",
                )
                flash("CPF/E-mail ou senha incorretos.", "erro")
                return render_template("login.html"), 401

            if not usuario_doc.get("ativo", True):
                registrar_log_acesso(
                    evento="login_falha",
                    usuario=usuario_doc,
                    email_informado=identificador,
                    ip=obter_ip_real(),
                    user_agent=request.headers.get("User-Agent", ""),
                    detalhes="Tentativa de acesso com cadastro inativo",
                )
                flash("Seu cadastro está inativo. Contate o RH.", "erro")
                return render_template("login.html"), 403

            user_obj = UsuarioLogado(usuario_doc)
            login_user(user_obj, remember=bool(request.form.get("lembrar")))
            ip_req = obter_ip_real()
            ua_req = request.headers.get("User-Agent", "")
            registrar_auditoria(
                entidade="autenticacao",
                acao="LOGIN_SUCESSO",
                detalhes=f"Login realizado ({user_obj.perfil}).",
                usuario=usuario_doc,
                ip=ip_req,
            )
            registrar_log_acesso(
                evento="login_sucesso",
                usuario=usuario_doc,
                ip=ip_req,
                user_agent=ua_req,
                detalhes=f"Perfil: {user_obj.perfil}",
            )

            if user_obj.is_admin:
                return redirect(url_for("admin_dashboard"))
            return redirect(url_for("painel_colaborador"))

        return render_template("login.html")

    @app.route("/logout", methods=["POST", "GET"])
    @login_required
    def logout():
        ip_req = obter_ip_real()
        ua_req = request.headers.get("User-Agent", "")
        registrar_auditoria(
            entidade="autenticacao",
            acao="LOGOUT",
            detalhes="Sessão encerrada pelo usuário.",
            usuario=current_user.doc,
            ip=ip_req,
        )
        registrar_log_acesso(
            evento="logout",
            usuario=current_user.doc,
            ip=ip_req,
            user_agent=ua_req,
            detalhes="Sessão encerrada pelo usuário",
        )
        logout_user()
        flash("Você saiu do sistema com segurança.", "sucesso")
        return redirect(url_for("login"))

    def _montar_url_publica(caminho: str) -> str:
        """Gera URL absoluta oficial (https://ponto.petra.app.br/...) para links de e-mail."""
        if Config.APP_PUBLIC_URL:
            return f"{Config.APP_PUBLIC_URL}{caminho}"
        proto = (
            request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip()
            or request.scheme
            or "https"
        )
        host = (
            request.headers.get("X-Forwarded-Host", "").split(",")[0].strip()
            or request.host
            or "ponto.petra.app.br"
        )
        return f"{proto}://{host}{caminho}"

    @app.route("/esqueci-senha", methods=["GET", "POST"])
    def esqueci_senha():
        if current_user.is_authenticated:
            return redirect(url_for("index"))

        mensagem_generica = (
            "Se o e-mail estiver cadastrado, enviaremos um link seguro para redefinir sua senha."
        )

        if request.method == "POST":
            email_informado = (request.form.get("email") or "").strip().lower()
            db = get_db()
            agora = now_sp()
            ip_req = obter_ip_real()
            ua_req = request.headers.get("User-Agent", "")

            usuario_doc = (
                db.usuarios.find_one({"email": email_informado, "ativo": True})
                if email_informado and "@" in email_informado
                else None
            )

            if usuario_doc:
                # Invalida eventuais tokens anteriores não utilizados deste usuário
                db.password_resets.update_many(
                    {"usuario_id": usuario_doc["_id"], "usado": False},
                    {"$set": {"usado": True, "invalidado_em": agora}},
                )

                token_bruto = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token_bruto.encode("utf-8")).hexdigest()
                minutos_exp = Config.PASSWORD_RESET_EXPIRATION_MIN
                expira_em = agora + timedelta(minutes=minutos_exp)

                db.password_resets.insert_one(
                    {
                        "usuario_id": usuario_doc["_id"],
                        "email": email_informado,
                        "token_hash": token_hash,
                        "criado_em": agora,
                        "expira_em": expira_em,
                        "usado": False,
                        "usado_em": None,
                        "solicitado_ip": ip_req,
                    }
                )

                caminho_reset = url_for("redefinir_senha", token=token_bruto)
                url_reset = _montar_url_publica(caminho_reset)

                enviado, detalhe_smtp = enviar_email_reset_senha(
                    destinatario=email_informado,
                    nome_usuario=usuario_doc.get("nome", ""),
                    url_reset=url_reset,
                    minutos_validade=minutos_exp,
                )

                registrar_auditoria(
                    entidade="autenticacao",
                    acao="SOLICITACAO_RESET_SENHA",
                    detalhes=(
                        f"Solicitação de reset de senha para '{email_informado}' "
                        f"(envio SMTP: {'SUCESSO' if enviado else 'FALHA - ' + detalhe_smtp[:120]})."
                    ),
                    usuario=usuario_doc,
                    ip=ip_req,
                )
                registrar_log_acesso(
                    evento="solicitacao_reset_senha",
                    usuario=usuario_doc,
                    email_informado=email_informado,
                    ip=ip_req,
                    user_agent=ua_req,
                    detalhes="Link de redefinição enviado via SMTP" if enviado else "Falha no envio SMTP",
                )
            else:
                registrar_auditoria(
                    entidade="autenticacao",
                    acao="SOLICITACAO_RESET_EMAIL_NAO_ENCONTRADO",
                    detalhes=f"Solicitação de reset para e-mail não localizado/inativo: '{email_informado[:80]}'.",
                    ip=ip_req,
                )
                registrar_log_acesso(
                    evento="solicitacao_reset_senha",
                    usuario=None,
                    email_informado=email_informado[:120],
                    ip=ip_req,
                    user_agent=ua_req,
                    detalhes="E-mail não localizado ou inativo",
                )

            flash(mensagem_generica, "sucesso")
            return redirect(url_for("esqueci_senha", enviado="1"))

        enviado_flag = request.args.get("enviado") == "1"
        return render_template("esqueci_senha.html", enviado=enviado_flag)

    @app.route("/redefinir-senha/<token>", methods=["GET", "POST"])
    def redefinir_senha(token: str):
        if current_user.is_authenticated:
            return redirect(url_for("index"))

        db = get_db()
        agora = now_sp()
        token_limpo = (token or "").strip()
        token_hash = hashlib.sha256(token_limpo.encode("utf-8")).hexdigest()

        reset_doc = db.password_resets.find_one({"token_hash": token_hash})
        token_valido = False
        motivo_invalido = "Este link de redefinição é inválido ou já foi utilizado."

        if reset_doc:
            expira_em = reset_doc.get("expira_em")
            if expira_em and expira_em.tzinfo is None:
                expira_em = expira_em.replace(tzinfo=Config.TZ)
            else:
                expira_em = expira_em.astimezone(Config.TZ) if expira_em else None

            if reset_doc.get("usado", False):
                motivo_invalido = "Este link de redefinição já foi utilizado anteriormente."
            elif not expira_em or agora > expira_em:
                motivo_invalido = (
                    f"Este link expirou (limite de {Config.PASSWORD_RESET_EXPIRATION_MIN} minutos). "
                    "Solicite um novo link abaixo."
                )
            else:
                usuario_alvo = db.usuarios.find_one(
                    {"_id": reset_doc["usuario_id"], "ativo": True}
                )
                if usuario_alvo:
                    token_valido = True
                else:
                    motivo_invalido = "Cadastro de usuário inativo ou não localizado."

        if not token_valido:
            return (
                render_template(
                    "redefinir_senha.html",
                    token_valido=False,
                    motivo_invalido=motivo_invalido,
                    token=token_limpo,
                ),
                400,
            )

        if request.method == "POST":
            nova_senha = request.form.get("senha") or ""
            confirmar_senha = request.form.get("confirmar_senha") or ""

            if len(nova_senha) < 6:
                flash("A nova senha deve ter pelo menos 6 caracteres.", "erro")
                return render_template(
                    "redefinir_senha.html",
                    token_valido=True,
                    token=token_limpo,
                )

            if nova_senha != confirmar_senha:
                flash("A confirmação de senha não coincide com a nova senha.", "erro")
                return render_template(
                    "redefinir_senha.html",
                    token_valido=True,
                    token=token_limpo,
                )

            ip_req = obter_ip_real()
            ua_req = request.headers.get("User-Agent", "")

            # Marca o token como usado de forma atômica (evita reuso concorrente)
            res_upd = db.password_resets.find_one_and_update(
                {"_id": reset_doc["_id"], "usado": False},
                {
                    "$set": {
                        "usado": True,
                        "usado_em": agora,
                        "usado_ip": ip_req,
                    }
                },
            )
            if not res_upd:
                flash("Este link já foi utilizado. Faça login ou solicite um novo link.", "erro")
                return redirect(url_for("esqueci_senha"))

            novo_hash = generate_password_hash(nova_senha)
            db.usuarios.update_one(
                {"_id": reset_doc["usuario_id"]},
                {"$set": {"senha_hash": novo_hash, "senha_redefinida_em": agora}},
            )

            usuario_doc = db.usuarios.find_one({"_id": reset_doc["usuario_id"]})
            registrar_auditoria(
                entidade="autenticacao",
                acao="SENHA_REDEFINIDA_POR_TOKEN",
                detalhes="Senha redefinida com sucesso via link de recuperação por e-mail.",
                usuario=usuario_doc,
                ip=ip_req,
            )
            registrar_log_acesso(
                evento="senha_redefinida",
                usuario=usuario_doc,
                ip=ip_req,
                user_agent=ua_req,
                detalhes="Senha redefinida via link de recuperação por e-mail",
            )
            flash("Sua senha foi redefinida com sucesso! Faça login com a nova senha.", "sucesso")
            return redirect(url_for("login"))

        return render_template(
            "redefinir_senha.html",
            token_valido=True,
            token=token_limpo,
        )

    # =========================================================================
    # ÁREA DO COLABORADOR (MOBILE-FIRST / PWA)
    # =========================================================================
    @app.route("/colaborador")
    @login_required
    def painel_colaborador():
        db = get_db()
        agora = now_sp()
        ano = int(request.args.get("ano", agora.year))
        mes = int(request.args.get("mes", agora.month))

        escala = (
            db.escalas.find_one({"_id": current_user.doc.get("escala_id")})
            if current_user.doc.get("escala_id")
            else None
        )
        data_ref_atual = obter_data_referencia_batida(current_user.doc, escala, agora)

        batidas_hoje = list(
            db.marcacoes_ponto.find(
                {"usuario_id": current_user._id, "data_referencia": data_ref_atual}
            ).sort("data_hora", 1)
        )
        ajustes_inc_hoje = list(
            db.ajustes_ponto.find(
                {
                    "usuario_id": current_user._id,
                    "data_referencia": data_ref_atual,
                    "status": "APROVADO",
                    "categoria": "INCLUSAO_BATIDA",
                }
            )
        )
        prox_codigo, prox_label = sugerir_proximo_tipo(batidas_hoje + ajustes_inc_hoje)

        espelho = apurar_espelho_mensal(current_user._id, ano, mes)

        meus_ajustes = list(
            db.ajustes_ponto.find({"usuario_id": current_user._id})
            .sort("criado_em", -1)
            .limit(15)
        )

        return render_template(
            "colaborador.html",
            batidas_hoje=batidas_hoje,
            data_ref_atual=data_ref_atual,
            prox_codigo=prox_codigo,
            prox_label=prox_label,
            tipos_marcacao=TIPOS_MARCACAO,
            espelho=espelho,
            meus_ajustes=meus_ajustes,
            ano_sel=ano,
            mes_sel=mes,
        )

    @app.route("/api/ponto/bater", methods=["POST"])
    @login_required
    def api_bater_ponto():
        if current_user.is_admin:
            return (
                jsonify(
                    {
                        "ok": False,
                        "erro": "Usuários com perfil Administrador são isentos de registro de ponto.",
                    }
                ),
                403,
            )

        dados = request.get_json(silent=True) or request.form.to_dict()
        tipo_solicitado = dados.get("tipo") or None
        lat = dados.get("latitude")
        lng = dados.get("longitude")
        acc = dados.get("accuracy")
        geo_status_req = (dados.get("geo_status") or "").strip() or None

        try:
            lat_f = float(lat) if lat not in (None, "") else None
            lng_f = float(lng) if lng not in (None, "") else None
            acc_f = float(acc) if acc not in (None, "") else None
        except (TypeError, ValueError):
            lat_f = lng_f = acc_f = None

        try:
            doc = registrar_ponto_oficial(
                usuario=current_user.doc,
                tipo_solicitado=tipo_solicitado,
                ip=obter_ip_real(),
                user_agent=request.headers.get("User-Agent", ""),
                latitude=lat_f,
                longitude=lng_f,
                precisao_metros=acc_f,
                geo_status=geo_status_req,
            )
        except ValueError as exc:
            return jsonify({"ok": False, "erro": str(exc)}), 400

        geo_doc = extrair_info_geo_marcacao(doc)
        return jsonify(
            {
                "ok": True,
                "mensagem": f"Ponto registrado com sucesso! ({doc['tipo_label']} às {doc['hora_formatada']})",
                "comprovante": {
                    "id": str(doc["_id"]),
                    "nsr": f"{doc['nsr']:09d}",
                    "empresa_razao": doc["empresa_razao"],
                    "empresa_cnpj": formatar_cnpj(doc["empresa_cnpj"]),
                    "empresa_cei_cno": doc.get("empresa_cei_cno") or "-",
                    "usuario_nome": doc["usuario_nome"],
                    "usuario_cpf": formatar_cpf(doc["usuario_cpf"]),
                    "data": doc["data_formatada"],
                    "hora": doc["hora_formatada"],
                    "tipo_label": doc["tipo_label"],
                    "hash_sha256": doc["hash_sha256"],
                    "tem_coords": geo_doc["tem_coords"],
                    "latitude": geo_doc["latitude"],
                    "longitude": geo_doc["longitude"],
                    "accuracy": geo_doc["accuracy"],
                    "geo_status": geo_doc["geo_status"],
                    "geo_status_label": geo_doc["geo_status_label"],
                    "endereco_aproximado": geo_doc["endereco_aproximado"],
                    "url_html": url_for("ver_comprovante", marcacao_id=str(doc["_id"])),
                    "url_pdf": url_for(
                        "baixar_comprovante_pdf", marcacao_id=str(doc["_id"])
                    ),
                },
            }
        )

    @app.route("/comprovante/<marcacao_id>")
    @login_required
    def ver_comprovante(marcacao_id: str):
        db = get_db()
        try:
            m = db.marcacoes_ponto.find_one({"_id": ObjectId(marcacao_id)})
        except Exception:
            abort(404)
        if not m:
            abort(404)
        if not current_user.is_admin and m["usuario_id"] != current_user._id:
            abort(403)
        return render_template("comprovante.html", marcacao=m)

    @app.route("/comprovante/<marcacao_id>/pdf")
    @login_required
    def baixar_comprovante_pdf(marcacao_id: str):
        db = get_db()
        try:
            m = db.marcacoes_ponto.find_one({"_id": ObjectId(marcacao_id)})
        except Exception:
            abort(404)
        if not m:
            abort(404)
        if not current_user.is_admin and m["usuario_id"] != current_user._id:
            abort(403)

        pdf_bytes = gerar_pdf_comprovante(m)
        nome_arq = f"comprovante_ponto_NSR_{m['nsr']:09d}.pdf"
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{nome_arq}"'},
        )

    @app.route("/colaborador/solicitar-ajuste", methods=["POST"])
    @login_required
    def solicitar_ajuste():
        db = get_db()
        data_ref = (request.form.get("data_referencia") or "").strip()
        categoria = (request.form.get("categoria") or "INCLUSAO_BATIDA").strip()
        tipo_marcacao = (request.form.get("tipo_marcacao") or "ENTRADA").strip()
        hora_ajustada = (request.form.get("hora_ajustada") or "").strip()
        minutos_abonados_raw = (request.form.get("minutos_abonados") or "").strip()
        motivo = (request.form.get("motivo") or "").strip()

        if not data_ref or len(motivo) < 5:
            flash("Informe a data e uma justificativa detalhada (mínimo 5 caracteres).", "erro")
            return redirect(url_for("painel_colaborador"))

        if categoria == "INCLUSAO_BATIDA" and not hora_ajustada:
            flash("Informe o horário da batida esquecida (HH:MM).", "erro")
            return redirect(url_for("painel_colaborador"))

        minutos_abonados = None
        if categoria == "ABONO_FALTA" and minutos_abonados_raw:
            try:
                if ":" in minutos_abonados_raw:
                    p = minutos_abonados_raw.split(":")
                    minutos_abonados = int(p[0]) * 60 + int(p[1])
                else:
                    minutos_abonados = int(minutos_abonados_raw)
            except ValueError:
                minutos_abonados = None

        # Upload opcional de atestado / comprovante
        anexo_nome = None
        arquivo = request.files.get("anexo")
        if arquivo and arquivo.filename:
            nome_seguro = secure_filename(arquivo.filename)
            ext = nome_seguro.rsplit(".", 1)[-1].lower() if "." in nome_seguro else ""
            if ext not in EXTENSOES_ATESTADO_PERMITIDAS:
                flash("Formato de anexo inválido. Envie PDF, PNG, JPG ou WEBP.", "erro")
                return redirect(url_for("painel_colaborador"))
            anexo_nome = f"{current_user.id}_{int(now_sp().timestamp())}_{nome_seguro}"
            arquivo.save(os.path.join(Config.UPLOAD_FOLDER, anexo_nome))

        doc_ajuste = {
            "empresa_id": current_user.empresa_id,
            "usuario_id": current_user._id,
            "usuario_nome": current_user.nome,
            "usuario_cpf": current_user.cpf,
            "data_referencia": data_ref,
            "categoria": categoria,  # INCLUSAO_BATIDA | ABONO_FALTA | DESCONSIDERAR_BATIDA
            "tipo_marcacao": tipo_marcacao if categoria == "INCLUSAO_BATIDA" else None,
            "hora_ajustada": hora_ajustada if categoria == "INCLUSAO_BATIDA" else None,
            "minutos_abonados": minutos_abonados,
            "motivo": motivo,
            "anexo": anexo_nome,
            "status": "PENDENTE",
            "criado_em": now_sp(),
            "avaliado_por_id": None,
            "avaliado_por_nome": None,
            "avaliado_em": None,
            "parecer_rh": None,
        }
        db.ajustes_ponto.insert_one(doc_ajuste)

        registrar_auditoria(
            entidade="ajustes_ponto",
            acao="SOLICITACAO_AJUSTE",
            detalhes=f"Solicitação ({categoria}) para {data_ref}: {motivo}",
            usuario=current_user.doc,
            ip=obter_ip_real(),
        )
        flash("Solicitação enviada ao RH para análise e aprovação.", "sucesso")
        return redirect(url_for("painel_colaborador"))

    @app.route("/uploads/<path:filename>")
    @login_required
    def ver_anexo(filename: str):
        # Somente admin ou o próprio dono do anexo pode visualizar
        if not current_user.is_admin and not filename.startswith(f"{current_user.id}_"):
            abort(403)
        return send_from_directory(Config.UPLOAD_FOLDER, filename)

    @app.route("/espelho/assinar", methods=["POST"])
    @login_required
    def assinar_espelho():
        db = get_db()
        competencia = (request.form.get("competencia") or "").strip()
        try:
            ano, mes = [int(x) for x in competencia.split("-")]
        except Exception:
            flash("Competência inválida para assinatura.", "erro")
            return redirect(request.referrer or url_for("painel_colaborador"))

        espelho = apurar_espelho_mensal(current_user._id, ano, mes)
        agora = now_sp()
        payload = (
            f"{current_user.cpf}|{competencia}|"
            f"trab={espelho['totais']['min_trabalhados']}|"
            f"saldo={espelho['totais']['saldo_banco_min']}|"
            f"{agora.isoformat()}"
        )
        hash_aceite = hashlib.sha256(payload.encode("utf-8")).hexdigest()

        db.aceites_espelho.update_one(
            {"usuario_id": current_user._id, "competencia": competencia},
            {
                "$set": {
                    "usuario_id": current_user._id,
                    "usuario_nome": current_user.nome,
                    "usuario_cpf": current_user.cpf,
                    "empresa_id": current_user.empresa_id,
                    "competencia": competencia,
                    "assinado_em": agora,
                    "ip": obter_ip_real(),
                    "user_agent": (request.headers.get("User-Agent") or "")[:250],
                    "hash_aceite": hash_aceite,
                    "resumo_totais": espelho["totais"],
                }
            },
            upsert=True,
        )

        registrar_auditoria(
            entidade="aceites_espelho",
            acao="ASSINATURA_ELETRONICA_ESPELHO",
            detalhes=f"Aceite eletrônico do espelho {competencia} registrado (Hash {hash_aceite[:16]}...).",
            usuario=current_user.doc,
            ip=obter_ip_real(),
        )
        flash(f"Espelho de ponto ({competencia}) assinado eletronicamente com sucesso!", "sucesso")
        return redirect(request.referrer or url_for("painel_colaborador", ano=ano, mes=mes))

    @app.route("/colaborador/espelho/pdf")
    @login_required
    def meu_espelho_pdf():
        agora = now_sp()
        ano = int(request.args.get("ano", agora.year))
        mes = int(request.args.get("mes", agora.month))
        espelho = apurar_espelho_mensal(current_user._id, ano, mes)
        pdf_bytes = gerar_pdf_espelho_mensal(espelho)
        nome = f"espelho_ponto_{espelho['competencia']}_{current_user.cpf}.pdf"
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{nome}"'},
        )

    # =========================================================================
    # ÁREA ADMINISTRATIVA (DASHBOARD, COLABORADORES, ESPELHO, AJUSTES, AUDITORIA)
    # =========================================================================
    @app.route("/admin")
    @admin_required
    def admin_dashboard():
        db = get_db()
        agora = now_sp()
        hoje_str = agora.strftime("%Y-%m-%d")
        hora_atual_min = agora.hour * 60 + agora.minute

        empresa = db.empresas.find_one({"_id": current_user.empresa_id})
        todos_usuarios_ativos = list(
            db.usuarios.find(
                {"empresa_id": current_user.empresa_id, "ativo": True}
            ).sort("nome", 1)
        )
        escalas_map = {e["_id"]: e for e in db.escalas.find({})}

        # Separa o quadro: apenas colaboradores CLT participam de presença obrigatória e alertas de ausência/atraso
        colaboradores_clt = []
        total_admins_isentos = 0
        total_pjs = 0
        for u in todos_usuarios_ativos:
            esc_u = escalas_map.get(u.get("escala_id"))
            isento_u, regime_u = usuario_eh_isento_ponto(u, esc_u)
            if regime_u == "ADMIN":
                total_admins_isentos += 1
            elif regime_u == "PJ":
                total_pjs += 1
            else:
                colaboradores_clt.append(u)

        batidas_hoje = list(
            db.marcacoes_ponto.find(
                {"empresa_id": current_user.empresa_id, "data_referencia": hoje_str}
            ).sort("data_hora", 1)
        )
        por_usuario: dict[ObjectId, list[dict]] = {}
        for b in batidas_hoje:
            por_usuario.setdefault(b["usuario_id"], []).append(b)

        trabalhando_agora = []
        em_intervalo = []
        encerraram_jornada = []
        ausentes_atrasados = []

        for col in colaboradores_clt:
            dt_ini_col = obter_data_inicio_efetiva(col)
            b_col = por_usuario.get(col["_id"], [])
            esc = escalas_map.get(col.get("escala_id"))
            dia_cfg = (esc.get("dias", {}).get(str(agora.weekday()), {}) if esc else {})

            if b_col:
                ultima = b_col[-1]
                tp = ultima.get("tipo")
                item = {
                    "usuario": col,
                    "ultima_batida": ultima["hora_formatada"],
                    "qtd_batidas": len(b_col),
                    "escala_nome": esc["nome"] if esc else "44h Padrão",
                    "regime": "CLT",
                }
                if tp in ("ENTRADA", "FIM_INTERVALO"):
                    trabalhando_agora.append(item)
                elif tp == "INICIO_INTERVALO":
                    em_intervalo.append(item)
                else:
                    encerraram_jornada.append(item)
            else:
                # Se a data de início de registro for futura em relação a hoje, não contabiliza ausência/pendência
                if dt_ini_col and agora.date() < dt_ini_col:
                    continue
                # Verifica se deveria estar trabalhando hoje e se já passou da tolerância de 5 min da entrada
                horarios = dia_cfg.get("horarios", []) if dia_cfg.get("ativo") else []
                atrasado = False
                entrada_prev = "-"
                if horarios:
                    entrada_prev = horarios[0]
                    p = entrada_prev.split(":")
                    min_ent = int(p[0]) * 60 + int(p[1])
                    if hora_atual_min > (min_ent + 5):
                        atrasado = True
                if horarios:
                    ausentes_atrasados.append(
                        {
                            "usuario": col,
                            "entrada_prevista": entrada_prev,
                            "atrasado": atrasado,
                            "escala_nome": esc["nome"] if esc else "44h Padrão",
                        }
                    )

        ajustes_pendentes = db.ajustes_ponto.count_documents(
            {"empresa_id": current_user.empresa_id, "status": "PENDENTE"}
        )
        ultimas_marcacoes = list(
            db.marcacoes_ponto.find({"empresa_id": current_user.empresa_id})
            .sort("nsr", -1)
            .limit(10)
        )
        integridade = verificar_integridade_cadeia(current_user.empresa_id)

        return render_template(
            "admin_dashboard.html",
            empresa=empresa,
            total_ativos=len(colaboradores_clt),
            total_admins_isentos=total_admins_isentos,
            total_pjs=total_pjs,
            trabalhando_agora=trabalhando_agora,
            em_intervalo=em_intervalo,
            encerraram_jornada=encerraram_jornada,
            ausentes_atrasados=ausentes_atrasados,
            ajustes_pendentes=ajustes_pendentes,
            ultimas_marcacoes=ultimas_marcacoes,
            integridade=integridade,
        )

    @app.route("/admin/colaboradores", methods=["GET", "POST"])
    @admin_required
    def admin_colaboradores():
        db = get_db()
        if request.method == "POST":
            acao_form = request.form.get("acao_form", "salvar_colaborador")

            if acao_form == "salvar_empresa":
                razao = (request.form.get("razao_social") or "").strip()
                cnpj = clean_digits(request.form.get("cnpj"))
                cei_cno = clean_digits(request.form.get("cei_cno"))
                endereco = (request.form.get("endereco") or "").strip()
                if not razao or len(cnpj) != 14:
                    flash("Razão Social e CNPJ válido (14 dígitos) são obrigatórios.", "erro")
                else:
                    db.empresas.update_one(
                        {"_id": current_user.empresa_id},
                        {
                            "$set": {
                                "razao_social": razao,
                                "cnpj": cnpj,
                                "cei_cno": cei_cno,
                                "endereco": endereco,
                            }
                        },
                    )
                    registrar_auditoria(
                        entidade="empresas",
                        acao="ATUALIZAR_EMPRESA",
                        detalhes=f"Dados cadastrais da empresa {razao} ({cnpj}) atualizados.",
                        usuario=current_user.doc,
                        ip=obter_ip_real(),
                    )
                    flash("Dados do empregador atualizados com sucesso.", "sucesso")
                return redirect(url_for("admin_colaboradores"))

            if acao_form == "criar_feriado":
                dt_f = (request.form.get("data_feriado") or "").strip()
                desc_f = (request.form.get("descricao_feriado") or "").strip()
                if dt_f and desc_f:
                    db.feriados.update_one(
                        {"data": dt_f, "empresa_id": current_user.empresa_id},
                        {
                            "$set": {
                                "data": dt_f,
                                "descricao": desc_f,
                                "empresa_id": current_user.empresa_id,
                                "criado_em": now_sp(),
                            }
                        },
                        upsert=True,
                    )
                    flash(f"Feriado {dt_f} ({desc_f}) cadastrado.", "sucesso")
                return redirect(url_for("admin_colaboradores"))

            # Criar ou editar colaborador
            usuario_id = (request.form.get("usuario_id") or "").strip()
            nome = (request.form.get("nome") or "").strip()
            cpf = clean_digits(request.form.get("cpf"))
            pis_nis = clean_digits(request.form.get("pis_nis"))
            email = (request.form.get("email") or "").strip().lower()
            cargo = (request.form.get("cargo") or "").strip()
            departamento = (request.form.get("departamento") or "").strip()
            matricula = (request.form.get("matricula") or "").strip()
            data_nascimento = normalizar_data_iso(request.form.get("data_nascimento"))
            data_inicio_raw = (
                request.form.get("data_inicio_registro")
                if "data_inicio_registro" in request.form
                else request.form.get("data_admissao")
            )
            data_inicio_registro = normalizar_data_iso(data_inicio_raw)
            perfil = request.form.get("perfil", "colaborador")
            if perfil not in ("admin", "colaborador"):
                perfil = "colaborador"
            escala_id_str = request.form.get("escala_id")
            escala_oid = None
            escala_doc_sel = None
            if escala_id_str == "PJ" or escala_id_str == "PJ_PRESTADOR":
                escala_doc_sel = db.escalas.find_one({"codigo": "PJ_PRESTADOR"})
                escala_oid = escala_doc_sel["_id"] if escala_doc_sel else None
            elif escala_id_str:
                try:
                    escala_oid = ObjectId(escala_id_str)
                    escala_doc_sel = db.escalas.find_one({"_id": escala_oid})
                except Exception:
                    escala_oid = None

            eh_pj_sel = (
                escala_doc_sel is not None
                and (
                    escala_doc_sel.get("tipo") == "pj"
                    or (escala_doc_sel.get("codigo") or "").startswith("PJ")
                )
            )
            tipo_vinculo = "PJ" if eh_pj_sel else "CLT"
            isento_sel = (perfil == "admin") or eh_pj_sel
            banco_horas_ativo = (request.form.get("banco_horas_ativo") == "on") and not isento_sel
            ativo = request.form.get("ativo") == "on"
            senha = request.form.get("senha") or ""

            if not nome or len(cpf) != 11:
                flash("Nome completo e CPF com 11 dígitos são obrigatórios.", "erro")
                return redirect(url_for("admin_colaboradores"))

            campos = {
                "nome": nome,
                "cpf": cpf,
                "pis_nis": pis_nis,
                "email": email or None,
                "cargo": cargo,
                "departamento": departamento,
                "matricula": matricula,
                "data_nascimento": data_nascimento,
                "data_inicio_registro": data_inicio_registro,
                "data_admissao": data_inicio_registro,
                "perfil": perfil,
                "tipo_vinculo": tipo_vinculo,
                "escala_id": escala_oid,
                "banco_horas_ativo": banco_horas_ativo,
                "ativo": ativo,
                "empresa_id": current_user.empresa_id,
            }

            try:
                if usuario_id:
                    if senha:
                        campos["senha_hash"] = generate_password_hash(senha)
                    db.usuarios.update_one(
                        {"_id": ObjectId(usuario_id), "empresa_id": current_user.empresa_id},
                        {"$set": campos},
                    )
                    registrar_auditoria(
                        entidade="usuarios",
                        acao="EDITAR_COLABORADOR",
                        detalhes=f"Cadastro de {nome} (CPF {cpf}) atualizado.",
                        usuario=current_user.doc,
                        ip=obter_ip_real(),
                    )
                    flash(f"Colaborador {nome} atualizado com sucesso.", "sucesso")
                else:
                    if len(senha) < 6:
                        flash("Defina uma senha inicial com pelo menos 6 caracteres.", "erro")
                        return redirect(url_for("admin_colaboradores"))
                    campos["senha_hash"] = generate_password_hash(senha)
                    campos["criado_em"] = now_sp()
                    db.usuarios.insert_one(campos)
                    registrar_auditoria(
                        entidade="usuarios",
                        acao="CRIAR_COLABORADOR",
                        detalhes=f"Novo colaborador {nome} (CPF {cpf}, perfil {perfil}) cadastrado.",
                        usuario=current_user.doc,
                        ip=obter_ip_real(),
                    )
                    flash(f"Colaborador {nome} cadastrado com sucesso!", "sucesso")
            except Exception as exc:
                flash(f"Erro ao salvar colaborador (verifique CPF/E-mail duplicado): {exc}", "erro")

            return redirect(url_for("admin_colaboradores"))

        empresa = db.empresas.find_one({"_id": current_user.empresa_id})
        escalas = list(db.escalas.find({}).sort("nome", 1))
        # Ordena deixando escalas CLT primeiro e PJ ao final da lista
        escalas.sort(key=lambda e: (1 if e.get("tipo") == "pj" else 0, e.get("nome", "")))
        escalas_map = {str(e["_id"]): e["nome"] for e in escalas}
        escalas_obj_map = {e["_id"]: e for e in escalas}
        escala_pj = next((e for e in escalas if e.get("tipo") == "pj"), None)

        colaboradores = list(
            db.usuarios.find({"empresa_id": current_user.empresa_id}).sort("nome", 1)
        )
        for c in colaboradores:
            esc_c = escalas_obj_map.get(c.get("escala_id"))
            isento_c, regime_c = usuario_eh_isento_ponto(c, esc_c)
            c["_isento_ponto"] = isento_c
            c["_regime_vinculo"] = regime_c
            c["_eh_pj"] = usuario_eh_pj(c, esc_c)
            c["_data_nascimento_iso"] = normalizar_data_iso(c.get("data_nascimento"))
            c["_data_inicio_iso"] = normalizar_data_iso(
                c.get("data_inicio_registro") or c.get("data_admissao")
            )

        feriados = list(
            db.feriados.find(
                {"$or": [{"empresa_id": None}, {"empresa_id": current_user.empresa_id}]}
            ).sort("data", 1)
        )

        return render_template(
            "admin_colaboradores.html",
            empresa=empresa,
            escalas=escalas,
            escalas_map=escalas_map,
            escala_pj_id=str(escala_pj["_id"]) if escala_pj else "",
            colaboradores=colaboradores,
            feriados=feriados,
        )

    @app.route("/admin/espelho")
    @admin_required
    def admin_espelho():
        db = get_db()
        agora = now_sp()
        ano = int(request.args.get("ano", agora.year))
        mes = int(request.args.get("mes", agora.month))
        incluir_isentos = request.args.get("incluir_isentos") == "1"

        escalas_obj_map = {e["_id"]: e for e in db.escalas.find({})}
        todos_usuarios = list(
            db.usuarios.find({"empresa_id": current_user.empresa_id}).sort("nome", 1)
        )

        colaboradores_clt = []
        usuarios_pj_isentos = []
        for u in todos_usuarios:
            esc_u = escalas_obj_map.get(u.get("escala_id"))
            isento_u, regime_u = usuario_eh_isento_ponto(u, esc_u)
            u["_isento_ponto"] = isento_u
            u["_regime_vinculo"] = regime_u
            if regime_u == "CLT":
                colaboradores_clt.append(u)
            elif regime_u == "PJ":
                usuarios_pj_isentos.append(u)
            elif incluir_isentos:
                # Admins só aparecem na listagem do espelho se o filtro "incluir_isentos=1" for marcado
                usuarios_pj_isentos.append(u)

        # Lista padrão do seletor: empregados CLT + prestadores PJ (identificados com [PJ]); Admins ficam ocultos por padrão (isentos de ponto)
        colaboradores = colaboradores_clt + usuarios_pj_isentos

        usuario_id_sel = request.args.get("usuario_id")
        ids_disponiveis = {str(c["_id"]) for c in colaboradores}
        if not usuario_id_sel or (
            usuario_id_sel not in ids_disponiveis
            and not db.usuarios.find_one({"_id": ObjectId(usuario_id_sel), "empresa_id": current_user.empresa_id})
        ):
            if colaboradores_clt:
                usuario_id_sel = str(colaboradores_clt[0]["_id"])
            elif colaboradores:
                usuario_id_sel = str(colaboradores[0]["_id"])
            else:
                usuario_id_sel = None

        espelho = (
            apurar_espelho_mensal(usuario_id_sel, ano, mes)
            if usuario_id_sel
            else None
        )

        return render_template(
            "admin_espelho.html",
            colaboradores=colaboradores,
            incluir_isentos=incluir_isentos,
            usuario_id_sel=usuario_id_sel,
            ano_sel=ano,
            mes_sel=mes,
            espelho=espelho,
            tipos_marcacao=TIPOS_MARCACAO,
        )

    @app.route("/admin/exportar/espelho-pdf")
    @admin_required
    def admin_exportar_espelho_pdf():
        agora = now_sp()
        usuario_id = request.args.get("usuario_id", current_user.id)
        ano = int(request.args.get("ano", agora.year))
        mes = int(request.args.get("mes", agora.month))

        espelho = apurar_espelho_mensal(usuario_id, ano, mes)
        pdf_bytes = gerar_pdf_espelho_mensal(espelho)

        registrar_auditoria(
            entidade="exportacao",
            acao="EXPORTAR_ESPELHO_PDF",
            detalhes=f"Exportação PDF Espelho {espelho['competencia']} de {espelho['usuario']['nome']}.",
            usuario=current_user.doc,
            ip=obter_ip_real(),
        )
        nome = f"espelho_{espelho['competencia']}_{espelho['usuario']['cpf']}.pdf"
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{nome}"'},
        )

    @app.route("/admin/exportar/afd")
    @admin_required
    def admin_exportar_afd():
        agora = now_sp()
        ano = int(request.args.get("ano", agora.year))
        mes = int(request.args.get("mes", agora.month))
        todos = request.args.get("todos") == "1"
        usuario_id_str = request.args.get("usuario_id")

        ult_dia = calendar.monthrange(ano, mes)[1]
        dt_ini = request.args.get("data_inicio") or f"{ano:04d}-{mes:02d}-01"
        dt_fim = request.args.get("data_fim") or f"{ano:04d}-{mes:02d}-{ult_dia:02d}"

        uid = (
            ObjectId(usuario_id_str)
            if (usuario_id_str and not todos)
            else None
        )
        apenas_clt = request.args.get("incluir_nao_clt") != "1"
        conteudo_afd = exportar_afd_portaria671(
            empresa_id=current_user.empresa_id,
            data_inicio=dt_ini,
            data_fim=dt_fim,
            usuario_id=uid,
            apenas_clt=apenas_clt,
        )

        registrar_auditoria(
            entidade="exportacao",
            acao="EXPORTAR_AFD_PORTARIA_671",
            detalhes=f"Exportação AFD REP-P período {dt_ini} a {dt_fim}.",
            usuario=current_user.doc,
            ip=obter_ip_real(),
        )
        nome = f"AFD_REPP_671_{dt_ini}_a_{dt_fim}.txt"
        return Response(
            conteudo_afd.encode("utf-8"),
            mimetype="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{nome}"'},
        )

    @app.route("/admin/exportar/aej")
    @admin_required
    def admin_exportar_aej():
        agora = now_sp()
        ano = int(request.args.get("ano", agora.year))
        mes = int(request.args.get("mes", agora.month))
        todos = request.args.get("todos") == "1"
        usuario_id_str = request.args.get("usuario_id")

        uid = (
            ObjectId(usuario_id_str)
            if (usuario_id_str and not todos)
            else None
        )
        apenas_clt = request.args.get("incluir_nao_clt") != "1"
        conteudo_aej = exportar_aej_csv(
            empresa_id=current_user.empresa_id,
            ano=ano,
            mes=mes,
            usuario_id=uid,
            apenas_clt=apenas_clt,
        )

        registrar_auditoria(
            entidade="exportacao",
            acao="EXPORTAR_AEJ_PORTARIA_671",
            detalhes=f"Exportação AEJ competência {ano:04d}-{mes:02d}.",
            usuario=current_user.doc,
            ip=obter_ip_real(),
        )
        nome = f"AEJ_TRATAMENTO_{ano:04d}_{mes:02d}.csv"
        return Response(
            "\ufeff" + conteudo_aej,  # BOM UTF-8 para abertura perfeita em Excel/sistemas fiscais
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{nome}"'},
        )

    @app.route("/admin/ajustes", methods=["GET", "POST"])
    @admin_required
    def admin_ajustes():
        db = get_db()

        if request.method == "POST":
            acao = request.form.get("acao")

            # Lançamento direto de tratamento/abono pelo Admin (gera registro auditado em ajustes_ponto, sem tocar em marcacoes_ponto)
            if acao == "lancamento_direto":
                uid_alvo = ObjectId(request.form.get("usuario_id"))
                usr_alvo = db.usuarios.find_one(
                    {"_id": uid_alvo, "empresa_id": current_user.empresa_id}
                )
                if usr_alvo:
                    data_ref = (request.form.get("data_referencia") or "").strip()
                    categoria = (request.form.get("categoria") or "INCLUSAO_BATIDA").strip()
                    tipo_marc = (request.form.get("tipo_marcacao") or "ENTRADA").strip()
                    hora_aj = (request.form.get("hora_ajustada") or "").strip()
                    motivo = (request.form.get("motivo") or "").strip()
                    agora = now_sp()
                    db.ajustes_ponto.insert_one(
                        {
                            "empresa_id": current_user.empresa_id,
                            "usuario_id": usr_alvo["_id"],
                            "usuario_nome": usr_alvo["nome"],
                            "usuario_cpf": usr_alvo["cpf"],
                            "data_referencia": data_ref,
                            "categoria": categoria,
                            "tipo_marcacao": tipo_marc if categoria == "INCLUSAO_BATIDA" else None,
                            "hora_ajustada": hora_aj if categoria == "INCLUSAO_BATIDA" else None,
                            "minutos_abonados": None,
                            "motivo": motivo,
                            "anexo": None,
                            "status": "APROVADO",
                            "criado_em": agora,
                            "avaliado_por_id": current_user._id,
                            "avaliado_por_nome": current_user.nome,
                            "avaliado_em": agora,
                            "parecer_rh": "Tratamento lançado diretamente pelo gestor de RH (conformidade AEJ).",
                        }
                    )
                    registrar_auditoria(
                        entidade="ajustes_ponto",
                        acao="TRATAMENTO_DIRETO_RH",
                        detalhes=f"Tratamento {categoria} em {data_ref} para {usr_alvo['nome']}: {motivo}",
                        usuario=current_user.doc,
                        ip=obter_ip_real(),
                    )
                    flash("Tratamento/ajuste registrado e auditado com sucesso.", "sucesso")
                return redirect(request.referrer or url_for("admin_ajustes"))

            # Aprovação ou Rejeição de solicitação do colaborador
            ajuste_id = request.form.get("ajuste_id")
            decisao = request.form.get("decisao")  # APROVADO | REJEITADO
            parecer = (request.form.get("parecer_rh") or "").strip()

            if ajuste_id and decisao in ("APROVADO", "REJEITADO"):
                aj = db.ajustes_ponto.find_one(
                    {"_id": ObjectId(ajuste_id), "empresa_id": current_user.empresa_id}
                )
                if aj and aj["status"] == "PENDENTE":
                    agora = now_sp()
                    db.ajustes_ponto.update_one(
                        {"_id": aj["_id"]},
                        {
                            "$set": {
                                "status": decisao,
                                "avaliado_por_id": current_user._id,
                                "avaliado_por_nome": current_user.nome,
                                "avaliado_em": agora,
                                "parecer_rh": parecer or ("Aprovado pelo RH" if decisao == "APROVADO" else "Indeferido pelo RH"),
                            }
                        },
                    )
                    registrar_auditoria(
                        entidade="ajustes_ponto",
                        acao=f"AJUSTE_{decisao}",
                        detalhes=(
                            f"Solicitação de {aj['usuario_nome']} ({aj['data_referencia']} - {aj['categoria']}) "
                            f"foi marcada como {decisao}. Parecer: {parecer or '-'}"
                        ),
                        usuario=current_user.doc,
                        ip=obter_ip_real(),
                    )
                    flash(f"Solicitação de {aj['usuario_nome']} {decisao.lower()} com sucesso.", "sucesso")

            return redirect(url_for("admin_ajustes"))

        pendentes = list(
            db.ajustes_ponto.find(
                {"empresa_id": current_user.empresa_id, "status": "PENDENTE"}
            ).sort("criado_em", 1)
        )
        historico_ajustes = list(
            db.ajustes_ponto.find(
                {"empresa_id": current_user.empresa_id, "status": {"$ne": "PENDENTE"}}
            )
            .sort("avaliado_em", -1)
            .limit(40)
        )
        logs_auditoria = list(
            db.audit_logs.find({}).sort("criado_em", -1).limit(60)
        )
        integridade = verificar_integridade_cadeia(current_user.empresa_id)

        return render_template(
            "admin_ajustes.html",
            pendentes=pendentes,
            historico_ajustes=historico_ajustes,
            logs_auditoria=logs_auditoria,
            integridade=integridade,
            mapa_label_tipo=MAPA_LABEL_TIPO,
        )

    @app.route("/admin/logs-acesso")
    @admin_required
    def admin_logs_acesso():
        db = get_db()
        busca_usuario = (request.args.get("q") or "").strip()
        usuario_id_sel = (request.args.get("usuario_id") or "").strip()
        evento_sel = (request.args.get("evento") or "").strip()
        data_inicio = normalizar_data_iso(request.args.get("data_inicio"))
        data_fim = normalizar_data_iso(request.args.get("data_fim"))

        filtro: dict = {
            "$or": [
                {"empresa_id": current_user.empresa_id},
                {"empresa_id": None},
            ]
        }
        condicoes_and = [filtro]

        if usuario_id_sel:
            try:
                condicoes_and.append({"usuario_id": ObjectId(usuario_id_sel)})
            except Exception:
                pass

        if busca_usuario:
            termo_esc = re.escape(busca_usuario)
            condicoes_and.append(
                {
                    "$or": [
                        {"email": {"$regex": termo_esc, "$options": "i"}},
                        {"nome": {"$regex": termo_esc, "$options": "i"}},
                        {"cpf": {"$regex": termo_esc, "$options": "i"}},
                        {"ip": {"$regex": termo_esc, "$options": "i"}},
                    ]
                }
            )

        eventos_validos = {ev[0] for ev in EVENTOS_LOG_ACESSO}
        if evento_sel and evento_sel in eventos_validos:
            condicoes_and.append({"evento": evento_sel})

        faixa_dt: dict = {}
        if data_inicio:
            dt_ini = datetime.combine(
                datetime.strptime(data_inicio, "%Y-%m-%d").date(),
                time(0, 0, 0),
                tzinfo=Config.TZ,
            )
            faixa_dt["$gte"] = dt_ini
        if data_fim:
            dt_fim = datetime.combine(
                datetime.strptime(data_fim, "%Y-%m-%d").date(),
                time(23, 59, 59, 999999),
                tzinfo=Config.TZ,
            )
            faixa_dt["$lte"] = dt_fim
        if faixa_dt:
            condicoes_and.append({"data_hora": faixa_dt})

        query_final = (
            condicoes_and[0] if len(condicoes_and) == 1 else {"$and": condicoes_and}
        )

        total_filtrado = db.logs_acesso.count_documents(query_final)
        logs_raw = list(
            db.logs_acesso.find(query_final).sort("data_hora", -1).limit(300)
        )
        for lg in logs_raw:
            dt_lg = lg.get("data_hora")
            if isinstance(dt_lg, datetime):
                lg["_data_hora_fmt"] = dt_lg.astimezone(Config.TZ).strftime(
                    "%d/%m/%Y %H:%M:%S"
                )
            else:
                lg["_data_hora_fmt"] = lg.get("data_hora_br") or "-"
            lg["_evento_label"] = MAPA_LABEL_EVENTO_ACESSO.get(
                lg.get("evento", ""), lg.get("evento", "-")
            )

        usuarios_lista = list(
            db.usuarios.find({"empresa_id": current_user.empresa_id}).sort("nome", 1)
        )

        return render_template(
            "admin_logs_acesso.html",
            logs=logs_raw,
            total_filtrado=total_filtrado,
            usuarios_lista=usuarios_lista,
            eventos_opcoes=EVENTOS_LOG_ACESSO,
            busca_usuario=busca_usuario,
            usuario_id_sel=usuario_id_sel,
            evento_sel=evento_sel,
            data_inicio=data_inicio,
            data_fim=data_fim,
        )

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG)
