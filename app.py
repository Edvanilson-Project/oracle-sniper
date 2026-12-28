"""Caçador de vaga Always Free da Oracle (GitHub Actions; o modo web serve ao Render).

Cada chamada autenticada a /check faz NO MÁXIMO uma tentativa de criação.
Sem loops, sem rajada: quem chama de tempos em tempos é um agendamento externo.
Segredos vêm só de variáveis de ambiente do Render; nada sensível fica no código.
"""
import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

REGION = os.environ.get("OCI_REGION", "sa-saopaulo-1")
BOOT_GB = int(os.environ.get("BOOT_GB", "100"))
SSH_PUBLIC_KEY = os.environ.get(
    "SSH_PUBLIC_KEY",
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINjae5YKxM7y0HyaWXwLdMmyj2B8EH+5DgY9UBzdCYQE",
)
CHECK_TOKEN = os.environ.get("CHECK_TOKEN", "")


def normalize_key(key):
    key = key.strip().strip('"').strip("'")
    key = key.replace("\\n", "\n")
    key = key.replace("-----BEGIN PRIVATE KEY-----", "").replace(
        "-----END PRIVATE KEY-----", ""
    )
    body = "".join(
        line.strip()
        for line in key.splitlines()
        if line.strip() and "PRIVATE KEY" not in line
    )
    body = "".join(body.split())
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    return "-----BEGIN PRIVATE KEY-----\n" + "\n".join(lines) + "\n-----END PRIVATE KEY-----\n"


def clean_value(name):
    value = os.environ[name].strip().strip('"').strip("'")
    value = value.replace("\\n", "").replace("\n", "").replace("\r", "")
    value = "".join(value.split())
    prefix = name.replace("OCI_", "").lower() + "="
    if value.lower().startswith(prefix):
        value = value[len(prefix) :]
    return value


def oci_config():
    key = normalize_key(os.environ.get("OCI_KEY_CONTENT", ""))
    return {
        "user": clean_value("OCI_USER"),
        "fingerprint": clean_value("OCI_FINGERPRINT"),
        "tenancy": clean_value("OCI_TENANCY"),
        "region": REGION,
        "key_content": key,
    }


SHAPE = "VM.Standard.A1.Flex"
# Teto do Always Free: 4 OCPU / 24 GB de A1 e 200 GB de disco no total.
# Este caçador nunca pede mais que 2 OCPU / 12 GB nem mais que 200 GB de disco.
MAX_OCPUS = 2
MAX_RAM_GB = 12
MAX_BOOT_GB = 200
MIN_BOOT_GB = 50
VCN_NAME = os.environ.get("VCN_NAME", "vcn-principal")
SUBNET_NAME = os.environ.get("SUBNET_NAME", "subnet-publica")
INSTANCE_NAME = os.environ.get("INSTANCE_NAME", "arm-free-server")
WAIT_RUNNING_SECONDS = int(os.environ.get("WAIT_RUNNING_SECONDS", "480"))
# Estados em que a instância ainda conta como existente (não pode duplicar).
GONE_STATES = ("TERMINATED", "TERMINATING")


ATTEMPTS = int(os.environ.get("ATTEMPTS", "8"))
ATTEMPT_GAP_SECONDS = int(os.environ.get("ATTEMPT_GAP_SECONDS", "60"))
# Só "sem vaga" continua tentando; qualquer outro resultado encerra a execução.
KEEP_TRYING = ("sem_vaga",)


def pick_shape(attempt=None):
    # Alterna entre o máximo gratuito e a vaga menor: por tentativa, quando
    # houver várias na mesma execução, ou conforme o horário da chamada.
    if attempt is None:
        attempt = 0 if datetime.now(timezone.utc).minute < 30 else 1
    return (2, 12) if attempt % 2 == 0 else (1, 6)


def boot_gb():
    return max(MIN_BOOT_GB, min(BOOT_GB, MAX_BOOT_GB))


def compartment_ids(identity, tenancy):
    """Raiz e todos os compartimentos ativos, para o inventário enxergar tudo."""
    ids = [tenancy]
    try:
        comps = identity.list_compartments(
            compartment_id=tenancy,
            compartment_id_in_subtree=True,
            access_level="ACCESSIBLE",
            lifecycle_state="ACTIVE",
        ).data
        ids += [c.id for c in comps]
    except Exception:  # noqa: BLE001 - sem permissão: fica só com a raiz
        pass
    return ids


def find_existing(compute, comp_ids):
    """Qualquer A1 que não esteja terminada (inclui PROVISIONING, STARTING, STOPPED)."""
    for cid in comp_ids:
        for inst in compute.list_instances(compartment_id=cid).data:
            if inst.shape == SHAPE and inst.lifecycle_state not in GONE_STATES:
                return inst
    return None


