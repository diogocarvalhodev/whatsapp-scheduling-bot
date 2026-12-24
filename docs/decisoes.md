# Decisões técnicas

## 1. Django, migrações e origem

O bot usa Django 5.2 LTS pelo ORM, pelas migrações e pelas transações que organizam a
conversa e as reservas no PostgreSQL 17. As views são do próprio Django. A demo não
precisa de DRF, admin, sessão nem login. No Resume Job Matcher, FastAPI e Pydantic
se encaixam no contrato de uma API de análise. Aqui, o centro do projeto é o estado
persistente que o webhook e as tarefas compartilham.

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
Gerar o JSON de novo poderia mudar espaços ou escapes. A comparação evita revelar pelo tempo quanto do
digest coincidiu. Assinatura ausente, inválida ou malformada recebe 403 antes de ler o
JSON. O limite é de 3 MiB. Um tamanho declarado acima do limite recebe 413 antes da
leitura. Em uma requisição chunked, a leitura é limitada a 3 MiB mais um byte.

O GET compara o token de verificação em tempo constante. Com modo `subscribe`, token
válido e desafio presente, devolve o desafio em texto puro.

O POST confirma com 200 após o commit, sem esperar conversa, reserva ou envio. Isso
encurta a requisição e reduz reentregas por demora. Se o banco falhar durante a
gravação, responde 503 e o provedor pode reenviar. Um evento assinado sem conteúdo
aproveitável recebe 200 e gera código e contagem no log. Isso evita repetir eventos
que o bot não consegue usar, como uma mensagem sem telefone. Uma entrada inválida
é descartada sem derrubar as outras do lote.

A restrição única de `message_id` e `ON CONFLICT DO NOTHING` ignoram reentregas, inclusive
simultâneas. O lote insere contatos e mensagens em ordem fixa para reduzir deadlocks
entre lotes. Para processamento, `received_at` mantém a posição original com um
microssegundo por mensagem.

O bot guarda o identificador do contato, o ID da mensagem, o tipo e a seleção, além
dos dados de processamento. O nome de perfil, o texto recebido e o corpo bruto ficam
fora do banco. Os logs operacionais evitam telefone, texto, assinatura, ID externo da
mensagem e texto das exceções. O Compose reduz detalhes dos erros do PostgreSQL e
desliga o log de comandos que falharam, salvo no nível `panic`. Fora dele, ajuste
esses logs no banco. O `runserver` e o Gunicorn da demo não registram acessos. Se
houver proxy, omita a query string do log, pois ela pode conter o token de verificação.
O projeto não tem exclusão automática de contatos, reservas ou históricos de entrada
e saída.

## 3. PostgreSQL como fonte de verdade e varredura

Celery executa as tarefas. Redis transporta IDs em JSON, sem backend de resultados.
O webhook publica após o commit e espera no máximo um segundo pela publicação. O
Kombu recebe `max_retries=0` na conexão de publicação e o Celery desativa
`task_publish_retry`. O worker pode reconectar. Se a publicação falhar, a entrada
continua no PostgreSQL e o webhook responde 200. Se exceder o prazo, a thread pode
continuar. Não há teto de threads de publicação e o prazo de resolução de DNS
depende do sistema.

O worker trava o contato com `FOR NO KEY UPDATE`. A trava serializa o processamento
do mesmo contato e permite inserir mensagens que referenciam esse contato. A
tarefa pega a entrada pendente mais antiga já gravada. Conversa, reserva, saída
e status `processed` entram na mesma transação. A chave única `reply:<id da entrada>`
limita a saída registrada a uma por entrada. Uma tarefa repetida só pega trabalho
ainda pendente. Se dois POSTs terminarem fora de ordem, o worker só pode ordenar
as mensagens que já estão no banco.

Um savepoint desfaz os efeitos de uma falha e mantém a trava para registrar a
tentativa na mesma transação. As chaves estrangeiras são verificadas no savepoint
para que a contagem sobreviva a uma recusa. A tarefa para na falha e a varredura
retoma depois. Na quinta falha contada, a entrada vira `failed` e libera a seguinte.
Falta de recursos do PostgreSQL e perda da sessão não somam tentativa. Se a
mensagem derrubar o processo do worker, a tentativa também pode ficar sem registro.

