//! Read-only topology. No path supplied by a caller becomes a raw device name.
use crate::{Directory, local_path, map_io, parents, plain, win};
use shihui_core::{Error, Result};
use std::{
    collections::BTreeMap,
    fs::{self, File, OpenOptions},
    os::windows::{fs::OpenOptionsExt, io::AsRawHandle},
    path::{Path, PathBuf},
    ptr::null_mut,
};
use windows_sys::Win32::{
    Storage::FileSystem::*,
    System::{
        IO::{CancelSynchronousIo, DeviceIoControl},
        Ioctl::{DISK_EXTENT, VOLUME_DISK_EXTENTS},
    },
};

pub fn cancel_read<T>(handle: &std::thread::JoinHandle<T>) {
    // SAFETY: the thread belongs to this reader. No I/O is issued on the
    // thread after cancellation, nor is its read buffer reclaimed by us.
    unsafe {
        CancelSynchronousIo(handle.as_raw_handle());
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Volume {
    pub(super) guid: String,
    pub(super) serial: u32,
    // Preserve the full layout, including repeated extents on one disk.
    pub(super) extents: Vec<(u32, u64, u64)>,
}
impl Volume {
    pub fn disks(&self) -> Vec<u32> {
        self.extents.iter().map(|e| e.0).collect()
    }
    pub fn overlaps(&self, other: &Self) -> Result<bool> {
        if self.extents.is_empty() || other.extents.is_empty() {
            return Err(Error::TopologyUnknown);
        }
        Ok(self
            .extents
            .iter()
            .any(|s| other.extents.iter().any(|d| s.0 == d.0)))
    }
}

pub(super) fn control(file: &File, code: u32, buf: &mut [u8]) -> Result<usize> {
    let mut n = 0;
    // SAFETY: synchronous request with no input. The slice owns all output
    // bytes and the count stays alive for the entire call.
    if unsafe {
        DeviceIoControl(
            file.as_raw_handle(),
            code,
            null_mut(),
            0,
            buf.as_mut_ptr().cast(),
            buf.len().try_into().map_err(|_| Error::Limit)?,
            &mut n,
            null_mut(),
        )
    } == 0
        || n as usize > buf.len()
    {
        return Err(Error::TopologyUnknown);
    }
    Ok(n as usize)
}

pub(super) fn extents(file: &File) -> Result<Vec<(u32, u64, u64)>> {
    let mut bytes = [0; 8192];
    let n = control(file, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, &mut bytes)?;
    parse_extents(&bytes[..n])
}

fn parse_extents(data: &[u8]) -> Result<Vec<(u32, u64, u64)>> {
    let start = std::mem::offset_of!(VOLUME_DISK_EXTENTS, Extents);
    let count = u32::from_le_bytes(
        data.get(..4)
            .ok_or(Error::TopologyUnknown)?
            .try_into()
            .unwrap(),
    ) as usize;
    if !(1..=256).contains(&count) || start + count * size_of::<DISK_EXTENT>() > data.len() {
        return Err(Error::TopologyUnknown);
    }
    let mut out = Vec::with_capacity(count);
    for chunk in data[start..]
        .as_chunks::<{ size_of::<DISK_EXTENT>() }>()
        .0
        .iter()
        .take(count)
    {
        // SAFETY: repr(C) integer-only record of exact length, unaligned copy.
        let e = unsafe { std::ptr::read_unaligned(chunk.as_ptr().cast::<DISK_EXTENT>()) };
        if e.DiskNumber == u32::MAX
            || e.StartingOffset < 0
            || e.ExtentLength <= 0
            || e.StartingOffset.checked_add(e.ExtentLength).is_none()
        {
            return Err(Error::TopologyUnknown);
        }
        out.push((e.DiskNumber, e.StartingOffset as u64, e.ExtentLength as u64));
    }
    Ok(out)
}

pub(super) fn mapping_handle(name: &str) -> Result<File> {
    if !name.starts_with(r"\\?\Volume{") || !name.ends_with('}') || name.len() != 48 {
        return Err(Error::TopologyUnknown);
    }
    OpenOptions::new()
        .access_mode(0)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .open(name)
        .map_err(|_| Error::TopologyUnknown)
}

fn identify(file: &File, cache: &mut BTreeMap<String, Volume>) -> Result<Volume> {
    let mut buf = [0u16; 32768];
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: pinned handle and buffers live through both synchronous calls.
    let n = unsafe {
        if GetFileInformationByHandle(file.as_raw_handle(), &mut info) == 0 {
            return Err(Error::TopologyUnknown);
        }
        GetFinalPathNameByHandleW(
            file.as_raw_handle(),
            buf.as_mut_ptr(),
            buf.len() as u32,
            VOLUME_NAME_GUID,
        )
    } as usize;
    if n >= buf.len() || n < 49 || buf[48] != 92 {
        return Err(Error::TopologyUnknown);
    }
    let name = String::from_utf16(&buf[..48]).map_err(|_| Error::TopologyUnknown)?;
    if let Some(volume) = cache.get(&name) {
        if info.dwVolumeSerialNumber != volume.serial {
            return Err(Error::SourceChanged);
        }
        return Ok(volume.clone());
    }
    let volume = Volume {
        guid: name.clone(),
        serial: info.dwVolumeSerialNumber,
        extents: extents(&mapping_handle(&name)?)?,
    };
    cache.insert(name, volume.clone());
    Ok(volume)
}

/// Enumerate mounted local roots without opening any disk for content reads.
/// An inaccessible drive never acquires a guessed disk number.
pub fn discover() -> Result<Vec<(char, Result<Volume>)>> {
    // SAFETY: returns a drive bitset, no arguments.
    let drives = unsafe { GetLogicalDrives() };
    if drives == 0 {
        return Err(Error::TopologyUnknown);
    }
    let mut cache = BTreeMap::new();
    let mut roots = Vec::new();
    for i in 0..26 {
        if drives & (1 << i) == 0 {
            continue;
        }
        let letter = char::from(b'A' + i);
        let root = PathBuf::from(format!("{letter}:\\"));
        let mut wide = [letter as u16, 58, 92, 0];
        // SAFETY: a NUL-terminated local drive root.
        if !matches!(unsafe { GetDriveTypeW(wide.as_mut_ptr()) }, 2 | 3) {
            continue;
        }
        let volume = win::directory_handle(&root)
            .map_err(map_io)
            .and_then(|f| identify(&f, &mut cache));
        roots.push((letter, volume));
    }
    Ok(roots)
}

/// The caller supplies the actual program, worker, workspace, temp, database
/// parent and export parent. Rebuild this snapshot before writes and at finish.
pub struct Locations<'a> {
    pub program: &'a Path,
    pub engine: &'a Path,
    pub workspace: &'a Path,
    pub temp: &'a Path,
    pub database: &'a Path,
    pub export: &'a Path,
}
pub struct Guard {
    source: Volume,
    targets: BTreeMap<PathBuf, Volume>,
    _pins: Vec<File>,
}
impl Guard {
    pub fn check(source: Volume, paths: &Locations<'_>) -> Result<Self> {
        let mut cache = BTreeMap::new();
        let mut targets = BTreeMap::new();
        let mut pins = vec![];
        for path in [
            paths.program,
            paths.engine,
            paths.workspace,
            paths.temp,
            paths.database,
            paths.export,
        ] {
            let path = local_path(path)?;
            if targets.contains_key(&path) {
                continue;
            }
            let mut locks = parents(&path)?;
            let meta = fs::symlink_metadata(&path).map_err(map_io)?;
            if !plain(&meta) {
                return Err(Error::BadPath);
            }
            let f = win::directory_handle(&path).map_err(map_io)?;
            let actual = f.metadata().map_err(map_io)?;
            if !plain(&actual) || !(actual.is_dir() || actual.is_file()) {
                return Err(Error::BadPath);
            }
            let target = identify(&f, &mut cache)?;
            if source.overlaps(&target)? {
                return Err(Error::SameDisk);
            }
            targets.insert(path, target);
            pins.append(&mut locks);
            pins.push(f);
        }
        Ok(Self {
            source,
            targets,
            _pins: pins,
        })
    }
    pub fn recheck(&self, source: Volume, paths: &Locations<'_>) -> Result<()> {
        if source != self.source {
            return Err(Error::SourceChanged);
        }
        if Self::check(source, paths)?.targets != self.targets {
            return Err(Error::SourceChanged);
        }
        Ok(())
    }
    pub fn unique_paths(&self) -> usize {
        self.targets.len()
    }
}

pub fn location(dir: &Directory) -> Result<Volume> {
    identify(
        &win::directory_handle(dir.path()).map_err(map_io)?,
        &mut BTreeMap::new(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn extent_arrays_require_every_declared_record_and_ignore_unused_capacity() {
        use std::mem::offset_of;
        let header = offset_of!(VOLUME_DISK_EXTENTS, Extents);
        let stride = size_of::<DISK_EXTENT>();
        let mut bytes = vec![0; header + 256 * stride + 3];
        let mut expected = Vec::new();
        for n in 1u32..=256 {
            bytes[..4].copy_from_slice(&n.to_le_bytes());
            let end = header + n as usize * stride;
            let row = &mut bytes[end - stride..end];
            let at = u64::from(n) << 32;
            let disk = n % 3;
            let offset = offset_of!(DISK_EXTENT, StartingOffset);
            let length = offset_of!(DISK_EXTENT, ExtentLength);
            row[..4].copy_from_slice(&disk.to_le_bytes());
            row[offset..offset + 8].copy_from_slice(&at.to_le_bytes());
            row[length..length + 8].copy_from_slice(&512u64.to_le_bytes());
            expected.push((disk, at, 512));
            assert_eq!(parse_extents(&bytes[..end]).unwrap(), expected);
            assert_eq!(parse_extents(&bytes).unwrap(), expected);
            assert_eq!(
                parse_extents(&bytes[..end - 1]),
                Err(Error::TopologyUnknown)
            );
        }
    }

    #[test]
    fn mapping_rejects_truncation_unknown_and_shared_disks() {
        for input in [&[][..], &[0; 64], &[255; 48], &[1, 0, 0, 0, 0, 0, 0, 0]] {
            assert_eq!(parse_extents(input), Err(Error::TopologyUnknown))
        }
        let mut a = Volume {
            guid: "A".into(),
            serial: 1,
            extents: vec![(1, 0, 100), (2, 0, 70)],
        };
        let b = Volume {
            guid: "B".into(),
            serial: 2,
            extents: vec![(2, 4096, 600)],
        };
        assert_eq!(a.overlaps(&b), Ok(true));
        a.extents.clear();
        assert_eq!(a.overlaps(&b), Err(Error::TopologyUnknown));
    }

    #[test]
    fn pinned_file_and_parent_resolve_once_per_checkpoint() {
        let exe = std::env::current_exe().unwrap();
        let root = exe.parent().unwrap();
        let dir = Directory::open(root).unwrap();
        let mut volume = location(&dir).unwrap();
        let paths = Locations {
            program: &exe,
            engine: &exe,
            workspace: root,
            temp: root,
            database: root,
            export: root,
        };
        assert!(matches!(
            Guard::check(volume.clone(), &paths),
            Err(Error::SameDisk)
        ));
        volume.extents = vec![(u32::MAX - 1, 0, 512)];
        let guard = Guard::check(volume.clone(), &paths).unwrap();
        assert_eq!(guard.unique_paths(), 2);
        guard.recheck(volume.clone(), &paths).unwrap();
        volume.serial ^= 1;
        assert_eq!(guard.recheck(volume, &paths), Err(Error::SourceChanged));
    }
}
