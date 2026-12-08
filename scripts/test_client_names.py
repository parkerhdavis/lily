# SPDX-License-Identifier: AGPL-3.0-or-later

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import client_names


class StatusSuffixes(unittest.TestCase):
	def test_a_status_marker_is_replaced_not_stacked(self):
		self.assertEqual(
			"Last Will - Jessie Flanagan (draft)",
			client_names.with_status_suffix(
				"Last Will - Jessie Flanagan (review)", client_names.DRAFT_SUFFIX
			),
		)
		self.assertEqual(
			"Last Will - Jessie Flanagan (ready)",
			client_names.with_status_suffix(
				"Last Will - Jessie Flanagan (draft)", client_names.READY_SUFFIX
			),
		)

	def test_each_marker_is_read_in_its_canonical_spelling(self):
		self.assertEqual(
			client_names.DRAFT_SUFFIX,
			client_names.status_suffix("Last Will (DRAFT)"),
		)
		self.assertEqual(
			client_names.LEGACY_REVIEW_SUFFIX,
			client_names.status_suffix("Last Will (review)"),
		)
		self.assertIsNone(client_names.status_suffix("Last Will"))


class ClientNames(unittest.TestCase):
	def test_a_single_client_is_first_last(self):
		self.assertEqual(
			"Leah McFail", client_names.joint_name([("Leah", "McFail")])
		)

	def test_a_shared_surname_is_written_once(self):
		self.assertEqual(
			"Jessie and Timothy Flanagan",
			client_names.joint_name(
				[("Timothy", "Flanagan"), ("Jessie", "Flanagan")]
			),
		)

	def test_different_surnames_sort_by_surname_then_first_name(self):
		self.assertEqual(
			"Sarah Olsen and Jeremy Valdez",
			client_names.joint_name(
				[("Jeremy", "Valdez"), ("Sarah", "Olsen")]
			),
		)
		self.assertEqual(
			"Mary Havlovick and Margaret Keenan",
			client_names.joint_name(
				[("Margaret", "Keenan"), ("Mary", "Havlovick")]
			),
		)

	def test_a_middle_name_is_not_part_of_the_file_name(self):
		self.assertEqual(
			"Timothy Flanagan", client_names.person_name("Timothy", "Flanagan")
		)

	def test_the_folder_form_is_alphabetized_too(self):
		self.assertEqual(
			"Flanagan, Jessie and Timothy",
			client_names.folder_name(
				[("Timothy", "Flanagan"), ("Jessie", "Flanagan")]
			),
		)
		self.assertEqual(
			"Olsen, Sarah and Valdez, Jeremy",
			client_names.folder_name(
				[("Jeremy", "Valdez"), ("Sarah", "Olsen")]
			),
		)
		self.assertEqual(
			"McFail, Leah", client_names.folder_name([("Leah", "McFail")])
		)

	def test_an_engagement_letter_is_recognized(self):
		self.assertTrue(
			client_names.is_engagement_letter(
				"Engagement Letter - Jessie and Timothy Flanagan (draft).docx"
			)
		)
		self.assertTrue(
			client_names.is_engagement_letter("Engagement Agreement.pdf")
		)
		self.assertFalse(
			client_names.is_engagement_letter("Last Will - Jessie Flanagan (draft).docx")
		)

	def test_names_from_answers(self):
		values = {
			"a.client.first_name": "Timothy",
			"a.client.last_name": "Flanagan",
			"b.client.first_name": "Jessie",
			"b.client.last_name": "Flanagan",
		}
		self.assertEqual(
			"Jessie and Timothy Flanagan",
			client_names.display_name_from_values(values),
		)

	def test_one_answered_client_is_enough(self):
		self.assertEqual(
			"Leah McFail",
			client_names.display_name_from_values(
				{"a.client.first_name": "Leah", "a.client.last_name": "McFail"}
			),
		)
		self.assertIsNone(client_names.display_name_from_values({}))


class FolderNames(unittest.TestCase):
	def test_single_client_folder(self):
		self.assertEqual(
			"Leah McFail", client_names.display_name_from_folder("McFail, Leah")
		)

	def test_shared_surname_folder_is_alphabetized(self):
		self.assertEqual(
			"Jessie and Timothy Flanagan",
			client_names.display_name_from_folder("Flanagan, Timothy and Jessie"),
		)
		self.assertEqual(
			"Barbara and Mark Head",
			client_names.display_name_from_folder("Head, Mark and Barbara"),
		)

	def test_two_surnames_split_at_the_last_comma(self):
		self.assertEqual(
			"Sarah Olsen and Jeremy Valdez",
			client_names.display_name_from_folder("Olsen, Sarah and Valdez, Jeremy"),
		)

	def test_a_second_full_name_without_a_comma_is_a_different_surname(self):
		self.assertEqual(
			"Maura Firth and Matthew Mientka",
			client_names.display_name_from_folder(
				"Firth, Maura and Matthew Mientka"
			),
		)
		self.assertEqual(
			"Mary Havlovick and Margaret Keenan",
			client_names.display_name_from_folder(
				"Keenan, Margaret and Mary Havlovick"
			),
		)

	def test_an_ampersand_is_a_conjunction(self):
		self.assertEqual(
			"Kathryn Ryan and Margaret Schwab",
			client_names.display_name_from_folder("Ryan, Kathryn & Schwab, Margaret"),
		)

	def test_a_parenthetical_is_dropped_from_the_given_name(self):
		self.assertEqual(
			"Jonathan and Molly Cipiti",
			client_names.display_name_from_folder(
				"Cipiti, Molly (Bolthouse) and Jonathan"
			),
		)

	def test_a_surname_with_a_space_survives(self):
		self.assertEqual(
			"Diana and John Romero Campbell",
			client_names.display_name_from_folder(
				"Romero Campbell, Diana and John"
			),
		)

	def test_an_entity_suffix_is_left_alone(self):
		self.assertIsNone(
			client_names.display_name_from_folder(
				"Williams, John and Mary, Edelson SNT"
			)
		)

	def test_a_folder_without_the_firm_shape_is_left_alone(self):
		self.assertIsNone(client_names.display_name_from_folder("New Client"))
		self.assertIsNone(client_names.display_name_from_folder("Durand"))


class GeneratedNames(unittest.TestCase):
	def test_the_questionnaire_and_report_take_the_client_name(self):
		values = {
			"a.client.first_name": "Timothy",
			"a.client.last_name": "Flanagan",
			"b.client.first_name": "Jessie",
			"b.client.last_name": "Flanagan",
		}
		self.assertEqual(
			"Questionnaire - Jessie and Timothy Flanagan.pdf",
			client_names.questionnaire_filename(values, "Flanagan, Timothy and Jessie"),
		)
		self.assertEqual(
			"Conversion Report - Jessie and Timothy Flanagan.md",
			client_names.report_filename(values, "Flanagan, Timothy and Jessie"),
		)

	def test_an_unreadable_name_falls_back_to_the_fixed_file(self):
		self.assertEqual(
			"Questionnaire.pdf",
			client_names.questionnaire_filename({}, "New Client"),
		)
		self.assertEqual(
			"Conversion Report.md",
			client_names.report_filename({}, "New Client"),
		)


class FileNameSafety(unittest.TestCase):
	def test_unsafe_characters_are_replaced(self):
		self.assertEqual(
			"Jessie and Timothy Flanagan",
			client_names.sanitize_name('Jessie and Timothy Flanagan'),
		)
		self.assertEqual(
			"Jessie - Timothy",
			client_names.sanitize_name("Jessie / Timothy"),
		)


if __name__ == "__main__":
	unittest.main()
