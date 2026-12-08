// SPDX-License-Identifier: AGPL-3.0-or-later
//! The firm's client-name and status-suffix conventions for client files.
//!
//! A document name is `<Document> - <Name> (<status>)`. The name is the full
//! client name: `First Last` for one client, `FirstA and FirstB Surname` for a
//! couple sharing a surname, and `FirstA LastA and FirstB LastB` for a couple
//! whose surnames differ. Names are ordered by surname and then first name, so
//! a couple reads the same way in every file.
//!
//! The status suffix is the file's lifecycle state, not a property of its
//! contents: `(draft)` is a working draft, `(ready)` is signature-ready, and
//! `(signed)` is executed. `(review)` is the retired marker Lily used before
//! the six-step lifecycle; it is read as a draft and rewritten by Organize.

pub const DRAFT_SUFFIX: &str = " (draft)";
pub const READY_SUFFIX: &str = " (ready)";
pub const SIGNED_SUFFIX: &str = " (signed)";
pub const LEGACY_REVIEW_SUFFIX: &str = " (review)";
pub const ALL_STATUS_SUFFIXES: [&str; 4] = [
	DRAFT_SUFFIX,
	READY_SUFFIX,
	SIGNED_SUFFIX,
	LEGACY_REVIEW_SUFFIX,
];

/// The document stem without any status or legacy review marker.
pub fn strip_status_suffix(stem: &str) -> &str {
	let lowered = stem.to_lowercase();
	for suffix in ALL_STATUS_SUFFIXES {
		if lowered.ends_with(&suffix.to_lowercase()) {
			return stem.get(..stem.len() - suffix.len()).unwrap_or(stem);
		}
	}
	stem
}

/// The status marker a stem carries, in its canonical spelling.
pub fn status_suffix(stem: &str) -> Option<&'static str> {
	let lowered = stem.to_lowercase();
	ALL_STATUS_SUFFIXES
		.into_iter()
		.find(|suffix| lowered.ends_with(&suffix.to_lowercase()))
}

/// The stem with one status marker, replacing any it already carries.
pub fn with_status_suffix(stem: &str, suffix: &str) -> String {
	format!("{}{}", strip_status_suffix(stem), suffix)
}

