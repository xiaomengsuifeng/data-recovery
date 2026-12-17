use super::*;
use shihui_core::Window;
use shihui_protocol::{
    desktop::{Action, Request},
    receive, send,
};

struct Seed(u64);
impl Seed {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
}

#[test]
fn bounded_mutations_of_frames_receipts_and_previews() {
    let mut seed = Seed(0x5280_2026_1216);
    let mut valid = vec![];
    send(
        &mut valid,
        &Request {
            id: 42,
            action: Action::Cancel,
        },
    )
    .unwrap();
    let receipt =
        br#"{"schema_version":1,"source":{"size":12},"status":"scanned","candidates":[]}"#;
    let mut ok = 0;
    for i in 0..8192 {
        let mut bytes = match i % 4 {
            0 => valid.clone(),
            1 => receipt.to_vec(),
            2 => b"PK\x03\x04".to_vec(),
            _ => vec![0; (seed.next() % 512) as usize],
        };
        for _ in 0..(seed.next() % 9) {
            let pos = (seed.next() as usize) % (bytes.len() + 1);
            let b = seed.next() as u8;
            if pos == bytes.len() {
                bytes.push(b)
            } else {
                bytes[pos] = b
            }
        }
        if let Ok(v) = decode::<Value>(&bytes) {
            let encoded = serde_json::to_vec(&v).unwrap();
            assert_eq!(decode::<Value>(&encoded).unwrap(), v)
        }
        if let Ok(msg) = receive::<Request>(&mut bytes.as_slice()) {
            ok += 1;
            let mut buf = vec![];
            send(&mut buf, &msg).unwrap();
            assert_eq!(receive::<Request>(&mut buf.as_slice()).unwrap(), msg)
        }
        assert!(render::render(&bytes, &|| false).is_ok());
    }
    assert!(ok > 0 && ok < 8192);
    let nested = format!("{}0{}", "[".repeat(65), "]".repeat(65));
    assert_eq!(decode::<Value>(nested.as_bytes()), Err(Error::Limit));
}
#[test]
fn checked_ranges_match_wide_arithmetic() {
    let mut seed = Seed(0x5280_2026_1216);
    for i in 0..65536 {
        let sector = 512u32 << (i % 4);
        let size = seed.next();
        let lba = seed.next() >> if i % 3 == 0 { 0 } else { 14 };
        let count = seed.next() >> if i % 2 == 0 { 0 } else { 16 };
        let result = Window::whole(size).sectors(lba, count, sector);
        let fits = (u128::from(lba) + u128::from(count)) * u128::from(sector) <= u128::from(size);
        assert_eq!(
            result.is_ok(),
            fits,
            "case {i}: {size} {lba} {count} {sector}"
        );
        if let Ok(area) = result {
            assert_eq!(area.start(), lba * u64::from(sector));
            assert_eq!(area.length(), count * u64::from(sector));
        }
    }
}

#[test]
fn only_the_current_complete_options_are_accepted() {
    let current = json!(Options::default());
    assert!(serde_json::from_value::<Options>(current.clone()).is_ok());
    for key in [
        "guided_jpeg",
        "strict_jpeg",
        "ordered_jpeg_paths",
        "disjoint_jpeg",
    ] {
        let mut previous = current.clone();
        previous[key] = json!(true);
        assert!(serde_json::from_value::<Options>(previous).is_err());
    }
    let mut missing = current;
    missing.as_object_mut().unwrap().remove("full");
    assert!(serde_json::from_value::<Options>(missing).is_err());
}

fn inventory(path: &Path) -> std::collections::BTreeMap<std::ffi::OsString, Vec<u8>> {
    std::fs::read_dir(path)
        .unwrap()
        .map(|entry| {
            let entry = entry.unwrap();
            (entry.file_name(), std::fs::read(entry.path()).unwrap())
        })
        .collect()
}

// Snapshot a test writer at a fixed commit boundary, before checkpointing.
fn copy_wal(path: &Path, copy: &Path, with_index: bool) {
    std::fs::create_dir(copy).unwrap();
    for name in ["session.sqlite3", "session.sqlite3-wal", "writer.lock"] {
        std::fs::copy(path.join(name), copy.join(name)).unwrap();
    }
    if with_index {
        let name = "session.sqlite3-shm";
        std::fs::copy(path.join(name), copy.join(name)).unwrap();
    }
}

