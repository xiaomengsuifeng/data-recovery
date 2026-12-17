//! QA only. The mounted disk comes exclusively from the handle returned
//! for the fixed test file. This module never accepts a device path or writes.
use crate::disks::{self, Volume};
use shihui_core::{Error, Result, Source, Window, capture::BLOCK};
use std::{
    fs::{File, OpenOptions},
    io::{Read, Seek, SeekFrom},
    os::windows::{
        ffi::OsStrExt,
        fs::OpenOptionsExt,
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::Path,
    ptr::{null, null_mut},
    thread::sleep,
    time::Duration,
};
use windows_sys::Win32::{
    Foundation::{HANDLE, INVALID_HANDLE_VALUE},
    Storage::{FileSystem::*, Vhd::*},
    System::Ioctl::{IOCTL_DISK_GET_LENGTH_INFO, IOCTL_STORAGE_GET_DEVICE_NUMBER},
};

pub const LENGTH: u64 = 34 << 20;
const PART: u64 = 1 << 20;
pub struct TestDisk(OwnedHandle);

impl TestDisk {
    pub fn attach(path: &Path) -> std::result::Result<Self, u32> {
        if path.file_name().is_none_or(|n| n != "r4-test.vhd") {
            return Err(9);
        }
        let wide: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
        let kind = VIRTUAL_STORAGE_TYPE {
            DeviceId: VIRTUAL_STORAGE_TYPE_DEVICE_VHD,
            VendorId: VIRTUAL_STORAGE_TYPE_VENDOR_MICROSOFT,
        };
        let options = OPEN_VIRTUAL_DISK_PARAMETERS {
            Version: OPEN_VIRTUAL_DISK_VERSION_1,
            ..Default::default()
        };
        let mut raw = null_mut();
        // SAFETY: fixed path pinned by the caller, RWDepth=0. Synchronous
        // open, no write, merge, permanent lifetime or administrative I/O.
        let status = unsafe {
            OpenVirtualDisk(
                &kind,
                wide.as_ptr(),
                VIRTUAL_DISK_ACCESS_ATTACH_RO | VIRTUAL_DISK_ACCESS_GET_INFO,
                0,
                &options,
                &mut raw,
            )
        };
        if status != 0 {
            return Err(status);
        }
        // SAFETY: unique ownership after successful OpenVirtualDisk.
        let owned = unsafe { OwnedHandle::from_raw_handle(raw) };
        let params = ATTACH_VIRTUAL_DISK_PARAMETERS {
            Version: ATTACH_VIRTUAL_DISK_VERSION_1,
            ..Default::default()
        };
        // SAFETY: all fields and handle valid for the synchronous call.
        let status = unsafe {
            AttachVirtualDisk(
                owned.as_raw_handle(),
                null_mut(),
                ATTACH_VIRTUAL_DISK_FLAG_READ_ONLY | ATTACH_VIRTUAL_DISK_FLAG_NO_DRIVE_LETTER,
                0,
                &params,
                null(),
            )
        };
        if status != 0 {
            return Err(status);
        }
        Ok(Self(owned))
    }

    fn name(&self) -> Result<(String, u32)> {
        let mut buf = [0u16; 256];
        let mut bytes = size_of_val(&buf) as u32;
        // SAFETY: bytes counts the full mutable output storage.
        if unsafe {
            GetVirtualDiskPhysicalPath(self.0.as_raw_handle(), &mut bytes, buf.as_mut_ptr())
        } != 0
        {
            return Err(Error::TopologyUnknown);
        }
        let name = utf16(&buf)?;
        let n = name
            .to_ascii_lowercase()
            .strip_prefix(r"\\.\physicaldrive")
            .ok_or(Error::TopologyUnknown)?
            .parse::<u32>()
            .map_err(|_| Error::TopologyUnknown)?;
        if !name.eq_ignore_ascii_case(&format!(r"\\.\PhysicalDrive{n}")) {
            return Err(Error::TopologyUnknown);
        }
        Ok((name, n))
    }

    pub fn open(&self) -> Result<Device<'_>> {
        let (path, n) = self.name()?;
        let file = open_read(&path)?;
        let mut device = Device {
            owner: self,
            file,
            n,
            size: LENGTH,
            volume: None,
            buffer: Vec::new(),
        };
        device.check()?;
        // Mount Manager registers the partition asynchronously.
        for _ in 0..100 {
            if let Some(name) = find_volume(n)? {
                let vol = open_read(&name)?;
                if disks::extents(&vol)? != [(n, PART, LENGTH - PART)] {
                    return Err(Error::TopologyUnknown);
                }
                let mut mount = [0u16; 512];
                let mut used = 0;
                let text: Vec<u16> = format!("{name}\\").encode_utf16().chain([0]).collect();
                // SAFETY: terminated GUID path, writable count and array.
                if unsafe {
                    GetVolumePathNamesForVolumeNameW(
                        text.as_ptr(),
                        mount.as_mut_ptr(),
                        mount.len() as u32,
                        &mut used,
                    )
                } == 0
                    || mount[0] != 0
                {
                    return Err(Error::TopologyUnknown);
                }
                device.volume = Some((vol, name));
                device.check()?;
                return Ok(device);
            }
            sleep(Duration::from_millis(100));
        }
        Err(Error::Timeout)
    }
}

