# Oracle Sniper (grátis)

Caçador de vaga Always Free da Oracle em São Paulo. Roda no GitHub Actions
(agendado a cada 10 minutos; na prática o GitHub roda a cada 30 a 45) e, em
cada execução, faz até 6 tentativas de criação com 90 segundos entre elas, sem
custo e sem upgrade de conta.

## O que cada execução faz

1. Confere em todos os compartimentos se já existe uma VM A1 que não esteja
   terminada. Se existir, não cria nada.
2. Tenta criar direto, sem depender do relatório de capacidade e sem fixar
   fault domain: VM.Standard.A1.Flex, Ubuntu 24.04 ARM, 100 GB de disco, IP
   público, na `subnet-publica` da `vcn-principal`. Alterna 2 OCPU/12 GB e
   1 OCPU/6 GB a cada tentativa, começando por 2 OCPU/12 GB. Nunca passa de 2 OCPU/12 GB nem de 200 GB.
3. Só "sem vaga" leva à próxima tentativa, depois de 90 segundos, e o inventário
   é refeito antes de cada uma. Um 429, um erro ou uma instância criada encerra
   a execução na hora. As retentativas automáticas do SDK estão desligadas.
4. Quando cria (ou acha uma já criada), espera ficar RUNNING, abre uma issue
   com o IP público e desliga o próprio agendamento.

## Segredos (Settings > Secrets and variables > Actions)

`OCI_USER`, `OCI_FINGERPRINT`, `OCI_TENANCY`, `OCI_KEY_CONTENT`.

## Render

O `app.py` ainda tem um modo web (`render.yaml`) com a mesma lógica. Não deixe
o Render e o GitHub Actions caçando ao mesmo tempo.

## Atenção

O GitHub desliga agendamentos de repositório público depois de 60 dias sem
commit. Se o caçador ainda estiver rodando perto disso, faça um commit qualquer.
