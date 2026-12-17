//! One pinned image, one outstanding synchronous read. The timed-out
//! buffer stays on the reader thread even if a driver ignores cancellation.
use shihui_core::{Error, Result, Source, capture::Span};
use shihui_platform::Image;
use std::{
    sync::mpsc::{self, Receiver, RecvTimeoutError, SyncSender},
    thread,
    time::{Duration, Instant},
};

struct Request {
    span: Span,
    data: Vec<u8>,
}
type Response = (Vec<u8>, Result<()>);
pub(super) struct Reader {
    tx: SyncSender<Request>,
    rx: Receiver<Response>,
    #[cfg(windows)]
    worker: thread::JoinHandle<()>,
    timeout: Duration,
}

#[cfg(feature = "r4-qa")]
fn simulate(span: Span) -> Result<()> {
    let Ok(spec) = std::env::var("SHIHUI_R4_READ") else {
        return Ok(());
    };
    let (action, at) = spec.split_once(':').ok_or(Error::Protocol)?;
    let at = at.parse::<u64>().map_err(|_| Error::Protocol)?;
    if !(span.at..span.at + span.len).contains(&at) {
        return Ok(());
    }
    Err(match action {
        "media" => Error::Media,
        "disconnect" => Error::Disconnected,
        "changed" => Error::SourceChanged,
        "denied" => Error::AccessDenied,
        "cancel" => Error::Cancelled,
        "hang" => {
            thread::sleep(Duration::from_secs(10));
            Error::Timeout
        }
        _ => return Ok(()),
    })
}

fn read(src: &mut Image, stamp: &str, span: Span, data: &mut Vec<u8>) -> Result<()> {
    if src.stamp()? != stamp {
        return Err(Error::SourceChanged);
    }
    if span.len == 0 {
        return Ok(());
    }
    data.resize(span.len as usize, 0);
    #[cfg(feature = "r4-qa")]
    let result = simulate(span).and_then(|()| {
        let spec = std::env::var("SHIHUI_R4_READ").unwrap_or_default();
        if spec == format!("short:{}", span.at) {
            return Ok(data.len() - 1);
        }
        if spec == format!("eof:{}", span.at) {
            return Ok(0);
        }
        src.read_at(span.at, data)
    });
    #[cfg(not(feature = "r4-qa"))]
    let result = src.read_at(span.at, data);
    match result {
        Ok(0) => Err(Error::Truncated),
        Ok(n) if n == data.len() => Ok(()),
        Ok(_) => Err(Error::ShortRead),
        Err(Error::Media) if src.stamp()? != stamp => Err(Error::SourceChanged),
        Err(e) => Err(e),
    }
}

impl Reader {
    pub fn new(mut image: Image, stamp: String, timeout: u64) -> Result<Self> {
        let (tx, req) = mpsc::sync_channel::<Request>(1);
        let (response, rx) = mpsc::sync_channel(1);
        let worker = thread::Builder::new()
            .name("acquire-read".into())
            .spawn(move || {
                while let Ok(Request { span, mut data }) = req.recv() {
                    let result = read(&mut image, &stamp, span, &mut data);
                    if response.send((data, result)).is_err() {
                        break;
                    }
                }
            })
            .map_err(|_| Error::Io)?;
        // Only Windows needs the handle to interrupt synchronous I/O.
        // The request channel controls the worker's lifetime on all platforms.
        #[cfg(not(windows))]
        drop(worker);
        Ok(Self {
            tx,
            rx,
            #[cfg(windows)]
            worker,
            timeout: Duration::from_secs(timeout),
        })
    }

    pub fn fetch(&self, span: Span, data: &mut Vec<u8>, stop: &dyn Fn() -> bool) -> Result<()> {
        if stop() {
            return Err(Error::Cancelled);
        }
        let issued = Instant::now();
        self.tx
            .try_send(Request {
                span,
                data: std::mem::take(data),
            })
            .map_err(|_| Error::Disconnected)?;
        loop {
            let left = self.timeout.saturating_sub(issued.elapsed());
            if stop() || left.is_zero() {
                #[cfg(windows)]
                shihui_platform::disks::cancel_read(&self.worker);
                let _ = self.rx.recv_timeout(Duration::from_millis(250));
                return Err(if left.is_zero() {
                    Error::Timeout
                } else {
                    Error::Cancelled
                });
            }
            match self.rx.recv_timeout(left.min(Duration::from_millis(20))) {
                Ok((bytes, status)) => {
                    if stop() {
                        return Err(Error::Cancelled);
                    }
                    if issued.elapsed() > self.timeout {
                        return Err(Error::Timeout);
                    }
                    *data = bytes;
                    return status;
                }
                Err(RecvTimeoutError::Timeout) => continue,
                Err(RecvTimeoutError::Disconnected) => return Err(Error::Disconnected),
            }
        }
    }
}
