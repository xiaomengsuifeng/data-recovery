//! Private, single-client desktop worker. No sockets or command strings.
mod index;
use crate::native::{self, Options, Stop};
use index::View;
use serde_json::{Value, json};
use shihui_core::{Error, Partition, Reader, Result, inspect};
use shihui_platform::Image;
use shihui_protocol::{
    desktop::{Action, Event, Request, VERSION},
    receive, send,
};
use std::{
    io,
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
};

fn parts(path: &Path, sector: u32, offset: Option<u64>, stop: Stop) -> Result<Vec<Partition>> {
    let mut source = if let Some(s) = crate::acquisition::captured(path, stop)? {
        if !s.coverage.complete() || s.seal.is_none() {
            return Err(Error::MissingRange);
        }
        s.image
    } else {
        Image::open(path)?
    };
    inspect(&mut Reader::new(&mut source, stop)?, sector, offset)
}
#[derive(Default)]
struct Worker {
    view: Option<View>,
    previews: Option<native::Previews>,
}
impl Worker {
    fn open(&mut self, path: &Path, stop: Stop) -> Result<Value> {
        let mut view = View::open(path)?;
        let mut page = view.page(Default::default(), 0, None, stop)?;
        page["info"] = view.info.clone();
        page["session"] = json!(path);
        self.previews = None;
        self.view = Some(view);
        Ok(page)
    }
    fn current(&mut self) -> Result<&mut View> {
        self.view.as_mut().ok_or(Error::InvalidSession)
    }
    fn handle(
        &mut self,
        action: Action,
        stop: Stop,
        mut emit: impl FnMut(Value) -> Result<()>,
    ) -> Result<Value> {
        if stop() {
            return Err(Error::Cancelled);
        }
        let progress = |cp: &crate::Checkpoint| emit(json!({"records":cp.records}));
        match action {
            Action::Devices => crate::commands::devices(),
            Action::Inspect { image, sector } => {
                Ok(json!({"partitions":parts(&image,sector,None,stop)?}))
            }
            Action::Scan {
                image,
                sector,
                offset,
                limit,
                output,
                png,
                jpeg,
                office,
                log,
                assemble,
            } => {
                let list = parts(&image, sector, offset, stop)?;
                let [part] = list.as_slice() else {
                    return Ok(json!({"partitions":list}));
                };
                let o = Options {
                    image,
                    sector,
                    offset: part.offset,
                    limit,
                    png,
                    jpeg,
                    office,
                    log,
                    assemble_png: png && assemble,
                    assemble_jpeg: jpeg && assemble,
                    full: false,
                };
                let (_, session) = native::observe(
                    &output,
                    o,
                    None,
                    stop,
                    |_| Ok(()),
                    |total, head| emit(index::interim(total, head)),
                    None,
                )?;
                // A late Esc must not report cancellation after a durable receipt.
                let mut page = self.open(&output, &|| false)?;
                self.previews = Some(session);
                page["format"] = json!(part.format);
                Ok(page)
            }
            Action::Expand { output } => {
                let v = self.current()?;
                let mut o: Options = serde_json::from_value(v.info["options"].clone())
                    .map_err(|_| Error::InvalidSession)?;
                let s = v.store()?;
                if o.full || o.image != s.config.path {
                    return Err(Error::InvalidSession);
                }
                let list = parts(&o.image, o.sector, Some(o.offset), stop)?;
                if !matches!(&list[..],[p] if p.format!=shihui_core::Format::Ntfs) {
                    return Err(Error::Unsupported);
                }
                o.full = true;
                let (_, session) = native::observe(
                    &output,
                    o,
                    None,
                    stop,
                    |_| Ok(()),
                    |total, head| emit(index::interim(total, head)),
                    Some(&s.config),
                )?;
                let page = self.open(&output, &|| false)?;
                self.previews = Some(session);
                Ok(page)
            }
            Action::Open { path } => self.open(&path, stop),
            Action::Resume { path, output } => {
                native::resume(&path, Some(output.clone()), stop, progress)?;
                self.open(&output, &|| false)
            }
            Action::Acquire {
                image,
                output,
                resume,
                timeout,
                retries,
            } => {
                let report = if resume {
                    native::capture::resume(&image, Some(output), stop, progress)?
                } else {
                    native::capture::run(
                        &output,
                        image,
                        native::capture::Settings {
                            block_bytes: 16 << 20,
                            retries,
                            timeout,
                        },
                        None,
                        stop,
                        progress,
                    )?
                };
                Ok(
                    json!({"image":report["image"],"status":report["status"],"coverage":report["coverage"]}),
                )
            }
            Action::Page {
                filter,
                start,
                focus,
            } => self.current()?.page(filter, start, focus, stop),
            Action::Select { mode, start } => self.current()?.select(mode, start, stop),
            Action::Preview { row } => {
                let view = self.view.as_ref().ok_or(Error::InvalidSession)?;
                let id = view.id(row)?;
                if self.previews.is_none() {
                    self.previews = Some(native::Previews::from_store(view.store()?, stop)?)
                }
                self.previews
                    .as_mut()
                    .ok_or(Error::InvalidSession)?
                    .preview_row(view.store()?, row, &id, stop)
            }
            Action::Location { row } => self.current()?.location(row),
            Action::Export {
                output,
                max_file_bytes,
                progressive,
            } => {
                let options = crate::export::Options {
                    max_file_bytes,
                    progressive,
                };
                let v = self.view.as_ref().ok_or(Error::InvalidSession)?;
                let (rows, ids) = v.ids(stop)?;
                crate::commands::validate_ids(&ids)?;
                let store = v.store()?;
                let mut report = if let Some(session) = &mut self.previews {
                    session.export_rows(store, &output, &rows, &ids, options, stop)?
                } else {
                    native::recover_from_store(store, &output, &ids, false, options, stop)?
                };
                report["output"] = json!(output);
                Ok(report)
            }
            _ => Err(Error::Protocol),
        }
    }
}
pub fn serve() -> Result<()> {
    let mut out = io::stdout().lock();
    let hello: Request = receive(&mut io::stdin().lock())?;
    if hello.id != 0 || !matches!(hello.action, Action::Hello { version: VERSION }) {
        return Err(Error::Version);
    }
    send(
        &mut out,
        &Event {
            id: 0,
            done: true,
            data: json!({"version":VERSION}),
            error: None,
        },
    )?;
    drop(out);
    let (tx, rx) = mpsc::sync_channel(8);
    let (busy, rejected) = mpsc::sync_channel(64);
    let closed = Arc::new(AtomicBool::new(false));
    let quit = closed.clone();
    // Only tiny rejection IDs are queued. Serialize each frame under the stdout lock,
    // without making the input thread wait for the client to drain the pipe.
    let replies = std::thread::spawn(move || -> Result<()> {
        for id in rejected {
            send(
                &mut io::stdout().lock(),
                &Event {
                    id,
                    done: true,
                    data: Value::Null,
                    error: Some(Error::Busy),
                },
            )?;
        }
        Ok(())
    });
    std::thread::spawn(move || {
        receive_requests(io::stdin().lock(), tx, busy);
        quit.store(true, Ordering::Release);
    });
    let mut worker = Worker::default();
    for (Request { id, action }, cancelled) in rx {
        let stop = || closed.load(Ordering::Acquire) || cancelled.load(Ordering::Acquire);
        let result = worker.handle(action, &stop, |data| {
            send(
                &mut io::stdout().lock(),
                &Event {
                    id,
                    done: false,
                    data,
                    error: None,
                },
            )
        });
        let (data, error) = match result {
            Ok(v) => (v, None),
            Err(e) => (Value::Null, Some(e)),
        };
        send(
            &mut io::stdout().lock(),
            &Event {
                id,
                done: true,
                data,
                error,
            },
        )?;
    }
    replies.join().map_err(|_| Error::Io)?
}

