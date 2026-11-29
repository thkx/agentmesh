#!/usr/bin/env python3
"""Safely configure the R2.2 GLM output, runtime, route, and endpoint budgets.

Default behavior is read-only. Pass --apply to persist the requested limits.
The script reads the API token from a local file and never prints it.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote


LEGACY_MODEL_ID = "p5-live-model-1795097643-ed6879"
LEGACY_PROVIDER_ID = "p5-live-1795097643-ed6879"
LEGACY_MODEL_NAME = "glm-5.3-flash"
AGENT_A_DEFINITION_ID = "p5-live-agent-1795097643-ed6879"

AI_RESOURCE_GLM_MODEL_KEY = "glm-5.3-flash"
AI_RESOURCE_DEEPSEEK_MODEL_KEY = "deepseek-v4.1-flash"
GLM_ENDPOINT_ID = "ctaigw-primary"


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
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else None
    except urllib.error.HTTPError as exc:
        raise APIError(f"{method} {path} failed with HTTP {exc.code}") from None
    except urllib.error.URLError:
        raise APIError(f"{method} {path} could not reach the AgentMesh API") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise APIError(f"{method} {path} returned invalid JSON") from None


def find_model(items, model_id):
    matches = [item for item in items if item.get("id") == model_id]
    if len(matches) != 1:
        raise APIError(f"expected exactly one model with id {model_id}; found {len(matches)}")
    return matches[0]

def find_model_by_key(items, model_key):
    matches = [item for item in items if item.get("model_key") == model_key]
    if len(matches) != 1:
        raise APIError(f"expected exactly one AI Resource model with key {model_key}; found {len(matches)}")
    return matches[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--token-file", default="data/api-token")
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    parser.add_argument("--timeout-seconds", type=int, default=600, help="Agent A per-task runtime timeout (1-3600 seconds)")
    parser.add_argument("--endpoint-timeout-ms", type=int, default=120000, help="GLM CTAIGW endpoint HTTP timeout (30000-600000 ms)")
    parser.add_argument("--max-route-retries", type=int, default=0, help="GLM credential failovers per request (0-5)")
    parser.add_argument("--apply", action="store_true", help="persist changes; default is read-only")
    args = parser.parse_args()

    if args.max_output_tokens <= 0:
        parser.error("--max-output-tokens must be positive")
    if not 1 <= args.timeout_seconds <= 3600:
        parser.error("--timeout-seconds must be between 1 and 3600")
    if not 30000 <= args.endpoint_timeout_ms <= 600000:
        parser.error("--endpoint-timeout-ms must be between 30000 and 600000")
    if not 0 <= args.max_route_retries <= 5:
        parser.error("--max-route-retries must be between 0 and 5")

    token_path = Path(args.token_file)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError:
        print(f"ERROR: cannot read API token file: {token_path}", file=sys.stderr)
        return 2
    if not token:
        print("ERROR: API token file is empty", file=sys.stderr)
        return 2

    try:
        catalog = request_json(args.base_url, token, "GET", "/api/v1/models")
        legacy = find_model(catalog.get("data", []), LEGACY_MODEL_ID)
        if legacy.get("source") != "provider":
            raise APIError("the GLM target is not a legacy provider model")
        if legacy.get("provider_id") != LEGACY_PROVIDER_ID or legacy.get("name") != LEGACY_MODEL_NAME:
            raise APIError("the GLM model identity does not match the expected provider/model")

        resource_catalog = request_json(args.base_url, token, "GET", "/api/v1/resources/models")
        glm_resource = find_model_by_key(resource_catalog.get("data", []), AI_RESOURCE_GLM_MODEL_KEY)
        deepseek = find_model_by_key(resource_catalog.get("data", []), AI_RESOURCE_DEEPSEEK_MODEL_KEY)
        policies = request_json(args.base_url, token, "GET", "/api/v1/resources/policies").get("data", [])
        glm_policy_matches = [item for item in policies if item.get("model_id") == glm_resource["id"]]
        if len(glm_policy_matches) != 1:
            raise APIError(f"expected exactly one GLM routing policy; found {len(glm_policy_matches)}")
        glm_policy = glm_policy_matches[0]
        endpoints = request_json(args.base_url, token, "GET", "/api/v1/resources/endpoints").get("data", [])
        endpoint_matches = [item for item in endpoints if item.get("id") == GLM_ENDPOINT_ID]
        if len(endpoint_matches) != 1:
            raise APIError(f"expected exactly one GLM endpoint {GLM_ENDPOINT_ID}; found {len(endpoint_matches)}")
        glm_endpoint = endpoint_matches[0]
        if glm_endpoint.get("provider_id") != "ctaigw" or not str(glm_endpoint.get("base_url", "")).startswith("https://ai.ctaigw.cn/"):
            raise APIError("GLM endpoint identity does not match the expected CTAIGW endpoint")
        definition = request_json(
            args.base_url, token, "GET",
            "/api/v1/agent-definitions/" + quote(AGENT_A_DEFINITION_ID, safe=""),
        )
        if definition.get("id") != AGENT_A_DEFINITION_ID or definition.get("model_id") != LEGACY_MODEL_ID:
            raise APIError("Agent A definition identity/model binding does not match the expected GLM definition")

        legacy_payload = {
            "id": legacy["id"],
            "provider_id": legacy["provider_id"],
            "name": legacy["name"],
            "display_name": legacy.get("display_name", ""),
            "context_window": legacy.get("context_window", 0),
            "max_output_tokens": args.max_output_tokens,
            "supports_streaming": bool(legacy.get("supports_streaming", False)),
            "enabled": bool(legacy.get("enabled", False)),
        }
        definition_payload = dict(definition)
        definition_payload["max_output_tokens"] = args.max_output_tokens
        definition_payload["timeout_seconds"] = args.timeout_seconds

        print("===== R2.2 OUTPUT BUDGET PLAN =====")
        print(f"GLM legacy model: {legacy['id']}")
        print(f"  current={legacy.get('max_output_tokens', 0)} target={args.max_output_tokens}")
        print(f"Agent A definition: {AGENT_A_DEFINITION_ID}")
        print(f"  output_tokens current={definition.get('max_output_tokens', 0)} target={args.max_output_tokens}")
        print(f"  timeout_seconds current={definition.get('timeout_seconds', 0)} target={args.timeout_seconds}")
        print(f"GLM AI Resource model: {glm_resource['id']} (key={glm_resource['model_key']})")
        print(f"  routing max_retries current={glm_policy.get('max_retries')} target={args.max_route_retries}")
        print(f"CTAIGW endpoint: {glm_endpoint['id']}")
        print(f"  timeout_ms current={glm_endpoint.get('timeout_ms')} target={args.endpoint_timeout_ms}")
        print(f"DeepSeek evaluator model: {deepseek['id']} (key={deepseek['model_key']})")
        print(f"  current={deepseek.get('max_output_tokens', 0)} unchanged (evaluator request cap remains 1024)")
        print("GLM route uses one credential per request; Runtime retries remain separately bounded.")
        print("Meaning: operator-configured AgentMesh caps; not a claim about vendor hard limits.")

        if not args.apply:
            print("DRY RUN: no changes made. Re-run with --apply to persist GLM model, Agent A, route policy, and endpoint limits.")
            return 0

        request_json(
            args.base_url, token, "PUT",
            "/api/v1/models/" + quote(LEGACY_MODEL_ID, safe=""),
            legacy_payload,
        )
        request_json(
            args.base_url, token, "PUT",
            "/api/v1/agent-definitions/" + quote(AGENT_A_DEFINITION_ID, safe=""),
            definition_payload,
        )
        policy_payload = dict(glm_policy)
        policy_payload["max_retries"] = args.max_route_retries
        request_json(
            args.base_url, token, "PUT",
            "/api/v1/resources/policies/" + quote(glm_resource["id"], safe=""),
            policy_payload,
        )
        endpoint_payload = dict(glm_endpoint)
        endpoint_payload["timeout_ms"] = args.endpoint_timeout_ms
        request_json(
            args.base_url, token, "PUT",
            "/api/v1/resources/endpoints/" + quote(GLM_ENDPOINT_ID, safe=""),
            endpoint_payload,
        )

        verified_catalog = request_json(args.base_url, token, "GET", "/api/v1/models")
        verified_legacy = find_model(verified_catalog.get("data", []), LEGACY_MODEL_ID)
        verified_definition = request_json(
            args.base_url, token, "GET",
            "/api/v1/agent-definitions/" + quote(AGENT_A_DEFINITION_ID, safe=""),
        )
        verified_resources = request_json(args.base_url, token, "GET", "/api/v1/resources/models")
        verified_deepseek = find_model_by_key(verified_resources.get("data", []), AI_RESOURCE_DEEPSEEK_MODEL_KEY)
        verified_policies = request_json(args.base_url, token, "GET", "/api/v1/resources/policies").get("data", [])
        verified_glm_policy = next((item for item in verified_policies if item.get("model_id") == glm_resource["id"]), None)
        verified_endpoints = request_json(args.base_url, token, "GET", "/api/v1/resources/endpoints").get("data", [])
        verified_glm_endpoint = next((item for item in verified_endpoints if item.get("id") == GLM_ENDPOINT_ID), None)
        if verified_legacy.get("max_output_tokens") != args.max_output_tokens:
            raise APIError("GLM output limit did not persist as requested")
        if verified_definition.get("max_output_tokens") != args.max_output_tokens:
            raise APIError("Agent A definition output limit did not persist as requested")
        if verified_definition.get("timeout_seconds") != args.timeout_seconds:
            raise APIError("Agent A definition timeout did not persist as requested")
        if int(verified_deepseek.get("max_output_tokens") or 0) < 1024:
            raise APIError("DeepSeek evaluator output limit is below its 1024-token request")
        if verified_glm_policy is None or int(verified_glm_policy.get("max_retries", -1)) != args.max_route_retries:
            raise APIError("GLM routing max_retries did not persist as requested")
        if verified_glm_endpoint is None or int(verified_glm_endpoint.get("timeout_ms", 0)) != args.endpoint_timeout_ms:
            raise APIError("GLM endpoint timeout did not persist as requested")

        print("APPLY: GLM output cap, Agent A runtime limits, GLM route policy, and CTAIGW endpoint timeout were updated and verified.")
        print("DeepSeek evaluator model and routing policy were left unchanged.")
        return 0
    except APIError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
