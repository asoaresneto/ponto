import html
import logging
import smtplib
import ssl
from email.message import EmailMessage

from config import Config

logger = logging.getLogger(__name__)


def enviar_email_smtp(
    destinatario: str,
    assunto: str,
    corpo_texto: str,
    corpo_html: str | None = None,
) -> tuple[bool, str]:
    """
    Envia e-mail transacional via SMTP (Purelymail smtp.purelymail.com)
    usando smtplib + EmailMessage, com suporte a STARTTLS (587) e SSL/TLS (465),
    timeout curto de 10s e tratamento seguro de exceções com log.
    """
    if not Config.MAIL_SERVER or not Config.MAIL_USERNAME or not Config.MAIL_PASSWORD:
        msg_cfg = (
            "SMTP não configurado no .env (defina MAIL_USERNAME e MAIL_PASSWORD para envio)."
        )
        logger.warning("Envio de e-mail ignorado para %s: %s", destinatario, msg_cfg)
        return False, msg_cfg

    remetente = Config.MAIL_DEFAULT_SENDER or Config.MAIL_USERNAME

    msg = EmailMessage()
    msg["Subject"] = assunto
    msg["From"] = remetente
    msg["To"] = destinatario
    msg.set_content(corpo_texto)
    if corpo_html:
        msg.add_alternative(corpo_html, subtype="html")

    context = ssl.create_default_context()
    timeout = Config.MAIL_TIMEOUT_SEC

    try:
        usar_ssl = Config.MAIL_USE_SSL or (
            Config.MAIL_PORT == 465 and not Config.MAIL_USE_TLS
        )
        if usar_ssl:
            with smtplib.SMTP_SSL(
                Config.MAIL_SERVER,
                Config.MAIL_PORT,
                timeout=timeout,
                context=context,
            ) as smtp:
                smtp.login(Config.MAIL_USERNAME, Config.MAIL_PASSWORD)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(
                Config.MAIL_SERVER,
                Config.MAIL_PORT,
                timeout=timeout,
            ) as smtp:
                smtp.ehlo()
                if Config.MAIL_USE_TLS:
                    smtp.starttls(context=context)
                    smtp.ehlo()
                smtp.login(Config.MAIL_USERNAME, Config.MAIL_PASSWORD)
                smtp.send_message(msg)

        logger.info("E-mail '%s' enviado com sucesso para %s.", assunto, destinatario)
        return True, "ok"
    except Exception as exc:
        logger.error(
            "Falha ao enviar e-mail SMTP (%s:%s) para %s: %s",
            Config.MAIL_SERVER,
            Config.MAIL_PORT,
            destinatario,
            exc,
        )
        return False, str(exc)


def enviar_email_reset_senha(
    destinatario: str,
    nome_usuario: str,
    url_reset: str,
    minutos_validade: int = 30,
) -> tuple[bool, str]:
    """Monta e envia o e-mail HTML institucional com identidade visual e logotipo da IMCELER."""
    primeiro_nome = (nome_usuario or "Colaborador(a)").strip().split()[0]
    nome_seguro = html.escape(primeiro_nome)
    url_segura = html.escape(url_reset, quote=True)
    base_url = (Config.APP_PUBLIC_URL or "https://ponto.petra.app.br").rstrip("/")
    logo_url = html.escape(f"{base_url}/static/img/imceler-logo-positivo.png", quote=True)

    assunto = "IMCELER • Redefinição de Senha (Ponto Eletrônico REP-P)"

    corpo_texto = (
        f"Olá, {primeiro_nome}!\n\n"
        f"Recebemos uma solicitação para redefinir a sua senha de acesso ao Sistema de Ponto Eletrônico REP-P da IMCELER.\n\n"
        f"Para criar uma nova senha, acesse o link abaixo (válido por {minutos_validade} minutos):\n"
        f"{url_reset}\n\n"
        f"Se você não solicitou esta alteração, ignore este e-mail com segurança — sua senha atual permanecerá inalterada.\n\n"
        f"Atenciosamente,\n"
        f"IMCELER — Instituto Multiprofissional"
    )

    corpo_html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Redefinição de Senha • IMCELER</title>
</head>
<body style="margin:0;padding:0;background-color:#f6f8fb;font-family:'Ruda','Montserrat',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#444444;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#f6f8fb;padding:32px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;background-color:#ffffff;border-radius:16px;border:1px solid #e2e8f0;overflow:hidden;box-shadow:0 6px 20px rgba(32,26,85,0.08);">
          <tr>
            <td style="height:6px;background:linear-gradient(90deg,#201a55 0%,#222852 55%,#47c8ef 100%);"></td>
          </tr>
          <tr>
            <td style="padding:28px 32px 20px 32px;text-align:center;border-bottom:1px solid #eef2f6;">
              <img src="{logo_url}" alt="IMCELER - Instituto Multiprofissional" width="180" style="max-width:180px;height:auto;display:block;margin:0 auto 14px auto;border:0;" />
              <div style="display:inline-block;padding:5px 14px;border-radius:999px;background-color:#e6f7fd;border:1px solid #a5e6f8;color:#201a55;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:0.6px;">
                Ponto Eletrônico REP-P • Recuperação de Acesso
              </div>
            </td>
          </tr>
          <tr>
            <td style="padding:28px 32px;font-size:14px;line-height:1.65;color:#444444;">
              <p style="margin:0 0 14px 0;font-size:16px;font-weight:700;color:#201a55;">Olá, {nome_seguro}!</p>
              <p style="margin:0 0 20px 0;">
                Recebemos uma solicitação para redefinir sua senha de acesso ao <strong>Sistema de Ponto Eletrônico REP-P</strong> da <strong>IMCELER</strong>.
              </p>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin:24px 0;">
                <tr>
                  <td align="center">
                    <a href="{url_segura}" target="_blank" rel="noopener noreferrer"
                       style="display:inline-block;padding:14px 30px;background-color:#201a55;color:#ffffff;text-decoration:none;font-size:14px;font-weight:700;border-radius:12px;border-bottom:3px solid #47c8ef;">
                      Redefinir Minha Senha
                    </a>
                  </td>
                </tr>
              </table>
              <div style="background-color:#e6f7fd;border:1px solid #a5e6f8;border-radius:10px;padding:12px 16px;margin:20px 0;font-size:12px;color:#201a55;">
                <strong>Validade por segurança:</strong> este link expira automaticamente em <strong>{minutos_validade} minutos</strong> e pode ser utilizado uma única vez.
              </div>
              <p style="margin:16px 0 6px 0;font-size:12px;color:#64748b;">
                Caso o botão não funcione no seu cliente de e-mail, copie e cole o endereço abaixo no navegador:
              </p>
              <p style="margin:0 0 18px 0;word-break:break-all;font-family:monospace;font-size:11px;background-color:#f6f8fb;padding:10px 12px;border-radius:8px;border:1px solid #e2e8f0;color:#201a55;">
                {url_segura}
              </p>
              <p style="margin:0;font-size:12px;color:#64748b;">
                Se você não solicitou a redefinição de senha, nenhuma ação é necessária — sua senha atual permanece protegida.
              </p>
            </td>
          </tr>
          <tr>
            <td style="background-color:#f6f8fb;border-top:1px solid #e2e8f0;padding:16px 32px;text-align:center;font-size:11px;color:#64748b;">
              <strong>IMCELER — Instituto Multiprofissional</strong> • Mensagem automática de segurança (não responda a este e-mail).
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return enviar_email_smtp(
        destinatario=destinatario,
        assunto=assunto,
        corpo_texto=corpo_texto,
        corpo_html=corpo_html,
    )
