//! Native CLI command boundary. All commands run in-process without external tools.
use crate::{native, store::Store};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use shihui_core::{Error, Reader, Result, Source, inspect};
use shihui_platform::{Image, Output};
use shihui_protocol::MAX_FRAME;
use std::{
    collections::{BTreeMap, BTreeSet},
    io::{self, BufRead, Read, Write},
    path::PathBuf,
};

pub const USAGE: &str = "recovery doctor
recovery inspect IMAGE [--sector-size 512|1024|2048|4096] [--offset LBA] [--expect-sha256 HEX] [--output NEW]
recovery devices
recovery scan IMAGE --output NEW [--offset LBA --sector-size N --max-candidates N --full --deep-log --deep-png --reassemble-png --deep-jpeg --reassemble-jpeg --deep-office]
recovery resume-scan SESSION [--output NEW]
recovery acquire --file IMAGE --output NEW [--block-bytes N --retries N --timeout SECONDS]
recovery resume-acquire SESSION [--output NEW]
recovery recover SESSION --destination NEW [--id ID ... | --selected] [--max-file-bytes N] [--allow-unverified-progressive]
  Progressive JPEGs without an original length are skipped by default. They may be missing bytes even if the preview opens.
  A completed recovery with skipped, partial or failed files exits with code 1. Check recovery.json for details.
recovery verify EXPORT --manifest FILE [--output NEW_FILE]
recovery validate-fixture FIXTURE --output NEW [--deep-log --deep-png]
recovery preview SESSION --id ID
recovery preview-session SESSION (one JSON object per line with an id)
recovery query SESSION [--prefix TEXT | --contains TEXT] [--sort name|size] [--desc] [--limit 1..100] [--after CURSOR] [--selected]
recovery select SESSION --id ID [--id ID ...]
Live --disk and --volume acquisition is disabled before D8.";

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Sort {
    #[default]
    Name,
    Size,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(default, deny_unknown_fields)]
pub struct Query {
    pub prefix: Option<String>,
    pub contains: Option<String>,
    pub after: Option<String>,
    pub limit: u32,
    pub sort: Sort,
    pub desc: bool,
    pub selected: bool,
}
impl Default for Query {
    fn default() -> Self {
        Self {
            prefix: None,
            contains: None,
            after: None,
            limit: 100,
            sort: Sort::Name,
            desc: false,
            selected: false,
        }
    }
}

#[derive(Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case", tag = "op", deny_unknown_fields)]
pub enum Browse {
    Query { query: Query },
    Select { ids: Vec<String> },
}

pub fn valid_id(id: &str) -> bool {
    id.len() == 64
        && id
            .bytes()
            .all(|x| x.is_ascii_hexdigit() && !x.is_ascii_uppercase())
}

impl Query {
    pub fn validate(&self) -> Result<()> {
        if !(1..=100).contains(&self.limit)
            || (self.prefix.is_some() && self.contains.is_some())
            || [&self.prefix, &self.contains]
                .into_iter()
                .flatten()
                .any(|s| s.is_empty() || s.len() > 4096 || s.contains('\0'))
        {
            return Err(Error::Bounds);
        }
        if self
            .after
            .as_ref()
            .is_some_and(|cursor| cursor.len() > 256 || cursor.is_empty())
        {
            return Err(Error::StaleCursor);
        }
        Ok(())
    }
}

pub fn validate_ids(ids: &[String]) -> Result<()> {
    let mut seen = BTreeSet::new();
    if ids.is_empty() || ids.iter().any(|id| !valid_id(id) || !seen.insert(id)) {
        return Err(Error::InvalidSelection);
    }
    Ok(())
}

#[derive(Default)]
struct Flags {
    args: BTreeMap<String, String>,
    ids: Vec<String>,
    switches: BTreeSet<String>,
}

