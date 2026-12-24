# Decisões técnicas

## 1. Django, migrações e origem

O bot usa Django 5.2 LTS pelo ORM, pelas migrações e pelas transações que organizam a
conversa e as reservas no PostgreSQL 17. As views são do próprio Django e dispensam
DRF. O sistema não tem usuário humano, por isso não precisa de admin, sessão nem
login. No Resume Job Matcher usei FastAPI com Pydantic, porque o centro é validar a
entrada e a saída de uma API. Aqui usei Django porque o centro é o estado no banco,
com ORM, migrações e transações.

`makemigrations` gera arquivos versionados a partir de mudanças nos modelos. Esses
arquivos registram operações e dependências do esquema. `migrate` aplica as que faltam
e registra o histórico no banco. O Compose aplica as migrações antes da carga de
exemplo e do Gunicorn. Alterar um modelo exige revisar e versionar a migração
correspondente. `make check` detecta mudanças de modelo que ficaram sem migração.

Do projeto próprio `resume-job-matcher` foram adaptados o script de checagem, Makefile,
Dockerfile, .dockerignore, Compose (banco e aplicação web), CI, .gitignore, .python-version,
LICENSE e a configuração das ferramentas. O código Django, a integração Celery, os serviços
Redis e worker, o simulador e os testes foram escritos para esta demo. A stack usa Python
3.12, Celery 5.7, Redis 8 e psycopg 3. O uv trava as dependências. As imagens da aplicação
e do simulador usam um usuário sem privilégios de root.

## 2. Webhook assinado, resposta rápida e privacidade

O POST calcula o HMAC-SHA256 com o segredo do app sobre os bytes recebidos e compara
o resultado com o digest do cabeçalho `X-Hub-Signature-256` em tempo constante.
Gerar o JSON de novo poderia mudar espaços ou escapes. A comparação evita revelar
pelo tempo quanto do digest coincidiu. Assinatura ausente, inválida ou malformada
recebe 403 antes de ler o JSON. O limite é de 3 MiB. Um tamanho declarado acima
do limite recebe 413 antes da leitura. Em uma requisição chunked, a leitura é
limitada a 3 MiB mais um byte.

O GET compara o token de verificação em tempo constante. Com modo `subscribe`, token
válido e desafio presente, devolve o desafio em texto puro.

O POST confirma com 200 após o commit, sem esperar conversa, reserva ou envio. Isso
encurta a requisição e reduz reentregas por demora. Se o banco falhar durante a
gravação, responde 503 e o provedor pode reenviar. Um evento assinado sem conteúdo
aproveitável recebe 200 e gera código e contagem no log. Isso evita repetir eventos
que o bot não consegue usar, como uma mensagem sem telefone. Uma entrada inválida
é descartada sem derrubar as outras do lote.

A restrição única de `message_id` e `ON CONFLICT DO NOTHING` ignoram reentregas sem
consulta prévia. Se a checagem fosse só uma consulta, dois POSTs simultâneos
poderiam ver a mesma ausência e tentar gravar a entrada. O lote insere contatos
e mensagens em ordem fixa para reduzir deadlocks entre lotes. O `received_at`
guarda a ordem do lote, com um microssegundo por mensagem.

O banco guarda o telefone do contato, o ID da mensagem, o tipo, a seleção e os
dados de processamento. O nome de perfil, o texto recebido e o corpo bruto ficam
fora do banco. Os logs da aplicação omitem telefone, texto e assinatura. Também
omitem o ID externo da mensagem, que pode conter o telefone codificado, e o texto
dos erros do banco, que pode citar a linha recusada.

Por padrão, o PostgreSQL registra detalhes da linha e do comando recusados.
O Compose reduz os detalhes e restringe o log dos comandos ao nível `panic`.
Fora do Compose, quem opera o banco precisa ajustar esses logs. O token de
verificação chega na URL. Por isso, o `runserver` e o Gunicorn da demo não
registram acessos. Um proxy na frente precisa omitir a query string. Não há
exclusão automática de contatos, reservas ou históricos.

## 3. PostgreSQL como fonte de verdade e varredura

Celery executa as tarefas em segundo plano, para o webhook responder sem esperar
a conversa. Redis só transporta IDs em JSON, sem backend de resultados. O que
precisa ser feito está no PostgreSQL. Perder as tarefas do Redis atrasa a resposta,
mas a mensagem gravada continua no PostgreSQL.

