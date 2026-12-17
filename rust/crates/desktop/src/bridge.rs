//! Keep pipe I/O off the window thread. Only our own child is ever reaped.
use shihui_core::{Error, Result};
use shihui_protocol::{
    desktop::{Action, Event, Request, VERSION},
    receive, send,
};
use std::{
    os::windows::process::CommandExt,
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver, SyncSender},
    thread,
    time::Duration,
};
use windows_sys::Win32::UI::WindowsAndMessaging::PostMessageW;
pub const READY: u32 = 0x8001;
pub struct Bridge {
    child: Child,
    tx: Option<SyncSender<Request>>,
    pub rx: Receiver<Result<Event>>,
    pub id: u64,
    threads: Vec<thread::JoinHandle<()>>,
}
impl Bridge {
    pub fn start(hwnd: usize) -> Result<Self> {
        let exe = std::env::current_exe()
            .map_err(|_| Error::EngineExit)?
            .with_file_name("recovery.exe");
        let (input, mut writer) = shihui_platform::local_pipe().map_err(|_| Error::Io)?;
        let (mut reader, output) = shihui_platform::local_pipe().map_err(|_| Error::Io)?;
        let child = Command::new(exe)
            .arg("--desktop-worker")
            .stdin(input)
            .stdout(output)
            .stderr(Stdio::null())
            .creation_flags(0x00000008) // DETACHED_PROCESS, redirected private handles only.
            .spawn()
            .map_err(|_| Error::EngineExit)?;
        let (tx, commands) = mpsc::sync_channel::<Request>(4);
        let (events, rx) = mpsc::sync_channel(6);
        let write = thread::spawn(move || {
            for req in commands {
                if send(&mut writer, &req).is_err() {
                    break;
                }
            }
        });
        let read = thread::spawn(move || {
            loop {
                let r = receive::<Event>(&mut reader);
                let end = r.is_err();
                if events.send(r).is_err() {
                    break;
                }
                // SAFETY: notification contains no pointers or user data.
                unsafe {
                    PostMessageW(hwnd as _, READY, 0, 0);
                }
                if end {
                    break;
                }
            }
        });
        let s = Self {
            child,
            tx: Some(tx),
            rx,
            id: 0,
            threads: vec![read, write],
        };
        s.send(Action::Hello { version: VERSION })?;
        Ok(s)
    }
    pub fn request(&mut self, action: Action) -> Result<()> {
        self.id += 1;
        self.send(action)
    }
    pub fn send(&self, action: Action) -> Result<()> {
        self.tx
            .as_ref()
            .ok_or(Error::EngineExit)?
            .try_send(Request {
                id: self.id,
                action,
            })
            .map_err(|_| Error::Busy)
    }
}
impl Drop for Bridge {
    fn drop(&mut self) {
        self.tx.take();
        for _ in 0..80 {
            while self.rx.try_recv().is_ok() {}
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        if !matches!(self.child.try_wait(), Ok(Some(_))) {
            let _ = self.child.kill();
        }
        let _ = self.child.wait();
        let (_, empty) = mpsc::channel();
        self.rx = empty;
        for thread in self.threads.drain(..) {
            let _ = thread.join();
        }
    }
}
