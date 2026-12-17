#![forbid(unsafe_code)]
//! Separate, argument-free Windows QA probe. No output path, redirection,
//! IPC or caller-specified device. Only exit status crosses the UAC boundary.
#[cfg(windows)]
fn probe() -> Result<(), u32> {
    use sha2::{Digest, Sha256};
    use shihui_core::{
        Error, Source,
        capture::{Span, collect},
        hex,
    };
    use shihui_platform::{
        Directory,
        disks::{Guard, Locations},
        vhd::{LENGTH, TestDisk},
    };
    use std::io::Read;
    if std::env::args_os().count() != 1 {
        return Err(2);
    }
    let exe = std::env::current_exe().map_err(|_| 3u32)?;
    let root = exe.parent().ok_or(4u32)?;
    let dir = Directory::open(root).map_err(|_| 5u32)?;
    let pinned = dir.read_file("r4-test.vhd").map_err(|_| 6u32)?;
    let mut bytes = Vec::new();
    (&pinned)
        .take(LENGTH + 513)
        .read_to_end(&mut bytes)
        .map_err(|_| 7u32)?;
    if hex(&Sha256::digest(&bytes))
        != "06d979961103961aa84246f5723c39ffc7c00aaba63cdfe56dee65d62a423bd8"
    {
        return Err(8);
    }
    drop(bytes);
    let mount =
        TestDisk::attach(&root.join("r4-test.vhd")).map_err(|status| status | 0x10000000)?;
    let mut source = mount.open().map_err(|e| match e {
        Error::Timeout => 11u32,
        Error::TopologyUnknown => 12,
        Error::SourceChanged => 13,
        _ => 14,
    })?;
    let (vol, head) = source.volume_head().map_err(|_| 15u32)?;
    if hex(&Sha256::digest(&head))
        != "29ad266cae57a9bd08c1cb8a3c815863c15d485507d41e5cc7e79b1e5cbceeac"
    {
        return Err(16);
    }
    let locations = Locations {
        program: &exe,
        engine: &exe,
        workspace: root,
        temp: root,
        database: root,
        export: root,
    };
    let guard = Guard::check(vol, &locations).map_err(|_| 17u32)?;
    if source.read_at(LENGTH, &mut [0; 512]) != Err(Error::Bounds)
        || source.read_at(1, &mut [0; 512]) != Err(Error::Bounds)
    {
        return Err(18);
    }
    let mut h = Sha256::new();
    let stats = collect(
        vec![Span { at: 0, len: LENGTH }],
        512,
        |span, buf| {
            buf.resize(span.len as usize, 0);
            source.read_at(span.at, buf)?;
            Ok(())
        },
        |_, data| {
            h.update(data.ok_or(Error::MissingRange)?);
            Ok(())
        },
    )
    .map_err(|_| 19u32)?;
    if stats.requests != 3
        || hex(&h.finalize()) != "7eaa4bad0f1e77e55143614f7066247e913da680639da5888802b6837d619a3c"
    {
        return Err(20);
    }
    let (after, again) = source.volume_head().map_err(|_| 21u32)?;
    if head != again {
        return Err(22);
    }
    guard.recheck(after, &locations).map_err(|_| 23u32)?;
    Ok(())
}

#[cfg(windows)]
fn main() {
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    std::thread::spawn(move || {
        let _ = tx.send(probe());
    });
    // Exit quarantines a blocked reader and closes only this process's
    // non-permanent VHD handle. No device operation outlives the probe.
    let code = match rx.recv_timeout(std::time::Duration::from_secs(45)) {
        Ok(Ok(())) => 0,
        Ok(Err(n)) => n as i32,
        Err(_) => 24,
    };
    std::process::exit(code)
}
#[cfg(not(windows))]
fn main() {
    std::process::exit(2)
}
