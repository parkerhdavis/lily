# SPDX-License-Identifier: AGPL-3.0-or-later

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import client_lifecycle
import docx_edit
import lily_cli
import ollama_agent
from test_docx_edit import make_docx, paragraph


def tool_response(call_id: str, name: str, arguments: dict) -> dict:
	return {
		"content": "",
		"tool_calls": [
			{
				"id": call_id,
				"type": "function",
				"function": {"name": name, "arguments": json.dumps(arguments)},
			}
		],
		"finish_reason": "tool_calls",
		"model": "fake",
		"usage": {},
	}


def review_response() -> dict:
	return tool_response(
		"review-1",
		"submit_review",
		{
			"flags": [],
			"summary": "The instrument is complete.",
			"content_reviewed": True,
			"formatting_reviewed": True,
			"needs_revision": False,
			"corrections": [],
		},
	)


def render_one_page(candidate: Path, directory: Path, dpi: int) -> dict:
	"""Write one fake page image so the reviewer can attach it."""
	directory.mkdir(parents=True, exist_ok=True)
	image = directory / "page-1.png"
	image.write_bytes(b"fake-png")
	return {
		"docx": str(candidate),
		"pdf": str(directory / f"{candidate.stem}.pdf"),
		"pages": 1,
		"images": [str(image)],
	}


def fake_render_binary(path: Path, record: dict) -> Path:
	"""Write a stand-in lily-render that prints a client record for a real PDF."""
	path.write_text(
		"#!/usr/bin/env python3\n"
		"import json\n"
		"import sys\n"
		"from pathlib import Path\n"
		"pdf = Path(sys.argv[sys.argv.index('--questionnaire') + 1])\n"
		"if not pdf.is_file() or pdf.name != 'Questionnaire.pdf':\n"
		"    sys.stderr.write(f'bad questionnaire argument: {pdf}\\n')\n"
		"    raise SystemExit(2)\n"
		f"print(json.dumps({record!r}))\n"
	)
	path.chmod(0o755)
	return path


class DocxAgentTests(unittest.TestCase):
	def ollama_args(self, base: Path, client_dir: Path, output: Path) -> argparse.Namespace:
		return argparse.Namespace(
			base=str(base),
			client_dir=str(client_dir),
			output_dir=str(output),
			guidance=[],
			agent_model=None,
			timeout=30,
			dpi=80,
		)

	def test_ollama_backend_imports_the_questionnaire_without_a_client_record(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000060"))
			client_dir = directory / "client"
			client_dir.mkdir()
			questionnaire = client_lifecycle.questionnaire_file(client_dir, "Questionnaire.pdf")
			questionnaire.parent.mkdir()
			questionnaire.write_bytes(b"%PDF-1.4 questionnaire")
			binary = fake_render_binary(
				directory / "lily-render",
				{
					"lily_type": "client",
					"lily_version": 5,
					"workflow_stage": "engagement",
					"variables": {"Client Full Name": "Jessie Flanagan"},
					"contacts": [],
					"contact_bindings": {},
					"documents": {},
					"estate": {"assets": []},
					"questionnaire_pdf": {"filename": "Questionnaire.pdf", "sha256": "a" * 64},
				},
			)
			output = directory / "output"
			drafting = []

			def fake_chat(api_key, model, messages, max_tokens, timeout, tools=None):
				if tools[0]["function"]["name"] == "replace_text":
					drafting.append(messages)
					if len(drafting) == 1:
						return tool_response(
							"call-1",
							"replace_text",
							{"find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 1},
						)
					return tool_response("call-2", "finish_drafting", {})
				return review_response()

			with (
				patch.object(lily_cli, "resolve_render_binary", return_value=binary),
				patch.object(lily_cli, "render_pdf_pages", side_effect=render_one_page),
				patch.dict("os.environ", {"OLLAMA_API_KEY": "test-key"}),
				patch.object(ollama_agent, "chat", side_effect=fake_chat),
			):
				stdout = io.StringIO()
				with contextlib.redirect_stdout(stdout):
					lily_cli.command_docx_draft_agent(self.ollama_args(base, client_dir, output))
			result = json.loads(stdout.getvalue())
			self.assertTrue(result["approvable"])
			self.assertIn("Jessie Flanagan", drafting[0][1]["content"])
			self.assertFalse(list(client_dir.glob("*.lily")))
			record = json.loads((output / "client-record.lily").read_text())
			self.assertEqual("client", record["lily_type"])
			self.assertEqual("Jessie Flanagan", record["variables"]["Client Full Name"])
			self.assertEqual(
				result["candidate_sha256"],
				docx_edit.sha256(Path(result["candidate"]).read_bytes()),
			)

	def test_ollama_backend_requires_the_questionnaire_pdf(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000060"))
			client_dir = directory / "client"
			client_dir.mkdir()
			stderr = io.StringIO()
			with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
				with self.assertRaises(SystemExit):
					lily_cli.command_docx_draft_agent(self.ollama_args(base, client_dir, directory / "output"))
			self.assertIn("No Questionnaire.pdf", stderr.getvalue())

	def test_ollama_backend_guards_its_generated_client_record(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000060"))
			client_dir = directory / "client"
			client_dir.mkdir()
			questionnaire = client_lifecycle.questionnaire_file(client_dir, "Questionnaire.pdf")
			questionnaire.parent.mkdir()
			questionnaire.write_bytes(b"%PDF-1.4 questionnaire")
			binary = fake_render_binary(
				directory / "lily-render",
				{"lily_type": "client", "lily_version": 5, "variables": {}, "contacts": []},
			)
			output = directory / "output"
			drafting = []

			def tampering_chat(api_key, model, messages, max_tokens, timeout, tools=None):
				if tools[0]["function"]["name"] == "replace_text":
					drafting.append(messages)
					(output / "client-record.lily").write_text('{"lily_type":"client","variables":{}}')
					if len(drafting) == 1:
						return tool_response(
							"call-1",
							"replace_text",
							{"find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 1},
						)
					return tool_response("call-2", "finish_drafting", {})
				return review_response()

			with (
				patch.object(lily_cli, "resolve_render_binary", return_value=binary),
				patch.object(lily_cli, "render_pdf_pages", side_effect=render_one_page),
				patch.dict("os.environ", {"OLLAMA_API_KEY": "test-key"}),
				patch.object(ollama_agent, "chat", side_effect=tampering_chat),
			):
				stderr = io.StringIO()
				with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
					with self.assertRaises(SystemExit):
						lily_cli.command_docx_draft_agent(self.ollama_args(base, client_dir, output))
			self.assertIn("modified the client record", stderr.getvalue())


if __name__ == "__main__":
	unittest.main()
