# SPDX-License-Identifier: AGPL-3.0-or-later

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import ollama_agent
from test_docx_edit import make_docx, paragraph


class OllamaAgentTests(unittest.TestCase):
	def test_direct_agent_drafts_and_reviews_without_an_opencode_session(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "base.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			client = directory / "Client.lily"
			client.write_text('{"lily_type":"client","variables":{}}')
			output = directory / "output"
			output.mkdir()
			page = output / "page-1.png"
			page.write_bytes(b"fake-png")
			calls = []

			def fake_chat(api_key, model, messages, max_tokens, timeout):
				calls.append((api_key, model, messages, max_tokens, timeout))
				if len(calls) == 1:
					content = {
						"edit_script": {
							"lily_type": "docx-edit-script",
							"version": 1,
							"edits": [{"op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 1}],
						},
						"flags": [],
						"summary": "Replaced the client name.",
					}
				else:
					content = {
						"flags": [],
						"summary": "Reviewed page 1.",
						"content_reviewed": True,
						"formatting_reviewed": True,
						"needs_revision": False,
						"edit_script": None,
					}
				return {"content": json.dumps(content), "model": "deepseek-4.1-flash", "usage": {}}

			with (
				patch.object(ollama_agent, "load_api_key", return_value="test-key"),
				patch.object(ollama_agent, "chat", side_effect=fake_chat),
				patch.object(ollama_agent, "image_parts", return_value=[{"type": "image_url", "image_url": {"url": "page"}}]),
			):
				prompt = ollama_agent.run_ollama_agent(
					base,
					client,
					[],
					output,
					ollama_agent.DEFAULT_MODEL,
					30,
					lambda candidate, output_dir, dpi: {"images": [str(page)], "pages": 1, "pdf": "page.pdf"},
				)
			self.assertEqual(2, len(calls))
			self.assertTrue(all(call[1] == "deepseek-v4.1-flash:1017#max" for call in calls))
			self.assertIn("JESSIE FLANAGAN", ollama_agent.template_snapshot(output / "candidate.docx"))
			review = json.loads((output / "review.json").read_text())
			self.assertTrue(review["content_reviewed"])
			self.assertTrue(review["formatting_reviewed"])
			self.assertEqual(["page-1.png"], review["reviewed_pages"])
			self.assertTrue(prompt)

	def test_review_edits_merge_into_the_original_replacement(self) -> None:
		script = {
			"lily_type": "docx-edit-script",
			"version": 1,
			"edits": [
				{"op": "replace_text", "find": "old date", "replace": "a very long blank"},
				{"op": "replace_text", "find": "JANE DOE", "replace": "TIMOTHY"},
			],
		}
		merged = ollama_agent.merge_review_edits(
			script,
			[
				{"op": "replace_text", "find": "old date", "replace": "short"},
				{"op": "replace_text", "find": "{Client Full Name}", "replace": "TIMOTHY"},
			],
		)
		self.assertEqual(3, len(merged["edits"]))
		self.assertEqual("short", merged["edits"][0]["replace"])
		self.assertEqual("TIMOTHY", merged["edits"][1]["replace"])

	def test_dedicated_environment_key_takes_precedence(self) -> None:
		with patch.dict("os.environ", {"OLLAMA_API_KEY": "dedicated-key"}):
			self.assertEqual("dedicated-key", ollama_agent.load_api_key())

	def test_chat_enforces_the_model_variant_and_json_response(self) -> None:
		class Response:
			status = 200
			def __enter__(self):
				return self
			def __exit__(self, *args):
				return False
			def read(self):
				return io.BytesIO(b'{"model":"deepseek-4.1-flash","choices":[{"message":{"content":"{}"}}]}').read()

		captured = {}
		def open_fake(request, timeout):
			captured["payload"] = json.loads(request.data)
			return Response()

		with patch("urllib.request.urlopen", side_effect=open_fake):
			result = ollama_agent.chat("key", "deepseek-v4.1-flash:1017#max", [], 100, 30)
		self.assertEqual("deepseek-v4.1-flash:1017", captured["payload"]["model"])
		self.assertEqual("max", captured["payload"]["reasoning_effort"])
		self.assertEqual({"type": "json_object"}, captured["payload"]["response_format"])
		self.assertEqual("{}", result["content"])


if __name__ == "__main__":
	unittest.main()