const SWITCHES: &[&str] = &[
    "--selected",
    "--desc",
    "--resume",
    "--full",
    "--deep-log",
    "--deep-png",
    "--deep-jpeg",
    "--deep-office",
    "--reassemble-png",
    "--reassemble-jpeg",
    "--allow-unverified-progressive",
];

impl Flags {
    fn parse(rest: &[String]) -> Result<Self> {
        let mut flags = Self::default();
        let mut parts = rest.iter();
        while let Some(key) = parts.next() {
            if SWITCHES.contains(&key.as_str()) {
                if !flags.switches.insert(key.clone()) {
                    return Err(Error::Protocol);
                }
                continue;
            }
            let value = parts.next().ok_or(Error::Protocol)?;
            if key == "--id" {
                flags.ids.push(value.clone());
            } else if value.is_empty() || flags.args.insert(key.clone(), value.clone()).is_some() {
                return Err(Error::Protocol);
            }
        }
        if !flags.ids.is_empty() {
            validate_ids(&flags.ids)?;
        }
        Ok(flags)
    }
    fn path(&mut self, key: &str) -> Result<PathBuf> {
        self.args
            .remove(key)
            .map(PathBuf::from)
            .ok_or(Error::Protocol)
    }
    fn number(&mut self, key: &str, default: u64) -> Result<u64> {
        self.args
            .remove(key)
            .map_or(Ok(default), |s| s.parse().map_err(|_| Error::Bounds))
    }
    fn finish(self) -> Result<()> {
        if self.args.is_empty() && self.switches.is_empty() && self.ids.is_empty() {
            Ok(())
        } else {
            Err(Error::Protocol)
        }
    }
}

pub(crate) fn devices() -> Result<Value> {
    #[cfg(windows)]
    {
        let drives = shihui_platform::disks::discover()?
            .into_iter()
            .map(|(root, v)| json!({"drive":root,"disks":v.ok().map(|x|x.disks())}))
            .collect::<Vec<_>>();
        Ok(json!({"drives":drives,"raw_access":false}))
    }
    #[cfg(not(windows))]
    {
        Err(Error::Unsupported)
    }
}

pub fn is_known(cmd: &str) -> bool {
    matches!(
        cmd,
        "doctor"
            | "inspect"
            | "devices"
            | "scan"
            | "resume-scan"
            | "acquire"
            | "resume-acquire"
            | "recover"
            | "verify"
            | "validate-fixture"
            | "preview"
            | "preview-session"
            | "query"
            | "select"
    )
}

pub fn is_native_format(cmd: &str) -> bool {
    matches!(
        cmd,
        "doctor"
            | "scan"
            | "resume-scan"
            | "acquire"
            | "resume-acquire"
            | "recover"
            | "verify"
            | "validate-fixture"
            | "preview"
    )
}

fn split_args(args: &[String], needs_input: bool) -> Result<(PathBuf, Flags)> {
    let mut input = None;
    let mut rest = Vec::new();
    let mut iter = args.iter();
    while let Some(arg) = iter.next() {
        if arg.starts_with("--") {
            if let Some((k, v)) = arg.split_once('=') {
                if SWITCHES.contains(&k) {
                    return Err(Error::Protocol);
                }
                rest.extend([k.to_owned(), v.to_owned()]);
            } else {
                rest.push(arg.clone());
                if !SWITCHES.contains(&arg.as_str()) {
                    let value = iter
                        .next()
                        .filter(|v| !v.starts_with("--"))
                        .ok_or(Error::Protocol)?;
                    rest.push(value.clone());
                }
            }
        } else if arg.is_empty() || !needs_input || input.replace(PathBuf::from(arg)).is_some() {
            return Err(Error::Protocol);
        }
    }
    if needs_input && input.is_none() {
        return Err(Error::Protocol);
    }
    Ok((input.unwrap_or_default(), Flags::parse(&rest)?))
}

