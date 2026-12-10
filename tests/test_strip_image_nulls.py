"""Offline unit tests for custom/strip_image_nulls.py.
Run: docker compose exec -T litellm python3 -m unittest discover -s /app/tests -v
"""
import asyncio, json, sys, unittest
sys.path.insert(0, "/app")
from custom.strip_image_nulls import handler, strip_nulls, clean_image_response
from litellm.types.utils import ImageResponse, ModelResponse


def image_response():
    r = ImageResponse(created=1, data=[{"b64_json": "QUJD", "url": None, "revised_prompt": None}])
    r._hidden_params = {"response_cost": 0.04, "model_id": "abc"}
    return r


class StripNulls(unittest.TestCase):
    def test_recursive(self):
        self.assertEqual(strip_nulls({"a": None, "b": [{"c": None, "d": 1}], "e": {"f": None}}),
                         {"b": [{"d": 1}], "e": {}})

    def test_keeps_falsy_non_null(self):
        self.assertEqual(strip_nulls({"a": 0, "b": "", "c": False, "d": []}), {"a": 0, "b": "", "c": False, "d": []})


class Hook(unittest.TestCase):
    def run_hook(self, response):
        return asyncio.run(handler.async_post_call_success_hook(data={}, user_api_key_dict=None, response=response))

    def test_image_response_has_no_nulls_and_keeps_image(self):
        out = self.run_hook(image_response())
        text = json.dumps(out)
        self.assertNotIn("null", text)
        self.assertEqual(out["data"][0]["b64_json"], "QUJD")
        self.assertIn("created", out)

    def test_hidden_params_kept_for_headers(self):
        out = clean_image_response(image_response())
        self.assertEqual(getattr(out, "_hidden_params")["response_cost"], 0.04)

    def test_other_responses_untouched(self):
        self.assertIsNone(self.run_hook(ModelResponse()))


if __name__ == "__main__":
    unittest.main()
