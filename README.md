# Oracle Sniper no Render (grátis)

Serviço web gratuito que, a cada chamada autenticada em `/check`, procura vaga
Always Free da Oracle em São Paulo e cria o servidor se houver capacidade.
Uma tentativa por chamada, sem rajada, sem custo, sem upgrade.

## Variáveis de ambiente (só no painel do Render, nunca no código)

- `OCI_USER` — OCID do usuário, do arquivo `~/.oci/config`
- `OCI_FINGERPRINT` — fingerprint, do `~/.oci/config`
- `OCI_TENANCY` — OCID da tenancy, do `~/.oci/config`
- `OCI_KEY_CONTENT` — conteúdo completo do `~/.oci/oci_api_key.pem`
- `CHECK_TOKEN` — uma senha longa inventada por você, para proteger o `/check`

## Como funciona

- `GET /` — só confirma que o serviço está no ar.
- `GET /check` com header `X-Check-Token` — confere inventário, consulta o
  relatório oficial de capacidade e, se houver vaga, cria 1 VM A1
  (alterna 2 OCPU/12 GB e 1 OCPU/6 GB conforme o horário), Ubuntu 24.04 ARM,
  disco de 100 GB, IP público e a chave SSH pública já configurada.
- O plano gratuito do Render dorme após 15 minutos sem uso; um agendamento
  externo chama o `/check` a cada 30 minutos para acordar e tentar.
