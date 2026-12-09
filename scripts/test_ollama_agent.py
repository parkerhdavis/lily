# SPDX-License-Identifier: AGPL-3.0-or-later

import copy
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import docx_edit
import ollama_agent
from test_docx_edit import make_docx, paragraph


def write_client(directory: Path, *, pdf: bytes | None = None) -> Path:
	"""Write a client record in the shape the questionnaire importer prints."""
	if pdf is not None:
		(directory / "Questionnaire.pdf").write_bytes(pdf)
	client = {
		"lily_type": "client",
		"lily_version": 5,
		"workflow_stage": "drafting",
		"workflow_waiting_on": "attorney",
		"variables": {
			"Client Full Name": "Jessie Flanagan",
			"Execution City": "Boulder",
			"Client County": "",
		},
		"contacts": [
			{
				"id": "contact-1",
				"full_name": "Jessie Flanagan",
				"first_name": "Jessie",
				"middle_name": "",
				"last_name": "Flanagan",
				"relationship": "Client",
				"phone": "",
				"email": "",
				"address": "",
				"city": "",
				"state": "",
				"zip": "",
			},
			{
				"id": "contact-2",
				"full_name": "Adam Adams",
				"first_name": "Adam",
				"middle_name": "",
				"last_name": "Adams",
				"relationship": "Friend",
				"phone": "",
				"email": "",
				"address": "",
				"city": "",
				"state": "",
				"zip": "",
			},
			{
				"id": "contact-3",
				"full_name": "",
				"first_name": "",
				"middle_name": "",
				"last_name": "",
				"relationship": "",
				"phone": "",
				"email": "",
				"address": "",
				"city": "",
				"state": "",
				"zip": "",
			},
		],
		"contact_bindings": {
			"Personal Representative": {
				"contact_id": "contact-2",
				"values": {"Personal Representative Name": "Adam Adams"},
			}
		},
		"co_client": {
			"first_name": "Jordan",
			"middle_name": "",
			"last_name": "Flanagan",
			"phone": "",
			"email": "",
			"address": "",
		},
		"client_roles": {"b": {"FPOA Agent": {"contact_id": "contact-3"}}},
		"documents": {
			"Old Will.docx": {
				"template_rel_path": "Will.docx",
				"created_at": "2026-01-01T00:00:00Z",
				"modified_at": "2026-01-02T00:00:00Z",
			}
		},
		"required_documents": [{"id": "doc-1", "template_rel_path": "Will.docx", "status": "drafting"}],
		"estate": {"assets": [{"description": "House", "value": "500000"}]},
		"questionnaire_notes": {"Household": "Nothing to report."},
		"questionnaire_pdf": {
			"filename": "Questionnaire.pdf",
			"sha256": docx_edit.sha256(pdf if pdf is not None else b"questionnaire"),
			"imported_at": "2026-01-01T00:00:00Z",
		},
	}
	path = directory / "Client.lily"
	path.write_text(json.dumps(client))
	return path


