# Decisões técnicas

## 1. Stack e origem

Python 3.12, Django 5.2 LTS, Celery 5.7, Redis 8 e PostgreSQL 17 com psycopg 3. Django puro,
sem DRF, admin, sessões ou login: não há usuário humano no sistema. O uv trava as dependências;
ruff, mypy (com django-stubs) e pytest verificam o projeto. O Docker roda sem privilégios e o
Compose publica as portas só em loopback.

Do projeto próprio `resume-job-matcher` foram adaptados o script de checagem, Makefile,
Dockerfile, .dockerignore, Compose (banco e aplicação web), CI, .gitignore, .python-version,
LICENSE e a configuração das ferramentas. O código Django, o Celery, os serviços Redis e worker
e os testes foram escritos para este projeto.

## 2. Redis como transporte

As tarefas usam só JSON e não há backend de resultado. A publicação não tenta de novo e a
conexão tem prazo curto, para que um Redis fora do ar não segure uma requisição. A recuperação
do que não foi publicado caberá ao banco.

## 3. Windows

O Celery não tem suporte oficial no Windows e o pool padrão (`prefork`) não funciona ali. O
teste com worker real usa `solo` no Windows e `prefork` no Linux.


## 4. Reserva garantida no banco

Cada horário ocupa 30 minutos de um recurso. O PostgreSQL rejeita dois horários no mesmo
recurso com o mesmo início e duas reservas para o mesmo horário, mesmo que as confirmações
cheguem juntas. A lista de horários livres é uma fotografia e pode mudar até a confirmação.
A inserção usa um savepoint. Se outra confirmação já criou a reserva, o Django desfaz a
inserção perdedora e a transação pode continuar. Os demais erros do banco sobem para quem chamou.

A consulta `GET /bookings` exige a chave no cabeçalho `X-API-Key`. Aceita `page` de 1 a 10.000
e `page_size` de 1 a 50, com padrão de 10. Uma consulta traz os campos relacionados e uma
linha adicional indica se há outra página. Cada telefone válido sai só com os quatro últimos
dígitos e a resposta traz `Cache-Control: no-store`.

## 5. Fuso horário

Os horários são gravados em UTC, sempre em minutos 00 ou 30, sem segundos ou frações. A
consulta converte para `DISPLAY_TIME_ZONE` (padrão `America/Sao_Paulo`) e inclui o deslocamento
no horário retornado. Assim, cada reserva identifica um instante, mesmo em mudanças de fuso.

O comando `python manage.py seed_demo` cria serviços, um recurso e horários futuros de exemplo.
Ele confere o deslocamento de cada horário antes de gravar. Em fusos como `Asia/Kathmandu`,
que usa UTC+5:45, a grade UTC cai nos minutos 15 e 45 locais. Nesse caso o comando falha
sem gravar dados, pois a grade local solicitada não cabe na grade UTC.
