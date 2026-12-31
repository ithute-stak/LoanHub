"""Validate the resolved inert Compose model; never start or fetch an image."""
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
from uuid import UUID

COMMAND = [
    "python", "-m", "uvicorn", "loanhub.customer_bootstrap:create_admitted_combined_app",
    "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers",
    "--workers", "1", "--lifespan", "on",
]
TARGETS = {"/run/secrets/batlokoa-customer", "/run/secrets/batlokoa-staff"}
SERVICES = {"company", "borrower", "gateway"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate(model):
    require(model.get("name") == "batlokoa-independent-review", "Unexpected project")
    require(set(model) == {"name", "services", "networks"}, "Unexpected top-level configuration")
    services = model["services"]
    require(set(services) == SERVICES, "Unexpected services")
    nets = model["networks"]
    require(set(nets) == {"isolated"}, "Only isolated network allowed")
    net = nets["isolated"]
    # Compose versions differ in whether they materialize harmless defaults
    # (notably enable_ipv4). Explicitly check their values, not just their keys.
    # Nothing may set driver options, external/attachable networking, custom
    # address pools or a reused network name.
    network_keys = {"name", "internal", "driver", "external", "attachable",
                    "enable_ipv4", "enable_ipv6", "driver_opts", "ipam", "labels"}
    ipam = net.get("ipam") or {}
    require(set(net) <= network_keys and net.get("internal") is True and
            net.get("external") in (None, False) and net.get("attachable") in (None, False) and
            net.get("name", "batlokoa-independent-review_isolated") ==
            "batlokoa-independent-review_isolated" and
            net.get("driver") in (None, "", "bridge") and
            net.get("enable_ipv4") in (None, True) and net.get("enable_ipv6") in (None, False) and
            not net.get("driver_opts") and not net.get("labels") and
            set(ipam) <= {"driver", "options", "config"} and
            ipam.get("driver") in (None, "", "default") and
            not ipam.get("options") and not ipam.get("config"),
            "No egress, external, customized or reused networking allowed")
    # Compose materializes omitted image command/entrypoint as null.
    # A null value retains the image contract; a non-null override is denied
    # except for the exact explicit gateway command below.
    common = {"image", "profiles", "pull_policy", "networks", "entrypoint", "command"}
    gateway_keys = {"user", "read_only", "cap_drop", "security_opt", "environment", "volumes"}
    images = set()
    for name, svc in services.items():
        require(set(svc) <= common | (gateway_keys if name == "gateway" else set()),
                "Unexpected service option")
        require(svc.get("entrypoint") is None and (name == "gateway" or svc.get("command") is None),
                "Unexpected image command or entrypoint override")
        require(svc.get("profiles") == ["independent-review"], "Every service must be opt-in")
        require(svc.get("pull_policy") == "never", "No automatic pull")
        require(bool(re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", svc.get("image", ""))),
                "Exact image digest required")
        images.add(svc["image"])
        require(svc.get("networks") in (["isolated"], {"isolated": None}, {"isolated": {}}),
                "Only isolated network allowed")
    require(len(images) == 3, "Independent images required")
    gateway = services["gateway"]
    require(gateway.get("command") == COMMAND, "Unexpected opt-in gateway command")
    require(gateway.get("user") == "10001:10001" and gateway.get("read_only") is True and
            gateway.get("cap_drop") == ["ALL"] and
            gateway.get("security_opt") in (["no-new-privileges:true"], ["no-new-privileges=true"]),
            "Missing gateway hardening")
    env = gateway.get("environment", {})
    require(set(env) == {"LOANHUB_BATLOKOA_COMPANY_ID"}, "Unexpected gateway environment")
    tenant = env["LOANHUB_BATLOKOA_COMPANY_ID"]
    require(isinstance(tenant, str) and str(UUID(tenant)) == tenant and UUID(tenant).int != 0,
            "Explicit canonical tenant UUID required")
    mounts = gateway.get("volumes", [])
    require(len(mounts) == 2 and {m.get("target") for m in mounts} == TARGETS,
            "Distinct private mount targets required")
    roots = []
    for mount in mounts:
        # Compose may omit a false optional field from normalized JSON.
        # Long syntax defaults to no create_host_path; never accept true.
        require(set(mount) <= {"type", "source", "target", "read_only", "bind"} and
                mount.get("type") == "bind" and mount.get("read_only") is True and
                mount.get("bind", {}) in ({}, {"create_host_path": False}),
                "Only explicit existing read-only binds")
        source = Path(mount["source"])
        require(source.is_absolute() and source != Path("/") and ".." not in source.parts,
                "Absolute non-root mount required")
        roots.append(source.resolve())
    require(roots[0] != roots[1] and not roots[0].is_relative_to(roots[1]) and
            not roots[1].is_relative_to(roots[0]), "Overlapping credential mounts")


def rejection_cases(model):
    """Prove the validator rejects plausible unsafe changes to the resolved model."""
    cases = [
        (("services", "company", "profiles"), []),
        (("services", "borrower", "image"), "latest"),
        (("services", "borrower", "command"), ["sh"]),
        (("services", "gateway", "entrypoint"), ["sh"]),
        (("services", "gateway", "command"), ["python", "-m", "uvicorn", "loanhub.gateway:create_app"]),
        (("services", "gateway", "command"), COMMAND[:-1] + ["off"]),
        (("services", "gateway", "read_only"), False),
        (("services", "gateway", "user"), "0:0"),
        (("services", "gateway", "cap_drop"), []),
        (("services", "gateway", "ports"), ["8000:8000"]),
        (("services", "gateway", "privileged"), True),
        (("services", "gateway", "environment", "DATABASE_URL"), "synthetic"),
        (("services", "gateway", "volumes", 0, "read_only"), False),
        (("services", "gateway", "volumes", 0, "bind", "create_host_path"), True),
        (("services", "gateway", "volumes", 0, "source"), model["services"]["gateway"]["volumes"][1]["source"]),
        (("networks", "isolated", "internal"), False),
        (("networks", "isolated", "external"), True),
        (("networks", "isolated", "attachable"), True),
        (("networks", "isolated", "enable_ipv6"), True),
        (("networks", "isolated", "driver_opts"), {"com.docker.network.bridge.host_binding_ipv4": "0.0.0.0"}),
        (("networks", "isolated", "ipam"), {"config": [{"subnet": "10.10.0.0/16"}]}),
        (("networks", "isolated", "name"), "shared-network"),
    ]
    for path, value in cases:
        changed = deepcopy(model)
        node = changed
        for part in path[:-1]:
            node = node[part] if isinstance(part, int) else node.setdefault(part, {})
        node[path[-1]] = value
        try:
            validate(changed)
        except ValueError:
            continue
        raise AssertionError(f"Unsafe configuration accepted: {path}")
    return len(cases)


if __name__ == "__main__":
    model = json.load(sys.stdin)
    try:
        validate(model)
    except ValueError:
        # Diagnostic shape only, never values (including bind sources,
        # environment, tenant or image references).
        print("Resolved model keys:", sorted(model), file=sys.stderr)
        for name, service in model.get("services", {}).items():
            print("Service keys:", name, sorted(service), file=sys.stderr)
            for mount in service.get("volumes", []):
                print("Mount keys:", sorted(mount), "bind keys:",
                      sorted(mount.get("bind") or {}), file=sys.stderr)
        for name, net in model.get("networks", {}).items():
            print("Network keys:", name, sorted(net), file=sys.stderr)
        raise
    print(f"Inert independent Compose model verified; {rejection_cases(model)} unsafe mutations rejected")
