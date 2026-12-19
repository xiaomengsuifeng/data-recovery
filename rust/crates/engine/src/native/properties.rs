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
fn reject_previous_versions_before_opening_the_image_or_creating_output() {
    for version in [5, 6, 7] {
        check_rejected_session(version);
    }
}

fn check_rejected_session(version: u32) {
    let root = std::env::temp_dir().join(format!("native-v{version}-{}", std::process::id()));
    let recipe = Recipe {
        native_version: version,
        options: Options {
            image: root.join("absent.img"),
            sector: 512,
            limit: 1,
            ..Options::default()
        },
        source: Config {
            algorithm: format!("native-image-v{version}"),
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
        recover(&root, &out, &[], false, export::Options::safe(512), &|| {
            false
        }),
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
fn fat32_short_hints_are_searchable_but_never_export_paths() {
    use crate::commands::{Browse, Query};

    let root = std::env::temp_dir().join(format!("short-hints-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let image = root.join("volume.img");
    let session = root.join("session");
    let out = root.join("out");
    // FAT32 root directory with two indistinguishable short names, one empty file.
    let heap = (32 + 520) * 512;
    let sectors = heap / 512 + 65536;
    let mut bytes = vec![0u8; sectors * 512];
    bytes[..3].copy_from_slice(&[0xeb, 0x58, 0x90]);
    bytes[11..17].copy_from_slice(&[0, 2, 1, 32, 0, 1]);
    bytes[21] = 0xf8;
    bytes[32..36].copy_from_slice(&(sectors as u32).to_le_bytes());
    bytes[36..40].copy_from_slice(&520u32.to_le_bytes());
    bytes[44] = 2;
    bytes[510..512].copy_from_slice(&[85, 170]);
    bytes[32 * 512..32 * 512 + 12].fill(255);
    bytes[32 * 512] = 0xf8;
    for at in [heap, heap + 32] {
        bytes[at..at + 12].copy_from_slice(b"\xe5ILE    TXT ");
    }
    bytes[heap + 26] = 3;
    bytes[heap + 28] = 3;
    bytes[heap + 512..heap + 515].copy_from_slice(b"abc");
    std::fs::write(&image, bytes).unwrap();
    let options = Options {
        image,
        sector: 512,
        limit: 10,
        ..Options::default()
    };
    let stop = &|| false;
    scan(&session, options, None, stop, |_| Ok(())).unwrap();
    let mut store = Store::open(&session, false).unwrap();
    let mut search = |text: &str| {
        store
            .browse(Browse::Query {
                query: Query {
                    contains: Some(text.into()),
                    ..Query::default()
                },
            })
            .unwrap()
    };
    assert_eq!(search("file.txt")["rows"], json!([]));
    let page = search("ile.txt");
    let rows = page["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 2);
    assert_ne!(rows[0]["id"], rows[1]["id"]);
    for row in rows {
        assert!(row["original_path"].is_null());
        assert_eq!(row["residual_name"], "?ILE.TXT");
    }
    let id = rows.iter().find(|r| r["size"] == 3).unwrap()["id"]
        .as_str()
        .unwrap();
    drop(store);
    recover(
        &session,
        &out,
        &[id.into()],
        false,
        export::Options::safe(512),
        stop,
    )
    .unwrap();
    let report: Value =
        serde_json::from_slice(&std::fs::read(out.join("recovery.json")).unwrap()).unwrap();
    assert_eq!(report["selected_count"], 1);
    let file = &report["results"][0];
    assert!(file["original_path"].is_null());
    assert_eq!(file["path_evidence"], "unknown");
    assert!(file["observed_path"].is_null());
    assert_eq!(file["observed_path_hex"], "");
    assert_eq!(file["short_name_hex"], shihui_core::hex(b"\xe5ILE    TXT"));
    assert_eq!(file["residual_name"], "?ILE.TXT");
    assert!(
        file["warnings"]
            .as_array()
            .unwrap()
            .contains(&json!("short_first_byte_lost"))
    );
    let saved = format!("files/_unknown/{id}.bin");
    assert_eq!(file["saved_path"], saved);
    assert_eq!(std::fs::read(out.join(saved)).unwrap(), b"abc");
    std::fs::remove_dir_all(root).unwrap();
}

fn deleted_text_volume() -> Vec<u8> {
    // FAT12 with one deleted file. Its original path is unknown.
    let mut bytes = vec![0u8; 16 * 512];
    bytes[..3].copy_from_slice(&[0xeb, 0x3c, 0x90]);
    bytes[11..24].copy_from_slice(&[0, 2, 1, 1, 0, 1, 16, 0, 16, 0, 0xf8, 1, 0]);
    bytes[510..517].copy_from_slice(&[85, 170, 248, 255, 255, 255, 15]);
    bytes[1024..1036].copy_from_slice(b"\xe5ILE    TXT ");
    bytes[1050] = 2;
    bytes[1052] = 3;
    bytes[1536..1539].copy_from_slice(b"abc");
    bytes
}

#[test]
fn progressive_export_requires_fresh_consent_and_keeps_normal_files() {
    use shihui_protocol::desktop::ProgressiveExport::{Allow, Ask, Skip};

    let root = std::env::temp_dir().join(format!("progressive-export-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let image = root.join("volume.img");
    let session = root.join("session");
    let mut bytes = deleted_text_volume();
    // Two 8x8 gray blocks, one zero code per block in each of the DC and AC scans.
    let mut jpg = vec![255, 216, 255, 219, 0, 67, 0];
    jpg.extend([1; 64]);
    jpg.extend([255, 194, 0, 11, 8, 0, 8, 0, 16, 1, 1, 17, 0]);
    jpg.extend([255, 196, 0, 38]);
    for table in [0, 16] {
        jpg.extend([table, 1]);
        jpg.extend([0; 16]);
    }
    for (first, last) in [(0, 0), (1, 63)] {
        jpg.extend([255, 218, 0, 8, 1, 1, 0, first, last, 0, 63]);
    }
    jpg.extend([255, 217]);
    bytes[2048..2048 + jpg.len()].copy_from_slice(&jpg);
    std::fs::write(&image, bytes).unwrap();
    let options = Options {
        image,
        sector: 512,
        limit: 10,
        jpeg: true,
        ..Options::default()
    };
    let stop = &|| false;
    scan(&session, options, None, stop, |_| Ok(())).unwrap();
    let mut preview = Previews::open(&session, stop).unwrap();
    assert_eq!(preview.ids.len(), 2);
    let id = shihui_core::hex(&preview.ids[1]);
    assert_eq!(
        preview.preview(&id, stop).unwrap()["progressive_length_unknown"],
        true
    );
    let store = Store::open(&session, false).unwrap();
    let out = root.join("first");
    // Cancel after counting the JPEG, before the next row or any output.
    let (mut indices, mut chosen) = store.candidates_where(|_| true).unwrap();
    indices.reverse();
    chosen.reverse();
    assert_eq!(chosen[0].id, id);
    preview.task.indices = indices;
    let polled = std::cell::Cell::new(false);
    assert_eq!(
        export::batch(
            &mut preview.task,
            &chosen,
            &session,
            Output::prepare(&out).unwrap(),
            export::Options {
                max_file_bytes: 512,
                progressive: Ask,
            },
            &|| polled.replace(true),
        ),
        Err(Error::Cancelled)
    );
    assert!(!out.exists());
    preview.task.indices.clear();
    let mut export = |progressive, max_file_bytes, path: &Path| {
        preview
            .export_rows(
                &store,
                path,
                &[2],
                std::slice::from_ref(&id),
                export::Options {
                    max_file_bytes,
                    progressive,
                },
                stop,
            )
            .unwrap()
    };
    assert_eq!(export(Ask, 512, &out)["progressive_count"], 1);
    assert!(!out.exists());
    let accepted = export(Allow, jpg.len() as u64, &out);
    assert_eq!(accepted["progressive_length_unknown_count"], 1);
    let report = |p: &Path| -> Value {
        serde_json::from_slice(&std::fs::read(p.join("recovery.json")).unwrap()).unwrap()
    };
    let first = report(&out);
    let row = &first["results"][0];
    assert_eq!(row["status"], "exported_unverified");
    assert_eq!(
        std::fs::read(out.join(row["saved_path"].as_str().unwrap())).unwrap(),
        jpg
    );
    for policy in [Ask, Allow] {
        let dest = root.join(format!("limit-{policy:?}"));
        let limited = export(policy, 3, &dest);
        assert_eq!(limited["status"], "completed");
        assert_eq!(limited["skipped_count"], 1);
        assert_eq!(limited["progressive_skipped_count"], 0);
        assert_eq!(
            report(&dest)["results"][0]["warnings"],
            json!(["max_file_bytes"])
        );
    }
    let again = root.join("again");
    assert_eq!(export(Skip, 512, &again)["progressive_skipped_count"], 1);
    assert_eq!(
        std::fs::read_dir(again.join("files/_unknown"))
            .unwrap()
            .count(),
        0
    );
    drop(store);
    drop(preview);

    let mixed = root.join("mixed");
    let summary = recover(
        &session,
        &mixed,
        &[],
        false,
        export::Options::safe(512),
        stop,
    )
    .unwrap();
    assert_eq!(exit_code(&summary), 1);
    assert_eq!(summary["exported_unverified_count"], 1);
    assert_eq!(summary["progressive_skipped_count"], 1);
    assert_eq!(summary["progressive_length_unknown_count"], 0);
    let rows = &report(&mixed)["results"];
    assert_eq!(
        std::fs::read(mixed.join(rows[0]["saved_path"].as_str().unwrap())).unwrap(),
        b"abc"
    );
    assert_eq!(rows[1]["status"], "skipped");
    assert_eq!(rows[1]["skip_reason"], "progressive_length_unknown");
    assert!(rows[1]["saved_path"].is_null() && rows[1]["sha256"].is_null());
    assert_eq!(rows[1]["actual_size"], 0);
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn export_uses_verified_rows_across_a_concurrent_commit() {
    use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

    let root = std::env::temp_dir().join(format!("native-snapshot-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let image = root.join("volume.img");
    let bytes = deleted_text_volume();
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
        let report = recover(
            &session,
            &output,
            ids,
            selected,
            export::Options::safe(512),
            &concurrent_commit,
        )
        .unwrap();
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