O webhook publica depois do commit para a tarefa encontrar a linha já gravada.
Ele espera a publicação por no máximo um segundo. Esse prazo fica fora do cliente
do Redis, porque os tempos limite de socket não cobrem a resolução do nome e valem
para cada endereço tentado. A publicação tenta abrir a conexão uma vez. Além de
desativar `task_publish_retry`, é preciso passar `max_retries=0`, porque o Kombu
repete a abertura por conta própria. O worker continua reconectando. Se a publicação
falhar, o webhook responde 200 e a entrada espera a varredura.

Se a publicação passar do prazo, continua em uma thread. Não há teto para essas
threads. Na configuração da demo, o Gunicorn atende uma requisição por vez.
O socket tem prazos de conexão e de operação. A resolução do nome depende
do prazo do sistema.

O worker trava o contato com `FOR NO KEY UPDATE`. Tarefas do mesmo contato esperam
a vez e contatos diferentes podem andar em paralelo. O `FOR UPDATE` comum bloquearia
o webhook, que insere mensagens ligadas a esse contato. A tarefa pega a entrada
pendente mais antiga. Conversa, reserva, resposta e status `processed` entram na
mesma transação. A chave única `reply:<id da entrada>` limita a uma resposta gravada
por entrada. Publicar de novo é seguro porque a tarefa só pega o que ainda está
pendente. Se dois POSTs terminarem fora de ordem, vale a ordem das mensagens
já gravadas.

Em um erro, o savepoint desfaz os efeitos e mantém a trava. Assim, a tentativa
é contada antes que outra tarefa pegue a mensagem. As chaves estrangeiras são
conferidas dentro do savepoint, porque uma recusa no commit desfaria também a
contagem. Depois do erro, a tarefa para. Assim, as mensagens seguintes não passam
à frente. Na quinta falha contada, a entrada vira `failed` e libera a próxima.
Falta de recursos do PostgreSQL ou perda da sessão não soma tentativa. Deadlock
e `statement_timeout` no processamento contam quando a sessão permite gravar
a tentativa. Se a mensagem derrubar o processo do worker, a tentativa pode ficar
sem registro. Ao registrar uma falha contada, o log traz só ID interno, código,
número da tentativa e tipo da exceção. A exceção não chega ao Celery, que
registraria o texto dela.

A cada 10 segundos, o Celery beat pede uma varredura. Ela reenfileira entradas
pendentes há mais de 30 segundos e saídas pendentes cujo prazo chegou. Também
marca como `uncertain` os envios com lease vencido (decisão 6). Isso cobre
publicação perdida, worker morto e erro de processamento. Se o banco ficar
fora do ar, a varredura recupera as pendências quando ele voltar.

O Celery não usa `retry` nem `acks_late`. Com dois mecanismos de recuperação,
o comportamento também dependeria do `visibility_timeout` do Redis. Com os
serviços disponíveis e o beat no ritmo normal, a varredura encontra uma entrada
cuja publicação se perdeu quando ela tem cerca de 30 a 40 segundos. Uma saída
pendente cujo prazo chegou espera a próxima varredura. Nos dois casos, soma-se
o tempo na fila.

Cada pedido de varredura vale por 60 segundos. O worker descarta os vencidos sem
executar. Assim, depois de uma parada longa, só os recentes consultam o banco.
Se o prazo fosse igual ao intervalo, uma fila com atraso constante acima de
10 segundos faria o worker descartar todas as varreduras.

## 4. Conversa com lógica separada da infraestrutura

A função de decisão recebe estado, evento, opções, hora e um gerador de token.
Ela devolve estado, resposta e eventual ação de reserva. O worker consulta o banco
e tenta reservar. Outra função monta a resposta a partir do resultado. Assim, os
testes cobrem as transições com entradas controladas.

Os IDs das opções combinam ação, token e alvo. Uma seleção só avança se corresponder
a uma opção válida no passo atual. Início e recomeço geram outro token. Texto ou
conteúdo não suportado durante uma conversa ativa recebe o passo atual com uma dica
quando ainda há opções. A conversa nova menciona a próxima reserva futura, se houver.

A conversa expira por inatividade. Cada processamento mantém o prazo em pelo menos
30 minutos à frente. O bot compara a hora de chegada da mensagem com esse prazo.
A primeira mensagem que chega com o prazo vencido recomeça a conversa. A hora de
processamento também serve de referência para listar os próximos horários. As
listas têm até dez opções.
Sem serviço ou horário disponível, o bot avisa e encerra. A Meta limita o título
de uma opção de lista a 24 caracteres. O bot abrevia nomes maiores no título e
inclui até 72 caracteres do nome na descrição. A demo não cancela nem remarca reservas.

## 5. Reserva e consulta no banco