def tool_turn(*calls: tuple[str, str, dict]) -> dict:
	return {
		"content": "",
		"tool_calls": [
			{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
			for call_id, name, arguments in calls
		],
		"finish_reason": "tool_calls",
		"model": "fake",
		"usage": {},
	}


def review_turn(
	*,
	flags: list[dict] | None = None,
	summary: str = "Reviewed the whole instrument.",
	content_reviewed: bool = True,
	formatting_reviewed: bool = True,
	needs_revision: bool = False,
	corrections: list[str] | None = None,
	call_id: str = "review-call",
) -> dict:
	return tool_turn(
		(
			call_id,
			"submit_review",
			{
				"flags": flags or [],
				"summary": summary,
				"content_reviewed": content_reviewed,
				"formatting_reviewed": formatting_reviewed,
				"needs_revision": needs_revision,
				"corrections": corrections or [],
			},
		)
	)


class FakeOllama:
	"""Record every model call and replay a fixed queue of responses."""

	def __init__(self, responses: list[dict]) -> None:
		self.responses = list(responses)
		self.requests: list[dict] = []

	def __call__(self, api_key, model, messages, max_tokens, timeout, tools=None):
		self.requests.append(
			{
				"api_key": api_key,
				"model": model,
				"max_tokens": max_tokens,
				"tools": tools,
				"messages": copy.deepcopy(messages),
			}
		)
		if not self.responses:
			raise AssertionError("The agent made more model calls than the fixture supplies")
		return self.responses.pop(0)

	def requests_for(self, tool_name: str) -> list[dict]:
		return [
			request
			for request in self.requests
			if request["tools"] and request["tools"][0]["function"]["name"] == tool_name
		]

	def drafting(self) -> list[dict]:
		return self.requests_for("replace_text")

	def reviews(self) -> list[dict]:
		return self.requests_for("submit_review")


def fake_render(pages: int):
	calls = []

	def render(candidate, directory, dpi):
		calls.append((Path(candidate), Path(directory), dpi))
		directory.mkdir(parents=True, exist_ok=True)
		images = []
		for index in range(1, pages + 1):
			image = directory / f"page-{index}.png"
			image.write_bytes(b"fake-png")
			images.append(str(image))
		return {
			"docx": str(candidate),
			"pdf": str(directory / f"{Path(candidate).stem}.pdf"),
			"pages": pages,
			"images": images,
		}

	render.calls = calls
	return render


def tool_payloads(messages: list[dict]) -> dict[str, dict]:
	return {
		message["tool_call_id"]: json.loads(message["content"])
		for message in messages
		if message.get("role") == "tool"
	}


class OllamaAgentTests(unittest.TestCase):
	def run_agent(self, base, client, output, fake, *, pages=1, guidance=None, render=None):
		with (
			patch.object(ollama_agent, "load_api_key", return_value="test-key"),
			patch.object(ollama_agent, "chat", fake),
		):
			return ollama_agent.run_ollama_agent(
				base,
				client,
				guidance or [],
				output,
				ollama_agent.DEFAULT_MODEL,
				30,
				render or fake_render(pages),
			)

	def test_incremental_tool_calls_draft_then_a_fresh_review_covers_every_page(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(
				base,
				paragraph("JOHN DOE", "00000070") + paragraph("Signed on November 15, 2026.", "00000071"),
				header="JOHN DOE",
			)
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(("call-1", "replace_text", {"find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 2})),
					tool_turn(("call-2", "replace_text", {"find": "November 15, 2026", "replace": "", "expected": 1})),
					tool_turn(("call-3", "finish_drafting", {"summary": "Filled the name and cleared the sample date."})),
					review_turn(summary="The instrument is complete and every page is clean."),
				]
			)
			prompt = self.run_agent(base, client, output, fake, pages=2)

			candidate = output / "candidate.docx"
			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual("docx-edit-script", edits["lily_type"])
			self.assertEqual(1, edits["version"])
			self.assertEqual(["replace_text", "replace_text"], [edit["op"] for edit in edits["edits"]])
			self.assertEqual([2, 1], [edit["expected"] for edit in edits["edits"]])

			reproduced = directory / "reproduced.docx"
			docx_edit.apply_edits(base, reproduced, output / "edits.json")
			self.assertEqual(candidate.read_bytes(), reproduced.read_bytes())

			snapshot = ollama_agent.template_snapshot(candidate)
			self.assertEqual(2, snapshot.count("JESSIE FLANAGAN"))
			self.assertNotIn("November 15, 2026", snapshot)

			report = json.loads((output / "edit-report.json").read_text())
			self.assertTrue(report["fidelity"]["ok"])
			self.assertEqual([2, 1], [operation["replacements"] for operation in report["operations"]])
			self.assertEqual(docx_edit.sha256(candidate.read_bytes()), report["candidate_sha256"])

			review = json.loads((output / "review.json").read_text())
			self.assertEqual("docx-agent-review", review["lily_type"])
			self.assertEqual(1, review["version"])
			self.assertEqual(docx_edit.sha256(candidate.read_bytes()), review["candidate_sha256"])
			self.assertTrue(review["content_reviewed"])
			self.assertTrue(review["formatting_reviewed"])
			self.assertEqual(["page-1.png", "page-2.png"], review["reviewed_pages"])
			self.assertEqual([], json.loads((output / "flags.json").read_text()))
			self.assertEqual("The instrument is complete and every page is clean.\n", (output / "summary.md").read_text())
			self.assertEqual(prompt, (output / "agent-prompt.md").read_text())
			self.assertIn("Lily's document editor", prompt)
			self.assertNotIn("base64", prompt)

			drafting = fake.drafting()
			reviews = fake.reviews()
			self.assertEqual(3, len(drafting))
			self.assertEqual(1, len(reviews))
			self.assertTrue(all(request["max_tokens"] == 8192 for request in fake.requests))
			self.assertTrue(
				all(
					isinstance(message["content"], str)
					for request in drafting
					for message in request["messages"]
				)
			)
			second = tool_payloads(drafting[1]["messages"])
			self.assertTrue(second["call-1"]["ok"])
			self.assertEqual(2, second["call-1"]["operation"]["replacements"])
			third = tool_payloads(drafting[2]["messages"])
			self.assertTrue(third["call-2"]["ok"])
			self.assertEqual(1, third["call-2"]["operation"]["replacements"])
			self.assertEqual(2, third["call-2"]["operations"])

			recorded = json.loads((output / "ollama-review-1-1-request.json").read_text())
			self.assertEqual(2, len(recorded[-1]["content"]))
			self.assertEqual(
				{"type": "image_url", "image_url": {"url": "<embedded page image>"}},
				recorded[-1]["content"][0],
			)
			self.assertNotIn("data:image/png", (output / "ollama-review-1-1-request.json").read_text())

	def test_a_rejected_operation_is_corrected_through_its_own_tool_response(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(("call-bad", "replace_text", {"find": "JOHN DOE", "replace": "JESSIE", "expected": 2})),
					tool_turn(("call-good", "replace_text", {"find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 1})),
					tool_turn(("call-done", "finish_drafting", {})),
					review_turn(),
				]
			)
			self.run_agent(base, client, output, fake)

			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual(1, len(edits["edits"]))
			self.assertEqual("JESSIE FLANAGAN", edits["edits"][0]["replace"])
			self.assertEqual(1, edits["edits"][0]["expected"])

			drafting = fake.drafting()
			rejected = tool_payloads(drafting[1]["messages"])["call-bad"]
			self.assertFalse(rejected["ok"])
			self.assertIn("expected 2 replacement(s), found 1", rejected["error"])
			assistant = drafting[1]["messages"][2]
			self.assertEqual("assistant", assistant["role"])
			self.assertEqual("call-bad", assistant["tool_calls"][0]["id"])
			self.assertEqual("replace_text", assistant["tool_calls"][0]["function"]["name"])

			snapshot = ollama_agent.template_snapshot(output / "candidate.docx")
			self.assertEqual(1, snapshot.count("JESSIE FLANAGAN"))
			self.assertIn("[00000070] JESSIE FLANAGAN", snapshot)

	def test_expected_accepts_a_numeric_string_without_rejecting_the_edit(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			output = directory / "output"
			session = ollama_agent.DraftSession(base, output, directory / "Will Snippets")
			try:
				result = session.replace_text({
					"find": "JOHN DOE",
					"replace": "JESSIE FLANAGAN",
					"expected": "1",
				})
				self.assertTrue(result["ok"])
				self.assertEqual(1, session.operations[0]["expected"])
				self.assertIn("JESSIE FLANAGAN", ollama_agent.template_snapshot(session.candidate))
				session.finalize()
			finally:
				session.cleanup()

	def test_snippet_directory_drops_an_optional_template_suffix(self) -> None:
		self.assertEqual(
			"GPOA Snippets",
			ollama_agent.snippet_directory(Path("/templates/GPOA Template.docx")).name,
		)
		self.assertEqual(
			"Will Snippets",
			ollama_agent.snippet_directory(Path("/templates/Will.docx")).name,
		)

	def test_sidecar_instructions_travel_with_the_explicit_guidance(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			(directory / "Will.instructions.md").write_text("SIDECAR: keep the boilerplate clause.")
			explicit = directory / "scope.md"
			explicit.write_text("SCOPE: draft only the Will.")
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama([tool_turn(("call-done", "finish_drafting", {})), review_turn()])
			self.run_agent(base, client, output, fake, guidance=[explicit])

			context = fake.drafting()[0]["messages"][1]["content"]
			self.assertIn("SIDECAR: keep the boilerplate clause.", context)
			self.assertIn("SCOPE: draft only the Will.", context)
			self.assertLess(context.index("scope.md"), context.index("Will.instructions.md"))

			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual([], edits["edits"])
			self.assertTrue((output / "candidate.docx").is_file())
			self.assertEqual([], json.loads((output / "flags.json").read_text()))

	def test_snippet_tools_stay_inside_the_base_snippet_library(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("ARTICLE III", "00000010"))
			snippets = directory / "Will Snippets"
			snippets.mkdir()
			approved = snippets / "Approved Clause.docx"
			make_docx(approved, paragraph("Approved residue clause.", "00000021"))
			make_docx(directory / "Outside.docx", paragraph("Outside the library.", "00000022"))
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(("call-list", "read_snippet", {})),
					tool_turn(("call-escape", "insert_snippet", {"after": {"anchor": "ARTICLE III"}, "snippet": "../Outside.docx"})),
					tool_turn(("call-absolute", "insert_snippet", {"after": {"anchor": "ARTICLE III"}, "snippet": str(directory / "Outside.docx")})),
					tool_turn(("call-insert", "insert_snippet", {"after": {"anchor": "ARTICLE III"}, "snippet": "Approved Clause"})),
					tool_turn(("call-done", "finish_drafting", {})),
					review_turn(),
				]
			)
			self.run_agent(base, client, output, fake)

			drafting = fake.drafting()
			listed = tool_payloads(drafting[1]["messages"])["call-list"]
			self.assertTrue(listed["ok"])
			self.assertEqual(["Approved Clause.docx"], listed["snippets"])
			escaped = tool_payloads(drafting[3]["messages"])["call-escape"]
			self.assertFalse(escaped["ok"])
			self.assertIn("outside the approved snippet library", escaped["error"])
			absolute = tool_payloads(drafting[3]["messages"])["call-absolute"]
			self.assertFalse(absolute["ok"])
			self.assertIn("relative to the approved snippet library", absolute["error"])

			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual(1, len(edits["edits"]))
			self.assertEqual("insert_snippet", edits["edits"][0]["op"])
			self.assertEqual(str(approved.resolve()), edits["edits"][0]["snippet"])
			with zipfile.ZipFile(output / "candidate.docx") as archive:
				document = archive.read("word/document.xml").decode()
			self.assertEqual(
				["ARTICLE III", "Approved residue clause."],
				[paragraph.text for paragraph in docx_edit.parse_paragraphs(document)],
			)

	def test_generated_client_record_needs_no_pdf_beside_it_and_keeps_only_drafting_fields(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			client = write_client(directory)
			self.assertFalse((directory / "Questionnaire.pdf").exists())
			self.assertEqual(
				{"variables", "contacts", "contact_bindings", "co_client", "client_roles"},
				set(ollama_agent.load_client_facts(client)),
			)

	def test_client_facts_drop_document_history_and_keep_bound_contact_ids(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			client = write_client(directory)
			facts = ollama_agent.load_client_facts(client)

			self.assertEqual(
				{"variables", "contacts", "contact_bindings", "co_client", "client_roles"},
				set(facts),
			)
			for dropped in ("documents", "required_documents", "estate", "questionnaire_pdf", "workflow_stage"):
				self.assertNotIn(dropped, facts)
			self.assertNotIn("Client County", facts["variables"])
			self.assertIn({"id": "contact-3"}, facts["contacts"])
			self.assertEqual("contact-2", facts["contact_bindings"]["Personal Representative"]["contact_id"])
			self.assertEqual({"first_name": "Jordan", "last_name": "Flanagan"}, facts["co_client"])
			self.assertEqual("contact-3", facts["client_roles"]["b"]["FPOA Agent"]["contact_id"])

			output = directory / "output"
			fake = FakeOllama([tool_turn(("call-done", "finish_drafting", {})), review_turn()])
			self.run_agent(base, client, output, fake)
			context = fake.drafting()[0]["messages"][1]["content"]
			self.assertIn("Jessie Flanagan", context)
			self.assertNotIn("Old Will.docx", context)
			self.assertNotIn("500000", context)
			self.assertNotIn("questionnaire_pdf", context)

	def test_an_operation_that_the_base_cannot_reproduce_is_rejected(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("ARTICLE III", "00000010"))
			snippets = directory / "Will Snippets"
			snippets.mkdir()
			make_docx(snippets / "Clause.docx", paragraph("Approved residue clause.", "00000021"))
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(("call-insert", "insert_snippet", {"after": {"anchor": "ARTICLE III"}, "snippet": "Clause.docx"})),
					tool_turn(("call-edit-inside", "replace_text", {"find": "residue", "replace": "residuary", "expected": 1})),
					tool_turn(("call-done", "finish_drafting", {})),
					review_turn(),
				]
			)
			self.run_agent(base, client, output, fake)

			rejected = tool_payloads(fake.drafting()[2]["messages"])["call-edit-inside"]
			self.assertFalse(rejected["ok"])
			self.assertIn("applies every text replacement before its inserts", rejected["error"])
			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual(["insert_snippet"], [edit["op"] for edit in edits["edits"]])
			snapshot = ollama_agent.template_snapshot(output / "candidate.docx")
			self.assertIn("Approved residue clause.", snapshot)

	def test_repeat_paragraph_extends_a_people_roster_with_a_fourth_row(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Trust.docx"
			make_docx(
				base,
				paragraph("ARTICLE IV", "00000080", align="center")
				+ paragraph("First: ADAM ADAMS", "00000081", align="left", marks='<w:u w:val="single"/>')
				+ paragraph("Second: CAROL CLARK", "00000082", align="left", marks='<w:u w:val="single"/>')
				+ paragraph("Third: DAVID JONES", "00000083", align="left", marks='<w:u w:val="single"/>'),
			)
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(
						(
							"call-repeat",
							"repeat_paragraph",
							{
								"source": {"anchor": "Third: DAVID JONES"},
								"after": {"para_id": "00000083"},
								"text": "Fourth: EVAN EVANS",
							},
						)
					),
					tool_turn(("call-done", "finish_drafting", {"summary": "Extended the roster to four people."})),
					review_turn(),
				]
			)
			self.run_agent(base, client, output, fake)

			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual(["repeat_paragraph"], [edit["op"] for edit in edits["edits"]])
			self.assertEqual({"anchor": "Third: DAVID JONES"}, edits["edits"][0]["source"])
			self.assertEqual({"para_id": "00000083"}, edits["edits"][0]["after"])
			self.assertEqual("Fourth: EVAN EVANS", edits["edits"][0]["text"])

			candidate = output / "candidate.docx"
			reproduced = directory / "reproduced.docx"
			docx_edit.apply_edits(base, reproduced, output / "edits.json")
			self.assertEqual(candidate.read_bytes(), reproduced.read_bytes())

			with zipfile.ZipFile(candidate) as archive:
				document = archive.read("word/document.xml").decode()
			paragraphs = docx_edit.parse_paragraphs(document)
			self.assertEqual(
				[
					"ARTICLE IV",
					"First: ADAM ADAMS",
					"Second: CAROL CLARK",
					"Third: DAVID JONES",
					"Fourth: EVAN EVANS",
				],
				[paragraph.text for paragraph in paragraphs],
			)
			fourth = document[paragraphs[4].start : paragraphs[4].end]
			self.assertIn('<w:u w:val="single"/>', fourth)
			self.assertNotIn("w14:", fourth)

			report = json.loads((output / "edit-report.json").read_text())
			self.assertTrue(report["fidelity"]["ok"])
			self.assertEqual(1, len(report["inserted"]))
			self.assertEqual("Fourth: EVAN EVANS", report["inserted"][0]["text"])
			self.assertEqual("00000083", report["inserted"][0]["source_para_id"])
			self.assertTrue(tool_payloads(fake.drafting()[1]["messages"])["call-repeat"]["ok"])

			drafting = fake.drafting()
			offered = {tool["function"]["name"]: tool for tool in drafting[0]["tools"]}
			self.assertIn("repeat_paragraph", offered)
			source = offered["repeat_paragraph"]["function"]["parameters"]["properties"]["source"]
			self.assertEqual(["anchor", "para_id"], sorted(source["properties"]))
			required = offered["repeat_paragraph"]["function"]["parameters"]["required"]
			self.assertEqual(["after", "source", "text"], sorted(required))
			prompt = (output / "agent-prompt.md").read_text()
			self.assertIn("Ordered people lists are never capped", prompt)
			self.assertIn("children, beneficiaries, recipients, grantors, grantees", prompt)
			self.assertIn("compound pattern", prompt)

	def test_repeat_paragraph_rejects_a_non_plain_source_and_text_a_later_edit_targets(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Trust.docx"
			make_docx(
				base,
				paragraph("ARTICLE IV", "00000080")
				+ '<w:p w14:paraId="00000081"><w:r><w:drawing r:embed="rId4"/></w:r>'
				'<w:r><w:t>A sample seal.</w:t></w:r></w:p>'
				+ paragraph("Third: DAVID JONES", "00000082"),
			)
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(
						(
							"call-drawing",
							"repeat_paragraph",
							{
								"source": {"para_id": "00000081"},
								"after": {"para_id": "00000080"},
								"text": "Fourth: EVAN EVANS",
							},
						)
					),
					tool_turn(
						(
							"call-no-text",
							"repeat_paragraph",
							{"source": {"anchor": "Third: DAVID JONES"}, "after": {"para_id": "00000080"}},
						)
					),
					tool_turn(
						(
							"call-repeat",
							"repeat_paragraph",
							{
								"source": {"anchor": "Third: DAVID JONES"},
								"after": {"anchor": "Third: DAVID JONES"},
								"text": "Fourth: EVAN EVANS",
							},
						)
					),
					tool_turn(("call-edit-row", "replace_text", {"find": "EVAN EVANS", "replace": "EVAN E. EVANS", "expected": 1})),
					tool_turn(("call-done", "finish_drafting", {})),
					review_turn(),
				]
			)
			self.run_agent(base, client, output, fake)

			drafting = fake.drafting()
			drawing = tool_payloads(drafting[1]["messages"])["call-drawing"]
			self.assertFalse(drawing["ok"])
			self.assertIn("relationship", drawing["error"])
			missing = tool_payloads(drafting[2]["messages"])["call-no-text"]
			self.assertFalse(missing["ok"])
			self.assertIn("complete final text", missing["error"])
			repeated = tool_payloads(drafting[3]["messages"])["call-repeat"]
			self.assertTrue(repeated["ok"])
			self.assertEqual(1, repeated["operation"]["paragraphs_inserted"])
			rejected = tool_payloads(drafting[4]["messages"])["call-edit-row"]
			self.assertFalse(rejected["ok"])
			self.assertIn("applies every text replacement before its inserts", rejected["error"])

			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual(["repeat_paragraph"], [edit["op"] for edit in edits["edits"]])
			snapshot = ollama_agent.template_snapshot(output / "candidate.docx")
			self.assertIn("[no-para-id] Fourth: EVAN EVANS", snapshot)
			self.assertNotIn("EVAN E. EVANS", snapshot)

	def test_review_revision_resumes_editing_and_a_fresh_reviewer_returns(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(("call-1", "replace_text", {"find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 1})),
					tool_turn(("call-done-1", "finish_drafting", {})),
					review_turn(
						flags=[{"severity": "error", "message": "The client's middle initial is missing."}],
						summary="One correction is required on page 1.",
						needs_revision=True,
						corrections=["Replace 'JESSIE FLANAGAN' with 'JESSIE C. FLANAGAN'."],
					),
					tool_turn(("call-2", "replace_text", {"find": "JESSIE FLANAGAN", "replace": "JESSIE C. FLANAGAN", "expected": 1})),
					tool_turn(("call-done-2", "finish_drafting", {})),
					review_turn(summary="The corrected instrument is complete."),
				]
			)
			render = fake_render(2)
			self.run_agent(base, client, output, fake, render=render)

			drafting = fake.drafting()
			reviews = fake.reviews()
			self.assertEqual(4, len(drafting))
			self.assertEqual(2, len(reviews))
			self.assertEqual(3, len(reviews[0]["messages"]))
			self.assertEqual(3, len(reviews[1]["messages"]))
			self.assertEqual(2, len(render.calls))
			self.assertNotEqual(render.calls[0][1], render.calls[1][1])

			revision = drafting[2]["messages"][-1]
			self.assertEqual("user", revision["role"])
			self.assertIsInstance(revision["content"], str)
			self.assertIn("Replace 'JESSIE FLANAGAN' with 'JESSIE C. FLANAGAN'.", revision["content"])
			self.assertIn("The client's middle initial is missing.", revision["content"])
			self.assertNotIn("data:image/png", json.dumps(drafting[2]["messages"]))

			edits = json.loads((output / "edits.json").read_text())
			self.assertEqual(["replace_text", "replace_text"], [edit["op"] for edit in edits["edits"]])
			self.assertEqual("JESSIE C. FLANAGAN", edits["edits"][1]["replace"])
			snapshot = ollama_agent.template_snapshot(output / "candidate.docx")
			self.assertIn("JESSIE C. FLANAGAN", snapshot)
			review = json.loads((output / "review.json").read_text())
			self.assertEqual(docx_edit.sha256((output / "candidate.docx").read_bytes()), review["candidate_sha256"])
			self.assertEqual(["page-1.png", "page-2.png"], review["reviewed_pages"])
			self.assertEqual("The corrected instrument is complete.\n", (output / "summary.md").read_text())

	def test_review_must_state_corrections_when_it_needs_revision(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			client = write_client(directory)
			output = directory / "output"
			fake = FakeOllama(
				[
					tool_turn(("call-done", "finish_drafting", {})),
					review_turn(needs_revision=True, corrections=[]),
					review_turn(),
				]
			)
			self.run_agent(base, client, output, fake)

			reviews = fake.reviews()
			self.assertEqual(2, len(reviews))
			rejected = tool_payloads(reviews[1]["messages"])["review-call"]
			self.assertFalse(rejected["ok"])
			self.assertIn("corrections must say what the editor has to change", rejected["error"])
			self.assertTrue((output / "review.json").is_file())

	def test_no_tool_call_is_corrected_twice_then_stops(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "Will.docx"
			make_docx(base, paragraph("JOHN DOE", "00000070"))
			client = write_client(directory)
			silent = {"content": "I have drafted the document.", "tool_calls": [], "finish_reason": "stop", "model": "fake", "usage": {}}
			fake = FakeOllama([silent, silent, silent])
			with self.assertRaisesRegex(ValueError, "no tool call after two corrections"):
				self.run_agent(base, client, directory / "output", fake)
			self.assertEqual(3, len(fake.requests))
			messages = fake.drafting()[1]["messages"]
			self.assertEqual("user", messages[-1]["role"])
			self.assertIn("You did not call a tool.", messages[-1]["content"])

	def test_person_names_must_be_uppercase_in_drafting_and_review(self) -> None:
		self.assertIn("Every client or contact person's name must be uppercase", ollama_agent.SYSTEM_PROMPT)
		self.assertIn("a mixed-case person name is an error requiring revision", ollama_agent.REVIEW_PROMPT)
		self.assertIn("call finish_drafting immediately", ollama_agent.SYSTEM_PROMPT)
		self.assertIn("already blank needs no operation", ollama_agent.SYSTEM_PROMPT)
		self.assertIn("Julie Davis Ratner, Notary Public", ollama_agent.SYSTEM_PROMPT)
		self.assertIn("My commission expires: April 16, 2028", ollama_agent.REVIEW_PROMPT)

	def test_chat_uses_low_reasoning_by_default_and_sends_tools(self) -> None:
		class Response:
			def __enter__(self):
				return self

			def __exit__(self, *args):
				return False

			def read(self):
				return json.dumps(
					{
						"model": "deepseek-v4.1-flash:1017",
						"choices": [
							{
								"message": {
									"content": "",
									"tool_calls": [
										{
											"id": "abc",
											"type": "function",
											"function": {
												"name": "replace_text",
												"arguments": '{"find": "A", "replace": "B", "expected": 1}',
											},
										}
									],
								},
								"finish_reason": "tool_calls",
							}
						],
						"usage": {"completion_tokens": 12},
					}
				).encode()

		captured = {}

		def open_fake(request, timeout):
			captured["payload"] = json.loads(request.data)
			return Response()

		with patch("urllib.request.urlopen", side_effect=open_fake):
			result = ollama_agent.chat(
				"key", ollama_agent.DEFAULT_MODEL, [], 8192, 30, ollama_agent.DRAFTING_TOOLS
			)
		self.assertEqual("deepseek-v4.1-flash:1017", captured["payload"]["model"])
		self.assertEqual("low", captured["payload"]["reasoning_effort"])
		self.assertEqual(8192, captured["payload"]["max_tokens"])
		self.assertEqual(ollama_agent.DRAFTING_TOOLS, captured["payload"]["tools"])
		self.assertNotIn("response_format", captured["payload"])
		self.assertEqual("", result["content"])
		self.assertEqual("tool_calls", result["finish_reason"])
		self.assertEqual("replace_text", result["tool_calls"][0]["function"]["name"])

		with patch("urllib.request.urlopen", side_effect=open_fake):
			ollama_agent.chat("key", "deepseek-v4.1-flash:1017#max", [], 8192, 30, ollama_agent.DRAFTING_TOOLS)
		self.assertEqual("max", captured["payload"]["reasoning_effort"])

	def test_the_environment_key_wins_and_the_settings_key_is_the_fallback(self) -> None:
		with patch.dict("os.environ", {"OLLAMA_API_KEY": "dedicated-key"}):
			with patch.object(
				ollama_agent.lily_settings,
				"try_read_settings",
				return_value={"ollama_api_key": "settings-key"},
			):
				with patch("subprocess.check_output", side_effect=AssertionError("no subprocess is allowed")):
					self.assertEqual("dedicated-key", ollama_agent.load_api_key())
		with patch.dict("os.environ", {}, clear=True):
			with patch.object(
				ollama_agent.lily_settings,
				"try_read_settings",
				return_value={"ollama_api_key": "settings-key"},
			):
				self.assertEqual("settings-key", ollama_agent.load_api_key())
		with patch.dict("os.environ", {}, clear=True):
			with patch.object(
				ollama_agent.lily_settings, "try_read_settings", return_value={}
			):
				with self.assertRaisesRegex(ValueError, "OLLAMA_API_KEY"):
					ollama_agent.load_api_key()


class ReviewSplitTests(unittest.TestCase):
	def test_a_truncated_review_is_split_across_page_groups(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "base.docx"
			candidate = directory / "candidate.docx"
			make_docx(base, paragraph("JOHN DOE", "00000060"))
			make_docx(candidate, paragraph("JESSIE FLANAGAN", "00000060"))
			images = []
			for index in range(1, 5):
				image = directory / f"page-{index}.png"
				image.write_bytes(b"fake-png")
				images.append(str(image))
			layout = {"pages": 4, "images": images}
			seen: list[int] = []

			def fake_chat(api_key, model, messages, max_tokens, timeout, tools=None):
				images = [part for part in messages[-1]["content"] if part.get("type") == "image_url"]
				seen.append(len(images))
				if len(images) > 2:
					return {"content": "", "tool_calls": [], "finish_reason": "length", "model": "fake", "usage": {}}
				return review_turn(
					flags=[{"severity": "warning", "message": f"Checked {len(images)} pages."}],
					summary=f"Reviewed {len(images)} pages.",
				)

			transcript: list[str] = []
			with patch.object(ollama_agent, "chat", side_effect=fake_chat):
				review = ollama_agent.run_review(
					"test-key", "fake-model", base, candidate, {}, "", [], layout, directory, 30, transcript, 1
				)
			self.assertEqual([4, 2, 2], seen)
			self.assertTrue(review["content_reviewed"])
			self.assertTrue(review["formatting_reviewed"])
			self.assertEqual("Reviewed 2 pages.\n\nReviewed 2 pages.", review["summary"])
			self.assertEqual(2, len(review["flags"]))
			# The truncated full-document attempt plus the two halves it split into.
			self.assertEqual(3, len([line for line in transcript if line.startswith("# Review 1")]))


if __name__ == "__main__":
	unittest.main()