/// A client name safe to put in a file name on Windows and Android too.
pub fn sanitize_name(value: &str) -> String {
	let mut result: String = value
		.chars()
		.map(|character| match character {
			'<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*' | '#' | '^' | '['
			| ']' => '-',
			control if control.is_control() => '-',
			other => other,
		})
		.collect();
	while result.ends_with(' ') || result.ends_with('.') {
		result.pop();
	}
	result.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// A first-name field without a parenthetical former or preferred name.
fn clean_first(value: &str) -> String {
	let mut result = String::new();
	let mut depth = 0usize;
	for character in value.chars() {
		match character {
			'(' => depth += 1,
			')' if depth > 0 => depth -= 1,
			_ if depth == 0 => result.push(character),
			_ => {}
		}
	}
	let cleaned = sanitize_name(&result);
	if cleaned.is_empty() {
		sanitize_name(value)
	} else {
		cleaned
	}
}

/// One client's file-name form, `First Last`.
pub fn person_name(first: &str, last: &str) -> String {
	let first = clean_first(first);
	let last = sanitize_name(last);
	[first, last]
		.into_iter()
		.filter(|part| !part.is_empty())
		.collect::<Vec<_>>()
		.join(" ")
}

fn sort_key(person: &(String, String)) -> (String, String) {
	(person.1.to_lowercase(), person.0.to_lowercase())
}

/// The file-name form for one or two clients.
///
/// Two clients are ordered by surname and then first name. When they share a
/// surname, it is written once: `Jessie and Timothy Flanagan`. Otherwise each
/// keeps the full name: `Sarah Olsen and Jeremy Valdez`.
pub fn joint_name(people: &[(String, String)]) -> String {
	let mut cleaned: Vec<(String, String)> = people
		.iter()
		.map(|(first, last)| (clean_first(first), sanitize_name(last)))
		.filter(|(first, last)| !first.is_empty() || !last.is_empty())
		.collect();
	if cleaned.is_empty() {
		return String::new();
	}
	if cleaned.len() == 1 {
		return person_name(&cleaned[0].0, &cleaned[0].1);
	}
	cleaned.sort_by_key(sort_key);
	let (first_a, last_a) = &cleaned[0];
	let (first_b, last_b) = &cleaned[1];
	if !last_a.is_empty()
		&& !first_a.is_empty()
		&& !first_b.is_empty()
		&& last_a.eq_ignore_ascii_case(last_b)
	{
		return format!("{first_a} and {first_b} {last_a}");
	}
	format!(
		"{} and {}",
		person_name(first_a, last_a),
		person_name(first_b, last_b)
	)
}

/// Split `Last, First and First Last` at the top-level conjunction.
fn split_couple(folder_name: &str) -> Option<Vec<String>> {
	let name = folder_name.replace(" & ", " and ");
	let mut depth = 0usize;
	for (index, character) in name.char_indices() {
		match character {
			'(' => depth += 1,
			')' => depth = depth.saturating_sub(1),
			_ if depth == 0 => {
				let rest = &name[index..];
				if rest
					.get(..5)
					.is_some_and(|prefix| prefix.eq_ignore_ascii_case(" and "))
				{
					let left = name[..index].trim();
					let right = name[index + 5..].trim();
					return (!left.is_empty() && !right.is_empty())
						.then(|| vec![left.to_string(), right.to_string()]);
				}
			}
			_ => {}
		}
	}
	(!name.trim().is_empty()).then(|| vec![name.trim().to_string()])
}

fn has_entity(value: &str) -> bool {
	value
		.split(|character: char| !character.is_alphanumeric())
		.any(|word| {
			matches!(
				word.to_lowercase().as_str(),
				"snt" | "llc" | "inc" | "esq" | "trust"
			)
		})
}

/// The display name for a firm folder named `Last, First and First Last`.
///
/// The parser handles the three forms the firm uses: one client
/// (`McFail, Leah`), a couple sharing a surname (`Flanagan, Timothy and Jessie`),
/// and a couple whose surnames differ (`Olsen, Sarah and Valdez, Jeremy` or
/// `Firth, Maura and Matthew Mientka`). A name it cannot read confidently
/// returns `None` so Organize proposes nothing rather than guessing at a rename.
pub fn display_name_from_folder(folder_name: &str) -> Option<String> {
	if has_entity(folder_name) {
		return None;
	}
	let parts = split_couple(folder_name)?;
	if parts.len() > 2 {
		return None;
	}
	let (surname, given) = parts[0].split_once(',')?;
	if surname.trim().is_empty() || given.trim().is_empty() {
		return None;
	}
	let mut people = vec![(
		clean_first(given),
		sanitize_name(surname.trim()),
	)];
	if parts.len() == 2 {
		let second = parts[1].trim();
		if let Some((second_surname, second_given)) = second.split_once(',') {
			if second_surname.trim().is_empty() || second_given.trim().is_empty() {
				return None;
			}
			people.push((
				clean_first(second_given),
				sanitize_name(second_surname.trim()),
			));
		} else if second.contains(' ') {
			let (second_given, second_surname) = second.rsplit_once(' ')?;
			if second_given.trim().is_empty() || second_surname.trim().is_empty() {
				return None;
			}
			people.push((
				clean_first(second_given),
				sanitize_name(second_surname.trim()),
			));
		} else {
			people.push((clean_first(second), people[0].1.clone()));
		}
	}
	let name = joint_name(&people);
	(!name.is_empty()).then_some(name)
}

/// The firm's folder form for one or two clients.
///
/// A single client is `Last, First`; a couple sharing a surname is
/// `Last, FirstA and FirstB`; a couple with different surnames is
/// `LastA, FirstA and LastB, FirstB`. The two clients are ordered by surname
/// and then first name, the same order the document names use.
pub fn folder_name(people: &[(String, String)]) -> String {
    let mut cleaned: Vec<(String, String)> = people
        .iter()
        .map(|(first, last)| (clean_first(first), sanitize_name(last)))
        .filter(|(first, last)| !first.is_empty() || !last.is_empty())
        .collect();
    if cleaned.is_empty() {
        return String::new();
    }
    if cleaned.len() == 1 {
        let (first, last) = &cleaned[0];
        return match (first.is_empty(), last.is_empty()) {
            (false, false) => format!("{last}, {first}"),
            (false, true) => first.clone(),
            _ => last.clone(),
        };
    }
    cleaned.sort_by_key(sort_key);
    let (first_a, last_a) = &cleaned[0];
    let (first_b, last_b) = &cleaned[1];
    if !last_a.is_empty()
        && !first_a.is_empty()
        && !first_b.is_empty()
        && last_a.eq_ignore_ascii_case(last_b)
    {
        return format!("{last_a}, {first_a} and {first_b}");
    }
    format!("{last_a}, {first_a} and {last_b}, {first_b}")
}

/// Whether an engagement letter is named in a way the lifecycle recognizes.
pub fn is_engagement_letter(name: &str) -> bool {
	let lowered = name.to_lowercase();
	lowered.contains("engagement") && (lowered.contains("letter") || lowered.contains("agreement"))
}

/// The stage a document with this status belongs in.
///
/// The engagement letter is the exception: its draft and ready copies belong
/// in Preparation, and only the signed copy belongs in Engagement.
pub fn stage_for_status(status: &str, engagement_letter: bool) -> &'static str {
	match (status, engagement_letter) {
		(DRAFT_SUFFIX, true) | (READY_SUFFIX, true) | (LEGACY_REVIEW_SUFFIX, true) => {
			crate::client_folders::PREPARATION_DIR
		}
		(SIGNED_SUFFIX, true) => crate::client_folders::ENGAGEMENT_DIR,
		(DRAFT_SUFFIX, false) | (LEGACY_REVIEW_SUFFIX, false) => {
			crate::client_folders::DRAFTS_DIR
		}
		(READY_SUFFIX, false) => crate::client_folders::FINALS_DIR,
		(SIGNED_SUFFIX, false) => crate::client_folders::SIGNED_DIR,
		_ => "",
	}
}

