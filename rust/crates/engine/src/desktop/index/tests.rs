use super::*;

use crate::{Batch, Candidate, Checkpoint, Config, checkpoint::digest};
use shihui_platform::Output;

struct Scratch(std::path::PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) {
        std::fs::remove_dir_all(&self.0).unwrap();
    }
}

// Use the same SQLite row, sort and pagination paths as the desktop worker.
fn view() -> (Scratch, View) {
    let dir = std::env::temp_dir().join(format!(
        "r10-view-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    std::fs::create_dir(&dir).unwrap();
    let root = Scratch(dir);
    let path = root.0.join("scan");
    let config = Config {
        algorithm: native::ALGORITHM.into(),
        capture: None,
        path: "test.img".into(),
        sha256: digest(&"test").unwrap(),
        size: 1 << 20,
        sector: 512,
        offset: 0,
        limit: 205,
        code_page: 65001,
    };
    let mut store = Store::create(Output::prepare(&path).unwrap(), &config).unwrap();
    let files = (0..205u64)
        .map(|i| Candidate {
            id: format!("{:064x}", 205 - i),
            inode: i.to_string(),
            path: (i % 3 == 1).then(|| format!("/工作/{i}.txt")),
            raw: if i == 0 {
                b"/observed/0.bin".to_vec()
            } else {
                vec![]
            },
            size: if i == 1 || i == 3 { 0 } else { i },
            mtime: 0,
            crtime: 0,
        })
        .collect();
    let batch = Batch {
        files,
        records: 205,
        end_of_directory: true,
        ..Batch::default()
    };
    let cp = Checkpoint {
        sequence: 0,
        records: 0,
        candidates: 0,
        remaining: config.limit,
        pending: 1,
        complete: false,
        digest: digest(&config).unwrap(),
    }
    .advance(&batch, &|| false)
    .unwrap();
    store.commit(&batch, &cp).unwrap();
    std::fs::write(
        path.join("session.json"),
        json!({
            "schema_version":2, "candidate_count":205, "source":config, "warnings":[],
            "options":{"image":config.path,"full":true}
        })
        .to_string(),
    )
    .unwrap();
    drop(store);
    (root, View::open(&path).unwrap())
}

#[test]
fn full_location_is_bound_to_row_and_preserves_evidence() {
    let (dir, v) = view();
    let path = format!("/{}中文.docx", "层级/".repeat(1200));
    let folder = dir.0.join("scan");
    let writer = Store::open(&folder, true).unwrap();
    writer
        .conn
        .execute(
            "UPDATE candidates SET original_path=? WHERE row_no=2",
            [&path],
        )
        .unwrap();
    writer
        .conn
        .execute(
            "UPDATE candidates SET raw_path=? WHERE row_no=4",
            [b"a\0b".as_slice()],
        )
        .unwrap();
    assert_eq!(v.location(1), Err(Error::InvalidSession));
    drop((writer, v));
    let v = View::open(&folder).unwrap();
    assert_eq!(v.location(0), Err(Error::InvalidSelection));
    assert_eq!(v.location(206), Err(Error::InvalidSelection));
    assert_eq!(v.location(4), Err(Error::InvalidRecord));
    assert_eq!(v.location(3).unwrap()["path"], "");
    assert_eq!(v.location(1).unwrap()["original"], false);
    assert_eq!(v.location(1).unwrap()["path"], "/observed/0.bin");
    assert_ne!(v.row(2).unwrap()["path"], path);
    assert_eq!(v.location(2).unwrap()["path"], path);
    assert_eq!(v.location(2).unwrap()["original"], true);
}

#[test]
fn no_folding_partial_and_unknown_never_become_original_names() {
    let (_dir, mut view) = view();
    let first = view.page(Filter::default(), 0, None, &|| false).unwrap();
    assert_eq!(first["rows"][0]["size"], 0);
    assert_eq!(first["rows"][0]["rank"], 0);
    assert_eq!(first["rows"][68]["rank"], 1);
    assert_eq!(first["rows"][69]["rank"], 2);
    assert_eq!(first["rows"][69]["path"], "");
    let last = view
        .page(Filter::default(), u32::MAX, None, &|| false)
        .unwrap();
    assert_eq!(last["rows"][4]["rank"], 3);
    assert_eq!(
        view.order.iter().copied().collect::<HashSet<_>>().len(),
        205
    );
    assert!(view.ids(&|| false).is_err());
}
#[test]
fn frozen_selection_survives_new_order_and_hidden_marks() {
    let (_dir, mut view) = view();
    let files = Filter {
        directory: "/工作".into(),
        category: 2,
        ..Default::default()
    };
    view.page(files, 0, None, &|| false).unwrap();
    let r = view.select(Selection::All, 0, &|| false).unwrap();
    assert_eq!(r["selected"], 68);
    assert_eq!(
        view.select(Selection::Toggle(1), 0, &|| false),
        Err(Error::InvalidSelection)
    );
    let r = view
        .page(
            Filter {
                sort: 3,
                ..Default::default()
            },
            0,
            Some(2),
            &|| false,
        )
        .unwrap();
    assert_eq!(r["start"], 200);
    assert_eq!(r["rows"][3]["row"], 2);
    assert_eq!(r["rows"][3]["marked"], true);
    let r = view
        .page(
            Filter {
                group: 5,
                ..Default::default()
            },
            0,
            None,
            &|| false,
        )
        .unwrap();
    assert_eq!(r["count"], 68);
    let r = view.select(Selection::Clear, 0, &|| false).unwrap();
    assert_eq!(r["count"], 0);
    assert_eq!(r["rows"], json!([]));
}
#[test]
fn dates_sizes_folders_and_invalid_filters() {
    let file = Item {
        path: Some("/Test/子目录/报告.TXT"),
        raw: "",
        size: 1 << 20,
        mtime: 1,
    };
    let mut f = Filter {
        text: "报告".into(),
        directory: "/test".into(),
        prefix: true,
        age: 2,
        category: 2,
        size: 3,
        ..Default::default()
    };
    assert!(file.matches(&f, 86401, false));
    assert!(!file.matches(&f, 86402, false));
    f.directory = "/tes".into();
    assert!(!file.matches(&f, 1, false));
    f.sort = 6;
    let (_dir, mut view) = view();
    assert_eq!(view.page(f, 0, None, &|| false), Err(Error::Protocol));
}
#[test]
fn compact_pages_fit_the_private_frame_even_with_long_unicode_paths() {
    let path = "😀".repeat(32_768);
    let row = Item {
        path: Some(&path),
        raw: "",
        size: 0,
        mtime: 0,
    }
    .show(1, &"a".repeat(64), false);
    assert!(serde_json::to_vec(&vec![row; 100]).unwrap().len() < shihui_protocol::MAX_FRAME);
}
