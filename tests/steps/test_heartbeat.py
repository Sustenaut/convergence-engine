"""Steps for the engine's heartbeat metric: its variable's default, what k8s/ gives it, the
labels it writes, and that no walk is given its credential."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from integrations.calls import Response
from integrations.heartbeat import SECONDS_VARIABLE, from_environment, seconds_from
from pubrules.variables import block_problems
from pytest_bdd import parsers, scenarios, when

from convergence import main, walker

scenarios("../features/heartbeat.feature")

ROOT = Path(__file__).resolve().parents[2]
CREDENTIAL_VARIABLE = "CALL_LOG_METRIC_CREDENTIAL_FILE"


class Silent:
    """A network that never answers."""

    def send(self, request, timeout):
        return Response(None, error="no answer: made up")


def settings_file() -> dict:
    return json.loads((ROOT / "pubrules.json").read_text(encoding="utf-8"))


def manifest(name: str, kind: str) -> dict:
    documents = yaml.safe_load_all((ROOT / "k8s" / name).read_text(encoding="utf-8"))
    return next(d for d in documents if d["kind"] == kind)


def credential_text() -> str:
    return manifest("heartbeat-credential.yaml", "ConfigMap")["data"]["credential.json"]


class Pod:
    """The engine's pod, as k8s/engine.yaml gives it."""

    def __init__(self):
        self.spec = manifest("engine.yaml", "Deployment")["spec"]["template"]["spec"]
        self.container = self.spec["containers"][0]
        self.env = {e["name"]: e["value"] for e in self.container["env"]}
        self.volumes = {v["name"]: v for v in self.spec["volumes"]}

    def mounted(self, volume: str) -> list:
        found = next(m for m in self.container["volumeMounts"] if m["name"] == volume)
        return [found["mountPath"], found["readOnly"]]

    def token(self, volume: str) -> dict:
        return self.volumes[volume]["projected"]["sources"][0]["serviceAccountToken"]


def heartbeat(every: str):
    environ = {SECONDS_VARIABLE: every, CREDENTIAL_VARIABLE: Pod().env[CREDENTIAL_VARIABLE]}
    return from_environment([main.DATASET], main.SENDER, Silent(), environ, start=False,
                            read=lambda path: credential_text())


@when("I read the default of CALL_LOG_METRIC_SECONDS and what the code does without it")
def read_metric_default(ctx) -> None:
    def facts() -> dict:
        block = settings_file()["variables"]
        deploy = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        return {"declared": SECONDS_VARIABLE in block["names"],
                "default": block["defaults"].get(SECONDS_VARIABLE, "none"),
                "unset gives": seconds_from({}), "empty gives": seconds_from({SECONDS_VARIABLE: ""}),
                "deploy.yml renders it": f'"{SECONDS_VARIABLE}=$(var {SECONDS_VARIABLE})"' in deploy}
    ctx.attempt(facts)


@when("I read the default of CALL_LOG_DEADLINE_SECONDS and what the code does without it")
def read_deadline_default(ctx) -> None:
    from integrations.storage_sink import DEADLINE_VARIABLE, seconds  # noqa: PLC0415

    def facts() -> dict:
        block = settings_file()["variables"]
        deploy = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        return {"declared": DEADLINE_VARIABLE in block["names"],
                "default": block["defaults"].get(DEADLINE_VARIABLE, "none"),
                "unset gives": seconds(DEADLINE_VARIABLE, {}), "empty gives": seconds(DEADLINE_VARIABLE, {DEADLINE_VARIABLE: ""}),
                "deploy.yml renders it": f'"{DEADLINE_VARIABLE}=$(var {DEADLINE_VARIABLE})"' in deploy}
    ctx.attempt(facts)


@when("I read pubrules.json's variables block")
def read_block(ctx) -> None:
    def facts() -> dict:
        block = settings_file()["variables"]
        return {"version": block["version"], "names": block["names"], "defaulted": sorted(block["defaults"]),
                "deploy": block["deploy"], "problems": block_problems(block)}
    ctx.attempt(facts)


