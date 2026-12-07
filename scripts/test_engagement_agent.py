# SPDX-License-Identifier: AGPL-3.0-or-later

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import engagement_agent
import ollama_agent

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def make_client(root: Path) -> Path:
	client = root / "Client"
	(client / engagement_agent.ENGAGEMENT_DIRECTORY).mkdir(parents=True)
	return client


def write_evidence(client: Path, name: str, text: str) -> Path:
	path = client / engagement_agent.ENGAGEMENT_DIRECTORY / name
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	return path


def valid_submission() -> dict:
	return {
		"signed_engagement": True,
		"payment_received": True,
		"signing_date": "2026-12-02",
		"sources": {
			"signed_engagement": [
				{
					"file": "Engagement Letter.md",
					"kind": "signature",
					"quote": "Signed by Jessie Flanagan",
				}
			],
			"payment_received": [
				{
					"file": "Receipt.md",
					"kind": "payment",
					"quote": "Paid in full by check",
				}
			],
			"signing_date": [
				{
					"file": "Appointment.md",
					"kind": "schedule",
					"quote": "Signing appointment on December 2, 2026",
				}
			],
		},
		"review": [],
	}


def write_evidence_set(client: Path) -> None:
	write_evidence(
		client,
		"Engagement Letter.md",
		"# Engagement Letter\n\nFee: $3,500. Signed by Jessie Flanagan.\n",
	)
	write_evidence(client, "Receipt.md", "# Receipt\n\nPaid in full by check on December 2.\n")
	write_evidence(
		client,
		"Appointment.md",
		"# Appointment\n\nSigning appointment on December 2, 2026 at 10:00.\n",
	)


def model_response(arguments: dict) -> dict:
	return {
		"content": "",
		"tool_calls": [
			{
				"id": "call-1",
				"type": "function",
				"function": {
					"name": "submit_engagement",
					"arguments": json.dumps(arguments),
				},
			}
		],
		"finish_reason": "tool_calls",
		"model": "mock",
		"usage": {},
	}


def run_with(responses, client: Path) -> tuple[dict, object]:
	with (
		patch.object(ollama_agent, "chat", side_effect=responses) as chat,
		patch.object(ollama_agent, "load_api_key", return_value="test-key"),
		patch(
			"urllib.request.urlopen",
			side_effect=AssertionError("tests must not touch the network"),
		),
	):
		result = engagement_agent.run_engagement_agent(client)
	return result, chat


class ReadinessTests(unittest.TestCase):
	def test_readiness_needs_both_facts_a_valid_date_and_no_review(self):
		record = {
			"signed_engagement": True,
			"payment_received": True,
			"signing_date": "2026-12-02",
			"review": [],
		}
		self.assertTrue(engagement_agent.engagement_ready(record))

		for change in (
			{"signed_engagement": False},
			{"payment_received": False},
			{"signing_date": ""},
			{"signing_date": "2026-13-02"},
			{"signing_date": "12/02/2026"},
			{"review": [{"note": "The receipt is from another matter."}]},
		):
			broken = {**record, **change}
			self.assertFalse(
				engagement_agent.engagement_ready(broken),
				f"{change} should not be ready",
			)
		self.assertFalse(engagement_agent.engagement_ready(None))
		self.assertFalse(engagement_agent.engagement_ready([]))

	def test_no_model_call_is_needed_to_read_readiness(self):
		with patch.object(ollama_agent, "chat") as chat:
			self.assertTrue(
				engagement_agent.engagement_ready(
					{
						"signed_engagement": True,
						"payment_received": True,
						"signing_date": "2026-12-02",
						"review": [],
					}
				)
			)
		chat.assert_not_called()


