#![deny(unsafe_op_in_unsafe_fn)]

use shihui_core::{Error, Result, Source};
use std::{
    borrow::Cow,
    fs::{self, File, Metadata, OpenOptions},
    io::{self, Read, Seek, SeekFrom, Write},
    path::{Component, Path, PathBuf},
    time::SystemTime,
};

#[cfg(windows)]
pub mod disks;
#[cfg(all(windows, feature = "vhd-qa"))]
pub mod vhd;
#[cfg(windows)]
mod win;
#[cfg(windows)]
pub use win::{extended_path, interrupted, local_pipe, watch_interrupt};

fn os_path(path: &Path) -> Cow<'_, Path> {
    #[cfg(windows)]
    if let Some(extended) = win::extended_path(path) {
        return Cow::Owned(PathBuf::from(extended));
    }
    Cow::Borrowed(path)
}

fn map_io(e: io::Error) -> Error {
    #[cfg(windows)]
    match e.raw_os_error().map(|n| n as u32) {
        Some(23 | 27) => return Error::Media, // ERROR_CRC, ERROR_SECTOR_NOT_FOUND
        Some(21 | 55 | 1167) => return Error::Disconnected,
        Some(1110) => return Error::SourceChanged,
        Some(121 | 1460) => return Error::Timeout,
        _ => {}
    }
    match e.kind() {
        io::ErrorKind::AlreadyExists => Error::AlreadyExists,
        io::ErrorKind::PermissionDenied => Error::AccessDenied,
        io::ErrorKind::TimedOut => Error::Timeout,
        io::ErrorKind::NotConnected | io::ErrorKind::BrokenPipe => Error::Disconnected,
        io::ErrorKind::UnexpectedEof => Error::Truncated,
        _ => Error::Io,
    }
}

/// A second name for a previously read file cannot count as another output.
pub fn file_identity(file: &File) -> Result<String> {
    #[cfg(windows)]
    {
        Ok(win::stamp(file)
            .map_err(map_io)?
            .split(':')
            .take(3)
            .collect::<Vec<_>>()
            .join(":"))
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let m = file.metadata().map_err(map_io)?;
        Ok(format!("{}:{}", m.dev(), m.ino()))
    }
}

pub fn check_name(name: &str) -> Result<()> {
    let stem = name
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end()
        .to_ascii_uppercase();
    if name.is_empty()
        || name.ends_with([' ', '.'])
        || name.contains([':', '\\', '/', '<', '>', '"', '|', '?', '*'])
        || name.chars().any(char::is_control)
        || matches!(
            stem.as_str(),
            "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$" | "CLOCK$"
        )
        || ["COM", "LPT"].iter().any(|prefix| {
            stem.strip_prefix(prefix)
                .is_some_and(|tail| tail.chars().count() == 1 && "0123456789¹²³".contains(tail))
        })
    {
        return Err(Error::BadPath);
    }
    Ok(())
}

fn local_path(path: &Path) -> Result<PathBuf> {
    let text = path.to_str().ok_or(Error::BadPath)?;
    if text.is_empty()
        || text.starts_with(['\\'])
        || text.starts_with("//")
        || text.ends_with(['\\', '/'])
        || text
            .split(['\\', '/'])
            .next_back()
            .is_some_and(|p| p == "." || p == "..")
    {
        return Err(Error::BadPath);
    }
    #[cfg(windows)]
    if path.has_root() != path.is_absolute() || (text.contains(':') && !path.is_absolute()) {
        return Err(Error::BadPath);
    }
    let mut full = if path.is_absolute() {
        PathBuf::new()
    } else {
        std::env::current_dir().map_err(map_io)?
    };
    for part in path.components() {
        match part {
            Component::ParentDir => return Err(Error::BadPath),
            Component::Normal(s) => check_name(s.to_str().ok_or(Error::BadPath)?)?,
            Component::CurDir => continue,
            Component::Prefix(p) if !matches!(p.kind(), std::path::Prefix::Disk(_)) => {
                return Err(Error::BadPath);
            }
            _ => {}
        }
        full.push(part);
    }
    #[cfg(windows)]
    if !matches!(full.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), std::path::Prefix::Disk(_)))
    {
        return Err(Error::BadPath);
    }
    if full.file_name().is_none() {
        return Err(Error::BadPath);
    }
    Ok(full)
}

fn plain(m: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
        if m.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return false;
        }
    }
    !m.is_symlink()
}

