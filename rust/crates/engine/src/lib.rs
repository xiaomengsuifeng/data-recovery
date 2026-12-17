#![forbid(unsafe_code)]
//! Native read-only recovery engine.

mod acquisition;
mod checkpoint;
pub mod commands;
pub mod desktop;
mod export;
mod index;
pub mod native;
mod store;
#[cfg(feature = "r2-qa")]
pub mod synthetic;

use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, path::PathBuf};

pub use checkpoint::Checkpoint;

pub const MAX_CANDIDATES: u64 = 1_000_000;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Candidate {
    pub id: String,
    pub inode: String,
    pub raw: Vec<u8>,
    pub path: Option<String>,
    pub size: u64,
    pub mtime: i64,
    pub crtime: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Config {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub capture: Option<String>,
    pub algorithm: String,
    pub path: PathBuf,
    pub sha256: String,
    pub size: u64,
    pub sector: u32,
    pub offset: u64,
    pub code_page: u32,
    pub limit: u64,
}

#[derive(Default, Debug, Serialize)]
pub struct Batch {
    pub directory: Option<u64>,
    pub records: u64,
    pub files: Vec<Candidate>,
    pub discovered: Vec<()>,
    pub skipped: BTreeMap<&'static str, u64>,
    pub end_of_directory: bool,
    pub pending: usize,
}

pub(crate) fn is_fixture(c: &Config) -> bool {
    cfg!(feature = "r2-qa") && c.algorithm == "d3-synthetic-v1"
}

// Only in a separate QA build. The harness pins and terminates the process
// externally after observing this exact point. There is no unwind.
#[cfg(feature = "r2-qa")]
pub(crate) fn cut(point: &str, seq: u64) {
    if std::env::var("SHIHUI_R2_CUT").ok().as_deref() == Some(&format!("{point}:{seq}")) {
        eprintln!("r2_cut {point} {seq} {}", std::process::id());
        std::thread::sleep(std::time::Duration::from_secs(30));
        std::process::exit(91);
    }
}