class SubmissionValidationTests(unittest.TestCase):
	evidence = {"Engagement Letter.md", "Receipt.md", "Appointment.md"}

	def test_a_complete_submission_is_accepted(self):
		cleaned = engagement_agent.validate_submission(valid_submission(), self.evidence)
		self.assertTrue(cleaned["signed_engagement"])
		self.assertEqual("2026-12-02", cleaned["signing_date"])

	def test_a_signature_claim_needs_signature_evidence(self):
		submission = valid_submission()
		submission["sources"]["signed_engagement"] = [
			{
				"file": "Engagement Letter.md",
				"kind": "other",
				"quote": "Please remit the fee of $3,500.",
			}
		]
		with self.assertRaisesRegex(ValueError, "signature evidence"):
			engagement_agent.validate_submission(submission, self.evidence)

	def test_payment_claim_needs_payment_evidence_not_fee_terms(self):
		submission = valid_submission()
		submission["sources"]["payment_received"] = [
			{
				"file": "Engagement Letter.md",
				"kind": "other",
				"quote": "The flat fee is $3,500, payable on signing.",
			}
		]
		with self.assertRaisesRegex(ValueError, "payment evidence"):
			engagement_agent.validate_submission(submission, self.evidence)

	def test_a_completed_check_scan_counts_as_payment_evidence(self):
		evidence = self.evidence | {"Completed Check.png"}
		submission = valid_submission()
		submission["sources"]["payment_received"] = [
			{
				"file": "Completed Check.png",
				"page": 1,
				"kind": "payment",
				"quote": "Check 1042 for $3,500.00, signed and endorsed",
			}
		]
		cleaned = engagement_agent.validate_submission(submission, evidence)
		self.assertTrue(cleaned["payment_received"])
		self.assertEqual(
			"Completed Check.png",
			cleaned["sources"]["payment_received"][0]["file"],
		)

	def test_a_blank_check_does_not_count_as_payment(self):
		payment_field = engagement_agent.SUBMIT_TOOL["function"]["parameters"]["properties"][
			"payment_received"
		]["description"]
		self.assertIn("blank check", engagement_agent.SYSTEM_PROMPT)
		self.assertIn("completed check", engagement_agent.SYSTEM_PROMPT)
		self.assertIn("blank check", payment_field)
		submission = valid_submission()
		submission["sources"]["payment_received"] = [
			{
				"file": "Engagement Letter.md",
				"kind": "other",
				"quote": "An unsigned blank check is enclosed for the client to complete.",
			}
		]
		with self.assertRaisesRegex(ValueError, "completed or canceled check"):
			engagement_agent.validate_submission(submission, self.evidence)

	def test_prompt_distinguishes_the_future_signing_appointment_and_electronic_signature(self):
		prompt = engagement_agent.SYSTEM_PROMPT
		self.assertIn("confirmed future appointment", prompt)
		self.assertIn("not when the client signed the engagement letter", prompt)
		self.assertIn("typed or electronic signature", prompt)
		self.assertIn("solely because a signature is electronic", prompt)
		self.assertGreaterEqual(engagement_agent.MAX_TOKENS, 8192)

	def test_signing_date_needs_scheduling_evidence_not_the_letter_date(self):
		submission = valid_submission()
		submission["sources"]["signing_date"] = [
			{
				"file": "Engagement Letter.md",
				"kind": "signature",
				"quote": "Dated December 2, 2026.",
			}
		]
		with self.assertRaisesRegex(ValueError, "scheduling or logistics"):
			engagement_agent.validate_submission(submission, self.evidence)

	def test_evidence_must_name_a_supplied_file(self):
		submission = valid_submission()
		submission["sources"]["signed_engagement"][0]["file"] = "Somewhere Else.pdf"
		with self.assertRaisesRegex(ValueError, "was not supplied"):
			engagement_agent.validate_submission(submission, self.evidence)

	def test_a_page_image_needs_a_page_number(self):
		evidence = {"Signed Letter.pdf"}
		submission = valid_submission()
		submission["sources"]["signed_engagement"] = [
			{"file": "Signed Letter.pdf", "kind": "signature", "quote": "Signature"}
		]
		submission["sources"]["payment_received"] = []
		submission["sources"]["signing_date"] = []
		submission["signed_engagement"] = True
		submission["payment_received"] = False
		submission["signing_date"] = ""
		with self.assertRaisesRegex(ValueError, "page number"):
			engagement_agent.validate_submission(submission, evidence)