// Keep Windows ancestors locked against rename for the entire operation.
// Also reject junctions instead of resolving through them.
fn parents(path: &Path) -> Result<Vec<File>> {
    let mut locks = vec![];
    let ancestors = path.ancestors().skip(1).collect::<Vec<_>>();
    for p in ancestors.into_iter().rev() {
        #[cfg(windows)]
        let file = win::directory_handle(p).map_err(map_io)?;
        #[cfg(not(windows))]
        let file = {
            if !plain(&fs::symlink_metadata(p).map_err(map_io)?) {
                return Err(Error::BadPath);
            }
            File::open(p).map_err(map_io)?
        };
        let m = file.metadata().map_err(map_io)?;
        if !plain(&m) || !m.is_dir() {
            return Err(Error::BadPath);
        }
        locks.push(file);
    }
    Ok(locks)
}

pub struct Image {
    file: File,
    cursor: Option<u64>,
    _guards: Vec<File>,
    path: PathBuf,
    size: u64,
    modified: SystemTime,
    #[cfg(unix)]
    identity: (u64, u64),
}

impl Image {
    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn open(path: &Path) -> Result<Self> {
        Self::open_inner(path, false)
    }

    /// Only the acquisition verifier may interpret this raw member. It
    /// cannot be opened as an ordinary image without the coverage journal.
    pub fn capture_member(dir: &Directory) -> Result<Self> {
        Self::open_inner(&dir.path.join("image.r4"), true)
    }

    fn open_inner(path: &Path, capture: bool) -> Result<Self> {
        let path = local_path(path)?;
        let ext = path
            .extension()
            .and_then(|x| x.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if !capture && !matches!(ext.as_str(), "raw" | "img" | "dd") {
            return Err(Error::NotImage);
        }
        let _guards = parents(&path)?;
        // Renaming the data member in place must not hide a known gap map.
        if !capture {
            let log = path.with_file_name("ranges.r4log");
            match fs::symlink_metadata(os_path(&log)) {
                Ok(_) => return Err(Error::MissingRange),
                Err(e) if e.kind() == io::ErrorKind::NotFound => {}
                Err(e) => return Err(map_io(e)),
            }
        }
        let target = os_path(&path);
        let before = fs::symlink_metadata(&target).map_err(map_io)?;
        if !plain(&before) || !before.is_file() {
            return Err(Error::NotImage);
        }
        let mut options = OpenOptions::new();
        options.read(true);
        #[cfg(windows)]
        win::read_only(&mut options);
        let file = options.open(&target).map_err(map_io)?;
        let meta = file.metadata().map_err(map_io)?;
        if !plain(&meta) || !meta.is_file() {
            return Err(Error::NotImage);
        }
        #[cfg(unix)]
        use std::os::unix::fs::MetadataExt;
        Ok(Self {
            file,
            cursor: Some(0),
            _guards,
            path,
            size: meta.len(),
            modified: meta.modified().map_err(map_io)?,
            #[cfg(unix)]
            identity: (meta.dev(), meta.ino()),
        })
    }

    pub fn stamp(&self) -> Result<String> {
        self.recheck()?;
        #[cfg(windows)]
        {
            win::stamp(&self.file).map_err(map_io)
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            let m = self.file.metadata().map_err(map_io)?;
            Ok(format!(
                "{}:{}:{}:{}",
                m.dev(),
                m.ino(),
                m.ctime(),
                m.ctime_nsec()
            ))
        }
    }

    pub fn recheck(&self) -> Result<()> {
        for m in [
            self.file.metadata(),
            fs::symlink_metadata(os_path(&self.path)),
        ] {
            let m = m.map_err(|_| Error::SourceChanged)?;
            if !plain(&m)
                || !m.is_file()
                || m.len() != self.size
                || m.modified().ok() != Some(self.modified)
            {
                return Err(Error::SourceChanged);
            }
            #[cfg(unix)]
            {
                use std::os::unix::fs::MetadataExt;
                if (m.dev(), m.ino()) != self.identity {
                    return Err(Error::SourceChanged);
                }
            }
        }
        Ok(())
    }
}

fn read_chunks(reader: &mut impl Read, dst: &mut [u8]) -> Result<usize> {
    let mut used = 0;
    while used < dst.len() {
        match reader.read(&mut dst[used..]) {
            Ok(0) => break,
            Ok(n) => used += n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(map_io(e)),
        }
    }
    Ok(used)
}

impl Source for Image {
    fn size(&self) -> u64 {
        self.size
    }
    fn read_at(&mut self, offset: u64, dst: &mut [u8]) -> Result<usize> {
        if offset
            .checked_add(dst.len() as u64)
            .ok_or(Error::Overflow)?
            > self.size
        {
            return Err(Error::Bounds);
        }
        #[cfg(feature = "trace-reads")]
        io::stderr()
            .write_all(format!("read {offset} {}\n", dst.len()).as_bytes())
            .map_err(map_io)?;
        if self.cursor.take() != Some(offset) {
            self.file.seek(SeekFrom::Start(offset)).map_err(map_io)?;
        }
        let n = read_chunks(&mut self.file, dst)?;
        self.cursor = Some(offset + n as u64);
        Ok(n)
    }
}

pub struct Output {
    path: PathBuf,
    _guards: Vec<File>,
}

impl Output {
    /// Reject invalid and existing targets before any potentially long reads.
    /// Creation is still exclusive and delayed until the source is verified.
    pub fn prepare(folder: &Path) -> Result<Self> {
        let path = local_path(folder)?;
        let _guards = parents(&path)?;
        match fs::symlink_metadata(os_path(&path)) {
            Ok(_) => Err(Error::AlreadyExists),
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(Self { path, _guards }),
            Err(e) => Err(map_io(e)),
        }
    }

