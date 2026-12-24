# whatsapp-scheduling-bot

Agendamento por mensagens do WhatsApp, com webhook assinado, fila e reserva sem conflito.

> Em construção. Por enquanto há só o esqueleto: `GET /health`, uma tarefa de teste no worker e
> o ambiente de verificação. O webhook, a conversa, as reservas e o envio ainda não existem.

## Como testar

Requer Docker.

```sh
docker compose up --build --wait
curl http://127.0.0.1:8030/health
docker compose down
```

## Testes

Requer Docker, [uv](https://docs.astral.sh/uv/) e Make.

```sh
make check
```

Sem `DATABASE_URL` e `REDIS_URL`, o comando sobe PostgreSQL e Redis temporários e os remove ao
final. Para usar os seus, defina as duas variáveis (veja `.env.example`).

## Limites conhecidos

- Projeto de demonstração local; não há número real nem ambiente online.
- O Celery não tem suporte oficial no Windows. O teste com worker usa ali o pool `solo`; o
  Compose roda em Linux.

## Uso de IA

Desenvolvido com apoio de agentes de IA; especificação, revisão e decisões são minhas.
