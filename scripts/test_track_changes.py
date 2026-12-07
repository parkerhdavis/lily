# SPDX-License-Identifier: AGPL-3.0-or-later

import contextlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import docx_edit
import lily_cli
import track_changes

DOCUMENT_PREFIX = (
	'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
	'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
	'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" '
	'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>'
)
DOCUMENT_SUFFIX = '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/></w:sectPr></w:body></w:document>'
HEADER_PREFIX = (
	'<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
	'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml">'
)


def run(text: str, marks: str = "") -> str:
	return f'<w:r><w:rPr>{marks}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def paragraph(*runs: str, para_id: str | None = None) -> str:
	identity = f' w14:paraId="{para_id}"' if para_id else ""
	return f'<w:p{identity}><w:pPr><w:jc w:val="both"/></w:pPr>' + "".join(runs) + "</w:p>"


def page_number_field(result: str) -> str:
	return (
		"<w:p><w:pPr><w:jc w:val=\"center\"/></w:pPr>"
		+ run("Page ")
		+ '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
		+ '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
		+ '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
		+ run(result, "<w:rStyle w:val=\"PageNumber\"/>")
		+ '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
		+ "</w:p>"
	)


def make_docx(path: Path, body: str, *, header: str | None = None) -> None:
	entries = {
		"word/document.xml": (DOCUMENT_PREFIX + body + DOCUMENT_SUFFIX).encode(),
		"word/styles.xml": b"<w:styles>original</w:styles>",
		"word/_rels/document.xml.rels": b"<Relationships>original</Relationships>",
	}
	if header is not None:
		entries["word/header1.xml"] = (HEADER_PREFIX + header + "</w:hdr>").encode()
	with zipfile.ZipFile(path, "w") as archive:
		for name, data in entries.items():
			archive.writestr(name, data)


class TrackedChangesTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temp = tempfile.TemporaryDirectory()
		self.directory = Path(self.temp.name)
		self.base = self.directory / "template.docx"
		self.candidate = self.directory / "draft.docx"
		self.output = self.directory / "review.docx"
		self.report_path = self.directory / "review.json"

	def tearDown(self) -> None:
		self.temp.cleanup()

	def build(self, base_body: str, candidate_body: str, **options) -> dict:
		make_docx(self.base, base_body, header=options.get("base_header"))
		make_docx(self.candidate, candidate_body, header=options.get("candidate_header"))
		report = track_changes.build_tracked(
			self.base, self.candidate, self.output, date="2026-12-01T00:00:00Z"
		)
		self.report_path.write_text(json.dumps(report))
		return report

	def part(self, name: str = "word/document.xml") -> str:
		with zipfile.ZipFile(self.output) as archive:
			return archive.read(name).decode()

	def text(self, xml: str) -> str:
		return "\n".join(
			paragraph.text for paragraph in docx_edit.outermost_paragraphs(xml) if paragraph.text
		)

	def assert_revision_reproduces_both_documents(self, name: str = "word/document.xml") -> None:
		with zipfile.ZipFile(self.base) as archive:
			base_xml = archive.read(name).decode()
		with zipfile.ZipFile(self.candidate) as archive:
			candidate_xml = archive.read(name).decode()
		tracked_xml = self.part(name)
		accepted = track_changes.document_signature(track_changes.accept_changes(tracked_xml))
		rejected = track_changes.document_signature(track_changes.reject_changes(tracked_xml))
		self.assertEqual(track_changes.document_signature(candidate_xml), accepted)
		self.assertEqual(track_changes.document_signature(base_xml), rejected)

	def test_a_replaced_name_becomes_one_deletion_and_one_insertion(self) -> None:
		report = self.build(paragraph(run("Dear JOHN,")), paragraph(run("Dear JESSIE,")))
		xml = self.part()
		self.assertIn('<w:delText xml:space="preserve">JOHN</w:delText>', xml)
		self.assertIn('<w:t xml:space="preserve">JESSIE</w:t></w:r></w:ins>', xml)
		self.assertEqual(1, report["parts"]["word/document.xml"]["deletions"])
		self.assertEqual(1, report["parts"]["word/document.xml"]["insertions"])
		self.assertEqual("Dear JESSIE,", self.text(track_changes.accept_changes(xml)))
		self.assertEqual("Dear JOHN,", self.text(track_changes.reject_changes(xml)))
		self.assert_revision_reproduces_both_documents()

	def test_a_placeholder_leaves_silently_and_its_value_arrives_as_an_insertion(self) -> None:
		report = self.build(
			paragraph(run("I, {{CLIENT_"), run("NAME}}, appoint my Agent.")),
			paragraph(run("I, TIMOTHY STEPHEN FLANAGAN, appoint my Agent.")),
		)
		xml = self.part()
		self.assertNotIn("<w:del ", xml)
		self.assertIn(
			'<w:ins w:id="1" w:author="Lily" w:date="2026-12-01T00:00:00Z">'
			'<w:r><w:rPr></w:rPr><w:t xml:space="preserve">TIMOTHY STEPHEN FLANAGAN</w:t></w:r></w:ins>',
			xml,
		)
		self.assertNotIn("{{CLIENT_NAME}}", xml)
		self.assertEqual("I, TIMOTHY STEPHEN FLANAGAN, appoint my Agent.", self.text(track_changes.accept_changes(xml)))
		self.assertEqual("I, , appoint my Agent.", self.text(track_changes.reject_changes(xml)))
		self.assertEqual(
			[{"token": "{{CLIENT_NAME}}", "value": "TIMOTHY STEPHEN FLANAGAN", "count": 1}],
			list(report["parts"]["word/document.xml"]["fills"].values()),
		)
		self.assertTrue(report["verification"]["ok"])

	def test_a_prose_change_beside_a_fill_stays_tracked(self) -> None:
		report = self.build(
			paragraph(run("{{CLIENT_NAME}} appoints my Agent.")),
			paragraph(run("TIMOTHY STEPHEN FLANAGAN appoints my Agent and trustee.")),
		)
		xml = self.part()
		self.assertIn("<w:ins ", xml)
		self.assertNotIn("<w:del ", xml)
		self.assertEqual(
			"TIMOTHY STEPHEN FLANAGAN appoints my Agent and trustee.",
			self.text(track_changes.accept_changes(xml)),
		)
		self.assertNotIn("{{", xml)
		self.assertEqual(1, report["parts"]["word/document.xml"]["fills"]["{{CLIENT_NAME}}"]["count"])
		self.assertTrue(report["verification"]["ok"])

	def test_a_removed_placeholder_is_still_a_tracked_deletion(self) -> None:
		report = self.build(
			paragraph(run("Appoint {{GUARDIAN_NAME}} as guardian.")),
			paragraph(run("Appoint as guardian.")),
		)
		xml = self.part()
		self.assertIn("<w:delText", xml)
		self.assertIn("{{GUARDIAN_NAME}}", track_changes.reject_changes(xml))
		self.assertNotIn("{{GUARDIAN_NAME}}", track_changes.accept_changes(xml))
		self.assertEqual({}, report["parts"]["word/document.xml"]["fills"])
		self.assertTrue(report["verification"]["ok"])

	def test_unchanged_words_keep_their_own_runs(self) -> None:
		self.build(
			paragraph(run("Section 1. Remaining Property. "), run("All of the old residue goes to my spouse.")),
			paragraph(run("Section 1. Remaining Property. "), run("All of the residue goes to my children.")),
		)
		xml = self.part()
		self.assertEqual(1, xml.count('<w:r><w:rPr></w:rPr><w:t xml:space="preserve">Section 1. Remaining Property. </w:t></w:r>'))
		self.assert_revision_reproduces_both_documents()

	def test_an_added_paragraph_is_marked_with_its_paragraph_mark(self) -> None:
		report = self.build(
			paragraph(run("(a) ALICE ADAMS;"), para_id="00000001"),
			paragraph(run("(a) ALICE ADAMS;"), para_id="00000001")
			+ paragraph(run("(b) REBECCA I. FLANAGAN;")),
		)
		xml = self.part()
		self.assertEqual(1, report["parts"]["word/document.xml"]["inserted_paragraphs"])
		self.assertIn('<w:pPr><w:jc w:val="both"/><w:rPr><w:ins ', xml)
		self.assertIn("(b) REBECCA I. FLANAGAN;", track_changes.accept_changes(xml))
		self.assert_revision_reproduces_both_documents()

	def test_a_removed_paragraph_is_struck_through_and_disappears_on_accept(self) -> None:
		report = self.build(
			paragraph(run("Article I"), para_id="00000001")
			+ paragraph(run("This optional sentence is removed."), para_id="00000002"),
			paragraph(run("Article I"), para_id="00000001"),
		)
		xml = self.part()
		self.assertEqual(1, report["parts"]["word/document.xml"]["deleted_paragraphs"])
		self.assertIn('<w:delText xml:space="preserve">This optional sentence is removed.</w:delText>', xml)
		self.assertNotIn("This optional sentence is removed.", track_changes.accept_changes(xml))
		self.assert_revision_reproduces_both_documents()

	def test_a_field_result_is_never_treated_as_an_edit(self) -> None:
		report = self.build(
			paragraph(run("Agreement of "), run("JOHN")) + page_number_field("1"),
			paragraph(run("Agreement of "), run("JESSIE")) + page_number_field("4"),
		)
		xml = self.part()
		self.assertEqual(1, report["parts"]["word/document.xml"]["insertions"])
		self.assertNotIn("<w:delText xml:space=\"preserve\">1</w:delText>", xml)
		self.assertNotIn("<w:delText xml:space=\"preserve\">4</w:delText>", xml)
		self.assert_revision_reproduces_both_documents()

	def test_a_header_is_revised_with_the_body(self) -> None:
		report = self.build(
			paragraph(run("Body")),
			paragraph(run("Body")),
			base_header=paragraph(run("Estate of JOHN DOE")),
			candidate_header=paragraph(run("Estate of JESSIE FLANAGAN")),
		)
		rejected = track_changes.reject_changes(self.part("word/header1.xml"))
		accepted = track_changes.accept_changes(self.part("word/header1.xml"))
		self.assertIn("word/header1.xml", report["parts"])
		self.assertEqual("Estate of JOHN DOE", self.text(rejected))
		self.assertEqual("Estate of JESSIE FLANAGAN", self.text(accepted))
		self.assert_revision_reproduces_both_documents("word/header1.xml")

	def test_a_template_that_already_has_revisions_is_refused(self) -> None:
		make_docx(self.base, paragraph(run("I, JOHN DOE, appoint my Agent.")))
		with zipfile.ZipFile(self.base) as archive:
			entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
		tampered = []
		for info, data in entries:
			if info.filename == "word/document.xml":
				data = data.replace(
					b"<w:body>",
					b'<w:body><w:ins w:id="1" w:author="Other" w:date="2026-01-01T00:00:00Z"/>',
				)
			tampered.append((info, data))
		with zipfile.ZipFile(self.base, "w") as archive:
			for info, data in tampered:
				archive.writestr(info, data)
		make_docx(self.candidate, paragraph(run("I, JESSIE FLANAGAN, appoint my Agent.")))
		with self.assertRaises(ValueError) as raised:
			track_changes.build_tracked(self.base, self.candidate, self.output)
		self.assertIn("already contains tracked changes", str(raised.exception))

	def test_every_revision_names_its_author_and_date(self) -> None:
		self.build(
			paragraph(run("A"), run("B"), run("C")),
			paragraph(run("A"), run("Z"), run("C")),
		)
		xml = self.part()
		for match in track_changes.re.finditer(r"<w:(?:ins|del)\b[^>]*>", xml):
			self.assertIn('w:author="Lily"', match.group(0))
			self.assertIn('w:date="2026-12-01T00:00:00Z"', match.group(0))
			self.assertIn("w:id=", match.group(0))

	def test_building_leaves_both_input_documents_untouched(self) -> None:
		make_docx(self.base, paragraph(run("JOHN DOE")))
		make_docx(self.candidate, paragraph(run("JESSIE FLANAGAN")))
		base_hash = docx_edit.sha256(self.base.read_bytes())
		candidate_hash = docx_edit.sha256(self.candidate.read_bytes())
		report = track_changes.build_tracked(self.base, self.candidate, self.output)
		self.assertEqual(base_hash, docx_edit.sha256(self.base.read_bytes()))
		self.assertEqual(candidate_hash, docx_edit.sha256(self.candidate.read_bytes()))
		self.assertEqual(candidate_hash, report["candidate_sha256"])
		self.assertEqual(docx_edit.sha256(self.output.read_bytes()), report["output_sha256"])

	def test_the_report_counts_match_the_markup(self) -> None:
		report = self.build(
			paragraph(run("Name: JOHN"), para_id="00000001"),
			paragraph(run("Name: JESSIE"), para_id="00000001")
			+ paragraph(run("Added.")),
		)
		xml = self.part()
		stats = report["parts"]["word/document.xml"]
		self.assertEqual(xml.count("<w:ins "), stats["insertions"])
		self.assertEqual(xml.count("<w:del "), stats["deletions"])
		self.assertEqual(1, stats["inserted_paragraphs"])
		self.assertEqual(0, stats["deleted_paragraphs"])
		self.assertTrue(report["verification"]["ok"])

	def test_a_document_without_changes_produces_no_revisions(self) -> None:
		report = self.build(paragraph(run("Same text.")), paragraph(run("Same text.")))
		self.assertEqual({}, report["parts"])
		self.assertTrue(report["verification"]["ok"])


