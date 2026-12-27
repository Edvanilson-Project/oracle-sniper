# Oracle Sniper (grátis)

Caçador de vaga Always Free da Oracle em São Paulo. Roda no GitHub Actions a
cada 10 minutos e faz no máximo uma tentativa de criação por execução, sem
rajada, sem custo e sem upgrade de conta.

## O que cada execução faz

1. Confere em todos os compartimentos se já existe uma VM A1 que não esteja
   terminada. Se existir, não cria nada.
2. Tenta criar direto, sem depender do relatório de capacidade e sem fixar
   fault domain: VM.Standard.A1.Flex, Ubuntu 24.04 ARM, 100 GB de disco, IP
   público, na `subnet-publica` da `vcn-principal`. Alterna 2 OCPU/12 GB e
   1 OCPU/6 GB conforme o horário. Nunca passa de 2 OCPU/12 GB nem de 200 GB.
3. Falta de capacidade ou erro 429 contam como "sem vaga": nada de repetir na
   mesma execução (as retentativas automáticas do SDK estão desligadas).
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
