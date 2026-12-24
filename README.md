# WhatsApp Scheduling Bot

Demo de agendamento por mensagens, da escolha do serviço à confirmação da reserva.

Roda contra um simulador local, sem conta na Meta. O envio nunca foi exercitado
contra a Meta real.

[![CI][ci-badge]][ci]

[ci-badge]: https://github.com/diogocarvalhodev/whatsapp-scheduling-bot/actions/workflows/ci.yml/badge.svg
[ci]: https://github.com/diogocarvalhodev/whatsapp-scheduling-bot/actions/workflows/ci.yml

![Agendamento pelo terminal](docs/demo.gif)

## Como testar em 2 minutos

Na raiz do projeto, use Docker com Compose e mantenha a configuração padrão, incluindo a
porta local 8030 e a chave fictícia de consulta. A primeira construção das imagens pode levar
alguns minutos. O serviço web aplica as migrações e cria os dados de exemplo ao subir.

Os comandos de início são iguais no Bash e no PowerShell.

```sh
docker compose up --build -d --wait
docker compose exec simulator python -m simulator.chat
```

Se o Git Bash (mintty) reclamar do terminal interativo, execute
`winpty docker compose exec simulator python -m simulator.chat`.

Em um banco novo, digite as entradas depois de `você>`, esperando a resposta do bot a cada
passo. As datas e os horários abaixo são exemplos. Use as opções exibidas na sua execução.

```text
Escreva qualquer coisa para começar. Digite o número para escolher uma opção, Enter para buscar respostas e /sair para sair.
você> oi
bot> Escolha um serviço.
  1. Consultoria inicial
  2. Revisão de projeto
  3. Suporte técnico
você> 1
bot> Escolha um horário.
  1. 24/12/2026 às 14h00
  2. 24/12/2026 às 14h30
  3. 24/12/2026 às 15h00
  4. 24/12/2026 às 15h30
  5. 24/12/2026 às 16h00
  6. 24/12/2026 às 16h30
  7. 24/12/2026 às 17h00
  8. 24/12/2026 às 17h30
  9. 24/12/2026 às 18h00
  10. 24/12/2026 às 18h30
você> 3
bot> Confirma a reserva de Consultoria inicial em 24/12/2026 às 15h00?
  1. Confirmar
  2. Outro horário
  3. Recomeçar
você> 1
bot> Reserva confirmada para Consultoria inicial em 24/12/2026 às 15h00.
você> oi
bot> Sua próxima reserva é Consultoria inicial em 24/12/2026 às 15h00.

Escolha um serviço.
  1. Consultoria inicial
  2. Revisão de projeto
  3. Suporte técnico
você> /sair
```

No Bash, consulte a reserva.

```bash
curl --noproxy 127.0.0.1 -fsS -H "X-API-Key: local-demo-bookings-key" \
  http://127.0.0.1:8030/bookings
```

No PowerShell, consulte com `curl.exe`.

```powershell
curl.exe --noproxy 127.0.0.1 -fsS -H "X-API-Key: local-demo-bookings-key" `
  http://127.0.0.1:8030/bookings
```

A resposta contém a reserva em `items`, com `"phone": "***0001"`. O campo `starts_at` traz a
data e a hora em ISO 8601 com deslocamento de fuso. Para encerrar e apagar os dados locais da
demo, execute o mesmo comando no Bash ou no PowerShell.

```sh
docker compose down --volumes
```

As variáveis de ambiente estão em [`.env.example`](.env.example).

## O que ele faz

- Valida webhooks assinados e registra mensagens no PostgreSQL sem duplicar a mesma entrada.
- Processa as mensagens por contato em segundo plano com Celery e Redis.
- Oferece serviços e horários livres e confirma a reserva sem duplicar o horário.
- Consulta reservas por uma API paginada, protegida por chave e com telefone mascarado.
- Simula o provedor localmente e permite conversar pelo terminal e testar falhas de envio.

## Arquitetura

```mermaid
flowchart LR
    Chat["Terminal"] -->|"Webhook assinado"| Web["Django /webhook"]
    Web -->|"Grava entrada e faz commit"| DB[("PostgreSQL")]
    Web -->|"Publica após o commit"| Redis[("Redis")]
    Web -->|"HTTP 200 após o commit"| Chat
    Redis --> Entrada["Tarefa Celery de entrada"]
    Entrada -->|"Grava conversa, reserva e resposta em uma transação"| DB
    Entrada -->|"Publica após o commit"| Redis
    Redis --> Saida["Tarefa Celery de saída"]
    Saida <-->|"Assume a tentativa e grava o resultado"| DB
    Saida -->|"Envia HTTP fora da transação"| Simulador["Simulador local"]
    Chat -->|"Busca as respostas"| Simulador
    Beat["Celery beat"] -->|"Agenda a cada 10 s"| Redis
    Redis --> Varredura["Tarefa Celery de varredura"]
    Varredura <-->|"Lê pendências e marca envios vencidos"| DB
    Varredura -->|"Reenfileira o trabalho pendente"| Redis
