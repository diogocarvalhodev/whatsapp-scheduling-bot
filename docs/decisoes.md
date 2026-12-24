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

## 6. Webhook: assinatura e resposta rápida

A Meta assina cada POST com HMAC-SHA256 e o segredo do app. A assinatura é calculada sobre os
bytes recebidos, antes de ler o JSON: decodificar e gerar o JSON de novo poderia mudar espaços
ou escapes e, com eles, o resultado. A comparação leva tempo constante. Assinatura ausente,
malformada ou errada recebe 403. Um corpo que declara mais de 3 MB recebe 413 sem ser lido. Sem
tamanho declarado (`chunked`), a leitura para um byte depois do limite.

A requisição só grava as mensagens e responde 200 depois do commit. O processamento fica para
depois, porque uma resposta lenta faria a Meta reenviar o evento.

- **Repetição:** a restrição única de `message_id` ignora a mensagem repetida, sem consulta
  prévia, mesmo com dois POSTs simultâneos. Os lotes inserem contatos e mensagens em ordem fixa,
  para que um não trave o outro. A ordem de chegada dentro do lote fica em `received_at`, com um
  microssegundo por posição.
- **Falha do banco:** responde 503 sem nada gravado, e a Meta reenvia.
- **Conteúdo que não serve:** com assinatura válida, responde 200 e registra só um código e a
  quantidade. Um erro faria a Meta repetir o que nunca vai funcionar. Os ids são conferidos antes
  de gravar: um valor que o PostgreSQL recusaria é descartado sem derrubar o lote.
- **Privacidade:** o corpo e o texto não são gravados. Os logs não trazem telefone, texto,
  assinatura nem o id da mensagem, que pode conter o telefone codificado. O texto dos erros do
  banco também fica fora, pois pode citar a linha recusada.
- **Logs dos servidores:** o PostgreSQL, por padrão, registra a linha e o comando recusados. O
  Compose desliga isso com `log_error_verbosity=terse` e `log_min_error_statement=panic`. Fora
  do Compose, essa configuração cabe a quem opera o banco. O token de verificação chega na URL,
  por isso o `runserver` e o gunicorn não registram os acessos. Um proxy na frente precisa omitir
  a query string.

**Limite conhecido:** a Meta pode omitir o telefone. Essa mensagem é descartada com um código.

## 7. Conversa sem acesso à infraestrutura

A conversa decide a partir do estado, da mensagem recebida e das opções que o chamador
consulta. Para saber se a conversa expirou, o bot compara a chegada da mensagem com o prazo
vigente. Ao iniciar, renovar ou recomeçar, o novo prazo fica pelo menos 30 minutos após o
processamento. Essa é também a hora de referência para listar horários futuros. Os ids combinam
ação, token e alvo. O bot compara cada id com as opções válidas no passo atual e gera um token
ao iniciar ou recomeçar a conversa.

Quando o nome do serviço passa de 24 caracteres, a lista abrevia o título e inclui uma
descrição com até 72 caracteres do nome.
[Documentação da Meta](https://developers.facebook.com/docs/whatsapp/guides/interactive-messages?locale=pt_BR).

Confirmar devolve a ação de reservar. O chamador tenta a reserva e fornece o resultado a uma
segunda função, junto com a lista atualizada se o horário estiver ocupado ou já tiver passado.
As respostas seguem o formato da Meta e o destinatário entra no momento do envio.
