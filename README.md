# Sistema de tickets — versão LOCAL / SQLite

Esta projeto é independente e utiliza SQLite, sem servidor de banco e sem configuração de PostgreSQL.
Suporte com SLA em horas úteis, tarefas (avulsas e semanais), dashboard, ajuda, usuários e importação XLSX.

## SLA e tarefas semanais

- Chamados de Suporte recebem prazo de **primeira resposta** e de **resolução** conforme a prioridade.
  Metas iniciais: Crítica 1 h / 4 h · Alta 4 h / 1 dia útil · Média 1 dia / 3 dias · Baixa 2 dias / 5 dias.
  Ajuste em /admin/ › Políticas de SLA. Feriados em /admin/ › Feriados.
- Expediente: seg–sáb, 8h–21h (`SLA_BUSINESS_DAYS`, `SLA_DAY_START`, `SLA_DAY_END` em config/settings.py).
- "Aguardando Resposta" pausa o relógio de resolução; a resposta do solicitante o retoma.
- Tarefas marcadas como "Repetir toda segunda-feira" geram um ticket novo por semana (prazo: sábado, 21h). A ocorrência anterior não concluída é fechada como "não realizada".
- A verificação de SLA e a geração semanal rodam sozinhas enquanto o sistema é usado (no máximo a cada 5 min).
  Opcional, para rodar também sem ninguém usando: agende `python manage.py processar_sla` no Agendador de
  Tarefas do Windows (ex.: a cada 15 min). O comando pode rodar várias vezes sem duplicar nada.
- Avisos são notificações internas (não há servidor de e-mail).

## Iniciar no Windows (CMD)

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py preparar_sistema
python manage.py createsuperuser
python manage.py runserver
```

Abra http://127.0.0.1:8000/. O banco é db.sqlite3.
Com Conda, substitua os três primeiros comandos por:

```bat
conda env create -f environment.yml
conda activate tickets-django
```

Linux/macOS: python3.12 -m venv .venv; ative com source .venv/bin/activate.
Testes: python manage.py test. Reabra o terminal ativando o ambiente antes de iniciar.
Contas adicionais são cadastradas em /admin/. O grupo Tecnicos dá acesso aos chamados de todos.
O catálogo inicial é criado por preparar_sistema; confira as máquinas em /admin/.
Importação: veja IMPORTACAO.md. Não há contas, senhas ou dados reais no pacote.

## Atualizar a versão anterior

Pare o servidor e faça backup. Preserve db.sqlite3 e .local-secret.
Desative qualquer agendamento antigo de processar_recorrencias e exclua seu arquivo Python antigo
se copiar código sobre uma instalação existente. Execute python manage.py migrate.
A migração 0005 remove agendamentos, preservando os tickets já criados.
As migrações 0009 e 0010 adicionam o SLA. Tickets que já estavam abertos começam a contar o SLA a partir do
momento da migração; tickets concluídos ficam sem SLA. Rode também `python manage.py preparar_sistema`.
Os dados locais não são enviados automaticamente para a versão online.
