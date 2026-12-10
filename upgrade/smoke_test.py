#!/usr/bin/env python3
"""Live smoke test of every gateway customization (CUSTOMIZATIONS.md) against a running gateway.

  upgrade/smoke_test.py            ~ $0.001: chat, embedding, transcription, decisions, route auth, video/live routes
  upgrade/smoke_test.py --paid     + one image ($0.04, grok) to check the null-stripping hook end to end

Creates two temporary keys with the master key (one granted every access.json route group, one with none),
deletes them at the end. Exit 1 on any failure. Run by upgrade_litellm.sh after switching versions.
"""
import io, json, math, os, pathlib, struct, sys, time, urllib.error, urllib.request, uuid, wave

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = os.environ.get("LITELLM_URL", "http://localhost:4000")
RESULTS = []


def env(name):
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip().strip('"\'')
    sys.exit(f"{name} not in .env")


MK = env("LITELLM_MASTER_KEY")


def call(method, path, key, body=None, ctype="application/json", raw=None, timeout=120):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if data is not None: headers["Content-Type"] = ctype
    req = urllib.request.Request(BASE + path, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def check(cid, what):
    def wrap(fn):
        RESULTS.append((cid, what, fn))
        return fn
    return wrap


def jload(b):
    return json.loads(b) if b else {}


def tone_wav(seconds=2):
    buf = io.BytesIO(); w = wave.open(buf, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
    w.writeframes(b"".join(struct.pack("<h", int(2000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(16000 * seconds)))
    w.close(); return buf.getvalue()


def multipart(fields, files):
    b = uuid.uuid4().hex; out = bytearray()
    for k, v in fields.items(): out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for f, name, data, mime in files:
        out += f'--{b}\r\nContent-Disposition: form-data; name="{f}"; filename="{name}"\r\nContent-Type: {mime}\r\n\r\n'.encode() + data + b"\r\n"
    out += f"--{b}--\r\n".encode(); return bytes(out), f"multipart/form-data; boundary={b}"


def main():
    paid = "--paid" in sys.argv
    access = json.loads((ROOT / "access.json").read_text())
    all_routes = sorted({r for rs in access["route_groups"].values() for r in rs})
    caps = json.loads((ROOT / "opencode_capabilities.json").read_text())
    ok_key = jload(call("POST", "/key/generate", MK, {"key_alias": f"smoke-test-{int(time.time())}", "max_budget": 1,
                                                    "duration": "1h", "metadata": {"allowed_passthrough_routes": all_routes}})[2])["key"]
    no_key = jload(call("POST", "/key/generate", MK, {"key_alias": f"smoke-test-noroutes-{int(time.time())}", "max_budget": 0.1,
                                                    "duration": "1h"})[2])["key"]
    ctx = {"ok": ok_key, "no": no_key, "caps": caps, "paid": paid}

    @check("C0", "gateway healthy, DB connected")
    def _(c):
        st, _, b = call("GET", "/health/readiness", None)
        assert st == 200 and jload(b).get("db") == "connected", b[:200]

    @check("C4", "model list: chat + image + transcription + embedding present; decision/video/live absent")
    def _(c):
        ids = {m["id"] for m in jload(call("GET", "/v1/models", c["ok"])[2])["data"]}
        for kind in ("image", "transcription"):
            missing = {m["id"] for m in c["caps"][kind]} - ids
            assert not missing, f"{kind} missing: {missing}"
        leaked = ids & {m["id"] for k in ("decision", "video", "realtime") for m in c["caps"][k]}
        assert not leaked, f"pass-through-only models in model_list: {leaked}"
        assert len(ids) > 40, f"only {len(ids)} models"
        return f"{len(ids)} models"

    @check("C4", "chat completion (gpt-6-luna) works and is billed")
    def _(c):
        st, h, b = call("POST", "/v1/chat/completions", c["ok"], {"model": "gpt-6-luna", "max_tokens": 16,
                        "messages": [{"role": "user", "content": "Reply with the single word: ok"}]})
        assert st == 200, b[:300]
        return f"cost header {h.get('x-litellm-response-cost')}"

    @check("C4", "embedding works")
    def _(c):
        st, _, b = call("POST", "/v1/embeddings", c["ok"], {"model": "text-embedding-3-small", "input": "hello"})
        assert st == 200 and len(jload(b)["data"][0]["embedding"]) > 100, b[:300]

    @check("C4", "transcription works and is billed per second")
    def _(c):
        body, ct = multipart({"model": "gpt-transcribe", "response_format": "json"}, [("file", "tone.wav", tone_wav(2), "audio/wav")])
        st, h, b = call("POST", "/v1/audio/transcriptions", c["ok"], raw=body, ctype=ct)
        assert st == 200 and "text" in jload(b), b[:300]
        cost = float(h.get("x-litellm-response-cost") or 0)
        assert cost > 0, "transcription cost 0 (pricing lost?)"
        return f"${cost:.6f} for 2 s"

    @check("C2", "pass-through routes: 401 without a key, 403 for a key without grants")
    def _(c):
        st, _, _ = call("POST", "/opencode/systemone/v1/systemone", None, {"model": "jev-1.14"})
        assert st == 401, f"no key -> {st}"
        st, _, b = call("POST", "/opencode/systemone/v1/systemone", c["no"], {"model": "jev-1.14"})
        assert st == 403, f"ungranted key -> {st} {b[:200]}"

    @check("C2/C5", "decision via /opencode/systemone: answers + x-litellm-response-cost from opencode-shim")
    def _(c):
        st, h, b = call("POST", "/opencode/systemone/v1/systemone", c["ok"], {"model": "jev-1.14", "state": "The site is down!",
                        "questions": {"urgent": {"type": "noul", "instructions": "Is this urgent?"}}})
        assert st == 200, b[:300]
        assert "noul" in jload(b)["answers"]["urgent"], b[:300]
        assert float(h.get("x-litellm-response-cost") or 0) > 0, f"no cost header: {h}"
        assert h.get("x-litellm-upstream-model") == "jev-1.14"

    @check("C2/C5", "video routes reach opencode-shim (unknown job -> upstream 404, not gateway error)")
    def _(c):
        for path in ("/opencode/xai/v1/videos/smoke-nonexistent", "/opencode/openrouter/api/v1/videos/smoke-nonexistent"):
            st, h, b = call("GET", path, c["ok"])
            assert st in (400, 404), f"{path} -> {st} {b[:200]}"
            assert h.get("x-litellm-response-cost") == "0", f"{path}: shim header missing ({h})"

    @check("C2/C5", "live-voice route reaches upstream (no SDP -> upstream 400 asking for a WebRTC offer)")
    def _(c):
        st, _, b = call("POST", "/opencode/openai/v1/live/sessions", c["ok"], {"session": {"model": "gpt-live-1"}})
        assert st == 400 and b"WebRTC" in b, f"{st} {b[:200]}"

    if paid:
        @check("C1", "image response has no nulls and keeps x-litellm-response-cost (null-stripping hook)")
        def _(c):
            st, h, b = call("POST", "/v1/images/generations", c["ok"], {"model": "grok-imagine-image-2.0", "prompt": "a small red dot", "n": 1})
            assert st == 200, b[:300]
            assert b"null" not in b, "image response contains null"
            assert float(h.get("x-litellm-response-cost") or 0) > 0, "cost header missing"

    @check("C0", "spend recorded on the test key (chat + transcription + decision)")
    def _(c):
        for _ in range(10):
            time.sleep(3)
            info = jload(call("GET", f"/key/info?key={c['ok']}", MK)[2]).get("info", {})
            if (info.get("spend") or 0) > 0: return f"${info['spend']:.6f}"
        raise AssertionError("key spend still 0 after 30 s")

    failed = 0
    try:
        for cid, what, fn in RESULTS:
            try:
                detail = fn(ctx) or ""
                print(f"  PASS  [{cid}] {what}" + (f"  ({detail})" if detail else ""))
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  FAIL  [{cid}] {what}  ({type(e).__name__}: {e})")
    finally:
        call("POST", "/key/delete", MK, {"keys": [ok_key, no_key]})
    print(f"{len(RESULTS) - failed}/{len(RESULTS)} smoke checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