```

## Decisões e trade-offs

- O webhook compara o HMAC do corpo bruto em tempo constante e confirma o recebimento
  após gravar a entrada. A conversa fica com o worker. Se a tarefa sumir, a entrada
  espera a varredura.
- Uma restrição única no PostgreSQL decide quem fica com o horário quando duas pessoas
  confirmam juntas. O horário fica livre para disputa até a confirmação.
- O envio usa um lease e um token por tentativa. Se o worker perde a confirmação do provedor,
  a resposta fica incerta e pode se perder. O bot não a reenvia e a reserva continua valendo.

Veja [docs/decisoes.md](docs/decisoes.md).

## Testes

Com Python 3.12, uv e GNU Make, rode `make check`. O comando verifica lint, formatação,
tipos, configuração do Django, migrações e a suíte pytest. Ela cobre assinatura, lotes,
duplicatas, conversa, disputa de horário, consulta, privacidade dos logs e falhas de
processamento e envio. Há teste com worker Celery real, Redis e PostgreSQL.

Defina `DATABASE_URL` e `REDIS_URL` juntas para usar serviços existentes. Use um PostgreSQL
que permita criar o banco de testes e um Redis de teste. A suíte remove as chaves que cria
para o broker isolado.
Se ambas estiverem ausentes, o comando usa o Docker Compose para subir e remover serviços
temporários.

### Cenário automatizado

Com Docker e Compose, Python 3.12, uv e GNU Make, rode `make scenario`. O script usa um
projeto Compose próprio, constrói as imagens, sobe os serviços e remove os contêineres e
volumes ao final. Em uma execução de referência no Windows, foram cerca de 86 segundos
depois do build, incluindo a subida dos serviços. O tempo de build depende da máquina.

1. Confirma uma reserva, verifica o telefone mascarado e exige HTTP 403 sem a chave.
2. Faz outra reserva pelo cliente de terminal e confere se ela aparece na API.
3. Roda a carga de exemplo novamente e confere que ainda há três serviços e um recurso.
4. Entrega o mesmo evento duas vezes, usa outra mensagem como controle e confere uma
   entrada processada e uma saída para o ID repetido.
5. Confirma o mesmo horário em paralelo com dois contatos. Uma reserva é criada e o outro
   contato recebe uma lista sem o horário ocupado.
6. Simula HTTP 429 e verifica que a tentativa seguinte envia a mesma resposta.
7. Derruba a conexão após o simulador aceitar a resposta, verifica o estado `uncertain`
   sem reenvio e confirma que a resposta seguinte ainda sai.
8. Para o Redis e verifica HTTP 200, falha de publicação e entrada pendente sem saída.
   Depois de religar o Redis, a varredura recupera a entrada e o cenário confere uma resposta.

O cenário também verifica que o simulador não registrou pedidos fora do contrato.

## Limites conhecidos

- Uma saída `uncertain` pode ter chegado ou se perdido. O bot não a reenvia. Em uma conversa
  nova, o bot menciona a próxima reserva futura, se houver.
- Se a tarefa se perder na fila, o trabalho aguarda a varredura e a disponibilidade do
  worker e do Redis. Entrada e saída compartilham o worker. Uma mensagem que derruba o
  processo pode continuar pendente sem somar tentativa.
- Depois de cinco falhas de processamento contadas, a entrada vira `failed` e fica
  sem resposta. Uma saída com 4xx diferente de 429 ou que esgota as cinco tentativas
  também vira `failed`. O bot não retoma nenhuma das duas.
- Se dois POSTs do mesmo contato terminarem fora de ordem, vale a ordem das mensagens
  já gravadas.
- O webhook limita o corpo a 3 MiB e descarta mensagens sem telefone. A publicação pode
  continuar em segundo plano depois do prazo de espera do webhook.
- A conversa aceita texto e seleção de lista ou botão. Só a seleção válida avança as
  escolhas. Há até dez opções por lista. A demo usa um recurso com horários de 30 minutos
  e não cancela nem remarca reservas. A carga de exemplo exige que o fuso de exibição
  mantenha os horários na grade de meia hora.
- A carga de exemplo cria doze horários, cerca de seis horas, na subida do serviço web.
  Para gerar horários a partir da hora atual, rode
  `docker compose exec web python manage.py seed_demo` no Bash ou no PowerShell.
- Não há janela de 24 horas, modelos de mensagem nem acompanhamento de entrega. O estado
  `sent` significa que o provedor respondeu com um identificador válido.
- A consulta usa uma única chave compartilhada. O Compose publica portas só em loopback
  e usa HTTP sem TLS. `/health` é público e as rotas auxiliares do simulador não exigem
  autenticação.
- O banco guarda o telefone dos contatos, reservas e registros de entrada e saída sem exclusão
  automática. O corpo do webhook e o texto recebido ficam fora do banco. O simulador
  guarda seu histórico em memória. Se ele reiniciar, reabra o chat.
- O simulador valida o subconjunto do contrato que a demo usa. O teste com worker no
  Windows usa o pool `solo`. Os detalhes de prazo, novas tentativas, fuso e logs estão
  em [docs/decisoes.md](docs/decisoes.md).

## Uso de IA

Desenvolvido com apoio de agentes de IA; especificação, revisão e decisões são minhas.
