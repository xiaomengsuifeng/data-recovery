//! Independent P2 reference. No recovery engine, journal or IPC. Same
//! block, SHA-256, destination readback and per-block durable data writes.
use sha2::{Digest, Sha256};
use shihui_core::{Source, capture::BLOCK, hex};
use shihui_platform::{Image, Output};
use std::{
    io::{Read, Seek, Write},
    path::Path,
    time::Instant,
};

fn main() {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    let [mode, input, output] = args.as_slice() else {
        panic!("copy | read | write, INPUT, NEW")
    };
    assert!(matches!(mode.as_str(), "copy" | "read" | "write"));
    let mut src = Image::open(Path::new(input)).unwrap();
    let len = src.size();
    assert!(len > 0 && len <= 64 << 30);
    let dst = (mode != "read").then(|| {
        Output::prepare(Path::new(output))
            .unwrap()
            .create()
            .unwrap()
    });
    let mut file = dst
        .as_ref()
        .map(|d| d.exclusive_file("reference.bin").unwrap());
    if let Some(f) = &file {
        f.set_len(len).unwrap();
        f.sync_all().unwrap()
    }
    let mut block = vec![0u8; BLOCK as usize];
    let mut receipts = vec![];
    if mode == "write" {
        assert_eq!(src.read_at(0, &mut block).unwrap(), BLOCK as usize);
    }
    let start = Instant::now();
    for at in (0..len).step_by(BLOCK as usize) {
        let data = &mut block[..(len - at).min(BLOCK) as usize];
        if mode != "write" {
            assert_eq!(src.read_at(at, data).unwrap(), data.len())
        }
        if let Some(f) = &mut file {
            f.write_all(data).unwrap();
            if mode == "copy" {
                f.sync_all().unwrap();
                receipts.push((data.len(), Sha256::digest(&*data)));
            }
        }
    }
    if let Some(f) = &file {
        f.sync_all().unwrap()
    }
    let sequential = start.elapsed();
    let mut all = Sha256::new();
    if mode == "copy" {
        let f = file.as_mut().unwrap();
        f.rewind().unwrap();
        for (size, hash) in receipts {
            let data = &mut block[..size];
            f.read_exact(data).unwrap();
            assert_eq!(Sha256::digest(&*data), hash);
            all.update(data);
        }
    }
    src.recheck().unwrap();
    println!(
        "{}",
        serde_json::json!({"mode":mode,"bytes":len,"sequential_s":sequential.as_secs_f64(),
        "seconds":start.elapsed().as_secs_f64(),"sha256":(mode=="copy").then(||hex(&all.finalize()))})
    );
}
