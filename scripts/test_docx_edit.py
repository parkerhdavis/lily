# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import docx_edit

DOCUMENT_PREFIX = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>'
DOCUMENT_SUFFIX = "<w:sectPr><w:pgSz w:w=\"12240\" w:h=\"15840\"/></w:sectPr></w:body></w:document>"


def paragraph(text: str, para_id: str, *, align: str = "both", marks: str = "") -> str:
	return (
		f'<w:p w14:paraId="{para_id}"><w:pPr><w:jc w:val="{align}"/></w:pPr>'
		f'<w:r><w:rPr>{marks}</w:rPr><w:t>{text}</w:t></w:r></w:p>'
	)


def make_docx(path: Path, body: str, *, header: str | None = None) -> None:
	entries = {
		"word/document.xml": (DOCUMENT_PREFIX + body + DOCUMENT_SUFFIX).encode(),
		"word/styles.xml": b"<w:styles>original</w:styles>",
		"word/numbering.xml": b"<w:numbering>original</w:numbering>",
		"word/_rels/document.xml.rels": b"<Relationships>original</Relationships>",
	}
	if header is not None:
		entries["word/header1.xml"] = (
			'<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml">'
			+ paragraph(header, "H0000001")
			+ "</w:hdr>"
		).encode()
	with zipfile.ZipFile(path, "w") as archive:
		for name, data in entries.items():
			archive.writestr(name, data)


class DocxEditTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temp = tempfile.TemporaryDirectory()
		self.directory = Path(self.temp.name)
		self.base = self.directory / "base.docx"
		self.output = self.directory / "candidate.docx"
		self.script = self.directory / "edits.json"
		self.report = self.directory / "report.json"

	def tearDown(self) -> None:
		self.temp.cleanup()

	def apply(self, edits: list[dict]) -> dict:
		self.script.write_text(json.dumps({"lily_type": "docx-edit-script", "version": 1, "edits": edits}))
		report = docx_edit.apply_edits(self.base, self.output, self.script)
		self.report.write_text(json.dumps(report))
		return report

	def document_xml(self, path: Path | None = None) -> str:
		with zipfile.ZipFile(path or self.output) as archive:
			return archive.read("word/document.xml").decode()

	def test_replace_text_across_runs_preserves_all_formatting(self) -> None:
		body = (
			'<w:p w14:paraId="00000001"><w:pPr><w:jc w:val="center"/></w:pPr>'
			'<w:r><w:rPr><w:b/></w:rPr><w:t>JOHN</w:t></w:r>'
			'<w:r><w:rPr><w:i/></w:rPr><w:t xml:space="preserve"> DOE</w:t></w:r></w:p>'
		)
		make_docx(self.base, body, header="JOHN DOE")
		report = self.apply([
			{"id": "client", "op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 2}
		])
		self.assertTrue(report["fidelity"]["ok"])
		xml = self.document_xml()
		self.assertEqual("JESSIE FLANAGAN", docx_edit.parse_paragraphs(xml)[0].text)
		self.assertIn("<w:b/>", xml)
		self.assertIn("<w:i/>", xml)
		self.assertIn('<w:jc w:val="center"/>', xml)
		with zipfile.ZipFile(self.output) as archive:
			self.assertIn("JESSIE FLANAGAN", archive.read("word/header1.xml").decode())
			self.assertEqual(b"<w:styles>original</w:styles>", archive.read("word/styles.xml"))
		fidelity = docx_edit.check_fidelity(self.base, self.output, self.report)
		self.assertTrue(fidelity["ok"], fidelity)

	def test_revision_retains_unchanged_title_in_its_underlined_run(self) -> None:
		body = (
			'<w:p w14:paraId="00000002"><w:pPr><w:jc w:val="both"/></w:pPr>'
			'<w:r><w:rPr><w:u w:val="single"/></w:rPr><w:t xml:space="preserve">Section 1. Remaining Property. </w:t></w:r>'
			'<w:r><w:rPr><w:sz w:val="24"/></w:rPr><w:t>All of the old residue goes to my spouse.</w:t></w:r></w:p>'
		)
		make_docx(self.base, body)
		self.apply([
			{
				"id": "residue",
				"op": "replace_text",
				"find": "All of the old residue goes to my spouse.",
				"replace": "All of the residue goes to my children in equal shares, per stirpes.",
				"expected": 1,
			}
		])
		xml = self.document_xml()
		self.assertIn("Section 1. Remaining Property. ", xml)
		self.assertIn("All of the residue goes to my children in equal shares, per stirpes.", xml)
		self.assertIn('<w:r><w:rPr><w:u w:val="single"/></w:rPr><w:t xml:space="preserve">Section 1. Remaining Property. </w:t></w:r>', xml)
		self.assertIn('<w:sz w:val="24"/>', xml)

	def test_overlapping_replacements_use_original_counts_and_longest_spans_first(self) -> None:
		body = (
			paragraph("JANE DOE", "00000047")
			+ paragraph("I, JANE DOE, hereby appoint ALICE ADAMS as my Agent.", "00000048")
		)
		make_docx(self.base, body)
		report = self.apply([
			{"id": "principal", "op": "replace_text", "find": "JANE DOE", "replace": "TIMOTHY STEPHEN FLANAGAN", "expected": 2},
			{"id": "agent", "op": "replace_text", "find": "ALICE ADAMS as my Agent", "replace": "JESSIE CAMPBELL FLANAGAN as my Agent", "expected": 1},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual("TIMOTHY STEPHEN FLANAGAN", paragraphs[0].text)
		self.assertEqual("I, TIMOTHY STEPHEN FLANAGAN, hereby appoint JESSIE CAMPBELL FLANAGAN as my Agent.", paragraphs[1].text)
		self.assertEqual({"agent": 1, "principal": 2}, {operation["id"]: operation["original_matches"] for operation in report["operations"]})

	def test_nested_replacement_is_suppressed_instead_of_applied_twice(self) -> None:
		make_docx(self.base, paragraph("I appoint CAROL CLARK as my Agent.", "00000049"))
		report = self.apply([
			{"id": "short", "op": "replace_text", "find": "as my Agent.", "replace": "as my Agent. If CAROL CLARK cannot serve, I appoint DAVID JONES as my Agent.", "expected": 1},
			{"id": "long", "op": "replace_text", "find": "I appoint CAROL CLARK as my Agent.", "replace": "I appoint JESSIE FLANAGAN as my Agent. If JESSIE FLANAGAN cannot serve, I appoint CHRISTOPHER FLANAGAN as my Agent.", "expected": 1},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual("I appoint JESSIE FLANAGAN as my Agent. If JESSIE FLANAGAN cannot serve, I appoint CHRISTOPHER FLANAGAN as my Agent.", paragraphs[0].text)
		operations = {operation["id"]: operation for operation in report["operations"]}
		self.assertEqual(0, operations["short"]["replacements"])
		self.assertEqual(1, operations["long"]["replacements"])

	def test_expected_count_can_follow_an_earlier_replacement(self) -> None:
		make_docx(
			self.base,
			paragraph("I have signed this Will on November 15, 2026.", "00000052")
			+ paragraph("Subscribed before me on November 15, 2026.", "00000053"),
		)
		self.apply([
			{"op": "replace_text", "find": "I have signed this Will on November 15, 2026.", "replace": "I have signed this Will on ____.", "expected": 1},
			{"op": "replace_text", "find": "on November 15, 2026.", "replace": "on ____.", "expected": 1},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual("I have signed this Will on ____.", paragraphs[0].text)
		self.assertEqual("Subscribed before me on ____.", paragraphs[1].text)

	def test_replacement_of_text_an_earlier_edit_created_is_applied_after_it(self) -> None:
		make_docx(self.base, paragraph("JOHN DOE", "00000032"))
		report = self.apply([
			{"id": "client", "op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 1},
			{"id": "correction", "op": "replace_text", "find": "JESSIE FLANAGAN", "replace": "JESSIE C. FLANAGAN", "expected": 1},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual("JESSIE C. FLANAGAN", paragraphs[0].text)
		operations = {operation["id"]: operation for operation in report["operations"]}
		self.assertEqual(1, operations["correction"]["replacements"])
		self.assertEqual(0, operations["correction"]["original_matches"])
		self.assertTrue(docx_edit.check_fidelity(self.base, self.output, self.report)["ok"])

	def test_nested_footer_paragraph_text_is_planned_once_through_its_outer_paragraph(self) -> None:
		body = (
			'<w:p w14:paraId="00000054"><w:r><w:t xml:space="preserve">Outer </w:t></w:r>'
			'<w:txbxContent><w:p w14:paraId="00000055"><w:r><w:t>{Client Full Name}</w:t></w:r></w:p>'
			'<w:p w14:paraId="00000056"><w:r><w:t>{Client Full Name}</w:t></w:r></w:p></w:txbxContent></w:p>'
		)
		make_docx(self.base, body)
		report = self.apply([
			{"id": "footer-name", "op": "replace_text", "find": "{Client Full Name}", "replace": "TIMOTHY STEPHEN FLANAGAN", "expected": 2}
		])
		paragraphs = docx_edit.outermost_paragraphs(self.document_xml())
		self.assertEqual("Outer TIMOTHY STEPHEN FLANAGANTIMOTHY STEPHEN FLANAGAN", paragraphs[0].text)
		self.assertEqual(2, report["operations"][0]["replacements"])

	def test_expected_replacement_count_is_mandatory(self) -> None:
		make_docx(self.base, paragraph("JOHN DOE", "00000003"))
		with self.assertRaisesRegex(ValueError, "expected 2 replacement"):
			self.apply([
				{"op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE", "expected": 2}
			])
		self.assertFalse(self.output.exists())

	def test_delete_and_insert_use_whole_recorded_paragraphs(self) -> None:
		make_docx(
			self.base,
			paragraph("ARTICLE III", "00000010", align="center")
			+ paragraph("Old optional clause.", "00000011")
			+ paragraph("ARTICLE IV", "00000012", align="center"),
		)
		snippet = self.directory / "snippet.docx"
		make_docx(snippet, paragraph("New approved clause.", "00000021", marks='<w:u w:val="single"/>'))
		self.apply([
			{
				"id": "remove-old",
				"op": "delete_range",
				"start": {"anchor": "Old optional clause."},
			},
			{
				"id": "insert-new",
				"op": "insert_snippet",
				"after": {"anchor": "ARTICLE III"},
				"snippet": str(snippet),
			},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual(["ARTICLE III", "New approved clause.", "ARTICLE IV"], [p.text for p in paragraphs])
		self.assertNotIn("00000021", self.document_xml())
		self.assertIn('<w:u w:val="single"/>', self.document_xml())
		report = json.loads(self.report.read_text())
		self.assertEqual(1, len(report["deleted"]))
		self.assertEqual(1, len(report["inserted"]))

	def test_delete_can_select_an_empty_paragraph_before_a_unique_anchor(self) -> None:
		make_docx(
			self.base,
			paragraph("First", "00000022")
			+ paragraph("", "00000023")
			+ paragraph("Following", "00000024"),
		)
		self.apply([
			{
				"id": "remove-layout-space",
				"op": "delete_range",
				"start": {"empty_before": "Following"},
			},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual(["First", "Following"], [p.text for p in paragraphs])
		report = json.loads(self.report.read_text())
		self.assertEqual([""], [entry["text"] for entry in report["deleted"]])

	def test_empty_paragraph_selector_rejects_a_nonempty_predecessor(self) -> None:
		make_docx(self.base, paragraph("First", "00000025") + paragraph("Following", "00000026"))
		with self.assertRaisesRegex(ValueError, "requires an empty body paragraph"):
			self.apply([
				{"op": "delete_range", "start": {"empty_before": "Following"}},
			])

	def test_repeated_application_is_deterministic(self) -> None:
		make_docx(self.base, paragraph("JOHN DOE", "00000030"))
		edits = [{"op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE", "expected": 1}]
		self.apply(edits)
		first = self.output.read_bytes()
		second = self.directory / "second.docx"
		docx_edit.apply_edits(self.base, second, self.script)
		self.assertEqual(first, second.read_bytes())

	def test_independent_check_rejects_formatting_tampering(self) -> None:
		make_docx(self.base, paragraph("JOHN DOE", "00000040", align="center"))
		report = self.apply([
			{"op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE", "expected": 1}
		])
		entries = docx_edit.read_entries(self.output)
		tampered = []
		for info, data in entries:
			if info.filename == "word/document.xml":
				data = data.replace(b'w:val="center"', b'w:val="both"')
			tampered.append((info, data))
		result = docx_edit.check_fidelity_entries(docx_edit.read_entries(self.base), tampered, report)
		self.assertFalse(result["ok"])
		self.assertTrue(any("formatting changed" in error for error in result["errors"]))

	def test_dotx_conversion_is_explicit_and_limited_to_its_content_type(self) -> None:
		dotx = self.directory / "base.dotx"
		make_docx(dotx, paragraph("JOHN DOE", "00000045"))
		with zipfile.ZipFile(dotx, "a") as archive:
			archive.writestr(
				"[Content_Types].xml",
				'<Types><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"/></Types>',
			)
		self.base = dotx
		report = self.apply([
			{"op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE", "expected": 1}
		])
		self.assertTrue(report["dotx_content_type_converted"])
		with zipfile.ZipFile(self.output) as archive:
			content_types = archive.read("[Content_Types].xml").decode()
			self.assertIn("document.main+xml", content_types)
			self.assertNotIn("template.main+xml", content_types)
		self.assertTrue(docx_edit.check_fidelity(self.base, self.output, self.report)["ok"])

	def test_base_document_cannot_be_overwritten(self) -> None:
		make_docx(self.base, paragraph("JOHN DOE", "00000046"))
		self.output = self.base
		with self.assertRaisesRegex(ValueError, "must not overwrite"):
			self.apply([
				{"op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE", "expected": 1}
			])

	def test_relationship_bearing_snippet_is_rejected(self) -> None:
		make_docx(self.base, paragraph("Heading", "00000050"))
		snippet = self.directory / "drawing.docx"
		make_docx(
			snippet,
			'<w:p w14:paraId="00000051"><w:r><w:drawing r:embed="rId1"/></w:r></w:p>',
		)
		with self.assertRaisesRegex(ValueError, "relationship"):
			self.apply([
				{"op": "insert_snippet", "after": {"anchor": "Heading"}, "snippet": str(snippet)}
			])

	def test_repeat_paragraph_clones_formatting_and_replaces_its_visible_text(self) -> None:
		body = (
			paragraph("APPOINTMENT OF AGENT", "00000080", align="center")
			+ '<w:p w14:paraId="00000081"><w:pPr><w:ind w:left="720"/><w:jc w:val="both"/></w:pPr>'
			'<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">First: </w:t></w:r>'
			'<w:r><w:rPr><w:u w:val="single"/></w:rPr><w:t>ADAM ADAMS, 123 MAIN STREET</w:t></w:r></w:p>'
			+ paragraph("Third: DAVID JONES", "00000082")
		)
		make_docx(self.base, body)
		self.apply([
			{
				"id": "fourth-recipient",
				"op": "repeat_paragraph",
				"source": {"para_id": "00000081"},
				"after": {"para_id": "00000081"},
				"text": "Second: CAROL CLARK, 456 PINE STREET",
			}
		])
		xml = self.document_xml()
		paragraphs = docx_edit.parse_paragraphs(xml)
		self.assertEqual(
			[
				"APPOINTMENT OF AGENT",
				"First: ADAM ADAMS, 123 MAIN STREET",
				"Second: CAROL CLARK, 456 PINE STREET",
				"Third: DAVID JONES",
			],
			[paragraph.text for paragraph in paragraphs],
		)
		source_xml = xml[paragraphs[1].start : paragraphs[1].end]
		clone_xml = xml[paragraphs[2].start : paragraphs[2].end]
		self.assertEqual(
			docx_edit.paragraph_skeleton(docx_edit.without_paragraph_ids(source_xml)),
			docx_edit.paragraph_skeleton(clone_xml),
		)
		self.assertIn('<w:ind w:left="720"/>', clone_xml)
		self.assertIn("<w:b/>", clone_xml)
		self.assertIn('<w:u w:val="single"/>', clone_xml)
		self.assertIn('w14:paraId="00000081"', source_xml)
		self.assertNotIn("w14:", clone_xml)
		report = json.loads(self.report.read_text())
		self.assertEqual(
			{"id": "fourth-recipient", "op": "repeat_paragraph", "paragraphs_inserted": 1},
			report["operations"][0],
		)
		self.assertEqual(1, len(report["inserted"]))
		self.assertEqual("Second: CAROL CLARK, 456 PINE STREET", report["inserted"][0]["text"])
		self.assertEqual("00000081", report["inserted"][0]["source_para_id"])
		self.assertTrue(docx_edit.check_fidelity(self.base, self.output, self.report)["ok"])

	def test_repeat_paragraph_extends_a_list_to_any_length(self) -> None:
		make_docx(self.base, paragraph("Third: DAVID JONES", "00000090", align="left"))
		report = self.apply([
			{
				"id": "fourth",
				"op": "repeat_paragraph",
				"source": {"para_id": "00000090"},
				"after": {"para_id": "00000090"},
				"text": "Fourth: EVAN EVANS",
			},
			{
				"id": "fifth",
				"op": "repeat_paragraph",
				"source": {"anchor": "Fourth: EVAN EVANS"},
				"after": {"anchor": "Fourth: EVAN EVANS"},
				"text": "Fifth: FRANCES FOSTER",
			},
			{
				"id": "sixth",
				"op": "repeat_paragraph",
				"source": {"para_id": "00000090"},
				"after": {"anchor": "Fifth: FRANCES FOSTER"},
				"text": "Sixth: GEORGE GRAY",
			},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual(
			["Third: DAVID JONES", "Fourth: EVAN EVANS", "Fifth: FRANCES FOSTER", "Sixth: GEORGE GRAY"],
			[paragraph.text for paragraph in paragraphs],
		)
		self.assertEqual(["fourth", "fifth", "sixth"], [entry["edit"] for entry in report["inserted"]])
		self.assertEqual(3, len(report["inserted"]))
		self.assertTrue(report["fidelity"]["ok"])

	def test_repeat_paragraph_combines_with_replace_delete_and_insert(self) -> None:
		body = (
			paragraph("I, JOHN DOE, appoint my Agent.", "00000092")
			+ paragraph("First: ADAM ADAMS", "00000093")
			+ paragraph("Second: CAROL CLARK", "00000094")
			+ paragraph("Optional sample clause.", "00000095")
			+ paragraph("Third: DAVID JONES", "00000096")
		)
		make_docx(self.base, body)
		snippet = self.directory / "snippet.docx"
		make_docx(snippet, paragraph("Approved closing clause.", "00000097", marks='<w:u w:val="single"/>'))
		report = self.apply([
			{"id": "client", "op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": 1},
			{"id": "drop-sample", "op": "delete_range", "start": {"anchor": "Optional sample clause."}},
			{
				"id": "fourth",
				"op": "repeat_paragraph",
				"source": {"anchor": "Third: DAVID JONES"},
				"after": {"anchor": "Third: DAVID JONES"},
				"text": "Fourth: EVAN EVANS",
			},
			{"id": "closing", "op": "insert_snippet", "after": {"anchor": "Fourth: EVAN EVANS"}, "snippet": str(snippet)},
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual(
			[
				"I, JESSIE FLANAGAN, appoint my Agent.",
				"First: ADAM ADAMS",
				"Second: CAROL CLARK",
				"Third: DAVID JONES",
				"Fourth: EVAN EVANS",
				"Approved closing clause.",
			],
			[paragraph.text for paragraph in paragraphs],
		)
		self.assertTrue(report["fidelity"]["ok"])
		self.assertTrue(docx_edit.check_fidelity(self.base, self.output, self.report)["ok"])
		reproduced = self.directory / "reproduced.docx"
		docx_edit.apply_edits(self.base, reproduced, self.script)
		self.assertEqual(self.output.read_bytes(), reproduced.read_bytes())

	def test_repeat_paragraph_clones_a_source_without_a_para_id(self) -> None:
		make_docx(
			self.base,
			'<w:p><w:pPr><w:jc w:val="left"/></w:pPr><w:r><w:t>Third: DAVID JONES</w:t></w:r></w:p>',
		)
		report = self.apply([
			{
				"id": "fourth",
				"op": "repeat_paragraph",
				"source": {"anchor": "Third: DAVID JONES"},
				"after": {"anchor": "Third: DAVID JONES"},
				"text": "Fourth: EVAN EVANS",
			}
		])
		paragraphs = docx_edit.parse_paragraphs(self.document_xml())
		self.assertEqual(
			["Third: DAVID JONES", "Fourth: EVAN EVANS"],
			[paragraph.text for paragraph in paragraphs],
		)
		self.assertIsNone(report["inserted"][0]["source_para_id"])
		self.assertTrue(report["fidelity"]["ok"])

	def test_repeat_paragraph_rejects_relationship_and_section_sources(self) -> None:
		make_docx(
			self.base,
			paragraph("Appointment of Agent", "00000098")
			+ '<w:p w14:paraId="00000099"><w:r><w:drawing r:embed="rId9"/></w:r>'
			'<w:r><w:t>First: ADAM ADAMS</w:t></w:r></w:p>'
			+ '<w:p w14:paraId="0000009A"><w:pPr><w:sectPr/></w:pPr>'
			'<w:r><w:t>Second: CAROL CLARK</w:t></w:r></w:p>',
		)
		with self.assertRaisesRegex(ValueError, "relationship"):
			self.apply([
				{
					"op": "repeat_paragraph",
					"source": {"para_id": "00000099"},
					"after": {"para_id": "00000098"},
					"text": "Fourth: EVAN EVANS",
				}
			])
		self.assertFalse(self.output.exists())
		with self.assertRaisesRegex(ValueError, "section properties"):
			self.apply([
				{
					"op": "repeat_paragraph",
					"source": {"para_id": "0000009A"},
					"after": {"para_id": "00000098"},
					"text": "Fourth: EVAN EVANS",
				}
			])
		self.assertFalse(self.output.exists())

	def test_repeat_paragraph_rejects_bookmark_ids_that_would_be_duplicated(self) -> None:
		make_docx(
			self.base,
			paragraph("Following", "0000009B")
			+ '<w:p w14:paraId="0000009C"><w:bookmarkStart w:id="4" w:name="role"/><w:r><w:t>First: ADAM ADAMS</w:t></w:r><w:bookmarkEnd w:id="4"/></w:p>',
		)
		with self.assertRaisesRegex(ValueError, "contains a bookmark"):
			self.apply([
				{
					"op": "repeat_paragraph",
					"source": {"para_id": "0000009C"},
					"after": {"para_id": "0000009B"},
					"text": "Second: CAROL CLARK",
				}
			])
		self.assertFalse(self.output.exists())

	def test_repeat_paragraph_needs_visible_source_text_and_complete_text(self) -> None:
		make_docx(self.base, paragraph("Appointment of Agent", "000000A0") + paragraph("", "000000A1"))
		with self.assertRaisesRegex(ValueError, "visible text"):
			self.apply([
				{
					"op": "repeat_paragraph",
					"source": {"para_id": "000000A1"},
					"after": {"anchor": "Appointment of Agent"},
					"text": "Fourth: EVAN EVANS",
				}
			])
		with self.assertRaisesRegex(ValueError, "complete text"):
			self.apply([
				{
					"op": "repeat_paragraph",
					"source": {"para_id": "000000A0"},
					"after": {"anchor": "Appointment of Agent"},
					"text": "   ",
				}
			])


if __name__ == "__main__":
	unittest.main()
