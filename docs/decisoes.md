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

As tarefas usam só JSON, levam só ids e não há backend de resultado. O que precisa ser feito
está no PostgreSQL; o Redis apenas avisa um worker. Perder o Redis atrasa a resposta, mas não
perde a mensagem.

O webhook publica depois do commit, para que a tarefa nunca procure uma linha ainda não gravada.
A publicação abre a conexão uma só vez: além de `task_publish_retry=False`, é preciso
`max_retries=0` nessa conexão, pois o Kombu repete a abertura por conta própria. O worker continua
reconectando. A requisição espera pela publicação no máximo 1 segundo. O prazo fica
fora do cliente do Redis porque os tempos limite de socket não cobrem a resolução do nome e valem
para cada endereço tentado. Se a publicação falhar, o webhook responde 200, registra um código e
deixa a mensagem para a varredura (decisão 8).

**Limite conhecido:** a publicação que passa do prazo termina sozinha em uma thread, e não há teto
para essas threads. O gunicorn da demo é síncrono e atende uma requisição por vez, e os prazos de
socket encerram a sobra em segundos. A resolução do nome depende do prazo do sistema.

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

## 8. Um só mecanismo de recuperação

A cada 10 segundos, o Celery beat pede uma varredura: contatos com mensagem pendente há mais de
30 segundos voltam para a fila. Isso cobre publicação perdida, worker morto, erro no
processamento e banco fora do ar. O Celery não usa `retry` nem `acks_late`: com dois mecanismos,
o comportamento também dependeria do `visibility_timeout` do Redis. O custo é a espera, de 30 a
40 segundos mais a fila, nos casos de falha.

Cada pedido de varredura vale por 60 segundos, então há até seis válidos ao mesmo tempo, o que não
faz mal. Os vencidos ficam na fila até um worker os descartar sem executar. Assim, depois de um
período sem worker, só os recentes consultam o banco. Com um prazo igual ao intervalo, uma fila com
mais de 10 segundos de atraso descartaria todas as varreduras.

Publicar de novo é seguro porque a tarefa recebe só o id do contato e consulta o que está
pendente. Ela trava o contato e, em uma transação por mensagem, grava conversa, reserva, resposta
e o status `processed`. Tarefas do mesmo contato esperam a vez; contatos diferentes andam em
paralelo. Uma tarefa repetida não encontra pendência e termina.

- **Trava:** `FOR NO KEY UPDATE`, com `select_for_update(no_key=True)`. O `FOR UPDATE` comum
  bloquearia o webhook, que insere mensagens com chave estrangeira para o mesmo contato.
- **Erro inesperado:** os efeitos ficam em um savepoint. No erro, só ele é desfeito, e a tentativa
  é somada na mesma transação, sem soltar a trava. Com duas transações, outra tarefa poderia
  processar a mensagem entre elas e a falha não seria contada. As chaves estrangeiras são
  conferidas dentro do savepoint; no commit, a recusa desfaria também a contagem.
- **Depois do erro:** a tarefa para, para que as mensagens seguintes não passem à frente, e a
  varredura tenta de novo. Na 5ª tentativa, a mensagem vira `failed` e a próxima do contato é
  processada.
- **Banco fora do ar:** a tentativa não é contada, pois o defeito não é da mensagem. Se a sessão
  caiu, gravar a tentativa também falha. A falta de recursos no servidor (SQLSTATE classe 53)
  mantém a sessão e é separada pelo código. Deadlock e `statement_timeout` contam.
- **Logs:** só id interno, código e tipo da exceção. A exceção não chega ao Celery, que
  registraria o texto dela.

**Limites conhecidos:** uma mensagem que derrube o processo do worker não soma tentativa. Se dois
POSTs do mesmo contato terminarem fora de ordem, vale a ordem das mensagens já gravadas.

## 9. Por que o envio não promete exatamente uma vez

O worker grava `sending`, o token da tentativa e um lease de 30 segundos numa transação curta.
Depois do commit, faz o POST com prazo total de até 10 segundos, limitado pelo tempo restante
do lease, e desativa redirects e proxies do ambiente. DNS, TCP e TLS compartilham até 5 segundos
dentro desse prazo. No início do envio dos cabeçalhos, o cliente passa a usar o prazo total já
definido. Ao aplicar o resultado, o worker trava o contato e a saída e consulta o relógio do
Postgres.
Se o token mudou ou o lease venceu, descarta o resultado. Uma saída pendente bloqueia as
seguintes do mesmo contato até a próxima tentativa. `sent`, `failed` e `uncertain` liberam a fila.

O serviço remoto pode aceitar o POST e a conexão cair antes de o worker receber o id. O worker
também pode morrer antes de gravá-lo. Sem uma chave de idempotência documentada para esse envio,
repetir nesses casos pode duplicar a resposta. A varredura marca leases vencidos como `uncertain`.
O custo aceito é perder uma resposta em alguns casos. A reserva já confirmada continua valendo.

O banco agenda nova tentativa após 429 ou falha antes de iniciar o POST, inclusive se o prazo
de conexão esgotar. Depois de iniciar o envio, um timeout deixa a saída `uncertain`. As quatro
esperas são de 10, 20, 40 e 80 segundos. Um `Retry-After` maior estende a espera até cinco
minutos.
Após a quinta tentativa a saída fica `failed`. A primeira tentativa usa o relógio do Postgres,
o mesmo da varredura de saídas pendentes. Os erros do provedor viram códigos fixos. Para
respostas 2xx, o cliente aceita até 16 KiB e usa mais um byte para detectar excesso.

### Limites conhecidos

Entrada e saída compartilham os slots do worker. Um provedor lento pode atrasar o processamento
de novas mensagens.

## 10. Simulador separado da aplicação

O simulador da Meta usa só a biblioteca padrão, tem imagem própria e não importa nada de `bot/`.
Ele confere o token, os campos e os limites a partir da documentação: se reaproveitasse o código
do bot, um erro de contrato passaria nos dois lados. Um pedido fora do contrato recebe 400 e o
motivo vai para o log, sem o conteúdo. Ele aceita só os
campos que este bot usa, então recusa outros que a Meta aceita. As rotas `/_sim/...`, que programam falhas e mostram as
mensagens, não têm autenticação; o Compose as publica só em loopback. No Compose, o endereço de
envio é fixo no simulador, para o ambiente local nunca alcançar o provedor real.