#[cfg(test)]
mod tests {
	use super::*;

	fn people(pairs: &[(&str, &str)]) -> Vec<(String, String)> {
		pairs
			.iter()
			.map(|(first, last)| (first.to_string(), last.to_string()))
			.collect()
	}

	#[test]
	fn a_status_marker_is_replaced_not_stacked() {
		assert_eq!(
			"Last Will - Jessie Flanagan (draft)",
			with_status_suffix("Last Will - Jessie Flanagan (review)", DRAFT_SUFFIX)
		);
		assert_eq!(
			"Last Will - Jessie Flanagan (ready)",
			with_status_suffix("Last Will - Jessie Flanagan (draft)", READY_SUFFIX)
		);
	}

	#[test]
	fn each_marker_is_read_in_its_canonical_spelling() {
		assert_eq!(DRAFT_SUFFIX, status_suffix("Last Will (DRAFT)").unwrap());
		assert_eq!(
			LEGACY_REVIEW_SUFFIX,
			status_suffix("Last Will (review)").unwrap()
		);
		assert!(status_suffix("Last Will").is_none());
	}

	#[test]
	fn a_single_client_is_first_last() {
		assert_eq!("Leah McFail", joint_name(&people(&[("Leah", "McFail")])));
	}

	#[test]
	fn a_shared_surname_is_written_once() {
		assert_eq!(
			"Jessie and Timothy Flanagan",
			joint_name(&people(&[("Timothy", "Flanagan"), ("Jessie", "Flanagan")]))
		);
	}

	#[test]
	fn different_surnames_sort_by_surname_then_first_name() {
		assert_eq!(
			"Sarah Olsen and Jeremy Valdez",
			joint_name(&people(&[("Jeremy", "Valdez"), ("Sarah", "Olsen")]))
		);
		assert_eq!(
			"Mary Havlovick and Margaret Keenan",
			joint_name(&people(&[("Margaret", "Keenan"), ("Mary", "Havlovick")]))
		);
	}

