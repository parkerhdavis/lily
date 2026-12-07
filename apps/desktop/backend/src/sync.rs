// SPDX-License-Identifier: AGPL-3.0-or-later
//! Decide whether a Dropbox-backed client folder may be changed.
//!
//! Lily can keep client folders under a Dropbox root, where the local files
//! can be behind the cloud copy. This module is the one place that decides
//! whether a folder is settled: a folder inside the configured Dropbox root is
//! changed only while `dropbox filestatus` reports it `up to date`. Every other
//! answer — syncing, uploading, downloading, connecting, paused, an error, a
//! missing CLI, a missing folder, a failed command, or unreadable output — holds
//! the action and reports exactly what Dropbox said.
//!
//! The check is only made inside the root. A folder elsewhere on disk is not
//! Dropbox-backed, so the CLI is never run for it and its behavior is unchanged.

use std::env;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::process::Command;

/// The only `filestatus` answer that releases a folder.
const UP_TO_DATE: &str = "up to date";

/// Bare status lines the command is known to print without its path prefix.
const BARE_STATUSES: [&str; 11] = [
    "up to date",
    "syncing",
    "uploading",
    "downloading",
    "connecting",
    "paused",
    "error",
    "file doesn't exist",
    "not found",
    "not synced",
    "unwatched",
];

/// What Lily enforces when a folder is Dropbox-backed.
const RELEASE_RULE: &str =
    "Lily changes a Dropbox-backed folder only while `dropbox filestatus` reports \"up to date\".";

/// The root and CLI a check uses, resolved once for a command.
#[derive(Debug, Clone)]
pub struct SyncPolicy {
    root: Option<PathBuf>,
    cli: OsString,
    #[cfg(test)]
    stub: Option<SyncCheck>,
}

impl SyncPolicy {
    /// A policy for an explicit root and CLI, as tests need to avoid the live
    /// Dropbox installation.
    #[cfg(test)]
    pub fn new(root: impl Into<PathBuf>, cli: impl Into<OsString>) -> Self {
        Self {
            root: Some(root.into()),
            cli: cli.into(),
            stub: None,
        }
    }

    /// A policy that reports a fixed answer, so a command test never spawns a
    /// process.
    #[cfg(test)]
    pub fn stubbed(root: impl Into<PathBuf>, check: SyncCheck) -> Self {
        Self {
            root: Some(root.into()),
            cli: OsString::from("stub-dropbox"),
            stub: Some(check),
        }
    }

    /// A policy that reports Dropbox's `status` for `folder`.
    #[cfg(test)]
    pub fn holding(root: impl Into<PathBuf>, status: &str, folder: &Path) -> Self {
        if is_up_to_date(status) {
            return Self::released(root);
        }
        Self::stubbed(root, hold_for_status(status, folder))
    }

    /// A policy that releases every folder in its root as up to date.
    #[cfg(test)]
    pub fn released(root: impl Into<PathBuf>) -> Self {
        Self::stubbed(root, SyncCheck::ready("up to date".to_string()))
    }

    /// The configured policy: the root from the app settings, with
    /// `LILY_DROPBOX_ROOT` and `LILY_DROPBOX_CLI` as overrides, or no root.
    pub fn from_settings() -> Self {
        let root = env::var_os("LILY_DROPBOX_ROOT")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                crate::settings::load_settings()
                    .ok()
                    .and_then(|settings| settings.dropbox_root)
                    .filter(|root| !root.trim().is_empty())
                    .map(PathBuf::from)
            });
        let cli = env::var_os("LILY_DROPBOX_CLI")
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| OsString::from("dropbox"));
        Self {
            root,
            cli,
            #[cfg(test)]
            stub: None,
        }
    }

    /// Whether this folder sits inside the root the policy guards.
    pub fn applies_to(&self, folder: &Path) -> bool {
        self.root
            .as_deref()
            .is_some_and(|root| is_within(root, folder))
    }

    /// The gate's decision for one folder. A folder outside the root is ready
    /// without a Dropbox call.
    pub fn check(&self, folder: &Path) -> SyncCheck {
        if !self.applies_to(folder) {
            return SyncCheck::outside();
        }
        #[cfg(test)]
        if let Some(stub) = &self.stub {
            return stub.clone();
        }
        check_filestatus(&self.cli, folder)
    }

    /// The message that holds a change, when the folder may not be changed.
    pub fn blocking_message(&self, folder: &Path) -> Option<String> {
        let check = self.check(folder);
        (!check.ready).then_some(check.message)
    }
}

