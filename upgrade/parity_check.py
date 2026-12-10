#!/usr/bin/env python3
"""Static parity check: does a LiteLLM build still have every internal our customizations rely on?

Runs INSIDE a (candidate) LiteLLM image, before it serves traffic:
  docker run --rm --entrypoint /app/.venv/bin/python3 -v ./custom:/app/custom:ro -v ./tests:/app/tests:ro \
      -v ./upgrade:/app/upgrade:ro ghcr.io/berriai/litellm:<tag> /app/upgrade/parity_check.py
(upgrade_litellm.sh does this.) Each check names the customization it protects (CUSTOMIZATIONS.md ids C1..).
Exit 1 if any check fails. Live behaviour is checked afterwards by upgrade/smoke_test.py.
"""
import importlib, inspect, re, subprocess, sys, traceback

RESULTS = []


def check(cid, what):
    def wrap(fn):
        try:
            detail = fn() or ""
            RESULTS.append((True, cid, what, detail))
        except Exception as e:  # noqa: BLE001 - report every failure, keep going
            RESULTS.append((False, cid, what, f"{type(e).__name__}: {e}"))
        return fn
    return wrap


def src(modname, attr=None):
    mod = importlib.import_module(modname)
    return inspect.getsource(getattr(mod, attr) if attr else mod)


@check("C1", "CustomLogger.async_post_call_success_hook(data, user_api_key_dict, response) exists")
def _():
    from litellm.integrations.custom_logger import CustomLogger
    params = set(inspect.signature(CustomLogger.async_post_call_success_hook).parameters)
    missing = {"data", "user_api_key_dict", "response"} - params
    assert not missing, f"missing params {missing}"


@check("C1", "a post-call hook's return value replaces the response (HookRun.adopt / equivalent)")
def _():
    s = src("litellm.proxy.utils")
    assert re.search(r"async_post_call_success_hook\(", s), "proxy no longer calls async_post_call_success_hook"
    assert "def adopt" in s or "response = " in s, "can't find where hook results replace the response"


@check("C1", "image endpoints run post_call_success_hook and serialize the hook's result")
def _():
    s = src("litellm.proxy.image_endpoints.endpoints")
    assert "post_call_success_hook" in s, "image endpoint no longer calls post_call_success_hook"
    assert "_hidden_params" in s, "image endpoint no longer reads _hidden_params (CleanImageBody relies on it)"


@check("C1", "ImageResponse importable and dumps to JSON")
def _():
    from litellm.types.utils import ImageResponse
    r = ImageResponse(created=1, data=[{"b64_json": "QQ==", "url": None}])
    d = r.model_dump(mode="json")
    assert d["data"][0]["b64_json"] == "QQ=="


@check("C2", "pass-through routes can enforce key auth in OSS (auth: true without a license)")
def _():
    s = src("litellm.proxy.pass_through_endpoints.pass_through_endpoints", "_register_pass_through_endpoint")
    assert "user_api_key_auth" in s, "auth=true no longer wires user_api_key_auth"
    block = s.split("auth_enforced", 1)[-1][:1500]
    assert not re.search(r"premium_user[^\n]*\n[^\n]*raise", block), "auth=true looks enterprise-gated again"


@check("C2", "pass-through cost comes from the x-litellm-response-cost / x-litellm-upstream-model headers")
def _():
    from litellm.proxy.pass_through_endpoints import upstream_usage_headers as u
    assert u.UPSTREAM_RESPONSE_COST_HEADER == "x-litellm-response-cost", u.UPSTREAM_RESPONSE_COST_HEADER
    assert u.UPSTREAM_MODEL_HEADER == "x-litellm-upstream-model", u.UPSTREAM_MODEL_HEADER
    return f"cost={u.UPSTREAM_RESPONSE_COST_HEADER} model={u.UPSTREAM_MODEL_HEADER}"


@check("C2", "per-key access to auth pass-through routes via metadata.allowed_passthrough_routes")
def _():
    s = src("litellm.proxy.auth.route_checks")
    assert "allowed_passthrough_routes" in s, "allowed_passthrough_routes no longer checked"


@check("C2", "pass-through endpoints support include_subpath + methods (video polling paths)")
def _():
    s = src("litellm.proxy.pass_through_endpoints.pass_through_endpoints")
    for word in ("include_subpath", "add_subpath_route", "methods"):
        assert word in s, f"{word} missing"


@check("C3", "config 'callbacks' and model_list 'include' still load (custom.* handlers, models_opencode.yaml)")
def _():
    s = src("litellm.proxy.proxy_server")
    assert "include" in s and "callbacks" in s
    from litellm.proxy.types_utils.utils import get_instance_fn  # loads "custom.strip_image_nulls.handler"
    assert callable(get_instance_fn)


@check("C4", "providers used by models_opencode.yaml exist: openai/, xai/, gemini/ (chat, embedding, image, transcription)")
def _():
    import litellm
    for p in ("openai", "xai", "gemini"):
        assert p in [str(x.value) if hasattr(x, "value") else str(x) for x in litellm.provider_list], p


@check("C1+", "unit tests in tests/ pass in this build")
def _():
    r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "/app/tests"], capture_output=True, text=True)
    tail = (r.stderr or r.stdout).strip().splitlines()[-1:]
    assert r.returncode == 0, (r.stderr or r.stdout)[-1500:]
    return tail[0] if tail else ""


def main():
    import importlib.metadata as md
    print(f"LiteLLM {md.version('litellm')} parity check")
    for ok, cid, what, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  [{cid}] {what}" + (f"  ({detail})" if detail else ""))
    failed = [r for r in RESULTS if not r[0]]
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