	#[test]
	fn a_middle_name_is_not_part_of_the_file_name() {
		assert_eq!("Timothy Flanagan", person_name("Timothy", "Flanagan"));
	}

	#[test]
	fn the_folder_form_is_alphabetized_too() {
		assert_eq!(
			"Flanagan, Jessie and Timothy",
			folder_name(&people(&[("Timothy", "Flanagan"), ("Jessie", "Flanagan")]))
		);
		assert_eq!(
			"Olsen, Sarah and Valdez, Jeremy",
			folder_name(&people(&[("Jeremy", "Valdez"), ("Sarah", "Olsen")]))
		);
		assert_eq!("McFail, Leah", folder_name(&people(&[("Leah", "McFail")])));
	}

	#[test]
	fn a_single_client_folder_reads_as_first_last() {
		assert_eq!(
			Some("Leah McFail".to_string()),
			display_name_from_folder("McFail, Leah")
		);
	}

	#[test]
	fn a_shared_surname_folder_is_alphabetized() {
		assert_eq!(
			Some("Jessie and Timothy Flanagan".to_string()),
			display_name_from_folder("Flanagan, Timothy and Jessie")
		);
		assert_eq!(
			Some("Barbara and Mark Head".to_string()),
			display_name_from_folder("Head, Mark and Barbara")
		);
	}

	#[test]
	fn two_surnames_split_at_the_comma() {
		assert_eq!(
			Some("Sarah Olsen and Jeremy Valdez".to_string()),
			display_name_from_folder("Olsen, Sarah and Valdez, Jeremy")
		);
	}

	#[test]
	fn a_second_full_name_without_a_comma_is_a_different_surname() {
		assert_eq!(
			Some("Maura Firth and Matthew Mientka".to_string()),
			display_name_from_folder("Firth, Maura and Matthew Mientka")
		);
		assert_eq!(
			Some("Mary Havlovick and Margaret Keenan".to_string()),
			display_name_from_folder("Keenan, Margaret and Mary Havlovick")
		);
	}

	#[test]
	fn an_ampersand_is_a_conjunction() {
		assert_eq!(
			Some("Kathryn Ryan and Margaret Schwab".to_string()),
			display_name_from_folder("Ryan, Kathryn & Schwab, Margaret")
		);
	}

	#[test]
	fn a_parenthetical_is_dropped_from_the_given_name() {
		assert_eq!(
			Some("Jonathan and Molly Cipiti".to_string()),
			display_name_from_folder("Cipiti, Molly (Bolthouse) and Jonathan")
		);
	}

	#[test]
	fn a_surname_with_a_space_survives() {
		assert_eq!(
			Some("Diana and John Romero Campbell".to_string()),
			display_name_from_folder("Romero Campbell, Diana and John")
		);
	}

	#[test]
	fn an_entity_suffix_is_left_alone() {
		assert_eq!(
			None,
			display_name_from_folder("Williams, John and Mary, Edelson SNT")
		);
	}

	#[test]
	fn a_folder_without_the_firm_shape_is_left_alone() {
		assert_eq!(None, display_name_from_folder("New Client"));
		assert_eq!(None, display_name_from_folder("Durand"));
	}

	#[test]
	fn an_engagement_letter_keeps_its_draft_and_ready_copies_in_preparation() {
		assert_eq!(
			crate::client_folders::PREPARATION_DIR,
			stage_for_status(DRAFT_SUFFIX, true)
		);
		assert_eq!(
			crate::client_folders::PREPARATION_DIR,
			stage_for_status(READY_SUFFIX, true)
		);
		assert_eq!(
			crate::client_folders::ENGAGEMENT_DIR,
			stage_for_status(SIGNED_SUFFIX, true)
		);
		assert_eq!(
			crate::client_folders::FINALS_DIR,
			stage_for_status(READY_SUFFIX, false)
		);
	}
}