fn run_inspect(path: PathBuf, mut f: Flags, stop: native::Stop) -> Result<Value> {
    let sector: u32 = f
        .number("--sector-size", 512)?
        .try_into()
        .map_err(|_| Error::SectorSize)?;
    let offset = f
        .args
        .remove("--offset")
        .map(|s| s.parse::<u64>().map_err(|_| Error::Bounds))
        .transpose()?;
    let expected_sha256 = f.args.remove("--expect-sha256");
    if expected_sha256
        .as_deref()
        .is_some_and(|s| s.len() != 64 || !s.bytes().all(|v| v.is_ascii_hexdigit()))
    {
        return Err(Error::Protocol);
    }
    let output = f.args.remove("--output").map(PathBuf::from);
    f.finish()?;
    if stop() {
        return Err(Error::Cancelled);
    }
    let mut source = Image::open(&path)?;
    let output = output.as_deref().map(Output::prepare).transpose()?;
    let bytes = source.size();
    let mut reader = Reader::new(&mut source, stop)?;
    let partitions = inspect(&mut reader, sector, offset)?;
    let sha256 = reader.sha256(|done, total| {
        let _ = io::stderr().write_all(format!("sha256 {done}/{total}\n").as_bytes());
        Ok(())
    })?;
    source.recheck()?;
    if expected_sha256
        .as_deref()
        .is_some_and(|want| !sha256.eq_ignore_ascii_case(want))
    {
        return Err(Error::SourceChanged);
    }
    let report = json!({"bytes":bytes,"sha256":sha256,"partitions":partitions});
    if stop() {
        return Err(Error::Cancelled);
    }
    if let Some(output) = output {
        let data = serde_json::to_vec_pretty(&report).map_err(|_| Error::Output)?;
        output.save_inspection(&data)?;
    }
    Ok(report)
}

fn write_json(data: &Value) -> Result<()> {
    let mut out = io::stdout().lock();
    serde_json::to_writer(&mut out, data).map_err(|_| Error::Disconnected)?;
    writeln!(out)
        .and_then(|_| out.flush())
        .map_err(|_| Error::Disconnected)
}

pub fn wrap_report(result: Result<Value>) -> (Value, u8) {
    match result {
        Ok(value) => {
            let partial = value.get("incomplete").is_some()
                || ["skipped", "failed", "partial"]
                    .iter()
                    .any(|key| value[*key].as_u64().is_some_and(|n| n != 0));
            (
                json!({"status":if partial{"partial"}else{"completed"},"report":value}),
                u8::from(partial),
            )
        }
        Err(Error::Cancelled) => (json!({"status":"cancelled"}), 130),
        Err(Error::SessionBusy) => (
            json!({"status":"failed","error":"busy","hint":"会话被占用，请关闭使用该会话的程序后重试。"}),
            2,
        ),
        Err(Error::SessionReadOnly) => (
            json!({"status":"failed","error":"session_read_only","hint":"无法安全访问只读会话。请关闭占用程序，将整个会话目录连同日志复制到可写位置后重试。"}),
            2,
        ),
        Err(error) => (json!({"status":"failed","error":error}), 2),
    }
}

fn preview_session(path: PathBuf, stop: native::Stop) -> Result<Value> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Selection {
        id: String,
    }
    let mut task = native::Previews::open(&path, stop)?;
    write_json(&json!({"status":"ready"}))?;
    let mut input = io::stdin().lock();
    loop {
        if stop() {
            return Err(Error::Cancelled);
        }
        let mut line = Vec::new();
        let length = input
            .by_ref()
            .take((MAX_FRAME + 1) as u64)
            .read_until(b'\n', &mut line)
            .map_err(|_| Error::Io)?;
        if length == 0 {
            break;
        }
        if length > MAX_FRAME {
            return Err(Error::Limit);
        }
        let reply = match serde_json::from_slice::<Selection>(&line) {
            Ok(op) => task.preview(&op.id, stop),
            Err(_) => Err(Error::Protocol),
        };
        write_json(&wrap_report(reply).0)?;
    }
    Ok(json!({}))
}