#[test]
fn reject_v5_before_opening_the_image_or_creating_output() {
    let root = std::env::temp_dir().join(format!("native-v5-{}", std::process::id()));
    let recipe = Recipe {
        native_version: 5,
        options: Options {
            image: root.join("absent.img"),
            sector: 512,
            limit: 1,
            ..Options::default()
        },
        source: Config {
            algorithm: "native-image-v5".into(),
            capture: None,
            path: root.join("absent.img"),
            sha256: "0".repeat(64),
            size: 8192,
            sector: 512,
            offset: 0,
            code_page: 65001,
            limit: 1,
        },
        stamp: "old".into(),
    };
    let store = Store::create(Output::prepare(&root).unwrap(), &recipe.source).unwrap();
    save(&store.dir, "scan-progress.json", &recipe).unwrap();
    // A second writer must lose the lock before it can probe even an old session.
    assert!(matches!(Store::open(&root, true), Err(Error::SessionBusy)));
    for with_index in [true, false] {
        let copy = root.join("old");
        copy_wal(&root, &copy, with_index);
        let original = inventory(&copy);
        for write in [false, true] {
            assert!(matches!(Store::open(&copy, write), Err(Error::Version)));
            assert!(inventory(&copy) == original, "changed rejected WAL session");
        }
        std::fs::remove_dir_all(copy).unwrap();
    }
    drop(store);
    let original = inventory(&root);
    let out = root.join("blocked");
    for write in [false, true] {
        assert!(matches!(Store::open(&root, write), Err(Error::Version)));
        assert!(inventory(&root) == original);
    }
    assert!(matches!(
        Previews::open(&root, &|| false),
        Err(Error::Version)
    ));
    assert_eq!(
        resume(&root, Some(out.clone()), &|| false, |_| Ok(())),
        Err(Error::Version)
    );
    assert_eq!(
        recover(&root, &out, &[], false, 512, &|| false),
        Err(Error::Version)
    );
    assert!(!out.exists());
    assert!(inventory(&root) == original);
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn opening_a_session_preserves_all_files_and_reads_committed_wal_rows() {
    let root = std::env::temp_dir().join(format!("native-wal-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let path = root.join("session");
    let config = Config {
        algorithm: ALGORITHM.into(),
        capture: None,
        path: root.join("image.img"),
        sha256: "a".repeat(64),
        size: 8192,
        sector: 512,
        offset: 0,
        code_page: 65001,
        limit: 1,
    };
    let writer = Store::create(Output::prepare(&path).unwrap(), &config).unwrap();
    // The session table itself is still in the log.
    for with_index in [true, false] {
        let copy = root.join(if with_index { "pair" } else { "log" });
        copy_wal(&path, &copy, with_index);
        let original = inventory(&copy);
        assert!(!original[std::ffi::OsStr::new("session.sqlite3-wal")].is_empty());
        let reader = Store::open(&copy, false).unwrap();
        assert_eq!(reader.identity, writer.identity);
        assert!(reader.conn.execute("DELETE FROM session", []).is_err());
        drop(reader);
        assert!(inventory(&copy) == original, "changed files in {copy:?}");
        assert!(matches!(
            Store::open_selection(&copy, &["0".repeat(64)]),
            Err(Error::InvalidSelection)
        ));
        assert!(
            inventory(&copy) == original,
            "failed selection consumed the log"
        );
        #[cfg(windows)]
        if with_index {
            // A tool holding just the SHM open is not a live SQLite peer.
            let _external = std::fs::OpenOptions::new()
                .write(true)
                .open(copy.join("session.sqlite3-shm"))
                .unwrap();
            assert!(matches!(Store::open(&copy, false), Err(Error::SessionBusy)));
            assert!(inventory(&copy) == original);
        }
    }
    drop(writer);
    let original = inventory(&path);
    let a = Store::open(&path, false).unwrap();
    let b = Store::open(&path, false).unwrap();
    assert_eq!(a.identity, b.identity);
    assert!(a.conn.execute("DELETE FROM session", []).is_err());
    drop(a);
    drop(b);
    assert!(inventory(&path) == original, "readers left sidecars");
    std::fs::write(path.join("session.sqlite3-shm"), b"orphan").unwrap();
    let orphan = inventory(&path);
    for write in [false, true] {
        assert!(matches!(
            Store::open(&path, write),
            Err(Error::InvalidSession)
        ));
        assert!(inventory(&path) == orphan);
    }
    std::fs::remove_dir_all(root).unwrap();
}

#[cfg(windows)]
#[test]
fn read_only_archives_do_not_ignore_a_committed_log() {
    let root = std::env::temp_dir().join(format!("archive-{}", std::process::id()));
    let parent = root
        .join("照片 #50%23".repeat(16))
        .join("长路径".repeat(38));
    std::fs::create_dir_all(&parent).unwrap();
    let path = parent.join("main");
    let config = Config {
        algorithm: ALGORITHM.into(),
        capture: None,
        path: root.join("image.img"),
        sha256: "a".repeat(64),
        size: 8192,
        sector: 512,
        offset: 0,
        code_page: 65001,
        limit: 1,
    };
    let writer = Store::create(Output::prepare(&path).unwrap(), &config).unwrap();
    let id = writer.identity.clone();
    let pair = parent.join("pair");
    let log = parent.join("log");
    copy_wal(&path, &pair, true);
    copy_wal(&path, &log, false);
    drop(writer);
    for dir in [&path, &pair, &log] {
        let file = dir.join("session.sqlite3");
        let original = file.metadata().unwrap().permissions();
        let mut ro = original.clone();
        ro.set_readonly(true);
        std::fs::set_permissions(&file, ro).unwrap();
        let before = inventory(dir);
        let result = Store::open(dir, false);
        if dir == &log {
            assert!(matches!(result, Err(Error::SessionReadOnly)));
        } else {
            let reader = result.unwrap();
            assert_eq!(reader.identity, id);
            assert!(reader.conn.execute("DELETE FROM session", []).is_err());
        }
        assert!(matches!(
            Store::open(dir, true),
            Err(Error::SessionReadOnly)
        ));
        assert!(inventory(dir) == before);
        std::fs::set_permissions(&file, original).unwrap();
    }
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn export_uses_verified_rows_across_a_concurrent_commit() {
    use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

    let root = std::env::temp_dir().join(format!("native-snapshot-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let image = root.join("volume.img");
    // FAT12 with one deleted file. Its original path is unknown.
    let mut bytes = vec![0u8; 16 * 512];
    bytes[..3].copy_from_slice(&[0xeb, 0x3c, 0x90]);
    bytes[11..24].copy_from_slice(&[0, 2, 1, 1, 0, 1, 16, 0, 16, 0, 0xf8, 1, 0]);
    bytes[510..517].copy_from_slice(&[85, 170, 248, 255, 255, 255, 15]);
    bytes[1024..1036].copy_from_slice(b"\xe5ILE    TXT ");
    bytes[1050] = 2;
    bytes[1052] = 3;
    bytes[1536..1539].copy_from_slice(b"abc");
    std::fs::write(&image, bytes).unwrap();
    let options = Options {
        image,
        sector: 512,
        limit: 10,
        ..Options::default()
    };
    for mode in ["default", "id", "selected"] {
        let session = root.join(mode);
        scan(&session, options.clone(), None, &|| false, |_| Ok(())).unwrap();

        // Count a dry replay so the second connection commits at the final source
        // check, after row verification and before selection. No sleeps or races.
        let calls = AtomicUsize::new(0);
        let preview = Previews::open(&session, &|| {
            calls.fetch_add(1, Relaxed);
            false
        })
        .unwrap();
        assert_eq!(preview.ids.len(), 1);
        let id = shihui_core::hex(&preview.ids[0]);
        drop(preview);
        let checkpoint = calls.swap(0, Relaxed);
        let output = root.join(format!("{mode}-out"));
        let selected = mode == "selected";
        if selected {
            Store::open(&session, true)
                .unwrap()
                .browse(crate::commands::Browse::Select {
                    ids: vec![id.clone()],
                })
                .unwrap();
        }
        let ids = if mode == "id" {
            std::slice::from_ref(&id)
        } else {
            &[]
        };
        let concurrent_commit = || {
            if calls.fetch_add(1, Relaxed) + 1 != checkpoint {
                return false;
            }
            let writer = Store::open(&session, true).unwrap();
            writer.conn.execute_batch(
                "UPDATE candidates SET original_path='/changed.txt', name_key='changed.txt' WHERE row_no=1;
                 DELETE FROM selection;",
            ).unwrap();
            false
        };
        let report = recover(&session, &output, ids, selected, 512, &concurrent_commit).unwrap();
        assert_eq!(report["exported_unverified_count"], 1);
        let result: Value =
            serde_json::from_slice(&std::fs::read(output.join("recovery.json")).unwrap()).unwrap();
        let row = &result["results"][0];
        assert_eq!(row["candidate_id"], id);
        assert!(row["original_path"].is_null(), "{mode}: {row}");
        assert_eq!(
            std::fs::read(output.join(row["saved_path"].as_str().unwrap())).unwrap(),
            b"abc"
        );
        assert!(matches!(
            Previews::open(&session, &|| false),
            Err(Error::InvalidSession)
        ));
    }
    std::fs::remove_dir_all(root).unwrap();
}
