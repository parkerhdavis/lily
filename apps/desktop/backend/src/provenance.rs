// SPDX-License-Identifier: AGPL-3.0-or-later
//! SHA-256 hashing for the questionnaire receipt and the drafting plan.

use sha2::{Digest, Sha256};

pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    format!("{:x}", hasher.finalize())
}
