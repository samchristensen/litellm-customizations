"""Offline unit tests for custom/opencode_decision.py.
Run: docker compose exec -T litellm python3 -m unittest discover -s /app/tests -v
"""
import json, sys, unittest
sys.path.insert(0, "/app")
from custom.opencode_decision import build_request, _fill_response, _upstream_model, CustomLLMError
from litellm.types.utils import ModelResponse

Q = {"urgent": {"type": "noul", "instructions": "Is this urgent?"}}

class BuildRequest(unittest.TestCase):
    def test_extra_param_form(self):
        r = build_request("jev-1.14", [{"role": "user", "content": "help!"}], {"questions": Q})
        self.assertEqual(r, {"model": "jev-1.14", "state": "help!", "questions": Q})

    def test_extra_body_nested(self):
        r = build_request("jev-1.14", [{"role": "user", "content": "x"}], {"extra_body": {"questions": Q}})
        self.assertEqual(r["questions"], Q)

    def test_json_message_form_keeps_extra_keys_and_forces_model(self):
        body = {"model": "other", "state": "s", "questions": Q, "options": {"a": 1}}
        r = build_request("jev-1.14", [{"role": "user", "content": json.dumps(body)}], {})
        self.assertEqual(r, {**body, "model": "jev-1.14"})

    def test_uses_last_user_message_and_ignores_system(self):
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "old"},
                {"role": "assistant", "content": "a"}, {"role": "user", "content": "new"}]
        self.assertEqual(build_request("m", msgs, {"questions": Q})["state"], "new")

    def test_text_parts_collapse_multimodal_parts_kept(self):
        txt = [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
        self.assertEqual(build_request("m", [{"role": "user", "content": txt}], {"questions": Q})["state"], "a\nb")
        mm = [{"type": "text", "text": "a"}, {"type": "image_url", "image_url": {"url": "data:,"}}]
        self.assertEqual(build_request("m", [{"role": "user", "content": mm}], {"questions": Q})["state"], mm)

    def test_errors(self):
        with self.assertRaises(CustomLLMError): build_request("m", [{"role": "user", "content": "x"}], {})
        with self.assertRaises(CustomLLMError): build_request("m", [{"role": "system", "content": "x"}], {"questions": Q})
        with self.assertRaises(CustomLLMError):
            build_request("m", [{"role": "user", "content": json.dumps({"questions": Q})}], {})

class Response(unittest.TestCase):
    def test_fill_response(self):
        raw = {"answers": {"urgent": {"type": "noul", "noul": 0.93}}, "usage": {"input_tokens": 283, "output_tokens": 20}}
        r = _fill_response(raw, "jev-1.14", ModelResponse())
        self.assertEqual(json.loads(r.choices[0].message.content), raw["answers"])
        self.assertEqual((r.usage.prompt_tokens, r.usage.completion_tokens, r.usage.total_tokens), (283, 20, 303))
        self.assertEqual(r.choices[0].message.provider_specific_fields["systemone"], raw)

    def test_model_prefix(self):
        self.assertEqual(_upstream_model("opencode_decision/jev-1.14"), "jev-1.14")
        self.assertEqual(_upstream_model("jev-1.14"), "jev-1.14")

if __name__ == "__main__":
    unittest.main()