fn open_read(name: &str) -> Result<File> {
    OpenOptions::new()
        .read(true)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .open(name)
        .map_err(crate::map_io)
}

fn utf16(w: &[u16]) -> Result<String> {
    let n = w
        .iter()
        .position(|&c| c == 0)
        .ok_or(Error::TopologyUnknown)?;
    String::from_utf16(&w[..n]).map_err(|_| Error::TopologyUnknown)
}

struct Volumes(HANDLE);
impl Drop for Volumes {
    fn drop(&mut self) {
        // SAFETY: successful FindFirstVolumeW owns exactly one search.
        unsafe {
            FindVolumeClose(self.0);
        }
    }
}

/// Query only volume metadata until the exact VHD partition is identified.
fn find_volume(n: u32) -> Result<Option<String>> {
    let mut w = [0u16; 256];
    // SAFETY: length in UTF-16 elements, ownership transferred below.
    let first = unsafe { FindFirstVolumeW(w.as_mut_ptr(), w.len() as u32) };
    if first == INVALID_HANDLE_VALUE {
        return Err(Error::TopologyUnknown);
    }
    let search = Volumes(first);
    loop {
        let path = utf16(&w)?;
        let name = path.strip_suffix('\\').ok_or(Error::TopologyUnknown)?;
        if let Ok(handle) = disks::mapping_handle(name)
            && let Ok(v) = disks::extents(&handle)
            && v == [(n, PART, LENGTH - PART)]
        {
            return Ok(Some(name.into()));
        }
        // SAFETY: live search and same writable buffer.
        if unsafe { FindNextVolumeW(search.0, w.as_mut_ptr(), w.len() as u32) } == 0 {
            return Ok(None);
        }
    }
}

pub struct Device<'a> {
    owner: &'a TestDisk,
    file: File,
    n: u32,
    size: u64,
    volume: Option<(File, String)>,
    buffer: Vec<u8>,
}
impl Device<'_> {
    fn check(&self) -> Result<()> {
        let mut numbers = [0; 12];
        let mut size = [0; 8];
        if self.owner.name()?.1 != self.n
            || disks::control(&self.file, IOCTL_STORAGE_GET_DEVICE_NUMBER, &mut numbers)? != 12
            || u32::from_le_bytes(numbers[4..8].try_into().unwrap()) != self.n
            || disks::control(&self.file, IOCTL_DISK_GET_LENGTH_INFO, &mut size)? != 8
            || u64::from_le_bytes(size) != LENGTH
        {
            return Err(Error::SourceChanged);
        }
        if let Some((vol, _)) = &self.volume
            && disks::extents(vol)? != [(self.n, PART, LENGTH - PART)]
        {
            return Err(Error::SourceChanged);
        }
        Ok(())
    }

    pub fn volume_head(&mut self) -> Result<(Volume, Vec<u8>)> {
        self.check()?;
        let (vol, guid) = self.volume.as_mut().ok_or(Error::TopologyUnknown)?;
        let mut head = vec![0; 1 << 20];
        if aligned(vol, 0, &mut head, &mut self.buffer)? != head.len() {
            return Err(Error::ShortRead);
        }
        let source = Volume {
            guid: guid.clone(),
            serial: u32::from_le_bytes(head[39..43].try_into().unwrap()),
            extents: disks::extents(vol)?,
        };
        self.check()?;
        Ok((source, head))
    }
}

fn aligned(file: &mut File, at: u64, buf: &mut [u8], backing: &mut Vec<u8>) -> Result<usize> {
    if buf.is_empty()
        || !at.is_multiple_of(512)
        || !buf.len().is_multiple_of(512)
        || buf.len() as u64 > BLOCK
    {
        return Err(Error::Bounds);
    }
    backing.resize(buf.len() + 4095, 0);
    let skip = backing.as_ptr().align_offset(4096);
    let data = &mut backing[skip..skip + buf.len()];
    file.seek(SeekFrom::Start(at)).map_err(crate::map_io)?;
    let n = file.read(data).map_err(crate::map_io)?;
    if n != buf.len() {
        return Err(Error::ShortRead);
    }
    buf.copy_from_slice(data);
    Ok(n)
}
impl Source for Device<'_> {
    fn size(&self) -> u64 {
        self.size
    }
    fn read_at(&mut self, at: u64, buf: &mut [u8]) -> Result<usize> {
        Window::whole(self.size).sub(at, buf.len() as u64)?;
        self.check()?;
        let n = aligned(&mut self.file, at, buf, &mut self.buffer)?;
        self.check()?;
        Ok(n)
    }
}
