import os
from datetime import datetime
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()


class Config:
    PORT = int(os.getenv("PORT", "8006"))
    HOST = os.getenv("HOST", "127.0.0.1")
    FLASK_ENV = os.getenv("FLASK_ENV", "production")
    DEBUG = FLASK_ENV == "development"
    SECRET_KEY = os.getenv(
        "SECRET_KEY", "dev-rep-p-secret-key-alterar-em-producao-671-2021"
    )
    APP_PUBLIC_URL = (
        os.getenv("APP_PUBLIC_URL", "").strip()
        or os.getenv("APP_BASE_URL", "").strip()
        or "https://ponto.petra.app.br"
    ).rstrip("/")

    MONGO_URI = os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017")
    MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "ponto_eletronico_db")

    TIMEZONE_NAME = os.getenv("TIMEZONE", "America/Sao_Paulo")
    TZ = ZoneInfo(TIMEZONE_NAME)

    DEFAULT_ADMIN_EMAIL = os.getenv("DEFAULT_ADMIN_EMAIL", "admin@empresa.com.br")
    DEFAULT_ADMIN_CPF = os.getenv("DEFAULT_ADMIN_CPF", "00000000000")
    DEFAULT_ADMIN_PASSWORD = os.getenv("DEFAULT_ADMIN_PASSWORD", "Admin@Ponto2026!")
    DEFAULT_EMPRESA_RAZAO = os.getenv(
        "DEFAULT_EMPRESA_RAZAO", "Empresa Modelo Tecnologia LTDA"
    )
    DEFAULT_EMPRESA_CNPJ = os.getenv("DEFAULT_EMPRESA_CNPJ", "12345678000195")

    BASE_DIR = os.path.abspath(os.path.dirname(__file__))
    UPLOAD_FOLDER = os.path.join(BASE_DIR, os.getenv("UPLOAD_FOLDER", "uploads"))
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH_MB", "10")) * 1024 * 1024

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"

    # Configurações SMTP (Purelymail) — lidas exclusivamente do .env
    MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.purelymail.com").strip()
    MAIL_PORT = int(os.getenv("MAIL_PORT", "587"))
    MAIL_USE_TLS = os.getenv("MAIL_USE_TLS", "true").strip().lower() == "true"
    MAIL_USE_SSL = os.getenv("MAIL_USE_SSL", "false").strip().lower() == "true"
    MAIL_USERNAME = os.getenv("MAIL_USERNAME", "").strip()
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = (
        os.getenv("MAIL_DEFAULT_SENDER", "").strip() or MAIL_USERNAME
    )
    MAIL_TIMEOUT_SEC = int(os.getenv("MAIL_TIMEOUT_SEC", "10"))
    PASSWORD_RESET_EXPIRATION_MIN = int(
        os.getenv("PASSWORD_RESET_EXPIRATION_MIN", "30")
    )

    # Metadados do Software REP-P (Portaria MTP nº 671/2021)
    REP_SOFTWARE_NOME = "PontoLegal REP-P Enterprise"
    REP_SOFTWARE_VERSAO = "1.0.0"
    REP_INPI_REGISTRO = "BR512026000671-0"


def now_sp() -> datetime:
    """Retorna a data/hora oficial do servidor no fuso configurado (America/Sao_Paulo)."""
    return datetime.now(Config.TZ)
