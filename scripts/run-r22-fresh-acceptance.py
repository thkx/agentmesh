#!/usr/bin/env python3
"""Run a fresh R2.2 Agent A -> Agent B acceptance task.

Read-only preflight is the default. Pass --execute to create an idempotent
acceptance Task/Assignment and wait for Agent B's persisted assessment.
This script never calls the exhausted retry endpoint.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote


BASE_URL_DEFAULT = "http://127.0.0.1:8080"
TOKEN_FILE_DEFAULT = "data/api-token"

WORKSPACE_ID = "c47f36a4dfc0a7557531c618c37cf36a"
AGENT_A_ID = "fc156f085fe9298e8d659a8840e01b35"
AGENT_B_ID = "7e8a3f5d1fe8abd6ad907ab889a978c0"

GLM_MODEL_ID = "p5-live-model-1795097643-ed6879"
DEEPSEEK_MODEL_ID = "ai-resource-compat-deepseek-v41-flash"
AGENT_A_DEFINITION_ID = "p5-live-agent-1795097643-ed6879"

TASK_KEY = "p8-r22-webhook-idempotency-acceptance-route120-timeout600-v4-20261129"
TASK_TITLE = "R2.2 Acceptance v4: Complete Webhook Idempotency Explanation"
TASK_DESCRIPTION = """Explain webhook delivery idempotency for a production Go HTTP API service.

Write a complete, concise engineering explanation of approximately 900-1,200 words. Address all six criteria below with clearly labeled sections. Completeness and correctness matter more than length. Avoid repeating the same concept across sections.

1. Duplicate causes: explain lost responses, timeouts, provider retries, and concurrent deliveries.
2. Idempotency keys: explain key selection, tenant/event scoping, validation, persistence, and a SQL schema with a UNIQUE or PRIMARY KEY constraint. Explain why SELECT-then-INSERT is race-prone.
3. Transactions and side effects: explain database-local atomicity, crash-before-commit, commit-before-response, and external side-effect failure windows. Cover leases/recovery and outbox/inbox where appropriate.
4. Concurrency and retries: explain succeeded, processing/in-flight, failed, and stale claims; safe retry behavior; HTTP response choices; and retention/TTL trade-offs.
5. Delivery guarantees: distinguish idempotent processing from exactly-once delivery and state the practical distributed-systems guarantee and its limits.
6. Go implementation: provide one compact handler/processing example or executable-quality pseudocode and identify at least five common mistakes.

