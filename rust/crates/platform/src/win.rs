//! Win32 files, process and pipe support. Storage queries live in disks.rs.
use std::ffi::{OsStr, OsString, c_void};
use std::fs::{File, OpenOptions};
use std::io;
use std::os::windows::{
    ffi::OsStrExt,
    fs::OpenOptionsExt,
    io::{AsRawHandle, FromRawHandle, OwnedHandle},
};
use std::path::{Path, PathBuf};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicU64, Ordering};
use windows_sys::Win32::{
    Foundation::{ERROR_INSUFFICIENT_BUFFER, INVALID_HANDLE_VALUE, LocalFree},
    Security::{
        Authorization::{
            ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW,
            SDDL_REVISION_1,
        },
        GetTokenInformation, SECURITY_ATTRIBUTES, TOKEN_QUERY, TOKEN_USER, TokenUser,
    },
    Storage::FileSystem::{
        CreateDirectoryW, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_FIRST_PIPE_INSTANCE,
        FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_ATTRIBUTES, FILE_SHARE_READ, FILE_SHARE_WRITE,
        PIPE_ACCESS_INBOUND, SECURITY_IDENTIFICATION,
    },
    System::{
        Pipes::{CreateNamedPipeW, GetNamedPipeClientProcessId, PIPE_REJECT_REMOTE_CLIENTS},
        Threading::{GetCurrentProcess, OpenProcessToken},
    },
};

static INTERRUPTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

unsafe extern "system" fn interrupt(event: u32) -> i32 {
    if event != windows_sys::Win32::System::Console::CTRL_C_EVENT {
        return 0;
    }
    INTERRUPTED.store(true, Ordering::Release);
    1
}
pub fn watch_interrupt() {
    // SAFETY: process-lifetime callback has no borrowed state or runtime I/O.
    // Detached workers have no console. The pipe is always authoritative.
    unsafe {
        windows_sys::Win32::System::Console::SetConsoleCtrlHandler(Some(interrupt), 1);
    }
}
pub fn interrupted() -> bool {
    INTERRUPTED.load(Ordering::Acquire)
}

pub fn extended_path(path: &Path) -> Option<OsString> {
    let raw = path.as_os_str();
    if raw.as_encoded_bytes().starts_with(br"\\?\") || raw.encode_wide().count() < 248 {
        return None;
    }
    let mut name = OsString::from(r"\\?\");
    name.push(raw);
    Some(name)
}

pub fn extended(path: &Path) -> PathBuf {
    extended_path(path).map_or_else(|| path.to_path_buf(), PathBuf::from)
}

pub fn directory_handle(path: &Path) -> io::Result<File> {
    OpenOptions::new()
        .access_mode(FILE_READ_ATTRIBUTES)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(extended(path))
}

pub fn read_only(options: &mut OpenOptions) {
    options
        .share_mode(FILE_SHARE_READ)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
}

/// Keep the database path pinned but permit SQLite's own read/write handle.
pub fn session_file(path: &Path) -> io::Result<File> {
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, GetFileInformationByHandle,
    };
    let file = OpenOptions::new()
        .read(true)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(extended(path))?;
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: file stays open and the output points at a full writable record.
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
        return Err(io::Error::last_os_error());
    }
    if info.nNumberOfLinks != 1 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    Ok(file)
}

fn wide(s: &OsStr) -> Vec<u16> {
    s.encode_wide().chain([0]).collect()
}

struct Local(*mut c_void);
impl Drop for Local {
    fn drop(&mut self) {
        // SAFETY: only owns successful LocalAlloc outputs from the two conversion APIs.
        unsafe {
            LocalFree(self.0);
        }
    }
}