O Celery beat agenda uma varredura a cada 10 segundos. A tarefa reenfileira entradas
pendentes há mais de 30 segundos e saídas pendentes cujo prazo chegou. Também marca
envios com lease vencido como `uncertain` (decisão 6). Cada varredura expira em
60 segundos. Um worker descarta a tarefa vencida quando ela sair da fila.
Sem `retry` ou `acks_late` do Celery, a recuperação do trabalho gravado depende do
banco. O custo de perder a tarefa é esperar a próxima varredura elegível, além
do tempo de indisponibilidade ou atraso da fila.

## 4. Conversa com lógica separada da infraestrutura

A função de decisão recebe estado, evento, opções, hora e um gerador de token.
Ela devolve estado, resposta e eventual ação de reserva. O worker consulta o banco
e tenta reservar. Outra função monta a resposta a partir do resultado. Assim, os
testes cobrem as transições com entradas controladas.

Os IDs das opções combinam ação, token e alvo. Uma seleção só avança se corresponder
a uma opção válida no passo atual. Início e recomeço geram outro token. Texto ou
conteúdo não suportado durante uma conversa ativa recebe o passo atual com uma dica
quando ainda há opções. A conversa nova menciona a próxima reserva futura, se houver.

A expiração é avaliada pela hora de chegada da entrada. O novo prazo fica pelo menos
30 minutos à frente da hora de processamento. Essa hora também serve de referência para
listar os próximos horários. As listas têm até dez opções. Sem serviço ou horário
disponível, o bot avisa e encerra. Nomes de serviço acima de 24 caracteres são
abreviados no título e incluídos na descrição com até 72 caracteres. A demo não
cancela nem remarca reservas.

## 5. Reserva e consulta no banco

Cada reserva ocupa um horário de 30 minutos. O banco exige que cada início caia na
grade de meia hora UTC. A combinação de recurso e início é única, assim como a
reserva por horário. A lista de horários
livres pode mudar até a confirmação. Consultar antes da inserção não resolve a
corrida. O savepoint permite desfazer a tentativa que perdeu na restrição única e
montar uma nova lista com os horários disponíveis. Um horário passado também é
recusado. Outros erros do banco chegam ao processamento de falhas.

`GET /bookings` exige `X-API-Key`, comparada em tempo constante. A consulta ordena por
horário e ID. Aceita páginas de 1 a 10.000 e tamanho de 1 a 50, com 10 por padrão.
Ler as relações de horário, serviço, recurso e contato para cada reserva
separadamente causaria N+1. O ORM usa `values_list` com joins em uma consulta e
busca uma linha extra para saber se há próxima página. A resposta mascara o
telefone e inclui `Cache-Control: no-store`.

O banco usa UTC. O chat e a consulta convertem para `DISPLAY_TIME_ZONE`, que
por padrão é `America/Sao_Paulo`. A consulta inclui o deslocamento no ISO 8601.
`seed_demo` cria três serviços, um recurso e doze horários futuros alinhados
em UTC. Se algum deslocamento cair fora da grade de meia hora, como UTC+5:45
em `Asia/Kathmandu`, a carga falha antes de gravar.

## 6. Envio com lease e resultado incerto

Uma transação curta assume a saída pendente mais antiga do contato, grava `sending`
com um token e abre um lease de 30 segundos. O POST sai depois do commit, com até
10 segundos dentro do lease. DNS, TCP e TLS compartilham até 5 segundos desse
prazo. O cliente desativa redirecionamentos e proxies de ambiente. Para gravar
o resultado, o worker trava o contato e a saída. Um token diferente ou um
lease vencido invalida o resultado pelo relógio do PostgreSQL.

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

O Compose fixa a URL de envio no simulador. O cliente de terminal usa o
mesmo segredo fictício do bot para assinar o webhook. Esse cenário cobre o
fluxo local e falhas simuladas. O envio nunca foi exercitado contra a Meta
real. O código não aplica a janela de 24 horas nem envia modelos de mensagem.

As portas publicadas ficam em loopback e usam HTTP sem TLS nas interfaces
web e do simulador. A consulta usa uma chave compartilhada. `/health` é
pública e informa que o processo HTTP responde. Configurações obrigatórias
como segredo, token e chave ausentes impedem a inicialização do bot. O
Compose roda em Linux. O teste com worker usa `solo` no Windows e
`prefork` por padrão no Linux.
