# PontoLegal REP-P Enterprise (CLT & Portaria MTP nº 671/2021)

Aplicação web completa, responsiva (Mobile-First + PWA) de **Registro Eletrônico de Ponto via Programa (REP-P)** em Python 3, Flask e MongoDB 8.x, projetada para execução isolada em VM Ubuntu (`srv2079008`) com `systemd` e `Nginx`.

## Principais Recursos e Conformidade Legal
- **Imutabilidade REP-P (NSR + Blockchain Hash SHA-256):** Cada marcação gera um NSR incremental atômico por empregador e um hash SHA-256 encadeado com o registro anterior. Registros originais jamais são alterados ou excluídos.
- **Horário Oficial do Servidor (`America/Sao_Paulo`):** Relógio sincronizado com o backend; o horário do dispositivo do usuário nunca é utilizado na batida.
- **Comprovante do Trabalhador (Art. 79/80 Portaria 671):** Exibição imediata pós-batida + download de PDF oficial assinado com hash e NSR.
- **Motor CLT Completo:**
  - Escalas configuráveis (`44h Seg-Sex`, `44h c/ Sábado`, `40h`, `30h Meio Período`, `12x36 Diurno/Noturno`).
  - Tolerância estrita do **Art. 58 § 1º da CLT** (±5 min por batida, limite de 10 min diários; excedendo, computa-se a totalidade).
  - **Adicional Noturno** (22h às 05h) com hora noturna reduzida de **52m30s** (Art. 73 § 1º CLT).
  - Horas Extras 50% e 100% (domingos e feriados), Atrasos/Faltas e Banco de Horas.
  - Alertas automáticos de **Interjornada < 11h** (Art. 66 CLT) e **Intrajornada irregular** (Art. 71 CLT).
- **Tratamento de Ponto Auditável (AEJ):** Solicitação de inclusão de batida ou abono/atestado pelo colaborador e aprovação pelo RH mantendo a batida original intacta.
- **Exportações Fiscais e Trabalhistas:** Espelho Mensal em **PDF**, **AFD (TXT Portaria 671)** e **AEJ (CSV/TXT)**.

## Instalação e Deploy na VM Ubuntu (`srv2079008`)

```bash
cd /opt/ponto-eletronico
cp .env.example .env
# Edite o .env definindo SECRET_KEY forte e credenciais desejadas
nano .env

python3 -m venv venv
./venv/bin/pip install -r requirements.txt

# Permissões para execução com www-data
sudo chown -R www-data:www-data /opt/ponto-eletronico/uploads
sudo touch /var/log/ponto-eletronico-access.log /var/log/ponto-eletronico-error.log
sudo chown www-data:www-data /var/log/ponto-eletronico-*.log

# Ativar serviço systemd
sudo cp deploy/ponto-eletronico.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ponto-eletronico.service

# Configurar Nginx
sudo cp deploy/nginx-ponto-eletronico.conf /etc/nginx/sites-available/ponto-eletronico.conf
sudo ln -s /etc/nginx/sites-available/ponto-eletronico.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```