def public_ip(compute, network, inst):
    attachments = compute.list_vnic_attachments(
        compartment_id=inst.compartment_id, instance_id=inst.id
    ).data
    for att in attachments:
        if att.lifecycle_state != "ATTACHED" or not att.vnic_id:
            continue
        vnic = network.get_vnic(att.vnic_id).data
        if vnic.public_ip:
            return vnic.public_ip
    return None


def describe(compute, network, inst, status):
    ip = None
    if inst.lifecycle_state == "RUNNING":
        try:
            ip = public_ip(compute, network, inst)
        except Exception:  # noqa: BLE001 - IP é informativo, não pode derrubar
            ip = None
    return {
        "status": status,
        "nome": inst.display_name,
        "shape": inst.shape,
        "ocpus": inst.shape_config.ocpus if inst.shape_config else None,
        "ram_gb": inst.shape_config.memory_in_gbs if inst.shape_config else None,
        "estado": inst.lifecycle_state,
        "ip_publico": ip,
    }


def _norm(name):
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def find_subnet(network, comp_ids):
    """Prefere a subnet SUBNET_NAME da VCN VCN_NAME (nome sem diferença de
    maiúsculas, espaço, hífen ou sublinhado). Se não achar pelo nome e houver
    exatamente uma subnet pública na conta, usa essa. Devolve (subnet, aviso)."""
    vcns = []
    for cid in comp_ids:
        vcns += [v for v in network.list_vcns(compartment_id=cid).data
                 if v.lifecycle_state == "AVAILABLE"]
    public, seen = [], []
    for vcn in vcns:
        for scid in comp_ids:  # a subnet pode estar em outro compartimento
            for sn in network.list_subnets(compartment_id=scid, vcn_id=vcn.id).data:
                if sn.lifecycle_state != "AVAILABLE":
                    continue
                pub = not sn.prohibit_public_ip_on_vnic
                seen.append(f"{vcn.display_name}/{sn.display_name}" + ("" if pub else " (privada)"))
                if not pub:
                    continue
                public.append(sn)
                if _norm(vcn.display_name) == _norm(VCN_NAME) and _norm(sn.display_name) == _norm(SUBNET_NAME):
                    return sn, None
    if len(public) == 1:
        return public[0], f"subnet {SUBNET_NAME} não achada pelo nome; usei a única pública: {seen}"
    return None, f"subnet {SUBNET_NAME} da VCN {VCN_NAME} não encontrada; subnets vistas: {seen}"


def is_out_of_capacity(err):
    text = f"{getattr(err, 'code', '')} {getattr(err, 'message', '')}".lower()
    return "out of host capacity" in text or "out_of_host_capacity" in text or (
        "capacity" in text and getattr(err, "status", None) == 500
    )