class AgentRunTests(unittest.TestCase):
	def test_no_evidence_writes_a_review_record_without_the_model(self):
		with tempfile.TemporaryDirectory() as root:
			client = make_client(Path(root))
			with patch.object(ollama_agent, "chat") as chat:
				with patch(
					"urllib.request.urlopen",
					side_effect=AssertionError("tests must not touch the network"),
				):
					result = engagement_agent.run_engagement_agent(client)
			chat.assert_not_called()
			self.assertEqual("no_evidence", result["status"])
			self.assertFalse(result["ready"])
			record = json.loads(
				(client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement.json").read_text()
			)
			self.assertEqual(1, record["schema_version"])
			self.assertTrue(record["review"])
			self.assertEqual([], record["source_files"])
			view = (client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement Review.md").read_text()
			self.assertIn("Ready to draft: No", view)

	def test_missing_and_ambiguous_evidence_stays_in_review(self):
		with tempfile.TemporaryDirectory() as root:
			client = make_client(Path(root))
			write_evidence(client, "Engagement Letter.md", "Fee: $3,500. Please remit.\n")
			submission = {
				"signed_engagement": False,
				"payment_received": False,
				"signing_date": "",
				"sources": {
					"signed_engagement": [],
					"payment_received": [],
					"signing_date": [],
				},
				"review": [
					{
						"field": "signed_engagement",
						"note": "The letter has no signature.",
					},
					{
						"field": "payment_received",
						"note": "The letter asks for a fee but no receipt is present.",
					},
				],
			}
			result, chat = run_with([model_response(submission)], client)
			self.assertEqual(1, chat.call_count)
			self.assertFalse(result["ready"])
			record = json.loads(
				(client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement.json").read_text()
			)
			self.assertEqual(3, len(record["review"]))
			fields = {item["field"] for item in record["review"]}
			self.assertEqual(
				{"signed_engagement", "payment_received", "signing_date"}, fields
			)
			view = (client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement Review.md").read_text()
			self.assertIn("No scheduling or logistics evidence", view)

	def test_a_complete_reading_writes_a_ready_record_and_view(self):
		with tempfile.TemporaryDirectory() as root:
			client = make_client(Path(root))
			write_evidence_set(client)
			result, chat = run_with([model_response(valid_submission())], client)
			self.assertEqual(1, chat.call_count)
			self.assertTrue(result["ready"])
			record = json.loads(
				(client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement.json").read_text()
			)
			self.assertEqual(3, len(record["source_files"]))
			self.assertEqual("2026-12-02", record["signing_date"])
			view = (client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement Review.md").read_text()
			self.assertIn("Ready to draft: Yes", view)
			self.assertIn("December 2, 2026", view)
			self.assertIn("Signed by Jessie Flanagan", view)

	def test_unchanged_fingerprints_preserve_an_attorney_edit(self):
		with tempfile.TemporaryDirectory() as root:
			client = make_client(Path(root))
			write_evidence_set(client)
			run_with([model_response(valid_submission())], client)
			record_path = client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement.json"
			edited = json.loads(record_path.read_text())
			edited["payment_received"] = False
			edited["review"] = [
				{"field": "payment_received", "note": "The firm has no receipt on file."}
			]
			record_path.write_text(json.dumps(edited, indent=4) + "\n")
			before = record_path.read_bytes()

			with (
				patch.object(
					ollama_agent,
					"chat",
					side_effect=AssertionError("an unchanged reading must not call the model"),
				),
				patch.object(ollama_agent, "load_api_key", return_value="test-key"),
			):
				result = engagement_agent.run_engagement_agent(client)

			self.assertEqual("unchanged", result["status"])
			self.assertFalse(result["ready"])
			self.assertEqual(before, record_path.read_bytes())
			view = (client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement Review.md").read_text()
			self.assertIn("Payment received: No", view)
			self.assertIn("The firm has no receipt on file.", view)

	def test_changed_evidence_triggers_a_fresh_reading(self):
		with tempfile.TemporaryDirectory() as root:
			client = make_client(Path(root))
			write_evidence_set(client)
			run_with([model_response(valid_submission())], client)
			record_path = client / engagement_agent.ENGAGEMENT_DIRECTORY / "Engagement.json"
			first = json.loads(record_path.read_text())
			first_sha = {
				item["path"]: item["sha256"] for item in first["source_files"]
			}["Appointment.md"]

			write_evidence(
				client,
				"Appointment.md",
				"# Appointment\n\nRescheduled to December 3, 2026 at 10:00.\n",
			)
			submission = valid_submission()
			submission["signing_date"] = "2026-12-03"
			submission["sources"]["signing_date"][0]["quote"] = (
				"Rescheduled to December 3, 2026"
			)
			result, chat = run_with([model_response(submission)], client)

			self.assertEqual(1, chat.call_count)
			self.assertEqual("read", result["status"])
			second = json.loads(record_path.read_text())
			self.assertEqual("2026-12-03", second["signing_date"])
			second_sha = {
				item["path"]: item["sha256"] for item in second["source_files"]
			}["Appointment.md"]
			self.assertNotEqual(first_sha, second_sha)

	def test_an_image_reading_records_no_image_in_the_log(self):
		with tempfile.TemporaryDirectory() as root:
			client = make_client(Path(root))
			scan = client / engagement_agent.ENGAGEMENT_DIRECTORY / "Signed Letter.png"
			scan.write_bytes(PNG_1X1)
			submission = {
				"signed_engagement": True,
				"payment_received": False,
				"signing_date": "",
				"sources": {
					"signed_engagement": [
						{
							"file": "Signed Letter.png",
							"page": 1,
							"kind": "signature",
							"quote": "Signature at the foot of the letter",
						}
					],
					"payment_received": [],
					"signing_date": [],
				},
				"review": [
					{"field": "payment_received", "note": "No receipt is present."}
				],
			}
			run_with([model_response(submission)], client)
			logs = list(
				(client / engagement_agent.ENGAGEMENT_DIRECTORY / ".agent-calls").glob(
					"ollama-engagement-01-request.json"
				)
			)
			self.assertEqual(1, len(logs))
			request = logs[0].read_text()
			self.assertIn("<embedded page image>", request)
			self.assertNotIn(base64.b64encode(PNG_1X1).decode("ascii"), request)

	def test_generated_files_and_the_call_log_are_not_evidence(self):
		with tempfile.TemporaryDirectory() as root:
			client = make_client(Path(root))
			engagement = client / engagement_agent.ENGAGEMENT_DIRECTORY
			write_evidence(client, "Engagement Letter.md", "An unsigned letter.\n")
			(engagement / engagement_agent.ENGAGEMENT_JSON).write_text("{}")
			(engagement / engagement_agent.ENGAGEMENT_REVIEW).write_text("# Review\n")
			(engagement / ".agent-calls").mkdir()
			(engagement / ".agent-calls" / "request.json").write_text("{}")

			files = engagement_agent.evidence_files(engagement)
			self.assertEqual(
				["Engagement Letter.md"],
				[path.relative_to(engagement).as_posix() for path in files],
			)


if __name__ == "__main__":
	unittest.main()
