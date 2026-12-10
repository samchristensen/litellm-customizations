"""Offline tests for opencode_shim/shim.py against a fake upstream.
Run: python3 -m unittest discover -s opencode_shim -v   (from ~/litellm)
"""
import http.server, json, os, sys, tempfile, threading, unittest, urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import shim  # noqa: E402

SEEN = []


class Upstream(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send_json(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_POST(self):
        SEEN.append((self.command, self.path, self.headers.get("authorization")))
        self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.path == "/inference/xai/v1/videos/generations":
            return self.send_json({"request_id": "x1"})
        if self.path == "/inference/openrouter/api/v1/videos":
            return self.send_json({"id": "or1", "status": "pending"})
        if self.path == "/inference/openai/v1/live/sessions":
            return self.send_json({"transport": {"sdp": "v=0 answer"}})
        if self.path == "/inference/systemone/v1/systemone":
            return self.send_json({"model": "jev-1.14", "answers": {"u": {"type": "noul", "noul": 0.9}},
                                   "usage": {"input_tokens": 300, "output_tokens": 50, "cost": 0.00001,
                                             "opencode": {"list_cost": 0.000014}}})
        self.send_json({"error": "nope"}, 404)

    def do_GET(self):
        SEEN.append((self.command, self.path, self.headers.get("authorization")))
        if self.path == "/inference/xai/v1/videos/x1":
            return self.send_json({"status": "done", "model": "grok-lite", "video": {"url": "https://v/x.mp4"},
                                   "usage": {"cost": 0.02, "opencode": {"list_cost": 0.025}}})
        if self.path == "/inference/xai/v1/videos/x2":
            return self.send_json({"status": "pending"})
        if self.path == "/inference/openrouter/api/v1/videos/or1":
            return self.send_json({"id": "or1", "status": "completed", "usage": {"cost": 0.4},
                                   "unsigned_urls": [UP + "/openrouter/api/v1/videos/or1/content?index=0"]})
        if self.path == "/inference/openrouter/api/v1/videos/or1/content?index=0":
            b = b"\x00MP4" * 1000
            self.send_response(200); self.send_header("content-type", "video/mp4")
            self.send_header("content-length", str(len(b))); self.end_headers(); return self.wfile.write(b)
        self.send_json({"error": "nope"}, 404)


def serve(handler):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


up = serve(Upstream)
UP = f"http://127.0.0.1:{up.server_port}/inference"
shim.UPSTREAM, shim.API_KEY, shim.PUBLIC_BASE_URL = UP, "oc-secret", "https://gw.example"
shim.Handler.jobs = shim.Jobs(os.path.join(tempfile.mkdtemp(), "jobs.sqlite3"))
sh = serve(shim.Handler)
SH = f"http://127.0.0.1:{sh.server_port}"


def call(method, path, body=None, auth="Bearer sk-litellm-user"):
    req = urllib.request.Request(SH + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"authorization": auth, "content-type": "application/json"})
    try:
        r = urllib.request.urlopen(req)
    except urllib.error.HTTPError as e:
        r = e
    data = r.read()
    return r.status, dict((k.lower(), v) for k, v in r.headers.items()), data


class Shim(unittest.TestCase):
    def test_xai_create_then_charge_once(self):
        st, h, b = call("POST", "/xai/v1/videos/generations", {"model": "grok-lite", "prompt": "fox"})
        self.assertEqual((st, json.loads(b)), (200, {"request_id": "x1"}))
        self.assertEqual(h["x-litellm-response-cost"], "0")
        self.assertEqual(h["x-litellm-upstream-model"], "grok-lite")
        self.assertEqual(SEEN[-1][2], "Bearer oc-secret")  # caller's LiteLLM key never goes upstream
        st, h, b = call("GET", "/xai/v1/videos/x1")
        self.assertEqual(h["x-litellm-response-cost"], "0.025")  # OpenCode list cost preferred
        st, h, b = call("GET", "/xai/v1/videos/x1")
        self.assertEqual(h["x-litellm-response-cost"], "0")  # never twice

    def test_pending_is_free(self):
        st, h, b = call("GET", "/xai/v1/videos/x2")
        self.assertEqual(h["x-litellm-response-cost"], "0")

    def test_openrouter_urls_rewritten_and_content_streams(self):
        call("POST", "/openrouter/api/v1/videos", {"model": "veo-fast", "prompt": "fox"})
        st, h, b = call("GET", "/openrouter/api/v1/videos/or1")
        body = json.loads(b)
        self.assertEqual(body["unsigned_urls"], ["https://gw.example/opencode/openrouter/api/v1/videos/or1/content?index=0"])
        self.assertEqual((h["x-litellm-response-cost"], h["x-litellm-upstream-model"]), ("0.4", "veo-fast"))
        st, h, b = call("GET", "/openrouter/api/v1/videos/or1/content?index=0")
        self.assertEqual((st, h["content-type"], len(b), h["x-litellm-response-cost"]), (200, "video/mp4", 4000, "0"))

    def test_decision_billed_per_response(self):
        for _ in range(2):  # every answer is billed, unlike video jobs
            st, h, b = call("POST", "/systemone/v1/systemone", {"model": "jev-1.14", "state": "x", "questions": {}})
            self.assertEqual((st, h["x-litellm-response-cost"], h["x-litellm-upstream-model"]), (200, "1.4e-05", "jev-1.14"))
            self.assertEqual(h["x-litellm-total-tokens"], "350")
            self.assertEqual(json.loads(b)["answers"]["u"]["noul"], 0.9)

    def test_live_session_signalling_is_free(self):
        st, h, b = call("POST", "/openai/v1/live/sessions", {"session": {"model": "gpt-live-1"}, "transport": {"type": "webrtc", "sdp": "v=0 offer"}})
        self.assertEqual((st, json.loads(b)["transport"]["sdp"], h["x-litellm-response-cost"], h["x-litellm-upstream-model"]),
                         (200, "v=0 answer", "0", "gpt-live-1"))

    def test_other_paths_refused(self):
        for path in ("/xai/v1/chat/completions", "/openrouter/api/v1/chat/completions", "/xai/v1/videosx",
                     "/systemone/v1/other", "/openai/v1/chat/completions", "/openai/v1/realtime/calls"):
            st, h, b = call("POST", path, {"model": "m"})
            self.assertEqual(st, 404, path)

    def test_job_id_parsing(self):
        self.assertEqual(shim.job_id_of("/abc?x=1"), "abc")
        self.assertEqual(shim.job_id_of("/generations"), None)
        self.assertEqual(shim.job_id_of(""), None)


if __name__ == "__main__":
    unittest.main()