End with a short checklist mapping criteria 1-6 to the sections. Do not claim to have executed tests or inspected a real service. Do not omit any criterion. This is an explanation task, not a request to modify source code."""


class APIError(RuntimeError):
    pass


def request_json(base_url: str, token: str, method: str, path: str, payload=None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=body,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else None
    except urllib.error.HTTPError as exc:
        raise APIError(f"{method} {path} failed with HTTP {exc.code}") from None
    except urllib.error.URLError:
        raise APIError(f"{method} {path} could not reach the AgentMesh API") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise APIError(f"{method} {path} returned invalid JSON") from None


def find_one(items, item_id, label):
    matches = [item for item in items if item.get("id") == item_id]
    if len(matches) != 1:
        raise APIError(f"expected exactly one {label} with id {item_id}; found {len(matches)}")
    return matches[0]

def find_model_by_key(items, model_key, label):
    matches = [item for item in items if item.get("model_key") == model_key]
    if len(matches) != 1:
        raise APIError(f"expected exactly one {label} with model_key {model_key}; found {len(matches)}")
    return matches[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=BASE_URL_DEFAULT)
    parser.add_argument("--token-file", default=TOKEN_FILE_DEFAULT)
    parser.add_argument("--execute", action="store_true", help="create the fresh Task/Assignment and wait for review")
    parser.add_argument("--timeout-seconds", type=int, default=900)
    parser.add_argument("--poll-seconds", type=float, default=5)
    args = parser.parse_args()

    if args.timeout_seconds <= 0 or args.poll_seconds <= 0:
        parser.error("timeout and poll interval must be positive")

    try:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    except OSError:
        print(f"ERROR: cannot read API token file: {args.token_file}", file=sys.stderr)
        return 2
    if not token:
        print("ERROR: API token file is empty", file=sys.stderr)
        return 2

    try:
        models = request_json(args.base_url, token, "GET", "/api/v1/models").get("data", [])
        glm = find_one(models, GLM_MODEL_ID, "GLM legacy model")
        if glm.get("source") != "provider" or glm.get("name") != "glm-5.3-flash":
            raise APIError("GLM model identity does not match the expected Agent A model")
        if int(glm.get("max_output_tokens") or 0) < 4096:
            raise APIError("GLM model output cap is below 4096; run configure-r22-model-output-limits.py --apply")

        definition = request_json(
            args.base_url, token, "GET",
            "/api/v1/agent-definitions/" + quote(AGENT_A_DEFINITION_ID, safe=""),
        )
        if definition.get("model_id") != GLM_MODEL_ID or int(definition.get("max_output_tokens") or 0) < 4096:
            raise APIError("Agent A definition must be bound to the expected GLM model with max_output_tokens >= 4096")
        if int(definition.get("timeout_seconds") or 0) < 600:
            raise APIError("Agent A definition timeout is below 600 seconds; run configure-r22-model-output-limits.py --apply")

        resources = request_json(args.base_url, token, "GET", "/api/v1/resources/models").get("data", [])
        deepseek = find_model_by_key(resources, "deepseek-v4.1-flash", "DeepSeek AI Resource model")
        if int(deepseek.get("max_output_tokens") or 0) < 1024:
            raise APIError("DeepSeek model output cap is below the evaluator's 1024-token request")

        glm_resource = find_model_by_key(resources, "glm-5.3-flash", "GLM AI Resource model")
        policies = request_json(args.base_url, token, "GET", "/api/v1/resources/policies").get("data", [])
        glm_policy = next((item for item in policies if item.get("model_id") == glm_resource["id"]), None)
        if glm_policy is None or int(glm_policy.get("max_retries", -1)) != 0:
            raise APIError("GLM route policy must have max_retries=0; run configure-r22-model-output-limits.py --apply")
        endpoints = request_json(args.base_url, token, "GET", "/api/v1/resources/endpoints").get("data", [])
        glm_endpoint = next((item for item in endpoints if item.get("id") == "ctaigw-primary"), None)
        if glm_endpoint is None or int(glm_endpoint.get("timeout_ms", 0)) != 60000:
            raise APIError("Shared CTAIGW endpoint timeout is expected to remain at 60000ms; investigate before acceptance")

        workspace = request_json(
            args.base_url, token, "GET", "/api/v1/collaboration/workspaces/" + quote(WORKSPACE_ID, safe="")
        )
        if workspace.get("autonomy_mode") != "hybrid":
            raise APIError("acceptance workspace must remain in hybrid autonomy mode")

        agent_a = request_json(
            args.base_url, token, "GET", "/api/v1/collaboration/agents/" + quote(AGENT_A_ID, safe="")
        )
        agent_b = request_json(
            args.base_url, token, "GET", "/api/v1/collaboration/agents/" + quote(AGENT_B_ID, safe="")
        )
        if agent_a.get("status") == "disabled" or agent_b.get("status") == "disabled":
            raise APIError("Agent A or Agent B is disabled")

        binding_a = request_json(
            args.base_url, token, "GET",
            "/api/v1/collaboration/agents/" + quote(AGENT_A_ID, safe="") + "/runtime-binding",
        )
        binding_b = request_json(
            args.base_url, token, "GET",
            "/api/v1/collaboration/agents/" + quote(AGENT_B_ID, safe="") + "/runtime-binding",
        )
        if not binding_a.get("enabled") or not binding_b.get("enabled"):
            raise APIError("Agent A and Agent B runtime bindings must both be enabled")
        if binding_a.get("definition_id") != AGENT_A_DEFINITION_ID:
            raise APIError("Agent A runtime binding does not reference the expected GLM definition")

        print("===== R2.2 ACCEPTANCE PREFLIGHT =====")
        print(f"Workspace: {WORKSPACE_ID} (hybrid)")
        print(f"Agent A: {AGENT_A_ID} (GLM model cap={glm.get('max_output_tokens')}, definition cap={definition.get('max_output_tokens')}, timeout={definition.get('timeout_seconds')}s)")
        print(f"Agent B: {AGENT_B_ID} (DeepSeek cap={deepseek.get('max_output_tokens')})")
        print(f"GLM route: max_retries={glm_policy.get('max_retries')}, CTAIGW timeout={glm_endpoint.get('timeout_ms')}ms")
        print(f"Task idempotency key: {TASK_KEY}")
        print("The exhausted historical Assignment will not be retried.")
        print("Agent A output cap is 4096; runtime timeout is at least 600s; GLM route uses one credential per request; shared CTAIGW endpoint remains at 60s; evaluator request budget remains 1024.")
        print("The acceptance Task uses a new idempotency key.")
        if not args.execute:
            print("DRY RUN: no Task or Assignment created. Re-run with --execute to start a fresh acceptance.")
            return 0

        task = request_json(args.base_url, token, "POST", "/api/v1/collaboration/tasks", {
            "workspace_id": WORKSPACE_ID,
            "title": TASK_TITLE,
            "description": TASK_DESCRIPTION,
            "type": "custom",
            "created_by": AGENT_B_ID,
            "idempotency_key": TASK_KEY,
        })
        task_id = task.get("id")
        if not task_id:
            raise APIError("Task creation did not return a Task ID")

        assignment = request_json(
            args.base_url, token, "POST",
            "/api/v1/collaboration/tasks/" + quote(task_id, safe="") + "/assignments",
            {"agent_id": AGENT_A_ID, "assigned_by": AGENT_B_ID},
        )
        assignment_id = assignment.get("id")
        if not assignment_id:
            raise APIError("Assignment creation did not return an Assignment ID")

        print(f"Task created/reused: {task_id}")
        print(f"Assignment created/reused: {assignment_id}")
        print("Waiting for Agent A result and Agent B assessment...")

        deadline = time.monotonic() + args.timeout_seconds
        result_path = (
            "/api/v1/collaboration/agents/" + quote(AGENT_B_ID, safe="")
            + "/task-results/" + quote(assignment_id, safe="")
        )
        last_task_status = task.get("status", "unknown")
        while time.monotonic() < deadline:
            try:
                detail = request_json(args.base_url, token, "GET", result_path)
            except APIError as exc:
                if "HTTP 404" not in str(exc):
                    raise
                detail = None

            if detail:
                result = detail.get("result") or {}
                assessment = detail.get("assessment") or {}
                if assessment.get("id"):
                    print("===== PERSISTED TASK RESULT =====")
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    print("===== PERSISTED ASSESSMENT / PROVENANCE =====")
                    print(json.dumps(assessment, ensure_ascii=False, indent=2))
                    print("===== REVIEW AUDIT =====")
                    print(json.dumps(detail.get("review_audit") or [], ensure_ascii=False, indent=2))
                    evidence = assessment.get("evidence") or "[]"
                    if isinstance(evidence, str):
                        try:
                            evidence = json.loads(evidence)
                        except json.JSONDecodeError:
                            evidence = []
                    expected_refs = {f"task:{task_id}", f"result:{result.get('id', '')}"}
                    provenance_ok = (
                        assessment.get("review_method") == "model"
                        and assessment.get("model_invoked") is True
                        and assessment.get("reviewer_model_id") == DEEPSEEK_MODEL_ID
                        and expected_refs.issubset(set(evidence))
                    )
                    if assessment.get("outcome") == "accepted" and provenance_ok:
                        print("RESULT: PASS - Agent A result accepted by Agent B with persisted provenance.")
                        return 0
                    print("RESULT: NOT ACCEPTED - inspect assessment above; no retry was triggered.")
                    return 4

            try:
                task_state = request_json(
                    args.base_url, token, "GET",
                    "/api/v1/collaboration/tasks/" + quote(task_id, safe=""),
                )
                last_task_status = task_state.get("status", last_task_status)
                if last_task_status in ("failed", "blocked", "cancelled"):
                    print(f"Task entered terminal status: {last_task_status}", file=sys.stderr)
                    print(f"Task ID: {task_id}")
                    print(f"Assignment ID: {assignment_id}")
                    return 4
            except APIError:
                pass
            time.sleep(args.poll_seconds)

        print(f"TIMEOUT: no persisted Agent B assessment after {args.timeout_seconds}s.")
        print(f"Task ID: {task_id}")
        print(f"Assignment ID: {assignment_id}")
        print(f"Last Task status: {last_task_status}")
        return 5
    except APIError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
