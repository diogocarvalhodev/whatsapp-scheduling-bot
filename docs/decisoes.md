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