Cada reserva ocupa um horário de 30 minutos. O banco exige que cada início caia na
grade de meia hora UTC. A combinação de recurso e início é única, assim como a
reserva por horário. A lista de horários livres pode mudar até a confirmação.
Duas confirmações podem ver o mesmo horário livre ao mesmo tempo. O savepoint
permite desfazer a tentativa que perdeu na restrição única e montar uma nova
lista com os horários disponíveis. Um horário passado também é recusado. Outros
erros do banco chegam ao processamento de falhas.

`GET /bookings` exige `X-API-Key`, comparada em tempo constante. A consulta ordena por
horário e ID. Aceita páginas de 1 a 10.000 e tamanho de 1 a 50, com 10 por padrão.
Ler as relações de horário, serviço, recurso e contato para cada reserva
separadamente causaria N+1. O ORM usa `values_list` com joins em uma consulta e
busca uma linha extra para saber se há próxima página. A resposta mostra só os
quatro últimos dígitos de um telefone válido e inclui `Cache-Control: no-store`.

Os horários são gravados em UTC. O chat e a consulta convertem para
`DISPLAY_TIME_ZONE`, por padrão `America/Sao_Paulo`. A consulta inclui o
deslocamento no ISO 8601. Assim, cada reserva identifica um instante, mesmo
quando o fuso muda de regra. O `seed_demo` cria três serviços, um recurso e
doze horários futuros. Ele confere o deslocamento de cada horário antes de
gravar. Em `Asia/Kathmandu`, que usa UTC+5:45, os horários cairiam nos minutos
15 e 45 locais. Nesse caso, a carga falha sem gravar nada.

## 6. Envio com lease e resultado incerto

Uma transação curta assume a saída pendente mais antiga do contato, grava `sending`
com um token e abre um lease de 30 segundos. O POST sai depois do commit, com até
10 segundos dentro do lease. DNS, TCP e TLS compartilham até 5 segundos desse
prazo. O cliente desativa redirecionamentos e proxies de ambiente. Para gravar
o resultado, o worker trava o contato e a saída. Se o token mudou ou o lease
venceu, o worker descarta o resultado. O relógio usado é o do PostgreSQL.

Uma resposta 2xx com ID válido vira `sent`. O cliente valida até 16 KiB do
corpo e usa mais um byte para detectar excesso. Um 429 ou uma falha de conexão
identificada antes do POST volta a `pending`. O banco agenda esperas de
10, 20, 40 e 80 segundos. Um `Retry-After` maior pode estender a espera até
cinco minutos. Na quinta tentativa repetível, fica `failed`. Os demais 4xx
também viram `failed`. Enquanto a primeira saída aguarda nova tentativa,
as seguintes do contato esperam.

Um 5xx, um timeout após iniciar o envio, uma conexão perdida no envio ou uma
resposta ilegível deixam o resultado `uncertain`. Se o worker cair depois do
envio e antes de gravar, a varredura marca `uncertain` quando o lease vence.
O provedor pode ter aceitado o POST. A integração não tem chave de idempotência
para o envio. Repetir uma saída incerta pode duplicá-la, então o bot não a
reenvia. Uma resposta pode se perder e a reserva confirmada continua valendo.

Entrada e saída usam o mesmo worker. Um provedor lento pode atrasar novas
entradas. O estado `sent` registra a aceitação indicada pela resposta HTTP.
O projeto não acompanha a entrega e descarta as notificações de status.

## 7. Simulador separado e ambiente local

O simulador usa só a biblioteca padrão, tem imagem própria e não importa o
código do bot. Valida token, campos e limites de forma independente para que
um erro compartilhado não passe nos dois lados. Cobre só os campos usados
pela demo. Fora desse recorte, recusa pedidos com 400 e registra o motivo,
sem o conteúdo. Guarda envios em memória. As rotas auxiliares de leitura
e injeção de falhas não têm autenticação. O reinício apaga o histórico do
simulador e exige reabrir o chat.

O Compose fixa a URL de envio no simulador para manter os envios da demo no
ambiente local. O cliente de terminal usa o mesmo segredo fictício do bot
para assinar o webhook. Esse cenário cobre o fluxo local e falhas simuladas.
O envio nunca foi exercitado contra a Meta real. O código não aplica a janela de
24 horas nem envia modelos de mensagem.

As portas publicadas ficam em loopback e usam HTTP sem TLS nas interfaces
web e do simulador. A consulta usa uma chave compartilhada. `/health` é
pública e informa que o processo HTTP responde. Configurações obrigatórias
como segredo, token e chave ausentes impedem a inicialização do bot. O
Compose roda em Linux. O Celery não tem suporte oficial no Windows e o pool
`prefork` não funciona ali. Por isso, o teste com worker usa `solo` no Windows
e `prefork` por padrão no Linux.