def check_once(attempt=None):
    import oci
    from oci.core import ComputeClient, VirtualNetworkClient
    from oci.core.models import (
        CreateVnicDetails,
        InstanceSourceViaImageDetails,
        LaunchInstanceDetails,
        LaunchInstanceShapeConfigDetails,
    )
    from oci.identity import IdentityClient

    cfg = oci_config()
    tenancy = cfg["tenancy"]
    # Sem retentativas automáticas do SDK: ele repetiria a criação várias vezes
    # seguidas em erro 500/429, que é justamente a rajada que leva a bloqueio.
    no_retry = oci.retry.NoneRetryStrategy()
    compute = ComputeClient(cfg, retry_strategy=no_retry)
    identity = IdentityClient(cfg, retry_strategy=no_retry)
    network = VirtualNetworkClient(cfg, retry_strategy=no_retry)

    # 1) Inventário em todos os compartimentos: nunca duplicar.
    comp_ids = compartment_ids(identity, tenancy)
    existing = find_existing(compute, comp_ids)
    if existing:
        return describe(compute, network, existing, "ja_existe")

    ocpus, ram = pick_shape(attempt)
    ocpus, ram = min(ocpus, MAX_OCPUS), min(ram, MAX_RAM_GB)
    ads = identity.list_availability_domains(compartment_id=tenancy).data
    if not ads:
        return {"status": "erro", "detalhe": "nenhum availability domain"}
    ad = ads[0].name

    # 2) Rede fixa: subnet-publica da vcn-principal.
    subnet, aviso_rede = find_subnet(network, comp_ids)
    if not subnet:
        return {"status": "erro", "detalhe": aviso_rede}

    images = compute.list_images(
        compartment_id=tenancy,
        operating_system="Canonical Ubuntu",
        operating_system_version="24.04",
        shape=SHAPE,
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    arm = [i for i in images if "aarch64" in (i.display_name or "")]
    # Prefere a imagem completa; a "Minimal" fica só como reserva.
    arm.sort(key=lambda i: "minimal" in (i.display_name or "").lower())
    if not arm:
        return {"status": "erro", "detalhe": "imagem Ubuntu ARM não encontrada"}

    # 3) Uma única tentativa de criação, direto, sem depender do relatório de
    #    capacidade e sem fixar fault domain (a Oracle escolhe). Só Always Free.
    tentou = f"{ocpus} OCPU/{ram} GB"
    try:
        inst = compute.launch_instance(
            LaunchInstanceDetails(
                compartment_id=subnet.compartment_id,
                availability_domain=ad,
                display_name=INSTANCE_NAME,
                shape=SHAPE,
                shape_config=LaunchInstanceShapeConfigDetails(
                    ocpus=float(ocpus), memory_in_gbs=float(ram)),
                source_details=InstanceSourceViaImageDetails(
                    image_id=arm[0].id, boot_volume_size_in_gbs=boot_gb()),
                create_vnic_details=CreateVnicDetails(
                    subnet_id=subnet.id, assign_public_ip=True),
                metadata={"ssh_authorized_keys": SSH_PUBLIC_KEY},
            ),
            retry_strategy=no_retry,
        ).data
    except oci.exceptions.ServiceError as e:
        if is_out_of_capacity(e):
            r = {"status": "sem_vaga", "tentou": tentou}
            if aviso_rede:
                r["aviso_rede"] = aviso_rede
            return r
        if e.status == 429:
            return {"status": "limitado_429", "tentou": tentou,
                    "detalhe": "Oracle pediu para ir mais devagar; próxima tentativa só no próximo agendamento"}
        return {"status": "falha_criacao", "codigo": e.status, "erro": e.code,
                "detalhe": e.message, "tentou": tentou}

    # 4) Criou: espera ficar RUNNING para ler o IP público.
    try:
        inst = oci.wait_until(
            compute, compute.get_instance(inst.id), "lifecycle_state", "RUNNING",
            max_wait_seconds=WAIT_RUNNING_SECONDS, max_interval_seconds=20,
        ).data
    except Exception:  # noqa: BLE001 - criou mesmo sem chegar a RUNNING a tempo
        inst = compute.get_instance(inst.id).data
    result = describe(compute, network, inst, "criado")
    result["disco_gb"] = boot_gb()
    if aviso_rede:
        result["aviso_rede"] = aviso_rede
    return result


def run_checks(attempts=None, gap=None, sleep=None):
    """Até `attempts` tentativas espaçadas de `gap` segundos. Cada tentativa
    refaz o inventário antes de criar, então nunca duplica. Para no primeiro
    resultado que não seja "sem vaga" (criou, já existe, 429 ou erro)."""
    import time

    attempts = max(1, min(ATTEMPTS if attempts is None else attempts, 15))
    gap = max(45, ATTEMPT_GAP_SECONDS if gap is None else gap)
    sleep = sleep or time.sleep
    result = {}
    for n in range(attempts):
        if n:
            sleep(gap)
        result = check_once(attempt=n)
        result["tentativa"] = f"{n + 1}/{attempts}"
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if result.get("status") not in KEEP_TRYING:
            break
    return result


def write_github_output(result):
    """No GitHub Actions, expõe status e IP para os passos seguintes do workflow."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"status={result.get('status', '')}\n")
        fh.write(f"ip={result.get('ip_publico') or ''}\n")
        fh.write(f"estado={result.get('estado') or ''}\n")
        fh.write(f"shape={result.get('ocpus') or ''} OCPU / {result.get('ram_gb') or ''} GB\n")


class Handler(BaseHTTPRequestHandler):
    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            return self._json(200, {"ok": True, "servico": "oracle-sniper"})
        if parsed.path == "/check":
            token = self.headers.get("X-Check-Token") or parse_qs(parsed.query).get("token", [""])[0]
            if not CHECK_TOKEN or token != CHECK_TOKEN:
                return self._json(401, {"erro": "token inválido"})
            try:
                return self._json(200, check_once())
            except KeyError as e:
                return self._json(500, {"erro": f"variável de ambiente faltando: {e}"})
            except Exception as e:  # noqa: BLE001 - reportar sem derrubar o serviço
                return self._json(500, {"erro": type(e).__name__, "detalhe": str(e)[:300]})
        return self._json(404, {"erro": "não encontrado"})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "check":
        # Modo agendado (GitHub Actions): uma tentativa e imprime o resultado.
        result = run_checks()
        write_github_output(result)
    else:
        port = int(os.environ.get("PORT", "10000"))
        ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