/// One folder's readiness, and what produced the answer.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SyncCheck {
    /// Whether the folder is inside the Dropbox root, so a check was required.
    pub applies: bool,
    pub ready: bool,
    /// The status Dropbox reported, when the output parsed.
    pub status: Option<String>,
    /// A readable, actionable hold, empty when the folder is ready.
    pub message: String,
}

impl SyncCheck {
    fn outside() -> Self {
        Self {
            applies: false,
            ready: true,
            status: None,
            message: String::new(),
        }
    }

    fn ready(status: String) -> Self {
        Self {
            applies: true,
            ready: true,
            status: Some(status),
            message: String::new(),
        }
    }

    fn hold(status: Option<String>, message: String) -> Self {
        Self {
            applies: true,
            ready: false,
            status,
            message,
        }
    }
}

/// Whether a folder sits at or below a root, resolving symlinks when they exist.
pub fn is_within(root: &Path, folder: &Path) -> bool {
    let root = normalize(root);
    let folder = normalize(folder);
    folder == root || folder.starts_with(&root)
}

fn normalize(path: &Path) -> PathBuf {
    if let Ok(canonical) = fs::canonicalize(path) {
        return canonical;
    }
    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        env::current_dir()
            .map(|current| current.join(path))
            .unwrap_or_else(|_| path.to_path_buf())
    };
    clean(&absolute)
}

fn clean(path: &Path) -> PathBuf {
    let mut cleaned = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                cleaned.pop();
            }
            other => cleaned.push(other.as_os_str()),
        }
    }
    cleaned
}

/// The status text from one `dropbox filestatus` line, e.g. `up to date`.
///
/// The command prints `<path>: <status>`. Reading from the final `": "` keeps a
/// path that contains a colon from being mistaken for the status. A bare line
/// counts only when it is one of the statuses the command is known to print.
pub fn parse_filestatus(output: &str) -> Option<String> {
    for line in output.lines() {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        if let Some((_, status)) = line.rsplit_once(": ") {
            let status = status.trim();
            if !status.is_empty() {
                return Some(status.to_string());
            }
        }
        if BARE_STATUSES.contains(&normalized_status(line).as_str()) {
            return Some(line.to_string());
        }
    }
    None
}