fn check(ok: i32) -> io::Result<()> {
    if ok == 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

fn user_sid() -> io::Result<String> {
    // SAFETY: the current process pseudo-handle is borrowed. OpenProcessToken
    // yields a new handle. The word-aligned token buffer owns the SID until copied.
    unsafe {
        let mut token = null_mut();
        check(OpenProcessToken(
            GetCurrentProcess(),
            TOKEN_QUERY,
            &mut token,
        ))?;
        let token = OwnedHandle::from_raw_handle(token);
        let mut bytes = 0;
        let ok = GetTokenInformation(token.as_raw_handle(), TokenUser, null_mut(), 0, &mut bytes);
        let err = io::Error::last_os_error();
        if ok != 0
            || err.raw_os_error() != Some(ERROR_INSUFFICIENT_BUFFER as i32)
            || (bytes as usize) < size_of::<TOKEN_USER>()
            || bytes > 65536
        {
            return Err(err);
        }
        let mut words = vec![0usize; (bytes as usize).div_ceil(size_of::<usize>())];
        check(GetTokenInformation(
            token.as_raw_handle(),
            TokenUser,
            words.as_mut_ptr().cast(),
            bytes,
            &mut bytes,
        ))?;
        let user = &*words.as_ptr().cast::<TOKEN_USER>();
        let mut raw = null_mut();
        check(ConvertSidToStringSidW(user.User.Sid, &mut raw))?;
        let _sid = Local(raw.cast());
        // The successful call returns a NUL-terminated UTF-16 SID string.
        let mut len = 0;
        while *raw.add(len) != 0 {
            len += 1;
        }
        String::from_utf16(std::slice::from_raw_parts(raw, len)).map_err(io::Error::other)
    }
}

fn private<T>(
    inherit: bool,
    create: impl FnOnce(&SECURITY_ATTRIBUTES) -> io::Result<T>,
) -> io::Result<T> {
    let flags = if inherit { "OICI" } else { "" };
    let sid = user_sid()?;
    let acl = format!("D:P(A;{flags};FA;;;SY)(A;{flags};FA;;;{sid})");
    let acl = wide(OsStr::new(&acl));
    let mut ptr = null_mut();
    // SAFETY: input is terminated and descriptor lives throughout synchronous creation.
    unsafe {
        check(ConvertStringSecurityDescriptorToSecurityDescriptorW(
            acl.as_ptr(),
            SDDL_REVISION_1,
            &mut ptr,
            null_mut(),
        ))?;
    }
    let descriptor = Local(ptr);
    create(&SECURITY_ATTRIBUTES {
        nLength: size_of::<SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: descriptor.0,
        bInheritHandle: 0,
    })
}

pub fn private_dir(path: &Path) -> io::Result<()> {
    // local_path has already rebuilt an absolute drive path from checked
    // components. Use the extended form only at this Win32 boundary.
    let name = wide(extended(path).as_os_str());
    // SAFETY: path is normalized, NUL-free and terminated. No reuse if the leaf exists.
    private(true, |attrs| unsafe {
        check(CreateDirectoryW(name.as_ptr(), attrs))
    })
}

/// Both ends connected in the parent before spawning. Only the child receives
/// the intended inherited endpoint. A competing opener fails the PID check.
pub fn local_pipe() -> io::Result<(File, File)> {
    static SEQ: AtomicU64 = AtomicU64::new(0);
    let name = format!(
        r"\\.\pipe\shihui-{}-{}",
        std::process::id(),
        SEQ.fetch_add(1, Ordering::Relaxed)
    );
    let path = wide(OsStr::new(&name));
    let rx = private(false, |attrs| {
        // SAFETY: valid NUL-terminated name, one local instance, owned handle.
        unsafe {
            let h = CreateNamedPipeW(
                path.as_ptr(),
                PIPE_ACCESS_INBOUND | FILE_FLAG_FIRST_PIPE_INSTANCE,
                PIPE_REJECT_REMOTE_CLIENTS,
                1,
                65536,
                65536,
                0,
                attrs,
            );
            if h == INVALID_HANDLE_VALUE {
                return Err(io::Error::last_os_error());
            }
            Ok(File::from_raw_handle(h))
        }
    })?;
    let tx = OpenOptions::new()
        .write(true)
        .security_qos_flags(SECURITY_IDENTIFICATION)
        .open(&name)?;
    let mut pid = 0;
    // SAFETY: rx is the server endpoint and pid is a writable u32.
    unsafe {
        check(GetNamedPipeClientProcessId(rx.as_raw_handle(), &mut pid))?;
    }
    if pid != std::process::id() {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok((rx, tx))
}

pub fn stamp(file: &File) -> io::Result<String> {
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, FILE_BASIC_INFO, FileBasicInfo, GetFileInformationByHandle,
        GetFileInformationByHandleEx,
    };
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    let mut times = FILE_BASIC_INFO::default();
    // SAFETY: both records are sized for their information class. The file
    // is pinned against replacement and writing until acquisition finishes.
    unsafe {
        check(GetFileInformationByHandle(file.as_raw_handle(), &mut info))?;
        check(GetFileInformationByHandleEx(
            file.as_raw_handle(),
            FileBasicInfo,
            (&mut times as *mut FILE_BASIC_INFO).cast(),
            size_of::<FILE_BASIC_INFO>() as u32,
        ))?;
    }
    if times.ChangeTime == 0 || (info.nFileIndexHigh == 0 && info.nFileIndexLow == 0) {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(format!(
        "{}:{}:{}:{}:{}:{}",
        info.dwVolumeSerialNumber,
        info.nFileIndexHigh,
        info.nFileIndexLow,
        times.CreationTime,
        times.LastWriteTime,
        times.ChangeTime
    ))
}