@when("I read the heartbeat's wiring in k8s/")
def read_wiring(ctx) -> None:
    def facts() -> dict:
        pod, credential = Pod(), json.loads(credential_text())
        need = next(n for n in settings_file()["deploy"]["needs"] if n["type"] == "gcp.workload-identity")
        token = pod.token("google-heartbeat")
        resources = yaml.safe_load((ROOT / "k8s" / "kustomization.yaml").read_text(encoding="utf-8"))["resources"]
        return {"a resource": "heartbeat-credential.yaml" in resources,
                "settings from": [e["configMapRef"]["name"] for e in pod.container["envFrom"]],
                "credential file": pod.env[CREDENTIAL_VARIABLE],
                "credential mounted at": pod.mounted("heartbeat-credential"),
                "token mounted at": pod.mounted("google-heartbeat"),
                "token file is the projected one":
                    credential["credential_source"]["file"] == f"{pod.mounted('google-heartbeat')[0]}/{token['path']}",
                "audience is the credential's": token["audience"] == credential["audience"],
                "account is the need's":
                    f"/{need['account']}@{need['project']}.iam.gserviceaccount.com:generateAccessToken"
                    in credential["service_account_impersonation_url"],
                "pool is the need's":
                    credential["audience"].startswith(f"//iam.googleapis.com/{need['pool']}/providers/"),
                "ServiceAccount is the need's": pod.spec["serviceAccountName"] == need["serviceaccount"]}
    ctx.attempt(facts)


@when("I read the walks' Google token in k8s/engine.yaml")
def read_walks_token(ctx) -> None:
    def facts() -> dict:
        pod = Pod()
        token = pod.token("google-read")
        return {"audience": token["audience"], "path": token["path"], "pool": pod.env["CONVERGENCE_GOOGLE_POOL"],
                "account": pod.env["CONVERGENCE_GOOGLE_READER"], "mounted at": pod.mounted("google-read")}
    ctx.attempt(facts)


@when(parsers.parse('the engine\'s heartbeat is made with CALL_LOG_METRIC_SECONDS "{every}" and the pod\'s credential'))
def made(ctx, every: str) -> None:
    ctx.attempt(lambda: {k: getattr(heartbeat(every), k)
                         for k in ("projects", "sender", "instance", "every_seconds", "google_project")})


@when("the engine's heartbeat beats with no answer from Google")
def beats(ctx) -> None:
    def beat() -> dict:
        metric = heartbeat("60")
        metric.token = lambda: "made-up"
        return {"beat": metric.beat(), "sent": metric.sent, "failures": metric.failures}
    ctx.attempt(beat)


@when("the pod's environment holds the heartbeat's variables")
def walks_environment(ctx) -> None:
    def facts() -> dict:
        pod = {"PATH": "/bin", "HOME": "/work/home", "KUBERNETES_SERVICE_HOST": "10.0.0.1",
               "KUBERNETES_SERVICE_PORT": "443", SECONDS_VARIABLE: "60",
               CREDENTIAL_VARIABLE: Pod().env[CREDENTIAL_VARIABLE]}

        def heartbeats(env: dict) -> list[str]:
            return sorted(f"{k}={v}" for k, v in env.items() if k.startswith("CALL_LOG_") or "heartbeat" in v)

        # Both the base main.py gives and the pod's whole environment: the walk keeps neither's.
        base, cache = main.base_env(pod), Path("/work/cache")
        read = walker.Credentials("a", "b")
        write = walker.Credentials("a", "b", write_token_file="/var/run/secrets/bitwarden-write/write-token")
        fulfil = walker.environment(base, write, "schedule", cache)
        return {"base": sorted(base),
                "heartbeat's in a round's walk": heartbeats(walker.environment(pod, read, "schedule", cache)),
                "heartbeat's in a Fulfil's walk": heartbeats(fulfil) + heartbeats(
                    walker.environment(pod, write, "schedule", cache)),
                "a Fulfil's walk has its own": fulfil["PUBSEC_WRITE_TOKEN_FILE"] == write.write_token_file}
    ctx.attempt(facts)