/// A status's comparable form: lowercase, with hyphens and underscores read as
/// spaces, so `Up-to-Date` is the same answer as `up to date`.
pub fn normalized_status(status: &str) -> String {
    status
        .to_lowercase()
        .replace(['-', '_'], " ")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

pub fn is_up_to_date(status: &str) -> bool {
    normalized_status(status) == UP_TO_DATE
}

enum FilestatusReply {
    /// The command ran.
    Output {
        success: bool,
        code: Option<i32>,
        stdout: String,
        stderr: String,
    },
    /// The command could not be started.
    Failed(String),
}

fn check_filestatus(cli: &OsStr, folder: &Path) -> SyncCheck {
    if !folder.is_dir() {
        return SyncCheck::hold(
            None,
            format!(
                "Dropbox sync could not be checked for {}. The client folder does not exist. {RELEASE_RULE}",
                folder.display()
            ),
        );
    }
    let reply = match Command::new(cli)
        .arg("filestatus")
        .arg(folder)
        .output()
    {
        Ok(output) => FilestatusReply::Output {
            success: output.status.success(),
            code: output.status.code(),
            stdout: String::from_utf8_lossy(&output.stdout).to_string(),
            stderr: String::from_utf8_lossy(&output.stderr).to_string(),
        },
        Err(error) => FilestatusReply::Failed(error.to_string()),
    };
    classify_filestatus(cli, folder, reply)
}

fn classify_filestatus(cli: &OsStr, folder: &Path, reply: FilestatusReply) -> SyncCheck {
    let (success, code, stdout, stderr) = match reply {
        FilestatusReply::Failed(error) => {
            return SyncCheck::hold(
                None,
                format!(
                    "Dropbox sync could not be checked for {}: the Dropbox CLI ({}) could not be run: {error}. Install or start Dropbox, then try again. {RELEASE_RULE}",
                    folder.display(),
                    cli.to_string_lossy()
                ),
            );
        }
        FilestatusReply::Output {
            success,
            code,
            stdout,
            stderr,
        } => (success, code, stdout, stderr),
    };
    if !success {
        let detail = first_detail(&stderr).or_else(|| first_detail(&stdout));
        let code = code
            .map(|value| value.to_string())
            .unwrap_or_else(|| "without a status code".to_string());
        return SyncCheck::hold(
            None,
            format!(
                "Dropbox sync could not be checked for {}: `{}` exited {}: {}. Resolve the failure, then try again. {RELEASE_RULE}",
                folder.display(),
                cli.to_string_lossy(),
                code,
                detail.unwrap_or_else(|| "no output".to_string())
            ),
        );
    }
    let Some(status) = parse_filestatus(&stdout) else {
        let detail = first_detail(&stdout).or_else(|| first_detail(&stderr));
        return SyncCheck::hold(
            None,
            format!(
                "Dropbox sync could not be checked for {}: `{} filestatus` printed no readable status: {}. {RELEASE_RULE}",
                folder.display(),
                cli.to_string_lossy(),
                detail.unwrap_or_else(|| "no output".to_string())
            ),
        );
    };
    if is_up_to_date(&status) {
        return SyncCheck::ready(status);
    }
    hold_for_status(&status, folder)
}

fn hold_for_status(status: &str, folder: &Path) -> SyncCheck {
    let message = format!(
        "Dropbox reports \"{status}\" for {}. {RELEASE_RULE} {}",
        folder.display(),
        advice_for(&normalized_status(status))
    );
    SyncCheck::hold(Some(status.to_string()), message)
}

fn first_detail(text: &str) -> Option<String> {
    let lines: Vec<&str> = text
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    if lines.is_empty() {
        return None;
    }
    let detail: String = lines.join(" ");
    if detail.chars().count() > 400 {
        let mut shortened: String = detail.chars().take(400).collect();
        shortened.push_str("...");
        Some(shortened)
    } else {
        Some(detail)
    }
}

fn advice_for(status: &str) -> &'static str {
    match status {
        "syncing" | "uploading" | "downloading" => {
            "Wait for Dropbox to finish syncing this folder, then try again."
        }
        "connecting" => "Wait for Dropbox to connect, then try again.",
        "paused" => "Resume Dropbox syncing, then try again.",
        "error" => "Resolve the Dropbox error for this folder, then try again.",
        "file doesn't exist" | "not found" => {
            "Make sure the folder exists in Dropbox, then try again."
        }
        _ => "Wait until Dropbox reports the folder \"up to date\", then try again.",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use uuid::Uuid;

    fn temp_root(label: &str) -> PathBuf {
        let root = env::temp_dir().join(format!("lily-sync-{}-{}", label, Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        root
    }

    fn output(folder: &Path, stdout: &str) -> FilestatusReply {
        FilestatusReply::Output {
            success: true,
            code: Some(0),
            stdout: format!("{}: {stdout}\n", folder.display()),
            stderr: String::new(),
        }
    }

    #[test]
    fn a_filestatus_line_yields_its_status() {
        assert_eq!(
            Some("up to date".to_string()),
            parse_filestatus("/client: up to date\n")
        );
        assert_eq!(
            Some("syncing".to_string()),
            parse_filestatus("/client with: colon: syncing\n")
        );
        assert_eq!(Some("up to date".to_string()), parse_filestatus("up to date"));
        assert_eq!(None, parse_filestatus(""));
        assert_eq!(None, parse_filestatus("Dropbox is not running\n"));
    }

    #[test]
    fn only_up_to_date_releases_a_folder() {
        assert!(is_up_to_date("up to date"));
        assert!(is_up_to_date("Up To Date"));
        assert!(is_up_to_date("up-to-date"));
        assert!(is_up_to_date("UP_TO_DATE"));
        assert!(!is_up_to_date("syncing"));
        assert!(!is_up_to_date("uploading"));
        assert!(!is_up_to_date("paused"));
        assert!(!is_up_to_date("error"));
        assert!(!is_up_to_date("file doesn't exist"));
    }

    #[test]
    fn the_root_holds_the_folder_at_or_below_it() {
        let root = Path::new("/dropbox/Estate Planning Files");
        assert!(is_within(root, &root.join("Flanagan")));
        assert!(is_within(root, root));
        assert!(!is_within(root, &root.with_file_name("Other")));
        assert!(!is_within(
            root,
            Path::new("/dropbox/Estate Planning Files Old/Flanagan")
        ));
    }

    #[test]
    fn a_folder_outside_the_root_is_ready_without_a_dropbox_call() {
        let root = temp_root("outside-root");
        let elsewhere = temp_root("outside-folder");
        // A CLI that does not exist proves the call is never made: if it were,
        // the check would hold with "could not be run".
        let policy = SyncPolicy::new(&root, root.join("missing-dropbox"));

        let check = policy.check(&elsewhere);
        assert!(!check.applies);
        assert!(check.ready);
        assert!(check.status.is_none());
        assert!(check.message.is_empty());
        let _ = fs::remove_dir_all(&root);
        let _ = fs::remove_dir_all(&elsewhere);
    }

    #[test]
    fn a_policy_without_a_root_never_checks_dropbox() {
        let policy = SyncPolicy {
            root: None,
            cli: OsString::from("missing-dropbox"),
            stub: None,
        };
        let check = policy.check(Path::new("/dropbox/Flanagan"));
        assert!(!check.applies);
        assert!(check.ready);
        assert!(check.status.is_none());
        assert!(check.message.is_empty());
    }

    #[test]
    fn an_up_to_date_folder_is_ready() {
        let folder = Path::new("/dropbox/Flanagan");
        let check = classify_filestatus(OsStr::new("dropbox"), folder, output(folder, "Up-to-Date"));
        assert!(check.applies);
        assert!(check.ready, "{}", check.message);
        assert_eq!(Some("Up-to-Date".to_string()), check.status);
        assert!(check.message.is_empty());
    }

    #[test]
    fn every_non_ready_answer_holds_and_names_what_happened() {
        let folder = Path::new("/dropbox/Flanagan");
        let cases: [(&str, &str); 7] = [
            ("syncing", "syncing"),
            ("uploading", "uploading"),
            ("downloading", "downloading"),
            ("connecting", "connecting"),
            ("paused", "paused"),
            ("error", "error"),
            ("File doesn't exist", "File doesn't exist"),
        ];
        for (status, expected) in cases {
            let check = classify_filestatus(OsStr::new("dropbox"), folder, output(folder, status));
            assert!(!check.ready, "{} was treated as ready", status);
            assert_eq!(Some(status.to_string()), check.status, "{}", check.message);
            assert!(
                check.message.contains(expected),
                "{} did not name the status: {}",
                status,
                check.message
            );
            assert!(check.message.contains("up to date"));
        }
    }

    #[test]
    fn a_failed_command_or_unreadable_output_holds() {
        let folder = Path::new("/dropbox/Flanagan");

        let failed = FilestatusReply::Output {
            success: false,
            code: Some(1),
            stdout: String::new(),
            stderr: "Dropbox is not running\n".to_string(),
        };
        let check = classify_filestatus(OsStr::new("dropbox"), folder, failed);
        assert!(!check.ready);
        assert!(
            check.message.contains("Dropbox is not running"),
            "{}",
            check.message
        );
        assert!(check.message.contains("exited 1"));

        let unreadable = FilestatusReply::Output {
            success: true,
            code: Some(0),
            stdout: "not a filestatus answer\n".to_string(),
            stderr: String::new(),
        };
        let check = classify_filestatus(OsStr::new("dropbox"), folder, unreadable);
        assert!(!check.ready);
        assert!(
            check.message.contains("no readable status"),
            "{}",
            check.message
        );
        assert!(
            check.message.contains("not a filestatus answer"),
            "{}",
            check.message
        );
    }

    #[test]
    fn a_missing_cli_or_folder_holds_with_a_readable_reason() {
        let folder = Path::new("/dropbox/Flanagan");
        let check = classify_filestatus(
            OsStr::new("no-such-dropbox"),
            folder,
            FilestatusReply::Failed("No such file or directory".to_string()),
        );
        assert!(!check.ready);
        assert!(check.message.contains("could not be run"), "{}", check.message);
        assert!(
            check.message.contains("No such file or directory"),
            "{}",
            check.message
        );

        let root = temp_root("missing-folder");
        let missing_folder = root.join("Not Created");
        let check = check_filestatus(
            root.join("no-such-dropbox").as_os_str(),
            &missing_folder,
        );
        assert!(!check.ready);
        assert!(check.message.contains("does not exist"), "{}", check.message);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn the_command_check_reports_a_missing_cli() {
        let root = temp_root("real-check-missing-cli");
        let client = root.join("Flanagan");
        fs::create_dir_all(&client).unwrap();

        let check = check_filestatus(root.join("no-such-dropbox").as_os_str(), &client);
        assert!(!check.ready);
        assert!(check.message.contains("could not be run"), "{}", check.message);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn a_stubbed_policy_reports_its_answer_without_a_process() {
        let root = temp_root("stub-root");
        let folder = root.join("Flanagan");
        fs::create_dir_all(&folder).unwrap();

        assert!(SyncPolicy::released(&root).check(&folder).ready);
        let held = SyncPolicy::holding(&root, "syncing", &folder).check(&folder);
        assert!(!held.ready);
        assert!(held.message.contains("Dropbox reports \"syncing\""), "{}", held.message);
        let _ = fs::remove_dir_all(&root);
    }
}