pub fn run(
    cmd: &str,
    args: &[String],
    stop: native::Stop,
    notify: impl FnMut(&crate::Checkpoint) -> Result<()>,
) -> Result<Value> {
    if args
        .iter()
        .any(|v| v == "--tsk-bin" || v.starts_with("--tsk-bin="))
    {
        eprintln!("External TSK tools are not supported. Use native recovery without --tsk-bin.");
        return Err(Error::Unsupported);
    }
    if matches!(cmd, "recover" | "preview") {
        let mut ids = vec![];
        for (i, arg) in args.iter().enumerate() {
            if arg == "--id" {
                ids.push(args.get(i + 1).ok_or(Error::InvalidSelection)?.clone());
            } else if let Some(id) = arg.strip_prefix("--id=") {
                ids.push(id.to_owned());
            }
        }
        if !ids.is_empty() {
            validate_ids(&ids)?;
            if args.iter().any(|v| v == "--selected") {
                return Err(Error::InvalidSelection);
            }
        }
    }
    let needs_input = !matches!(cmd, "doctor" | "acquire" | "devices");
    let (path, mut f) = split_args(args, needs_input)?;
    match cmd {
        "doctor" => {
            f.finish()?;
            Ok(json!({
                "prototype_version": env!("CARGO_PKG_VERSION"),
                "executables": {},
                "versions": {"native": env!("CARGO_PKG_VERSION")},
                "input_mode": "raw_image_only",
                "filesystems": ["ntfs", "fat12", "fat16", "fat32", "exfat"],
                "live_acquisition": false,
                "preview": ["png", "jpeg", "gif", "bmp", "webp", "tiff", "text", "docx", "xlsx", "pptx", "odt", "hex"]
            }))
        }
        "devices" => {
            f.finish()?;
            devices()
        }
        "inspect" => run_inspect(path, f, stop),
        "scan" => {
            let output = f.path("--output")?;
            let assemble_png = f.switches.remove("--reassemble-png");
            let assemble_jpeg = f.switches.remove("--reassemble-jpeg");
            let jpeg = f.switches.remove("--deep-jpeg") || assemble_jpeg;
            let o = native::Options {
                full: f.switches.remove("--full"),
                image: path,
                sector: f
                    .number("--sector-size", 512)?
                    .try_into()
                    .map_err(|_| Error::SectorSize)?,
                offset: f.number("--offset", 0)?,
                limit: f.number("--max-candidates", 10000)?,
                log: f.switches.remove("--deep-log"),
                png: f.switches.remove("--deep-png") || assemble_png,
                jpeg,
                office: f.switches.remove("--deep-office"),
                assemble_png,
                assemble_jpeg,
            };
            f.finish()?;
            native::scan(&output, o, None, stop, notify)
        }
        "resume-scan" | "resume-acquire" => {
            let out = f.args.remove("--output").map(Into::into);
            f.finish()?;
            if cmd == "resume-scan" {
                native::resume(&path, out, stop, notify)
            } else {
                native::capture::resume(&path, out, stop, notify)
            }
        }
        "acquire" => {
            if f.args.contains_key("--volume") || f.args.contains_key("--disk") {
                eprintln!("Live devices are disabled before D8. Use --file with a regular image.");
                return Err(Error::Unsupported);
            }
            let file = f.path("--file")?;
            let output = f.path("--output")?;
            let settings = native::capture::Settings {
                block_bytes: f.number("--block-bytes", 16 << 20)?,
                retries: f.number("--retries", 1)?,
                timeout: f.number("--timeout", 30)?,
            };
            f.finish()?;
            native::capture::run(&output, file, settings, None, stop, notify)
        }
        "recover" => {
            let dest = f.path("--destination")?;
            let ids = std::mem::take(&mut f.ids);
            let selected = f.switches.remove("--selected");
            let mut options = crate::export::Options::safe(f.number("--max-file-bytes", 1 << 30)?);
            if f.switches.remove("--allow-unverified-progressive") {
                options.progressive = shihui_protocol::desktop::ProgressiveExport::Allow;
            }
            f.finish()?;
            native::recover(&path, &dest, &ids, selected, options, stop)
        }
        "preview" => {
            if f.ids.len() != 1 {
                return Err(Error::InvalidSelection);
            }
            let id = f.ids.remove(0);
            f.finish()?;
            native::Previews::open(&path, stop)?.preview(&id, stop)
        }
        "preview-session" => {
            f.finish()?;
            preview_session(path, stop)
        }
        "verify" => {
            let manifest = f.path("--manifest")?;
            let output = f.args.remove("--output").map(Into::into);
            f.finish()?;
            native::verify::run(&path, &manifest, output, stop)
        }
        "validate-fixture" => {
            let output = f.path("--output")?;
            let png = f.switches.remove("--deep-png");
            let log = f.switches.remove("--deep-log");
            f.finish()?;
            native::verify::fixture(&path, &output, png, log, stop)
        }
        "query" => {
            let query = Query {
                prefix: f.args.remove("--prefix"),
                contains: f.args.remove("--contains"),
                after: f.args.remove("--after"),
                limit: f
                    .number("--limit", 100)?
                    .try_into()
                    .map_err(|_| Error::Bounds)?,
                selected: f.switches.remove("--selected"),
                desc: f.switches.remove("--desc"),
                sort: match f.args.remove("--sort").as_deref() {
                    None | Some("name") => Sort::Name,
                    Some("size") => Sort::Size,
                    _ => return Err(Error::Protocol),
                },
            };
            f.finish()?;
            query.validate()?;
            Store::open(&path, false)?.browse(Browse::Query { query })
        }
        "select" => {
            validate_ids(&f.ids)?;
            let ids = std::mem::take(&mut f.ids);
            f.finish()?;
            Store::open_selection(&path, &ids)?.browse(Browse::Select { ids })
        }
        #[cfg(feature = "r2-qa")]
        "seed" => {
            let count = f.number("--count", 0)?;
            let resume = f.switches.remove("--resume");
            f.finish()?;
            seed(&path, count, resume, stop, notify)
        }
        _ => Err(Error::Protocol),
    }
}

