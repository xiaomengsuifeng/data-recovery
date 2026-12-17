use super::*;
use crate::acquisition::{self, Capture};
#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Settings {
    pub block_bytes: u64,
    pub retries: u64,
    pub timeout: u64,
}
impl Settings {
    pub(super) fn check(&self) -> Result<()> {
        if !(512..=64 << 20).contains(&self.block_bytes)
            || !self.block_bytes.is_multiple_of(512)
            || self.retries > 10
            || !(1..=300).contains(&self.timeout)
        {
            return Err(Error::Bounds);
        }
        Ok(())
    }
}
pub(crate) fn run(
    dir: &Path,
    image: PathBuf,
    settings: Settings,
    resume: Option<PathBuf>,
    stop: Stop,
    notify: impl FnMut(&Checkpoint) -> Result<()>,
) -> Result<Value> {
    settings.check()?;
    let capture = Capture {
        image: image.clone(),
        sector: 512,
        timeout: settings.timeout,
        resume,
    };
    let result = acquisition::configured(dir, capture, Some(&settings), stop, notify)?;
    let root = Directory::open(dir)?;
    let mut report = json!({"schema_version":2,"kind":"acquisition","acquisition_version":2,
        "source":{"path":image,"size":result["bytes"],"sector_size":512},"image":root.path().join("image.r4"),
        "options":settings,"coverage":result,"status":if result["bad"]==0{"completed"}else{"completed_with_errors"},
        "ranges_file":"ranges.r4log"});
    save(&root, "acquisition.json", &report)?;
    report["report"] = json!(root.path().join("acquisition.json"));
    Ok(report)
}
pub(crate) fn resume(
    path: &Path,
    out: Option<PathBuf>,
    stop: Stop,
    notify: impl FnMut(&Checkpoint) -> Result<()>,
) -> Result<Value> {
    let dir = Directory::open(path)?;
    let settings: Settings = read(&dir, "options.json", 4096)?;
    let snapshot =
        acquisition::captured(&dir.path().join("image.r4"), stop)?.ok_or(Error::InvalidSession)?;
    let image = snapshot.source.path.clone();
    drop(snapshot);
    run(
        &out.unwrap_or(resume_path(path)?),
        image,
        settings,
        Some(dir.path().to_owned()),
        stop,
        notify,
    )
}
