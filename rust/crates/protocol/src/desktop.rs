//! Single in-flight operation per private worker. Preview requests and marks use
//! immutable row numbers in the pinned session, never a display position.
use serde::{Deserialize, Serialize};
use serde_json::Value;
use shihui_core::Error;
use std::path::PathBuf;

// Desktop jobs gained mandatory resource limits and a separate location request.
pub const VERSION: u32 = 2;

#[derive(Debug, Default, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Filter {
    pub text: String,
    pub directory: String,
    pub category: u8,
    pub age: u8,
    pub size: u8,
    pub group: u8,
    pub sort: u8,
    pub prefix: bool,
}
#[derive(Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum Action {
    Hello {
        version: u32,
    },
    Devices,
    Inspect {
        image: PathBuf,
        sector: u32,
    },
    Scan {
        image: PathBuf,
        sector: u32,
        offset: Option<u64>,
        output: PathBuf,
        limit: u64,
        png: bool,
        jpeg: bool,
        office: bool,
        log: bool,
        assemble: bool,
    },
    Expand {
        output: PathBuf,
    },
    Open {
        path: PathBuf,
    },
    Resume {
        path: PathBuf,
        output: PathBuf,
    },
    Acquire {
        image: PathBuf,
        output: PathBuf,
        resume: bool,
        timeout: u64,
        retries: u64,
    },
    Page {
        filter: Filter,
        start: u32,
        focus: Option<u32>,
    },
    Select {
        mode: Selection,
        start: u32,
    },
    Preview {
        row: u32,
    },
    Location {
        row: u32,
    },
    Export {
        output: PathBuf,
        max_file_bytes: u64,
    },
    Cancel,
}
#[derive(Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Selection {
    Toggle(u32),
    All,
    Clear,
}
#[derive(Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub id: u64,
    pub action: Action,
}
#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Event {
    pub id: u64,
    pub done: bool,
    pub data: Value,
    pub error: Option<Error>,
}