    pub fn create(self) -> Result<Directory> {
        let path = self.path;
        #[cfg(windows)]
        win::private_dir(&path).map_err(map_io)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            fs::DirBuilder::new()
                .mode(0o700)
                .create(&path)
                .map_err(map_io)?;
        }
        Directory::open(&path)
    }

    pub fn save_inspection(self, report: &[u8]) -> Result<()> {
        let dir = self.create()?;
        let mut file = dir.new_file("inspection.json")?;
        file.write_all(report)
            .and_then(|_| file.sync_all())
            .map_err(|_| Error::Output)
    }
}

/// All ancestors, including this directory, stay pinned until the last use.
pub struct Directory {
    path: PathBuf,
    _guards: Vec<File>,
}

impl Directory {
    /// Check permission to create SQLite sidecars without touching the directory.
    #[cfg(windows)]
    pub fn can_add_file(&self) -> Result<bool> {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_ADD_FILE, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT,
        };
        match OpenOptions::new()
            .access_mode(FILE_ADD_FILE)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
            .open(os_path(&self.path))
        {
            Ok(_) => Ok(true),
            Err(e) if e.kind() == io::ErrorKind::PermissionDenied => Ok(false),
            Err(e) => Err(map_io(e)),
        }
    }

    pub fn open(path: &Path) -> Result<Self> {
        let path = local_path(path)?;
        let _guards = parents(&path.join("entry"))?;
        Ok(Self { path, _guards })
    }
    pub fn path(&self) -> &Path {
        &self.path
    }
    pub fn new_file(&self, name: &str) -> Result<File> {
        check_name(name)?;
        File::create_new(os_path(&self.path.join(name))).map_err(map_io)
    }
    pub fn exclusive_file(&self, name: &str) -> Result<File> {
        check_name(name)?;
        let mut opts = OpenOptions::new();
        opts.read(true).write(true).create_new(true);
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            opts.share_mode(0);
        }
        opts.open(os_path(&self.path.join(name))).map_err(map_io)
    }
    pub fn session_file(&self, name: &str) -> Result<Option<File>> {
        check_name(name)?;
        let path = self.path.join(name);
        match fs::symlink_metadata(os_path(&path)) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            Ok(m) if plain(&m) && m.is_file() => {}
            _ => return Err(Error::BadPath),
        }
        #[cfg(windows)]
        let file = win::session_file(&path).map_err(|_| Error::BadPath)?;
        #[cfg(not(windows))]
        let file = File::open(&path).map_err(map_io)?;
        let meta = file.metadata().map_err(map_io)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            if meta.nlink() != 1 {
                return Err(Error::BadPath);
            }
        }
        if !plain(&meta) || !meta.is_file() {
            return Err(Error::BadPath);
        }
        Ok(Some(file))
    }
    pub fn read_file(&self, name: &str) -> Result<File> {
        self.pin_idle_file(name)?.ok_or(Error::Busy)
    }
    /// On Windows a sharing violation means another handle needs write
    /// access. No other failure may be treated as a live file.
    pub fn pin_idle_file(&self, name: &str) -> Result<Option<File>> {
        #[cfg(windows)]
        use windows_sys::Win32::Foundation::ERROR_SHARING_VIOLATION;
        check_name(name)?;
        let path = self.path.join(name);
        let target = os_path(&path);
        let m = fs::symlink_metadata(&target).map_err(map_io)?;
        if !plain(&m) || !m.is_file() {
            return Err(Error::BadPath);
        }
        let mut options = OpenOptions::new();
        options.read(true);
        #[cfg(windows)]
        win::read_only(&mut options);
        let file = match options.open(&target) {
            Ok(file) => file,
            #[cfg(windows)]
            Err(e) if e.raw_os_error() == Some(ERROR_SHARING_VIOLATION as i32) => return Ok(None),
            Err(e) => return Err(map_io(e)),
        };
        let m = file.metadata().map_err(map_io)?;
        if !plain(&m) || !m.is_file() {
            return Err(Error::BadPath);
        }
        Ok(Some(file))
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn interrupted_then_partial_reads_stop_at_real_eof() {
        struct Parts<'a>(&'a [u8], bool);
        impl std::io::Read for Parts<'_> {
            fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
                if std::mem::take(&mut self.1) {
                    return Err(std::io::ErrorKind::Interrupted.into());
                }
                let n = buf.len().min(2);
                self.0.read(&mut buf[..n])
            }
        }
        let mut src = Parts(b"abcdefg", true);
        let mut buf = [0; 5];
        assert_eq!(super::read_chunks(&mut src, &mut buf), Ok(5));
        assert_eq!(&buf, b"abcde");
        assert_eq!(super::read_chunks(&mut src, &mut buf), Ok(2));
        assert_eq!(&buf[..2], b"fg");
        assert_eq!(super::read_chunks(&mut src, &mut buf), Ok(0));
    }
    use super::*;
    #[test]
    fn reject_device_paths_streams_and_aliases() {
        for bad in [
            "",
            ".",
            "..",
            "foo/../escape",
            "NUL.img",
            "con .txt",
            "Lpt³.raw",
            "a/b. ",
            "C:foo.img",
            "a.img:payload",
            "//server/share",
            r"\\.\PhysicalDrive0",
            r"\\?\GLOBALROOT\Device",
            "a/\0",
            "output/.",
            "input.img/",
        ] {
            assert_eq!(local_path(Path::new(bad)), Err(Error::BadPath), "{bad:?}");
        }
        assert!(
            local_path(Path::new("本地/普通 镜像.img"))
                .unwrap()
                .is_absolute()
        );
    }

    #[cfg(windows)]
    #[test]
    fn extended_win32_paths_use_utf16_units_and_round_trip_files() {
        use std::os::windows::ffi::OsStrExt;
        let short_utf16 = PathBuf::from(format!(r"C:\{}", "冬".repeat(200)));
        assert!(short_utf16.as_os_str().len() > 248);
        assert!(extended_path(&short_utf16).is_none());
        let long_utf16 = PathBuf::from(format!(r"C:\{}", "冬".repeat(260)));
        let prefixed = extended_path(&long_utf16).unwrap();
        assert!(prefixed.as_encoded_bytes().starts_with(br"\\?\C:\"));
        assert!(extended_path(Path::new(&prefixed)).is_none());

        let root = std::env::temp_dir().join(format!("shihui-longpath-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let mut dir = Output::prepare(&root).unwrap().create().unwrap();
        for _ in 0..4 {
            let next = dir.path().join("冬日相片恢复".repeat(12));
            dir = Output::prepare(&next).unwrap().create().unwrap();
        }
        let img_path = dir.path().join("深层测试镜像.img");
        assert!(img_path.as_os_str().encode_wide().count() > 260);
        {
            let mut file = dir.new_file("深层测试镜像.img").unwrap();
            file.write_all(&[0x5a; 512]).unwrap();
            file.sync_all().unwrap();
        }
        let mut img = Image::open(&img_path).unwrap();
        let mut buf = [0u8; 512];
        assert_eq!(img.read_at(0, &mut buf).unwrap(), 512);
        assert!(buf.iter().all(|&b| b == 0x5a));
        img.recheck().unwrap();
        assert!(dir.read_file("深层测试镜像.img").is_ok());
        assert!(dir.session_file("深层测试镜像.img").unwrap().is_some());
        drop((img, dir));
        let _ = fs::remove_dir_all(&root);
    }
}