fn receive_requests(
    mut input: impl io::Read,
    tx: mpsc::SyncSender<(Request, Arc<AtomicBool>)>,
    busy: mpsc::SyncSender<u64>,
) {
    let mut last = 0;
    let mut pending = std::collections::BTreeMap::<u64, std::sync::Weak<AtomicBool>>::new();
    while let Ok(r) = receive::<Request>(&mut input) {
        if matches!(r.action, Action::Cancel) {
            if r.id == 0 || r.id > last {
                break;
            }
            if let Some(flag) = pending.get(&r.id).and_then(|token| token.upgrade()) {
                flag.store(true, Ordering::Release);
            }
        } else {
            if r.id <= last {
                break;
            }
            last = r.id;
            pending.retain(|_, token| token.strong_count() != 0);
            let flag = Arc::new(AtomicBool::new(false));
            pending.insert(r.id, Arc::downgrade(&flag));
            match tx.try_send((r, flag)) {
                Ok(()) => (),
                Err(mpsc::TrySendError::Full((r, _))) => {
                    // A client that also stops draining replies cannot grow memory indefinitely.
                    if busy.try_send(r.id).is_err() {
                        break;
                    }
                }
                Err(mpsc::TrySendError::Disconnected(_)) => break,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cancellation_bypasses_a_full_request_queue() {
        let (tx, rx) = mpsc::sync_channel(8);
        let (busy, rejected) = mpsc::sync_channel(64);
        let mut input = vec![];
        for id in 1..=12 {
            send(
                &mut input,
                &Request {
                    id,
                    action: Action::Preview { row: 1 },
                },
            )
            .unwrap();
        }
        send(
            &mut input,
            &Request {
                id: 1,
                action: Action::Cancel,
            },
        )
        .unwrap();
        receive_requests(&input[..], tx, busy);
        let queued: Vec<_> = rx.into_iter().collect();
        assert_eq!(queued.len(), 8);
        assert!(queued[0].1.load(Ordering::Acquire));
        assert!(queued[1..].iter().all(|q| !q.1.load(Ordering::Acquire)));
        assert_eq!(rejected.into_iter().collect::<Vec<_>>(), [9, 10, 11, 12]);
    }
}
