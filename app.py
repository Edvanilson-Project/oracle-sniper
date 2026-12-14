"""Caçador de vaga Always Free da Oracle, hospedado no Render.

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


def pick_shape():
    # Alterna entre o máximo gratuito e a vaga menor, conforme o horário da chamada.
    minute = datetime.now(timezone.utc).minute
    return (2, 12) if minute < 30 else (1, 6)


def check_once():
    import oci
    from oci.core import ComputeClient, VirtualNetworkClient
    from oci.core.models import (
        CapacityReportInstanceShapeConfig,
        CreateCapacityReportShapeAvailabilityDetails,
        CreateComputeCapacityReportDetails,
        CreateVnicDetails,
        InstanceSourceViaImageDetails,
        LaunchInstanceDetails,
        LaunchInstanceShapeConfigDetails,
    )
    from oci.identity import IdentityClient

    cfg = oci_config()
    tenancy = cfg["tenancy"]
    compute = ComputeClient(cfg)
    identity = IdentityClient(cfg)
    network = VirtualNetworkClient(cfg)

    # 1) Inventário: nunca duplicar.
    instances = compute.list_instances(compartment_id=tenancy).data
    active = [i for i in instances if i.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    for inst in active:
        if inst.shape == "VM.Standard.A1.Flex":
            return {"status": "ja_existe", "shape": inst.shape,
                    "ocpus": inst.shape_config.ocpus,
                    "ram_gb": inst.shape_config.memory_in_gbs,
                    "estado": inst.lifecycle_state, "nome": inst.display_name}

    ocpus, ram = pick_shape()
    ads = identity.list_availability_domains(compartment_id=tenancy).data
    if not ads:
        return {"status": "erro", "detalhe": "nenhum availability domain"}
    ad = ads[0].name

    # 2) Relatório oficial de capacidade, nos 3 fault domains de uma vez.
    availabilities = [
        CreateCapacityReportShapeAvailabilityDetails(
            instance_shape="VM.Standard.A1.Flex",
            fault_domain=f"FAULT-DOMAIN-{n}",
            instance_shape_config=CapacityReportInstanceShapeConfig(
                ocpus=float(ocpus), memory_in_gbs=float(ram)),
        )
        for n in (1, 2, 3)
    ]
    try:
        report = compute.create_compute_capacity_report(
            CreateComputeCapacityReportDetails(
                compartment_id=tenancy,
                availability_domain=ad,
                shape_availabilities=availabilities,
            )
        ).data
    except oci.exceptions.ServiceError as e:
        return {"status": "erro_capacidade", "codigo": e.status, "detalhe": e.message}

    free_fd = None
    for item in report.shape_availabilities or []:
        if item.availability_status == "AVAILABLE":
            free_fd = item.fault_domain
            break
    if not free_fd:
        return {"status": "sem_vaga", "tentou": f"{ocpus} OCPU/{ram} GB"}

    # 3) Há vaga: subnet pública + imagem Ubuntu 24.04 ARM.
    subnets = network.list_subnets(compartment_id=tenancy).data
    public = [s for s in subnets if not s.prohibit_public_ip_on_vnic]
    if not public:
        return {"status": "erro", "detalhe": "nenhuma subnet pública"}
    images = compute.list_images(
        compartment_id=tenancy,
        operating_system="Canonical Ubuntu",
        operating_system_version="24.04",
        shape="VM.Standard.A1.Flex",
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    arm = [i for i in images if "aarch64" in (i.display_name or "")]
    if not arm:
        return {"status": "erro", "detalhe": "imagem Ubuntu ARM não encontrada"}

    # 4) Uma única tentativa de criação, só Always Free.
    try:
        inst = compute.launch_instance(
            LaunchInstanceDetails(
                compartment_id=tenancy,
                availability_domain=ad,
                fault_domain=free_fd,
                display_name="arm-free-server",
                shape="VM.Standard.A1.Flex",
                shape_config=LaunchInstanceShapeConfigDetails(
                    ocpus=float(ocpus), memory_in_gbs=float(ram)),
                source_details=InstanceSourceViaImageDetails(
                    image_id=arm[0].id, boot_volume_size_in_gbs=BOOT_GB),
                create_vnic_details=CreateVnicDetails(
                    subnet_id=public[0].id, assign_public_ip=True),
                metadata={"ssh_authorized_keys": SSH_PUBLIC_KEY},
            )
        ).data
    except oci.exceptions.ServiceError as e:
        return {"status": "falha_criacao", "codigo": e.status, "detalhe": e.message,
                "tentou": f"{ocpus} OCPU/{ram} GB"}

    return {"status": "criado", "nome": inst.display_name, "shape": inst.shape,
            "ocpus": ocpus, "ram_gb": ram, "disco_gb": BOOT_GB,
            "estado": inst.lifecycle_state}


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
        print(json.dumps(check_once(), ensure_ascii=False))
    else:
        port = int(os.environ.get("PORT", "10000"))
        ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