class DocxFinalTests(unittest.TestCase):
	def tracked_docx(self, path: Path) -> None:
		body = (
			"<w:p><w:del w:id=\"1\" w:author=\"Lily\" w:date=\"2026-12-01T00:00:00Z\">"
			+ run("Old text.")
			+ "</w:del><w:ins w:id=\"2\" w:author=\"Lily\" w:date=\"2026-12-01T00:00:00Z\">"
			+ run("New text.")
			+ "</w:ins></w:p>"
		)
		make_docx(path, body)

	def test_a_tracked_draft_is_accepted_before_the_pdf_is_rendered(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			draft = root / "Will - Client (review).docx"
			output = root / "finals" / "Will - Client.pdf"
			self.tracked_docx(draft)
			seen: list[Path] = []

			def convert(docx: Path, output_dir: Path, **kwargs) -> Path:
				seen.append(docx)
				self.assertEqual({"strict": True}, kwargs)
				entries = docx_edit.read_entries(docx)
				document = dict((info.filename, data) for info, data in entries)["word/document.xml"]
				text = document.decode()
				self.assertNotIn("<w:ins ", text)
				self.assertNotIn("<w:del ", text)
				self.assertIn("New text.", text)
				self.assertNotIn("Old text.", text)
				pdf = output_dir / f"{docx.stem}.pdf"
				pdf.write_bytes(b"%PDF final")
				return pdf

			stdout = io.StringIO()
			with (
				patch("questionnaire_agent.convert_docx_to_pdf", side_effect=convert),
				contextlib.redirect_stdout(stdout),
			):
				lily_cli.command_docx_final(
					type(
						"Arguments",
						(),
						{"docx": str(draft), "output": str(output)},
					)()
				)

			report = json.loads(stdout.getvalue())
			self.assertTrue(report["accepted_changes"])
			self.assertEqual(str(output), report["pdf"])
			self.assertEqual(b"%PDF final", output.read_bytes())
			self.assertEqual(1, len(seen))
			self.assertNotEqual(draft, seen[0])

	def test_a_clean_draft_is_converted_without_a_copy(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			draft = root / "Will - Client.docx"
			output = root / "finals" / "Will - Client.pdf"
			make_docx(draft, paragraph(run("Final text.")))
			seen: list[Path] = []

			def convert(docx: Path, output_dir: Path, **kwargs) -> Path:
				seen.append(docx)
				self.assertEqual({"strict": True}, kwargs)
				pdf = output_dir / f"{docx.stem}.pdf"
				pdf.write_bytes(b"%PDF final")
				return pdf

			with patch("questionnaire_agent.convert_docx_to_pdf", side_effect=convert):
				stdout = io.StringIO()
				with contextlib.redirect_stdout(stdout):
					lily_cli.command_docx_final(
						type(
							"Arguments",
							(),
							{"docx": str(draft), "output": str(output)},
						)()
					)

			report = json.loads(stdout.getvalue())
			self.assertFalse(report["accepted_changes"])
			self.assertEqual(draft, seen[0])
			self.assertEqual(b"%PDF final", output.read_bytes())


if __name__ == "__main__":
	unittest.main()
