# whatsapp-scheduling-bot

Agendamento por mensagens do WhatsApp, com webhook assinado, fila e reserva sem conflito.

> Em construção: o fluxo funciona de ponta a ponta contra um simulador local. O envio nunca foi
> exercitado contra a Meta real.

## Como testar

Requer Docker. Não precisa de conta na Meta nem de Python. Os comandos valem em Bash e em
PowerShell.

```sh
docker compose up --build --wait
docker compose exec simulator python -m simulator.chat
```

No terminal, escreva qualquer coisa para começar, digite o número da opção para escolher e
`/sair` para sair. Para conversar como outra pessoa, acrescente `--phone 5500000000002`.

No Git Bash (mintty), se o Docker reclamar de TTY, use
`winpty docker compose exec simulator python -m simulator.chat`. Se o simulador reiniciar, o
histórico se perde e o chat precisa ser reaberto.

Para ver as reservas, com o telefone mascarado (a chave é fictícia):

```sh
docker compose exec web python -c "from urllib.request import Request,urlopen; print(urlopen(Request('http://127.0.0.1:8000/bookings', headers={'X-API-Key': 'local-demo-bookings-key'})).read().decode())"
```

Para encerrar e apagar os dados:

```sh
docker compose down --volumes
```

## Cenário automatizado

Requer Docker, [uv](https://docs.astral.sh/uv/) e Make.

```sh
make scenario
```

Sobe o ambiente com um nome de projeto próprio, verifica o agendamento, a mensagem repetida, a
disputa pelo mesmo horário, o 429, a queda depois do envio aceito e o Redis desligado, e remove o
que subiu. Leva cerca de 2 minutos com as imagens prontas.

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
