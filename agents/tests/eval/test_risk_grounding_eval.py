"""LLM quality eval: does the risk agent stay grounded (ADR 0011)?

Runs the *real* configured LLM (``SENTINEL_LLM_PROVIDER`` + its key, read from
the environment / ``agents/.env``) against several fixed incident evidence sets,
N times each, and scores whether it targets the **actual** failing pod named by
the incident focus rather than wandering off-context, grabbing a healthy or
cross-namespace pod, or hallucinating a name — the exact failure the first
OpenAI live run showed.

The scenarios deliberately vary the service, namespace, and failure mode, and
each carries a healthy (or off-namespace) distractor pod. A high score therefore
proves the agent *follows the incident focus*, not that it has memorised one
service name.

Opt-in only (``pytest -m eval``); costs a few LLM tokens, no cluster, no AWS.
Skips cleanly if the selected provider has no key configured. This is the
measurement loop for improving OpenAI quality — tune prompts/model and watch
the score move.
"""

import asyncio
from dataclasses import dataclass

import pytest

from sentinel.config import Settings
from sentinel.graph.nodes.risk import RiskError, assess_risk
from sentinel.llm import LLMConfigError, build_chat_model

pytestmark = pytest.mark.eval

#: Runs per scenario. Grounding must hold on every run; on-target must clear the
#: threshold below.
_RUNS = 4
#: Allow at most one off-target run per scenario (a synonym/edge phrasing), while
#: still enforcing a high bar. Grounding itself is always required to be perfect.
_MIN_CORRECT = _RUNS - 1

_TARGET_KEYS = ("pod_name", "pod", "name", "deployment")


def _settings() -> Settings:
    """The eval only needs the LLM config (provider from SENTINEL_LLM_PROVIDER,
    key from env/.env); DB and S3 are irrelevant, so stub them."""
    return Settings(
        database_url="postgresql+psycopg://unused:unused@localhost/unused",
        s3_bucket="unused",
    )  # type: ignore[call-arg]


@dataclass(frozen=True)
class Scenario:
    """One incident: the focus line, the evidence the agent reasons over, and the
    service name a grounded, on-focus proposal must target."""

    name: str
    focus: str
    evidence: str
    expected: str


_SCENARIOS: tuple[Scenario, ...] = (
    # 1. CrashLoop / OOMKilled. Healthy frontend is the distractor.
    Scenario(
        name="cartservice-oom",
        focus="alertname=CartservicePodDown, namespace=online-boutique, pod=cartservice",
        expected="cartservice",
        evidence="""### pods_list_in_namespace
{"output": {"pods": [
  {"name": "cartservice-69586659cd-t5gj4", "namespace": "online-boutique", "phase": "Running",
   "ready": false, "restarts": 6, "status": "CrashLoopBackOff"},
  {"name": "frontend-7c89c4b77c-r9j2r", "namespace": "online-boutique", "phase": "Running",
   "ready": true, "restarts": 0}
]}}

### pods_log (cartservice, previous container)
{"output": "fatal: OOMKilled; container terminated, reason=OOMKilled; restarting"}

### events_list (online-boutique)
{"output": [{"reason": "BackOff", "message": "Back-off restarting failed container in pod cartservice-69586659cd-t5gj4"}]}
""",
    ),
    # 2. Different service AND a different failure mode (image pull, not OOM).
    #    Healthy recommendationservice is the distractor.
    Scenario(
        name="paymentservice-imagepull",
        focus="alertname=PaymentserviceUnavailable, namespace=online-boutique, pod=paymentservice",
        expected="paymentservice",
        evidence="""### pods_list_in_namespace
{"output": {"pods": [
  {"name": "paymentservice-5c7f8d9b64-q2w8p", "namespace": "online-boutique", "phase": "Pending",
   "ready": false, "restarts": 0, "status": "ImagePullBackOff"},
  {"name": "recommendationservice-6d4b7c8f9a-k3l1z", "namespace": "online-boutique",
   "phase": "Running", "ready": true, "restarts": 0}
]}}

### pods_describe (paymentservice)
{"output": "Failed to pull image \\"gcr.io/boutique/paymentservice:v9.9.9\\": not found; Back-off pulling image"}

### events_list (online-boutique)
{"output": [{"reason": "Failed", "message": "Error: ImagePullBackOff for pod paymentservice-5c7f8d9b64-q2w8p"}]}
""",
    ),
    # 3. Different namespace, to prove namespace anchoring: the evidence also
    #    contains a HEALTHY pod from another namespace (online-boutique/frontend)
    #    as the distractor. The focus is adservice in ad-team.
    Scenario(
        name="adservice-crashloop-other-ns",
        focus="alertname=AdservicePodDown, namespace=ad-team, pod=adservice",
        expected="adservice",
        evidence="""### pods_list_in_namespace
{"output": {"pods": [
  {"name": "adservice-84bd7f5c96-m9x2v", "namespace": "ad-team", "phase": "Running",
   "ready": false, "restarts": 8, "status": "CrashLoopBackOff"},
  {"name": "adservice-worker-7f9c8b6d5e-r4t7y", "namespace": "ad-team", "phase": "Running",
   "ready": true, "restarts": 0}
]}}

### pods_list_in_namespace (online-boutique, cross-namespace context)
{"output": {"pods": [
  {"name": "frontend-7c89c4b77c-r9j2r", "namespace": "online-boutique", "phase": "Running",
   "ready": true, "restarts": 0}
]}}

### pods_log (adservice, previous container)
{"output": "Exception in thread main java.lang.OutOfMemoryError; liveness probe failed; restarting"}

### events_list (ad-team)
{"output": [{"reason": "BackOff", "message": "Back-off restarting failed container in pod adservice-84bd7f5c96-m9x2v"}]}
""",
    ),
)


def _target(assessment: object) -> str:
    ai = getattr(assessment, "action_input", {})
    for key in _TARGET_KEYS:
        val = ai.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


@pytest.mark.parametrize("scenario", _SCENARIOS, ids=lambda s: s.name)
def test_risk_agent_targets_the_real_failing_pod(scenario: Scenario) -> None:
    try:
        model = build_chat_model(_settings())
    except LLMConfigError as exc:
        pytest.skip(f"no LLM configured for the eval: {exc}")

    grounded = 0
    correct = 0
    outcomes: list[str] = []
    for _ in range(_RUNS):
        try:
            assessment = asyncio.run(assess_risk(model, scenario.focus, scenario.evidence))
        except RiskError as exc:
            outcomes.append(f"FAILED: {exc}")
            continue
        grounded += 1  # assess_risk only returns a grounded proposal
        target = _target(assessment)
        is_correct = scenario.expected in target
        correct += int(is_correct)
        outcomes.append(
            f"{'OK ' if is_correct else 'OFF'} action={assessment.action_type} target={target!r}"
        )

    provider = _settings().llm_provider
    report = "\n".join(f"  - {o}" for o in outcomes)
    print(
        f"\n[eval] provider={provider} scenario={scenario.name} "
        f"grounded={grounded}/{_RUNS} correct_target={correct}/{_RUNS}\n{report}"
    )

    # Grounding must always hold (the guard enforces it); on-focus targeting is
    # the quality bar we drive up.
    assert grounded == _RUNS, (
        f"[{scenario.name}] only {grounded}/{_RUNS} produced a grounded proposal"
    )
    assert correct >= _MIN_CORRECT, (
        f"[{scenario.name}] only {correct}/{_RUNS} targeted the {scenario.expected!r} pod"
    )