#[cfg(feature = "r2-qa")]
fn seed(
    path: &std::path::Path,
    count: u64,
    resume: bool,
    stop: &dyn Fn() -> bool,
    mut notify: impl FnMut(&crate::Checkpoint) -> Result<()>,
) -> Result<Value> {
    use crate::{Batch, Checkpoint, Config, checkpoint::digest, synthetic};
    if !(1..=crate::MAX_CANDIDATES).contains(&count) {
        return Err(Error::Limit);
    }
    let config = Config {
        algorithm: "d3-synthetic-v1".into(),
        capture: None,
        path: "synthetic".into(),
        sector: 0,
        offset: 0,
        size: 0,
        limit: count,
        code_page: 65001,
        sha256: digest(&(synthetic::SEED, count))?,
    };
    let mut store = if resume {
        Store::open(path, true)?
    } else {
        Store::create(Output::prepare(path)?, &config)?
    };
    if store.config != config {
        return Err(Error::InvalidSession);
    }
    let saved = store.checkpoint()?;
    let mut cp = Checkpoint {
        sequence: 0,
        records: 0,
        candidates: 0,
        remaining: count,
        pending: 1,
        complete: false,
        digest: digest(&config)?,
    };
    while cp.candidates < count {
        if stop() {
            return Err(Error::Cancelled);
        }
        let start = cp.candidates;
        let end = (start + 32768).min(count);
        let files = (start..end)
            .map(|n| synthetic::candidate(n as u32))
            .collect();
        let batch = Batch {
            files,
            records: end - start,
            end_of_directory: end == count,
            pending: usize::from(end != count),
            ..Batch::default()
        };
        cp = cp.advance(&batch, stop)?;
        if saved.as_ref().is_some_and(|s| s.sequence >= cp.sequence) {
            store.compare(&batch, &cp)?;
        } else {
            store.commit(&batch, &cp)?;
            notify(&cp)?;
        }
    }
    if saved.as_ref().is_some_and(|s| s.sequence > cp.sequence) {
        return Err(Error::InvalidSession);
    }
    Ok(json!({"progress":cp,"sqlite":rusqlite::version()}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn invoke(cmd: &str, s: &str) -> Result<Value> {
        let args = s
            .split_ascii_whitespace()
            .map(String::from)
            .collect::<Vec<_>>();
        run(cmd, &args, &|| false, |_| Ok(()))
    }

    #[test]
    fn progressive_consent_is_an_export_only_switch() {
        let flag = "--allow-unverified-progressive";
        assert_eq!(invoke("doctor", flag), Err(Error::Protocol));
        assert_eq!(
            invoke("scan", &format!("x --output out {flag}")),
            Err(Error::Protocol)
        );
        for invalid in [
            format!("{flag} {flag}"),
            format!("{flag} false"),
            format!("{flag}=true"),
            format!("--selected={flag}"),
            format!("{flag}=--selected"),
        ] {
            assert_eq!(
                invoke("recover", &format!("s --destination out {invalid}")),
                Err(Error::Protocol)
            );
        }
    }

    #[test]
    fn only_acquisition_accepts_a_timeout() {
        for (cmd, args) in [
            ("doctor", ""),
            ("scan", "x.img --output out"),
            ("resume-scan", "session"),
            ("recover", "session --destination out"),
            ("validate-fixture", "fixture --output out"),
        ] {
            for value in ["1", "0", "bad"] {
                assert_eq!(
                    invoke(cmd, &format!("{args} --timeout {value}")),
                    Err(Error::Protocol),
                    "{cmd} --timeout {value}"
                );
            }
        }
    }

    #[test]
    fn rejects_legacy_commands_external_tools_and_ambiguous_selections() {
        let id = "a".repeat(64);
        assert_eq!(invoke("doctor", "--tsk-bin bin"), Err(Error::Unsupported));
        assert_eq!(
            invoke("scan", "x.img --output out --tsk-bin=bin"),
            Err(Error::Unsupported)
        );
        for old in [
            "carve",
            "fat",
            "ntfs",
            "ntfs-recover",
            "ntfs-preview",
            "jpeg",
            "coverage",
            "browse",
        ] {
            assert_eq!(
                invoke(old, "x.img --output out"),
                Err(Error::Protocol),
                "{old}"
            );
        }
        assert_eq!(
            invoke("acquire", "--disk 0 --output out"),
            Err(Error::Unsupported)
        );
        assert_eq!(
            invoke("acquire", "--volume C: --output out"),
            Err(Error::Unsupported)
        );
        assert_eq!(
            invoke(
                "recover",
                &format!("s --destination d --selected --id {id}")
            ),
            Err(Error::InvalidSelection)
        );
        assert_eq!(
            invoke("recover", "s --destination d --id bad"),
            Err(Error::InvalidSelection)
        );
        assert_eq!(invoke("select", "s"), Err(Error::InvalidSelection));
        assert_eq!(
            invoke("select", &format!("s --id {id} --id {id}")),
            Err(Error::InvalidSelection)
        );
        for invalid in [
            "--limit 0",
            "--limit 101",
            "--sort path",
            "--prefix a --contains b",
            "--desc --desc",
        ] {
            assert!(invoke("query", &format!("session {invalid}")).is_err());
        }
        let doc = invoke("doctor", "").unwrap();
        assert_eq!(doc["live_acquisition"], false);
        assert_eq!(doc["executables"], json!({}));
    }
}
